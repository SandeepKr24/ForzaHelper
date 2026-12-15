"""Build the multi-game SQL files from the workbooks in carlist/.

    python tools/build_games_sql.py            # needs: pip install openpyxl

Writes, into db/:

    05_games_schema.sql          tables `games` and `car_entries`, view `car_entries_api`
    06_load_fh6_partN.sql        the FH6 cars
    07_load_fh5_partN.sql        the FH5 cars
    08_load_fh4_partN.sql        the FH4 cars

Each game's load is split into parts small enough for the Supabase SQL editor,
which refuses a query much over a few hundred KB. Run 05 first; the parts
after it can run in any order. Nothing here connects to the database: read the
generated SQL, then run it yourself. Every file is safe to run again. Re-run
this script whenever a workbook changes, then re-run that game's parts.

Each workbook's Cars tab lists every car from every Forza game, with a column
per game marking where it appears. Only the rows marked for that workbook's own
game are loaded. The fields the app uses become typed columns; every other
field in the row is kept, under its original header, in the `extra` JSONB
column, so nothing in the sheet is lost.

The upgrade columns get one name in every game, whatever the sheet calls
them: engine_swaps ("Eng Swaps" in FH6, "Engine Conversions (hp)" before),
aspiration_swaps ("Asp Swaps", "Aspiration Options"), and body_kits plus
aero_options, which are split out of the sheet's single aero and kit column
("Bodykits & Presets & Aero", "Aero or kit Options") to match the game's
Conversions > Body Kits menu and its separate Aero and Appearance menu.

`car_key` ties the same car together across games. Two rows share a car_key
when they have the same year, make and model, or (FH5 and FH6, which record
it) the same MM VIN. A link that would put two rows of one game under one
key is not made, and is reported.
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from datetime import date, datetime
from difflib import SequenceMatcher
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
CARLIST = ROOT / "carlist"
OUT_DIR = ROOT / "db"

# id, short name, full name, display order, PI scale. FH6 moved every class
# band down by 100 PI (class A is 601-700 there, 701-800 in FH4 and FH5) and
# added R, so a PI number means different things on the two scales.
GAMES = [
    ("fh6", "FH6", "Forza Horizon 6", 1, "fh6"),
    ("fh5", "FH5", "Forza Horizon 5", 2, "fh4-fh5"),
    ("fh4", "FH4", "Forza Horizon 4", 3, "fh4-fh5"),
]

# Per workbook: file, the column marking cars in this game, the core fields
# found by header name, and the ones whose header cell is a formula (and so
# has no usable name) found by position instead.
SOURCES = {
    "fh6": {
        "file": "car_details_fh6.xlsx",
        "flag": "FH6",
        "positions": {"full_name": 1, "nickname": 2, "year": 3, "make": 4, "model": 5},
        "headers": {
            "car_type": "Car Type", "price_cr": "CR Value", "rarity": "Rarity",
            "pi_class": "Class", "pi": "PI", "horsepower": "HP", "torque_lbft": "T",
            "weight_lb": "Wt", "drivetrain": "Drive", "country": "Country",
            "access": "Exclusivity", "mm_vin": "MM VIN",
            "engine_swaps": "Eng Swaps", "aspiration_swaps": "Asp Swaps",
            "aero_kits": "Bodykits & Presets & Aero",
        },
        "out": "06_load_fh6",
    },
    "fh5": {
        "file": "car_details_fh5.xlsx",
        "flag": "FH5",
        "positions": {"full_name": 1, "nickname": 2, "year": 4, "make": 5, "model": 6},
        "headers": {
            "car_type": "Car Type", "price_cr": "Car Value", "rarity": "Rarity",
            "pi_class": "Class", "pi": "PI", "horsepower": "HP", "torque_lbft": "T",
            "weight_lb": "Wt", "drivetrain": "Drive", "country": "Country",
            "access": "Special Access", "mm_vin": "MM VIN", "ordinal": "Ordinal",
            "engine_swaps": "Engine Conversions (hp)", "aspiration_swaps": "Aspiration Options",
            "aero_kits": "Aero or kit Options",
        },
        "out": "07_load_fh5",
    },
    "fh4": {
        "file": "car_details_fh4.xlsx",
        "flag": "FH4",
        "positions": {"car_type": 1, "nickname": 2, "full_name": 3, "year": 4, "make": 5, "model": 6},
        "headers": {
            "price_cr": "Car Value", "rarity": "Rarity",
            "pi_class": "Class", "pi": "PI", "horsepower": "HP", "torque_lbft": "T",
            "weight_lb": "Wt", "drivetrain": "Drive", "country": "Country",
            "access": "Special Access",
            "engine_swaps": "Engine Conversions (hp)", "aspiration_swaps": "Aspiration Options",
            "aero_kits": "Aero or kit Options",
        },
        "out": "08_load_fh4",
    },
}

# Placeholder the FH6 sheet uses for "VIN not known yet".
VIN_PLACEHOLDERS = {99999}

COUNTRIES = {"U.S.": "USA", "U.K.": "UK", "None": None}
DRIVETRAINS = {"R": "RWD", "F": "FWD", "A": "AWD"}
RARITIES = {
    "Epie": "Epic", "FE": "Forza Edition", "Forza Ed": "Forza Edition",
    "Anniv Ed": "Anniversary Edition",
}
ACCESS = {
    "WS": "Wheelspin", "AutoShow": "Autoshow",
    "DLC store": "DLC Store", "DLC promo": "DLC Promo",
    "DLC Autoshow": "DLC Autoshow", "Autoshow DLC": "DLC Autoshow",
    "DLC promo Autoshow": "DLC Promo", "Realms challenge": "Realms Challenge",
}

CORE = [
    "id", "game_id", "car_key", "mm_vin", "year", "make", "model", "nickname",
    "country", "car_type", "price_cr", "rarity", "acquisition_methods",
    "pi", "pi_class", "horsepower", "torque_lbft", "weight_lb", "drivetrain",
    "engine_swaps", "aspiration_swaps", "body_kits", "aero_options",
    "stat_speed", "stat_handling", "stat_acceleration", "stat_launch", "stat_braking",
    "stat_offroad", "extra",
]


# ------------------------------------------------------------------ cleaning

def clean_text(value):
    if value is None or isinstance(value, bool):
        return None
    text = " ".join(str(value).split())
    return text or None


def clean_int(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    text = str(value).replace(",", "").strip()
    try:
        return int(round(float(text)))
    except ValueError:
        return None


def fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", fold(text).lower()).strip("-")


def json_value(value):
    """A cell value as JSON: whole floats become ints, dates ISO strings."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, str):
        return " ".join(value.split()) or None
    return value


