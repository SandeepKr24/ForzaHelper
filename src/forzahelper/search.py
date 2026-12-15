"""Deterministic query builder.

Rules this module enforces (doc sections 13 and 23):
  * user/LLM values only ever reach Postgres as bound parameters;
  * column and sort names come from fixed whitelists in this file, so no
    caller -- human or model -- can name a column that is not listed here;
  * every query is capped by LIMIT.

The only string interpolation into SQL is of literals defined in this module.
"""

from __future__ import annotations

import re
import time
import unicodedata
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Any

from .config import Settings, get_settings
from .db import fetch_all, fetch_one
from .games import GAME_IDS, GAMES, labels, mixes_pi_scales, ordered
from .models import (
    CarFilters,
    CarResult,
    QueryMetadata,
    SearchRequest,
    SearchResponse,
    Sort,
)

SELECT_COLUMNS = (
    "id",
    "game",
    "game_label",
    "car_key",
    "also_in",
    "make",
    "model",
    "full_name",
    "year",
    "country",
    "car_type",
    "price_cr",
    "rarity",
    "acquisition_methods",
    "pi",
    "pi_class",
    "horsepower",
    "torque_lbft",
    "torque_nm",
    "weight_lb",
    "weight_kg",
    "drivetrain",
    "hp_per_tonne",
    "price_per_hp",
    "engine_swaps",
    "aspiration_swaps",
    "body_kits",
    "aero_options",
    "stat_speed",
    "stat_handling",
    "stat_acceleration",
    "stat_launch",
    "stat_braking",
    "stat_offroad",
)

_RANGE_FILTERS: dict[str, tuple[str, str]] = {
    "year_min": ("year", ">="),
    "year_max": ("year", "<="),
    "price_cr_min": ("price_cr", ">="),
    "price_cr_max": ("price_cr", "<="),
    "pi_min": ("pi", ">="),
    "pi_max": ("pi", "<="),
    "horsepower_min": ("horsepower", ">="),
    "horsepower_max": ("horsepower", "<="),
    "torque_lbft_min": ("torque_lbft", ">="),
    "torque_lbft_max": ("torque_lbft", "<="),
    "weight_lb_min": ("weight_lb", ">="),
    "weight_lb_max": ("weight_lb", "<="),
    "hp_per_tonne_min": ("hp_per_tonne", ">="),
    "hp_per_tonne_max": ("hp_per_tonne", "<="),
}

_CATEGORICAL_FILTERS: dict[str, str] = {
    "drivetrain": "drivetrain",
    "pi_class": "pi_class",
    "model": "model",
    "country": "country",
    "car_type": "car_type",
    "make": "make",
    "rarity": "rarity",
}

_SORT_COLUMNS: dict[str, str] = {
    "price_cr": "price_cr",
    "horsepower": "horsepower",
    "pi": "pi",
    "year": "year",
    "weight_lb": "weight_lb",
    "weight_kg": "weight_kg",
    "torque_lbft": "torque_lbft",
    "torque_nm": "torque_nm",
    "hp_per_tonne": "hp_per_tonne",
    "price_per_hp": "price_per_hp",
    "full_name": "full_name",
    "make": "make",
    "model": "model",
    "car_type": "car_type",
    "pi_class": "pi_class",
    "country": "country",
    "rarity": "rarity",
    "drivetrain": "drivetrain",
}

_LIKE_ESCAPE = "ESCAPE '\\'"

_SQL_FOLD_FROM = "áéÁÉ‘’"
_SQL_FOLD_TO = "aeAE''"

_ACCENTED_COLUMNS = {"model", "full_name"}

assert len(_SQL_FOLD_FROM) == len(_SQL_FOLD_TO)


def _folded(column: str) -> str:
    """SQL expression folding `column` to ASCII."""
    return f"translate({column}, %(fold_from)s, %(fold_to)s)"


def fold(value: str) -> str:
    """Strip accents and normalise quotes in user input."""
    decomposed = unicodedata.normalize("NFD", value)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return stripped.replace("‘", "'").replace("’", "'")


