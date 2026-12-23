"""FastAPI application.

Errors always use a single shape, and stack traces are never returned to the
client.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .chat.extraction import ConstraintExtractor, get_extractor
from .chat.orchestrator import chat
from .config import Settings, get_settings
from .db import close_pool, get_pool, healthcheck
from .games import GAMES, GameId
from .interpret import find_relaxations
from .models import (
    CarFilters,
    CarResult,
    ChatRequest,
    ChatResponse,
    RaceType,
    RecommendationResponse,
    SearchRequest,
    SearchResponse,
    Sort,
)
from .pages import router as pages_router
from .recommend import recommend_cars
from .search import (
    POINT_FIELDS,
    car_points,
    compare_cars,
    filter_metadata,
    game_counts,
    get_car,
    models_for_make,
    search_cars,
    suggest_cars,
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    get_pool()
    try:
        yield
    finally:
        close_pool()


app = FastAPI(
    title="ForzaHelper API",
    version="0.1.0",
    summary="Forza Horizon 6, 5 and 4 car search and recommendation backend.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


def _error(code: str, message: str, status: int) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"error": {"code": code, "message": message}}
    )


@app.exception_handler(RequestValidationError)
async def _validation_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Surface the first validation problem in the agreed error shape."""
    first = next(iter(exc.errors()), {})
    location = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
    detail = first.get("msg", "Invalid request.").removeprefix("Value error, ")
    message = f"{location}: {detail}" if location else detail
    return _error("INVALID_FILTER", message, 422)


@app.exception_handler(HTTPException)
async def _http_handler(request: Request, exc: HTTPException) -> JSONResponse:
    codes = {404: "NOT_FOUND", 429: "RATE_LIMITED", 400: "BAD_REQUEST"}
    return _error(
        codes.get(exc.status_code, "ERROR"), str(exc.detail), exc.status_code
    )


@app.exception_handler(Exception)
async def _unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled error on %s %s", request.method, request.url.path)
    return _error("INTERNAL_ERROR", "An unexpected error occurred.", 500)


SettingsDep = Annotated[Settings, Depends(get_settings)]
# ?games=fh6&games=fh5. Omitted means every game.
GamesQuery = Annotated[list[GameId] | None, Query()]


