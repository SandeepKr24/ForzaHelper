"""Constraint extraction, tolerance policy, and malformed LLM output."""

from __future__ import annotations

import pytest

from forzahelper.chat.extraction import LangChainExtractor, RuleBasedExtractor, kept_filters
from forzahelper.config import Settings
from forzahelper.games import games_named
from forzahelper.interpret import apply_tolerance
from forzahelper.models import CarFilters


@pytest.fixture
def extractor():
    return RuleBasedExtractor()


def test_doc_example_request(extractor):
    filters = extractor.extract(
        "I want a car built 2000 or later, under 90k CR, AWD stock, "
        "and around 450 HP.",
        CarFilters(),
    )
    assert filters.year_min == 2000
    assert filters.price_cr_max == 90000
    assert filters.drivetrain == ["AWD"]
    assert filters.horsepower_target == 450
    # "around" must not become an exact match.
    assert filters.horsepower_min is None
    assert filters.horsepower_max is None


def test_follow_up_narrows_rather_than_replaces(extractor):
    """The second message modifies the existing constraints."""
    first = extractor.extract("Find AWD cars under 100k with around 500 hp.", CarFilters())
    second = extractor.extract("What about only Japanese cars?", first)

    assert second.country == ["Japan"]
    assert second.price_cr_max == 100000
    assert second.drivetrain == ["AWD"]
    assert second.horsepower_target == 500


def test_reset_clears_previous_constraints(extractor):
    first = extractor.extract("AWD cars under 100k", CarFilters())
    second = extractor.extract("start over, show me S1 class cars", first)
    assert second.price_cr_max is None
    assert second.drivetrain is None
    assert second.pi_class == ["S1"]


def test_vague_words_do_not_invent_thresholds(extractor):
    """Never silently assume a CR value."""
    filters = extractor.extract("something cheap and fast", CarFilters())
    assert filters.active() == {}


@pytest.mark.parametrize(
    "message,expected",
    [
        ("rear wheel drive only", ["RWD"]),
        ("front-wheel drive hatchbacks", ["FWD"]),
        ("4wd please", ["AWD"]),
        ("quattro", ["AWD"]),
    ],
)
def test_drivetrain_synonyms(extractor, message, expected):
    assert extractor.extract(message, CarFilters()).drivetrain == expected


@pytest.mark.parametrize(
    "message,expected",
    [
        ("japanese cars", ["Japan"]),
        ("jdm legends", ["Japan"]),
        ("german or italian", ["Germany", "Italy"]),
        ("british classics", ["UK"]),
    ],
)
def test_country_synonyms(extractor, message, expected):
    assert extractor.extract(message, CarFilters()).country == expected


@pytest.mark.parametrize(
    "message,lo,hi",
    [
        ("between 300 and 400 hp", 300, 400),
        ("at least 600 horsepower", 600, None),
        ("under 200 hp", None, 200),
    ],
)
def test_explicit_horsepower_bounds(extractor, message, lo, hi):
    filters = extractor.extract(message, CarFilters())
    assert filters.horsepower_min == lo
    assert filters.horsepower_max == hi
    assert filters.horsepower_target is None


def test_price_suffixes(extractor):
    assert extractor.extract("under 90k", CarFilters()).price_cr_max == 90000
    assert extractor.extract("under 1.5m", CarFilters()).price_cr_max == 1_500_000


# ------------------------------------------------------------------ tolerance


def test_around_expands_to_ten_percent():
    filters, notes = apply_tolerance(CarFilters(horsepower_target=450))
    assert (filters.horsepower_min, filters.horsepower_max) == (405, 495)
    assert notes == ["Around 450 HP was interpreted as 405-495 HP (+/-10%)."]


def test_tolerance_is_announced_not_silent():
    _, notes = apply_tolerance(CarFilters(horsepower_target=500))
    assert notes and "450-550" in notes[0]


def test_explicit_bounds_win_over_target():
    filters, notes = apply_tolerance(
        CarFilters(horsepower_target=450, horsepower_min=440, horsepower_max=460)
    )
    assert (filters.horsepower_min, filters.horsepower_max) == (440, 460)
    assert "ranking preference" in notes[0]


