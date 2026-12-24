"""What a run history says about the profile, as `inferred` entries (scope 6.2, 6.3).

"If history is uploaded, `surface` and `grade` are inferred and not asked." Both at low
weight, and neither over anything the runner stated.

A history shows what somebody has run, which is not the same as what they like: a runner in a
flat city has no steep climbs to show. So the inference goes only where the evidence does. A
surface is inferred only from a lopsided mix, and a grade limit only ever moves *up*, to a
climb they have held for a kilometre on two different runs. Whether they like hills is not
inferred at all.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any

from longrun.core.models.profile import PreferenceEntry, PreferenceProfile, Provenance

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.pacing.history import History

#: Metres of matched running below which a surface mix says nothing.
MIN_SURFACE_M = 30_000.0

#: Unpaved share above which a runner is a dirt runner, and below which a paved one.
MOSTLY_DIRT = 0.6
HARDLY_DIRT = 0.05

#: Scope 6.3: inferred entries "carry low weight".
INFERRED_WEIGHT = 0.2


def inferred_entries(
    history: History, profile: PreferenceProfile, *, on: date | None = None
) -> tuple[dict[str, PreferenceEntry[Any]], list[str]]:
    """The entries to write, and a line for each one that was not and why."""
    found: dict[str, PreferenceEntry[Any]] = {}
    notes: list[str] = []

    def infer(key: str, value: Any, weight: float = 0.0) -> None:
        entry = PreferenceEntry(
            value=value, weight=weight, provenance=Provenance.INFERRED, updated=on
        )
        if entry.supersedes(getattr(profile, key)):
            found[key] = entry
        else:
            notes.append(f"{key} is already stated and outranks an inferred value")

    if history.curves.provenance == "history":
        infer("pacing", history.curves)

    total = sum(history.surface_m.values())
    if total >= MIN_SURFACE_M:
        share = history.surface_m.get("unpaved", 0.0) / total
        if share >= MOSTLY_DIRT:
            infer("surface", "dirt", INFERRED_WEIGHT)
        elif share <= HARDLY_DIRT:
            infer("surface", "paved", INFERRED_WEIGHT)
        else:
            notes.append(f"surface left as it is: {share:.0%} of your running is off pavement")
    elif total:
        notes.append(f"surface not inferred: {total / 1000:.0f} km of matched running is too few")

    climb, descent = history.steepest_km_pct
    current = profile.grade.value
    limits = {
        "max_climb_pct": max(current.max_climb_pct, climb),
        "max_descent_pct": max(current.max_descent_pct, descent),
    }
    if any(getattr(current, key) < limit for key, limit in limits.items()):
        infer("grade", current.model_copy(update=limits))
    return found, notes


__all__ = ["HARDLY_DIRT", "INFERRED_WEIGHT", "MIN_SURFACE_M", "MOSTLY_DIRT", "inferred_entries"]