def access_methods(raw):
    text = clean_text(raw)
    if not text:
        return None
    out = []
    for part in text.split(","):
        part = part.strip()
        if part:
            part = ACCESS.get(part, part)
            if part not in out:
                out.append(part)
    return out or None


# ------------------------------------------------------------------ upgrades
#
# Four upgrade lists per car, named the same in every game: engine_swaps,
# aspiration_swaps, body_kits and aero_options. NULL means the sheet has no
# entry for the car; an empty list means it says there are none.

NONE_WORDS = {"none", "no", "n/a", "na"}

# A swap's horsepower, then an optional marker the sheet uses to tell two
# engines of the same power apart: "475d", "562v8", "200(1.3L)", "493 (34k)".
ENGINE_TOKEN = re.compile(r"(\d+)\.?\s*(\([^)]*\)|[A-Za-z][A-Za-z0-9]*)?|Battery", re.I)
HP_UNITS = {"bhp", "b"}


def engine_swaps(raw, where: str, notes: list[str]):
    """The Cars tab's swap column: horsepower only, one entry per engine.

    Each entry is {"hp": int, "marker": str} ("marker" only when the sheet
    has one), or {"name": "Electric motor"} for the battery swap.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, (int, float)):
        return [{"hp": int(raw)}]
    text = " ".join(str(raw).split())
    if text.lower() in NONE_WORDS:
        return []
    out = []
    for m in ENGINE_TOKEN.finditer(text):
        if m.group(0).lower() == "battery":
            entry = {"name": "Electric motor", "aspiration": "Electric"}
        else:
            marker = (m.group(2) or "").strip("()").strip()
            if marker.lower() in HP_UNITS:
                marker = ""
            if re.fullmatch(r"v\d+", marker, re.I):
                marker = marker.upper()
            elif re.fullmatch(r"\d+k", marker, re.I):
                marker = marker.lower()
            entry = {"hp": int(m.group(1))}
            if marker:
                entry["marker"] = marker
        if entry not in out:
            out.append(entry)
    if not out:
        notes.append(f"{where}: engine swaps {text!r} not understood; left empty")
        return None
    return out


ASPIRATION = {
    "t": "Single Turbo", "st": "Single Turbo",
    "tt": "Twin Turbo",
    "pds": "Positive Displacement Supercharger", "pdsc": "Positive Displacement Supercharger",
    "cs": "Centrifugal Supercharger", "csc": "Centrifugal Supercharger",
    "na": "Naturally Aspirated",
}
ASPIRATION_ORDER = [
    "Naturally Aspirated", "Single Turbo", "Twin Turbo",
    "Positive Displacement Supercharger", "Centrifugal Supercharger",
]


def aspiration_swaps(raw, where: str, notes: list[str]):
    text = clean_text(raw)
    if not text:
        return None
    if text.lower() == "none":
        return []
    found = set()
    for token in re.split(r"[\s,.;/]+", text):
        if not token:
            continue
        name = ASPIRATION.get(token.lower())
        if name:
            found.add(name)
        else:
            notes.append(f"{where}: aspiration swap {token!r} not understood; dropped")
    return [a for a in ASPIRATION_ORDER if a in found]


# ------------------------------------------------------------------ stats
#
# The in-game stat bars, in the game's order, under the sheet's one-letter
# headers. FH4 has no Offroad stat.
STAT_HEADERS = {
    "stat_speed": "S", "stat_handling": "H", "stat_acceleration": "A",
    "stat_launch": "L", "stat_braking": "B", "stat_offroad": "O",
}


def stat_value(raw, where: str, notes: list[str]):
    """A stat bar, 1 to 10. Typed-in slips such as "4..5" or "5.2." are read
    as the number they were meant to be."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
    else:
        text = re.sub(r"\.+", ".", str(raw).strip()).strip(".")
        try:
            value = float(text)
        except ValueError:
            notes.append(f"{where}: stat {raw!r} not a number; left empty")
            return None
        notes.append(f"{where}: stat {raw!r} read as {value}")
    if not 0 <= value <= 10:
        notes.append(f"{where}: stat {value} outside 0-10; left empty")
        return None
    return round(value, 1)


