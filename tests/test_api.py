"""End-to-end tests against the live database and the HTTP layer."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from forzahelper import search
from forzahelper.api import _extractor_dependency, app
from forzahelper.chat.extraction import RuleBasedExtractor
from forzahelper.chat.orchestrator import chat
from forzahelper.db import fetch_one
from forzahelper.interpret import find_relaxations
from forzahelper.models import CarFilters, ChatRequest, SearchRequest, Sort
from forzahelper.search import (
    build_search_sql,
    count_many,
    describe_unknown,
    rows_many,
    search_cars,
    unknown_filter_values,
)

from .conftest import requires_db

pytestmark = requires_db


@pytest.fixture(scope="module")
def client():
    """Client pinned to the deterministic extractor.

    A default `pytest` run must not depend on a configured model, and must not
    spend money on API calls.
    """
    app.dependency_overrides[_extractor_dependency] = RuleBasedExtractor
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


# --------------------------------------------------------------- search layer


def test_exact_numeric_filter():
    response = search_cars(SearchRequest(filters=CarFilters(horsepower_min=1000)))
    assert response.total > 0
    assert all(car.horsepower >= 1000 for car in response.results)


def test_range_filter():
    response = search_cars(
        SearchRequest(filters=CarFilters(year_min=2020, year_max=2022), limit=200)
    )
    assert all(2020 <= car.year <= 2022 for car in response.results)


def test_categorical_filter_matches_case_insensitively():
    lower = search_cars(SearchRequest(filters=CarFilters(drivetrain=["awd"])))
    upper = search_cars(SearchRequest(filters=CarFilters(drivetrain=["AWD"])))
    assert lower.total == upper.total > 0


def test_multiple_filters_combine_as_and():
    response = search_cars(
        SearchRequest(
            filters=CarFilters(
                drivetrain=["AWD"], country=["Japan"], year_min=2015
            ),
            limit=200,
        )
    )
    for car in response.results:
        assert car.drivetrain == "AWD"
        assert car.country == "Japan"
        assert car.year >= 2015


def test_null_rows_excluded_by_default_but_kept_on_request():
    strict = search_cars(SearchRequest(filters=CarFilters(horsepower_min=0)))
    lenient = search_cars(
        SearchRequest(filters=CarFilters(horsepower_min=0, include_unknown=True))
    )
    assert lenient.total > strict.total


def test_excluded_nulls_are_reported_as_a_warning():
    response = search_cars(SearchRequest(filters=CarFilters(drivetrain=["AWD"])))
    assert any("no recorded drivetrain" in w for w in response.warnings)


def test_relevance_ranking_orders_by_horsepower_distance():
    response = search_cars(
        SearchRequest(
            filters=CarFilters(
                horsepower_target=450, horsepower_min=400, horsepower_max=500
            ),
            sort=Sort(field="relevance"),
            limit=10,
        )
    )
    distances = [abs(car.horsepower - 450) for car in response.results]
    assert distances == sorted(distances)


def test_pagination_is_stable_and_non_overlapping():
    base = dict(filters=CarFilters(drivetrain=["RWD"]), sort=Sort(field="price_cr"))
    first = search_cars(SearchRequest(**base, limit=10, offset=0))
    second = search_cars(SearchRequest(**base, limit=10, offset=10))
    assert {c.id for c in first.results}.isdisjoint({c.id for c in second.results})
    assert first.total == second.total


def test_derived_power_to_weight_is_consistent():
    response = search_cars(
        SearchRequest(filters=CarFilters(horsepower_min=500), limit=5)
    )
    for car in response.results:
        expected = car.horsepower / (car.weight_lb / 2204.62)
        assert car.hp_per_tonne == pytest.approx(expected, rel=0.001)


# ----------------------------------------------------------- no-result recovery


def test_no_results_returns_zero_not_a_silent_relaxation():
    response = search_cars(
        SearchRequest(
            filters=CarFilters(
                drivetrain=["FWD"], horsepower_min=2000, price_cr_max=5000
            )
        )
    )
    assert response.total == 0
    assert response.results == []


def test_relaxation_suggests_a_threshold_that_actually_works():
    filters = CarFilters(
        year_min=2015,
        price_cr_max=20000,
        drivetrain=["AWD"],
        horsepower_min=405,
        horsepower_max=495,
    )
    assert search_cars(SearchRequest(filters=filters)).total == 0

    relaxations = find_relaxations(filters, Sort())
    assert relaxations
    for relaxed in relaxations:
        assert relaxed.count > 0
        # Each suggestion is labelled with the single constraint that changed.
        assert relaxed.relaxed_filter
        assert search_cars(SearchRequest(filters=relaxed.filters)).total == relaxed.count


# --------------------------------------------------------------------- chat


def test_chat_end_to_end_matches_the_doc_example():
    response = chat(
        ChatRequest(
            message="I want a car built 2000 or later, under 90k CR, AWD stock, "
            "and around 450 HP.",
            limit=10,
        ),
        extractor=RuleBasedExtractor(),
    )
    assert response.total > 0
    assert response.filters["year_min"] == 2000
    assert response.filters["horsepower_min"] == 405
    assert response.filters["horsepower_max"] == 495
    assert any("405-495" in note for note in response.interpretations)
    for car in response.results:
        assert car.drivetrain == "AWD"
        assert car.year >= 2000
        assert car.price_cr <= 90000


def test_chat_preserves_constraints_across_turns():
    extractor = RuleBasedExtractor()
    first = chat(
        ChatRequest(message="AWD cars under 100k with around 500 hp"), extractor
    )
    second = chat(
        ChatRequest(message="only Japanese cars", conversation=first.conversation),
        extractor,
    )
    assert second.filters["drivetrain"] == ["AWD"]
    assert second.filters["price_cr_max"] == 100000
    assert second.filters["country"] == ["Japan"]
    assert first.kept_filters == {}
    assert second.kept_filters == {
        "drivetrain": ["AWD"], "price_cr_max": 100000,
        "horsepower_min": 450, "horsepower_max": 550,
    }


def test_chat_uses_or_reports_every_word_of_the_about_example():
    extractor = RuleBasedExtractor()
    first = chat(
        ChatRequest(
            message="lightweight realistic Japanese car under 35K credits for a touge"
        ),
        extractor,
    )
    assert first.unused_terms == ["realistic"]
    assert any(n.startswith("Couldn't use: realistic") for n in first.interpretations)
    assert first.results
    for car in first.results:
        assert car.weight_lb <= 2600 and car.price_cr <= 35000
    # Ranked by fit, not by closeness to the budget ceiling.
    prices = [car.price_cr for car in first.results]
    assert prices != sorted(prices, reverse=True)

    second = chat(
        ChatRequest(message="only RWD ones under 2500 lb", conversation=first.conversation),
        extractor,
    )
    assert second.filters["weight_lb_max"] == 2500
    assert second.filters["prefer"] == first.filters["prefer"]
    assert second.unused_terms == []
    assert all(car.drivetrain == "RWD" for car in second.results)


def test_a_challenge_link_search_ranks_by_fit(client):
    # What a challenge link posts: its filters, ranked by its preferences.
    body = {
        "filters": {"games": ["fh6"], "weight_lb_max": 2600, "prefer": ["light"]},
        "sort": {"field": "relevance", "group_by_game": False},
        "limit": 20,
    }
    response = client.post("/api/cars/search", json=body)
    assert response.status_code == 200
    weights = [car["weight_lb"] for car in response.json()["results"]]
    assert weights and weights == sorted(weights)
    body["filters"]["prefer"] = ["realism"]
    assert client.post("/api/cars/search", json=body).status_code == 422


def test_the_garage_filter_returns_only_owned_cars(client):
    owned = [row["id"] for row in client.post(
        "/api/cars/search", json={"filters": {"games": ["fh6"]}, "limit": 3}
    ).json()["results"]]
    body = {"filters": {"ids": owned, "country": None}, "limit": 50}
    response = client.post("/api/cars/search", json=body).json()
    assert sorted(car["id"] for car in response["results"]) == sorted(owned)
    assert response["total"] == len(owned)
    assert client.post("/api/cars/search", json={"filters": {"ids": []}}).json()["total"] == 0


def test_chat_never_sets_the_garage_filter():
    response = chat(ChatRequest(message="Japanese cars"), RuleBasedExtractor())
    assert "ids" not in response.filters


def test_chat_asks_rather_than_guessing_a_threshold():
    response = chat(
        ChatRequest(message="I want something cheap"), RuleBasedExtractor()
    )
    assert response.clarification is not None
    assert "price_cr_max" not in response.filters


# ---------------------------------------------------------------------- HTTP


def test_health(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["database"] == "up"


TOTAL_CARS = 692 + 902 + 753  # FH6 + FH5 + FH4


def test_metadata_car_count_comes_from_the_database(client):
    body = client.get("/api/metadata").json()
    assert body["car_count"] == TOTAL_CARS
    assert {g["id"]: g["count"] for g in body["games"]} == {
        "fh6": 692, "fh5": 902, "fh4": 753,
    }


def test_filters_metadata_is_read_from_data_not_hardcoded(client):
    body = client.get("/api/filters").json()
    assert body["categorical"]["drivetrain"] == ["AWD", "FWD", "RWD"]
    # PI bands are derived per game: FH6 moved every class down by 100 PI.
    bands = {
        (b["game"], b["pi_class"]): (b["pi_min"], b["pi_max"])
        for b in body["pi_class_bands"]
    }
    assert bands[("fh6", "A")] == (601, 700)
    assert 701 <= bands[("fh5", "A")][0] <= bands[("fh5", "A")][1] <= 800
    assert ("fh6", "R") in bands
    assert body["categorical"]["pi_class"][:4] == ["D", "C", "B", "A"]


def test_filters_metadata_is_scoped_to_the_selected_games(client):
    every = client.get("/api/filters").json()
    fh6 = client.get("/api/filters", params={"games": ["fh6"]}).json()
    assert fh6["selected_games"] == ["fh6"]
    assert set(fh6["categorical"]["make"]) < set(every["categorical"]["make"])
    # The selector's counts are for every game, whatever is selected.
    assert fh6["games"] == every["games"]


def test_list_cars_pagination(client):
    body = client.get("/api/cars", params={"limit": 5}).json()
    assert len(body["results"]) == 5
    assert body["pagination"] == {"page": 1, "limit": 5, "total": TOTAL_CARS}


def test_paging_beyond_the_offset_limit_is_a_bad_request(client):
    response = client.get("/api/cars", params={"page": 900})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "BAD_REQUEST"


def test_list_cars_by_game(client):
    body = client.get("/api/cars", params={"limit": 5, "games": ["fh5"]}).json()
    assert body["pagination"]["total"] == 902
    assert {car["game"] for car in body["results"]} == {"fh5"}


def test_car_detail_and_404(client):
    listed = client.get("/api/cars", params={"limit": 1}).json()["results"][0]
    assert client.get(f"/api/cars/{listed['id']}").json()["id"] == listed["id"]

    missing = client.get("/api/cars/no-such-car-1999")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "NOT_FOUND"


def test_accented_names_survive_the_round_trip(client):
    """The 28 repaired rows must come back with their accents intact."""
    hits = client.get("/api/cars", params={"q": "Hurac", "limit": 50}).json()["results"]
    assert hits, "expected Lamborghini Huracan entries"
    assert any("á" in car["full_name"] for car in hits)
    assert not any("�" in car["full_name"] for car in hits)


def test_search_endpoint_error_shape(client):
    response = client.post(
        "/api/cars/search",
        json={"filters": {"horsepower_min": 500, "horsepower_max": 400}},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_FILTER"
    assert "cannot be greater than" in response.json()["error"]["message"]


def test_unknown_filter_field_is_rejected_by_the_api(client):
    response = client.post(
        "/api/cars/search", json={"filters": {"totally_made_up": 1}}
    )
    assert response.status_code == 422


def test_points_returns_every_match_unpaged(client):
    """The map needs the same cars the search finds, all at once."""
    filters = {"games": ["fh6"], "country": ["Japan"], "horsepower_min": 300}
    found = client.post("/api/cars/search", json={"filters": filters, "limit": 1}).json()
    points = client.post("/api/cars/points", json={"filters": filters}).json()
    assert len(points["rows"]) == found["total"] > 1
    cars = [dict(zip(points["fields"], row, strict=True)) for row in points["rows"]]
    assert all(c["game"] == "fh6" and c["horsepower"] >= 300 for c in cars)


def test_limit_is_enforced(client):
    response = client.post("/api/cars/search", json={"filters": {}, "limit": 5000})
    assert response.status_code == 422


def test_compare_preserves_order_and_reports_missing(client):
    listed = client.get("/api/cars", params={"limit": 3}).json()["results"]
    ids = [car["id"] for car in listed]
    body = client.post(
        "/api/compare", json={"car_ids": [*ids, "does-not-exist-0000"]}
    ).json()
    assert [car["id"] for car in body["results"]] == ids
    assert body["missing_ids"] == ["does-not-exist-0000"]


def test_chat_endpoint_returns_structured_rows_not_prose(client):
    body = client.post(
        "/api/chat", json={"message": "AWD cars under 90k with around 450 hp"}
    ).json()
    assert isinstance(body["results"], list)
    assert body["filters"]["drivetrain"] == ["AWD"]
    assert body["interpretations"]
    # The frontend must be able to ignore the prose entirely.
    assert body["conversation"]["active_filters"]["price_cr_max"] == 90000


# ------------------------------------------------------- round-trip batching
#
# Every statement costs ~110ms of network and under a millisecond of database
# work, so these guard the batching that keeps the statement count down.


def test_search_returns_the_total_without_a_second_query():
    """count(*) OVER () must give the same total as a separate count."""
    request = SearchRequest(filters=CarFilters(drivetrain=["AWD"]), limit=5)
    response = search_cars(request)
    _, count_sql, params = build_search_sql(request)

    assert response.count == 5
    assert response.total == int(fetch_one(count_sql, params)["total"])


def test_paging_past_the_end_still_reports_the_total():
    response = search_cars(SearchRequest(filters=CarFilters(), limit=10, offset=5000))
    assert response.count == 0
    assert response.total == TOTAL_CARS


def test_count_many_matches_individual_counts():
    sets = [
        CarFilters(drivetrain=["AWD"]),
        CarFilters(country=["Japan"], year_min=2015),
        CarFilters(horsepower_min=1000),
        CarFilters(make=["Nothing Real"]),
    ]
    batched = count_many(sets)
    individual = [search_cars(SearchRequest(filters=f, limit=1)).total for f in sets]
    assert batched == individual


def test_rows_many_keeps_each_filter_sets_rows_separate():
    sets = [CarFilters(country=["Japan"]), CarFilters(country=["Italy"])]
    japan, italy = rows_many(sets, Sort(field="pi", direction="desc"), limit=3)

    assert len(japan) == 3 and len(italy) == 3
    assert all(c.country == "Japan" for c in japan)
    assert all(c.country == "Italy" for c in italy)
    # Ordering is applied per branch, not across the union.
    assert [c.pi for c in japan] == sorted((c.pi for c in japan), reverse=True)


def test_filter_metadata_is_one_query(monkeypatch):
    """Regression: this was eleven round trips on the page's first load."""
    search.reset_caches()
    calls = []

    def counted(sql, params=None):
        calls.append(sql)
        return fetch_one(sql, params)

    monkeypatch.setattr(search, "fetch_one", counted)
    metadata = search.filter_metadata()

    assert len(calls) == 1
    assert len(metadata["categorical"]["make"]) == 161
    assert metadata["categorical"]["drivetrain"] == ["AWD", "FWD", "RWD"]
    assert metadata["ranges"]["price_cr"]["max"] == 143_000_000
    assert metadata["null_counts"]["drivetrain"] == 10


