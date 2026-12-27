"""A line taken by a point the runner asked it to pass (scope 6.4, 7.8, 10.3; ADR 0140).

A line drawn here goes through its via points because they are what it is drawn through. A line
the runner brought was drawn by them, and a point added to it since was only ever a failed check.
This module says where such a line may be left for the point: where it comes nearest, after the
points that come before this one and before those that come after, and not inside a lock. The
router then draws the way there and back to the line, and everything outside it is the runner's.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from longrun.core.data.cache import CacheMiss
from longrun.core.geo.gpx import haversine_m, nearest_on, off_line_m
from longrun.core.models.geometry import LatLon, Pin, Route
from longrun.core.models.request import TOUCH_M, LockedRange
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


__all__ = ["Beside", "beside", "drawn_by", "misses", "named", "with_reasons"]