def _escape_like(value: str) -> str:
    """Neutralise LIKE metacharacters so they match literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def build_where(filters: CarFilters) -> tuple[list[str], dict[str, Any]]:
    """Return (conditions, params). Conditions contain only bound placeholders."""
    clauses: list[str] = []
    params: dict[str, Any] = {}
    unknown_ok = filters.include_unknown

    def add(column: str, condition: str) -> None:
        clauses.append(f"({column} IS NULL OR {condition})" if unknown_ok else condition)

    # The game is never unknown and never loosened by include_unknown.
    if filters.games:
        params["games"] = list(filters.games)
        clauses.append("game = ANY(%(games)s)")

    for field, (column, op) in _RANGE_FILTERS.items():
        value = getattr(filters, field)
        if value is not None:
            params[field] = value
            add(column, f"{column} {op} %({field})s")

    for field, column in _CATEGORICAL_FILTERS.items():
        values = getattr(filters, field)
        if not values:
            continue
        if column in _ACCENTED_COLUMNS:
            params[field] = [fold(v).strip().lower() for v in values]
            params.setdefault("fold_from", _SQL_FOLD_FROM)
            params.setdefault("fold_to", _SQL_FOLD_TO)
            add(column, f"lower({_folded(column)}) = ANY(%({field})s)")
        else:
            params[field] = [v.strip().lower() for v in values]
            add(column, f"lower({column}) = ANY(%({field})s)")

    if filters.acquisition_methods:
        params["acquisition_methods"] = [
            v.strip().lower() for v in filters.acquisition_methods
        ]
        add(
            "acquisition_methods",
            "EXISTS (SELECT 1 FROM unnest(acquisition_methods) AS m"
            " WHERE lower(m) = ANY(%(acquisition_methods)s))",
        )

    if filters.query:
        params["query"] = f"%{_escape_like(fold(filters.query.strip()))}%"
        params.setdefault("fold_from", _SQL_FOLD_FROM)
        params.setdefault("fold_to", _SQL_FOLD_TO)
        clauses.append(f"{_folded('full_name')} ILIKE %(query)s {_LIKE_ESCAPE}")

    return clauses, params


def build_order_by(sort: Sort, filters: CarFilters) -> str:
    """Build ORDER BY from whitelisted columns only.

    "relevance" implements the ranking in doc section 14: distance from the
    requested horsepower first, then closeness to the budget ceiling without
    exceeding it, then PI.

    With group_by_game the game's display order comes first, so each game's
    cars stay together (FH6, then FH5, then FH4) and the sort applies within
    each game.
    """
    group = "game_order ASC, " if sort.group_by_game else ""
    if sort.field == "relevance":
        terms: list[str] = []
        if filters.horsepower_target is not None:
            terms.append("abs(horsepower - %(horsepower_target)s) ASC NULLS LAST")
        if filters.price_cr_max is not None:
            terms.append("(%(price_cr_max)s - price_cr) ASC NULLS LAST")
        terms.append("pi DESC NULLS LAST")
        terms.append("id ASC")
        return group + ", ".join(terms)

    column = _SORT_COLUMNS[sort.field]
    direction = "ASC" if sort.direction == "asc" else "DESC"
    return f"{group}{column} {direction} NULLS LAST, id ASC"


def _relevance_params(filters: CarFilters) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    if filters.horsepower_target is not None:
        extra["horsepower_target"] = filters.horsepower_target
    if filters.price_cr_max is not None:
        extra["price_cr_max"] = filters.price_cr_max
    return extra


def build_search_sql(
    request: SearchRequest, settings: Settings | None = None
) -> tuple[str, str, dict[str, Any]]:
    """Return (rows_sql, count_sql, params)."""
    settings = settings or get_settings()
    relation = settings.cars_relation

    clauses, params = build_where(request.filters)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    params.update(_relevance_params(request.filters))
    params["limit"] = min(request.limit, settings.max_limit)
    params["offset"] = request.offset

    columns = ", ".join(SELECT_COLUMNS)
    rows_sql = (
        f"SELECT {columns}, count(*) OVER () AS _total,"
        f" count(*) OVER (PARTITION BY game) AS _game_total FROM {relation} {where}"
        f" ORDER BY {build_order_by(request.sort, request.filters)}"
        f" LIMIT %(limit)s OFFSET %(offset)s"
    )
    count_sql = f"SELECT count(*) AS total FROM {relation} {where}"
    return rows_sql, count_sql, params


def search_cars(
    request: SearchRequest, settings: Settings | None = None
) -> SearchResponse:
    """Run a search and return the structured response."""
    settings = settings or get_settings()
    rows_sql, count_sql, params = build_search_sql(request, settings)

    started = time.perf_counter()
    rows = fetch_all(rows_sql, params)
    if rows:
        total = int(rows[0]["_total"])
    else:
        total = 0 if not request.offset else int((fetch_one(count_sql, params) or {}).get("total", 0))
    duration_ms = (time.perf_counter() - started) * 1000

    results = [CarResult.model_validate(row) for row in rows]
    game_totals: dict[str, int] = {}
    for row in rows:
        game_totals.setdefault(row["game"], int(row["_game_total"]))
    warnings: list[str] = []
    warnings.extend(
        describe_unknown(
            unknown_filter_values(request.filters, settings), request.filters.games
        )
    )
    warnings.extend(pi_scale_warning(request.filters, request.sort))
    if not request.filters.include_unknown:
        warnings.extend(_null_warnings(request.filters))

    return SearchResponse(
        filters_applied=request.filters.active(),
        count=len(results),
        total=total,
        game_totals=game_totals,
        results=results,
        warnings=warnings,
        query_metadata=QueryMetadata(
            executed_at=datetime.now(timezone.utc),
            duration_ms=round(duration_ms, 2),
            relation=settings.cars_relation,
        ),
    )


_NULLABLE_COLUMNS = (
    "year",
    "price_cr",
    "pi",
    "horsepower",
    "torque_lbft",
    "weight_lb",
    "drivetrain",
    "pi_class",
    "country",
    "car_type",
    "rarity",
    "hp_per_tonne",
)

_null_counts_cache: dict[tuple[str, ...], dict[str, int]] = {}


def _games_key(games: list[str] | None) -> tuple[str, ...]:
    """Cache key for a game selection; every game when none is given."""
    return tuple(ordered(games)) if games else GAME_IDS


def _games_where(games: list[str] | None, params: dict[str, Any]) -> str:
    """'game = ANY(...)' for a partial selection, '' for every game."""
    key = _games_key(games)
    if key == GAME_IDS:
        return ""
    params["games"] = list(key)
    return "game = ANY(%(games)s)"


def null_counts(
    settings: Settings | None = None, games: list[str] | None = None
) -> dict[str, int]:
    """How many rows have no value for each nullable column, among `games`.

    Cached per process and game selection.
    """
    key = _games_key(games)
    if key not in _null_counts_cache:
        settings = settings or get_settings()
        params: dict[str, Any] = {}
        cond = _games_where(games, params)
        selects = ", ".join(
            f"count(*) FILTER (WHERE {col} IS NULL) AS {col}"
            for col in _NULLABLE_COLUMNS
        )
        row = fetch_one(
            f"SELECT {selects} FROM {settings.cars_relation}"
            + (f" WHERE {cond}" if cond else ""),
            params,
        ) or {}
        _null_counts_cache[key] = {k: int(v) for k, v in row.items() if v}
    return _null_counts_cache[key]


def reset_caches() -> None:
    """Drop cached dataset facts. Call after the underlying data changes."""
    global _suggest_names_cache
    _null_counts_cache.clear()
    _filter_metadata_cache.clear()
    _suggest_names_cache = None


def _null_warnings(filters: CarFilters) -> list[str]:
    touched: set[str] = set()
    for field, (column, _) in _RANGE_FILTERS.items():
        if getattr(filters, field) is not None:
            touched.add(column)
    for field, column in _CATEGORICAL_FILTERS.items():
        if getattr(filters, field):
            touched.add(column)

    try:
        counts = null_counts(games=filters.games)
    except Exception:
        return []

    return [
        f"{counts[column]} car(s) have no recorded {column} and were excluded. "
        f"Set include_unknown to keep them."
        for column in sorted(touched)
        if counts.get(column)
    ]


PI_SCALE_WARNING = (
    "PI class is not comparable across {games}: FH6 moved every class band down by "
    "100 PI, so the same car has a lower class there than in FH5 or FH4. Each "
    "game's own PI is used."
)


def pi_scale_warning(filters: CarFilters, sort: Sort | None = None) -> list[str]:
    """A note when PI is compared across games with different PI scales.

    A PI filter applies one number to every game, so it always counts. A PI
    sort only does when games are mixed into one list: grouped by game, PI is
    only ever compared within a game.
    """
    games = filters.games or list(GAME_IDS)
    uses_pi = (
        filters.pi_min is not None
        or filters.pi_max is not None
        or (sort is not None and sort.field == "pi" and not sort.group_by_game)
    )
    if uses_pi and mixes_pi_scales(games):
        return [PI_SCALE_WARNING.format(games=labels(games))]
    return []


# Display order for PI classes; anything unexpected sorts after these.
_CLASS_ORDER = ["D", "C", "B", "A", "S1", "S2", "R", "X"]

_filter_metadata_cache: dict[tuple[str, ...], dict[str, Any]] = {}


def filter_metadata(
    settings: Settings | None = None, games: list[str] | None = None
) -> dict[str, Any]:
    """Distinct categorical values and numeric bounds, for GET /api/filters.

    Values are read from the database, so nothing here hard-codes a PI class or
    drivetrain list (doc section 5). They cover the selected `games` only, so a
    dropdown never offers a make the selection does not have.
    """
    key = _games_key(games)
    if key in _filter_metadata_cache:
        return _filter_metadata_cache[key]

    settings = settings or get_settings()
    relation = settings.cars_relation
    params: dict[str, Any] = {}
    cond = _games_where(games, params)
    and_cond = f" AND {cond}" if cond else ""
    where_cond = f" WHERE {cond}" if cond else ""

    facet_columns = (
        "drivetrain",
        "pi_class",
        "country",
        "car_type",
        "make",
        "model",
        "rarity",
    )
    numeric_columns = (
        "year",
        "price_cr",
        "pi",
        "horsepower",
        "torque_lbft",
        "weight_lb",
        "hp_per_tonne",
    )

    facet_selects = [
        f"(SELECT coalesce(json_agg(v ORDER BY v), '[]'::json) FROM"
        f" (SELECT DISTINCT {c} AS v FROM {relation} WHERE {c} IS NOT NULL{and_cond}) s)"
        f" AS facet_{c}"
        for c in facet_columns
    ]
    facet_selects.append(
        f"(SELECT coalesce(json_agg(v ORDER BY v), '[]'::json) FROM"
        f" (SELECT DISTINCT unnest(acquisition_methods) AS v FROM {relation}"
        f"  WHERE acquisition_methods IS NOT NULL{and_cond}) s) AS facet_acquisition_methods"
    )
    range_selects = [
        f"min({c}) AS {c}_min, max({c}) AS {c}_max" for c in numeric_columns
    ]
    null_selects = [
        f"count(*) FILTER (WHERE {c} IS NULL) AS null_{c}" for c in _NULLABLE_COLUMNS
    ]
    # Bands are per game: the same class covers different PI in FH6.
    bands_select = (
        f"(SELECT coalesce(json_agg(b ORDER BY b.game_order, b.pi_min), '[]'::json) FROM"
        f" (SELECT game, min(game_order) AS game_order, pi_class, min(pi) AS pi_min,"
        f"  max(pi) AS pi_max, count(*) AS count"
        f"  FROM {relation} WHERE pi_class IS NOT NULL{and_cond}"
        f"  GROUP BY game, pi_class) b)"
        f" AS pi_class_bands"
    )
    # Car counts for every game, whatever is selected: the selector shows them.
    games_select = (
        f"(SELECT coalesce(json_object_agg(game, n), '{{}}'::json) FROM"
        f" (SELECT game, count(*) AS n FROM {relation} GROUP BY game) g)"
        f" AS game_counts"
    )

    row = fetch_one(
        "SELECT "
        + ", ".join(
            [*facet_selects, bands_select, games_select, *range_selects, *null_selects]
        )
        + f" FROM {relation}{where_cond}",
        params,
    ) or {}

    categorical = {
        c: row.get(f"facet_{c}") or []
        for c in (*facet_columns, "acquisition_methods")
    }
    categorical["pi_class"] = sorted(
        categorical["pi_class"],
        key=lambda c: (_CLASS_ORDER.index(c) if c in _CLASS_ORDER else len(_CLASS_ORDER), c),
    )
    ranges = {
        c: {
            "min": _as_number(row.get(f"{c}_min")),
            "max": _as_number(row.get(f"{c}_max")),
        }
        for c in numeric_columns
    }
    counts = {
        c: int(row[f"null_{c}"])
        for c in _NULLABLE_COLUMNS
        if row.get(f"null_{c}")
    }

    _null_counts_cache[key] = counts

    game_counts = row.get("game_counts") or {}
    _filter_metadata_cache[key] = {
        "games": [
            {
                "id": g.id,
                "label": g.label,
                "name": g.name,
                "pi_scale": g.pi_scale,
                "count": int(game_counts.get(g.id, 0)),
            }
            for g in GAMES
        ],
        "selected_games": list(key),
        "categorical": categorical,
        "ranges": ranges,
        "pi_class_bands": row.get("pi_class_bands") or [],
        "sortable_fields": ["relevance", *sorted(_SORT_COLUMNS)],
        "null_counts": counts,
    }
    return _filter_metadata_cache[key]

_VALIDATED_FIELDS: dict[str, tuple[str, str]] = {
    "country": ("country", "cars from {value}"),
    "make": ("make", "cars made by {value}"),
    "car_type": ("car_type", "cars of type {value}"),
    "pi_class": ("pi_class", "cars in class {value}"),
    "rarity": ("rarity", "cars with rarity {value}"),
    "drivetrain": ("drivetrain", "{value} cars"),
    "model": ("model", "a model called {value}"),
    "acquisition_methods": ("acquisition_methods", "cars acquired via {value}"),
}


def unknown_filter_values(
    filters: CarFilters, settings: Settings | None = None
) -> dict[str, list[str]]:
    """Requested values that do not occur anywhere in the data.

    A request naming something the dataset has never heard of -- "Indian cars"
    -- must not come back as though it were satisfied. The extractor is told to
    keep such values rather than drop them, and this is the check that does not
    depend on the model obeying (doc section 23 rule 10).
    """
    try:
        vocabulary = filter_metadata(settings, filters.games)["categorical"]
    except Exception:
        return {}

    unknown: dict[str, list[str]] = {}
    for field, (key, _) in _VALIDATED_FIELDS.items():
        wanted = getattr(filters, field, None) or []
        known = {fold(str(v)).strip().lower() for v in vocabulary.get(key, [])}
        missing = [v for v in wanted if fold(str(v)).strip().lower() not in known]
        if missing:
            unknown[field] = missing
    return unknown


def describe_unknown(
    unknown: dict[str, list[str]], games: list[str] | None = None
) -> list[str]:
    """Readable reasons, one per value the selected games do not contain.

    With only some games selected, a value another game does have says so,
    since the fix is then to select that game rather than to change the value.
    """
    if not unknown:
        return []
    selected = _games_key(games)
    subject = "The data" if selected == GAME_IDS else labels(selected)
    elsewhere: dict[str, list[str]] = {}
    if selected != GAME_IDS:
        for g in GAME_IDS:
            if g in selected:
                continue
            try:
                vocab = filter_metadata(None, [g])["categorical"]
            except Exception:
                continue
            for field, values in unknown.items():
                known = {fold(str(v)).strip().lower() for v in vocab.get(_VALIDATED_FIELDS[field][0], [])}
                for value in values:
                    if fold(str(value)).strip().lower() in known:
                        elsewhere.setdefault(value, []).append(g)
    out = []
    for field, values in unknown.items():
        phrase = _VALIDATED_FIELDS[field][1]
        for value in values:
            text = f"{subject} contains no " + phrase.format(value=value) + "."
            if value in elsewhere:
                text += f" {labels(elsewhere[value])} does."
            out.append(text)
    return out


def models_for_make(
    make: str | None = None,
    settings: Settings | None = None,
    games: list[str] | None = None,
) -> list[str]:
    """Model names in the selected games, optionally narrowed to one make.

    Backs the Model dropdown, which is repopulated when the Make changes.
    """
    settings = settings or get_settings()
    params: dict[str, Any] = {}
    conds = ["model IS NOT NULL"]
    cond = _games_where(games, params)
    if cond:
        conds.append(cond)
    if make:
        params["make"] = make.strip().lower()
        conds.append("lower(make) = %(make)s")
    rows = fetch_all(
        f"SELECT DISTINCT model AS value FROM {settings.cars_relation}"
        f" WHERE {' AND '.join(conds)} ORDER BY value",
        params,
    )
    return [r["value"] for r in rows]


def _as_number(value: Any) -> float | int | None:
    if value is None:
        return None
    return int(value) if float(value).is_integer() else float(value)


def _namespaced(
    clauses: list[str], params: dict[str, Any], prefix: str
) -> tuple[list[str], dict[str, Any]]:
    """Rename a filter's placeholders so several can share one statement."""
    renamed = {f"{prefix}{k}": v for k, v in params.items()}
    out = []
    for clause in clauses:
        for key in sorted(params, key=len, reverse=True):
            clause = clause.replace(f"%({key})s", f"%({prefix}{key})s")
        out.append(clause)
    return out, renamed


