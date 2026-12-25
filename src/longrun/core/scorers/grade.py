"""Sustained climbs and descents, and hills if the runner has a view on them (scope 6.3, 8.3).

Scope 8.3's row is "sustained >10% descent >1 km (profile)", soft, with no hard threshold,
and 6.3's `grade` entry gives a limit for each direction and a weight on hills. Until this
module both were read by nothing: `elevation_profile` drew the climbs on the sheet and no
climb was ever compared with what the runner said they could hold.

**Sustained is a mean over a kilometre, not an unbroken run.** `elevation_profile` ends a
climb at the first point that dips, so one flat driveway splits a 1.4 km wall into two climbs
that are each under the kilometre. A sliding kilometre asks what the legs are asked.

Hills carry no sign of their own (scope 3.2). `grade.hills` at 0 is measured and costed at
nothing; below 0 a hilly segment is the offence, above 0 a flat one is - `sun_exposure`'s
rule, for the same reason.

The elevation is the route's own, which the pipeline has already read from the terrain model.
With none there is nothing to measure, and the result says so rather than calling it flat.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from longrun.core.geo.dem import grades, strip_spikes
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.scorers._common import ROUTE_SUMMARY_ID, segment_at
from longrun.core.scorers.base import record_coverage, unavailable

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route, Segment

name = "grade"

#: Scope 8.3: "sustained ... >1 km".
SUSTAINED_M = 1000.0

#: Mean gradient, up or down, from which a segment is a hill. Gentler ground is rolling: a
#: runner who avoids hills has not asked for a towpath.
HILL_PCT = 3.0


def sustained_runs(
    route: Route, elevations: list[float | None], limit_pct: float, *, climbing: bool
) -> list[tuple[float, float, float]]:
    """`(start_m, end_m, steepest kilometre's mean grade in %)` where the limit is passed.

    Overlapping kilometres are one run, so a 3 km wall is one flag and not a hundred.
    """
    points = route.points
    sign = 1.0 if climbing else -1.0
    found: list[tuple[float, float, float]] = []
    end = 0
    for start, point in enumerate(points):
        while end < len(points) and points[end].cum_dist_m - point.cum_dist_m < SUSTAINED_M:
            end += 1
        if end == len(points):
            break
        low, high = elevations[start], elevations[end]
        if low is None or high is None:
            continue
        run_m = points[end].cum_dist_m - point.cum_dist_m
        mean = sign * (high - low) / run_m * 100.0
        if mean <= limit_pct:
            continue
        if found and point.cum_dist_m <= found[-1][1]:
            first, _, worst = found[-1]
            found[-1] = (first, points[end].cum_dist_m, max(worst, mean))
        else:
            found.append((point.cum_dist_m, points[end].cum_dist_m, mean))
    return found


def grade(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """Mean grade per segment, sustained runs past the runner's limits, and hills by taste."""
    elevations = strip_spikes([p.ele_m for p in route.points])
    if all(value is None for value in elevations):
        return unavailable(name, "no terrain model here: grade not established", kind="elevation")

    preference = ctx.profile.grade.value
    per_point = grades(route, elevations)
    result = ScorerResult(name=name)
    hilly_m = 0.0

    for segment in segments:
        known = [g for g in per_point[segment.start_idx : segment.end_idx + 1] if g is not None]
        mean = sum(known) / len(known) if known else None
        # The mean of the slopes' sizes, so a segment over a crest is a hill and not flat.
        steepness = sum(abs(g) for g in known) / len(known) if known else None
        result.measurements.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values={"mean_grade_pct": mean, "steepness_pct": steepness},
                confidence=1.0 if known else 0.0,
            )
        )
        if steepness is None:
            continue
        hill = steepness >= HILL_PCT
        hilly_m += segment.length_m if hill else 0.0
        if preference.hills == 0.0 or hill == (preference.hills > 0):
            continue
        # Avoiding hills, a segment at the climb limit is the whole offence; seeking them, a
        # dead flat one is.
        share = min(steepness / preference.max_climb_pct, 1.0) if hill else 1 - steepness / HILL_PCT
        severity = abs(preference.hills) * share
        if severity > 0.0:
            result.flags.append(
                Flag(
                    scorer=name,
                    segment_id=segment.id,
                    kind=FlagKind.SOFT,
                    tier=Tier.COMFORT,
                    severity=severity,
                    reason_code="hilly_against_preference" if hill else "flat_against_preference",
                    detail=(
                        f"{steepness:.1f}% average slope, hills weighted {preference.hills:+.1f}"
                    ),
                )
            )

    runs = {
        "climb": sustained_runs(route, elevations, preference.max_climb_pct, climbing=True),
        "descent": sustained_runs(route, elevations, preference.max_descent_pct, climbing=False),
    }
    limits = {"climb": preference.max_climb_pct, "descent": preference.max_descent_pct}
    for direction, found in runs.items():
        for start_m, end_m, worst in found:
            segment_here = segment_at(segments, start_m)
            if segment_here is None:
                continue
            result.flags.append(
                Flag(
                    scorer=name,
                    segment_id=segment_here.id,
                    kind=FlagKind.SOFT,
                    tier=Tier.COMFORT,
                    # 0.5 at the limit and 1.0 at twice it, as a run of bad surface is.
                    severity=min(1.0, worst / (2.0 * limits[direction])),
                    reason_code=f"sustained_{direction}",
                    detail=(
                        f"{direction} of {(end_m - start_m) / 1000:.1f} km from "
                        f"{start_m / 1000:.2f} km, up to {worst:.0f}% over a kilometre, against "
                        f"a limit of {limits[direction]:g}%"
                    ),
                )
            )

    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "hilly_m": hilly_m,
                "sustained_climbs": len(runs["climb"]),
                "sustained_descents": len(runs["descent"]),
                "max_climb_pct": preference.max_climb_pct,
                "max_descent_pct": preference.max_descent_pct,
                "hills": preference.hills,
            },
            confidence=sum(1 for e in elevations if e is not None) / len(elevations),
        )
    )
    record_coverage(result, source="dem", kind="elevation", vintage=ctx.snapshot.get("dem"))
    return result


#: The name the scorer registry loads.
score = grade

__all__ = ["HILL_PCT", "SUSTAINED_M", "grade", "name", "score", "sustained_runs"]
