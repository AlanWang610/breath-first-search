"""Distance markers: a point every N kilometres or miles, with its ETA (scope 7.8, 9).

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
from typing import Literal

from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.waypoint import PlanWaypoint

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
    points = route.points
    along = [p.cum_dist_m for p in points]
    timed = len(etas) == len(points)
    out: list[PlanWaypoint] = []
    count = 1
    while (at := count * interval.metres) < route.length_m:
        index = bisect_left(along, at)
        before, after = points[index - 1], points[index]
        share = (at - before.cum_dist_m) / (after.cum_dist_m - before.cum_dist_m)
        eta = etas[index - 1] + (etas[index] - etas[index - 1]) * share if timed else None
        out.append(
            PlanWaypoint(
                position=LatLon(
                    lat=before.lat + (after.lat - before.lat) * share,
                    lon=before.lon + (after.lon - before.lon) * share,
                ),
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


__all__ = ["DEFAULT_INTERVAL", "UNIT_M", "Interval", "distance_markers", "parse_interval"]
