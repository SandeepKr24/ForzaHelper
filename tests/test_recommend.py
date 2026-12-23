"""Race recommendations (recommend.py): the ranking rules and the endpoint."""

from __future__ import annotations

from typing import get_args

import pytest

from forzahelper.models import RaceType
from forzahelper.recommend import RACES, custom_race, explain, rank_cars

from .conftest import requires_db


def car(id: str, **stats) -> dict:
    base = {
        "id": id, "full_name": id, "car_type": "Track Toys", "drivetrain": "RWD", "pi": 700,
        "stat_speed": 5.0, "stat_handling": 5.0, "stat_acceleration": 5.0,
        "stat_launch": 5.0, "stat_braking": 5.0, "stat_offroad": 5.0,
        "hp_per_tonne": 300, "torque_lbft": 300, "weight_lb": 3000,
    }  # fmt: skip
    return {**base, **stats}


def ids(race: str, cars: list[dict], limit: int = 5) -> list[str]:
    return [r["car"]["id"] for r in rank_cars(RACES[race], cars, limit)]


def test_every_race_type_is_defined_and_its_weights_add_up():
    # "custom" is built from the request's own weights, not defined up front.
    assert set(RACES) == set(get_args(RaceType)) - {"custom"}
    for race in RACES.values():
        assert sum(race.weights.values()) == pytest.approx(1)


def test_each_race_prefers_its_own_kind_of_car():
    cars = [
        car("corner", stat_handling=9, stat_braking=9),
        car("rocket", stat_launch=10, stat_acceleration=9, stat_speed=7),
        car("truck", stat_offroad=10, stat_handling=4),
    ]
    assert ids("road", cars)[0] == "corner"
    assert ids("drag", cars)[0] == "rocket"
    assert ids("street", cars)[0] == "rocket"
    assert ids("cross_country", cars)[0] == "truck"


def test_awd_breaks_a_tie_on_dirt_but_not_on_road():
    cars = [car("a-rwd"), car("b-awd", drivetrain="AWD")]
    assert ids("dirt", cars) == ["b-awd", "a-rwd"]
    assert ids("road", cars) == ["a-rwd", "b-awd"]


def test_purpose_built_drift_cars_are_favoured():
    cars = [car("a"), car("b", car_type="Drift Cars"), car("c", full_name="Formula Drift #13")]
    assert ids("drift", cars) == ["b", "c", "a"]


def test_limit_and_empty_class():
    assert len(ids("road", [car(str(i)) for i in range(9)], limit=3)) == 3
    assert ids("road", []) == []


def test_explanation_names_strengths_and_the_trade_off():
    cars = [car("best", stat_handling=9, stat_speed=3), *(car(str(i)) for i in range(9))]
    top = rank_cars(RACES["road"], cars, 1)[0]
    text = explain(RACES["road"], top, len(cars))
    assert text.startswith("Best in class for handling")
    assert text.endswith("Below average for speed.")


@requires_db
@pytest.mark.parametrize("race", get_args(RaceType))
def test_every_race_has_picks_in_every_game(client, race):
    weights = {"w_handling": 5, "w_light": 3} if race == "custom" else {}
    r = client.get("/api/recommendations", params={"race": race, "pi_class": "a", **weights})
    assert r.status_code == 200
    body = r.json()
    assert [g["game"] for g in body["games"]] == ["fh6", "fh5", "fh4"]
    for game in body["games"]:
        assert [p["rank"] for p in game["picks"]] == [1, 2, 3, 4, 5]
        for pick in game["picks"]:
            assert pick["car"]["game"] == game["game"]
            assert pick["car"]["pi_class"] == "A"
            assert pick["reason"]
            if race == "drift":
                assert pick["car"]["drivetrain"] == "RWD"


@requires_db
def test_a_longer_list_starts_with_the_shorter_one(client):
    def picks(limit: int) -> list[str]:
        params = {"race": "road", "pi_class": "A", "games": "fh6", "limit": limit}
        (game,) = client.get("/api/recommendations", params=params).json()["games"]
        return [p["car"]["id"] for p in game["picks"]]

    fifteen = picks(15)
    assert len(fifteen) == 15
    assert picks(5) == fifteen[:5]


@requires_db
def test_fh4_offroad_figures_are_marked_as_borrowed(client):
    r = client.get(
        "/api/recommendations", params={"race": "dirt", "pi_class": "A", "games": "fh4"}
    )
    (game,) = r.json()["games"]
    assert "FH4 has no offroad stat" in game["notes"][0]
    for pick in game["picks"]:
        assert pick["car"]["stat_offroad"] is None
        offroad = next(s for s in pick["stats"] if s["key"] == "offroad")
        assert offroad["source_game"] in ("fh5", "fh6")


@requires_db
def test_class_missing_from_a_game_is_explained(client):
    r = client.get(
        "/api/recommendations",
        params={"race": "road", "pi_class": "R", "games": ["fh6", "fh5"]},
    )
    fh6, fh5 = r.json()["games"]
    assert fh6["picks"]
    assert fh5["picks"] == []
    assert fh5["notes"] == ["FH5 has no cars in class R."]


@requires_db
@pytest.mark.parametrize(
    "params",
    [{"race": "rally", "pi_class": "A"}, {"race": "road"}, {"race": "road", "pi_class": "A", "limit": 16}, {"race": "road", "pi_class": "A", "games": "fh9"}],
)
def test_bad_requests_are_rejected(client, params):
    assert client.get("/api/recommendations", params=params).status_code == 422


def test_touge_prefers_a_light_nimble_car_over_a_heavy_fast_one():
    cars = [
        car("lightweight", stat_handling=8, weight_lb=2000, stat_speed=4),
        car("muscle", stat_handling=7, weight_lb=4200, stat_speed=9),
    ]
    assert ids("touge", cars) == ["lightweight", "muscle"]
    top = rank_cars(RACES["touge"], cars, 1)[0]
    assert "low weight" in explain(RACES["touge"], top, len(cars))


def test_lower_weight_ranks_first_and_heavier_is_below_average():
    cars = [car("a", weight_lb=2000), car("b", weight_lb=3000), car("c", weight_lb=4000)]
    race = custom_race({"light": 1})
    ranked = rank_cars(race, cars, 3)
    assert [r["car"]["id"] for r in ranked] == ["a", "b", "c"]
    assert ranked[0]["standing"]["weight_lb"]["rank"] == 1
    assert ranked[2]["standing"]["weight_lb"]["below_average"]


def test_custom_weights_become_shares_and_are_described():
    race = custom_race({"handling": 3, "light": 1, "speed": 0, "bogus": 9})
    assert race.weights == {"stat_handling": 0.75, "weight_lb": 0.25}
    assert race.needs == "Your own mix: handling 75%, low weight 25%."
    with pytest.raises(ValueError):
        custom_race({"handling": 0})


@requires_db
def test_custom_race_needs_a_weight_and_follows_it(client):
    base = {"race": "custom", "pi_class": "B", "games": "fh6"}
    assert client.get("/api/recommendations", params=base).status_code == 422
    assert client.get("/api/recommendations", params={**base, "w_handling": 11}).status_code == 422
    body = client.get("/api/recommendations", params={**base, "w_light": 10}).json()
    weights = [p["car"]["weight_lb"] for p in body["games"][0]["picks"]]
    assert weights == sorted(weights)
