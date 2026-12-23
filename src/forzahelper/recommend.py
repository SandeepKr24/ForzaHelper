"""Car recommendations for a type of race and a performance class.

Deterministic, like the search: each race type weighs the stock stats that
matter for it, and every car is scored against the cars of the same class in
the same game. Games are always ranked apart, because a class covers different
PI in FH6 than in FH5 and FH4.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .config import Settings, get_settings
from .db import fetch_all
from .games import BY_ID, GAME_IDS, labels, ordered
from .models import (
    CarFilters,
    GameRecommendations,
    RaceType,
    Recommendation,
    RecommendationResponse,
    RecommendedStat,
)
from .search import build_where, compare_cars


@dataclass(frozen=True)
class Race:
    label: str
    # What the race asks of a car, shown above the picks.
    needs: str
    # Column -> share of the score. The shares add up to 1.
    weights: dict[str, float]
    # Added to the score of an AWD car, where the stats alone undersell grip.
    awd_bonus: float = 0.0
    # Only cars with this drivetrain are considered.
    drivetrain: str | None = None
    # Added to the score of a car built for drifting.
    drift_bonus: float = 0.0


RACES: dict[str, Race] = {
    "road": Race(
        "Road",
        "Corners decide it, so handling counts most, then braking, speed and acceleration.",
        {
            "stat_handling": 0.40,
            "stat_braking": 0.20,
            "stat_speed": 0.20,
            "stat_acceleration": 0.20,
        },
    ),
    "dirt": Race(
        "Dirt",
        "Loose ground, so offroad grip counts most, then handling and acceleration. AWD gets a small bonus.",
        {
            "stat_offroad": 0.40,
            "stat_handling": 0.25,
            "stat_acceleration": 0.25,
            "stat_launch": 0.10,
        },
        awd_bonus=0.08,
    ),
    "cross_country": Race(
        "Cross Country",
        "Open country and jumps, so offroad grip counts for well over half. AWD gets a small bonus.",
        {
            "stat_offroad": 0.65,
            "stat_acceleration": 0.15,
            "stat_speed": 0.10,
            "stat_handling": 0.10,
        },
        awd_bonus=0.08,
    ),
    "drag": Race(
        "Drag",
        "A straight line, so launch and acceleration count most, then speed and power-to-weight.",
        {
            "stat_acceleration": 0.35,
            "stat_launch": 0.30,
            "stat_speed": 0.20,
            "hp_per_tonne": 0.15,
        },
    ),
    "drift": Race(
        "Drift",
        "Rear-wheel drive only. Handling controls the slide, power-to-weight and torque keep it going. Cars built for drifting get a bonus.",
        {"stat_handling": 0.45, "hp_per_tonne": 0.35, "torque_lbft": 0.20},
        drivetrain="RWD",
        drift_bonus=0.25,
    ),
    "touge": Race(
        "Touge",
        "Tight mountain roads, so handling counts most, then low weight, braking and acceleration. Top speed hardly matters.",
        {
            "stat_handling": 0.35,
            "weight_lb": 0.25,
            "stat_braking": 0.20,
            "stat_acceleration": 0.15,
            "stat_speed": 0.05,
        },
    ),
    "street": Race(
        "Street",
        "Fast public roads, so speed and acceleration count most, then handling and braking.",
        {
            "stat_speed": 0.30,
            "stat_acceleration": 0.30,
            "stat_handling": 0.25,
            "stat_braking": 0.15,
        },
    ),
}

_NAMES = {
    "stat_speed": "speed",
    "stat_handling": "handling",
    "stat_acceleration": "acceleration",
    "stat_launch": "launch",
    "stat_braking": "braking",
    "stat_offroad": "offroad",
    "hp_per_tonne": "power-to-weight",
    "torque_lbft": "torque",
    "weight_lb": "low weight",
}

# Columns where less is better: a lighter car scores higher.
_LOWER_IS_BETTER = frozenset({"weight_lb"})

# What a custom race can weigh: the name in the request -> the column.
CUSTOM_STATS: dict[str, str] = {
    "speed": "stat_speed",
    "handling": "stat_handling",
    "acceleration": "stat_acceleration",
    "launch": "stat_launch",
    "braking": "stat_braking",
    "offroad": "stat_offroad",
    "power": "hp_per_tonne",
    "light": "weight_lb",
}


def custom_race(weights: dict[str, int]) -> Race:
    """A race from the user's own stat weights, as shares of 1.

    `weights` maps CUSTOM_STATS names to whole numbers; zero leaves a stat out.
    At least one must be above zero.
    """
    picked = {k: v for k, v in weights.items() if k in CUSTOM_STATS and v > 0}
    if not picked:
        raise ValueError("a custom race needs at least one stat weighted above zero")
    total = sum(picked.values())
    shares = {CUSTOM_STATS[k]: v / total for k, v in picked.items()}
    order = sorted(shares, key=lambda k: -shares[k])
    mix = ", ".join(f"{_NAMES[k]} {round(100 * shares[k])}%" for k in order)
    return Race("Custom", f"Your own mix: {mix}.", {k: shares[k] for k in order})

# A stat this near the top of the class is worth naming as a strength.
_STRENGTH_PCT = 25


def _candidates_sql(
    race: Race, pi_class: str, games: list[str], settings: Settings
) -> tuple[str, dict[str, Any]]:
    """Every car of the class in the selected games, with the stats scored.

    FH4 has no offroad stat, so its cars take the figure of the same car in
    FH5, or else FH6. A car in neither keeps none.
    """
    relation = settings.cars_relation
    clauses, params = build_where(CarFilters(games=games, pi_class=[pi_class]))
    columns = ["id", "game", "full_name", "car_type", "drivetrain", "pi", *race.weights]
    borrowed = ""
    if "stat_offroad" in race.weights:
        borrowed = (
            f", (SELECT json_build_array(o.stat_offroad, o.game) FROM {relation} o"
            f" WHERE c.stat_offroad IS NULL AND o.car_key = c.car_key"
            f" AND o.stat_offroad IS NOT NULL"
            f" ORDER BY o.game = 'fh5' DESC LIMIT 1) AS borrowed_offroad"
        )
    return (
        f"SELECT {', '.join(columns)}{borrowed} FROM {relation} c"
        f" WHERE {' AND '.join(clauses)}",
        params,
    )


def _is_drift_car(car: dict[str, Any]) -> bool:
    # FH4 files its Formula Drift cars under Extreme Track Toys.
    return car["car_type"] == "Drift Cars" or "drift" in car["full_name"].lower()


def rank_cars(race: Race, cars: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """The best `limit` cars of one game's class, each with score and standing.

    A stat is scaled between the lowest and highest value in `cars`, so a lead
    of three points counts for more than a lead of a tenth. `cars` must have
    every stat the race weighs.
    """
    if not cars:
        return []
    values = {k: [float(c[k]) for c in cars] for k in race.weights}
    ranked = []
    for car in cars:
        score, standing = 0.0, {}
        for key, weight in race.weights.items():
            value, pool = float(car[key]), values[key]
            lo, hi = min(pool), max(pool)
            lower = key in _LOWER_IS_BETTER
            if hi > lo:
                scaled = (hi - value if lower else value - lo) / (hi - lo)
            else:
                scaled = 0.5
            score += weight * scaled
            mean = sum(pool) / len(pool)
            standing[key] = {
                "rank": 1 + sum((v < value) if lower else (v > value) for v in pool),
                "below_average": value > mean if lower else value < mean,
            }
        if car["drivetrain"] == "AWD":
            score += race.awd_bonus
        if race.drift_bonus and _is_drift_car(car):
            score += race.drift_bonus
        ranked.append({"car": car, "score": score, "standing": standing})
    ranked.sort(key=lambda r: (-r["score"], -(r["car"]["pi"] or 0), r["car"]["id"]))
    return ranked[:limit]


def _join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def explain(race: Race, pick: dict[str, Any], pool_size: int) -> str:
    """Why this car: its strongest relevant stats, then what it gives up."""
    car, standing = pick["car"], pick["standing"]

    def top_pct(key: str) -> int:
        return math.ceil(100 * standing[key]["rank"] / pool_size)

    # The stats that matter most to the race come first.
    by_weight = sorted(race.weights, key=lambda k: -race.weights[k])
    strong = [
        k for k in by_weight if standing[k]["rank"] == 1 or top_pct(k) <= _STRENGTH_PCT
    ]
    best = [_NAMES[k] for k in strong if standing[k]["rank"] == 1]
    rest = [f"top {top_pct(k)}% for {_NAMES[k]}" for k in strong if standing[k]["rank"] > 1]
    # Drift only ranks RWD cars, so its standings are among those.
    group = f"of the {race.drivetrain} cars" if race.drivetrain else "in class"
    phrases = ([f"best {group} for {_join(best)}"] if best else []) + rest
    text = ", ".join(phrases[:3]) if phrases else "a good balance of the stats this race needs"
    sentences = [text[0].upper() + text[1:] + "."]

    if race.awd_bonus and car["drivetrain"] == "AWD":
        sentences.append("AWD adds grip on loose ground.")
    if race.drift_bonus and _is_drift_car(car):
        sentences.append("Built for drifting.")
    weak = [_NAMES[k] for k in by_weight if standing[k]["below_average"]]
    if weak:
        sentences.append(f"Below average for {_join(weak)}.")
    return " ".join(sentences)


def recommend_cars(
    race_type: RaceType,
    pi_class: str,
    games: list[str] | None = None,
    limit: int = 5,
    settings: Settings | None = None,
    weights: dict[str, int] | None = None,
) -> RecommendationResponse:
    """The best stock cars for a race, per selected game (all when omitted).

    A "custom" race is scored by `weights` (see custom_race); the others ignore it.
    """
    settings = settings or get_settings()
    race = custom_race(weights or {}) if race_type == "custom" else RACES[race_type]
    pi_class = pi_class.strip().upper()
    selected = ordered(games) if games else list(GAME_IDS)
    sql, params = _candidates_sql(race, pi_class, selected, settings)

    pools: dict[str, list[dict[str, Any]]] = {g: [] for g in selected}
    for row in fetch_all(sql, params):
        borrowed = row.pop("borrowed_offroad", None)
        if borrowed:
            row["stat_offroad"], row["offroad_from"] = borrowed
        pools[row["game"]].append(row)

    ranked: dict[str, list[dict[str, Any]]] = {}
    rated: dict[str, int] = {}
    notes: dict[str, list[str]] = {}
    for game, in_class in pools.items():
        name = BY_ID[game].label
        eligible = [
            c for c in in_class if race.drivetrain in (None, c["drivetrain"])
        ]
        cars = [c for c in eligible if all(c[k] is not None for k in race.weights)]
        rated[game] = len(cars)
        ranked[game] = rank_cars(race, cars, limit)

        notes[game] = []
        if not in_class:
            notes[game].append(f"{name} has no cars in class {pi_class}.")
        elif not eligible:
            notes[game].append(f"{name} has no {race.drivetrain} cars in class {pi_class}.")
        sources = {c["offroad_from"] for c in cars if c.get("offroad_from")}
        if sources:
            notes[game].append(
                f"{name} has no offroad stat, so these use the same car's figure from"
                f" {labels(sources).replace(' and ', ' or ')}."
            )
        missing = len(eligible) - len(cars)
        if missing:
            notes[game].append(
                f"{missing} car{'' if missing == 1 else 's'} left out for lack of a stat."
            )

    # Ranked on a few columns, so only the picks are fetched in full.
    ids = [r["car"]["id"] for picks in ranked.values() for r in picks]
    full = {car.id: car for car in compare_cars(ids, settings)} if ids else {}

    return RecommendationResponse(
        race=race_type,
        race_label=race.label,
        needs=race.needs,
        pi_class=pi_class,
        games=[
            GameRecommendations(
                game=game,
                game_label=BY_ID[game].label,
                game_name=BY_ID[game].name,
                pool=rated[game],
                notes=notes[game],
                picks=[
                    Recommendation(
                        rank=i,
                        reason=explain(race, r, rated[game]),
                        stats=[
                            RecommendedStat(
                                key=k.removeprefix("stat_"),
                                value=r["car"][k],
                                source_game=r["car"].get("offroad_from")
                                if k == "stat_offroad"
                                else None,
                            )
                            for k in race.weights
                            if k.startswith("stat_")
                        ],
                        car=full[r["car"]["id"]],
                    )
                    for i, r in enumerate(picks, 1)
                    if r["car"]["id"] in full
                ],
            )
            for game, picks in ranked.items()
        ],
    )
