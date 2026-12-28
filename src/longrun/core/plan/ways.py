"""Which OSM way each part of a stored plan's line is on, when the plan is scored again.

A drawn plan is matched to the graph by the router that drew it, and every way-tag reading -
traffic stress, surface, lighting, legality - is looked up by the ids that match gave. Until
M34 a refresh and an edit did not know them: they were re-derived by snapping to a ways layer,
which on a machine that has none is no tags at all, and on one that has is a different answer.
A refresh for the same morning changed what the plan said about its streets.

* **The line did not move**: the plan's own segments, ids included. Nothing is asked.
* **It did**: the router is asked again, and its answer is laid back on the line *as it was
  given*. A first pass takes the matcher's geometry instead, which an edit may not: a runner
  drew this one, and their locks, heights and distances are measured along it. The ground that
  did not move keeps the ids it had. A match of the whole line put 80 m of a Portland street on
  the way beside it, a mile from the edit, and its two flags were "not checked again". A match
  may also skip a way the line is on, a service road or a path, and then the distance to the
  match is no distance to a way: such a point is measured from the ways themselves (ADR 0123).
* **It did and the router cannot say**: the ground that did not move keeps its ids and the
  rest has none, and the coverage entry says so. A ways layer, where there is one, is better
  than that and is left to answer.

A plan the router never matched - a repaired one - is snapped afresh by `score_once`, as it
was the first time, with one exception. While its line has not moved and some of its results
are being carried, it keeps the segments those were measured on: snapping to another layer, or
to none, cuts the line elsewhere, and every carried measurement whose piece went is lost.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import TYPE_CHECKING

from longrun.core.data.cache import CacheMiss
from longrun.core.data.file_store import LayerNotFound
from longrun.core.geo.follow import Mark, Track
from longrun.core.geo.matching import DEFAULT_TOLERANCE_M, assign_way_ids
from longrun.core.geo.segments import corridor, segment_route
from longrun.core.models.coverage import CoverageEntry
from longrun.core.plan.pipeline import (
    ROUTER_MATCHED,
    matched_way_ids,
    router_coverage,
    walkable_distances,
)
from longrun.core.verify.checks import MAX_SNAP_DISTANCE_M

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route, Segment
    from longrun.core.models.plan import Plan

#: How far along from where it is expected a point is still looked for. `cues` uses the same
#: figure for the same question.
_REACH_M = 250.0

#: How near two drawings of one street are when it is the same ground and not the next one.
_SAME_GROUND_M = 2.0

#: How near a line is to the graph's own when it was drawn on it: two roundings of one point.
_SAME_LINE_M = 0.5


@dataclass(frozen=True)
class RouteWays:
    """A line cut into segments with their way ids, and how that is known."""

    segments: list[Segment]
    #: Metres from each point to the way it is on, for scope 7.9's check 2.
    snapped_m: list[float] | None
    coverage: CoverageEntry
    #: The way each point's next step was drawn along, where the router's match is that very line.
    drawn: list[int | None] | None = None


def ways_for(
    stored: Plan, line: Route, ctx: ScorerContext, router: object | None, *, carrying: bool = True
) -> RouteWays | None:
    """The ways under `line`, a re-scored `stored`'s, or `None` to have it snapped afresh.

    `carrying` is whether any stored result is carried, and so has segments to stay on. With no
    layer to snap to there is no better cut to be had, and the stored one is kept regardless.
    """
    unmoved = line.points == stored.route.points
    entry = next((e for e in stored.coverage.entries if _by_router(e)), None)
    if entry is None:
        entry = next((e for e in stored.coverage.entries if e.source == "way_matching"), None)
        if not (unmoved and entry and (carrying or not _has_ways_layer(line, ctx))):
            return None
        return RouteWays(stored.segments, _distances(line, ctx), entry)
    if unmoved:
        # A point that failed check 2 has not come any nearer to a way since. With no layer to
        # measure it from, the check has no answer and the failure stands (`still_failing`).
        off = _failed_points(stored)
        away = _distances(line, ctx) if off else []
        if away is None:
            return RouteWays(stored.segments, None, entry)
        near = [away[i] if (p.lat, p.lon) in off else 0.0 for i, p in enumerate(line.points)]
        return RouteWays(stored.segments, near, entry)

    why = "no router was given"
    if router is not None:
        try:
            answer = matched_way_ids(line, router)
        except CacheMiss:
            # Loud everywhere else because the fallback there is silent; here it is what the
            # coverage entry goes on to say.
            answer, why = None, "offline, and no match is recorded for it"
        else:
            why = "the router did not match it"
        if answer is not None:
            matched, ids = answer
            held = _held_ids(stored, line)
            found, away = _laid(line, matched, ids, tolerance_m=DEFAULT_TOLERANCE_M)
            _look_again(line, found, away, held, _failed_points(stored), ctx)
            on_it = _kept_to(line, matched, ids, _SAME_LINE_M)
            return replace(_cut(line, found, away), drawn=on_it)

    if _has_ways_layer(line, ctx):
        return None
    found, away = _laid(line, stored.route, _point_ids(stored), tolerance_m=_SAME_GROUND_M)
    kept = _cut(line, found, away, unmatched=why)
    return kept if any(s.way_id is not None for s in kept.segments) else None


def _by_router(entry: CoverageEntry) -> bool:
    return (
        entry.source == "way_matching" and entry.checked and ROUTER_MATCHED in (entry.reason or "")
    )


def _laid(
    line: Route,
    onto: Route,
    ids: Sequence[int | None],
    *,
    tolerance_m: float,
) -> tuple[list[int | None], list[float]]:
    """The ids of `onto`'s points, at the points of `line` that run along it, and how far off."""
    marks = Track(onto).follow(line.points, 0.0, tolerance_m, _REACH_M)
    cum = [p.cum_dist_m for p in onto.points]

    def under(mark: Mark) -> int | None:
        # An id belongs to the edge that leaves its point. Half a metre, so that a point on a
        # junction is on the street it is about to take.
        return None if mark.at_m is None else ids[bisect_right(cum, mark.at_m + 0.5) - 1]

    return [under(mark) for mark in marks], [mark.gap_m for mark in marks]


