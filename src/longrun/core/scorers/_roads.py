"""Where a route gets from one side of a road to the other.

The question `crossings` has to ask of every road, the one being run along among them. Asked of
a way's id it was answered wrongly: a route with one point snapped to a primary, or a kilometre
of it along the pavement, was taken to be on that primary everywhere, and its crossing of it
elsewhere was not reported (check 8 passed over it).

So it is asked of the ground. **A route has crossed a road when it was on one side and is next
on the other**, whatever it did between: a cross-street does it in one step, and a route that
turns on to a road from the left, follows it for a mile and turns off to the right has done it
once. One that turns off to the side it came from has not.

* **On the road is neither side.** A line drawn down the middle of a road does not say which
  pavement the runner is on. Nor does one that starts there, so nothing is crossed by leaving
  a road the route began on. A line kept to one side of the middle does say, and so does one
  that begins or ends out at the kerb: from there, over the road at once is a crossing of it.
* **A road is its ways end to end.** It changes id at a bridge, a speed limit or a junction, and
  each piece alone has nothing to say about a route that came on at one and went off at another.
* **Beyond the end of a road there is no side of it.** But passing its end is crossing its mouth.
* **The two carriageways of one road are two roads**, each crossed or not. Where they become one,
  or a slip road comes on, there is one road to cross.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from longrun.core.geo.unmoved import Span
from longrun.core.scorers._common import PLACE_M, RouteFrame

#: How far from its centre line a road the route is following can still be under it: half of a
#: wide one, with the drift of a recorded line.
ROAD_M = 12.0

#: How far off the middle of the road it is on a line is at the kerb and not only drifting, and
#: how long it keeps there before that is the side it is on.
_KERB_M = 6.0
_KEPT_TO_M = 20.0

#: How near a road any other line has to be to be on it. Its own crossing is where it touches.
TOUCH_M = PLACE_M

#: Two drawings of one line, in degrees and by different routes, are this near and not nearer.
_TOUCHING_M = 0.1

#: How far out from a road the two sides of it are read.
_NEAR_M = 30.0

#: How finely the route is walked beside a road.
_STEP_M = 2.0

#: How far along a road a route goes before it is following it and not crossing it aslant.
_ALONG_M = 30.0

#: The widest bend, in degrees, at which one of several ways meeting at a junction is taken to
#: be another carrying on. Two that meet alone are one road round any corner.
_BEND_DEG = 60.0

#: How far round a road turns, from this far before a place to as far after it, when it doubles
#: back there and what comes after is another road beside it. A road's two carriageways are often
#: one line, joined where the median ends, and crossing both is not being back where one was.
_BACK_DEG = 120.0
_BACK_M = 40.0

#: How much a shared name is worth against that bend.
_SAME_NAME_DEG = 40.0


#: An edge of the route that is matched to no way. No way has it for an id.
_UNKNOWN = np.iinfo(np.int64).min


@dataclass(frozen=True)
class Way:
    """One piece of a road: its shape in metres, and what the caller knows it by."""

    line: Any
    way_id: int | None = None
    name: str | None = None


@dataclass(frozen=True)
class Meeting:
    """One place where a route crosses a road, or the mouth of one, each time it does."""

    #: Where, in metres along the route and in its own metric frame.
    cum_m: float
    x: float
    y: float
    #: The stretch each time that it could be crossed in: that one place, or where the route
    #: follows the road, all of it from coming on to going off.
    within_m: tuple[Span, ...]
    #: Whether the route is on the road there, and not only over it.
    own: bool
    #: The ways the route is matched to at either side of the road.
    beside: tuple[int, ...]
    #: Which ways of the road are there, by their place in the list asked about.
    ways: tuple[int, ...]
    #: Every way of the road, from one end of it to the other.
    road: tuple[int, ...] = ()


@dataclass(frozen=True)
class _Walk:
    """The route at each of its points and every couple of metres between them."""

    xy: Any
    points: Any
    cum: Any
    way: Any


def meetings(frame: RouteFrame, ways: Sequence[Way], on_way: Sequence[int | None]) -> list[Meeting]:
    """Every crossing of the roads that `ways` make up, in order along the route.

    `on_way` is the id of the way each edge of the route is matched to, where it is to any.
    """
    import shapely

    if not ways:
        return []
    walk = _walk(frame, on_way)
    tree = shapely.STRtree(np.array([way.line for way in ways]))
    asked, found = tree.query(walk.points, predicate="dwithin", distance=_NEAR_M)
    beside: dict[int, list[Any]] = {}
    for way in np.unique(found):
        beside[int(way)] = asked[found == way]
    through: list[Meeting] = []
    ending: list[Meeting] = []
    for held, line in _roads(ways, sorted(beside)):
        near = np.unique(np.concatenate([beside[way] for way in held]))
        for each in _Road(line, held, ways).met(walk, near):
            (ending if _is_its_end(line, each) else through).append(each)
    return sorted(_with_what_ends_there(through, ending), key=lambda each: each.cum_m)


def _is_its_end(line: Any, met: Meeting) -> bool:
    ends = () if line.is_closed else (line.coords[0], line.coords[-1])
    return any(math.hypot(met.x - x, met.y - y) <= TOUCH_M for x, y in ends)


def _with_what_ends_there(through: list[Meeting], ending: list[Meeting]) -> list[Meeting]:
    """One meeting where a road is crossed at the very place another comes to its end on it.

    A second carriageway begins there, or a slip road comes on, and the route that crosses the
    one has not a second road to cross. The ways of both are kept, so it is as bad as the worse.
    Two roads that both go on through the place are both crossed.
    """
    out = list(through)
    for each in ending:
        for i, had in enumerate(out):
            if math.hypot(had.x - each.x, had.y - each.y) <= TOUCH_M and all(
                any(low - TOUCH_M <= start and end <= high + TOUCH_M for low, high in had.within_m)
                for start, end in each.within_m
            ):
                ways = tuple(dict.fromkeys(had.ways + each.ways))
                road = tuple(dict.fromkeys(had.road + each.road))
                out[i] = replace(had, own=had.own or each.own, ways=ways, road=road)
                break
        else:
            out.append(each)
    return out


def _walk(frame: RouteFrame, on_way: Sequence[int | None]) -> _Walk:
    import shapely

    size = np.linalg.norm(np.diff(frame.xy, axis=0), axis=1)
    cuts = np.maximum(np.ceil(size / _STEP_M).astype(int), 1)
    edge = np.repeat(np.arange(len(size)), cuts)
    part = (np.arange(len(edge)) - np.repeat(np.cumsum(cuts) - cuts, cuts)) / cuts[edge]
    cum = np.asarray(frame.cum)
    xy = frame.xy[edge] + np.diff(frame.xy, axis=0)[edge] * part[:, None]
    ids = np.array([_UNKNOWN if way is None else way for way in on_way], dtype=np.int64)
    return _Walk(
        xy=np.vstack([xy, frame.xy[-1:]]),
        points=shapely.points(np.vstack([xy, frame.xy[-1:]])),
        cum=np.append(cum[edge] + np.diff(cum)[edge] * part, cum[-1]),
        way=np.append(ids[edge], ids[-1:]),
    )


# --- ways into roads -------------------------------------------------------------------------


def _roads(ways: Sequence[Way], near: Sequence[int]) -> Iterator[tuple[list[int], Any]]:
    """The ways of `near` joined end to end: which ones, and the line they make."""
    ends: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for way in near:
        coords = ways[way].line.coords
        for end in (0, -1):
            x, y = coords[end][:2]
            ends.setdefault((round(x * 10), round(y * 10)), []).append((way, end))
    joins: dict[tuple[int, int], tuple[int, int]] = {}
    for meeting in ends.values():
        for one, other in _paired(ways, meeting):
            joins[one], joins[other] = other, one

    left = dict.fromkeys(near)
    while left:
        # Back to where this road begins, and then along it to where it ends.
        first = way, end = next(iter(left)), 0
        while (before := joins.get((way, end))) is not None:
            way, end = before[0], -1 - before[1]
            if (way, end) == first:
                break
        held: list[int] = []  # one for each edge of the path
        path: list[Any] = []
        while way in left:
            del left[way]
            piece = [c[:2] for c in ways[way].line.coords]
            held += [way] * (len(piece) - 1)
            path += (piece if end == 0 else piece[::-1])[1 if path else 0 :]
            after = joins.get((way, -1 - end))
            if after is None:
                break
            way, end = after
        yield from _where_it_doubles_back(held, path)


def _where_it_doubles_back(held: list[int], path: list[Any]) -> Iterator[tuple[list[int], Any]]:
    """A road cut in two at each place it turns round and comes back beside itself."""
    import shapely

    line = shapely.LineString(path)
    at = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=1))])
    inside = np.flatnonzero((at > 0) & (at < line.length))
    here = np.asarray(path)[inside]
    back = shapely.get_coordinates(line.interpolate(np.maximum(at[inside] - _BACK_M, 0.0)))
    on = shapely.get_coordinates(line.interpolate(np.minimum(at[inside] + _BACK_M, line.length)))
    came, goes = here - back, on - here
    size = np.maximum(np.linalg.norm(came, axis=1) * np.linalg.norm(goes, axis=1), 1e-9)
    turned = (came * goes).sum(axis=1) / size <= math.cos(math.radians(_BACK_DEG))
    cuts = [0, *inside[turned].tolist(), len(path) - 1]
    for start, end in itertools.pairwise(cuts):
        yield list(dict.fromkeys(held[start:end])), shapely.LineString(path[start : end + 1])


def _paired(
    ways: Sequence[Way], ends: list[tuple[int, int]]
) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """Which ends meeting at one place are one road going on through it."""
    widest = 180.0 if len(ends) == 2 else _BEND_DEG
    out_of = {end: _heading(ways[end[0]].line, end[1]) for end in ends}
    fits = []
    for i, one in enumerate(ends):
        for other in ends[i + 1 :]:
            (ax, ay), (bx, by) = out_of[one], out_of[other]
            bend = 180.0 - math.degrees(math.acos(max(-1.0, min(1.0, ax * bx + ay * by))))
            if bend > widest or one[0] == other[0]:
                continue
            name = ways[one[0]].name
            same = name is not None and name == ways[other[0]].name
            fits.append((bend - (_SAME_NAME_DEG if same else 0.0), one, other))
    out, taken = [], set()
    for _, one, other in sorted(fits):
        if one not in taken and other not in taken:
            taken |= {one, other}
            out.append((one, other))
    return out


def _heading(line: Any, end: int) -> tuple[float, float]:
    """The way a line sets off from one of its ends, over its first ten metres."""
    here = line.coords[end]
    there = line.interpolate(10.0 if end == 0 else -10.0)
    x, y = there.x - here[0], there.y - here[1]
    size = math.hypot(x, y) or 1.0
    return x / size, y / size


def _by_place(met: list[Meeting]) -> list[Meeting]:
    """One meeting for each place, however many times the route goes by it."""
    out: list[Meeting] = []
    for each in sorted(met, key=lambda one: one.cum_m):
        for i, had in enumerate(out):
            if math.hypot(had.x - each.x, had.y - each.y) <= PLACE_M:
                own, both = had.own or each.own, had.within_m + each.within_m
                out[i] = replace(had, within_m=both, own=own)
                break
        else:
            out.append(each)
    return out


# --- one road --------------------------------------------------------------------------------

_ON, _BEYOND = 0, 9


def _at_the_kerb(walk: _Walk, near: Any, side: Any) -> Any:
    """Where a line on the road keeps to one side of it: for a stretch, or at its own end."""
    out = np.zeros(len(near), dtype=bool)
    changes = np.flatnonzero((np.diff(side) != 0) | (np.diff(near) != 1)) + 1
    for run in np.split(np.arange(len(near)), changes):
        first, last = near[run[0]], near[run[-1]]
        if side[run[0]] != _ON and (
            walk.cum[last] - walk.cum[first] >= _KEPT_TO_M
            or first == 0
            or last == len(walk.cum) - 1
        ):
            out[run] = True
    return out


class _Road:
    def __init__(self, line: Any, held: list[int], ways: Sequence[Way]) -> None:
        self.line, self.held, self.ways = line, held, ways
        self.ids = [way_id for i in held if (way_id := ways[i].way_id) is not None]

    def met(self, walk: _Walk, near: Any) -> list[Meeting]:
        """Every crossing of this road by the part of the route that is near it."""
        import shapely

        away = shapely.distance(walk.points[near], self.line)
        matched = np.isin(walk.way[near], self.ids)
        if away.min() > (ROAD_M if matched.any() else TOUCH_M):
            # Never on it, so neither across it nor past its end. Most of them, in a city.
            return []
        along = shapely.line_locate_point(self.line, walk.points[near])
        side = self._side(walk, near, away, along, matched)

        crossed: list[tuple[int, int]] = []
        last = None
        for i in range(len(near)):
            if side[i] == _BEYOND or (i and near[i] != near[i - 1] + 1):
                last = None
            if side[i] in (_ON, _BEYOND):
                continue
            # From one side to the other by way of the road, and not from beside one end of a
            # hairpin to beside the other.
            if (
                last is not None
                and side[i] != side[last]
                and away[last : i + 1].min() <= (ROAD_M if matched[last : i + 1].any() else TOUCH_M)
            ):
                crossed.append((last, i))
            last = i

        out = [self._meeting(walk, near, away, along, matched, *one) for one in crossed]
        return _by_place(out + self._mouths(walk, near, away, matched, out))

    def _side(self, walk: _Walk, near: Any, away: Any, along: Any, matched: Any) -> Any:
        """Which side of the road each place is on: 1 or -1, `_ON` it, or `_BEYOND` its end."""
        import shapely

        half = 0.5
        length = self.line.length
        back = shapely.get_coordinates(self.line.interpolate(np.maximum(along - half, 0.0)))
        on = shapely.get_coordinates(self.line.interpolate(np.minimum(along + half, length)))
        way = on - back
        way /= np.maximum(np.linalg.norm(way, axis=1), 1e-9)[:, None]
        off = walk.xy[near] - shapely.get_coordinates(self.line.interpolate(along))
        across = way[:, 0] * off[:, 1] - way[:, 1] * off[:, 0]
        ahead = (way * off).sum(axis=1)
        out = np.where(across > 0, 1, -1)
        on = away <= np.where(matched, ROAD_M, TOUCH_M)
        out[on & ~_at_the_kerb(walk, near, np.where(on & (away > _KERB_M), out, _ON))] = _ON
        if not self.line.is_closed:
            past = (along <= 0.01) & (-ahead > np.abs(across))
            past |= (along >= length - 0.01) & (ahead > np.abs(across))
            out[past & (away > TOUCH_M)] = _BEYOND
        return out

    def _meeting(
        self, walk: _Walk, near: Any, away: Any, along: Any, matched: Any, start: int, end: int
    ) -> Meeting:
        import shapely

        between = slice(start, end + 1)
        low, high = int(near[start]), int(near[end])
        steps = shapely.linestrings(np.stack([walk.xy[low:high], walk.xy[low + 1 : high + 1]], 1))
        touching = np.flatnonzero(shapely.dwithin(steps, self.line, _TOUCHING_M))
        if len(touching):
            # Where it goes off to the other side, which is the last it touches.
            step = int(touching[-1])
            x, y = shapely.get_coordinates(shapely.shortest_line(steps[step], self.line))[0]
            cum = float(walk.cum[low + step] + math.dist((x, y), walk.xy[low + step]))
        else:
            nearest = int(near[start + int(away[between].argmin())])
            (x, y), cum = walk.xy[nearest], float(walk.cum[nearest])
        followed = end - start > 1 and bool(np.ptp(along[start + 1 : end]) >= _ALONG_M)
        span = (float(walk.cum[low]), float(walk.cum[high])) if followed else (cum, cum)
        return Meeting(
            cum_m=cum,
            x=float(x),
            y=float(y),
            within_m=(span,),
            own=followed and bool(matched[between].any()),
            beside=tuple(int(way) for way in walk.way[[low, high]] if way != _UNKNOWN),
            ways=self._there(x, y),
            road=tuple(self.held),
        )

    def _mouths(
        self, walk: _Walk, near: Any, away: Any, matched: Any, met: list[Meeting]
    ) -> list[Meeting]:
        """Where the route goes by the very end of the road, and not on to it or off it."""
        import shapely

        if self.line.is_closed:
            return []
        on = np.zeros(len(walk.cum), dtype=bool)
        on[near] = away <= np.where(matched, ROAD_M, TOUCH_M)
        out: list[Meeting] = []
        for x, y in (self.line.coords[0], self.line.coords[-1]):
            gone_by = near[shapely.distance(walk.points[near], shapely.Point(x, y)) <= TOUCH_M]
            for pass_ in np.split(gone_by, np.flatnonzero(np.diff(gone_by) > 1) + 1):
                if not len(pass_):
                    continue
                cum = float(walk.cum[pass_].mean())
                first, last = np.searchsorted(walk.cum, (cum - ROAD_M, cum + ROAD_M))
                ran_on = any(
                    on[i]
                    and abs(walk.cum[i] - cum) > TOUCH_M * 2
                    and self._runs(walk, int(i), x, y)
                    for i in range(first, last)
                )
                if ran_on or any(math.hypot(m.x - x, m.y - y) <= ROAD_M for m in met):
                    continue
                there, road = self._there(x, y), tuple(self.held)
                out.append(Meeting(cum, x, y, ((cum, cum),), False, (), there, road))
        return out

    def _runs(self, walk: _Walk, i: int, x: float, y: float) -> bool:
        """Whether a place on the road is along it from its end, and not only close by."""
        import shapely

        s = shapely.line_locate_point(self.line, walk.points[i])
        gone = min(s, self.line.length - s)
        return bool(gone >= 0.5 * math.hypot(walk.xy[i][0] - x, walk.xy[i][1] - y))

    def _there(self, x: float, y: float) -> tuple[int, ...]:
        """The pieces of the road at a place: two, where one ends and the next begins."""
        from shapely.geometry import Point

        here = Point(x, y)
        far = {i: self.ways[i].line.distance(here) for i in self.held}
        nearest = min(far.values())
        return tuple(i for i, metres in far.items() if metres <= max(nearest, TOUCH_M))