# FH6's workbook names its engines on two tabs: Engines, one row per car per
# engine (the stock engine and every swap), and EngRef, one row per engine.
# FH4 and FH5 have neither, so their swaps stay horsepower-only.
ENGINE_SHEET = "Engines"
ENGINE_REF_SHEET = "EngRef"
ENGINE_LAYOUTS = {"Inline", "V", "Flat", "Rotary", "W"}
ENGINE_ASPIRATION = {"na": "Naturally Aspirated", "st": "Single Turbo", "tt": "Twin Turbo",
                     "qt": "Quad Turbo", "pdsc": "Positive Displacement Supercharger",
                     "csc": "Centrifugal Supercharger", "e": "Electric"}
# Header on each tab for each engine field.
ENGINE_COLUMNS = {
    ENGINE_SHEET: {
        "name": "Engine Name", "displacement_cc": "Displ. cc", "layout": "Layout",
        "cylinders": "Cylinders", "aspiration": "Aspiration", "hp": "HP", "torque_lbft": "T",
        "aspiration_swaps": "Aspiration Swaps", "price_cr": "Upgrade price",
        "source": "Forza Car Engine Match",
        "car": "Car Name", "vin": "MM VIN", "option": "Option",
    },
    ENGINE_REF_SHEET: {
        "name": "Engine Name", "displacement_cc": "Displacement", "layout": "Layout",
        "cylinders": "Cyl", "aspiration": "Aspiration", "hp": "HP", "torque_lbft": "T",
        "aspiration_swaps": "Aspiration Swaps", "price_cr": "Upgrade CR",
        "source": "Engine Source",
    },
}
NO_SOURCE = {"no match"}


def _number(value):
    return int(round(value)) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _engine_rows(wb, sheet: str, notes: list[str]):
    """(entry, raw field getter) for every engine row of one tab."""
    rows = wb[sheet].iter_rows(values_only=True)
    names = [h.strip() if isinstance(h, str) else None for h in next(rows)]
    col = {field: names.index(h) for field, h in ENGINE_COLUMNS[sheet].items()}
    garbled = 0
    for raw in rows:
        get = lambda f: raw[col[f]] if col[f] < len(raw) else None  # noqa: E731
        name, hp = clean_text(get("name")), _number(get("hp"))
        if not name or hp is None:
            continue
        aspiration = ENGINE_ASPIRATION.get(str(get("aspiration")).strip().lower())
        layout = clean_text(get("layout"))
        # A few rows are shifted a column; the fields that read wrong are left out.
        if aspiration is None or (layout not in ENGINE_LAYOUTS and layout != "E"):
            garbled += 1
        source = clean_text(get("source"))
        entry = {
            "name": name,
            "hp": hp,
            "torque_lbft": _number(get("torque_lbft")),
            "displacement_cc": _number(get("displacement_cc")),
            "layout": layout if layout in ENGINE_LAYOUTS else None,
            "cylinders": _number(get("cylinders")),
            "aspiration": aspiration,
            "aspiration_swaps": (
                aspiration_swaps(get("aspiration_swaps"), f"{sheet} tab ({name})", notes)
                if aspiration != "Electric" else []
            ),
            "price_cr": _number(get("price_cr")),
            "source": source if source and source.lower() not in NO_SOURCE else None,
        }
        yield {k: v for k, v in entry.items() if v is not None}, get
    if garbled:
        notes.append(f"{sheet} tab: {garbled} row(s) with a misplaced layout or aspiration; those fields left out")


def read_engine_sheets(wb, notes: list[str]):
    """Engines by car name slug and by MM VIN, and EngRef's engines by hp.

    An hp that two engines share is left out of the by-hp map: it cannot say
    which engine is meant.
    """
    by_name: dict[str, list[dict]] = {}
    by_vin: dict[int, list[dict]] = {}
    by_hp: dict[int, list[dict]] = {}
    if ENGINE_SHEET in wb.sheetnames:
        for entry, get in _engine_rows(wb, ENGINE_SHEET, notes):
            car = clean_text(get("car"))
            if not car:
                continue
            if clean_text(get("option")) == "Stock":
                entry["stock"] = True
            by_name.setdefault(slug(car), []).append(entry)
            vin = _number(get("vin"))
            if vin is not None and vin not in VIN_PLACEHOLDERS:
                by_vin.setdefault(vin, []).append(entry)
    if ENGINE_REF_SHEET in wb.sheetnames:
        for entry, _ in _engine_rows(wb, ENGINE_REF_SHEET, notes):
            by_hp.setdefault(entry["hp"], []).append(entry)
    unique_hp = {hp: es[0] for hp, es in by_hp.items() if len(es) == 1}
    return by_name, by_vin, unique_hp


