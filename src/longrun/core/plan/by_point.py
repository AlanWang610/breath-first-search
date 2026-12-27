"""A line taken by a point the runner asked it to pass (scope 6.4, 7.8, 10.3; ADR 0140).

A line drawn here goes through its via points because they are what it is drawn through. A line
the runner brought was drawn by them, and a point added to it since was only ever a failed check.
This module says where such a line may be left for the point: where it comes nearest, after the
points that come before this one and before those that come after, and not inside a lock. The
router then draws the way there and back to the line, and everything outside it is the runner's.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from math import ceil, cos, radians
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely

from longrun.core.data.cache import CacheMiss
from longrun.core.geo.gpx import haversine_m, nearest_on, off_line_m
from longrun.core.models.geometry import LatLon, Pin, Route, RoutePoint, Segment
from longrun.core.models.measurement import FlagKind, ScorerResult
from longrun.core.models.request import TOUCH_M, LockedRange
from longrun.core.plan.arbitrate import ALIKE_M
from longrun.core.plan.edits import point_said, via_marks, with_points_at
from longrun.core.routing.base import NoRouteError, RouterUnavailable
from longrun.core.routing.spurs import without_spurs
from longrun.core.verify.checks import MAX_MISS_M

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.verification import VerifyReport
    from longrun.core.routing.base import CostingModel, Router


@dataclass(frozen=True)
class Beside:
    """A part of the line that may be left for a point: where it is nearest to it, how far off
    that is, and how far either way it may be moved."""

    at_m: float
    off_m: float
    low_m: float
    high_m: float


def misses(route: Route, point: LatLon) -> bool:
    """Whether a line does not go by a point, as check 11 has it."""
    return off_line_m(route.points, point.lat, point.lon) > MAX_MISS_M


#: A line no further from a point than this is by it. Check 11 has 150 m, which is for judging a
#: line and is a block: somebody who drags theirs to the next street has asked for that street.
BY_M = 25.0

#: How much nearer a way has to come before a line that is within check 11's 150 m is moved for it.
NEARER_M = 10.0


def wanted_within_m(route: Route, point: LatLon) -> float | None:
    """How near a way has to come to a point to be taken for it, or None where the line is by it."""
    off_m = off_line_m(route.points, point.lat, point.lon)
    if off_m <= BY_M:
        return None
    return MAX_MISS_M if off_m > MAX_MISS_M else off_m - NEARER_M


def beside(
    route: Route, via: Sequence[LatLon], number: int, locked: Sequence[LockedRange]
) -> list[Beside]:
    """Where a line may be left for the via at `number`, the nearest first. Empty where all of it
    that could be is locked.

    Between the vias before and after it that the line goes by, so that they are still passed in
    their order: on an out-and-back the nearest place may be on the wrong way of the two. The
    loop's own locks are no hindrance. They keep one round from undoing another, and a point that
    was asked for is no such round.
    """
    passed = [at for at, point in enumerate(via) if at != number and not misses(route, point)]
    marks = [at_m for at_m, _ in via_marks(route, [via[at] for at in passed])]
    low = max((m for at, m in zip(passed, marks, strict=True) if at < number), default=0.0)
    high = min(
        (m for at, m in zip(passed, marks, strict=True) if at > number), default=route.length_m
    )
    if high - low <= TOUCH_M:  # The line has them in another order, so it says nothing of this one.
        low, high = 0.0, route.length_m
    free: list[tuple[float, float]] = []
    for lock in sorted(locked, key=lambda lock: lock.start_m):
        if lock.source != "loop" and lock.end_m > low and lock.start_m < high:
            free.append((low, lock.start_m))
            low = lock.end_m
    out = []
    for start_m, end_m in [*free, (low, high)]:
        if end_m - start_m <= TOUCH_M:
            continue
        line, (a, b) = with_points_at(route, start_m, end_m)
        off_m, at_m = nearest_on(line.points[a : b + 1], via[number].lat, via[number].lon)
        out.append(Beside(at_m, off_m, start_m, end_m))
    return sorted(out, key=lambda each: each.off_m)


def drawn_by(
    router: Router,
    between: Route,
    place: LatLon,
    areas: list[dict[str, Any]],
    costing: CostingModel | None,
    ctx: ScorerContext,
    within_m: float = MAX_MISS_M,
) -> list[Route]:
    """The router's way from one end of `between` to the other by a place, or none.

    A dead end up to the place is the point of it and stays. None where the way comes no nearer to
    it than `within_m`: a router goes to the nearest path it may use, however far off that is.
    """
    first, last = between.points[0], between.points[-1]
    ends = [Pin(lat=p.lat, lon=p.lon) for p in (first, last)]
    try:
        way = router.route(
            [ends[0], place, ends[1]], avoid_polygons=areas or None, custom_model=costing
        )
    except (NoRouteError, RouterUnavailable):
        return []
    except CacheMiss:
        # Offline on the runner's own cache a plan is followed or fails (ADR 0116). A recording
        # from before there was such a question has no answer to it, and is no worse for that.
        if ctx.from_own_cache:
            raise
        return []
    near = min(way.points, key=lambda p: haversine_m(p.lat, p.lon, place.lat, place.lon))
    if off_line_m(way.points, place.lat, place.lon) > within_m:
        return []
    return [without_spurs(way, keep=[LatLon(lat=near.lat, lon=near.lon)])]


#: A spot this near ground with the same hard flag is on it, however the line is cut into segments.
SAME_PLACE_M = 25.0

#: The share of a long one that may be on other ground and leave it what it was.
A_LITTLE = 0.1

#: How far apart the spots are that a hard flag's ground is known by.
_SPOTS_M = 20.0


@dataclass(frozen=True)
class Danger:
    """A hard flag and where it is, so that one that came is not hidden by one that went."""

    code: str
    #: The ground it is about, a spot every `_SPOTS_M`. None for a flag about the run as a whole.
    ground: tuple[RoutePoint, ...] = ()
    length_m: float = 0.0
    #: Which flag of its line. A road run both ways is two places and one flag.
    flag: int = field(default=0, compare=False)

    def off(self, others: Iterable[Danger]) -> float:
        """How much of it is on none of the `others`, from 0 to 1."""
        origin = self.ground[0]
        spots = shapely.points(_flat(self.ground, origin))
        off = np.ones(len(spots), dtype=bool)
        for other in others:
            if self._reaches(other):
                line = shapely.linestrings(_flat(other.ground, origin))
                off &= shapely.distance(spots, line) > SAME_PLACE_M
        return float(off.mean())

    def _reaches(self, other: Danger) -> bool:
        """Whether the two can meet at all, which most pairs of 100 km cannot."""
        if self.code != other.code or not other.ground:
            return False
        here, there = self.ground[0], other.ground[0]
        apart_m = haversine_m(here.lat, here.lon, there.lat, there.lon)
        return apart_m <= self.length_m + other.length_m + SAME_PLACE_M


def _flat(ground: Sequence[RoutePoint], origin: RoutePoint) -> Any:
    """Metres east and north of `origin`. A dry gap can be 60 km, and in Python its spots against
    another's took 15 s."""
    a_degree = haversine_m(0.0, 0.0, 1.0, 0.0)
    east = a_degree * cos(radians(origin.lat))
    return np.array(
        [((p.lon - origin.lon) * east, (p.lat - origin.lat) * a_degree) for p in ground]
    )


