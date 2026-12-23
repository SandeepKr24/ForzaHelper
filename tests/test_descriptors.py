"""Descriptive words: fixed, announced rules, and the words nothing could use."""

from __future__ import annotations

from forzahelper.chat.descriptors import LIGHTWEIGHT_MAX_LB, apply_descriptors, unused_terms
from forzahelper.chat.extraction import RuleBasedExtractor
from forzahelper.models import CarFilters

ABOUT_EXAMPLE = "lightweight realistic Japanese car under 35K credits for a touge"


def _read(message: str, current: CarFilters | None = None) -> tuple[CarFilters, list[str]]:
    current = current or CarFilters()
    return apply_descriptors(message, RuleBasedExtractor().extract(message, current), current)


def test_the_about_page_example_uses_every_word_it_can():
    filters, notes = _read(ABOUT_EXAMPLE)
    assert filters.country == ["Japan"]
    assert filters.price_cr_max == 35_000
    assert filters.weight_lb_max == LIGHTWEIGHT_MAX_LB
    assert set(filters.prefer) == {"light", "handling"}
    assert any("Lightweight" in n and "2,600 lb" in n for n in notes)
    assert any("Touge" in n and "handling" in n for n in notes)
    assert unused_terms(ABOUT_EXAMPLE, filters) == ["realistic"]


def test_a_stated_weight_wins_over_lightweight():
    filters, _ = _read("lightweight cars under 2,200 lb")
    assert filters.weight_lb_max == 2_200


def test_lightweight_never_loosens_a_tighter_weight():
    filters, _ = _read("lightweight ones", CarFilters(weight_lb_max=2_400))
    assert filters.weight_lb_max == 2_400


def test_lightweight_is_not_applied_against_a_higher_minimum():
    filters, _ = _read("lightweight ones", CarFilters(weight_lb_min=3_000))
    assert filters.weight_lb_max is None


def test_a_model_changed_weight_counts_as_stated():
    previous = CarFilters(weight_lb_max=2_000)
    filters, _ = apply_descriptors("lightweight", CarFilters(weight_lb_max=3_000), previous)
    assert filters.weight_lb_max == 3_000


def test_unused_words_ignore_grammar_numbers_and_parsed_phrases():
    message = "Show me rear wheel drive German cars from 2005 or later with 300+ hp under 50k"
    filters = RuleBasedExtractor().extract(message, CarFilters())
    assert unused_terms(message, filters) == []


def test_a_word_used_by_a_filter_value_is_not_reported():
    # A model extractor reads "Toyota" as a make; it is then used.
    assert unused_terms("Toyota cars", CarFilters(make=["Toyota"])) == []
    assert unused_terms("Toyota cars", CarFilters()) == ["toyota"]


def test_a_vague_word_is_used_once_its_field_is_set():
    assert unused_terms("cheap cars under 20k", CarFilters(price_cr_max=20_000)) == []
    assert unused_terms("cheap AWD cars", CarFilters(drivetrain=["AWD"])) == ["cheap"]


def test_a_decade_is_reported_unless_a_year_came_from_it():
    assert unused_terms("cars from the 90s", CarFilters()) == ["90s"]
    assert unused_terms("cars from the 90s", CarFilters(year_min=1990, year_max=1999)) == []
