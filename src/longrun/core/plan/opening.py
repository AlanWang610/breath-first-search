"""What to say of a gate, a park, a closure or a tide that is shut when the run gets there: when it
opens, and what start would find it open (scope 7.6, 7.7, ADR 0152).

The flag says when it opens, which is a fact about the place. Which start gets there then is the
sweep's, since only it has judged other starts by their own arrivals. Whether the runner may take
that start is asked here: a scorer is never handed the request (ADR 0033).

Nothing is moved. A start outside the hours the runner gave, or past a time limit, is said to be
that and is not offered.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from longrun.core.models.geometry import LatLon
from longrun.core.models.measurement import Flag, ScorerResult
from longrun.core.models.request import PlanRequest
from longrun.core.plan.constraints import overruns_min, said_of
from longrun.core.scorers._on_arrival import met_in, place_of

#: How these lines begin. They are among those the sheet has above the distance.
SHUT_THEN_SAID = "SHUT AT YOUR HOUR"
TIDE_THEN_SAID = "HIGH WATER AT YOUR HOUR"

#: So many are said, and the rest are counted. They are all among the flags.
_SAID = 6

_CLOSURES, _SWEEP = "closures", "start_time_optimizer"
_TIDE = "tide_conflict_at_eta"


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
            said += f" {_advice(flag, starts, etas, request, place)}"
        out.setdefault(place_of(flag), said)
    lines = list(out.values())
    if len(lines) > _SAID:
        more = f"And {len(lines) - _SAID} more places are shut when you get there: see the flags."
        lines = [*lines[:_SAID], more]
    return lines


def _row_of(flag: Flag) -> str:
    from longrun.core.scorers.start_time_optimizer import SHUT_PREFIX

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
) -> str:
    open_then = "finds it open" if flag.reason_code.startswith("gate") else "is clear of it"
    if not starts:
        return f"No start was found that day that {open_then}."
    refused = {at: _refused(at, etas, request, place) for at, _ in starts}
    allowed = [(at, meets) for at, meets in starts if not refused[at]]
    if not allowed:
        each = [f"one at {_clock(at, etas[0])} {refused[at]}" for at, _ in starts]
        return f"No start you can take {open_then}: {', and '.join(each)}."
    at, meets = min(allowed, key=lambda each: (bool(each[1]), abs(each[0] - etas[0])))
    but = f", but meets this: {meets}" if meets else ""
    return f"A start at {_clock(at, etas[0])} {open_then}{but}."


def _refused(
    at: datetime, etas: Sequence[datetime], request: PlanRequest, place: LatLon | None
) -> str:
    """Why a start is not the runner's to take, or nothing."""
    why = []
    if (window := request.start_window) is not None:
        first, last = window.on(window.day_of(etas[0]))
        if not first <= at <= last:
            why.append(f"is outside the hours you gave, {first:%H:%M} to {last:%H:%M}")
    over = overruns_min(request.time_constraints, at, at + (etas[-1] - etas[0]), place)
    return " and ".join([*why, *(said_of(code, minutes) for code, minutes in over.items())])


def _clock(at: datetime, now: datetime) -> str:
    days = (at.date() - now.date()).days
    return f"{at:%H:%M}{'' if not days else ' the next day' if days > 0 else ' the day before'}"


__all__ = ["SHUT_THEN_SAID", "TIDE_THEN_SAID", "when_open"]