# ------------------------------------------------- values absent from the data
#
# A request naming something the dataset has never heard of must not come back
# as though it were satisfied.


def test_unknown_values_are_detected():
    unknown = unknown_filter_values(
        CarFilters(
            games=["fh6"],
            country=["India", "Japan"],
            make=["Tesla"],
            drivetrain=["AWD"],
        )
    )
    assert unknown == {"country": ["India"], "make": ["Tesla"]}


def test_unknown_values_are_judged_against_the_selected_games():
    # FH4 has one Indian car; FH6 has none.
    assert unknown_filter_values(CarFilters(country=["India"])) == {}
    fh6 = CarFilters(games=["fh6"], country=["India"])
    reasons = describe_unknown(unknown_filter_values(fh6), fh6.games)
    assert reasons == ["FH6 contains no cars from India. FH4 does."]


def test_known_values_are_not_flagged():
    filters = CarFilters(
        country=["Japan"], make=["Audi"], drivetrain=["AWD"], pi_class=["S1"]
    )
    assert unknown_filter_values(filters) == {}


def test_unknown_values_are_matched_accent_insensitively():
    # "Coupe" exists only as "Coupé"; it must not be reported as absent.
    assert unknown_filter_values(CarFilters(model=["M4 Coupe"])) == {}


def test_search_warns_about_values_the_data_lacks():
    response = search_cars(
        SearchRequest(
            filters=CarFilters(games=["fh6"], country=["India"], price_cr_min=10000)
        )
    )
    assert response.total == 0
    assert any("no cars from India" in w for w in response.warnings)