def dangers(
    route: Route, results: Iterable[ScorerResult], segments: Sequence[Segment]
) -> list[Danger]:
    """Every hard flag of a line, once for each stretch it is about."""
    extent = {s.id: ((s.cum_start_m, s.cum_end_m),) for s in segments}
    points = route.points
    along = [p.cum_dist_m for p in points]

    def at(at_m: float) -> RoutePoint:
        there = min(max(bisect_right(along, at_m), 1), len(points) - 1)
        a, b = points[there - 1], points[there]
        share = (at_m - a.cum_dist_m) / ((b.cum_dist_m - a.cum_dist_m) or 1.0)
        where = {"lat": a.lat + (b.lat - a.lat) * share, "lon": a.lon + (b.lon - a.lon) * share}
        return a.model_copy(update=where | {"cum_dist_m": at_m})

    out: list[Danger] = []
    flags = [f for r in results for f in r.flags if f.kind is FlagKind.HARD]
    for number, flag in enumerate(flags):
        spans = flag.ground_m or extent.get(flag.segment_id, ())
        for start_m, end_m in spans:
            first_m, last_m = max(start_m, 0.0), min(end_m, route.length_m)
            length_m = max(last_m - first_m, 0.0)
            parts = max(1, ceil(length_m / _SPOTS_M))
            ground = tuple(at(first_m + length_m * i / parts) for i in range(parts + 1))
            out.append(Danger(flag.reason_code, ground, length_m, number))
        if not spans:
            out.append(Danger(flag.reason_code, flag=number))
    return out


def came(now: Sequence[Danger], had: Sequence[Danger]) -> list[Danger]:
    """Those of `now` that are not in `had`: all of it, or more than a little of it, on ground that
    had none. A dry gap of 20 km with a detour of 100 m in it is the gap that was there."""
    out = []
    for each in now:
        if not each.ground:
            if all(other.ground or other.code != each.code for other in had):
                out.append(each)
            continue
        off = each.off(had)
        if off == 1.0 or each.length_m * off > max(ALIKE_M, each.length_m * A_LITTLE):
            out.append(each)
    return out


def left_of(brought: Sequence[Danger], now: Sequence[Danger]) -> Counter[str]:
    """How many flags of `brought` are still on the line `now` is of, by code. One that a later way
    took a part of is: neither way's note would have named it."""
    whole = {d.code for d in now if not d.ground}
    still = {
        (d.flag, d.code) for d in brought if (d.off(now) < 1.0 if d.ground else d.code in whole)
    }
    return Counter(code for _, code in still)


def named(via: Sequence[LatLon], number: int) -> str:
    """A via as check 11 names it: `via point 1 (42.36010, -71.09420)`."""
    return f"via point {number + 1} {point_said(via[number])}"


def with_reasons(report: VerifyReport | None, why: Mapping[int, str]) -> VerifyReport | None:
    """`report` with check 11 saying why the line still misses each via, by its place in the
    request."""
    if report is None or not why:
        return report
    said = "; ".join(
        f"via point {number + 1}: {each}" if len(why) > 1 else each
        for number, each in sorted(why.items())
    )
    results = [
        check.model_copy(update={"detail": said})
        if check.number == 11 and check.status == "failed"
        else check
        for check in report.results
    ]
    return report.model_copy(update={"results": results})


__all__ = [
    "Beside",
    "Danger",
    "beside",
    "came",
    "dangers",
    "drawn_by",
    "left_of",
    "misses",
    "named",
    "wanted_within_m",
    "with_reasons",
]
