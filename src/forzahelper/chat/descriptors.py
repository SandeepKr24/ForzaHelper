"""Descriptive words: the ones given a fixed meaning, and the ones left over.

"Lightweight" or "touge" carries no number, but it is too common in Forza
challenges to ignore. Each such word maps to a rule written out here: a filter
the user can see and edit (lightweight -> under 2,600 lb), a ranking
preference (touge -> handling stat), or both. Every rule applied is announced.

Any other word that nothing could use is reported back ("Couldn't use:
realistic") instead of being dropped without notice.

Deterministic, and applied after either extractor, so a word means the same
thing however the message was read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..models import CarFilters
from .extraction import _COUNTRY_SYNONYMS, _DRIVETRAIN_SYNONYMS, RuleBasedExtractor

LIGHTWEIGHT_MAX_LB = 2_600


@dataclass(frozen=True)
class Descriptor:
    words: tuple[str, ...]
    # Applied only when the message gives no number for the same filter, and
    # never to loosen a tighter value already in place.
    weight_lb_max: int | None = None
    prefer: tuple[str, ...] = ()
    note: str = ""
    phrases: tuple[str, ...] = field(default=())


DESCRIPTORS: tuple[Descriptor, ...] = (
    Descriptor(
        words=("lightweight", "light", "featherweight"),
        weight_lb_max=LIGHTWEIGHT_MAX_LB,
        prefer=("light",),
        note=(
            '"{word}" was read as a weight under 2,600 lb, and lighter cars rank higher. '
            "Change the weight in the table, or give a number such as "
            '"under 2,400 lb".'
        ),
    ),
    Descriptor(
        words=(
            "touge", "mountain", "canyon", "twisty", "twisties", "hillclimb",
            "nimble", "agile", "handling", "corners", "cornering",
        ),
        prefer=("handling",),
        note='"{word}" has no filter of its own, so cars are ranked by their handling stat.',
    ),
    Descriptor(
        words=("drag", "launch"),
        prefer=("acceleration",),
        note='"{word}" has no filter of its own, so cars are ranked by their acceleration stat.',
    ),
    Descriptor(
        words=("highway", "speedtrap", "speedtraps"),
        phrases=("top speed", "speed trap", "speed traps"),
        prefer=("speed",),
        note='"{word}" has no filter of its own, so cars are ranked by their speed stat.',
    ),
)


def _matches(descriptor: Descriptor, text: str) -> str | None:
    """The first of the descriptor's words the text contains, as written."""
    for word in (*descriptor.phrases, *descriptor.words):
        m = re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", text, re.I)
        if m:
            return m.group(0)
    return None


def apply_descriptors(
    message: str, filters: CarFilters, previous: CarFilters | None = None
) -> tuple[CarFilters, list[str]]:
    """Apply the rules for the descriptive words in `message`, with a note each.

    `previous` is the filter set before this turn: a weight the extractor
    changed this turn was asked for, so the rule leaves it alone.
    """
    asked = RuleBasedExtractor().extract(message, CarFilters())
    weight_stated = asked.weight_lb_min is not None or asked.weight_lb_max is not None
    if previous is not None and filters.weight_lb_max != previous.weight_lb_max:
        weight_stated = True

    update: dict[str, object] = {}
    prefer = list(filters.prefer or [])
    notes: list[str] = []
    for descriptor in DESCRIPTORS:
        word = _matches(descriptor, message)
        if word is None:
            continue
        applied = False
        cap = descriptor.weight_lb_max
        if cap is not None and not weight_stated:
            current = filters.weight_lb_max
            low = filters.weight_lb_min
            if (current is None or current > cap) and (low is None or low <= cap):
                update["weight_lb_max"] = cap
                applied = True
        for p in descriptor.prefer:
            if p not in prefer:
                prefer.append(p)
                applied = True
        if applied:
            notes.append(descriptor.note.format(word=word.capitalize()))
    if prefer != (filters.prefer or []):
        update["prefer"] = prefer
    return (filters.model_copy(update=update) if update else filters), notes


