"""The upgrade-list parsers in tools/build_games_sql.py. No database needed."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("openpyxl")
TOOLS = Path(__file__).resolve().parent.parent / "tools"
if not (TOOLS / "build_games_sql.py").exists():
    pytest.skip("tools/build_games_sql.py is not in this checkout", allow_module_level=True)
sys.path.insert(0, str(TOOLS))

import build_games_sql as b  # noqa: E402


def hps(entries):
    return [e.get("hp") for e in entries]


def test_engine_swaps_read_both_sheet_styles():
    notes: list[str] = []
    # FH6 separates with spaces, FH4 and FH5 with commas.
    assert hps(b.engine_swaps("750 838", "t", notes)) == [750, 838]
    assert hps(b.engine_swaps("321, 300", "t", notes)) == [321, 300]
    assert b.engine_swaps(300, "t", notes) == [{"hp": 300}]
    assert b.engine_swaps(300.0, "t", notes) == [{"hp": 300}]


def test_engine_swap_markers_are_kept_and_tidied():
    notes: list[str] = []
    assert b.engine_swaps("415, 475d, 562v8", "t", notes) == [
        {"hp": 415}, {"hp": 475, "marker": "d"}, {"hp": 562, "marker": "V8"},
    ]
    assert b.engine_swaps("200(1.3L), 493 (34K)", "t", notes) == [
        {"hp": 200, "marker": "1.3L"}, {"hp": 493, "marker": "34k"},
    ]
    assert b.engine_swaps("1893BHP", "t", notes) == [{"hp": 1893}]
    assert b.engine_swaps("Battery", "t", notes) == [{"name": "Electric motor", "aspiration": "Electric"}]


STOCK = {"name": "6.0L V12 Racing", "hp": 739, "stock": True}
HUAYRA = {"name": "6.0L V12", "hp": 838, "price_cr": 62500}
F50 = {"name": "Racing V12", "hp": 750}


def test_named_engines_put_the_stock_engine_first_then_swaps_by_power():
    notes: list[str] = []
    out = b.named_engines([{"hp": 750}, {"hp": 838}], [HUAYRA, STOCK, F50], {}, "t", notes)
    assert [e["name"] for e in out] == ["6.0L V12 Racing", "Racing V12", "6.0L V12"]
    assert out[0]["stock"] is True and "stock" not in out[1]
    assert notes == []


def test_a_swap_missing_from_the_engines_tab_is_named_from_engref_or_kept():
    notes: list[str] = []
    ref = {602: {"name": "5.2L V10", "hp": 602}}
    out = b.named_engines([{"hp": 602}, {"hp": 750}, {"hp": 999}], [F50], ref, "car", notes)
    assert [(e.get("name"), e["hp"]) for e in out] == [("5.2L V10", 602), ("Racing V12", 750), (None, 999)]
    assert notes and "999" in notes[0]


def test_engines_without_any_engine_tabs_stay_as_the_column_has_them():
    notes: list[str] = []
    column = [{"hp": 475, "marker": "d"}]
    assert b.named_engines(column, None, {}, "t", notes) == column
    assert b.named_engines(None, None, {}, "t", notes) is None
    assert b.named_engines([], None, {}, "t", notes) == []


def test_none_and_blank_differ():
    notes: list[str] = []
    assert b.engine_swaps("none", "t", notes) == []
    assert b.engine_swaps(None, "t", notes) is None
    assert b.aspiration_swaps("none", "t", notes) == []
    assert b.aspiration_swaps(None, "t", notes) is None
    assert b.aero_and_kits("none", "t", notes) == ([], [])
    assert b.aero_and_kits(None, "t", notes) == (None, None)


def test_aspiration_codes_from_every_game_get_one_name():
    notes: list[str] = []
    fh6 = b.aspiration_swaps("ST PDSC CSC", "t", notes)
    fh5 = b.aspiration_swaps("T, PDS, CS", "t", notes)
    assert fh6 == fh5 == [
        "Single Turbo", "Positive Displacement Supercharger", "Centrifugal Supercharger",
    ]
    assert b.aspiration_swaps("TT. CS", "t", notes) == ["Twin Turbo", "Centrifugal Supercharger"]
    assert notes == []


def test_unknown_aspiration_code_is_reported_not_kept():
    notes: list[str] = []
    assert b.aspiration_swaps("eng", "car", notes) == []
    assert notes and "eng" in notes[0]


def test_aero_column_splits_into_body_kits_and_aero():
    notes: list[str] = []
    kits, aero = b.aero_and_kits("Preset Widebody (Rocket Bunny), Aftermarket", "t", notes)
    assert kits == ["Preset Widebody (Rocket Bunny)"]
    assert aero == ["Aftermarket"]
    kits, aero = b.aero_and_kits("Preset / WB", "t", notes)
    assert kits == ["Preset", "Widebody"]
    assert aero == []


def test_commas_inside_brackets_do_not_split():
    notes: list[str] = []
    kits, aero = b.aero_and_kits("Preset (rally, RWB) Widebody, hood", "t", notes)
    assert kits == ["Preset (rally, RWB) Widebody"]
    assert aero == ["Hood"]


def test_aero_wording_is_normalised():
    notes: list[str] = []
    assert b.aero_and_kits("Forza", "t", notes) == ([], ["Forza aero"])
    assert b.aero_and_kits("adjustable", "t", notes) == ([], ["Factory adjustable aero"])
    assert b.aero_and_kits("Adustable", "t", notes) == ([], ["Factory adjustable aero"])
    _, aero = b.aero_and_kits("Safety Lights, Safety lights, aftermkt", "t", notes)
    assert aero == ["Safety lights", "Aftermarket"]
    kits, _ = b.aero_and_kits("Preset (Rocket Bunny", "t", notes)
    assert kits == ["Preset (Rocket Bunny)"]


def test_stat_values_read_typos_as_the_intended_number():
    notes: list[str] = []
    assert b.stat_value(7.6, "t", notes) == 7.6
    assert b.stat_value(10, "t", notes) == 10.0
    assert b.stat_value("4..5", "t", notes) == 4.5
    assert b.stat_value("5.2.", "t", notes) == 5.2
    assert b.stat_value(".5.5", "t", notes) == 5.5
    assert b.stat_value(None, "t", notes) is None
    assert b.stat_value("n/a", "t", notes) is None
    assert b.stat_value(42, "t", notes) is None


def test_stat_columns_use_the_game_order_and_the_sheet_letters():
    assert list(b.STAT_HEADERS) == [
        "stat_speed", "stat_handling", "stat_acceleration", "stat_launch", "stat_braking", "stat_offroad",
    ]
    assert list(b.STAT_HEADERS.values()) == ["S", "H", "A", "L", "B", "O"]
