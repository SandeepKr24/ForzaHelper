"""Interpretation and relaxation policy.

Two jobs, both of which must be visible to the user rather than implicit:

  * turning a fuzzy target ("around 450 HP") into an explicit range, and saying
    what range was used;
  * when an exact search returns nothing, proposing labelled alternatives
    instead of quietly loosening what was asked.
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import Settings, get_settings
from .models import CarFilters, RelaxedResultSet, Sort


def apply_tolerance(
    filters: CarFilters, settings: Settings | None = None
) -> tuple[CarFilters, list[str]]:
    """Expand a horsepower target into an explicit min/max range.

    An explicit min or max the user gave always wins -- a target never
    overrides a stated bound. Returns the updated filters and the
    human-readable interpretations to show alongside the results.
    """
    settings = settings or get_settings()
    interpretations: list[str] = []

    target = filters.horsepower_target
    if target is None:
        return filters, interpretations

    if filters.horsepower_min is not None or filters.horsepower_max is not None:
        interpretations.append(
            f"Using the horsepower range you gave; {target} HP was treated as a "
            f"ranking preference rather than a filter."
        )
        return filters, interpretations

    tolerance = max(target * settings.default_tolerance_pct, settings.min_tolerance_abs)
    low = max(0, int(round(target - tolerance)))
    high = int(round(target + tolerance))

    updated = filters.model_copy(
        update={"horsepower_min": low, "horsepower_max": high}
    )
    pct = int(round(settings.default_tolerance_pct * 100))
    interpretations.append(
        f"Around {target} HP was interpreted as {low}-{high} HP (+/-{pct}%)."
    )
    return updated, interpretations


@dataclass(frozen=True)
class _Relaxation:
    """One candidate loosening of a filter set."""

    field: str
    description: str
    filters: CarFilters


def _candidates(filters: CarFilters) -> list[_Relaxation]:
    """Propose single-constraint relaxations, most likely to help first.

    Only one constraint is changed per candidate, so the user can see exactly
    which one was blocking the search.
    """
    from .search import cheapest_price

    out: list[_Relaxation] = []

    def add(field: str, description: str, **update: int | None) -> None:
        out.append(_Relaxation(field, description, filters.model_copy(update=update)))

    if filters.price_cr_max is not None:
        cheapest = cheapest_price(filters.model_copy(update={"price_cr_max": None}))
        if cheapest is not None and cheapest > filters.price_cr_max:
            add(
                "price_cr_max",
                f"Raise the budget from {filters.price_cr_max:,} to {cheapest:,} CR",
                price_cr_max=cheapest,
            )

    low, high = filters.horsepower_min, filters.horsepower_max
    if low is not None or high is not None:
        low = int(low * 0.8) if low is not None else None
        high = int(high * 1.2) if high is not None else None
        span = "-".join(str(v) for v in (low, high) if v is not None)
        add(
            "horsepower",
            f"Widen the horsepower range to {span} HP",
            horsepower_min=low,
            horsepower_max=high,
        )

    if filters.drivetrain:
        add(
            "drivetrain",
            f"Allow any drivetrain, not just {', '.join(filters.drivetrain)}",
            drivetrain=None,
        )

    if filters.year_min is not None:
        earlier = filters.year_min - 5
        add(
            "year_min",
            f"Include cars from {earlier} instead of {filters.year_min}",
            year_min=earlier,
        )

    if filters.pi_class:
        add(
            "pi_class",
            f"Allow any PI class, not just {', '.join(filters.pi_class)}",
            pi_class=None,
        )

    if filters.country:
        add(
            "country",
            f"Allow any country, not just {', '.join(filters.country)}",
            country=None,
        )

    return out


def find_relaxations(
    filters: CarFilters,
    sort: Sort,
    limit: int = 5,
    max_suggestions: int = 3,
) -> list[RelaxedResultSet]:
    """Run each candidate relaxation and keep the ones that find cars.

    Imported lazily to keep this module free of a database dependency at import
    time, which keeps the policy unit-testable on its own.
    """
    from .search import count_many, rows_many

    candidates = _candidates(filters)
    if not candidates:
        return []

    counts = count_many([c.filters for c in candidates])
    viable = [(c, n) for c, n in zip(candidates, counts) if n > 0][:max_suggestions]
    if not viable:
        return []

    previews = rows_many([c.filters for c, _ in viable], sort, limit)
    return [
        RelaxedResultSet(
            description=f"{candidate.description}: {count} car(s) become eligible.",
            relaxed_filter=candidate.field,
            filters=candidate.filters,
            count=count,
            results=rows,
        )
        for (candidate, count), rows in zip(viable, previews)
    ]
