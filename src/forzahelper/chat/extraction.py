"""Natural language -> CarFilters.

The extractor is the only place an LLM is involved in deciding *what* to search
for, and its output is validated by Pydantic before anything touches the
database. It never emits SQL (doc sections 10 and 23).

Two implementations share one interface:

  * `LangChainExtractor` -- a real model, via LangChain structured output.
  * `RuleBasedExtractor`  -- a deterministic parser covering the common phrasings.

The rule-based one is not a toy stub: it keeps the whole pipeline, the tests and
local development working with no API key and no network call, and it is the
fallback when the model is unavailable or returns something invalid.
"""

from __future__ import annotations

import logging
import re
from typing import Protocol

from ..config import Settings, get_settings
from ..models import CarFilters

logger = logging.getLogger(__name__)


class ConstraintExtractor(Protocol):
    """Turns a message plus the conversation's current filters into new filters."""

    def extract(self, message: str, current: CarFilters) -> CarFilters: ...

_COUNTRY_SYNONYMS = {
    "japanese": "Japan",
    "jdm": "Japan",
    "japan": "Japan",
    "german": "Germany",
    "germany": "Germany",
    "italian": "Italy",
    "italy": "Italy",
    "american": "USA",
    "america": "USA",
    "usa": "USA",
    "us": "USA",
    "british": "UK",
    "britain": "UK",
    "uk": "UK",
    "english": "UK",
    "french": "France",
    "france": "France",
    "korean": "Korea",
    "korea": "Korea",
    "swedish": "Sweden",
    "sweden": "Sweden",
    "australian": "Australia",
    "australia": "Australia",
    "chinese": "China",
    "china": "China",
}

_DRIVETRAIN_SYNONYMS = {
    "awd": "AWD",
    "4wd": "AWD",
    "four wheel drive": "AWD",
    "all wheel drive": "AWD",
    "all-wheel drive": "AWD",
    "quattro": "AWD",
    "rwd": "RWD",
    "rear wheel drive": "RWD",
    "rear-wheel drive": "RWD",
    "fwd": "FWD",
    "front wheel drive": "FWD",
    "front-wheel drive": "FWD",
}

_MULTIPLIERS = {"k": 1_000, "m": 1_000_000}

# A number followed by one of these is a quantity, not a price: "under 500 hp"
# must not also read as "under 500 CR".
_UNIT_AHEAD = r"(?!\s*(?:hp|horsepower|bhp|kg|kgs|kilos?|kilograms?|lbs?|pounds?|lb-ft|nm)\b)"

_NUMBER = r"(\d[\d,]*(?:\.\d+)?)"
_TO = r"\s*(?:-|–|to|and)\s*"
_RANGE = rf"(?:between\s*)?{_NUMBER}{_TO}{_NUMBER}\s*"
# Prices take a k or m suffix on either end: "50k-100k", "1.5m to 2m".
_PRICE_RANGE = rf"(?:between\s*)?{_NUMBER}\s*([km])?{_TO}{_NUMBER}\s*([km])?\s*"
_KG_PER_LB = 0.45359237
_NM_PER_LBFT = 1.35582

_HP_UNIT = r"(?:hp|horsepower|bhp)\b"
_TORQUE_UNIT = r"(lb[- ]?ft|ft[- ]?lbs?|lbs?[- ]?ft|nm|newton[- ]?met(?:er|re)s?)\b"
# "lb" in "lb-ft" is torque, not weight.
_WEIGHT_UNIT = r"(kg|kgs|kilos?|kilograms?|lbs?|pounds?)\b(?![- ]?ft)"

# Words that make a number a lower bound, an upper bound or a rough target,
# before it ("minimum of 250 hp") or after it ("250 hp or more"). "no more
# than" is an upper bound, so "more than" must not match inside it.
_LOWER = (
    r"(?:at\s+least|no\s+less\s+than|not\s+less\s+than|(?<!no\s)(?<!not\s)more\s+than"
    r"|over|above|min(?:imum)?(?:\s+of)?|>=?)"
)
_UPPER = (
    r"(?:at\s+most|no\s+more\s+than|not\s+more\s+than|(?<!no\s)(?<!not\s)less\s+than"
    r"|under|below|max(?:imum)?(?:\s+of)?|up\s+to|<=?)"
)
_APPROX = r"(?:around|about|roughly|approx(?:imately)?|near|close\s+to|~)"
_LOWER_AFTER = r"(?:\+|or\s+more|or\s+above|or\s+over|min(?:imum)?\b|at\s+least)"
_UPPER_AFTER = r"(?:or\s+less|or\s+under|or\s+below|max(?:imum)?\b|at\s+most)"