def count_many(
    filter_sets: list[CarFilters], settings: Settings | None = None
) -> list[int]:
    """Row counts for several filter sets in a single round trip.

    Each query costs about 110ms of network and under a millisecond of database
    work, so the only thing worth optimising is the number of statements.
    """
    if not filter_sets:
        return []
    settings = settings or get_settings()
    branches, params = [], {}
    for i, filters in enumerate(filter_sets):
        clauses, branch_params = build_where(filters)
        clauses, branch_params = _namespaced(clauses, branch_params, f"c{i}_")
        params.update(branch_params)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        branches.append(
            f"SELECT {i} AS idx, count(*) AS n FROM {settings.cars_relation} {where}"
        )
    rows = fetch_all(" UNION ALL ".join(branches), params)
    by_idx = {int(r["idx"]): int(r["n"]) for r in rows}
    return [by_idx.get(i, 0) for i in range(len(filter_sets))]


def rows_many(
    filter_sets: list[CarFilters],
    sort: Sort,
    limit: int,
    settings: Settings | None = None,
) -> list[list[CarResult]]:
    """Top rows for several filter sets in a single round trip."""
    if not filter_sets:
        return []
    settings = settings or get_settings()
    columns = ", ".join(SELECT_COLUMNS)
    branches, params = [], {}
    for i, filters in enumerate(filter_sets):
        clauses, branch_params = build_where(filters)
        branch_params.update(_relevance_params(filters))
        clauses, branch_params = _namespaced(clauses, branch_params, f"c{i}_")
        params.update(branch_params)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order = build_order_by(sort, filters)
        for key in sorted(_relevance_params(filters), key=len, reverse=True):
            order = order.replace(f"%({key})s", f"%(c{i}_{key})s")
        branches.append(
            f"(SELECT {i} AS idx, {columns} FROM {settings.cars_relation} {where}"
            f" ORDER BY {order} LIMIT {int(limit)})"
        )
    rows = fetch_all(" UNION ALL ".join(branches), params)
    out: list[list[CarResult]] = [[] for _ in filter_sets]
    for row in rows:
        out[int(row["idx"])].append(CarResult.model_validate(row))
    return out


