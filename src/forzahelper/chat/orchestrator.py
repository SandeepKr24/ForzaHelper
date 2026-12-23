"""Chat orchestration.

A thin layer over the deterministic search. The order is fixed:

    message -> extract -> validate -> apply tolerance -> SQL -> rank
            -> relax if empty -> structured response

The prose in `message` is a summary of what the structured fields already say.
The frontend renders `filters`, `results` and `interpretations`; it must never
need to parse the prose to know what matched.
"""

from __future__ import annotations

import re

from ..config import Settings, get_settings
from ..games import GAME_IDS, games_named, labels
from ..interpret import apply_tolerance, find_relaxations
from ..models import (
    CarFilters,
    ChatRequest,
    ChatResponse,
    ConversationState,
    SearchRequest,
)
from ..search import describe_unknown, search_cars, unknown_filter_values
from .descriptors import apply_descriptors, unused_terms
from .extraction import (
    ConstraintExtractor,
    RuleBasedExtractor,
    approximate_ranges,
    get_extractor,
    kept_filters,
)

# Words that imply a threshold the user has not actually given. Rather than
# invent a number, the assistant says what it needs.
_VAGUE_TERMS = {
    "cheap": "a maximum price in CR",
    "affordable": "a maximum price in CR",
    "budget": "a maximum price in CR",
    "expensive": "a minimum price in CR",
    "fast": "a target horsepower, top PI, or a PI class",
    "quick": "a target horsepower or a PI class",
    "powerful": "a target or minimum horsepower",
    "good": "which quality matters -- power, price, or PI",
    "best": "which quality matters -- power, price, or PI",
}


def _vague_term(message: str) -> str | None:
    text = message.lower()
    return next((t for t in _VAGUE_TERMS if re.search(rf"\b{t}\b", text)), None)


def _clarification_for(message: str, filters: CarFilters) -> str | None:
    """Ask about vague wording, but only when it left the search unconstrained."""
    if filters.constraints():
        return None
    term = _vague_term(message)
    if term is None:
        return None
    need = _VAGUE_TERMS[term]
    return (
        "I did not apply a filter for that, because it depends on what you mean. "
        f"Could you give me {need}?"
    )


def _summarise(
    filters: CarFilters,
    total: int,
    shown: int,
    relaxed_count: int,
    unknown_reasons: list[str],
) -> str:
    if total == 0:
        if unknown_reasons:
            # The request named something the dataset does not have, so this is
            # not a near miss -- nothing could ever match it.
            reason = " ".join(unknown_reasons)
            if relaxed_count:
                return (
                    f"No eligible cars found. {reason} Here are the closest "
                    f"alternatives, each with the constraint that had to change."
                )
            return f"No eligible cars found. {reason}"
        if relaxed_count:
            return (
                "No exact matches. Here are the closest alternatives, each with "
                "the constraint that had to change."
            )
        return (
            "No cars match those constraints, and loosening any single one of "
            "them did not help either."
        )

    if not filters.constraints():
        return f"Showing {shown} of {total} cars."
    body = f"I found {total} car{'s' if total != 1 else ''} matching your requirements."
    if shown < total:
        body += f" Showing the top {shown}."
    return body


def chat(
    request: ChatRequest,
    extractor: ConstraintExtractor | None = None,
    settings: Settings | None = None,
) -> ChatResponse:
    """Run one conversational turn."""
    settings = settings or get_settings()
    extractor = extractor or get_extractor(settings)

    state = request.conversation

    # 1. Extract, carrying forward the constraints already in play.
    raw_filters = extractor.extract(request.message, state.active_filters)

    # 2. Re-validate: the extractor's output is untrusted input either way.
    filters = CarFilters.model_validate(raw_filters.model_dump())
    # The garage filter belongs to the Cars page, never to a chat message.
    if filters.ids is not None:
        filters = filters.model_copy(update={"ids": None})

    # 2a. Ranking preferences carry over like any other constraint, whether
    #     or not the model echoed them back.
    reset = RuleBasedExtractor._RESET_PATTERN.search(request.message)
    if not filters.prefer and state.active_filters.prefer and not reset:
        filters = filters.model_copy(update={"prefer": state.active_filters.prefer})
    #     Descriptive words with a fixed meaning: "lightweight" -> under
    #     2,600 lb, "touge" -> ranked by handling. Each one is announced.
    filters, descriptor_notes = apply_descriptors(
        request.message, filters, state.active_filters
    )

    # 2b. Which games to search is decided here, not by the extractor: the
    #     games the message names, and otherwise the selection already in
    #     place. A model can therefore never switch the selector on a guess.
    previous = state.active_filters.games
    named = games_named(request.message)
    filters = filters.model_copy(update={"games": named or previous})
    switched: list[str] = []
    if named and named != list(previous or GAME_IDS):
        switched.append(
            f"Searching {labels(named)} only, because your message named "
            f"{'it' if len(named) == 1 else 'them'}."
            if len(named) < len(GAME_IDS)
            else "Searching every game, because your message asked for all of them."
        )

    # 3. Turn fuzzy targets into explicit ranges, and say so.
    filters, interpretations = apply_tolerance(filters, settings)
    #    Rough weights and torques were banded by the extractor; say so too,
    #    as long as the band is what the search actually uses. (A plain
    #    "1200 kg" is banded only by the rule-based reading; the check below
    #    keeps the note off when the model read it some other way.)
    banded, band_notes = approximate_ranges(request.message, settings, bare=True)
    if banded and all(getattr(filters, k) == v for k, v in banded.items()):
        interpretations += band_notes
    interpretations = switched + interpretations + descriptor_notes

    # 4. Deterministic search.
    search_request = SearchRequest(
        filters=filters, sort=state.sort, limit=request.limit
    )
    response = search_cars(search_request, settings)

    # 5. Nothing found -> offer labelled alternatives, never silent relaxation.
    relaxed = find_relaxations(filters, state.sort) if response.total == 0 else []

    clarification = _clarification_for(request.message, filters)
    unknown_reasons = describe_unknown(
        unknown_filter_values(filters, settings), filters.games
    )
    # Words nothing could use are reported, never dropped without notice.
    asked_about = {_vague_term(request.message)} if clarification else set()
    unused = unused_terms(request.message, filters, skip=asked_about - {None})
    if unused:
        interpretations.append(
            f"Couldn't use: {', '.join(unused)}. No filter or ranking rule matches "
            f"{'that word' if len(unused) == 1 else 'those words'}, so "
            f"{'it was' if len(unused) == 1 else 'they were'} left out of the search."
        )

    return ChatResponse(
        message=_summarise(
            filters, response.total, response.count, len(relaxed), unknown_reasons
        ),
        filters=filters.active(),
        kept_filters=kept_filters(request.message, state.active_filters, filters),
        interpretations=interpretations + unknown_reasons,
        unused_terms=unused,
        count=response.count,
        total=response.total,
        game_totals=response.game_totals,
        results=response.results,
        relaxed_results=relaxed,
        clarification=clarification,
        warnings=response.warnings,
        conversation=ConversationState(
            active_filters=filters,
            sort=state.sort,
            previous_result_ids=[car.id for car in response.results],
        ),
        query_metadata=response.query_metadata,
    )