def test_chat_says_no_eligible_cars_for_an_absent_value():
    class _Stub:
        """Stands in for a model that kept the unfamiliar value, as instructed."""

        def extract(self, message, current):
            return CarFilters(country=["India"], price_cr_min=10000)

    response = chat(
        ChatRequest(
            message="Indian cars above 10k credits",
            conversation={"active_filters": {"games": ["fh6"]}},
        ),
        _Stub(),
    )

    assert response.total == 0
    assert response.message.startswith("No eligible cars found.")
    assert "no cars from India" in response.message
    # The reason is structured too, not only in the prose.
    assert any("India" in note for note in response.interpretations)


def test_a_satisfiable_request_is_unaffected():
    class _Stub:
        def extract(self, message, current):
            return CarFilters(country=["Japan"], drivetrain=["AWD"])

    response = chat(ChatRequest(message="Japanese AWD cars"), _Stub())
    assert response.total > 0
    assert "No eligible cars" not in response.message
    assert not any("contains no" in note for note in response.interpretations)


# ------------------------------------------------------------- several games


def test_grouped_results_keep_each_games_cars_together():
    response = search_cars(
        SearchRequest(
            filters=CarFilters(games=["fh4", "fh6", "fh5"], make=["Audi"]),
            sort=Sort(field="horsepower", direction="desc"),
            limit=200,
        )
    )
    games = [car.game for car in response.results]
    # FH6, then FH5, then FH4, whatever order they were asked in.
    assert games == sorted(games, key=["fh6", "fh5", "fh4"].index)
    for game in ("fh6", "fh5", "fh4"):
        hp = [c.horsepower for c in response.results if c.game == game and c.horsepower]
        assert hp == sorted(hp, reverse=True)
    assert set(response.game_totals) == {"fh6", "fh5", "fh4"}