def test_minimum_absolute_tolerance_applies_to_small_targets():
    """10% of 20 HP is 2 HP, which is uselessly narrow."""
    settings = Settings(default_tolerance_pct=0.10, min_tolerance_abs=5.0)
    filters, _ = apply_tolerance(CarFilters(horsepower_target=20), settings)
    assert (filters.horsepower_min, filters.horsepower_max) == (15, 25)


def test_tolerance_never_produces_negative_horsepower():
    settings = Settings(default_tolerance_pct=0.10, min_tolerance_abs=50.0)
    filters, _ = apply_tolerance(CarFilters(horsepower_target=10), settings)
    assert filters.horsepower_min == 0


def test_no_target_is_a_no_op():
    original = CarFilters(year_min=2000)
    filters, notes = apply_tolerance(original)
    assert filters == original
    assert notes == []


# ------------------------------------------------------- malformed LLM output


class _BrokenModel:
    """Stands in for a model returning something that fails validation."""

    def __init__(self, payload):
        self.payload = payload

    def invoke(self, _messages):
        return self.payload


class _RejectsTemperature:
    """Mimics a model generation where sampling parameters were removed."""

    def __init__(self):
        self.calls = 0

    def invoke(self, _prompt):
        self.calls += 1
        raise RuntimeError(
            "Error code: 400 - {'type': 'error', 'error': {'type': "
            "'invalid_request_error', 'message': '`temperature` is deprecated "
            "for this model.'}}"
        )


def test_model_rejecting_temperature_is_retried_not_abandoned(monkeypatch):
    """A model that refuses sampling params must still be used.

    Falling back here would silently downgrade every request to the rule-based
    extractor while looking like it worked.
    """
    extractor = LangChainExtractor(Settings(llm_model="fake", llm_provider="anthropic"))
    built = []

    def fake_build():
        built.append(extractor._use_temperature)
        if extractor._use_temperature:
            return _RejectsTemperature()
        return _BrokenModel({"country": ["Japan"], "price_cr_max": 100000})

    monkeypatch.setattr(extractor, "_build_model", fake_build)

    result = extractor.extract("japanese cars under 100k", CarFilters())

    # Built once with temperature, rebuilt once without after the 400.
    assert built == [True, False]
    assert extractor._use_temperature is False
    # The real model's answer was used, not the rule-based fallback.
    assert result.country == ["Japan"]
    assert result.price_cr_max == 100000


def test_temperature_is_dropped_permanently_after_the_first_rejection(monkeypatch):
    extractor = LangChainExtractor(Settings(llm_model="fake"))
    extractor._use_temperature = False
    extractor._model = _BrokenModel({"drivetrain": ["RWD"]})

    assert extractor.extract("rwd", CarFilters()).drivetrain == ["RWD"]
    assert extractor._use_temperature is False


@pytest.mark.parametrize(
    "payload",
    [
        {"horsepower_min": 900, "horsepower_max": 100},  # inverted range
        {"year_min": "not a year"},
        {"made_up_field": 1},
        {"price_cr_max": -5},
        None,
        "just some prose",
    ],
)
def test_malformed_model_output_falls_back_instead_of_raising(payload):
    """Invalid structured output must never reach the query builder."""
    extractor = LangChainExtractor(Settings(llm_model="fake"))
    extractor._model = _BrokenModel(payload)

    result = extractor.extract("AWD cars under 90k", CarFilters())

    # Fell back to the rule-based parser, and the result is a valid CarFilters.
    assert isinstance(result, CarFilters)
    assert result.price_cr_max == 90000
    assert result.drivetrain == ["AWD"]


# ------------------------------------------------------------- games named


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("FH5 AWD cars under 100k", ["fh5"]),
        ("compare fh4 and Forza Horizon 6 supras", ["fh6", "fh4"]),
        ("cars in horizon 5", ["fh5"]),
        ("FH 4 Japanese cars", ["fh4"]),
        ("fh5/fh6 hypercars", ["fh6", "fh5"]),
        ("AWD cars across all games", ["fh6", "fh5", "fh4"]),
        ("all three games please", ["fh6", "fh5", "fh4"]),
        ("AWD cars around 500 hp", None),
        ("a 1995 car with 450 hp", None),
        ("S1 class cars", None),
    ],
)
def test_games_named(message, expected):
    assert games_named(message) == expected


def test_reset_keeps_the_game_selection():
    current = CarFilters(games=["fh5"], drivetrain=["AWD"])
    assert RuleBasedExtractor().extract("start over", current) == CarFilters(games=["fh5"])


