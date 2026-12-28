"""Changing a plan that already exists (scope 7.8, 10.3).

Scope 10.3's direct manipulation is five gestures. Three are writes to a *request* - lock,
unlock, add a via - and two change the **line**: choosing an alternative for a flagged
stretch, and redrawing the whole thing after the request has moved.

**All five live here as functions over plain lists**, because a request has two homes and
both of them need the same answer. `Scratchpad.locked` is the loop's live list and
`PlanRequest.locked` is what the runner asked for and what `gpx_verify` check 10 reads;
`agent.loop._with_locks` exists because the two drift. A second implementation would drift
in the same way and in a place nobody is watching, so `Scratchpad` delegates here and the
CLI operates on a stored plan's request through the same three functions.

Both produce a `Route` with `source="edited"`, which until M11 was a literal declared in
`core/models/geometry.py` and written by nothing in `src/`. A field with no producer is a
field every reader is free to be wrong about, and `route_diff`, `gpx_verify` check 10 and
the plan sheet all have a reason to ask.

Nothing here scores, and nothing here opens a context. A route is produced; what to do
about it is `core.plan.refresh.rescore_plan`'s question and the CLI's.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime, time
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from longrun.core.geo.follow import Track
from longrun.core.geo.gpx import haversine_m, joined, off_line_m
from longrun.core.models.geometry import LatLon, Pin, Route, RoutePoint
from longrun.core.models.request import TOUCH_M, LockedRange, LockSource, PlanRequest
from longrun.core.plan.jumps import after_edit
from longrun.core.routing.base import NoRouteError

if TYPE_CHECKING:  # pragma: no cover
    from datetime import date as date_type

    from longrun.core.models.context import ScorerContext
    from longrun.core.models.coverage import CoverageEntry
    from longrun.core.models.plan import Plan
    from longrun.core.plan.scratchpad import Scratchpad
    from longrun.core.routing.base import CostingModel, Router


class NotAnEdit(ValueError):
    """An edit was asked for that would leave the line unchanged, or leave it in pieces."""


def lock_range(
    locked: Sequence[LockedRange],
    start_m: float,
    end_m: float,
    reason: str | None = None,
    *,
    source: LockSource = "user",
) -> list[LockedRange]:
    """`locked` with one more range on it (scope 6.4).

    **Appends, and deliberately does not merge.** Two overlapping locks and their union
    exclude exactly the same segments - `locked_segment_ids` is a union over ranges - so
    merging changes nothing the loop can see, and it *does* change something a reader can:
    the golden expectation records `loop.locked` verbatim, entry by entry, which is how it
    notices a lock that stopped being applied. Collapsing the list would move that without
    changing a measurement. `unlock_range` is where ranges are taken apart, and it handles
    overlaps because it has to.
    """
    return [*locked, LockedRange(start_m=start_m, end_m=end_m, reason=reason, source=source)]


def on_line(route: Route, start_m: float, end_m: float) -> tuple[float, float]:
    """`start_m`-`end_m` as a stretch `route` has, cut at its finish.

    A lock on ground past the finish holds nothing and says it does.
    """
    if not 0 <= start_m < end_m:
        raise NotAnEdit(
            f"a range runs from its start on to its end, in metres from the start of the line, "
            f"and not from {start_m:.0f} to {end_m:.0f}"
        )
    length_m = route.length_m
    if start_m >= length_m:
        raise NotAnEdit(
            f"this line is {length_m:.0f} m long, so it has no {start_m:.0f}-{end_m:.0f} m"
        )
    return start_m, min(end_m, length_m)


#: What is left of a lock below this is rounding. A lock is moved to the line's own metres at
#: every redraw, and "200 to 600" released of 200.0 to 600.0000002 left one of no length, which
#: the next redraw could not keep and said so.
_LEAST_LOCK_M = 1.0

#: How finely the part of a lock that a new line leaves is told from the rest of it, and the
#: shortest piece of the rest that is worth a lock of its own.
_FINEST_M, _LEAST_PART_M = 20.0, 60.0

#: How many of the places where a lock was lost are named.
_NAMED = 4


def unlock_range(
    locked: Sequence[LockedRange],
    start_m: float,
    end_m: float,
    *,
    source: LockSource | None = None,
) -> tuple[list[LockedRange], list[LockedRange]]:
    """`locked` with `start_m`-`end_m` released, and the locks that release took apart.

    **A partial overlap is trimmed, not dropped.** A runner who frees 2-3 km of a lock
    spanning 0-10 km has said nothing about the other nine, and removing the whole entry
    would reopen them to the next round's reroute - which is the failure scope 8.4's
    auto-lock exists to prevent, arriving through the undo button. Each surviving piece
    keeps the original `reason` and `source`: narrowing a range the loop wrote does not
    make it the runner's. One under `_LEAST_LOCK_M` does not survive.

    `source` selects whose locks may be taken apart, which is what `LockedRange.source`
    exists for. `None` means any, the honest reading of "free this range"; the UI's "unlock
    what I locked" passes `"user"` and leaves the loop's own reroute locks standing.

    Returns `(kept, freed)`, with `freed` holding the locks **as they were before**, so a
    caller with a terminal reports what it released rather than a count of nothing.
    """
    if end_m <= start_m:
        raise NotAnEdit("unlocked range must have positive length")

    kept: list[LockedRange] = []
    freed: list[LockedRange] = []
    for lock in locked:
        selected = source is None or lock.source == source
        if not selected or not lock.holds(start_m, end_m):
            kept.append(lock)
            continue
        freed.append(lock)
        # Up to two survivors: the head before the released range and the tail after it.
        # Both, for a lock the range falls strictly inside.
        if start_m - lock.start_m >= _LEAST_LOCK_M:
            kept.append(lock.model_copy(update={"end_m": start_m}))
        if lock.end_m - end_m >= _LEAST_LOCK_M:
            kept.append(lock.model_copy(update={"start_m": end_m}))
    return kept, freed


def freed_note(lock: LockedRange, start_m: float, end_m: float) -> str:
    """What was released of `lock`, which is only the part of it that was asked for."""
    low, high = max(lock.start_m, start_m), min(lock.end_m, end_m)
    rest = (
        ""
        if low - lock.start_m < _LEAST_LOCK_M and lock.end_m - high < _LEAST_LOCK_M
        else (f" of {lock.start_m:.0f}-{lock.end_m:.0f}")
    )
    return (
        f"released {low:.0f}-{high:.0f} m{rest} ({lock.source}: {lock.reason or 'no reason given'})"
    )


def locks_after_splice(
    locked: Sequence[LockedRange], start_m: float, end_m: float, delta_m: float
) -> list[LockedRange]:
    """`locked` in the new line's metres, after `start_m`-`end_m` was replaced.

    A lock is a pair of distances, and a splice changes every distance after it: a 200 m
    stretch swapped for a 600 m one leaves a lock on "5000-5400 m" naming ground 400 m
    short of the ground it was set on. A mark before the cut keeps its number, a mark after
    it moves by `delta_m`, and a mark inside it lands on the nearer end of the new stretch -
    there is no longer a "300 m into" a stretch that is gone.
    """

    def moved(at: float) -> float:
        if at <= start_m:
            return at
        if at >= end_m:
            return at + delta_m
        return start_m if at - start_m < end_m - at else end_m + delta_m

    out: list[LockedRange] = []
    for lock in locked:
        begins, ends = moved(lock.start_m), moved(lock.end_m)
        if ends > begins:
            out.append(lock.model_copy(update={"start_m": begins, "end_m": ends}))
    return out


def relocate_locks(
    locked: Sequence[LockedRange], before: Route, after: Route
) -> tuple[list[LockedRange], list[str]]:
    """`locked` on a line drawn again from scratch, and what could not be kept.

    `redraw` pins the router to a locked stretch, so the stretch is normally still there at
    a different distance. When it is not - an avoid area laid over a lock, say - the two
    requests contradict each other: what the new line still runs stays locked, and the runner is
    told of the rest rather than left with a lock that names somebody else's street.
    """
    track = Track(after)
    grew_m = after.length_m - before.length_m
    kept: list[LockedRange] = []
    lost: list[str] = []
    for lock in locked:
        parts = _parts_held(track, before, lock, grew_m)
        kept += [
            lock.model_copy(update={"start_m": part.now_m[0], "end_m": part.now_m[1]})
            for part in parts
        ]
        which = f"the lock on {lock.start_m:.0f}-{lock.end_m:.0f} m could not be kept"
        if not parts:
            lost.append(f"{which}: the new line does not keep to that stretch")
            continue
        marks = [lock.start_m, *(m for part in parts for m in part.was_m), lock.end_m]
        gone = [(a, b) for a, b in zip(marks[::2], marks[1::2], strict=True) if b - a > 1.0]
        if gone:
            where = " and ".join(f"{a:.0f}-{b:.0f} m" for a, b in gone[:_NAMED])
            if len(gone) > _NAMED:
                where += f" and {len(gone) - _NAMED} more places"
            lost.append(
                f"{which} on {where}: the new line does not keep to it there. "
                "The rest is still locked"
            )
        elif len(parts) > 1:
            where = " and ".join(f"{part.was_m[1]:.0f} m" for part in parts[:-1][:_NAMED])
            if len(parts) - 1 > _NAMED:
                where += f" and {len(parts) - 1 - _NAMED} more places"
            lost.append(
                f"{which} whole: the new line goes off it at {where} and comes back. "
                "Both sides are still locked"
            )
    return kept, lost


class _Part(NamedTuple):
    """A piece of a lock, in the old line's metres and in the new line's."""

    was_m: tuple[float, float]
    now_m: tuple[float, float]


def _parts_held(track: Track, before: Route, lock: LockedRange, grew_m: float) -> list[_Part]:
    """What the new line still runs of a lock, in the order both lines run it.

    All of it, normally. If not, each piece is followed from where it begins to where the new
    line leaves it, and the next one is looked for only further on: on laps a piece found on an
    earlier one would lie under a lock that is there already.
    """
    from longrun.core.plan.diff import SAME_LINE_M

    held = _stretch_points(before, lock.start_m, lock.end_m)
    if not held:
        return []
    if (found := _held_again(track, held, grew_m)) is not None:
        return [_Part((lock.start_m, lock.end_m), found)]
    held = _filled_in(held, _FINEST_M)
    parts: list[_Part] = []
    at = 0
    while at < len(held) - 1:
        was_m = held[at].cum_dist_m
        runs = [
            (begins, *_run_of(track, held, at, begins))
            for begins in track.passes(held[at], SAME_LINE_M)
            if not parts or begins >= parts[-1].now_m[1]
        ]
        runs = [run for run in runs if held[run[1]].cum_dist_m - was_m >= _LEAST_PART_M]
        if not runs:
            at += 1
            continue
        if parts:
            begins, last, ends = runs[0]
        else:
            begins, last, ends = min(
                runs, key=lambda run: min(abs(run[0] - was_m), abs(run[0] - was_m - grew_m))
            )
        parts.append(_Part((was_m, held[last].cum_dist_m), (begins, ends)))
        at = last
    return parts


def _run_of(track: Track, held: Sequence[RoutePoint], at: int, begins: float) -> tuple[int, float]:
    """How far the new line keeps to `held` from the point `at`, which it passes at `begins`: the
    last point it does so for, and where that is on it."""
    from longrun.core.plan.diff import SAME_LINE_M

    slack_m = 2 * SAME_LINE_M
    last, ends = at, begins
    while last < len(held) - 1:
        # A few at a time: what comes after the place where it leaves is not worth following.
        some = held[last : last + 33]
        for point, mark in zip(
            some[1:], track.follow(some, ends, SAME_LINE_M, slack_m)[1:], strict=True
        ):
            if mark.at_m is None:
                return last, ends
            run_m = point.cum_dist_m - held[at].cum_dist_m
            if abs(mark.at_m - begins - run_m) > max(slack_m, run_m * 0.1):
                return last, ends
            last, ends = last + 1, mark.at_m
    return last, ends


def _filled_in(points: Sequence[RoutePoint], every_m: float) -> list[RoutePoint]:
    """`points` with more between any two that are further apart than `every_m`."""
    out = [points[0]]
    for a, b in pairwise(points):
        steps = max(1, math.ceil((b.cum_dist_m - a.cum_dist_m) / every_m))
        out += [
            RoutePoint(
                lat=a.lat + (b.lat - a.lat) * i / steps,
                lon=a.lon + (b.lon - a.lon) * i / steps,
                cum_dist_m=a.cum_dist_m + (b.cum_dist_m - a.cum_dist_m) * i / steps,
            )
            for i in range(1, steps)
        ]
        out.append(b)
    return out


def keep_locks(plan: Plan, pad: Scratchpad, line: Route) -> Plan:
    """`plan` with each lock where its ground is on `line`. One that was lost goes on `pad.policy`,
    for the plan to say.
    """
    kept, lost = relocate_locks(plan.request.locked, plan.route, line)
    if lost:
        said = [f"{text[:1].upper()}{text[1:]}." for text in lost]
        pad.policy = pad.policy.model_copy(update={"gave_way": [*pad.policy.gave_way, *said]})
    request = plan.request.model_copy(update={"locked": kept})
    return plan.model_copy(update={"request": request})


def _held_again(
    track: Track, held: Sequence[RoutePoint], grew_m: float
) -> tuple[float, float] | None:
    """Where the new line runs along `held`, in the same order and over the same length.

    **Every pass is tried, and the direction is what tells them apart.** An out-and-back runs
    along the locked street twice; only one of the two goes the way the lock does. A second lap
    goes the same way too, so between those the nearer to where the lock was wins - counted from
    the start, or from the finish, since a redraw may have grown the line before the lock.
    """
    from longrun.core.plan.diff import SAME_LINE_M

    start_m, length_m = held[0].cum_dist_m, held[-1].cum_dist_m - held[0].cum_dist_m
    slack_m = max(2 * SAME_LINE_M, length_m * 0.1)
    best: tuple[float, float, float] | None = None
    for begins in track.passes(held[0], SAME_LINE_M):
        marks = track.follow(held, begins, SAME_LINE_M, slack_m)
        ends = marks[-1].at_m
        if ends is None or ends <= begins or any(mark.at_m is None for mark in marks):
            continue
        stretched = abs(ends - begins - length_m)
        if stretched > slack_m:
            continue
        moved = min(abs(begins - start_m), abs(begins - start_m - grew_m))
        if best is None or stretched + moved < best[0]:
            best = (stretched + moved, begins, ends)
    return None if best is None else best[1:]


def _stretch_points(line: Route, start_m: float, end_m: float) -> list[RoutePoint]:
    """The line from `start_m` to `end_m`, with a point put exactly at each end.

    The ends matter: a lock read off the sampled points inside it lost up to a point spacing
    at either end each time it was moved.
    """
    points = line.points
    start_m, end_m = max(0.0, start_m), min(end_m, points[-1].cum_dist_m)
    if end_m <= start_m:
        return []

    def at(metres: float) -> RoutePoint:
        after = next(i for i, p in enumerate(points) if p.cum_dist_m >= metres)
        a, b = points[max(0, after - 1)], points[after]
        run = b.cum_dist_m - a.cum_dist_m
        part = (metres - a.cum_dist_m) / run if run > 0 else 0.0
        return RoutePoint(
            lat=a.lat + (b.lat - a.lat) * part,
            lon=a.lon + (b.lon - a.lon) * part,
            cum_dist_m=metres,
        )

    inside = [p for p in points if start_m < p.cum_dist_m < end_m]
    return [at(start_m), *inside, at(end_m)]


#: How often a redraw is pinned to a locked stretch. Close enough that the router has no
#: shorter street to take between two pins; far enough that a long lock is not a hundred vias.
LOCK_PIN_M = 250.0


def redraw_waypoints(request: PlanRequest, line: Route | None) -> list[LatLon]:
    """What the router is asked to pass through: the ends, the vias, and every lock.

    Scope 6.4 calls a locked range one "excluded from rerouting", and a redraw that sent
    only the ends and the vias was free to draw straight over it. So a lock is sent as pins
    along the stretch it holds, in the order the line runs, between whichever vias it lies
    between. With no locks this is the loop's own list, exactly.
    """
    if request.start is None or request.end is None:
        raise NotAnEdit("a redraw needs a start and an end; this request has neither")
    if line is None or not request.locked:
        return [request.start, *request.via, request.end]
    return [request.start, *(point for _, point in _marks(request, line)), request.end]


def _marks(request: PlanRequest, line: Route) -> list[tuple[float, LatLon]]:
    """The vias and the pins of every lock, each at its distance along `line`, in order."""
    marks = via_marks(line, request.via)
    for lock in request.locked:
        inside = [p for p in line.points if lock.covers(p.cum_dist_m)]
        due = lock.start_m
        for point in inside:
            if point.cum_dist_m >= due or point is inside[-1]:
                marks.append((point.cum_dist_m, Pin(lat=point.lat, lon=point.lon)))
                due = point.cum_dist_m + LOCK_PIN_M
    return sorted(marks, key=lambda mark: mark[0])


def _hold_locks(
    drawn: Route, before: Route | None, request: PlanRequest, areas: Sequence[dict[str, Any]]
) -> Route:
    """`drawn`, with every locked stretch it does not run along put back as it was.

    A pin holds the router to a place and not to the way there. Phoenix, 28 December: it went
    round a block between two pins 260 m apart, on the locked street itself, and the lock was
    dropped. An area the runner laid over a lock is newer than the lock and wins; `relocate_locks`
    names that lock as lost.
    """
    from shapely.geometry import LineString

    from longrun.core.routing.avoid import drawn_ground

    if before is None:
        return drawn
    for lock in sorted(request.locked, key=lambda lock: lock.start_m):
        held = _stretch_points(before, lock.start_m, lock.end_m)
        if len(held) < 2 or _held_again(Track(drawn), held, drawn.length_m - before.length_m):
            continue
        ground = LineString([(p.lon, p.lat) for p in held])
        if any(drawn_ground(area).intersects(ground) for area in areas):
            continue
        marks = _marks(request, before)
        reached = via_marks(drawn, [point for _, point in marks])
        pins = [
            now
            for (was, _), (now, _) in zip(marks, reached, strict=True)
            if lock.start_m <= was <= lock.end_m
        ]
        if pins:
            begins, ends = _around(drawn, held, pins[0], pins[-1])
            head = [p for p in drawn.points if p.cum_dist_m < begins]
            tail = [p for p in drawn.points if p.cum_dist_m > ends]
            drawn = drawn.model_copy(update={"points": joined([*head, *held, *tail])})
    return drawn


#: A point this much further off for a lock than it would be without is one the lock cost. Less
#: is the other side of the street.
_LEFT_BY_M = 25.0


def point_said(point: LatLon) -> str:
    """A point as a warning names it, and as it is found again in one."""
    return f"({point.lat:.5f}, {point.lon:.5f})"


def _points_left(free: Route, held: Route, request: PlanRequest) -> list[str]:
    """What to say of each point the line leaves because a locked stretch was put back.

    The point is then nearest to the locked street, and the way to it was off that street. The
    lock wins, as it does over everything but ground closed since. By how much is said, at any
    distance: check 11 passes a point 100 m off, and that is the next street.
    """
    from longrun.core.plan.avoided import GAVE_WAY_SAID

    if held is free:
        return []
    out = []
    for number, via in enumerate(request.via, start=1):
        misses = off_line_m(held.points, via.lat, via.lon)
        if misses - off_line_m(free.points, via.lat, via.lon) <= _LEFT_BY_M:
            continue
        out.append(
            f"{GAVE_WAY_SAID}a locked stretch, and via point {number} {point_said(via)}. The "
            f"lock was kept, and the line passes {misses:.0f} m from the "
            f"point, at km {(distance_along(held, via) or 0.0) / 1000:.2f}. Unlock that stretch "
            "and re-route to go there."
        )
    return out


def _around(
    line: Route, held: Sequence[RoutePoint], first_m: float, last_m: float
) -> tuple[float, float]:
    """Where `line` comes to `held` and leaves it, given where it passes its first and last pin.

    A pin stands on a sampled point, which can be a point spacing inside the lock.
    """
    from longrun.core.plan.diff import SAME_LINE_M

    track = Track(line)
    comes = [at for at in track.passes(held[0], SAME_LINE_M) if at <= first_m]
    leaves = [at for at in track.passes(held[-1], SAME_LINE_M) if at >= last_m]
    return max(comes, default=first_m), min(leaves, default=last_m)


def via_marks(line: Route, vias: Sequence[LatLon]) -> list[tuple[float, LatLon]]:
    """Each via at the pass of the line that visits it, given that they are visited in order.

    The nearest place alone puts a via on the way home of an out-and-back at the same street on
    the way out, ahead of the turn it comes after, and the redraw is then asked for a line that
    doubles back.
    """
    from longrun.core.plan.diff import SAME_LINE_M

    track = Track(line)
    out: list[tuple[float, LatLon]] = []
    reached = 0.0
    for via in vias:
        nearest = distance_along(line, via) or 0.0
        where = RoutePoint(lat=via.lat, lon=via.lon, cum_dist_m=0.0)
        later = [at for at in track.passes(where, SAME_LINE_M) if at >= reached]
        reached = max(reached, later[0] if later else nearest)
        out.append((reached, via))
    return out


def insert_via(
    via: Sequence[LatLon], point: LatLon, route: Route | None, at_m: float | None = None
) -> tuple[list[LatLon], int]:
    """`via` with `point` added where it falls along `route`, and the index it went in at.

    **In route order, not appended.** `via` is an ordered list and `agent.loop` draws
    through it in that order, so appending a point that belongs at 3 km to a list whose last
    entry is at 30 km asks for a route that runs out and back.

    With no route there is nothing to order against and it appends: that is generate mode,
    where the runner is still naming points and the order they name them in is the order
    they meant.
    """
    where = at_m if at_m is not None else distance_along(route, point)
    out = list(via)
    if route is None or where is None:
        out.append(point)
        return out, len(out) - 1
    index = sum(1 for each in out if (distance_along(route, each) or 0.0) <= where)
    out.insert(index, point)
    return out, index


def distance_along(route: Route | None, point: LatLon) -> float | None:
    """Where a point sits along a line, to the nearest sampled point.

    The rule `start_time_optimizer._eta_at` already uses, and for the same reason: the
    question is which kilometre mark a place is at, and route points are far finer than that
    answer needs to be. `None` when there is no line to ask about - which is not zero, since
    zero is the start.
    """
    if route is None:
        return None
    best: float | None = None
    at = 0.0
    for candidate in route.points:
        gap = haversine_m(point.lat, point.lon, candidate.lat, candidate.lon)
        if best is None or gap < best:
            best, at = gap, candidate.cum_dist_m
    return at


def scored_at(plan: Plan, *, on: date_type | None = None, at: time | None = None) -> datetime:
    """The hour an edit to `plan` should be re-scored at.

    Here rather than in a command, because M12 gave the same five gestures a second door
    and this is the rule both have to agree on. An edit asks "what is this line *now*", so
    silently moving the date would change every time-dependent answer under cover of a
    geometry change - and a CLI and an HTTP handler that each picked their own hour would
    score the same edit differently, which is the drift `agent.loop._with_locks` exists to
    document and `core.plan.edits` exists to prevent.

    The plan's first ETA is preferred over `request.start_time` because it is the time the
    plan was *actually* scored at: `longrun plan --start-window` drops the start time and
    scores at the window's earliest, so a plan can have a window and no start time at all.
    Reading the clock is not among the options - `core/` may not, and an edit re-scored at
    the wall clock would answer a question nobody asked.

    The day is the plan's, which for a window past midnight is the evening it opens: 00:30 in
    one is the next day, and read as the plan's own date it would be the night before.
    """
    day = on if on is not None else plan.request.date
    clock = at
    if clock is None:
        clock = plan.etas[0].time() if plan.etas else (plan.request.start_time or time())
    window = plan.request.start_window
    return datetime.combine(day, clock) if window is None else window.at(day, clock)


def splice(route: Route, start_m: float, end_m: float, replacement: Route) -> Route:
    """The line, with `start_m`-`end_m` replaced by `replacement`. Scope 10.3's "choose an
    alternative", which auto-locks (scope 7.8) once the caller has the new line.

    **The head and the tail keep their elevations and the replacement has none**, and that
    is the whole reason this returns a route rather than a list of points. Scope 7.1 says
    elevation comes from the terrain model, and the terrain under the untouched two-thirds
    of a route has not changed - so re-reading a DEM for it would be work at best and, on a
    machine with no rasters, would replace a good profile with nulls. The replaced stretch
    reads as unknown until something samples it, which `ElevationProfile.samples_missing`
    already counts and reports.

    **The join is the caller's to get right.** Nothing here checks that `replacement` starts
    and ends near the cut, because the honest threshold for "near" is the router's, not
    this function's: an alternative asked for between two points on the line connects by
    construction, and a line spliced with something unrelated is what `gpx_verify` exists to
    catch. What is refused is the pair of mistakes that produce no line at all - a cut with
    no length, and one that consumes an end of the route.
    """
    if end_m <= start_m:
        raise NotAnEdit("a spliced range must have positive length")
    head = [p for p in route.points if p.cum_dist_m < start_m]
    tail = [p for p in route.points if p.cum_dist_m > end_m]
    if not head or not tail:
        raise NotAnEdit(
            f"splicing {start_m:.0f}-{end_m:.0f} m of a {route.length_m:.0f} m route would "
            f"consume one of its ends; choose a stretch that starts and stops inside it"
        )
    middle = [p.model_copy(update={"ele_m": None}) for p in replacement.points]
    return Route(
        id=route.id,
        points=joined([*head, *middle, *tail]),
        name=route.name,
        source="edited",
    )


def with_chosen(
    plan: Plan, start_m: float, end_m: float, replacement: Route, reason: str
) -> tuple[Plan, Route]:
    """`plan` asking for a stretch replaced and locked, and its new line.

    The lock covers the new stretch, as the runner's own, and every other lock is moved to where
    its ground now is: `splice` changes every distance after the cut (`locks_after_splice`).
    Where the stretch does not reach the line is kept on the plan, for every later pass to look at.
    """
    from longrun.core.routing.custom_model import with_choice

    line = splice(plan.route, start_m, end_m, replacement)
    delta_m = line.length_m - plan.route.length_m
    begins_m, ends_m = start_m, end_m + delta_m
    if ends_m <= begins_m:
        # Cut out of a long step with no points in it, whose metres the line has no more: the
        # stretch is between the points on either side of it.
        begins_m = max(p.cum_dist_m for p in plan.route.points if p.cum_dist_m < start_m)
        ends_m = min(p.cum_dist_m for p in plan.route.points if p.cum_dist_m > end_m) + delta_m
    locked = lock_range(
        locks_after_splice(plan.request.locked, start_m, end_m, delta_m),
        begins_m,
        ends_m,
        reason=reason,
        source="user",
    )
    request = plan.request.model_copy(update={"locked": locked})
    loose = after_edit(plan.loose, plan.route, line, start_m, end_m, replacement)
    manifest = plan.manifest
    if (drawn := manifest.drawn_with) is not None:
        drawn = with_choice(drawn, plan.profile)
        manifest = manifest.model_copy(update={"drawn_with": drawn})
    changed = {"request": request, "loose": loose, "manifest": manifest}
    return plan.model_copy(update=changed), line


#: What a plan with no start and end is, where something would have to be routed between them.
OWN_LINE = "this plan is your own line, with no start and end to route between"


def has_ends(request: PlanRequest) -> bool:
    """Whether a line can be drawn again for `request`: a repaired one cannot be."""
    return request.start is not None and request.end is not None


def how_to_pass(request: PlanRequest, path: Path) -> str:
    """How the line comes to go through a point that was added to the plan at `path`."""
    if has_ends(request):
        return "re-route to draw through it"
    return (
        f"this plan is your own line, so the next repair takes it by the point, where there is a "
        f"way, and keeps the rest: {how_to_repair(path)}"
    )


def how_to_stay_out(request: PlanRequest, path: Path, what: str = "the area") -> str:
    """How the line comes to stay off `what`, which was added to the plan at `path`."""
    if has_ends(request):
        return "re-route to honour it"
    return (
        f"this plan is your own line, so the next repair takes it off {what}, where there is a "
        f"way round, and keeps the rest: {how_to_repair(path)}"
    )


def how_to_repair(path: Path) -> str:
    """Both places a runner can have their own line, stored at `path`, repaired again from."""
    return f"Repair on the page, or longrun repair {path} --out DIR"


#: A detour this near the line it left is still on the line's own street, looked at this often.
RETRACE_M = 10.0
RETRACE_EVERY_M = 5.0


def rejoin(
    route: Route,
    start_index: int,
    end_index: int,
    replacement: Route,
    *,
    low_m: float = 0.0,
    high_m: float = math.inf,
) -> tuple[Route, float, float]:
    """The line with everything between two of its points replaced (scope 8.1 step 6), and
    the stretch of `route` that went, in metres.

    `splice` by index rather than by metres, and either cut may be an end of the line: a
    flagged first kilometre is rerouted from the start itself. Outside the cut every point
    is the one that was there. Elevation is left off throughout, because a scoring pass
    reads the whole line's from the terrain model.

    The cut is at the last corner the detour shares with the line, which is not always the
    pin it was asked from. With the way ahead closed a router may go back the way the runner
    came, and joining at the pin drew that street twice: 204 m out and the same 204 m back on
    a 15 km loop. So where the detour starts by running back along the line, the cut moves
    back with it, and the same at the far end. Never past `low_m` or `high_m`: a lock, or a
    point the runner asked to pass, is somewhere the line has to go even if it goes twice.

    Only a run along the line counts. A detour that crosses it further on may be on a bridge.
    """
    points = route.points
    start_m, end_m = points[start_index].cum_dist_m, points[end_index].cum_dist_m
    before = _cut(points, 0, start_index, max(low_m, 0.0), start_m)[::-1]
    after = _cut(points, end_index, len(points) - 1, end_m, min(high_m, route.length_m))
    path = replacement.points
    near, back_m = _run_along(path, before)
    far, on_m = _run_along(path[::-1], after)
    path_m = replacement.length_m
    if max(near, far) >= path_m - RETRACE_EVERY_M and not min(near, far):
        # Past a turn-round, all it does is join the way out to the way home. The line turns
        # where it was left, and does not go on to the other pin and back.
        if near:
            near, back_m = path_m, min(back_m + path_m - near, start_m - max(low_m, 0.0))
        else:
            far, on_m = path_m, min(on_m + path_m - far, min(high_m, route.length_m) - end_m)
    elif near + far >= path_m - RETRACE_EVERY_M:
        # Nothing would be left of it: it goes round by the rest of the line, both ways.
        near = back_m = far = on_m = 0.0

    head, tail = points[: start_index + 1], points[end_index:]
    # Both ends are measured along the detour, so both come off before the turn, which is
    # measured along the line, goes on.
    path = [
        p
        for p in path
        if (not back_m or p.cum_dist_m >= near) and (not on_m or p.cum_dist_m <= path_m - far)
    ]
    if back_m:
        start_m -= back_m
        head = [p for p in points if p.cum_dist_m < start_m]
        turn = _at(points, start_m).model_copy(
            update={"way_id": _at(replacement.points, near).way_id}
        )
        path = [turn, *path]
    if on_m:
        end_m += on_m
        tail = [_at(points, end_m), *(p for p in points if p.cum_dist_m > end_m)]
    line = route.model_copy(update={"points": joined([*head, *path, *tail])})
    return line, start_m, end_m


def with_points_at(route: Route, *metres: float) -> tuple[Route, list[int]]:
    """`route` with a point at each of these distances, and which they are. Points can be hundreds
    of metres apart, and a line that leaves at the one before has left somewhere else."""
    points = list(route.points)
    for at_m in metres:
        if all(abs(p.cum_dist_m - at_m) > TOUCH_M for p in points):
            after = next(i for i, p in enumerate(points) if p.cum_dist_m > at_m)
            points.insert(after, _at(points, at_m))
    found = [
        min(range(len(points)), key=lambda i: abs(points[i].cum_dist_m - at_m)) for at_m in metres
    ]
    return route.model_copy(update={"points": points}), found


def _at(points: Sequence[RoutePoint], at_m: float) -> RoutePoint:
    """The place that far along a line, on the way the line is on there."""
    last = max((i for i, p in enumerate(points) if p.cum_dist_m <= at_m), default=0)
    here, there = points[last], points[min(last + 1, len(points) - 1)]
    gap = there.cum_dist_m - here.cum_dist_m
    f = (at_m - here.cum_dist_m) / gap if gap > 0 else 0.0
    return here.model_copy(
        update={
            "lat": here.lat + (there.lat - here.lat) * f,
            "lon": here.lon + (there.lon - here.lon) * f,
            "ele_m": None,
            "cum_dist_m": at_m,
        }
    )


def _cut(
    points: Sequence[RoutePoint], first: int, last: int, from_m: float, to_m: float
) -> list[RoutePoint]:
    """The line between two distances along it, both ends included."""
    if to_m <= from_m:
        return []
    inside = [p for p in points[first : last + 1] if from_m < p.cum_dist_m < to_m]
    return [_at(points, from_m), *inside, _at(points, to_m)]


def _run_along(
    path: Sequence[RoutePoint], line: Sequence[RoutePoint], near_m: float = RETRACE_M
) -> tuple[float, float]:
    """How far `path` runs along `line` from where both begin: metres of each, or zeros.

    A router puts a pin on the nearest path it may use, so with the street closed there the
    detour can begin a few tens of metres along the line instead. The run starts from there,
    or the line went to the pin and back for nothing.

    In step, so two lines that meet again later are not one run. The end is the last place
    they were truly together: a side street is still within `near_m` of the corner for the
    first few metres of it.
    """
    if len(line) < 2:
        return 0.0, 0.0
    a, b = _every(path), _every(line)
    off_m = haversine_m(*a[0], *b[0])
    at = 0
    if off_m > RETRACE_M:
        reach = [haversine_m(*a[0], *p) for p in b[: int(1.5 * off_m / RETRACE_EVERY_M) + 1]]
        at = reach.index(min(reach)) if min(reach) <= RETRACE_M else 0
    first = last = exact = (0, at)
    for i in range(1, len(a)):
        window = range(at, min(at + 4, len(b)))
        gaps = [haversine_m(*a[i], *b[j]) for j in window]
        best = min(gaps)
        if best > near_m:
            break
        at = window[gaps.index(best)]
        last = (i, at)
        if best <= RETRACE_EVERY_M / 2:
            exact = last
    if last[0] - exact[0] <= 2 * near_m / RETRACE_EVERY_M:
        last = exact
    if last[0] * RETRACE_EVERY_M <= RETRACE_M or last[1] == first[1]:
        last = first
    return last[0] * RETRACE_EVERY_M, last[1] * RETRACE_EVERY_M


def _every(points: Sequence[RoutePoint]) -> list[tuple[float, float]]:
    """A place every `RETRACE_EVERY_M` along a line, from its first point."""
    import numpy as np

    along = [0.0]
    for p, q in zip(points[:-1], points[1:], strict=True):
        along.append(along[-1] + haversine_m(p.lat, p.lon, q.lat, q.lon))
    at = np.arange(0.0, along[-1] + 1e-6, RETRACE_EVERY_M)
    lat = np.interp(at, along, [p.lat for p in points])
    lon = np.interp(at, along, [p.lon for p in points])
    return list(zip(lat.tolist(), lon.tolist(), strict=True))


def carrier(plan: Plan, ctx: ScorerContext | None = None) -> Scratchpad:
    """A scratchpad to redraw a stored plan through, carrying the vector its line was drawn with.

    `Plan` stores no `RoutingPolicy` - only the scratchpad does - so a redraw from a stored
    plan has to rebuild the costing model, and `manifest.drawn_with` is the record of what it
    was (ADR 0051). It is rebuilt the way `cli/plan.py` and `api/app.py` built it, from the
    params and the plan's own profile, and not from the runner's profile as it stands today:
    that may have a different fit saved since, and the line this one replaces was drawn
    before it.

    Until M25 the CLI built `Scratchpad(plan_id, request, route)` with the default policy, so
    a plan drawn with the runner's fit was redrawn neutral while the comment beside it said
    "the policy is the plan's own". A plan with no record - repair mode, or one stored before
    M24 - has no vector to carry, and is drawn with what its profile states and nothing else;
    `drawn_again` says so.

    The avoid areas are the request's, and an area resolved from a name was never stored on
    the plan to be carried. So the names are looked up again in `ctx`: a caller with a plan
    that names any and no context gets a policy whose notes say they are not honoured, where it
    used to get a line drawn down the street the runner had asked to stay off.
    """
    from longrun.core.plan.avoided import policy_for, with_places
    from longrun.core.plan.scratchpad import Scratchpad
    from longrun.core.routing.custom_model import costing, drawn_with

    drawn = plan.manifest.drawn_with or drawn_with(None)
    policy = policy_for(plan.request, costing(drawn, plan.profile), ctx, plan.route)
    request, policy = with_places(plan.request, policy)
    return Scratchpad(
        plan_id=plan.id,
        request=request,
        route=plan.route,
        profile=plan.profile,
        policy=policy,
    )


def told_of(plan: Plan, lookups: Sequence[CoverageEntry]) -> Plan:
    """`plan` with the places looked up to change it among those it says it looked up, for the
    re-score to carry on."""
    from longrun.core.data.geocode import with_lookups

    return plan.model_copy(update={"coverage": with_lookups(plan.coverage, lookups)})


def avoid_areas(pad: Scratchpad) -> list[dict[str, Any]]:
    """The areas a line drawn now must stay out of: the policy's and the request's, once each."""
    import json

    areas: list[dict[str, Any]] = []
    seen: set[str] = set()
    for area in [*pad.policy.avoid_polygons, *pad.request.avoid_polygons]:
        key = json.dumps(area, sort_keys=True)
        if key not in seen:
            seen.add(key)
            areas.append(area)
    return areas


def redraw(
    pad: Scratchpad,
    router: Router,
    *,
    custom_model: CostingModel | None = None,
    ctx: ScorerContext | None = None,
) -> Route:
    """The request's current waypoints, drawn again. Scope 10.3's add-a-via and avoid-polygon.

    The waypoint list is built as `agent.loop` builds it - the start, the vias in order, the
    end, with the points it chose for the length threaded in along the line - because a redraw
    that used a different list would produce a line the loop would not reproduce on its next
    round. A locked stretch adds pins to it (`redraw_waypoints`): the loop never reroutes a
    lock either, so the two still agree about what the plan is.

    **The stored costing model, and the union of the stored and current avoid areas.** Those
    two halves of `RoutingPolicy` are treated differently on purpose. The costing model is
    what "frozen and resolved once" protects (`core/models/routing.py`): it is persisted
    precisely so another process cannot compute a different one, and a redraw is exactly
    that other process, so it uses the stored one rather than rebuilding it from a
    profile that may have moved. The avoid areas are the thing the runner has just changed -
    `request.avoid_polygons` is where a drawn polygon lands - and a redraw that ignored them
    would honour the gesture by doing nothing.

    That is not a patch to the policy, and the distinction is the one M12's own note draws:
    a policy applies to *a line*, and this draws a whole new line under one set of areas
    rather than leaving half of it drawn without them. Deduplicated on the serialised area
    so that a polygon already resolved into the policy is not sent twice.

    **A street named is stayed off as the first line stayed off it** (`draw_staying_off`):
    opened where it shuts in a point of the run, and looked up in `ctx` along a line that went
    further. `pad.policy` is left as the line was drawn, with what the plan has to say of it.
    """
    from longrun.core.plan.avoided import draw_staying_off, price_avoiding

    request = pad.request
    through: list[LatLon] = list(request.via)
    for point in request.shape_via:
        # What keeps a 30 km loop 30 km long when it is drawn again (ADR 0068).
        through, _ = insert_via(through, point, pad.route)
    areas = avoid_areas(pad)

    if custom_model is not None:
        pad.policy = pad.policy.model_copy(update={"custom_model": dict(custom_model)})
    pad.policy = pad.policy.model_copy(update={"avoid_polygons": areas})

    def points(via: list[LatLon]) -> list[LatLon]:
        return redraw_waypoints(request.model_copy(update={"via": via}), pad.route)

    def draw(via: list[LatLon], under: list[dict[str, Any]] | None) -> Route:
        return router.route(points(via), avoid_polygons=under, custom_model=pad.policy.costing())

    def shaped(under: list[dict[str, Any]] | None) -> Route:
        try:
            return draw(through, under)
        except NoRouteError:
            if not request.shape_via:
                raise
            # A shaping point is the planner's own, so one the runner has just closed off gives
            # way. Their points never do.
            return draw(list(request.via), under)

    free = draw_staying_off(pad, shaped, ctx)
    drawn = _hold_locks(free, pad.route, request, areas)
    if said := _points_left(free, drawn, request):
        pad.policy = pad.policy.model_copy(update={"gave_way": [*pad.policy.gave_way, *said]})
    price_avoiding(pad, router, drawn, points(list(request.via)))
    return drawn.model_copy(
        update={"id": pad.route.id if pad.route else drawn.id, "source": "edited"}
    )


__all__ = [
    "LOCK_PIN_M",
    "OWN_LINE",
    "NotAnEdit",
    "avoid_areas",
    "carrier",
    "distance_along",
    "freed_note",
    "has_ends",
    "how_to_pass",
    "how_to_repair",
    "how_to_stay_out",
    "insert_via",
    "keep_locks",
    "lock_range",
    "locks_after_splice",
    "on_line",
    "point_said",
    "redraw",
    "rejoin",
    "redraw_waypoints",
    "relocate_locks",
    "scored_at",
    "splice",
    "unlock_range",
    "via_marks",
    "with_chosen",
    "with_points_at",
]