def named_engines(column, rows, by_hp, where: str, notes: list[str]):
    """A car's engines: its Engines-tab rows, plus the Cars-tab swap column.

    The column is kept for any horsepower the Engines tab does not list for
    the car, so no swap the sheet records is lost. Such a swap is named from
    EngRef when exactly one engine there has that horsepower.
    """
    rows = rows or []
    if not rows and not by_hp:
        return column
    stock = [r for r in rows if r.get("stock")]
    swaps = sorted((r for r in rows if not r.get("stock")), key=lambda r: r["hp"])
    known = {r["hp"] for r in swaps}
    extra, unnamed = [], []
    for e in column or []:
        hp = e.get("hp")
        if hp is None or hp in known:
            continue
        if hp in by_hp:
            extra.append(by_hp[hp])
        else:
            extra.append(e)
            unnamed.append(hp)
    if unnamed:
        notes.append(f"{where}: no single engine with {', '.join(map(str, unnamed))} hp; kept without a name")
    if not rows and not extra and column is not None:
        return column
    # Entries are shared between cars: copy them, and keep the stock flag on
    # the stock engine only.
    out = [dict(r) for r in stock[:1]]
    out += [{k: v for k, v in r.items() if k != "stock"} for r in sorted(swaps + extra, key=lambda e: e["hp"])]
    if not rows and column is not None:
        # No Engines-tab rows: keep the column's entries that have no hp.
        out += [e for e in column if e.get("hp") is None]
    return out


# Spellings in the aero and kit column, fixed before anything is shown.
AERO_FIXES = [
    (r"\bAdustable\b", "Adjustable"),
    (r"\b(aftermkt|aftemarket|atermarket)\b", "Aftermarket"),
    (r"\b(wideboy|wideody|widedboy)\b", "Widebody"),
    (r"\bWB\b", "Widebody"),
    (r"\bRB\b", "Rocket Bunny"),
    (r"\bFE\b", "Forza Edition"),
    (r"\bmudflaps\b", "mud flaps"),
    (r"\?$", ""),
]
# Common nouns the sheet capitalises at random ("Safety Lights", "Safety
# lights"): lower-cased after the first word so the two read as one part.
AERO_COMMON = re.compile(
    r"(?<=\s)(lights?|bed|beds|skirts|roof|bars?|wing|bumpers?|flaps|rear|aero|kit)\b", re.I
)
# What belongs to Conversions > Body Kits in the game. Everything else in the
# column is an Aero and Appearance part.
BODY_KIT = re.compile(
    r"preset|widebody|body ?kit|\bkit\b|rocket bunny|liberty walk|streetfighter", re.I
)


def split_top_level(text: str) -> list[str]:
    """Split on , ; / outside parentheses: "Preset (muscle, RB), hood"."""
    parts, depth, current = [], 0, ""
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch in ",;/" and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += ch
    parts.append(current)
    return [p.strip() for p in parts if p.strip()]


def tidy_part(part: str) -> str:
    for pattern, repl in AERO_FIXES:
        part = re.sub(pattern, repl, part, flags=re.I)
    part = " ".join(part.split())
    part = AERO_COMMON.sub(lambda m: m.group(0).lower(), part)
    part = part.replace("( ", "(").replace(" )", ")")
    part += ")" * (part.count("(") - part.count(")"))
    return part[:1].upper() + part[1:]


def aero_and_kits(raw, where: str, notes: list[str]):
    """(body_kits, aero_options) from the sheet's one combined column."""
    text = clean_text(raw)
    if not text:
        return None, None
    if text.lower() in NONE_WORDS:
        return [], []
    kits, aero = [], []
    for part in split_top_level(text):
        low = part.lower()
        if low in NONE_WORDS:
            continue
        if low == "yes":
            notes.append(f"{where}: aero/kit entry 'Yes' says nothing specific; dropped")
            continue
        if low in ("forza", "forza aero"):
            label, bucket = "Forza aero", aero
        elif low in ("adjustable", "adustable"):
            label, bucket = "Factory adjustable aero", aero
        else:
            label = tidy_part(part)
            bucket = kits if BODY_KIT.search(label) else aero
        if label.lower() not in (x.lower() for x in bucket):
            bucket.append(label)
    return kits, aero


# ------------------------------------------------------------------ SQL text

