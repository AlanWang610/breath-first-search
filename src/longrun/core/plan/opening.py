"""What to say of a gate, a park, a closure or a tide that is shut when the run gets there: when it
opens, and what start would find it open (scope 7.6, 7.7, ADR 0152).

The flag says when it opens, which is a fact about the place. Which start gets there then is the
sweep's, since only it has judged other starts by their own arrivals. Whether the runner may take
that start is asked here: a scorer is never handed the request (ADR 0033).

Nothing is moved. A start outside the hours the runner gave, past a time limit or out in a weather
warning is said to be that and is not offered. One in dangerous heat is said to be that.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from longrun.core.models.geometry import LatLon
from longrun.core.models.measurement import Flag, ScorerResult, Tier
from longrun.core.models.request import PlanRequest
from longrun.core.plan.constraints import overruns_min, said_of
from longrun.core.plan.start_time import heat_floor, in_hard_heat, is_warned
from longrun.core.scorers._on_arrival import met_in, place_of
from longrun.core.scorers.hazards import WARNING_CODES
from longrun.core.scorers.start_time_optimizer import (
    CANDIDATE_PREFIX,
    SHUT_PREFIX,
    STEP_MINUTES,
)

#: How these lines begin. They are among those the sheet has above the distance.
SHUT_THEN_SAID = "SHUT AT YOUR HOUR"
TIDE_THEN_SAID = "HIGH WATER AT YOUR HOUR"

#: So many are said, and the rest are counted. They are all among the flags.
_SAID = 6

_CLOSURES, _SWEEP = "closures", "start_time_optimizer"
_TIDE = "tide_conflict_at_eta"

#: From when to when a warning is in force, where it says.
type Holds = tuple[datetime | None, datetime | None]


def when_open(
    results: Sequence[ScorerResult],
    etas: Sequence[datetime],
    request: PlanRequest,
    place: LatLon | None = None,
) -> list[str]:
    """One line for each thing the run finds shut, in the order it is met."""
    if not etas:
        return []
    now = (None, etas[0])
    # A flag or a sweep kept from another start says nothing of this one.
    of_now = [r for r in results if r.carried_from in now]
    flags = [
        flag
        for result in of_now
        if result.name in (_CLOSURES, "access_hours")
        for flag in result.flags
        if flag.measured_for in now
    ]
    swept = {m.segment_id: m.values for r in of_now if r.name == _SWEEP for m in r.measurements}
    # Kept from an earlier pass too: a warning nobody could ask about again is still one.
    warned = [
        flag.holds
        for result in results
        if result.name == "hazards"
        for flag in result.flags
        if flag.holds and flag.reason_code in WARNING_CODES
    ]
    floor_c = heat_floor(results)
    out: dict[str, str] = {}
    for flag in met_in(flags).shut:
        found = swept.get(_row_of(flag))
        starts = [] if found is None else _starts(found)
        if flag.scorer == _CLOSURES and not starts:
            continue  # it is said to be shut already, and nothing about the clock helps
        begins = TIDE_THEN_SAID if flag.reason_code == _TIDE else SHUT_THEN_SAID
        at_m = flag.ground_m[0][0] if flag.ground_m else 0.0
        said = f"{begins}, km {at_m / 1000:.1f}: {(flag.detail or 'no detail').rstrip('.')}."
        if found is not None:
            said += f" {_advice(flag, starts, etas, request, place, warned, swept, floor_c)}"
        out.setdefault(place_of(flag), said)
    lines = list(out.values())
    if len(lines) > _SAID:
        more = f"And {len(lines) - _SAID} more places are shut when you get there: see the flags."
        lines = [*lines[:_SAID], more]
    return lines


def _row_of(flag: Flag) -> str:
    return f"{SHUT_PREFIX}{place_of(flag)}"


def _starts(found: dict[str, float | int | str | bool | None]) -> list[tuple[datetime, str]]:
    """The starts that find it open, and what each finds shut or unknown instead."""
    return [
        (datetime.fromisoformat(str(found[which])), str(found.get(f"{which}_meets") or ""))
        for which in ("earlier", "later")
        if found.get(which)
    ]


def _advice(
    flag: Flag,
    starts: Sequence[tuple[datetime, str]],
    etas: Sequence[datetime],
    request: PlanRequest,
    place: LatLon | None,
    warned: Sequence[Holds],
    swept: Mapping[str, Mapping[str, Any]],
    floor_c: float,
) -> str:
    open_then = "finds it open" if flag.reason_code.startswith("gate") else "is clear of it"
    if flag.reason_code == _TIDE and flag.tier is not Tier.SAFETY:
        # A beach: which part of it is clear of the water at any hour is not known (ADR 0156).
        open_then = "gets there away from high water"
    if not starts:
        return f"No start was found that day that {open_then}."
    refused = {at: _refused(at, etas, request, place, warned) for at, _ in starts}
    allowed = [(at, meets) for at, meets in starts if not refused[at]]
    if not allowed:
        each = [f"one at {_clock(at, etas[0])} {refused[at]}" for at, _ in starts]
        return f"No start you can take {open_then}: {', and '.join(each)}."
    hot = {at: _in_hard_heat(at, swept, floor_c) for at, _ in allowed}
    at, meets = min(allowed, key=lambda s: (bool(hot[s[0]]), bool(s[1]), abs(s[0] - etas[0])))
    but = ", but is in dangerous heat" if hot[at] else ""
    unread = " Its heat was not looked at." if hot[at] is None else ""
    if meets:
        but += f"{' and' if but else ', but'} meets this: {meets}"
    return f"A start at {_clock(at, etas[0])} {open_then}{but}.{unread}"


def _in_hard_heat(
    at: datetime, swept: Mapping[str, Mapping[str, Any]], floor_c: float
) -> bool | None:
    """Whether the start of the table nearest to this one is, which are half an hour apart. `None`
    where the table does not reach it, though it has the heat of the starts it has."""

    def apart(row: Mapping[str, Any]) -> int:
        hour, _, minute = str(row["start"]).partition(":")
        minutes = abs(int(hour) * 60 + int(minute) - at.hour * 60 - at.minute)
        return min(minutes, 24 * 60 - minutes)

    rows = [row for name, row in swept.items() if name.startswith(CANDIDATE_PREFIX)]
    near = min(rows, key=apart, default=None)
    if near is None or all(row.get("peak_wbgt_c") is None for row in rows):
        return False
    return in_hard_heat(near, floor_c) if apart(near) <= STEP_MINUTES else None


def _refused(
    at: datetime,
    etas: Sequence[datetime],
    request: PlanRequest,
    place: LatLon | None,
    warned: Sequence[Holds],
) -> str:
    """Why a start is not the runner's to take, or nothing."""
    why = []
    if (window := request.start_window) is not None:
        first, last = window.on(window.day_of(etas[0]))
        if not first <= at <= last:
            why.append(f"is outside the hours you gave, {first:%H:%M} to {last:%H:%M}")
    if is_warned(at, etas[-1] - etas[0], warned):
        why.append("is out in the weather warning")
    over = overruns_min(request.time_constraints, at, at + (etas[-1] - etas[0]), place)
    return " and ".join([*why, *(said_of(code, minutes) for code, minutes in over.items())])


def _clock(at: datetime, now: datetime) -> str:
    days = (at.date() - now.date()).days
    return f"{at:%H:%M}{'' if not days else ' the next day' if days > 0 else ' the day before'}"


__all__ = ["SHUT_THEN_SAID", "TIDE_THEN_SAID", "when_open"]
