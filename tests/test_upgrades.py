"""The upgrade-list parsers in tools/build_games_sql.py. No database needed."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("openpyxl")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import build_games_sql as b  # noqa: E402


def test_engine_swaps_read_both_sheet_styles():
    notes: list[str] = []
    # FH6 separates with spaces, FH4 and FH5 with commas.
    assert b.engine_swaps("750 838", "t", notes) == ["750 hp", "838 hp"]
    assert b.engine_swaps("321, 300", "t", notes) == ["321 hp", "300 hp"]
    assert b.engine_swaps(300, "t", notes) == ["300 hp"]
    assert b.engine_swaps(300.0, "t", notes) == ["300 hp"]


def test_engine_swap_markers_are_kept_and_tidied():
    notes: list[str] = []
    assert b.engine_swaps("415, 475d, 562v8", "t", notes) == ["415 hp", "475 hp (d)", "562 hp (V8)"]
    assert b.engine_swaps("200(1.3L), 493 (34K)", "t", notes) == ["200 hp (1.3L)", "493 hp (34k)"]
    assert b.engine_swaps("1893BHP", "t", notes) == ["1893 hp"]
    assert b.engine_swaps("Battery", "t", notes) == ["Electric (battery)"]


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