# ------------------------------------------------- explicit ranges and units


def test_find_similar_request_is_read_exactly(extractor):
    """The request the detail page's "Find similar" button writes."""
    filters = extractor.extract("RWD, 1080-1320 kg, 450-550 hp", CarFilters())
    assert filters.drivetrain == ["RWD"]
    assert (filters.horsepower_min, filters.horsepower_max) == (450, 550)
    assert filters.horsepower_target is None
    # Stored in pounds, widened so the range never shrinks.
    assert (filters.weight_lb_min, filters.weight_lb_max) == (2380, 2911)


@pytest.mark.parametrize(
    "message, lo, hi",
    [
        ("2381-2910 lb", 2381, 2910),
        ("between 2400 and 2900 lbs", 2400, 2900),
        ("1000 to 1200 kg", 2204, 2646),
    ],
)
def test_weight_ranges(extractor, message, lo, hi):
    filters = extractor.extract(message, CarFilters())
    assert (filters.weight_lb_min, filters.weight_lb_max) == (lo, hi)


@pytest.mark.parametrize(
    "message, lo, hi",
    [
        ("400-490 lb-ft", 400, 490),
        ("400 to 490 ft-lb", 400, 490),
        ("540-660 Nm", 398, 487),
    ],
)
def test_torque_ranges(extractor, message, lo, hi):
    filters = extractor.extract(message, CarFilters())
    assert (filters.torque_lbft_min, filters.torque_lbft_max) == (lo, hi)
    # "lb" in "lb-ft" is not a weight.
    assert filters.weight_lb_min is None


def test_find_similar_with_torque_in_metric(extractor):
    filters = extractor.extract("RWD, 1080-1320 kg, 450-550 hp, 540-660 Nm", CarFilters())
    assert (filters.weight_lb_min, filters.weight_lb_max) == (2380, 2911)
    assert (filters.horsepower_min, filters.horsepower_max) == (450, 550)
    assert (filters.torque_lbft_min, filters.torque_lbft_max) == (398, 487)


@pytest.mark.parametrize("message", ["PI 700-800", "pi between 700 and 800", "700 to 800 PI"])
def test_pi_ranges(extractor, message):
    filters = extractor.extract(message, CarFilters())
    assert (filters.pi_min, filters.pi_max) == (700, 800)


@pytest.mark.parametrize(
    "message, lo, hi",
    [
        ("50k-100k CR", 50_000, 100_000),
        ("between 50,000 and 100,000 credits", 50_000, 100_000),
        ("1.5m to 2m", 1_500_000, 2_000_000),
    ],
)
def test_price_ranges(extractor, message, lo, hi):
    filters = extractor.extract(message, CarFilters())
    assert (filters.price_cr_min, filters.price_cr_max) == (lo, hi)


def test_plain_number_ranges_are_not_prices(extractor):
    filters = extractor.extract("1080-1320 kg, 450-550 hp", CarFilters())
    assert filters.price_cr_min is None and filters.price_cr_max is None


def test_quantities_are_not_read_as_prices_or_years(extractor):
    assert extractor.extract("under 500 hp", CarFilters()).price_cr_max is None
    filters = extractor.extract("between 1000 and 1200 kg", CarFilters())
    assert filters.year_min is None and filters.year_max is None


def test_model_path_applies_explicit_ranges_itself(monkeypatch):
    """A model that leaves kilograms unconverted is corrected, not trusted."""
    extractor = LangChainExtractor(Settings(llm_model="fake"))
    monkeypatch.setattr(extractor, "_vocabulary", lambda: "")
    extractor._model = _BrokenModel(
        {"drivetrain": ["RWD"], "weight_lb_min": 1080, "weight_lb_max": 1320, "horsepower_target": 500}
    )
    filters = extractor.extract("RWD, 1080-1320 kg, 450-550 hp", CarFilters())
    assert filters.drivetrain == ["RWD"]
    assert (filters.weight_lb_min, filters.weight_lb_max) == (2380, 2911)
    assert (filters.horsepower_min, filters.horsepower_max, filters.horsepower_target) == (450, 550, None)


