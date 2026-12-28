"""Scope 6.4's time limits as a result the loop can arbitrate on (scope 8.3, 8.4).

"Evaluated against the pacing model; violations are hard flags", and 8.4 puts them in the
safety tier. Until now a violation was only `gpx_verify` check 9: the sheet said the runner
would miss the last train and nothing that compares two routes could see it.

Not a scorer. A scorer is handed a context and never the request (ADR 0033), and this is a
question about nothing but the request and the clock. So the pass appends it - and only when
a limit was given, so a plan with none has no row claiming one was met.
"""

from __future__ import annotations

from datetime import datetime

from longrun.core.geo.solar import minutes_past
from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.request import TimeConstraints
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.scorers.base import record_coverage

NAME = "time_constraints"

#: A miss this long is as bad as a miss gets. Hard either way; severity only ranks two.
WORST_MISS_MIN = 60.0


def overruns_min(
    constraints: TimeConstraints,
    start: datetime,
    finish: datetime,
    place: LatLon | None = None,
) -> dict[str, float]:
    """Minutes past each limit that was broken, keyed by reason code.

    An arrive-by time is what the clock on the wall will say, and `finish` is the start plus
    the time taken. On a night the clocks change at `place` those are an hour apart, so the two
    are compared as moments.
    """
    out: dict[str, float] = {}
    if constraints.arrive_by:
        late = minutes_past(constraints.arrive_by, start, finish, place)
        if late > 0:
            out["arrives_late"] = late
    if constraints.earliest_start and start < constraints.earliest_start:
        out["starts_early"] = (constraints.earliest_start - start).total_seconds() / 60.0
    if constraints.total_budget and finish - start > constraints.total_budget:
        out["over_time_budget"] = (finish - start - constraints.total_budget).total_seconds() / 60.0
    return out


_SAID = {
    "arrives_late": "finishes {} min after the arrive-by time",
    "starts_early": "starts {} min before the earliest start",
    "over_time_budget": "takes {} min longer than the time budget",
}


def said_of(code: str, minutes: float) -> str:
    """One of `overruns_min`'s, as the flag and the start-time table say it."""
    return _SAID[code].format(f"{minutes:.0f}" if minutes >= 0.5 else "less than 1")


def start_of(route: Route) -> LatLon | None:
    """Where a route's clock hangs: its start, as `warnings.clock_change` reads it."""
    return LatLon(lat=route.points[0].lat, lon=route.points[0].lon) if route.points else None


def time_constraint_result(
    constraints: TimeConstraints, etas: list[datetime], place: LatLon | None = None
) -> ScorerResult | None:
    """The hard flags, or `None` when no limit was given."""
    if not constraints.any or not etas:
        return None
    broken = overruns_min(constraints, etas[0], etas[-1], place)
    result = ScorerResult(name=NAME)
    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "finish": etas[-1].isoformat(timespec="minutes"),
                **{f"{code}_min": round(minutes, 1) for code, minutes in broken.items()},
            },
        )
    )
    for code, minutes in broken.items():
        result.flags.append(
            Flag(
                scorer=NAME,
                segment_id=ROUTE_SUMMARY_ID,
                kind=FlagKind.HARD,
                tier=Tier.SAFETY,
                severity=min(1.0, minutes / WORST_MISS_MIN),
                reason_code=code,
                detail=said_of(code, minutes),
            )
        )
    return record_coverage(result, source="pacing_model", kind=NAME, confidence=1.0)


__all__ = ["NAME", "overruns_min", "said_of", "start_of", "time_constraint_result"]
