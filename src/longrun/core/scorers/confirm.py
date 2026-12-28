"""Whether a line somebody supplied is really on the way it was snapped to (scope 6.1, 7.6).

A runner's own GPX is put on the map by nearest way (`core.geo.matching`), and a watch is a
few metres out. That is near enough to read a surface from and not to say somebody trespassed:
at 4 m of noise a legal run through a city is snapped, a point or two at a time, to the private
drive or the motorway beside it, and each of those was a hard flag that failed the plan and sent
the loop to move the runner's line. So a prohibited stretch of such a line is asked of the
router's map match first.

`segment_hostility` asks the same of a stretch past the runner's traffic floor: the avenue beside
a quiet street is as easy to be snapped to, and its flag moves the line as far.

**Where the router puts it settles nothing.** Its foot graph has no prohibited way in it, so it
puts a real trespass elsewhere too: 96 private roads, motorways and `foot=no` ways, run exactly,
came back as 96 other lines. And it has every avenue in it, so it may put a run on the side street
there. What tells the two apart is whether *another* way fits as well. Where the runner was on
the street beside, the rest of the router's line is as near to the track as the flagged way is.
Where they were on the flagged way, everything else is further off than the track's own wander,
and the flag stands.

A line a router drew names its ways itself and is never asked about.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from math import sqrt
from statistics import median
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely

from longrun.core.data.cache import CacheMiss
from longrun.core.data.frames import tagged_rows
from longrun.core.geo.matching import assign_way_ids
from longrun.core.geo.projections import local_crs, transformer_to
from longrun.core.geo.segments import corridor
from longrun.core.models.geometry import Route, Segment

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext

#: How much worse than the flagged way every other has to fit before the runner was on the
#: flagged one: this many times the line's usual distance from the nearest way, which is what
#: its noise is. A line with none is on the way it lies on, and half a metre says so: at two, a
#: run through a bus tunnel was the footways over it, which wind to within two metres of it.
WANDERS = 4.0
LEAST_M = 0.5

#: A watch that is out one way is out the other within about this far, so a stretch this long
#: says twice what a moment does, and the margin comes down as the root of that.
SETTLES_M = 50.0

#: Stretches of one way this near each other are one run along it, judged as one: between them
#: the same noise put the line on the path beside.
SAME_RUN_M = 100.0

#: Confidence in a stretch that may be on the way it was snapped to or on the one beside it.
UNVERIFIED_CONFIDENCE = 0.3

#: Line either side of a stretch that is matched with it. The matcher reads a stretch from
#: where the runner came from and went to.
AROUND_M = 300.0

NO_ROUTER = "no router was there to say which way this line is on"
NO_MATCH = "the router could not match this line"


@dataclass(frozen=True)
class Stretch:
    """Consecutive segments on ways of one kind, and whether the line is really on them."""

    segments: tuple[Segment, ...]
    #: False only when another way fits as well. True where it does not, where a router
    #: drew the line, and where nobody could be asked, which `unasked` then says.
    on_it: bool = True
    unasked: str | None = None

    @property
    def from_m(self) -> float:
        return self.segments[0].cum_start_m

    @property
    def to_m(self) -> float:
        return self.segments[-1].cum_end_m


def confirmed(route: Route, found: Sequence[Segment], ctx: ScorerContext) -> list[Stretch]:
    """The stretches `found` makes up, in order, each with whether the line is on it."""
    stretches = _together(found)
    doubted = [n for n, each in enumerate(stretches) if not _drawn(route, each)]
    if ctx.drawn or not doubted:
        return stretches
    if ctx.matcher is None:
        return [
            replace(each, unasked=NO_ROUTER) if n in doubted else each
            for n, each in enumerate(stretches)
        ]
    ground = _Ground(route, ctx)
    for window in _windows([stretches[n] for n in doubted], route.length_m):
        inside = [n for n in doubted if window[0] <= stretches[n].from_m <= window[1]]
        answer = _matched(ground.between(*window), ctx)
        for n in inside:
            each = stretches[n]
            stretches[n] = (
                replace(each, unasked=answer)
                if isinstance(answer, str)
                else replace(each, on_it=ground.is_on(each, *answer))
            )
    return stretches


def _together(found: Sequence[Segment]) -> list[Stretch]:
    runs: list[list[Segment]] = []
    for segment in found:
        if runs and _same_run(runs[-1], segment):
            runs[-1].append(segment)
        else:
            runs.append([segment])
    return [Stretch(tuple(run)) for run in runs]


def _same_run(run: list[Segment], segment: Segment) -> bool:
    gap = segment.cum_start_m - run[-1].cum_end_m
    return gap <= 0 or (gap <= SAME_RUN_M and segment.way_id in {each.way_id for each in run})


def _drawn(route: Route, stretch: Stretch) -> bool:
    return all(
        route.points[index].way_id is not None
        for segment in stretch.segments
        for index in range(segment.start_idx, segment.end_idx)
    )


def _windows(stretches: Sequence[Stretch], length_m: float) -> list[tuple[float, float]]:
    """The parts of the line to have matched: each stretch and its approaches, joined where
    they meet, so that a line that is doubtful all along is asked about once."""
    out: list[tuple[float, float]] = []
    for each in stretches:
        start, end = max(0.0, each.from_m - AROUND_M), min(length_m, each.to_m + AROUND_M)
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def _matched(line: Route, ctx: ScorerContext) -> tuple[Route, list[int | None]] | str:
    """The router's line and the way each of its points leaves on, or why there is none."""
    try:
        matched, ids = ctx.matcher.map_match(line)
    except CacheMiss:
        return "offline, and no match is recorded for this line"
    except Exception:  # noqa: BLE001 - the flag stands without it, and says that it does
        return NO_MATCH
    if len(matched.points) < 2 or len(ids) != len(matched.points) or not any(ids):
        return NO_MATCH
    return matched, list(ids)


