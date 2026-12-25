"""How long a run took, beside how long its plan said it would (scope 6.2, 6.3; ADR 0095).

A recording is compared where it is on the plan's own line, from the first point that is to the
last, so a watch that measures long, a start in another street and a walk home change nothing.
The first and last 500 m are dropped before anything asks where they were (scope 3.7), a pause
counts for at most five minutes, as it does in a history, and only the two times are kept.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

from longrun.core.models.geometry import Route
from longrun.core.pacing.history import (
    LONGEST_STOP_S,
    MOVING_SPEED_MS,
    Activity,
    TrackPoint,
    _trimmed,
    is_running,
)
from longrun.core.pacing.model import eta_at_distance

#: A recorded point this far from the line is not on it. Wider than a watch is wrong by.
ON_THE_LINE_M = 60.0

#: Recorded points closer together than this say nothing new about where the runner was.
THIN_M = 20.0

#: How far back along the line a position may seem to go: noise while standing at a light.
BACK_M = 30.0

#: How much longer or shorter a recording may be than the line it covers. Past this the runner
#: went another way in the middle, and the time is that way's.
SAME_LENGTH = 0.1

#: Less of the recording than this on the line, and it is another run.
MOSTLY_ON_IT = 0.8

#: The shortest stretch in common that a time is worth comparing over.
MIN_COMPARED_M = 1000.0


class NotThisRun(ValueError):
    """A recording that cannot be compared with a plan, and why."""


def time_on_line(route: Route, etas: Sequence[datetime], run: Activity) -> tuple[float, float]:
    """Seconds taken and seconds planned over the stretch of the plan a recording covers."""
    if not is_running(run):
        raise NotThisRun(f"that recording is of {run.sport}, not of a run")
    points = _thinned(_trimmed(run.points))
    if len(points) < 2:
        raise NotThisRun(
            "that recording is too short: the first and last 500 m of a run are never read"
        )
    found = _along(route, points)
    share = len(found) / len(points)
    if share < MOSTLY_ON_IT:
        raise NotThisRun(f"only {share:.0%} of that recording is on this plan's line")
    (first, start_m), (last, end_m) = found[0], found[-1]
    if end_m - start_m < MIN_COMPARED_M:
        raise NotThisRun("that recording covers less than a kilometre of this plan's line")
    ran_m = last.cum_dist_m - first.cum_dist_m
    if abs(ran_m / (end_m - start_m) - 1.0) > SAME_LENGTH:
        raise NotThisRun(
            f"that recording goes {ran_m / 1000:.1f} km where this plan's line goes "
            f"{(end_m - start_m) / 1000:.1f} km, so the two times are not of one run"
        )
    took = _elapsed(run.points, first.cum_dist_m, last.cum_dist_m)
    planned = eta_at_distance(route, etas, end_m) - eta_at_distance(route, etas, start_m)
    return took, planned.total_seconds()


def local_date(run: Activity) -> date:
    """The day a recording was made, where it was made. Asked at a point past the trim."""
    from longrun.core.geo.solar import utc_offset_for

    at = run.points[0].at
    if at.tzinfo is None:
        return at.date()
    at = at.astimezone(UTC).replace(tzinfo=None)
    kept = _trimmed(run.points)
    if kept:
        offset, _ = utc_offset_for(kept[0].lat, kept[0].lon, at, None)
        at += timedelta(hours=offset)
    return at.date()


def _thinned(points: list[TrackPoint]) -> list[TrackPoint]:
    kept: list[TrackPoint] = []
    for point in points:
        if not kept or point.cum_dist_m - kept[-1].cum_dist_m >= THIN_M:
            kept.append(point)
    return kept


def _along(route: Route, points: list[TrackPoint]) -> list[tuple[TrackPoint, float]]:
    """Each point that is on the line, with how far along the line it is.

    Looked for ahead of the last one found and no further than the runner can have gone, so that
    a lap or an out-and-back is followed round rather than matched to the wrong pass.
    """
    found: list[tuple[TrackPoint, float]] = []
    for point in points:
        if found:
            before, at_m = found[-1]
            gone = point.cum_dist_m - before.cum_dist_m
            expected, low, high = at_m + gone, at_m - BACK_M, at_m + 1.5 * gone + 100.0
        else:
            expected, low, high = point.cum_dist_m, 0.0, route.length_m
        place = _nearest(route, point, expected, low, high)
        if place is not None:
            found.append((point, place))
    return found


def _nearest(
    route: Route, point: TrackPoint, expected: float, low: float, high: float
) -> float | None:
    """The place on the line between `low` and `high` that this point is at, or `None`.

    Of two passes over the same ground, the one nearer to where the runner should be by now.
    """
    line = route.points
    first = max(bisect_right(line, low, key=lambda p: p.cum_dist_m) - 1, 0)
    last = min(bisect_left(line, high, key=lambda p: p.cum_dist_m), len(line) - 1)
    east = 111_320.0 * math.cos(math.radians(point.lat))
    best: tuple[float, float] | None = None
    for a, b in zip(line[first:last], line[first + 1 : last + 1], strict=True):
        ax, ay = (a.lon - point.lon) * east, (a.lat - point.lat) * 111_320.0
        bx, by = (b.lon - point.lon) * east, (b.lat - point.lat) * 111_320.0
        dx, dy = bx - ax, by - ay
        span = dx * dx + dy * dy
        t = min(max(-(ax * dx + ay * dy) / span, 0.0), 1.0) if span else 0.0
        at_m = a.cum_dist_m + t * (b.cum_dist_m - a.cum_dist_m)
        off = math.hypot(ax + t * dx, ay + t * dy)
        if off > ON_THE_LINE_M or not low <= at_m <= high:
            continue
        cost = off + 0.1 * abs(at_m - expected)
        if best is None or cost < best[0]:
            best = (cost, at_m)
    return None if best is None else best[1]


def _elapsed(points: list[TrackPoint], start_m: float, end_m: float) -> float:
    """Seconds between two distances, a stop counting for `LONGEST_STOP_S` at the most."""
    total = standing = 0.0
    for before, after in zip(points, points[1:], strict=False):
        if before.cum_dist_m < start_m or after.cum_dist_m > end_m:
            continue
        seconds = (after.at - before.at).total_seconds()
        if seconds <= 0:
            continue
        if (after.cum_dist_m - before.cum_dist_m) / seconds < MOVING_SPEED_MS:
            standing += seconds
            continue
        total += min(standing, LONGEST_STOP_S) + seconds
        standing = 0.0
    return total + min(standing, LONGEST_STOP_S)


__all__ = ["NotThisRun", "local_date", "time_on_line"]