def test_compound_request_keeps_every_value_and_bound(extractor):
    """Several countries and drivetrains, both power bounds and a rough weight."""
    filters = extractor.extract(
        "American or Japanese AWD or RWD cars with minimum of 250 hp and max "
        "500 hp weighing around 1000 kg",
        CarFilters(),
    )
    assert sorted(filters.country) == ["Japan", "USA"]
    assert filters.drivetrain == ["AWD", "RWD"]
    assert (filters.horsepower_min, filters.horsepower_max) == (250, 500)
    assert filters.horsepower_target is None
    # 900-1100 kg, in pounds and rounded outwards.
    assert (filters.weight_lb_min, filters.weight_lb_max) == (1984, 2426)
    assert filters.price_cr_max is None and filters.year_max is None


@pytest.mark.parametrize(
    "message, expected",
    [
        ("no more than 400 hp, at least 300 hp", {"horsepower_min": 300, "horsepower_max": 400}),
        ("400+ hp", {"horsepower_min": 400, "horsepower_max": None}),
        ("300 hp or more", {"horsepower_min": 300}),
        ("under 1200 kg", {"weight_lb_min": None, "weight_lb_max": 2646}),
        ("up to 1000 kg", {"weight_lb_max": 2205, "year_max": None}),
        ("at least 2,000 lb", {"weight_lb_min": 2000, "price_cr_min": None}),
        ("under 2,500 lb", {"weight_lb_max": 2500, "price_cr_max": None}),
        ("over 500 nm", {"torque_lbft_min": 368}),
        ("about 400 lb-ft", {"torque_lbft_min": 360, "torque_lbft_max": 441}),
        ("1200 kg", {"weight_lb_min": 2380, "weight_lb_max": 2911}),
        ("around 1000 kg but under 1050 kg", {"weight_lb_min": None, "weight_lb_max": 2315}),
    ],
)
def test_bounds_and_rough_targets(extractor, message, expected):
    filters = extractor.extract(message, CarFilters())
    for field, value in expected.items():
        assert getattr(filters, field) == value, field


def test_model_path_bands_a_rough_weight(monkeypatch):
    """"Around 1000 kg" means the same +/-10% band whatever the model returned."""
    extractor = LangChainExtractor(Settings(llm_model="fake"))
    monkeypatch.setattr(extractor, "_vocabulary", lambda: "")
    extractor._model = _BrokenModel(
        {"country": ["USA", "Japan"], "weight_lb_min": 2094, "weight_lb_max": 2315}
    )
    filters = extractor.extract("American or Japanese cars around 1000 kg", CarFilters())
    assert filters.country == ["USA", "Japan"]
    assert (filters.weight_lb_min, filters.weight_lb_max) == (1984, 2426)


# ---------------------------------------------------------------- kept filters


@pytest.mark.parametrize(
    "message,before,after,kept",
    [
        # "Find similar" ranges, then an unrelated request: the drivetrain is
        # asked for again, the weight and torque are not.
        (
            "RWD, German or American, 500 hp or more",
            dict(drivetrain=["RWD"], weight_lb_min=2200, weight_lb_max=2690,
                 torque_lbft_min=500, torque_lbft_max=610, horsepower_min=755),
            dict(drivetrain=["RWD"], weight_lb_min=2200, weight_lb_max=2690,
                 torque_lbft_min=500, torque_lbft_max=610, horsepower_min=500,
                 country=["Germany", "USA"]),
            dict(weight_lb_min=2200, weight_lb_max=2690,
                 torque_lbft_min=500, torque_lbft_max=610),
        ),
        # Nothing active before, nothing kept.
        ("AWD cars", {}, dict(drivetrain=["AWD"]), {}),
        # A list keeps only the values the message did not name.
        ("also German", dict(country=["USA"]), dict(country=["USA", "Germany"]), dict(country=["USA"])),
        # A rough target covers the range it became.
        (
            "around 500 hp",
            dict(horsepower_min=450, horsepower_max=550, horsepower_target=500),
            dict(horsepower_min=450, horsepower_max=550, horsepower_target=500),
            {},
        ),
        # Values the rule-based parser has no words for.
        ("a Toyota, PI under 700", dict(make=["Toyota"], pi_max=700), dict(make=["Toyota"], pi_max=700), {}),
        # "a" is not class A.
        ("a Japanese car", dict(pi_class=["A"]), dict(pi_class=["A"], country=["Japan"]), dict(pi_class=["A"])),
    ],
)
def test_kept_filters_are_the_ones_not_asked_for(message, before, after, kept):
    assert kept_filters(message, CarFilters(**before), CarFilters(**after)) == kept