def test_ungrouped_results_mix_games_in_one_sort():
    response = search_cars(
        SearchRequest(
            filters=CarFilters(games=["fh6", "fh5"], make=["Audi"]),
            sort=Sort(field="horsepower", direction="desc", group_by_game=False),
            limit=200,
        )
    )
    hp = [c.horsepower for c in response.results if c.horsepower]
    assert hp == sorted(hp, reverse=True)
    assert len({c.game for c in response.results[:20]}) == 2


def test_pi_filter_across_pi_scales_warns():
    mixed = search_cars(
        SearchRequest(filters=CarFilters(games=["fh6", "fh5"], pi_min=700), limit=1)
    )
    same_scale = search_cars(
        SearchRequest(filters=CarFilters(games=["fh5", "fh4"], pi_min=700), limit=1)
    )
    assert any("PI class is not comparable across titles" in w for w in mixed.warnings)
    assert not any("PI class is not comparable" in w for w in same_scale.warnings)


def test_pi_sort_warns_only_when_games_are_mixed_into_one_list():
    def warned(group):
        response = search_cars(
            SearchRequest(
                filters=CarFilters(games=["fh6", "fh5"]),
                sort=Sort(field="pi", direction="desc", group_by_game=group),
                limit=1,
            )
        )
        return any("PI class is not comparable" in w for w in response.warnings)

    assert not warned(True)
    assert warned(False)