@app.get("/api/health")
def health() -> dict[str, Any]:
    ok = healthcheck()
    return {
        "status": "ok" if ok else "degraded",
        "database": "up" if ok else "down",
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/metadata")
def metadata(settings: SettingsDep) -> dict[str, Any]:
    counts = game_counts(settings)
    return {
        "car_count": sum(counts.values()),
        "games": [
            {"id": g.id, "label": g.label, "name": g.name, "count": counts.get(g.id, 0)}
            for g in GAMES
        ],
        "relation": settings.cars_relation,
        "sources": [
            {
                "name": f"{g.name} car list (community spreadsheet)",
                "type": "community",
                "note": "Imported into public.car_entries; see db/DB_CHANGES.md.",
            }
            for g in GAMES
        ],
        "tolerance_policy": {
            "around_pct": settings.default_tolerance_pct,
            "minimum_absolute": settings.min_tolerance_abs,
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/filters")
def filters(
    settings: SettingsDep,
    make: Annotated[str | None, Query(max_length=80)] = None,
    games: GamesQuery = None,
) -> dict[str, Any]:
    """Distinct values and numeric bounds, read from the database.

    Values cover the selected `games` (all of them when omitted). Pass `make`
    to narrow the `model` list to one manufacturer, which is what the
    explorer's Model dropdown needs when a Make is chosen.
    """
    metadata = dict(filter_metadata(settings, games))
    if make:
        metadata["categorical"] = {
            **metadata["categorical"],
            "model": models_for_make(make, settings, games),
        }
        metadata["scoped_to_make"] = make
    return metadata


@app.get("/api/cars")
def list_cars(
    settings: SettingsDep,
    page: Annotated[int, Query(ge=1, le=1000)] = 1,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    games: GamesQuery = None,
    make: Annotated[list[str] | None, Query()] = None,
    country: Annotated[list[str] | None, Query()] = None,
    car_type: Annotated[list[str] | None, Query()] = None,
    drivetrain: Annotated[list[str] | None, Query()] = None,
    pi_class: Annotated[list[str] | None, Query()] = None,
    model: Annotated[list[str] | None, Query()] = None,
    rarity: Annotated[list[str] | None, Query()] = None,
    year_min: int | None = None,
    year_max: int | None = None,
    price_max: int | None = None,
    price_min: int | None = None,
    horsepower_min: int | None = None,
    horsepower_max: int | None = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
    sort: str = "relevance",
    direction: str = "asc",
    group_by_game: bool = True,
) -> dict[str, Any]:
    """Paginated browse endpoint for the car explorer."""
    try:
        car_filters = CarFilters(
            games=games,
            make=make,
            country=country,
            car_type=car_type,
            drivetrain=drivetrain,
            pi_class=pi_class,
            model=model,
            rarity=rarity,
            year_min=year_min,
            year_max=year_max,
            price_cr_min=price_min,
            price_cr_max=price_max,
            horsepower_min=horsepower_min,
            horsepower_max=horsepower_max,
            query=q,
        )
        request = SearchRequest(
            filters=car_filters,
            sort=Sort(field=sort, direction=direction, group_by_game=group_by_game),
            limit=limit,
            offset=(page - 1) * limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    response = search_cars(request, settings)
    return {
        "results": [car.model_dump() for car in response.results],
        "pagination": {"page": page, "limit": limit, "total": response.total},
        "game_totals": response.game_totals,
        "warnings": response.warnings,
    }


@app.get("/api/cars/suggest")
def suggest(
    q: Annotated[str, Query(min_length=1, max_length=80)],
    settings: SettingsDep,
    limit: Annotated[int, Query(ge=1, le=5)] = 2,
    games: GamesQuery = None,
) -> dict[str, Any]:
    """Typo-tolerant car name suggestions for the table search.

    Only names from the selected `games` (all when omitted) are suggested.
    Declared before /api/cars/{car_id} so "suggest" is not read as a car id.
    """
    return {"query": q, "suggestions": suggest_cars(q, limit, settings, games)}


@app.get("/api/cars/{car_id}", response_model=CarResult)
def read_car(car_id: str, settings: SettingsDep) -> CarResult:
    car = get_car(car_id, settings)
    if car is None:
        raise HTTPException(status_code=404, detail=f"No car with id {car_id!r}.")
    return car


@app.post("/api/cars/search", response_model=SearchResponse)
def search(request: SearchRequest, settings: SettingsDep) -> SearchResponse:
    response = search_cars(request, settings)
    if response.total == 0:
        response.relaxed_results = find_relaxations(request.filters, request.sort)
    return response


class PointsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filters: CarFilters = Field(default_factory=CarFilters)


@app.post("/api/cars/points")
def points(request: PointsRequest, settings: SettingsDep) -> dict[str, Any]:
    """Every matching car in a compact form, for the explorer's map."""
    return {"fields": POINT_FIELDS, "rows": car_points(request.filters, settings)}


@app.get("/api/recommendations", response_model=RecommendationResponse)
def recommendations(
    settings: SettingsDep,
    race: RaceType,
    pi_class: Annotated[str, Query(min_length=1, max_length=4)],
    games: GamesQuery = None,
    limit: Annotated[int, Query(ge=1, le=15)] = 5,
    w_speed: Annotated[int, Query(ge=0, le=10)] = 0,
    w_handling: Annotated[int, Query(ge=0, le=10)] = 0,
    w_acceleration: Annotated[int, Query(ge=0, le=10)] = 0,
    w_launch: Annotated[int, Query(ge=0, le=10)] = 0,
    w_braking: Annotated[int, Query(ge=0, le=10)] = 0,
    w_offroad: Annotated[int, Query(ge=0, le=10)] = 0,
    w_power: Annotated[int, Query(ge=0, le=10)] = 0,
    w_light: Annotated[int, Query(ge=0, le=10)] = 0,
) -> RecommendationResponse:
    """The best stock cars for a race type and class, per selected game.

    race=custom ranks by the w_* weights, 0-10 each; at least one must be set.
    """
    weights = {
        "speed": w_speed, "handling": w_handling, "acceleration": w_acceleration,
        "launch": w_launch, "braking": w_braking, "offroad": w_offroad,
        "power": w_power, "light": w_light,
    }
    if race == "custom" and not any(weights.values()):
        raise HTTPException(status_code=422, detail="Set at least one stat weight above zero.")
    return recommend_cars(race, pi_class, games, limit, settings, weights)


class CompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    car_ids: Annotated[list[str], Field(min_length=2, max_length=6)]


@app.post("/api/compare")
def compare(request: CompareRequest, settings: SettingsDep) -> dict[str, Any]:
    """Side-by-side comparison. Deterministic -- no LLM involved."""
    cars = compare_cars(request.car_ids, settings)
    found = {car.id for car in cars}
    missing = [cid for cid in request.car_ids if cid not in found]
    if not cars:
        raise HTTPException(status_code=404, detail="None of those car ids exist.")
    return {
        "results": [car.model_dump() for car in cars],
        "missing_ids": missing,
        "fields": [
            "game",
            "price_cr",
            "pi",
            "pi_class",
            "horsepower",
            "torque_lbft",
            "weight_lb",
            "drivetrain",
            "hp_per_tonne",
            "price_per_hp",
        ],
    }


def _extractor_dependency(settings: SettingsDep) -> ConstraintExtractor:
    """Resolved per request so tests can override it without a live model."""
    return get_extractor(settings)


@app.post("/api/chat", response_model=ChatResponse)
def chat_endpoint(
    request: ChatRequest,
    settings: SettingsDep,
    extractor: Annotated[ConstraintExtractor, Depends(_extractor_dependency)],
) -> ChatResponse:
    return chat(request, extractor=extractor, settings=settings)


def _find_ui_dir() -> Path | None:
    """Locate ui/ without assuming the deployed layout.

    Vercel bundles the project and runs with the project root as the working
    directory, but the package may sit at a different depth than in the repo,
    so several candidates are tried rather than one hard-coded path.
    """
    candidates = [
        Path(__file__).resolve().parents[2] / "ui",
        Path.cwd() / "ui",
        Path(__file__).resolve().parents[1] / "ui",
        Path(__file__).resolve().parents[3] / "ui",
    ]
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return None


# Server-rendered car pages and the sitemap. Registered before the static mount
# below, which would otherwise answer every path.
app.include_router(pages_router)

_UI_DIR = _find_ui_dir()
if _UI_DIR is not None:
    logger.info("Serving the frontend from %s", _UI_DIR)
    app.mount("/", StaticFiles(directory=_UI_DIR, html=True), name="ui")
else:
    logger.warning("No ui/index.html found; serving the API only.")