_AGGREGATABLE = {
    "price_cr",
    "horsepower",
    "pi",
    "year",
    "weight_lb",
    "torque_lbft",
    "hp_per_tonne",
}


def boundary_value(
    column: str,
    agg: str,
    filters: CarFilters,
    settings: Settings | None = None,
) -> Any:
    """min/max of a column among rows matching `filters`.

    Used to propose a relaxation threshold that actually works, instead of an
    arbitrary percentage bump. Both `column` and `agg` are whitelisted here.
    """
    if column not in _AGGREGATABLE:
        raise ValueError(f"column not aggregatable: {column}")
    if agg not in ("min", "max"):
        raise ValueError(f"unsupported aggregate: {agg}")

    settings = settings or get_settings()
    clauses, params = build_where(filters)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    row = fetch_one(
        f"SELECT {agg}({column}) AS value FROM {settings.cars_relation} {where}",
        params,
    )
    return row["value"] if row else None


_suggest_names_cache: list[dict[str, Any]] | None = None

# Below this, a match is more likely noise than a misspelling.
SUGGEST_MIN_SCORE = 0.6


def _suggest_norm(value: str) -> list[str]:
    """Lowercase, accent-free words: "Huracán STO" -> ["huracan", "sto"]."""
    return re.sub(r"[^a-z0-9]+", " ", fold(value).lower()).split()


