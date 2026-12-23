"""Request/response contracts.

CarFilters is the single structured representation of "what the user asked for".
The LLM produces it, Pydantic validates it, and the query builder is the only
thing that turns it into SQL. Nothing downstream of validation ever sees free
text from the user.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .games import GameId, ordered

SortField = Literal[
    "relevance",
    "price_cr",
    "horsepower",
    "pi",
    "year",
    "weight_lb",
    "weight_kg",
    "torque_lbft",
    "torque_nm",
    "hp_per_tonne",
    "price_per_hp",
    "full_name",
    "make",
    "model",
    "car_type",
    "pi_class",
    "country",
    "rarity",
    "drivetrain",
]
SortDirection = Literal["asc", "desc"]
RaceType = Literal[
    "road", "dirt", "cross_country", "drag", "drift", "street", "touge", "custom"
]
Preference = Literal["handling", "acceleration", "speed", "light"]


class Sort(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: SortField = "relevance"
    direction: SortDirection = "asc"
    # With several games selected: keep each game's cars together, in the
    # order FH6, FH5, FH4, sorting within each game. Off mixes them.
    group_by_game: bool = True


class CarFilters(BaseModel):
    """Structured constraints. Every field is optional; None means unconstrained.

    Categorical lists are matched case-insensitively against the values actually
    present in the database -- no enum is hard-coded here.
    """

    model_config = ConfigDict(extra="forbid")

    # Which games to search. None means every game. Matched exactly, never
    # relaxed: the game selector is the user's choice, not a constraint to
    # loosen when nothing matches.
    games: list[GameId] | None = Field(default=None, min_length=1)

    year_min: int | None = Field(default=None, ge=1900, le=3000)
    year_max: int | None = Field(default=None, ge=1900, le=3000)

    price_cr_min: int | None = Field(default=None, ge=0)
    price_cr_max: int | None = Field(default=None, ge=0)

    pi_min: int | None = Field(default=None, ge=0, le=999)
    pi_max: int | None = Field(default=None, ge=0, le=999)

    horsepower_min: int | None = Field(default=None, ge=0)
    horsepower_max: int | None = Field(default=None, ge=0)
    horsepower_target: int | None = Field(default=None, ge=0)

    torque_lbft_min: int | None = Field(default=None, ge=0)
    torque_lbft_max: int | None = Field(default=None, ge=0)

    weight_lb_min: int | None = Field(default=None, ge=0)
    weight_lb_max: int | None = Field(default=None, ge=0)

    hp_per_tonne_min: float | None = Field(default=None, ge=0)
    hp_per_tonne_max: float | None = Field(default=None, ge=0)

    drivetrain: list[str] | None = None
    pi_class: list[str] | None = None
    model: list[str] | None = None
    country: list[str] | None = None
    car_type: list[str] | None = None
    make: list[str] | None = None
    rarity: list[str] | None = None
    acquisition_methods: list[str] | None = None

    query: str | None = Field(default=None, max_length=120)

    # Only these car ids: the user's garage, kept in their browser. Never set
    # from a chat message.
    ids: list[Annotated[str, Field(pattern=r"^[a-z0-9-]{1,120}$")]] | None = Field(
        default=None, max_length=5000
    )

    # What "relevance" ranks by, from descriptive words such as "touge"
    # (handling) or "lightweight" (light). Orders the results, never filters.
    prefer: list[Preference] | None = None

    include_unknown: bool = False

    _RANGES = (
        ("year_min", "year_max"),
        ("price_cr_min", "price_cr_max"),
        ("pi_min", "pi_max"),
        ("horsepower_min", "horsepower_max"),
        ("torque_lbft_min", "torque_lbft_max"),
        ("weight_lb_min", "weight_lb_max"),
        ("hp_per_tonne_min", "hp_per_tonne_max"),
    )

    @field_validator("games", mode="before")
    @classmethod
    def _lowercase_games(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = [value]
        if isinstance(value, list):
            return [v.strip().lower() if isinstance(v, str) else v for v in value]
        return value

    @field_validator("games")
    @classmethod
    def _order_games(cls, value: list[str] | None) -> list[str] | None:
        return ordered(value) if value else value

    @model_validator(mode="after")
    def _check_ranges(self) -> "CarFilters":
        for lo_name, hi_name in self._RANGES:
            lo, hi = getattr(self, lo_name), getattr(self, hi_name)
            if lo is not None and hi is not None and lo > hi:
                raise ValueError(f"{lo_name} cannot be greater than {hi_name}")
        return self

    def active(self) -> dict[str, Any]:
        """Only the constraints that are actually set -- for filter chips."""
        return {
            k: v
            for k, v in self.model_dump().items()
            if v is not None and not (k == "include_unknown" and v is False)
        }

    def constraints(self) -> dict[str, Any]:
        """Active constraints other than the game selection.

        The selection is always set by the UI, so it says nothing about whether
        the user narrowed the search.
        """
        return {k: v for k, v in self.active().items() if k != "games"}


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filters: CarFilters = Field(default_factory=CarFilters)
    sort: Sort = Field(default_factory=Sort)
    limit: Annotated[int, Field(ge=1, le=200)] = 50
    offset: Annotated[int, Field(ge=0, le=10_000)] = 0


class OtherGame(BaseModel):
    """The same car's row in another game."""

    model_config = ConfigDict(extra="ignore")

    id: str
    game: str
    game_label: str
    # A game can list the same car under another year or name.
    year: int | None = None
    full_name: str | None = None