def _bounded(text: str, unit: str) -> dict[str, tuple[float, str] | None]:
    """The lower bound, upper bound and rough target given for one quantity.

    `unit` must capture the unit word, so a value can be converted by it. Each
    entry is (number, unit) or None.
    """

    def find(*patterns: str) -> tuple[float, str] | None:
        for pattern in patterns:
            m = re.search(pattern, text)
            if m:
                return float(m.group(1).replace(",", "")), m.group(2)
        return None

    return {
        "low": find(
            rf"{_LOWER}\s*{_NUMBER}\s*{unit}",
            rf"{_NUMBER}\s*\+\s*{unit}",
            rf"{_NUMBER}\s*{unit}\s*{_LOWER_AFTER}",
        ),
        "high": find(
            rf"{_UPPER}\s*{_NUMBER}\s*{unit}",
            rf"{_NUMBER}\s*{unit}\s*{_UPPER_AFTER}",
        ),
        "approx": find(rf"{_APPROX}\s*{_NUMBER}\s*{unit}"),
    }


def _to_lb(value: float, unit: str) -> float:
    return value / _KG_PER_LB if unit.startswith("k") else value


def _to_lbft(value: float, unit: str) -> float:
    return value / _NM_PER_LBFT if unit.startswith(("nm", "newton")) else value