def _word_score(typed: str, word: str) -> float:
    """How well one typed word matches one word of a car name, from 0 to 1."""
    if word.startswith(typed):
        return 1.0
    ratio = SequenceMatcher(None, typed, word).ratio()
    if len(word) > len(typed):
        # Half-typed and misspelled, e.g. "lambo" or "lamborg" against "lamborghini".
        ratio = max(ratio, SequenceMatcher(None, typed, word[: len(typed)]).ratio())
    return ratio


def name_score(query: str, name: str) -> float:
    """Typo-tolerant similarity between what was typed and a car name."""
    typed, words = _suggest_norm(query), _suggest_norm(name)
    if not typed or not words:
        return 0.0
    joined_typed, joined_name = "".join(typed), "".join(words)
    # "rx7" or "gtr" typed without the hyphen or space the name has.
    if len(joined_typed) >= 3 and joined_typed in joined_name:
        return 1.0
    per_word = sum(max(_word_score(t, w) for w in words) for t in typed) / len(typed)
    whole = SequenceMatcher(None, " ".join(typed), " ".join(words)).ratio()
    return max(per_word, whole)


def rank_suggestions(
    query: str, candidates: list[dict[str, Any]], limit: int = 2
) -> list[dict[str, Any]]:
    """The best-matching cars for a possibly misspelled query.

    Ties go to the shorter name, so a base model comes before its variants, and
    then to the newer car. Duplicate display names are shown once.
    """
    scored = []
    for car in candidates:
        name = f"{car['make']} {car['model']}"
        score = name_score(query, name)
        if score >= SUGGEST_MIN_SCORE:
            scored.append((score, name, car))
    scored.sort(key=lambda s: (-s[0], len(s[1]), -(s[2].get("year") or 0)))

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for score, name, car in scored:
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        out.append({**car, "name": name, "score": round(score, 3)})
        if len(out) == limit:
            break
    return out