class EngineSwap(BaseModel):
    """One engine a car can take. FH4 and FH5 record only the horsepower;
    FH6 names the engine and gives its specification."""

    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    hp: int | None = None
    torque_lbft: int | None = None
    displacement_cc: int | None = None
    layout: str | None = None
    cylinders: int | None = None
    aspiration: str | None = None
    aspiration_swaps: list[str] | None = None
    price_cr: int | None = None
    # The car the engine comes from.
    source: str | None = None
    # A marker the source data uses to tell two same-power engines apart.
    marker: str | None = None
    # The car's own engine, listed first; not a swap.
    stock: bool = False


class CarResult(BaseModel):
    """One car row, as returned by the API."""

    model_config = ConfigDict(extra="ignore")

    id: str
    game: str
    game_label: str
    car_key: str | None = None
    make: str
    model: str
    full_name: str
    year: int | None = None
    country: str | None = None
    car_type: str | None = None
    price_cr: int | None = None
    rarity: str | None = None
    acquisition_methods: list[str] | None = None
    pi: int | None = None
    pi_class: str | None = None
    horsepower: int | None = None
    torque_lbft: int | None = None
    torque_nm: float | None = None
    weight_lb: int | None = None
    weight_kg: float | None = None
    drivetrain: str | None = None
    hp_per_tonne: float | None = None
    price_per_hp: float | None = None
    also_in: list[OtherGame] = Field(default_factory=list)
    # Upgrade options, named the same in every game. None: the source data
    # has no entry for the car; an empty list: it has none.
    engine_swaps: list[EngineSwap] | None = None
    aspiration_swaps: list[str] | None = None
    body_kits: list[str] | None = None
    aero_options: list[str] | None = None
    # In-game stat bars, 1 to 10, stock. FH4 has no offroad stat.
    stat_speed: float | None = None
    stat_handling: float | None = None
    stat_acceleration: float | None = None
    stat_launch: float | None = None
    stat_braking: float | None = None
    stat_offroad: float | None = None


class RelaxedResultSet(BaseModel):
    """Alternatives offered when the exact search found nothing.

    Always labelled, never substituted silently.
    """

    model_config = ConfigDict(extra="forbid")

    description: str
    relaxed_filter: str
    filters: CarFilters
    count: int
    results: list[CarResult]


class QueryMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    executed_at: datetime
    duration_ms: float
    relation: str


class SearchResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filters_applied: dict[str, Any]
    interpretations: list[str] = Field(default_factory=list)
    count: int
    total: int
    # Matches per game, for the games on this page of results.
    game_totals: dict[str, int] = Field(default_factory=dict)
    results: list[CarResult]
    relaxed_results: list[RelaxedResultSet] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    query_metadata: QueryMetadata | None = None


class RecommendedStat(BaseModel):
    """A stock stat bar that counted towards a recommendation."""

    model_config = ConfigDict(extra="forbid")

    key: str
    value: float
    # Set when the car's own game lacks the stat and another game's was used.
    source_game: str | None = None


class Recommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rank: int
    reason: str
    stats: list[RecommendedStat]
    car: CarResult


class GameRecommendations(BaseModel):
    """One game's picks. Games are ranked apart: their classes differ."""

    model_config = ConfigDict(extra="forbid")

    game: str
    game_label: str
    game_name: str
    # How many cars the picks were chosen from.
    pool: int
    notes: list[str] = Field(default_factory=list)
    picks: list[Recommendation]


class RecommendationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    race: RaceType
    race_label: str
    needs: str
    pi_class: str
    games: list[GameRecommendations]


class ConversationState(BaseModel):
    """Structured state carried between turns.

    Only the normalised constraints and the ids last shown are kept -- no
    transcript, so no unnecessary conversational data is stored.
    """

    model_config = ConfigDict(extra="forbid")

    active_filters: CarFilters = Field(default_factory=CarFilters)
    sort: Sort = Field(default_factory=Sort)
    previous_result_ids: list[str] = Field(default_factory=list, max_length=200)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: Annotated[str, Field(min_length=1, max_length=2000)]
    conversation: ConversationState = Field(default_factory=ConversationState)
    limit: Annotated[int, Field(ge=1, le=200)] = 50


class ChatResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str
    filters: dict[str, Any]
    # The part of `filters` carried over from earlier turns, not asked for in
    # this message. For a list filter, only the values that were carried over.
    kept_filters: dict[str, Any] = Field(default_factory=dict)
    interpretations: list[str] = Field(default_factory=list)
    # Words in the message that no filter or ranking rule could use, so the
    # user knows they were not applied.
    unused_terms: list[str] = Field(default_factory=list)
    count: int
    total: int
    game_totals: dict[str, int] = Field(default_factory=dict)
    results: list[CarResult]
    relaxed_results: list[RelaxedResultSet] = Field(default_factory=list)
    clarification: str | None = None
    warnings: list[str] = Field(default_factory=list)
    conversation: ConversationState
    query_metadata: QueryMetadata | None = None