def _cut(
    line: Route,
    found: list[int | None],
    away: list[float],
    *,
    unmatched: str | None = None,
) -> RouteWays:
    segments = segment_route(line, way_ids=found)
    return RouteWays(segments, away, router_coverage(found, unmatched=unmatched))


def _failed_points(stored: Plan) -> set[tuple[float, float]]:
    """The places a stored plan failed check 2 at."""
    results = () if stored.verify is None else stored.verify.results
    points = stored.route.points
    return {
        (points[i].lat, points[i].lon)
        for check in results
        if check.name == "on_network" and check.status == "failed"
        for i in check.points
        if i < len(points)
    }


def _look_again(
    line: Route,
    found: list[int | None],
    away: list[float],
    held: Sequence[int | None],
    failed: set[tuple[float, float]],
    ctx: ScorerContext,
) -> None:
    """Correct what a match says of the points it does not go by, in place.

    Ground that did not move is on the way it was `held` on, and passes check 2 where it passed.
    Any other point further from the match than check 2 allows is measured from the ways, where
    there is a layer of them, and takes the way it is on.
    """
    unasked = []
    for index, (point, way_id) in enumerate(zip(line.points, held, strict=True)):
        if way_id is not None:
            found[index] = way_id
        if away[index] > MAX_SNAP_DISTANCE_M:
            if way_id is not None and (point.lat, point.lon) not in failed:
                away[index] = 0.0
            else:
                unasked.append(index)
    if not unasked:
        return
    try:
        nearest = assign_way_ids(line, ctx.layers.ways_in_corridor(corridor(line)))
    except (LayerNotFound, FileNotFoundError):
        return
    walkable = walkable_distances(line, ctx, nearest)
    for index in unasked:
        if held[index] is None and nearest.distances_m[index] < away[index]:
            found[index] = nearest.way_ids[index]
        away[index] = min(away[index], walkable[index])


def _held_ids(stored: Plan, line: Route) -> list[int | None]:
    """The stored id at each point of `line` whose next step is one the stored line took too."""
    return _kept_to(line, stored.route, _point_ids(stored), _SAME_GROUND_M)


