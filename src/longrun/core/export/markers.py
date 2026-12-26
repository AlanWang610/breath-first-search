"""Distance markers: a point every N kilometres or miles, with its ETA (scope 7.8, 9), and one
where each dangerous road or crossing left on the line begins.

They are not stored on the plan. A marker is a property of how a course is exported - every
5 km for one runner, every mile for another - and nothing measures it, so `Plan.waypoints`
holds places somebody found and the exporters add these beside them.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from longrun.core.export.worst import worst_stretches
from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.measurement import Tier
from longrun.core.models.waypoint import PlanWaypoint

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.plan import Plan

Unit = Literal["km", "mi"]

UNIT_M: dict[Unit, float] = {"km": 1000.0, "mi": 1609.344}


@dataclass(frozen=True)
class Interval:
    """`every` kilometres or miles."""

    every: float
    unit: Unit = "km"

    @property
    def metres(self) -> float:
        return self.every * UNIT_M[self.unit]


#: Often enough to pace by, and seldom enough that a 100 km course is not mostly markers.
DEFAULT_INTERVAL = Interval(5.0)


def parse_interval(text: str) -> Interval | None:
    """`5km`, `1mi` or `none`, which is `None`. A bare number is refused: 5 of what?"""
    wanted = text.strip().lower()
    if wanted == "none":
        return None
    found = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(km|mi)", wanted)
    if found is None or float(found[1]) <= 0:
        raise ValueError(f"{text!r} is not an interval; write 5km, 1mi or none")
    return Interval(float(found[1]), "mi" if found[2] == "mi" else "km")


def _reached(route: Route, etas: Sequence[datetime], at_m: float) -> tuple[LatLon, datetime | None]:
    """Where a distance falls between two points of the line, and when it is reached."""
    points = route.points
    index = min(max(bisect_left(points, at_m, key=lambda p: p.cum_dist_m), 1), len(points) - 1)
    before, after = points[index - 1], points[index]
    apart_m = after.cum_dist_m - before.cum_dist_m
    share = min(max((at_m - before.cum_dist_m) / apart_m, 0.0), 1.0) if apart_m > 0 else 0.0
    where = LatLon(
        lat=before.lat + (after.lat - before.lat) * share,
        lon=before.lon + (after.lon - before.lon) * share,
    )
    if len(etas) != len(points):
        return where, None
    return where, etas[index - 1] + (etas[index] - etas[index - 1]) * share


#: The scorers whose hard flags are of traffic, and what a watch says of one.
DANGERS = {"segment_hostility": "Dangerous road", "crossings": "Dangerous crossing"}


def dangers(plan: Plan) -> list[PlanWaypoint]:
    """A `hazard` where each dangerous road or crossing left on the line begins.

    The sheet names every one, and a runner on the road has the watch: the course told them of a
    culvert and not of the 45 mph road after it.
    """
    starts = {s.id: s.cum_start_m for s in plan.segments}
    out: list[PlanWaypoint] = []
    for result in plan.results:
        if result.name not in DANGERS:
            continue
        for stretch in worst_stretches(result, plan.segments, None):
            flag = stretch.worst
            if not stretch.hard or flag.tier != Tier.SAFETY or stretch.ids[0] not in starts:
                continue
            of_one_thing = len(stretch.ids) == 1 and flag.ground_m
            at_m = flag.ground_m[0][0] if of_one_thing else starts[stretch.ids[0]]
            position, eta = _reached(plan.route, plan.etas, at_m)
            far = f" for {stretch.length_m / 1000:.1f} km" if stretch.length_m >= 100 else ""
            out.append(
                PlanWaypoint(
                    position=position,
                    kind="hazard",
                    label=f"{DANGERS[result.name]}{far if result.name != 'crossings' else ''}",
                    cum_dist_m=at_m,
                    scorer=result.name,
                    offset_m=0.0,
                    eta=eta,
                    detail=stretch.detail or flag.reason_code,
                )
            )
    return sorted(out, key=lambda w: w.cum_dist_m)


def distance_markers(
    route: Route, etas: Sequence[datetime] = (), interval: Interval = DEFAULT_INTERVAL
) -> list[PlanWaypoint]:
    """A `marker` waypoint at each whole interval short of the finish.

    Position and arrival are interpolated between the two points either side, so a marker is
    where the distance falls and not at the next vertex, which on a sparse GPX may be a
    street later.
    """
    if interval.metres <= 0:
        raise ValueError("a marker interval must be positive")
    out: list[PlanWaypoint] = []
    count = 1
    while (at := count * interval.metres) < route.length_m:
        position, eta = _reached(route, etas, at)
        out.append(
            PlanWaypoint(
                position=position,
                kind="marker",
                label=f"{count * interval.every:g} {interval.unit}",
                cum_dist_m=at,
                scorer="distance_markers",
                offset_m=0.0,
                eta=eta,
                detail=f"ETA {eta:%H:%M}" if eta else None,
            )
        )
        count += 1
    return out


__all__ = [
    "DEFAULT_INTERVAL",
    "UNIT_M",
    "Interval",
    "dangers",
    "distance_markers",
    "parse_interval",
]