class _Ground:
    """The line and the ways about it, in metres."""

    def __init__(self, route: Route, ctx: ScorerContext) -> None:
        self._route = route
        self._to_local = transformer_to(local_crs(route))
        self._here = self._metres(route)
        ways = ctx.layers.ways_in_corridor(corridor(route))
        self._ways: dict[int, Any] = {}
        for tags, geometry in tagged_rows(ways):
            if tags.get("way_id") is not None:
                self._ways[int(tags["way_id"])] = geometry
        away = [d for d in assign_way_ids(route, ways).distances_m if d != float("inf")]
        self._wander_m = median(away) if away else 0.0

    def between(self, start_m: float, end_m: float) -> Route:
        points = self._route.points
        first = max((n for n, p in enumerate(points) if p.cum_dist_m <= start_m), default=0)
        last = next((n for n, p in enumerate(points) if p.cum_dist_m >= end_m), len(points) - 1)
        base = points[first].cum_dist_m
        part = [
            p.model_copy(update={"cum_dist_m": p.cum_dist_m - base})
            for p in points[first : last + 1]
        ]
        return self._route.model_copy(update={"points": part})

    def is_on(self, stretch: Stretch, matched: Route, ids: list[int | None]) -> bool:
        """Whether nothing else the router's line is on fits this stretch as well."""
        ways = {int(s.way_id) for s in stretch.segments if s.way_id is not None}
        lines = [self._local(self._ways[way]) for way in ways if way in self._ways]
        at = self._metres(matched)
        others = [
            at[n : n + 2] for n, way in enumerate(ids[:-1]) if way is not None and way not in ways
        ]
        if not lines or not others:
            return True
        # At the line's own points: between two that are far apart it cuts corners.
        first, last = stretch.segments[0].start_idx, stretch.segments[-1].end_idx
        run = shapely.points(self._here[first : last + 1])
        off_way = shapely.distance(run, shapely.union_all(lines)).mean()
        off_others = shapely.distance(run, shapely.multilinestrings(others)).mean()
        margin = self._wander_m * WANDERS / sqrt(1.0 + (stretch.to_m - stretch.from_m) / SETTLES_M)
        return bool(off_others - off_way > max(LEAST_M, margin))

    def _metres(self, line: Route) -> Any:
        xs, ys = self._to_local.transform(
            [p.lon for p in line.points], [p.lat for p in line.points]
        )
        return np.column_stack([xs, ys])

    def _local(self, geometry: Any) -> Any:
        return shapely.transform(
            geometry, lambda at: np.column_stack(self._to_local.transform(at[:, 0], at[:, 1]))
        )


__all__ = ["Stretch", "confirmed"]
