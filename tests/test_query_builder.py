"""Query construction: parameterisation, whitelisting, null handling.

These run without a database -- they inspect the generated SQL and params.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from forzahelper import config
from forzahelper.models import CarFilters, SearchRequest, Sort
from forzahelper.search import build_order_by, build_search_sql, build_where, fold


def test_no_filters_produces_no_where_clause():
    clauses, params = build_where(CarFilters())
    assert clauses == []
    assert params == {}


def test_range_filters_are_parameterised():
    clauses, params = build_where(CarFilters(year_min=2000, price_cr_max=90000))
    assert "year >= %(year_min)s" in clauses
    assert "price_cr <= %(price_cr_max)s" in clauses
    assert params == {"year_min": 2000, "price_cr_max": 90000}


def test_categorical_filter_is_case_insensitive_and_bound():
    clauses, params = build_where(CarFilters(drivetrain=["awd", " RWD "]))
    assert "lower(drivetrain) = ANY(%(drivetrain)s)" in clauses
    assert params["drivetrain"] == ["awd", "rwd"]


def test_values_never_appear_inline_in_sql():
    request = SearchRequest(
        filters=CarFilters(
            year_min=2001,
            price_cr_max=91234,
            drivetrain=["AWD"],
            make=["Audi"],
            query="RS 6",
        )
    )
    sql, count_sql, params = build_search_sql(request)
    for literal in ("2001", "91234", "AWD", "Audi", "RS 6"):
        assert literal not in sql
        assert literal not in count_sql
    assert params["year_min"] == 2001
    assert params["make"] == ["audi"]


def test_null_rows_are_excluded_by_default():
    """An unknown value must not be shown as satisfying a constraint."""
    clauses, _ = build_where(CarFilters(horsepower_min=400))
    assert clauses == ["horsepower >= %(horsepower_min)s"]
    assert "IS NULL" not in clauses[0]


def test_include_unknown_keeps_null_rows():
    clauses, _ = build_where(CarFilters(horsepower_min=400, include_unknown=True))
    assert clauses == ["(horsepower IS NULL OR horsepower >= %(horsepower_min)s)"]


def test_relevance_sort_ranks_by_horsepower_distance_then_fit():
    order = build_order_by(
        Sort(field="relevance", group_by_game=False),
        CarFilters(horsepower_target=450, price_cr_max=90000, prefer=["handling", "light"]),
    )
    assert order.startswith("abs(horsepower - %(horsepower_target)s) ASC")
    assert "stat_handling" in order and "weight_lb" in order
    assert order.index("stat_handling") < order.index("pi DESC")
    assert order.endswith("id ASC")  # deterministic tiebreak for stable paging


def test_a_budget_is_a_ceiling_not_a_ranking():
    # Ranking towards the ceiling put the most expensive cars first.
    order = build_order_by(Sort(field="relevance"), CarFilters(price_cr_max=35000))
    assert "price_cr" not in order


def test_explicit_sort_puts_nulls_last_in_both_directions():
    for direction in ("asc", "desc"):
        order = build_order_by(
            Sort(field="price_cr", direction=direction), CarFilters()
        )
        assert "NULLS LAST" in order


def test_sort_field_is_whitelisted():
    with pytest.raises(ValidationError):
        Sort(field="price_cr; DROP TABLE cars")


def test_unknown_filter_field_is_rejected():
    with pytest.raises(ValidationError):
        CarFilters(pi_clas=["A"])  # typo must not be silently ignored


def test_inverted_range_is_rejected():
    with pytest.raises(ValidationError, match="cannot be greater than"):
        CarFilters(price_cr_min=90000, price_cr_max=1000)


def test_limit_is_capped_by_settings():
    request = SearchRequest(filters=CarFilters(), limit=200)
    _, _, params = build_search_sql(request)
    assert params["limit"] <= 200


def test_active_reports_only_set_filters():
    filters = CarFilters(year_min=2000, drivetrain=["AWD"])
    assert filters.active() == {"year_min": 2000, "drivetrain": ["AWD"]}


# --------------------------------------------------------------- accent folding


@pytest.mark.parametrize(
    "typed,expected",
    [
        ("Huracan", "Huracan"),
        ("Huracán", "Huracan"),
        ("Coupé", "Coupe"),
        ("Murciélago", "Murcielago"),
        ("Mégane", "Megane"),
        ("Sián", "Sian"),
        # Accents beyond those present in the data are stripped too.
        ("Citroën", "Citroen"),
        ("Škoda", "Skoda"),
        # Typographic quotes normalise to a plain apostrophe.
        ("‘The Performance Truck’", "'The Performance Truck'"),
        ("plain ascii", "plain ascii"),
    ],
)
def test_fold_strips_accents_from_user_input(typed, expected):
    assert fold(typed) == expected


def test_query_is_folded_on_both_sides():
    _, params = build_where(CarFilters(query="Huracán"))
    assert params["query"] == "%Huracan%"


def test_accented_columns_are_compared_folded():
    clauses, params = build_where(CarFilters(model=["M4 Coupé"]))
    assert clauses == ["lower(translate(model, %(fold_from)s, %(fold_to)s)) = ANY(%(model)s)"]
    assert params["model"] == ["m4 coupe"]


def test_ascii_only_columns_skip_the_fold():
    """Folding costs nothing here, so columns without accents stay simple."""
    clauses, params = build_where(CarFilters(country=["Japan"]))
    assert clauses == ["lower(country) = ANY(%(country)s)"]
    assert "fold_from" not in params


# ------------------------------------------------------------------ settings


def test_bare_environment_variables_configure_the_database(monkeypatch, tmp_path):
    """Vercel imports these names from .env.example; they must work there.

    The deployed app has no .env file, so the bare keys have to be read from
    real environment variables.
    """
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / "absent.env")
    for key, value in {
        "host": "db.example.com",
        "port": "6543",
        "database": "postgres",
        "user": "postgres.abc",
        "password": "s3cret",
    }.items():
        monkeypatch.setenv(key, value)

    settings = config.Settings()
    assert settings.db_host == "db.example.com"
    assert settings.db_port == 6543
    assert settings.db_user == "postgres.abc"
    assert "password=s3cret" in settings.conninfo


def test_a_stray_bare_user_variable_is_ignored(monkeypatch, tmp_path):
    """"user" alone is a plausible system variable and must not be trusted."""
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / "absent.env")
    monkeypatch.setenv("user", "some-login-name")

    assert config.Settings().db_user == ""


def test_prefixed_variables_win_over_bare_ones(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / "absent.env")
    monkeypatch.setenv("host", "bare.example.com")
    monkeypatch.setenv("password", "bare")
    monkeypatch.setenv("FH_DB_HOST", "prefixed.example.com")

    assert config.Settings().db_host == "prefixed.example.com"


# ------------------------------------------------------------------- games


def test_games_filter_is_a_bound_parameter_in_display_order():
    filters = CarFilters(games=["FH4", "fh6", "fh4"])
    assert filters.games == ["fh6", "fh4"]
    clauses, params = build_where(filters)
    assert "game = ANY(%(games)s)" in clauses
    assert params["games"] == ["fh6", "fh4"]


def test_include_unknown_never_loosens_the_game_filter():
    clauses, _ = build_where(CarFilters(games=["fh5"], include_unknown=True))
    assert clauses == ["game = ANY(%(games)s)"]


def test_unknown_game_is_rejected():
    with pytest.raises(ValueError):
        CarFilters(games=["fh3"])
    with pytest.raises(ValueError):
        CarFilters(games=[])


def test_grouping_puts_the_game_first_in_every_sort():
    for sort in (Sort(field="relevance"), Sort(field="horsepower", direction="desc")):
        assert build_order_by(sort, CarFilters()).startswith("game_order ASC, ")
    ungrouped = build_order_by(Sort(field="pi", group_by_game=False), CarFilters())
    assert ungrouped == "pi ASC NULLS LAST, id ASC"


def test_the_game_selection_is_not_a_constraint():
    assert CarFilters(games=["fh6"]).constraints() == {}
    assert CarFilters(games=["fh6"]).active() == {"games": ["fh6"]}


def test_garage_ids_filter_matches_only_those_cars():
    clauses, params = build_where(CarFilters(ids=["fh6-mazda-mx-5-2016"]))
    assert "id = ANY(%(ids)s)" in clauses
    assert params["ids"] == ["fh6-mazda-mx-5-2016"]


def test_an_empty_garage_still_filters():
    # No owned cars means no car matches, not every car.
    clauses, params = build_where(CarFilters(ids=[]))
    assert "id = ANY(%(ids)s)" in clauses and params["ids"] == []


def test_garage_ids_are_validated():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        CarFilters(ids=["x'; DROP TABLE cars; --"])