def approximate_ranges(
    message: str, settings: Settings | None = None, bare: bool = False
) -> tuple[dict[str, int], list[str]]:
    """"Around 1000 kg" and "about 400 lb-ft" as explicit ranges, with a note
    saying which range was used.

    Horsepower has its own target field, widened downstream; weight and torque
    do not, so their band is applied here, with the same tolerance. The model
    extractor applies this too, so a rough weight means the same range however
    the message was read. With `bare`, a plain "1200 kg" counts as a rough
    target as well (the rule-based reading; the model judges that itself).
    """
    settings = settings or get_settings()
    pct = settings.default_tolerance_pct
    text = message.lower()
    update: dict[str, int] = {}
    notes: list[str] = []
    for key, unit, to_base, base_unit in (
        ("weight_lb", _WEIGHT_UNIT, _to_lb, "lb"),
        ("torque_lbft", _TORQUE_UNIT, _to_lbft, "lb-ft"),
    ):
        found = _bounded(text, unit)["approx"]
        if not found and bare:
            m = re.search(rf"{_NUMBER}\s*{unit}", text)
            found = (float(m.group(1).replace(",", "")), m.group(2)) if m else None
        if not found:
            continue
        value, written = found
        low_w, high_w = value * (1 - pct), value * (1 + pct)
        update[f"{key}_min"] = int(to_base(low_w, written))
        update[f"{key}_max"] = -int(-to_base(high_w, written) // 1)
        shown = "kg" if written.startswith("k") else "Nm" if written.startswith(("nm", "newton")) else base_unit
        notes.append(
            f"Around {value:,.0f} {shown} was interpreted as {low_w:,.0f}-{high_w:,.0f} "
            f"{shown} (+/-{round(pct * 100)}%)."
        )
    return update, notes


def explicit_ranges(message: str) -> dict[str, int | None]:
    """Explicit numeric ranges, read exactly:

        power   "450-550 hp"
        weight  "1080-1320 kg", "between 2400 and 2900 lb"
        torque  "400-490 lb-ft", "540-660 Nm"
        PI      "PI 700-800", "700 to 800 PI"
        price   "50k-100k CR", "between 50,000 and 100,000 credits"

    Weight is stored in pounds and torque in lb-ft, so kilograms and newton
    metres are converted here, widened to whole units so a range never
    shrinks. The model extractor applies this too: a unit conversion is
    arithmetic, not something to leave to a model.
    """
    text = message.lower()
    update: dict[str, int | None] = {}

    def num(s: str) -> float:
        return float(s.replace(",", ""))

    def bounds(m, scale: float = 1.0) -> tuple[int, int]:
        low, high = sorted((num(m.group(1)) * scale, num(m.group(2)) * scale))
        return int(low), -int(-high // 1)

    m = re.search(_RANGE + _HP_UNIT, text)
    if m:
        low, high = bounds(m)
        update.update(horsepower_min=low, horsepower_max=high, horsepower_target=None)

    m = re.search(_RANGE + _WEIGHT_UNIT, text)
    if m:
        low, high = bounds(m, 1 / _KG_PER_LB if m.group(3).startswith("k") else 1.0)
        update.update(weight_lb_min=low, weight_lb_max=high)

    m = re.search(_RANGE + _TORQUE_UNIT, text)
    if m:
        metric = m.group(3).startswith(("nm", "newton"))
        low, high = bounds(m, 1 / _NM_PER_LBFT if metric else 1.0)
        update.update(torque_lbft_min=low, torque_lbft_max=high)

    m = re.search(rf"\bpi\s*(?:of\s*|from\s*)?{_RANGE}", text) or re.search(_RANGE + r"pi\b", text)
    if m:
        low, high = bounds(m)
        if high <= 999:
            update.update(pi_min=low, pi_max=high)

    m = re.search(_PRICE_RANGE + r"(cr|credits?)?\b" + _UNIT_AHEAD, text)
    # Without "CR", only a k or m suffix says the numbers are money.
    if m and (m.group(5) or m.group(2) or m.group(4)):
        low = _parse_amount(m.group(1), m.group(2) or m.group(4))
        high = _parse_amount(m.group(3), m.group(4) or m.group(2))
        update.update(price_cr_min=min(low, high), price_cr_max=max(low, high))
    return update


def _parse_amount(number: str, suffix: str | None) -> int:
    value = float(number.replace(",", ""))
    if suffix:
        value *= _MULTIPLIERS[suffix.lower()]
    return int(value)


class RuleBasedExtractor:
    """Deterministic parser for the common request shapes.

    Returns a *delta* merged onto the current filters, so follow-up turns such
    as "only Japanese cars" narrow the existing search rather than replacing it
    (doc section 17).
    """

    _RESET_PATTERN = re.compile(
        r"\b(start over|reset|clear (the )?filters|new search|forget that)\b", re.I
    )

    def extract(self, message: str, current: CarFilters) -> CarFilters:
        text = message.lower()
        if self._RESET_PATTERN.search(text):
            # Starting over clears the constraints, not the game selection.
            current = CarFilters(games=current.games)

        update: dict[str, object] = {}

        m = re.search(
            r"(?:under|below|less than|cheaper than|max(?:imum)?|up to|within)\s*"
            # The whole number, never a prefix of it: "under 2,500 lb" must
            # not read as a price of 2.
            r"(?:cr\s*)?\$?([\d,.]*\d)(?![\d,.])\s*([km])?\b" + _UNIT_AHEAD,
            text,
        )
        if m:
            update["price_cr_max"] = _parse_amount(m.group(1), m.group(2))
        m = re.search(
            r"(?:over|above|more than|at least|min(?:imum)?)\s*(?:cr\s*)?\$?"
            r"([\d,.]*\d)(?![\d,.])\s*([km])?\s*(?:cr|credits?)\b",
            text,
        )
        if m:
            update["price_cr_min"] = _parse_amount(m.group(1), m.group(2))

        # --- power, weight, torque ---------------------------------------
        # A bound ("minimum of 250 hp", "under 1200 kg") or a rough target
        # ("around 500 hp"); a plain "500 hp" is a target too. Each quantity is
        # read on its own, so one sentence can constrain all three.
        hp = _bounded(text, r"(hp|horsepower|bhp)\b")
        if hp["low"] or hp["high"]:
            if hp["low"]:
                update["horsepower_min"] = int(hp["low"][0])
            if hp["high"]:
                update["horsepower_max"] = -int(-hp["high"][0] // 1)
        elif hp["approx"]:
            update["horsepower_target"] = int(hp["approx"][0])
        else:
            m = re.search(rf"{_NUMBER}\s*(?:hp|horsepower|bhp)\b", text)
            if m:
                update["horsepower_target"] = int(float(m.group(1).replace(",", "")))

        approx, _ = approximate_ranges(message, bare=True)
        update.update(approx)
        for key, unit, to_base in (
            ("weight_lb", _WEIGHT_UNIT, _to_lb),
            ("torque_lbft", _TORQUE_UNIT, _to_lbft),
        ):
            found = _bounded(text, unit)
            if not (found["low"] or found["high"]):
                continue
            # A stated bound wins over a rough target: the band is dropped and
            # only the bounds given are kept.
            update.pop(f"{key}_min", None)
            update.pop(f"{key}_max", None)
            if found["low"]:
                update[f"{key}_min"] = int(to_base(*found["low"]))
            if found["high"]:
                update[f"{key}_max"] = -int(-to_base(*found["high"]) // 1)

        # --- year --------------------------------------------------------
        # Four digits starting 19 or 20 and not followed by a unit, so "up to
        # 1000 kg" is a weight, never a year.
        m = re.search(
            r"\b(?:from|after|since|newer than|built)?\s*((?:19|20)\d{2})\s*"
            r"(?:or later|or newer|\+|onwards?)\b" + _UNIT_AHEAD,
            text,
        )
        if m:
            update["year_min"] = int(m.group(1))
        m = re.search(r"\b(?:before|older than|up to|until)\s*((?:19|20)\d{2})\b" + _UNIT_AHEAD, text)
        if m:
            update["year_max"] = int(m.group(1))
        m = re.search(r"\bbetween\s*(\d{4})\s*(?:and|-|to)\s*(\d{4})\b" + _UNIT_AHEAD, text)
        if m:
            update["year_min"] = int(m.group(1))
            update["year_max"] = int(m.group(2))

        # --- drivetrain --------------------------------------------------
        drivetrains = {
            canonical
            for phrase, canonical in _DRIVETRAIN_SYNONYMS.items()
            if re.search(rf"\b{re.escape(phrase)}\b", text)
        }
        if drivetrains:
            update["drivetrain"] = sorted(drivetrains)

        # --- country -----------------------------------------------------
        countries = {
            canonical
            for word, canonical in _COUNTRY_SYNONYMS.items()
            if re.search(rf"\b{re.escape(word)}\b", text)
        }
        if countries:
            update["country"] = sorted(countries)

        # --- PI class ----------------------------------------------------
        classes = re.findall(r"\b(?:class\s+)?(s1|s2|[abcdr])\s+class\b", text)
        classes += re.findall(r"\bclass\s+(s1|s2|[abcdr])\b", text)
        if classes:
            update["pi_class"] = sorted({c.upper() for c in classes})

        # Explicit ranges are read last and win over the looser hp patterns.
        update.update(explicit_ranges(message))
        return current.model_copy(update=update)


_SYSTEM_PROMPT = """\
You convert a Forza Horizon car request into structured search filters.

You are given the filters already active in this conversation. Return the
COMPLETE updated filter set: keep constraints the user has not changed, apply
the ones they just asked for, and drop only what they explicitly removed.

Rules:
- Only use the fields in the schema. Never write SQL.
- Copy `games` unchanged from the active filters. The app decides which games
  to search; a game named in the message (FH4, FH5, FH6) is handled for you and
  is not a make, model or any other filter value.
- Use null for anything the user did not constrain. Never invent a value.
- "around N hp" / "about N hp" -> set horsepower_target to N and leave
  horsepower_min and horsepower_max null. A tolerance is applied downstream.
  Only set horsepower_min/max when the user gives an explicit bound or range.
- Prices are in in-game credits (CR). "90k" means 90000.
- Weight filters are in pounds (weight_lb_min/max). Convert kilograms to
  pounds (1 kg = 2.20462 lb).
- Torque filters are in lb-ft (torque_lbft_min/max). Convert newton metres
  to lb-ft (1 lb-ft = 1.35582 Nm).
- "450-550 hp" is an explicit range: horsepower_min 450, horsepower_max 550.
- "Minimum of 250 hp and max 500 hp", "at least 250 hp", "no more than 500
  hp": horsepower_min / horsepower_max. The same wording applies to weight and
  torque.
- "Around 1000 kg" / "about 400 lb-ft": a band of +/-10% around the value,
  converted to the stored unit (1000 kg -> weight_lb_min 1984, weight_lb_max
  2426).
- Map nationalities to the country values listed below (e.g. "Japanese" ->
  "Japan", "American" -> "USA"), and drivetrain words to the drivetrain values
  ("all wheel drive" -> "AWD").
- Several values joined by "or", "and", commas or slashes are ALL kept, as a
  list: "American or Japanese AWD or RWD cars" -> country ["USA", "Japan"],
  drivetrain ["AWD", "RWD"]. Never keep only the first.
- Vague words such as "cheap", "fast" or "good" have no numeric meaning. Do NOT
  guess a threshold for them -- leave the relevant field null.
- If the user names a country, make, type or class that is NOT in the lists
  below, record it anyway, exactly as they wrote it. Never drop a constraint
  because its value is unfamiliar: returning no cars is the correct answer to a
  request the data cannot satisfy, and quietly ignoring part of the request is
  not. This is different from a vague word, which constrains nothing at all.

Valid values currently present in the database:
{vocabulary}
"""


class LangChainExtractor:
    """Structured-output extraction through LangChain.

    Any failure -- no credentials, a network error, or output that fails
    validation -- falls back to the rule-based extractor rather than failing the
    request or letting an unvalidated object through.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._fallback = RuleBasedExtractor()
        self._model = None
        self._use_temperature = True

    def _build_model(self):
        from langchain.chat_models import init_chat_model

        kwargs: dict[str, object] = {"max_tokens": self.settings.llm_max_tokens}
        if self._use_temperature:
            kwargs["temperature"] = 0
        if self.settings.llm_provider:
            kwargs["model_provider"] = self.settings.llm_provider
        if self.settings.llm_api_key:
            kwargs["api_key"] = self.settings.llm_api_key
        if self.settings.llm_timeout_s:
            kwargs["timeout"] = self.settings.llm_timeout_s

        model = init_chat_model(self.settings.llm_model, **kwargs)
        return model.with_structured_output(CarFilters)

    def _get_model(self):
        if self._model is None:
            self._model = self._build_model()
        return self._model

    @staticmethod
    def _is_unsupported_sampling_error(exc: Exception) -> bool:
        text = str(exc).lower()
        return "temperature" in text and (
            "deprecated" in text or "not supported" in text or "unsupported" in text
        )

    def _vocabulary(self) -> str:
        from ..search import filter_metadata

        meta = filter_metadata()["categorical"]
        lines = []
        for key in ("drivetrain", "pi_class", "country", "rarity", "acquisition_methods"):
            lines.append(f"- {key}: {', '.join(meta[key])}")
        lines.append(f"- car_type: {', '.join(meta['car_type'])}")
        lines.append(f"- make: {len(meta['make'])} manufacturers, matched exactly")
        return "\n".join(lines)

    def _prompt(self, message: str, current: CarFilters) -> list[tuple[str, str]]:
        return [
            ("system", _SYSTEM_PROMPT.format(vocabulary=self._vocabulary())),
            (
                "human",
                f"Currently active filters (JSON):\n"
                f"{current.model_dump_json(exclude_none=True)}\n\n"
                f"User message:\n{message}",
            ),
        ]

    def extract(self, message: str, current: CarFilters) -> CarFilters:
        prompt = self._prompt(message, current)
        try:
            try:
                result = self._get_model().invoke(prompt)
            except Exception as exc:
                if not (self._use_temperature and self._is_unsupported_sampling_error(exc)):
                    raise
                logger.info(
                    "%s rejects temperature; retrying without sampling parameters.",
                    self.settings.llm_model,
                )
                self._use_temperature = False
                self._model = self._build_model()
                result = self._model.invoke(prompt)

            filters = CarFilters.model_validate(
                result if isinstance(result, dict) else result.model_dump()
            )
            # Rough weights and torques get the standard band, and explicit
            # ranges are parsed exactly, whatever the model made of them.
            approx, _ = approximate_ranges(message, self.settings)
            ranges = {**approx, **explicit_ranges(message)}
            if not ranges:
                return filters
            # Re-validated, so a band that crosses a bound the model kept from
            # an earlier turn fails here and falls back instead of later.
            return CarFilters.model_validate({**filters.model_dump(), **ranges})
        except Exception:
            logger.warning(
                "LLM constraint extraction failed; using rule-based fallback",
                exc_info=True,
            )
            return self._fallback.extract(message, current)


def get_extractor(settings: Settings | None = None) -> ConstraintExtractor:
    """Pick an extractor based on configuration.

    Without a configured model, the rule-based extractor is used, so the API is
    fully functional before any LLM credentials exist.
    """
    settings = settings or get_settings()
    if settings.llm_model:
        return LangChainExtractor(settings)
    logger.info("No FH_LLM_MODEL configured; using the rule-based extractor.")
    return RuleBasedExtractor()