def sql_literal(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "ARRAY[" + ", ".join(sql_literal(v) for v in value) + "]::text[]"
    text = str(value)
    if text.isascii():
        return "'" + text.replace("'", "''") + "'"
    # Non-ASCII as Unicode escapes, so the file cannot be mangled by a wrong
    # client encoding: that is how the original import broke 28 names.
    out = []
    for ch in text:
        if ch == "'":
            out.append("''")
        elif ch == "\\":
            out.append("\\\\")
        elif ch.isascii():
            out.append(ch)
        elif ord(ch) <= 0xFFFF:
            out.append(f"\\{ord(ch):04X}")
        else:
            out.append(f"\\+{ord(ch):06X}")
    return "U&'" + "".join(out) + "'"


# Columns written as JSONB rather than as SQL scalars or arrays.
JSON_COLUMNS = {"extra", "engine_swaps"}


def jsonb_literal(obj) -> str:
    # ensure_ascii keeps the file ASCII; JSON's own \u escapes carry accents.
    return "'" + json.dumps(obj, ensure_ascii=True, sort_keys=True).replace("'", "''") + "'::jsonb"


# ------------------------------------------------------------------ reading

def read_game(game: str, notes: list[str]) -> list[dict]:
    src = SOURCES[game]
    wb = openpyxl.load_workbook(CARLIST / src["file"], read_only=True, data_only=True)
    ws = wb["Cars"]
    engines_by_name, engines_by_vin, engines_by_hp = read_engine_sheets(wb, notes)
    rows = ws.iter_rows(values_only=True)
    header = list(next(rows))
    names = [h if isinstance(h, str) else None for h in header]

    def index_of(name):
        try:
            return names.index(name)
        except ValueError:
            sys.exit(f"{src['file']}: no column headed {name!r}")

    flag = index_of(src["flag"])
    idx = {field: index_of(h) for field, h in src["headers"].items()}
    # A game without a stat (FH4 has no Offroad) simply leaves it NULL.
    idx.update({field: names.index(h) for field, h in STAT_HEADERS.items() if h in names})
    idx.update(src["positions"])
    core_columns = set(idx.values()) | {flag}

    # Keys for the extra JSON: every named column that is not a core field.
    # A repeated header gets a suffix rather than overwriting the first.
    extra_keys: dict[int, str] = {}
    seen: dict[str, int] = {}
    for i, name in enumerate(names):
        if i in core_columns or not name or name in ("None", "True", "False"):
            continue
        name = " ".join(name.split())
        seen[name] = seen.get(name, 0) + 1
        extra_keys[i] = name if seen[name] == 1 else f"{name} ({seen[name]})"

    cars, by_name = [], {}
    for line_no, raw in enumerate(rows, start=2):
        raw = list(raw) + [None] * (len(header) - len(raw))
        if not raw[flag]:
            continue
        get = lambda field: raw[idx[field]] if field in idx else None  # noqa: E731
        full = clean_text(get("full_name")) or ""
        where = f"{game} row {line_no} ({full or '?'})"

        # FH5 lists traffic and promo vehicles you cannot drive. They have no
        # nickname and no ordinal, and the sheet's own model count omits them.
        if game == "fh5" and not get("nickname") and not get("ordinal"):
            notes.append(f"{where}: skipped, not a drivable car (no nickname or ordinal)")
            continue

        make, model, year = clean_text(get("make")), clean_text(get("model")), clean_int(get("year"))
        name_key = slug(full) if full else slug(f"{year} {make} {model}")
        if name_key in by_name:
            kept = by_name[name_key]
            if kept["model"] and model:
                sys.exit(f"{where}: two rows for the same car in {game}")
            notes.append(f"{where}: skipped, duplicate of an earlier row for the same car")
            if not kept["model"] and model:
                cars.remove(kept)
            else:
                continue
        if not make or not model:
            notes.append(f"{where}: skipped, no make or model")
            continue

        vin = clean_int(get("mm_vin"))
        extra = {}
        for i, key in extra_keys.items():
            value = json_value(raw[i])
            if value is not None and value != "":
                extra[key] = value
        if get("ordinal") is not None:
            extra["Ordinal"] = json_value(get("ordinal"))

        country = clean_text(get("country"))
        drivetrain = clean_text(get("drivetrain"))
        rarity = clean_text(get("rarity"))
        body_kits, aero_options = aero_and_kits(get("aero_kits"), where, notes)
        car = {
            "id": f"{game}-{slug(make)}-{slug(model)}-{year if year is not None else 'na'}",
            "game_id": game,
            "car_key": None,
            "mm_vin": None if vin in VIN_PLACEHOLDERS else vin,
            "year": year,
            "make": make,
            "model": model,
            "nickname": clean_text(get("nickname")),
            "country": COUNTRIES.get(country, country),
            "car_type": clean_text(get("car_type")),
            "price_cr": clean_int(get("price_cr")),
            "rarity": RARITIES.get(rarity, rarity),
            "acquisition_methods": access_methods(get("access")),
            "pi": clean_int(get("pi")),
            "pi_class": clean_text(get("pi_class")),
            "horsepower": clean_int(get("horsepower")),
            "torque_lbft": clean_int(get("torque_lbft")),
            "weight_lb": clean_int(get("weight_lb")),
            "drivetrain": DRIVETRAINS.get(drivetrain, drivetrain),
            "engine_swaps": named_engines(
                engine_swaps(get("engine_swaps"), where, notes),
                engines_by_name.get(slug(full) if full else slug(f"{year} {make} {model}"))
                or (engines_by_vin.get(vin) if vin not in VIN_PLACEHOLDERS else None),
                engines_by_hp, where, notes,
            ),
            "aspiration_swaps": aspiration_swaps(get("aspiration_swaps"), where, notes),
            "body_kits": body_kits,
            "aero_options": aero_options,
            **{field: stat_value(get(field), where, notes) for field in STAT_HEADERS},
            "extra": extra,
            "_name_key": slug(f"{year} {make} {model}"),
        }
        cars.append(car)
        by_name[name_key] = car

    ids = [c["id"] for c in cars]
    if len(ids) != len(set(ids)):
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        sys.exit(f"{game}: duplicate ids {dupes[:5]}")
    return cars


# ------------------------------------------------------------------ linking

def plausibly_same(a: dict, b: dict) -> bool:
    """Could two rows sharing an MM VIN be the same car under two names?"""
    if a["year"] is not None and b["year"] is not None and abs(a["year"] - b["year"]) > 1:
        return False
    if slug(a["make"]) == slug(b["make"]):
        return True
    name_a = slug(f"{a['make']} {a['model']}").replace("-", " ")
    name_b = slug(f"{b['make']} {b['model']}").replace("-", " ")
    return SequenceMatcher(None, name_a, name_b).ratio() >= 0.6


def assign_car_keys(cars: list[dict], notes: list[str]) -> None:
    """Group the same car across games and give each group one car_key."""
    parent = {c["id"]: c["id"] for c in cars}
    members = {c["id"]: [c] for c in cars}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b, reason) -> bool:
        ra, rb = find(a["id"]), find(b["id"])
        if ra == rb:
            return True
        games_a = {m["game_id"] for m in members[ra]}
        games_b = {m["game_id"] for m in members[rb]}
        if games_a & games_b:
            notes.append(
                f"not linked ({reason}): {a['id']} and {b['id']} would put two "
                f"{'/'.join(sorted(games_a & games_b)).upper()} cars under one key"
            )
            return False
        parent[rb] = ra
        members[ra].extend(members.pop(rb))
        return True

    # Same year, make and model first: the strongest evidence.
    first_by_name: dict[str, dict] = {}
    for car in cars:
        other = first_by_name.setdefault(car["_name_key"], car)
        if other is not car:
            union(other, car, "same name")

    # Then MM VIN, for cars renamed between FH5 and FH6. A VIN that appears on
    # more than one car within a single game is a data error and is not used.
    by_game_vin: dict[tuple[str, int], list[dict]] = {}
    for car in cars:
        if car["mm_vin"] is not None:
            by_game_vin.setdefault((car["game_id"], car["mm_vin"]), []).append(car)
    clashes = {k for k, v in by_game_vin.items() if len(v) > 1}
    for game, vin in sorted(clashes):
        names = ", ".join(c["id"] for c in by_game_vin[(game, vin)])
        notes.append(f"{game.upper()} MM VIN {vin} is on several cars ({names}); not used for linking")
    first_by_vin: dict[int, dict] = {}
    renamed, implausible = [], 0
    for car in cars:
        if car["mm_vin"] is None or (car["game_id"], car["mm_vin"]) in clashes:
            continue
        other = first_by_vin.setdefault(car["mm_vin"], car)
        if other is car or find(other["id"]) == find(car["id"]):
            continue
        # FH5 and FH6 agree on most VINs, but a block of late and DLC VINs was
        # reused for unrelated cars (FH6's Toyota Sports 800 has FH5's
        # Alumicraft truck's VIN). A VIN only links cars that plausibly are
        # one car: within a model year, and the same make or a similar name.
        if not plausibly_same(other, car):
            implausible += 1
            continue
        if union(other, car, f"MM VIN {car['mm_vin']}"):
            renamed.append(f"{other['id']} = {car['id']}")
    notes.append(
        f"{implausible} MM VIN match(es) ignored: the two rows are clearly different cars"
    )
    notes.append(f"{len(renamed)} renamed car(s) linked by MM VIN:")
    notes.extend("    " + pair for pair in renamed)

    order = {g[0]: g[3] for g in GAMES}
    for root, group in members.items():
        anchor = min(group, key=lambda c: (order[c["game_id"]], c["id"]))
        for car in group:
            car["car_key"] = anchor["_name_key"]