def _kept_to(
    line: Route, onto: Route, ids: Sequence[int | None], tolerance_m: float
) -> list[int | None]:
    """The id of `onto` at each point of `line` whose next step is one `onto` takes too."""
    points = line.points
    cum = [p.cum_dist_m for p in onto.points]
    marks = Track(onto).follow(points, 0.0, tolerance_m, _REACH_M)
    out: list[int | None] = [None] * len(points)
    for index, (here, there) in enumerate(pairwise(marks)):
        if here.at_m is None or there.at_m is None:
            continue
        step = points[index + 1].cum_dist_m - points[index].cum_dist_m
        if abs(there.at_m - here.at_m - step) <= _SAME_GROUND_M:
            out[index] = ids[bisect_right(cum, here.at_m + 0.5) - 1]
    return out


def on_its_ways(stored: Plan, line: Route, ways: RouteWays | None) -> Route:
    """An edited line, knowing again the ways it was drawn on wherever a router drew it.

    A line put together from a file and a list of points knows none, and was read as one nobody
    drew on the map: choosing another way at km 49 of a run made the freeway it passes under at
    km 18 one to walk across, a hard flag on ground that had not moved (results/175). What did
    not move is on the ways `stored` was drawn on. The rest is where the router's match of it is
    that same line, which a way the router offered is and one drawn by hand is not.
    """
    drawn = [point.way_id for point in stored.route.points]
    if not any(way_id is not None for way_id in drawn):
        return line
    held = _kept_to(line, stored.route, drawn, _SAME_GROUND_M)
    matched = ways.drawn if ways is not None and ways.drawn is not None else held
    ids = [
        next((each for each in (point.way_id, *known) if each is not None), None)
        for point, *known in zip(line.points, held, matched, strict=True)
    ]
    ids[-1] = ids[-2] if ids[-1] is None else ids[-1]
    return _with_ids(line, ids)


def with_way_ids(stored: Plan) -> Plan:
    """A plan read from a file, with the way ids its line's points were drawn with.

    They are left out of the file, and a line without them is one "nobody drew on the map":
    its crossings were judged by tags alone, and a refresh of an unchanged plan found railways
    the plan itself had known it passes over. Only what was drawn gets them back: the whole of a
    line, which a plan stored before `drawn_on_ways` says by where its line came from, or the
    parts of it that `drawn_parts` names.
    """
    drawn = stored.drawn_on_ways
    if drawn is None:
        drawn = stored.route.source == "generated" and any(
            _by_router(entry) for entry in stored.coverage.entries
        )
    ids = _point_ids(stored)
    if not drawn:
        parts = {i for first, last in stored.drawn_parts for i in range(first, last + 1)}
        if not parts:
            return stored
        ids = [way_id if index in parts else None for index, way_id in enumerate(ids)]
    elif None in ids:
        return stored
    return stored.model_copy(update={"route": _with_ids(stored.route, ids)})


def _with_ids(route: Route, ids: Sequence[int | None]) -> Route:
    points = [
        point.model_copy(update={"way_id": way_id})
        for point, way_id in zip(route.points, ids, strict=True)
    ]
    return route.model_copy(update={"points": points})


def _point_ids(plan: Plan) -> list[int | None]:
    """The way id at each point of a stored line, read back from its segments."""
    ids: list[int | None] = [None] * len(plan.route.points)
    for segment in plan.segments:
        for index in range(segment.start_idx, segment.end_idx + 1):
            ids[index] = segment.way_id
    return ids


def _distances(line: Route, ctx: ScorerContext) -> list[float] | None:
    """How far each point is from a way, for a line nobody matched; `None` with no layer."""
    try:
        ways = ctx.layers.ways_in_corridor(corridor(line))
    except (LayerNotFound, FileNotFoundError):
        return None
    return walkable_distances(line, ctx, assign_way_ids(line, ways))


def _has_ways_layer(line: Route, ctx: ScorerContext) -> bool:
    try:
        ctx.layers.ways_in_corridor(corridor(line))
    except (LayerNotFound, FileNotFoundError):
        return False
    return True


__all__ = ["RouteWays", "on_its_ways", "ways_for", "with_way_ids"]
