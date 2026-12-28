"""Drawing a line of about the length somebody asked for (scope 6.1, 8.1 step 3; ADR 0068).

"30 km loop from X" names one point and a length, and a router joins points. So this chooses
points - a ring beside the start for a loop, a bulge on the longest leg for a point-to-point
that should be longer than its shortest line - and lets the router draw through them. Scope
3.1 holds: nothing here is a line, only places to pass, and every metre is the router's.

GraphHopper's own `round_trip` was measured first and not used: six seeds asking for 30 km in
Kansas City came back 22.1-27.7 km, one of them after 39.6 s (ADR 0068). Rings through plain
`route` answer in about 0.1 s, are the same every time, and need nothing of the engine.

Several shapes are drawn and one is kept: inside the tolerance first, then least of the line
run twice or beside fast traffic. The loop (scope 8.1 step 6) improves it from there.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from itertools import combinations

import numpy as np

from longrun.core.geo.gpx import haversine_m
from longrun.core.models.context import BudgetExceeded
from longrun.core.models.geometry import LatLon, Route
from longrun.core.routing.base import NoRouteError
from longrun.core.routing.spurs import SPUR_M, Join, without_doubling, without_spurs

#: Draws one line through the points and says what share of it is LTS 3 or worse.
Draw = Callable[[Sequence[LatLon]], tuple[Route, float]]

#: Directions a loop's ring is tried in, and how many sizes each is tried at.
BEARINGS = 8
RESIZES = 5

#: Directions that came out the right length and `CLEAN` before the rest are left untried. They
#: are tried opposite sides first, so these are spread round the compass.
ENOUGH = 3

#: The share of a line run twice or beside fast traffic that is still a good place to start.
CLEAN = 0.1

#: Lines asked for in one search, drawn or refused. Each is a third of a second at 100 km on a
#: busy machine, and scoring has the better use for the time: a 100 km loop drew 171. With a
#: router elsewhere each is one of the plan's 200 outside calls too (scope 6.4, ADR 0154).
MAX_DRAWS = 60

#: Loops from one start that may be run one after another, and how many such pairings and
#: threes are drawn, beyond `MAX_DRAWS`, when no single loop is any good.
MOST_LEAVES = 3
LEAF_DRAWS = 6
#: How far short of the start one of them is let go of, on its way into the next.
LEAF_JOIN_M = 200.0
#: The grid their ground is compared on. A line has a point at least every 50 m.
LEAF_CELL_M = 60.0

#: How often one size may move a point no path comes near, and how far towards the middle.
NUDGES = 3
NUDGE = 0.15

#: How far inside the graph's edge a shaping point is put when a ring would leave it. The
#: roads thin out where the map was cut.
EDGE_M = 500.0

#: How much longer a street route is than the smooth curve it follows. Only a first guess.
WIGGLE = 1.25

#: Two stretches this close, this far apart along the line, are the same street run twice.
SAME_STREET_M = 15.0
APART_M = 200.0

_M_PER_DEG = 111_195.0


@dataclass(frozen=True)
class Shaped:
    """A line near the asked-for length, and the points that made it so."""

    route: Route
    shape_via: list[LatLon] = field(default_factory=list)
    #: What the runner should know: that no line of that length was found, and what was.
    note: str | None = None
    #: The line as it was drawn, where `route` is what is left of it without its dead ends.
    drawn: Route | None = None


@dataclass(frozen=True)
class _Layout:
    """One family of shaping points on one leg, sized by a single number of metres."""

    leg: int
    bearing_deg: float
    ring: bool

    def points(self, a: LatLon, b: LatLon, size_m: float) -> list[LatLon]:
        if self.ring:
            # A circle through the start: its centre is `size_m` away, and three quarter
            # points of it are passed. The start is the fourth.
            centre = _offset(a, self.bearing_deg, size_m)
            return [_offset(centre, self.bearing_deg + turn, size_m) for turn in (-90.0, 0.0, 90.0)]
        out = []
        for f in (0.25, 0.5, 0.75):
            on = LatLon(lat=a.lat + (b.lat - a.lat) * f, lon=a.lon + (b.lon - a.lon) * f)
            out.append(_offset(on, self.bearing_deg, size_m * math.sin(math.pi * f)))
        return out


def shape_to_distance(
    draw: Draw,
    waypoints: Sequence[LatLon],
    target_m: float,
    tolerance_m: float,
    join: Join | None = None,
) -> Shaped:
    """The best line through `waypoints` that is about `target_m` long.

    Raises `NoRouteError` only when the runner's own points cannot be joined, and
    `BudgetExceeded` only when it came before any line did; a shaping point that cannot be
    reached costs that shape and nothing else.

    `join` takes out of the line kept what it runs up one side of a street and down the other.
    """
    points = list(waypoints)
    bare_loop = len(points) == 2 and points[0] == points[1]
    base: Route | None = None
    if not bare_loop:
        base, _ = draw(points)
        if abs(base.length_m - target_m) <= tolerance_m:
            return Shaped(base)
        if base.length_m > target_m:
            return Shaped(
                base,
                note=f"the shortest line found through these points is "
                f"{base.length_m / 1000:.1f} km, longer than the "
                f"{target_m / 1000:.1f} km asked for",
            )

    base_m = base.length_m if base is not None else 0.0
    tried: list[tuple[tuple[float, float], Shaped]] = []
    failure: NoRouteError | None = None
    spent: BudgetExceeded | None = None
    ground = _Ground()
    for layout in _layouts(points):
        fit = _Fit(draw, points, layout, base_m, target_m, tolerance_m, ground)
        try:
            fit.search()
        except NoRouteError as exc:
            failure = exc
        except BudgetExceeded as exc:
            spent = exc
            if fit.best is not None:
                tried.append(fit.best)
            break
        if fit.best is not None:
            tried.append(fit.best)
            if sum(miss == 0 and poor <= CLEAN for (miss, poor), _ in tried) >= ENOUGH:
                break
        if ground.drawn >= MAX_DRAWS:
            break

    clean = any(miss == 0 and poor <= CLEAN for (miss, poor), _ in tried)
    if bare_loop and spent is None and not clean:
        try:
            tried += _clover(draw, points, target_m, tolerance_m, ground)
        except BudgetExceeded as exc:
            spent = exc

    # What cut the search short is the reason, whatever a shape before it ran into.
    stopped = f"; the search stopped early: {spent}" if spent is not None else ""
    if not tried:
        if base is None:
            if spent is not None:
                raise spent
            raise failure or NoRouteError(points[0], points[-1], detail="no loop could be drawn")
        return Shaped(
            base,
            note=f"nothing longer than {base.length_m / 1000:.1f} km could be drawn "
            f"towards the {target_m / 1000:.1f} km asked for{stopped}",
        )
    (miss_m, _), best = min(tried, key=lambda pair: pair[0])
    if join is not None:
        single = without_doubling(best.route, join, points)
        # Not at the price of the length asked for.
        off_m = max(0.0, abs(single.length_m - target_m) - tolerance_m)
        if single is not best.route and off_m <= miss_m:
            via = _onto(single, best.shape_via)
            best = Shaped(single, via, drawn=best.drawn or best.route)
            miss_m = off_m
    if miss_m > 0:
        return Shaped(
            best.route,
            best.shape_via,
            f"the closest line found is {best.route.length_m / 1000:.1f} km against the "
            f"{target_m / 1000:.1f} km asked for{stopped}",
        )
    twice_m = retraced(best.route) * best.route.length_m / 2
    if twice_m > CLEAN * best.route.length_m:
        return Shaped(
            best.route,
            best.shape_via,
            f"{twice_m / 1000:.1f} km of this line is run twice: no loop of that length that "
            f"does not repeat itself was found here{stopped}",
        )
    return best


def _clover(
    draw: Draw, points: list[LatLon], target_m: float, tolerance_m: float, ground: _Ground
) -> list[tuple[tuple[float, float], Shaped]]:
    """Two or three clean loops from the same start, run one after another.

    The mapped ground can be too small or too cut up for one loop of the length asked for:
    50 km from the middle of Portland's map runs into its edge on one side and a river on two,
    and the best ring was a third out-and-back. 20 km south and then 29 km east is how a runner
    does it, and they pass the start, where their water is, half way.
    """
    fit = _Fit(draw, points, _Layout(0, 0.0, ring=True), 0.0, target_m, tolerance_m, ground)
    sets = []
    for count in range(2, MOST_LEAVES + 1):
        for some in combinations(ground.leaves, count):
            length = sum(leaf.route.length_m for leaf in some)
            miss = max(0.0, abs(length - target_m) - tolerance_m)
            shared = sum(len(a.ground & b.ground) for a, b in combinations(some, 2))
            poor = 2 * shared / sum(len(leaf.ground) for leaf in some)
            poor += sum(leaf.stress * leaf.route.length_m for leaf in some) / length
            sets.append((round(miss), poor, some))
    sets.sort(key=lambda each: each[:2])
    for _, _, some in sets[:LEAF_DRAWS]:
        shape: list[LatLon] = []
        for leaf in some:
            shape += leaf.shape_via
            if leaf is not some[-1]:
                shape.append(_before_the_end(leaf.route))
        try:
            fit._draw(shape)
        except NoRouteError:
            continue
        if fit.best is not None and fit.best[0][0] == 0 and fit.best[0][1] <= CLEAN:
            break
    return [fit.best] if fit.best is not None else []


def _before_the_end(route: Route) -> LatLon:
    """Not the start itself: a place the line passes twice has no one place along it, and the
    points are put back in order by theirs when the line is drawn again."""
    at_m = route.length_m - LEAF_JOIN_M
    near = min(route.points, key=lambda p: abs(p.cum_dist_m - at_m))
    return LatLon(lat=near.lat, lon=near.lon)


def _layouts(points: list[LatLon]) -> list[_Layout]:
    """A ring in every direction for a leg that returns, a bulge either side for one that does
    not. The longest leg takes the extra length: it has the most room to bend."""
    legs = list(zip(points[:-1], points[1:], strict=True))
    leg = max(range(len(legs)), key=lambda i: _gap_m(*legs[i]))
    a, b = legs[leg]
    if _gap_m(a, b) < APART_M:
        half = BEARINGS // 2
        turns = [i // 2 + half * (i % 2) for i in range(BEARINGS)]
        # Every other pair first: 0, 180, 90, 270, then the four between.
        turns = [t for t in turns if t % 2 == 0] + [t for t in turns if t % 2]
        return [_Layout(leg, 360.0 * t / BEARINGS, ring=True) for t in turns]
    along = _bearing(a, b)
    return [_Layout(leg, along + side, ring=False) for side in (90.0, -90.0)]


@dataclass(frozen=True)
class _Leaf:
    route: Route
    shape_via: list[LatLon]
    stress: float
    #: The squares of a grid that it passes through: what two of them share is run twice.
    ground: frozenset[tuple[int, int]]


@dataclass
class _Ground:
    """What the search has learned of the graph: where it ends, and what was spent finding out."""

    bounds: tuple[float, float, float, float] | None = None
    drawn: int = 0
    #: Clean loops that came out some other length, for `_clover`.
    leaves: list[_Leaf] = field(default_factory=list)

    def add(self, route: Route, shape: list[LatLon], stress: float) -> None:
        x, y, _ = _local(route)
        cells = zip((x // LEAF_CELL_M).tolist(), (y // LEAF_CELL_M).tolist(), strict=True)
        ground = frozenset((int(a), int(b)) for a, b in cells)
        # The same loop comes back from several sizes of ring.
        if all(len(ground & leaf.ground) < 0.8 * len(ground) for leaf in self.leaves):
            self.leaves.append(_Leaf(route, shape, stress, ground))

    def learn(self, refusal: NoRouteError) -> bool:
        """Whether this refusal says something new about the edges."""
        if refusal.bounds is None or refusal.bounds == self.bounds:
            return False
        self.bounds = refusal.bounds
        return True

    def inside(self, point: LatLon) -> LatLon:
        """The point, or the nearest place to it that is `EDGE_M` inside the graph.

        A 100 km ring in Kansas City is 25 km across and the start is 12 km from the south
        edge, so every ring left the map and the answer was that no loop could be drawn. One
        pressed flat against the edge is still a loop.
        """
        if self.bounds is None:
            return point
        west, south, east, north = self.bounds
        dy = EDGE_M / _M_PER_DEG
        dx = dy / math.cos(math.radians(point.lat))
        return LatLon(
            lat=round(min(max(point.lat, south + dy), north - dy), 5),
            lon=round(min(max(point.lon, west + dx), east - dx), 5),
        )


@dataclass
class _Fit:
    """One layout, resized until its line is the length asked for."""

    draw: Draw
    points: list[LatLon]
    layout: _Layout
    base_m: float
    target_m: float
    tolerance_m: float
    ground: _Ground
    #: The best line drawn, whatever size it was, and how good: metres missed by, then how
    #: much of it is run twice or beside fast traffic. A later size that cannot be drawn does
    #: not lose an earlier one that could.
    best: tuple[tuple[float, float], Shaped] | None = None

    def search(self) -> None:
        """Raises `NoRouteError` when no size of this layout could be drawn."""
        a, b = self.points[self.layout.leg], self.points[self.layout.leg + 1]
        want = self.target_m - self.base_m
        if self.layout.ring:
            size = want / (2 * math.pi * WIGGLE)
        else:
            # Half the extra length each way is what an out-and-back bulge would need.
            chord = _gap_m(a, b)
            size = math.sqrt(max((chord + want / WIGGLE) ** 2 - chord**2, 1.0)) / 2

        #: Sizes that came out too short and too long, with their lengths.
        short: tuple[float, float] | None = None
        long: tuple[float, float] | None = None
        refused: NoRouteError | None = None
        seen: list[list[LatLon]] = []
        for _ in range(RESIZES):
            shape = [self.ground.inside(p) for p in self.layout.points(a, b, size)]
            if self.ground.drawn >= MAX_DRAWS or shape in seen:
                # The second is a ring pressed against the graph's edges all round: a bigger
                # one is the same one.
                break
            seen.append(shape)
            try:
                length = self._draw_near(shape)
            except NoRouteError as exc:
                refused = exc
                if not self.ground.learn(exc):
                    # Water, or a place no path leads to. Another size passes elsewhere.
                    size *= 0.85
                continue
            if abs(length - self.target_m) <= self.tolerance_m:
                break
            if length < self.target_m:
                short = (size, length)
            else:
                long = (size, length)
            size = self._next(size, length, short, long)
        if self.best is None and refused is not None:
            raise refused

    def _draw_near(self, shape: list[LatLon]) -> float:
        """`_draw`, with a point no path comes near moved towards the middle of the ring.

        A ring of 25 km passes over farmland the pedestrian graph has nothing on. Changing its
        size moved all three points to save one, and half the sizes tried were lost to it.
        """
        for _ in range(NUDGES):
            try:
                return self._draw(shape)
            except NoRouteError as exc:
                # The first point is the runner's own start, so the shape's are one further on.
                lost = None if exc.point is None else exc.point - self.layout.leg - 1
                if lost is None or not 0 <= lost < len(shape):
                    raise
                ring = [self.points[self.layout.leg], *shape]
                lat, lon = (sum(getattr(p, axis) for p in ring) / 4 for axis in ("lat", "lon"))
                point = shape[lost]
                shape = list(shape)
                shape[lost] = LatLon(
                    lat=round(point.lat + (lat - point.lat) * NUDGE, 5),
                    lon=round(point.lon + (lon - point.lon) * NUDGE, 5),
                )
        return self._draw(shape)

    def _draw(self, shape: list[LatLon]) -> float:
        """Draw it, and weigh it with its dead ends and without. The length without them.

        A shaping point is a place on a map, not a place to visit: when the nearest street to
        it is a cul-de-sac the line runs in and straight back out, for nothing. With them it is
        still an answer where nothing else is the length asked for.
        """
        self.ground.drawn += 1
        route, stress = self.draw(_threaded(self.points, self.layout.leg, shape))
        cut = without_spurs(route, self.points)
        if cut is not route:
            self._consider(cut, stress, _onto(cut, shape), drawn=route)
        meets = abs(route.length_m - self.target_m) <= self.tolerance_m
        # Not to come nearer to a length it misses anyway, unless the dead end is most of it.
        if cut is route or meets or cut.length_m < route.length_m / 2:
            self._consider(route, stress, shape)
        return cut.length_m

    def _consider(
        self, route: Route, stress: float, shape: list[LatLon], drawn: Route | None = None
    ) -> None:
        miss = max(0.0, abs(route.length_m - self.target_m) - self.tolerance_m)
        # A metre run twice and a metre beside fast traffic cost the same here. The loop
        # weighs them properly; this only picks where it starts.
        twice = retraced(route)
        rank = (round(miss), twice + stress)
        if self.layout.ring and miss and twice <= CLEAN / 2 and len(shape) == 3:
            self.ground.add(route, shape, stress)
        if self.best is None or rank < self.best[0]:
            self.best = (rank, Shaped(route, shape, drawn=drawn))

    def _next(
        self,
        size: float,
        length: float,
        short: tuple[float, float] | None,
        long: tuple[float, float] | None,
    ) -> float:
        """The size to try after this one."""
        if short is None or long is None:
            want, extra = self.target_m - self.base_m, max(length - self.base_m, 1.0)
            return size * min(max(want / extra, 0.4), 2.5)
        # One too short and one too long: between them, where a straight line would put it.
        # Never at either end, because a river makes the length jump and not slope.
        part = (self.target_m - short[1]) / max(long[1] - short[1], 1.0)
        return short[0] + (long[0] - short[0]) * min(max(part, 0.2), 0.8)


def _threaded(points: list[LatLon], leg: int, shape: list[LatLon]) -> list[LatLon]:
    return [*points[: leg + 1], *shape, *points[leg + 1 :]]


def retraced(route: Route) -> float:
    """The share of the line that runs along another part of itself."""
    import shapely

    x, y, cum = _local(route)
    # Every pair of points a street's width apart. Comparing all with all was a third of the
    # search at 100 km, where a line has five thousand points.
    places = shapely.points(x, y)
    here, there = shapely.STRtree(places).query(places, predicate="dwithin", distance=SAME_STREET_M)
    # Along a closed loop the finish is next to the start, and that is not a repeat.
    along = np.abs(cum[here] - cum[there])
    along = np.minimum(along, cum[-1] - along)
    return len(np.unique(here[along > APART_M])) / len(x)


def _onto(route: Route, shape: list[LatLon]) -> list[LatLon]:
    """`shape` with each point the line no longer comes near moved to the line."""
    out = []
    for point in shape:
        near = min(route.points, key=lambda p: haversine_m(p.lat, p.lon, point.lat, point.lon))
        off_m = haversine_m(near.lat, near.lon, point.lat, point.lon)
        out.append(LatLon(lat=near.lat, lon=near.lon) if off_m > SPUR_M else point)
    return out


def _local(route: Route) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Metres east and north of the start. Flat-earth, which 15 m comparisons do not notice."""
    lat = np.array([p.lat for p in route.points])
    lon = np.array([p.lon for p in route.points])
    scale = _M_PER_DEG * math.cos(math.radians(float(lat[0])))
    cum = np.array([p.cum_dist_m for p in route.points])
    return (lon - lon[0]) * scale, (lat - lat[0]) * _M_PER_DEG, cum


def _gap_m(a: LatLon, b: LatLon) -> float:
    return haversine_m(a.lat, a.lon, b.lat, b.lon)


def _bearing(a: LatLon, b: LatLon) -> float:
    east = (b.lon - a.lon) * math.cos(math.radians(a.lat))
    return math.degrees(math.atan2(east, b.lat - a.lat))


def _offset(point: LatLon, bearing_deg: float, distance_m: float) -> LatLon:
    """Rounded, because a shaping point goes into a routing request's cache key."""
    turn = math.radians(bearing_deg)
    north = distance_m * math.cos(turn) / _M_PER_DEG
    east = distance_m * math.sin(turn) / (_M_PER_DEG * math.cos(math.radians(point.lat)))
    return LatLon(lat=round(point.lat + north, 5), lon=round(point.lon + east, 5))


__all__ = ["Draw", "Shaped", "retraced", "shape_to_distance"]
