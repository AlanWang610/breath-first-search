"""Which hour to leave, when the runner gave a window rather than one (scope 8.1 step 7).

`start_time_optimizer` measures every start in the window and ranks none, because a scorer
attaches no sign (scope 3.2). Choosing is this side's job: `core/plan` is where preferences
meet measurements. ADR 0033 left it open - "nobody has asked for it yet" - and the full
scope is the asking (ADR 0069).

Ordered as scope 8.4 orders everything: a broken time limit and hard heat first, then soft
heat, then darkness and services, then the runner's own sign on sun. The planner never asks
(ADR 0067), so the hour is taken and the sheet says which and why.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from longrun.core.models.measurement import ScorerResult
from longrun.core.models.plan import StartChoice
from longrun.core.models.profile import PreferenceProfile
from longrun.core.models.request import TimeConstraints
from longrun.core.plan.constraints import overruns_min
from longrun.core.preferences.floors import WBGT_HARD_C

#: Scope 8.3's soft heat line. Below it one start is not cooler in any way that matters.
WBGT_SOFT_C = 26.0


def candidate_rows(result: ScorerResult | None) -> list[dict[str, Any]]:
    from longrun.core.scorers.start_time_optimizer import CANDIDATE_PREFIX

    if result is None:
        return []
    return [
        dict(m.values) for m in result.measurements if m.segment_id.startswith(CANDIDATE_PREFIX)
    ]


def choose_start(
    rows: Sequence[dict[str, Any]],
    *,
    etas: Sequence[datetime],
    profile: PreferenceProfile,
    constraints: TimeConstraints,
) -> StartChoice | None:
    """The best start in the sweep, or `None` when there was nothing to choose between."""
    rows = _measured_alike(rows, None if not etas else f"{etas[0]:%H:%M}")
    if not rows or not etas:
        return None
    duration = etas[-1] - etas[0]
    ranked = sorted(
        ((_key(row, _at(row, etas[0]), duration, profile, constraints), row) for row in rows),
        key=lambda pair: pair[0],
    )
    key, best = ranked[0]
    start = _at(best, etas[0])
    return StartChoice(
        start=start, reason=_why(best, key, constraints, start, duration), considered=len(rows)
    )


#: What a row says of its hour, where something could say it.
_AXES = ("peak_wbgt_c", "mean_temp_c", "water_open", "finish_served", "sunlit_fraction")


def _measured_alike(rows: Sequence[dict[str, Any]], standing: str | None) -> list[dict[str, Any]]:
    """The hours that were measured on everything any hour was.

    An hour past the end of the forecast has no heat, which is not the coolest hour (ADR 0090).
    Where none has everything, those with at least what the standing hour has.
    """

    def known(row: dict[str, Any]) -> set[str]:
        return {axis for axis in _AXES if row.get(axis) is not None}

    every = set().union(*map(known, rows))
    if full := [row for row in rows if known(row) == every]:
        return full
    here = next((known(row) for row in rows if row["start"] == standing), every)
    return [row for row in rows if known(row) >= here]


def _at(row: dict[str, Any], day: datetime) -> datetime:
    hour, _, minute = str(row["start"]).partition(":")
    return day.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)


def _key(
    row: dict[str, Any],
    start: datetime,
    duration: timedelta,
    profile: PreferenceProfile,
    constraints: TimeConstraints,
) -> tuple[float, ...]:
    """Lower is better. An axis with no data ties, so it cannot decide."""
    late = sum(overruns_min(constraints, start, start + duration).values())
    peak = row.get("peak_wbgt_c")
    heat = 0.0 if peak is None else float(peak)
    dark = 0.0 if profile.darkness_tolerance.value else float(row.get("dark_minutes") or 0.0)
    return (
        round(late),
        1.0 if heat > WBGT_HARD_C else 0.0,
        # Half a degree and five minutes are the resolution of the inputs, not of the sort.
        round(max(0.0, heat - WBGT_SOFT_C) * 2) / 2,
        round(dark / 5.0),
        1.0 if row.get("finish_served") is False else 0.0,
        -float(row.get("water_open") or 0),
        round(-_sun_sign(row, profile) * float(row.get("sunlit_fraction") or 0.0), 2),
        start.hour * 60.0 + start.minute,
    )


def _sun_sign(row: dict[str, Any], profile: PreferenceProfile) -> float:
    """The runner's weight on sun at this hour's temperature; 0 when either is unknown."""
    temp = row.get("mean_temp_c")
    if temp is None:
        return 0.0
    sun = profile.sun.value
    return float(sun.cool if float(temp) < sun.pivot_c else sun.hot)


def _why(
    row: dict[str, Any],
    key: tuple[float, ...],
    constraints: TimeConstraints,
    start: datetime,
    duration: timedelta,
) -> str:
    parts = []
    if constraints.any:
        parts.append(
            "no start in the window meets every time limit; this one misses by least"
            if key[0]
            else "meets the time limits"
        )
    if row.get("peak_wbgt_c") is not None:
        parts.append(f"peak WBGT {float(row['peak_wbgt_c']):.1f} C")
    parts.append(f"{float(row.get('dark_minutes') or 0.0):.0f} min in the dark")
    if row.get("water_open") is not None:
        parts.append(f"{row['water_open']} water or food stop(s) open on arrival")
    parts.append(f"finishes {start + duration:%H:%M}")
    return ", ".join(parts)


__all__ = ["candidate_rows", "choose_start"]
