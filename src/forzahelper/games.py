"""The Forza Horizon titles the data covers.

Mirrors the `public.games` table (see tools/build_games_sql.py). Kept in code
as well because request validation needs the ids before any query runs, and
because recognising a game named in a chat message must not cost a round trip.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

GameId = Literal["fh6", "fh5", "fh4"]


@dataclass(frozen=True)
class Game:
    id: str
    label: str
    name: str
    order: int
    # Games with the same scale have comparable PI numbers. FH6 moved every
    # class band down by 100 PI and added class R.
    pi_scale: str


GAMES: tuple[Game, ...] = (
    Game("fh6", "FH6", "Forza Horizon 6", 1, "fh6"),
    Game("fh5", "FH5", "Forza Horizon 5", 2, "fh4-fh5"),
    Game("fh4", "FH4", "Forza Horizon 4", 3, "fh4-fh5"),
)
GAME_IDS: tuple[str, ...] = tuple(g.id for g in GAMES)
BY_ID: dict[str, Game] = {g.id: g for g in GAMES}
DEFAULT_GAMES: tuple[str, ...] = ("fh6",)


def ordered(game_ids) -> list[str]:
    """Known ids, deduplicated, in display order (FH6, FH5, FH4)."""
    wanted = {str(g).strip().lower() for g in game_ids}
    return [g for g in GAME_IDS if g in wanted]


def labels(game_ids) -> str:
    """'FH6', 'FH6 and FH5', 'FH6, FH5 and FH4'."""
    names = [BY_ID[g].label for g in ordered(game_ids)]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def mixes_pi_scales(game_ids) -> bool:
    """True when the selection holds games whose PI numbers are not comparable."""
    return len({BY_ID[g].pi_scale for g in ordered(game_ids)}) > 1


_ALL_GAMES = re.compile(
    r"\b(all|every|each|any)\s+(three\s+|3\s+)?(games|titles|horizons?)\b"
    r"|\b(all|every)\s+(forza\s+)?horizon\s+games\b",
    re.I,
)
_ONE_GAME = re.compile(
    r"\b(?:fh|forza\s*horizon|horizon)\s*-?\s*([456])\b",
    re.I,
)


def games_named(message: str) -> list[str] | None:
    """The games a message names, in display order, or None if it names none.

    "FH5 AWD cars" -> ["fh5"]; "compare FH4 and Forza Horizon 6" -> ["fh6",
    "fh4"]; "across all games" -> every game. Deterministic, so a model can
    never switch the user's game selection on a guess.
    """
    if _ALL_GAMES.search(message):
        return list(GAME_IDS)
    found = {f"fh{m.group(1)}" for m in _ONE_GAME.finditer(message)}
    return ordered(found) or None