# ------------------------------------------------------------------ output

SCHEMA = """\
-- 05_games_schema.sql  (generated by tools/build_games_sql.py -- do not edit)
--
-- Additive: creates new objects and leaves public.cars and public.cars_api
-- alone, so the current deployment keeps working until the new one ships.
-- Safe to run again.

BEGIN;

CREATE TABLE IF NOT EXISTS public.games (
    id          text PRIMARY KEY,
    short_name  text NOT NULL,
    name        text NOT NULL,
    sort_order  smallint NOT NULL UNIQUE,
    pi_scale    text NOT NULL
);

COMMENT ON TABLE public.games IS
    'Forza Horizon titles. sort_order is the order the app lists them in. Games sharing a pi_scale have comparable PI numbers.';

{games_upsert}

-- One row per car per game: the same car in FH5 and FH6 is two rows, tied
-- together by car_key.
CREATE TABLE IF NOT EXISTS public.car_entries (
    id                   text PRIMARY KEY,
    game_id              text NOT NULL REFERENCES public.games(id),
    car_key              text NOT NULL,
    mm_vin               integer,
    year                 smallint,
    make                 text NOT NULL,
    model                text NOT NULL,
    nickname             text,
    country              text,
    car_type             text,
    price_cr             bigint,
    rarity               text,
    acquisition_methods  text[],
    pi                   smallint,
    pi_class             text,
    horsepower           integer,
    torque_lbft          integer,
    weight_lb            integer,
    drivetrain           text,
    engine_swaps         jsonb,
    aspiration_swaps     text[],
    body_kits            text[],
    aero_options         text[],
    stat_speed           real,
    stat_handling        real,
    stat_acceleration    real,
    stat_launch          real,
    stat_braking         real,
    stat_offroad         real,
    extra                jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    UNIQUE (game_id, make, model, year)
);

-- Added after the table first shipped: a database created by an earlier
-- version of this file gets them here.
ALTER TABLE public.car_entries
    ADD COLUMN IF NOT EXISTS engine_swaps     jsonb,
    ADD COLUMN IF NOT EXISTS aspiration_swaps text[],
    ADD COLUMN IF NOT EXISTS body_kits        text[],
    ADD COLUMN IF NOT EXISTS aero_options     text[],
    ADD COLUMN IF NOT EXISTS stat_speed        real,
    ADD COLUMN IF NOT EXISTS stat_handling     real,
    ADD COLUMN IF NOT EXISTS stat_acceleration real,
    ADD COLUMN IF NOT EXISTS stat_launch       real,
    ADD COLUMN IF NOT EXISTS stat_braking      real,
    ADD COLUMN IF NOT EXISTS stat_offroad      real;

-- engine_swaps was text[] in the first version of these columns. The view
-- depends on it, so it is dropped here and created again below. On a column
-- that is already jsonb this changes nothing.
DROP VIEW IF EXISTS public.car_entries_api;
ALTER TABLE public.car_entries
    ALTER COLUMN engine_swaps TYPE jsonb USING to_jsonb(engine_swaps);

COMMENT ON TABLE public.car_entries IS
    'Cars per game, loaded from carlist/*.xlsx by tools/build_games_sql.py. extra holds every other field of the source row under its original header.';
COMMENT ON COLUMN public.car_entries.car_key IS
    'Same value for the same car in every game it appears in.';
COMMENT ON COLUMN public.car_entries.engine_swaps IS
    'Engine swaps (Conversions > Engine) as JSON objects: hp, and where the workbook has it (FH6) name, torque_lbft, displacement_cc, layout, cylinders, aspiration, aspiration_swaps, price_cr, source. The stock engine, when known, comes first with "stock": true. NULL: not recorded; empty: none.';
COMMENT ON COLUMN public.car_entries.aspiration_swaps IS
    'Aspiration swaps (Conversions > Aspiration). NULL: not recorded; empty: none.';
COMMENT ON COLUMN public.car_entries.body_kits IS
    'Body kits (Conversions > Body Kits), presets and widebodies. NULL: not recorded; empty: none.';
COMMENT ON COLUMN public.car_entries.aero_options IS
    'Aero and Appearance parts. NULL: not recorded; empty: none.';
COMMENT ON COLUMN public.car_entries.stat_speed IS
    'In-game stat bars, 1 to 10, stock: stat_speed, stat_handling, stat_acceleration, stat_launch, stat_braking, stat_offroad (FH5 and FH6 only).';

CREATE INDEX IF NOT EXISTS car_entries_game_id_idx ON public.car_entries (game_id);
CREATE INDEX IF NOT EXISTS car_entries_car_key_idx ON public.car_entries (car_key);

-- Matches public.cars: closed to Supabase's public API. The backend connects
-- as the owner, which row level security does not restrict.
ALTER TABLE public.games ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.car_entries ENABLE ROW LEVEL SECURITY;

-- What the backend reads. Same column names as public.cars_api, plus the game
-- and the other games the same car appears in.
CREATE OR REPLACE VIEW public.car_entries_api
WITH (security_invoker = on) AS
SELECT
    e.id,
    e.game_id                                      AS game,
    g.short_name                                   AS game_label,
    g.sort_order                                   AS game_order,
    g.pi_scale,
    e.car_key,
    e.year,
    e.make,
    e.model,
    e.make || ' ' || e.model                       AS full_name,
    e.country,
    e.car_type,
    e.price_cr,
    e.rarity,
    e.acquisition_methods,
    e.pi_class,
    e.pi,
    e.horsepower,
    e.torque_lbft,
    round(e.torque_lbft * 1.35582, 1)::double precision AS torque_nm,
    e.weight_lb,
    round(e.weight_lb * 0.453592, 1)::double precision  AS weight_kg,
    e.drivetrain,
    round(e.horsepower::numeric / NULLIF(e.weight_lb::numeric / 2204.62, 0), 2)
                                                   AS hp_per_tonne,
    round(e.price_cr::numeric / NULLIF(e.horsepower, 0), 2)
                                                   AS price_per_hp,
    (SELECT coalesce(jsonb_agg(jsonb_build_object(
                'id', o.id, 'game', o.game_id, 'game_label', og.short_name,
                'year', o.year, 'full_name', o.make || ' ' || o.model)
              ORDER BY og.sort_order), '[]'::jsonb)
       FROM public.car_entries o
       JOIN public.games og ON og.id = o.game_id
      WHERE o.car_key = e.car_key AND o.id <> e.id)  AS also_in,
    -- Upgrade options.
    e.engine_swaps,
    e.aspiration_swaps,
    e.body_kits,
    e.aero_options,
    -- In-game stat bars.
    e.stat_speed,
    e.stat_handling,
    e.stat_acceleration,
    e.stat_launch,
    e.stat_braking,
    e.stat_offroad
FROM public.car_entries e
JOIN public.games g ON g.id = e.game_id;

COMMENT ON VIEW public.car_entries_api IS
    'Query-friendly projection of public.car_entries for the ForzaHelper backend.';

COMMIT;
"""

