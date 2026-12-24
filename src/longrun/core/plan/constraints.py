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
    constraints: TimeConstraints, start: datetime, finish: datetime
) -> dict[str, float]:
    """Minutes past each limit that was broken, keyed by reason code."""
    out: dict[str, float] = {}
    if constraints.arrive_by and finish > constraints.arrive_by:
        out["arrives_late"] = (finish - constraints.arrive_by).total_seconds() / 60.0
    if constraints.earliest_start and start < constraints.earliest_start:
        out["starts_early"] = (constraints.earliest_start - start).total_seconds() / 60.0
    if constraints.total_budget and finish - start > constraints.total_budget:
        out["over_time_budget"] = (finish - start - constraints.total_budget).total_seconds() / 60.0
    return out


def time_constraint_result(
    constraints: TimeConstraints, etas: list[datetime]
) -> ScorerResult | None:
    """The hard flags, or `None` when no limit was given."""
    if not constraints.any or not etas:
        return None
    broken = overruns_min(constraints, etas[0], etas[-1])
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
    said = {
        "arrives_late": "finishes {:.0f} min after the arrive-by time",
        "starts_early": "starts {:.0f} min before the earliest start",
        "over_time_budget": "takes {:.0f} min longer than the time budget",
    }
    for code, minutes in broken.items():
        result.flags.append(
            Flag(
                scorer=NAME,
                segment_id=ROUTE_SUMMARY_ID,
                kind=FlagKind.HARD,
                tier=Tier.SAFETY,
                severity=min(1.0, minutes / WORST_MISS_MIN),
                reason_code=code,
                detail=said[code].format(minutes),
            )
        )
    return record_coverage(result, source="pacing_model", kind=NAME, confidence=1.0)


__all__ = ["NAME", "overruns_min", "time_constraint_result"]