def test_car_detail_lists_the_same_car_in_other_games(client):
    body = client.get("/api/cars/fh6-audi-rs-6-2003").json()
    assert body["game"] == "fh6"
    assert [o["id"] for o in body["also_in"]] == [
        "fh5-audi-rs-6-2003",
        "fh4-audi-rs-6-2003",
    ]


def test_also_in_says_how_the_other_game_lists_the_car(client):
    # FH6 lists the Zonda R as 2009; FH5 and FH4 list the same car as 2010.
    body = client.get("/api/cars/fh6-pagani-zonda-r-2009").json()
    assert [(o["id"], o["year"], o["full_name"]) for o in body["also_in"]] == [
        ("fh5-pagani-zonda-r-2010", 2010, "Pagani Zonda R"),
        ("fh4-pagani-zonda-r-2010", 2010, "Pagani Zonda R"),
    ]


def test_old_unprefixed_ids_resolve_to_the_fh6_car(client):
    body = client.get("/api/cars/audi-rs-6-2003").json()
    assert body["id"] == "fh6-audi-rs-6-2003"


def test_compare_works_across_games(client):
    body = client.post(
        "/api/compare",
        json={"car_ids": ["fh6-audi-rs-6-2003", "fh4-audi-rs-6-2003"]},
    ).json()
    assert [c["game"] for c in body["results"]] == ["fh6", "fh4"]


def test_suggestions_come_from_the_selected_games_only(client):
    fh6 = client.get("/api/cars/suggest", params={"q": "audi rs", "games": ["fh6"], "limit": 5}).json()
    assert fh6["suggestions"]
    assert {s["game"] for s in fh6["suggestions"]} == {"fh6"}


def test_chat_switches_to_the_games_a_message_names(client):
    body = client.post(
        "/api/chat",
        json={
            "message": "FH5 AWD cars under 100k",
            "conversation": {"active_filters": {"games": ["fh6"]}},
        },
    ).json()
    assert body["filters"]["games"] == ["fh5"]
    assert body["conversation"]["active_filters"]["games"] == ["fh5"]
    assert {car["game"] for car in body["results"]} == {"fh5"}
    assert any("FH5" in note for note in body["interpretations"])


def test_chat_keeps_the_selection_when_no_game_is_named(client):
    body = client.post(
        "/api/chat",
        json={
            "message": "AWD cars under 100k",
            "conversation": {"active_filters": {"games": ["fh6", "fh4"]}},
        },
    ).json()
    assert body["filters"]["games"] == ["fh6", "fh4"]
    assert {car["game"] for car in body["results"]} <= {"fh6", "fh4"}