# Largest load file, in bytes. The Supabase SQL editor rejects a 1 MB query.
MAX_PART_BYTES = 200_000

LOAD = """\
-- {out}  (generated by tools/build_games_sql.py -- do not edit)
--
-- Part {part} of {parts} of the {label} cars from carlist/{file}: {rows} of {count} rows.
-- Run 05_games_schema.sql first. The parts can run in any order, and each is
-- safe to run again: rows are updated in place.{delete_note}

BEGIN;
{delete}
INSERT INTO public.car_entries ({columns}) VALUES
{values}
ON CONFLICT (id) DO UPDATE SET
{updates};

-- {count} once all {parts} parts have run.
SELECT count(*) AS {game}_cars FROM public.car_entries WHERE game_id = '{game}';

COMMIT;
"""

DELETE = """
-- {label} rows no longer in the workbook.
DELETE FROM public.car_entries
 WHERE game_id = '{game}'
   AND NOT (id = ANY (ARRAY[
{ids}
   ]::text[]));
"""


def main() -> int:
    notes: list[str] = []
    cars: list[dict] = []
    per_game: dict[str, list[dict]] = {}
    for game, *_ in GAMES:
        per_game[game] = read_game(game, notes)
        cars.extend(per_game[game])
    assign_car_keys(cars, notes)

    games_upsert = (
        "INSERT INTO public.games (id, short_name, name, sort_order, pi_scale) VALUES\n"
        + ",\n".join(
            f"    ({sql_literal(i)}, {sql_literal(s)}, {sql_literal(n)}, {o}, {sql_literal(p)})"
            for i, s, n, o, p in GAMES
        )
        + "\nON CONFLICT (id) DO UPDATE SET short_name = EXCLUDED.short_name,"
        " name = EXCLUDED.name, sort_order = EXCLUDED.sort_order,"
        " pi_scale = EXCLUDED.pi_scale;"
    )
    (OUT_DIR / "05_games_schema.sql").write_text(
        SCHEMA.format(games_upsert=games_upsert), encoding="ascii", newline="\n"
    )

    # Files from earlier runs, which may have had more parts or none.
    for game, *_ in GAMES:
        for old in OUT_DIR.glob(SOURCES[game]["out"] + "*.sql"):
            old.unlink()

    written: list[str] = []
    for game, label, *_ in GAMES:
        rows = per_game[game]
        lines = [
            "  ("
            + ", ".join(
                (jsonb_literal(c[col]) if c[col] is not None else "NULL")
                if col in JSON_COLUMNS else sql_literal(c[col])
                for col in CORE
            )
            + ")"
            for c in rows
        ]
        # Ids alone are small, so the stale-row delete for the whole game fits
        # in part 1 alongside its share of the rows.
        delete = DELETE.format(
            label=label, game=game,
            ids=",\n".join("     " + sql_literal(c["id"]) for c in rows),
        )
        chunks: list[list[str]] = [[]]
        size = len(delete)
        for line in lines:
            if chunks[-1] and size + len(line) > MAX_PART_BYTES:
                chunks.append([])
                size = 0
            chunks[-1].append(line)
            size += len(line) + 2
        for n, chunk in enumerate(chunks, start=1):
            name = f"{SOURCES[game]['out']}_part{n}.sql"
            sql = LOAD.format(
                out=name, label=label, file=SOURCES[game]["file"], game=game,
                part=n, parts=len(chunks), rows=len(chunk), count=len(rows),
                delete=delete if n == 1 else "",
                delete_note=(
                    f"\n-- This part also removes {label} rows no longer in the workbook."
                    if n == 1 else ""
                ),
                columns=", ".join(CORE),
                values=",\n".join(chunk),
                updates=",\n".join(f"    {col} = EXCLUDED.{col}" for col in CORE if col != "id"),
            )
            (OUT_DIR / name).write_text(sql, encoding="ascii", newline="\n")
            written.append(f"db/{name} ({len(sql.encode()) // 1024} KB)")

    linked = {}
    for car in cars:
        linked.setdefault(car["car_key"], set()).add(car["game_id"])
    multi = sum(1 for g in linked.values() if len(g) > 1)
    print("Cars per game: " + ", ".join(f"{g.upper()} {len(per_game[g])}" for g in per_game))
    print(f"Distinct cars: {len(linked)}; in more than one game: {multi}")
    for note in notes:
        print("  note:", note)
    print("Wrote db/05_games_schema.sql and:")
    for name in written:
        print("  " + name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