def suggest_cars(
    query: str,
    limit: int = 2,
    settings: Settings | None = None,
    games: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Car names close to what was typed, from the selected games only."""
    global _suggest_names_cache
    settings = settings or get_settings()
    if _suggest_names_cache is None:
        _suggest_names_cache = fetch_all(
            f"SELECT id, game, make, model, year, car_type FROM {settings.cars_relation}"
            f" WHERE make IS NOT NULL AND model IS NOT NULL ORDER BY game_order, id"
        )
    wanted = set(_games_key(games))
    candidates = [c for c in _suggest_names_cache if c["game"] in wanted]
    return rank_suggestions(query, candidates, limit)


def get_car(car_id: str, settings: Settings | None = None) -> CarResult | None:
    """One car by id.

    Ids from before the multi-game data had no game prefix and were all FH6
    cars, so an unprefixed id is looked up as the FH6 car of that name.
    """
    settings = settings or get_settings()
    columns = ", ".join(SELECT_COLUMNS)
    ids = [car_id]
    if not any(car_id.startswith(g + "-") for g in GAME_IDS):
        ids.append("fh6-" + car_id)
    row = fetch_one(
        f"SELECT {columns} FROM {settings.cars_relation} WHERE id = ANY(%(ids)s)"
        f" ORDER BY id = %(id)s DESC LIMIT 1",
        {"ids": ids, "id": car_id},
    )
    return CarResult.model_validate(row) if row else None


def compare_cars(
    car_ids: list[str], settings: Settings | None = None
) -> list[CarResult]:
    """Fetch several cars, preserving the caller's ordering."""
    settings = settings or get_settings()
    columns = ", ".join(SELECT_COLUMNS)
    rows = fetch_all(
        f"SELECT {columns} FROM {settings.cars_relation} WHERE id = ANY(%(ids)s)",
        {"ids": car_ids},
    )
    by_id = {row["id"]: CarResult.model_validate(row) for row in rows}
    return [by_id[cid] for cid in car_ids if cid in by_id]
