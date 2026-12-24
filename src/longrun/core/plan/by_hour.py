"""Sun and heat by hour, for the plan sheet (scope 9).

A plan stores measurements per segment and an arrival time per route point. This is the join:
the values are the segments', the hours are the ETAs'. Hours are kept with their date, so a run
past midnight reads in the order it is run rather than starting its table at 00:00.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.plan import Plan


@dataclass
class Hour:
    """What one clock hour of the run is like. None where nothing measured it."""

    start: datetime
    from_km: float
    to_km: float
    temp_c: float | None = None
    #: The worst of the hour, which is what a threshold is about.
    max_wbgt_c: float | None = None
    #: Mean over the hour's distance.
    shaded_fraction: float | None = None
    #: Sunlight on level ground over the hour, as `sun_exposure` integrates it.
    energy_j_m2: float | None = None
    dark_fraction: float | None = None


@dataclass
class _Slot:
    km: list[tuple[float, float]] = field(default_factory=list)
    lengths: dict[str, list[tuple[float, float]]] = field(default_factory=dict)


#: Scorer -> the per-segment values the table is made of.
_READ: dict[str, tuple[str, ...]] = {
    "heat_stress": ("wbgt_c", "temp_c"),
    "sun_exposure": ("shaded_fraction", "energy_j_m2"),
    "lighting": ("dark_fraction",),
}


def by_hour(plan: Plan) -> list[Hour]:
    """One row per clock hour the run touches, in the order it touches them."""
    if not plan.etas:
        return []
    values: dict[str, dict[str, Any]] = {}
    for scorer in _READ:
        result = plan.result(scorer)
        for measurement in result.measurements if result is not None else []:
            values.setdefault(measurement.segment_id, {}).update(
                {k: measurement.values.get(k) for k in _READ[scorer]}
            )

    slots: dict[datetime, _Slot] = {}
    for segment in plan.segments:
        when = plan.etas[min(segment.start_idx, len(plan.etas) - 1)]
        slot = slots.setdefault(when.replace(minute=0, second=0, microsecond=0), _Slot())
        slot.km.append((segment.cum_start_m, segment.cum_start_m + segment.length_m))
        for key, value in values.get(segment.id, {}).items():
            if isinstance(value, int | float):
                slot.lengths.setdefault(key, []).append((float(value), segment.length_m))

    return [
        Hour(
            start=start,
            from_km=min(a for a, _ in slot.km) / 1000.0,
            to_km=max(b for _, b in slot.km) / 1000.0,
            temp_c=_mean(slot.lengths.get("temp_c")),
            max_wbgt_c=max((v for v, _ in slot.lengths.get("wbgt_c", [])), default=None),
            shaded_fraction=_mean(slot.lengths.get("shaded_fraction")),
            energy_j_m2=sum(v for v, _ in slot.lengths["energy_j_m2"])
            if "energy_j_m2" in slot.lengths
            else None,
            dark_fraction=_mean(slot.lengths.get("dark_fraction")),
        )
        for start, slot in sorted(slots.items())
    ]


def _mean(weighted: list[tuple[float, float]] | None) -> float | None:
    if not weighted:
        return None
    total = sum(length for _, length in weighted)
    if total <= 0.0:
        return sum(value for value, _ in weighted) / len(weighted)
    return sum(value * length for value, length in weighted) / total


__all__ = ["Hour", "by_hour"]