# Words that carry no constraint of their own: grammar, filler, and the words
# around numbers and units the parsers read.
_STOPWORDS = frozenset(
    """
    a an the and or but nor with without for of to in on at by from into as so
    i im i'm me my we us our you your it its it's this that these those which
    what who whose there here is are was were be been being am do does did
    can could would should will shall may might must please pls thanks thank
    want wanted need needs needed looking look find show give get got list
    some any something anything one ones thing things kind kinds type types
    sort sorts option options choice choices pick picks suggest suggestion
    car cars vehicle vehicles ride rides auto autos model models make makes
    only just also too now then still again instead even really very quite
    like such than more less most least much many few under over below above
    between around about roughly approx approximately near close within up
    no not max maximum min minimum cheaper newer older after before since
    until later onwards onward built plus ish
    hp horsepower bhp power kg kgs kilo kilos kilogram kilograms lb lbs pound
    pounds weight weighing weighs weigh torque nm ft lb-ft newton metres meters
    cr credit credits price priced cost costs costing year years
    pi class classes drivetrain drive wheel wheels
    race races racing challenge challenges event events build builds tune
    forza horizon game games fh fh4 fh5 fh6 all every
    start over reset clear filters filter new search forget
    """.split()
)

# Vague words that are used once the field they are vague about is set:
# "cheap Japanese cars under 50k" uses "cheap" through the price.
_VAGUE_FIELDS: dict[str, tuple[str, ...]] = {
    "cheap": ("price_cr_max",),
    "affordable": ("price_cr_max",),
    "budget": ("price_cr_max",),
    "inexpensive": ("price_cr_max",),
    "expensive": ("price_cr_min",),
    "powerful": ("horsepower_min", "horsepower_target"),
    "fast": ("horsepower_min", "horsepower_target", "pi_min", "pi_class"),
    "quick": ("horsepower_min", "horsepower_target", "pi_min", "pi_class"),
    "old": ("year_max",),
    "classic": ("year_max",),
    "modern": ("year_min",),
    "recent": ("year_min",),
}

_PHRASES = tuple(
    sorted(
        {p for p in (*_COUNTRY_SYNONYMS, *_DRIVETRAIN_SYNONYMS) if " " in p or "-" in p}
        | {p for d in DESCRIPTORS for p in d.phrases},
        key=len,
        reverse=True,
    )
)
_KNOWN = (
    set(_COUNTRY_SYNONYMS)
    | set(_DRIVETRAIN_SYNONYMS)
    | {w for d in DESCRIPTORS for w in d.words}
    | {"s1", "s2", "x"}
)


_DECADE = re.compile(r"(?:19|20)?\d0'?s")


def unused_terms(message: str, filters: CarFilters, skip: set[str] | None = None) -> list[str]:
    """Words of `message` that no filter, ranking rule or parser used.

    A word counts as used when a rule knows it, or when it appears in one of
    the filter values set (a make, model or type the model extractor read).
    `skip` holds words already raised another way, such as a clarification.
    """
    text = message.lower()
    for phrase in _PHRASES:
        text = re.sub(rf"(?<![\w-]){re.escape(phrase)}(?![\w-])", " ", text)
    values: list[str] = []
    for key, value in filters.active().items():
        if isinstance(value, list):
            values += [str(v) for v in value]
        elif isinstance(value, str):
            values.append(value)
    in_values = set(re.findall(r"[a-z0-9]+", " ".join(values).lower()))

    out: list[str] = []
    for word in re.findall(r"[a-z0-9][a-z0-9'-]*", text):
        word = word.strip("'-")
        if word[0].isdigit():
            # Numbers are read by the parsers; a decade such as "90s" only
            # when a year was set from it.
            if not _DECADE.fullmatch(word):
                continue
            if filters.year_min is not None or filters.year_max is not None or word in out:
                continue
            out.append(word)
            continue
        if (
            len(word) < 2
            or word in _STOPWORDS
            or word in _KNOWN
            or word in in_values
            or (skip and word in skip)
            # "90s", "lightest", "cars" -> "car": plain inflections.
            or word.rstrip("s") in _STOPWORDS | _KNOWN
            or word in out
        ):
            continue
        fields = _VAGUE_FIELDS.get(word)
        if fields and any(getattr(filters, f) not in (None, []) for f in fields):
            continue
        out.append(word)
    return out
