"""Cutting out dead ends nobody asked to run (scope 3.1, 8.1 step 6; ADR 0090).

A shortest line never goes up a street and straight back. Two things here make a router draw
one that does. A loop is drawn through shaping points, and the street nearest to one can be a
cul-de-sac or the far bank's only road; and GraphHopper's alternatives go by way of some other
junction, which can be at the end of anything. An 80 km line ran 1.2 km out along a service road
and back for the second reason, and a 100 km loop did it three times, 2.1 to 3.9 km each way,
for the first.

**A dead end is one way run out and straight back, and only the map can say so.** The two halves
of it are the same edges, so they are the same line to the centimetre and carry the same way
ids. The legs of a switchback, the turns of a ramp and the two sidewalks of a street are within
a few metres of each other and are different ground: taken for one, they were cut across where
no way runs, in 37 of 1,000 lines that had no dead end at all.

The line is cut at the mouth of the dead end, which is a place on both halves. Every metre left
is still the router's. A place the runner asked to pass is never cut off.

**Out along a road and back on its sidewalk is a dead end too, and only the router can say so.**
Those are two ways a few metres apart, and so are the legs of a switchback. The difference is
whether there is a shorter way from one to the other, so that is what is asked, with the costs
the line was drawn with (`without_doubling`). On a line that was the shortest already the answer
is the line itself.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

import numpy as np

from longrun.core.geo.gpx import haversine_m, joined, off_line_m
from longrun.core.models.context import BudgetExceeded
from longrun.core.models.geometry import LatLon, Pin, Route, RoutePoint
from longrun.core.routing.base import NoRouteError, RouterUnavailable

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.routing.base import CostingModel, Router

#: A dead end this long each way is worth cutting. A shorter one is a corner, or a crossing.
SPUR_M = 60.0
#: Out and back over one edge are the same line, but `normalize` drops points a metre apart and
#: may drop different ones each way. Two ways drawn side by side are further apart than this.
SAME_GROUND_M = 1.5
#: How far either side of a place is looked at to see that the line turned round there.
TURN_M = 10.0
#: How far round a turning circle or a triangle of paths is, at the end of a dead end.
ROUND_M = 150.0
#: How often the way back is held against the way out.
EVERY_M = 5.0
#: How far back from where two halves part their corner is looked for, and how near one point
#: is to being the other: both are the router's own, written to six decimals.
CORNER_M = 15.0
CORNER_GAP_M = 0.3
#: What cutting may add to how far the line stays from a place the runner asked for.
MISS_M = 5.0
#: Dead ends off dead ends come out one at a time.
MOST = 40

#: How far apart the two halves of an out-and-back can be and be one street: a road and the
#: sidewalk across it.
BESIDE_M = 30.0
#: How far either side of a place is looked at to see that the line turned back beside itself.
TURNED_M = 40.0
#: How far before and after the two halves the router is asked from and to, so that where it
#: crosses is its own choice.
LEAD_M = 100.0
#: Router questions one line may cost.
MOST_ASKED = 6

#: The way the router has from one place to another, or `None` when it has none.
Join = Callable[[LatLon, LatLon], Route | None]


def without_spurs(line: Route, keep: Sequence[LatLon] = ()) -> Route:
    """`line` with its dead ends cut out, or `line` itself when it has none.

    A spur that reaches one of `keep` stays: somebody wants to go there.
    """
    kept: set[tuple[float, float]] = set()
    for _ in range(MOST):
        shorter = _cut_one(line, keep, kept)
        if shorter is None:
            break
        line = shorter
    return line


def joiner(
    router: Router,
    avoid_polygons: list[dict[str, Any]] | None = None,
    custom_model: CostingModel | None = None,
) -> Join:
    """`Join` as the line itself was drawn: the same costs, and closed to the same ground."""

    def join(a: LatLon, b: LatLon) -> Route | None:
        # What a hills router says of the line it was last asked for is the caller's to read.
        held = getattr(router, "held", None)
        try:
            return router.route([a, b], avoid_polygons=avoid_polygons, custom_model=custom_model)
        except (NoRouteError, RouterUnavailable, BudgetExceeded):
            # The line stands as it is, and whoever spends next says the budget is gone.
            return None
        finally:
            if held is not None:
                router.held = held  # type: ignore[attr-defined]

    return join


def without_doubling(line: Route, join: Join, keep: Sequence[LatLon] = ()) -> Route:
    """`line` with each stretch it runs up and back beside itself replaced by the router's own
    way between the two ends, where that is shorter.

    Not one that is most of the line: that is an out-and-back, and somebody means to run it.
    """
    looked: set[tuple[float, float]] = set()
    for _ in range(MOST_ASKED):
        found = _double(line, keep, looked)
        if found is None:
            break
        from_m, to_m = found
        ground = _Ground(line)
        way = join(ground.place(from_m), ground.place(to_m))
        if way is None or way.length_m > to_m - from_m - SPUR_M:
            continue
        if not ground.meets(way, from_m, to_m):
            continue
        before = [p for p in line.points if p.cum_dist_m < from_m - 0.01]
        points = joined([*before, *way.points, *ground.onward(to_m)])
        cut = line.model_copy(update={"points": points})
        if len(points) >= 2 and not _misses(line, cut, keep):
            # The router may have gone back a little way to where it can cross.
            line = without_spurs(cut, keep)
    return line


def _double(
    line: Route, keep: Sequence[LatLon], looked: set[tuple[float, float]]
) -> tuple[float, float] | None:
    """The first stretch not `looked` at that goes up and back beside itself, in metres along."""
    ground = _Ground(line)
    for at_m in ground.doublings():
        tip = ground.place(at_m)
        if (tip.lat, tip.lon) in looked:
            continue
        looked.add((tip.lat, tip.lon))
        out_m, back_m = ground.beside(at_m)
        if min(out_m, back_m) < SPUR_M or out_m + back_m > line.length_m / 2:
            continue
        # The runner wants to be there, and there is nothing to ask.
        near = [p for p in line.points if at_m - TURNED_M <= p.cum_dist_m <= at_m + TURNED_M]
        if near and any(off_line_m(near, p.lat, p.lon) <= BESIDE_M for p in keep):
            continue
        begin_m, end_m = at_m - out_m, at_m + back_m
        return ground.along_an_edge(begin_m - LEAD_M, begin_m), ground.along_an_edge(
            end_m, end_m + LEAD_M
        )
    return None


def _misses(line: Route, cut: Route, keep: Sequence[LatLon]) -> bool:
    """Whether a place the runner asked for is further from `cut` than it was from `line`."""
    return any(
        off_line_m(cut.points, p.lat, p.lon) > off_line_m(line.points, p.lat, p.lon) + MISS_M
        for p in keep
    )


def _cut_one(line: Route, keep: Sequence[LatLon], kept: set[tuple[float, float]]) -> Route | None:
    """`line` without its first dead end. `kept` remembers the tips that are to stay."""
    if len(line.points) < 3:
        return None
    ground = _Ground(line)
    for first, last in ground.turns():
        here = line.points[first]
        if (here.lat, here.lon) in kept:
            continue
        begin_m, end_m = here.cum_dist_m, line.points[last].cum_dist_m
        out_m, back_m = ground.retraced(begin_m, end_m)
        if min(out_m, back_m) < SPUR_M:
            continue
        from_m, to_m = begin_m - out_m, end_m + back_m
        before = [p for p in line.points if p.cum_dist_m < from_m - 0.01]
        points = joined([*(before or line.points[:1]), *ground.onward(to_m)])
        if len(points) < 2:
            continue
        cut = line.model_copy(update={"points": points})
        if _misses(line, cut, keep):
            kept.add((here.lat, here.lon))
            continue
        return cut
    return None


class _Ground:
    """A line in metres, to be held against itself."""

    def __init__(self, line: Route) -> None:
        first = line.points[0]
        scale = 111_195.0 * math.cos(math.radians(first.lat))
        self.points = line.points
        self.cum = np.array([p.cum_dist_m for p in line.points])
        self.x = np.array([(p.lon - first.lon) * scale for p in line.points])
        self.y = np.array([(p.lat - first.lat) * 111_195.0 for p in line.points])

    def at(self, metres: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return np.interp(metres, self.cum, self.x), np.interp(metres, self.cum, self.y)

    def turns(self) -> list[tuple[int, int]]:
        """Where the line turns round and goes back over the ground it came by: the points it
        gets there at and leaves from, which are one unless it went round something small."""
        ax, ay = self.at(self.cum - TURN_M)
        bx, by = self.at(self.cum + TURN_M)
        inside = (self.cum >= TURN_M) & (self.cum <= self.cum[-1] - TURN_M)
        # Twice the slack: a point dropped at the tip itself is a metre lost on one side.
        back = np.hypot(ax - bx, ay - by) <= 2 * SAME_GROUND_M
        found = [(int(i), int(i)) for i in np.flatnonzero(inside & back)]
        before: dict[tuple[float, float], int] = {}
        for i, p in enumerate(self.points):
            place = (round(p.lat, 6), round(p.lon, 6))
            last = before.get(place)
            if last is not None and self.cum[i] - self.cum[last] <= ROUND_M:
                found.append((last, i))
            before[place] = i
        return sorted(found)

    def retraced(self, begin_m: float, end_m: float) -> tuple[float, float]:
        """How far the line runs back over itself from its turn: metres before it, and after."""
        out_m = back_m = 0.0
        while (step := self._step(begin_m, end_m, out_m, back_m, EVERY_M)) is not None:
            out_m, back_m = step
        # The mouth is a corner between two looks, or an end of the line.
        for finer_m in (1.0, 0.1):
            for _ in range(10):
                step = self._step(begin_m, end_m, out_m, back_m, finer_m)
                if step is None:
                    break
                out_m, back_m = step
        return self._corner(begin_m, end_m, out_m, back_m) or (out_m, back_m)

    def _corner(
        self, begin_m: float, end_m: float, out_m: float, back_m: float
    ) -> tuple[float, float] | None:
        """The corner both halves turn off at, when the look went a little past it.

        Two streets that part at a narrow angle are within `SAME_GROUND_M` for some metres
        more, and a line joined out there steps from one to the other.
        """
        out = self._between(begin_m - out_m, begin_m - out_m + CORNER_M)
        back = self._between(end_m + back_m - CORNER_M, end_m + back_m)
        for i in out:
            for j in reversed(back):
                if math.hypot(self.x[i] - self.x[j], self.y[i] - self.y[j]) <= CORNER_GAP_M:
                    return begin_m - float(self.cum[i]), float(self.cum[j]) - end_m
        return None

    def _between(self, from_m: float, to_m: float) -> range:
        first, last = np.searchsorted(self.cum, (from_m - 0.01, to_m + 0.01))
        return range(int(first), int(last))

    def _step(
        self, begin_m: float, end_m: float, out_m: float, back_m: float, step_m: float
    ) -> tuple[float, float] | None:
        """One step further out, and where on the way back that is, or `None` if it is not."""
        out_m += step_m
        if out_m > begin_m:
            return None
        x, y = self.at(np.array([begin_m - out_m]))
        nearest = self._nearest(
            float(x[0]), float(y[0]), end_m + back_m, end_m + back_m + 2 * step_m + 1.0
        )
        if nearest is None or nearest[0] > SAME_GROUND_M:
            return None
        found_m = nearest[1]
        if not self._ways(begin_m - out_m, step_m) & self._ways(found_m, step_m):
            return None
        return out_m, found_m - end_m

    def _nearest(
        self, x: float, y: float, from_m: float, to_m: float
    ) -> tuple[float, float] | None:
        """How near the line comes to a place between two distances along it, and where."""
        to_m = min(to_m, float(self.cum[-1]))
        if to_m <= from_m:
            return None
        first, last = np.searchsorted(self.cum, (from_m, to_m))
        marks = np.array([from_m, *self.cum[first:last], to_m])
        xs, ys = self.at(marks)
        best: tuple[float, float] | None = None
        for i in range(len(marks) - 1):
            dx, dy = xs[i + 1] - xs[i], ys[i + 1] - ys[i]
            length = dx * dx + dy * dy
            f = 0.0
            if length > 0:
                f = min(max(((x - xs[i]) * dx + (y - ys[i]) * dy) / length, 0.0), 1.0)
            off = math.hypot(xs[i] + f * dx - x, ys[i] + f * dy - y)
            if best is None or off < best[0]:
                best = off, float(marks[i] + f * (marks[i + 1] - marks[i]))
        return best

    def _ways(self, at_m: float, reach_m: float) -> set[int | None]:
        """The ways the line is on about there; every line without ids is on one, `None`.

        A point says which way it enters, so the two halves change ids a point apart.
        """
        reach_m = max(reach_m, 2.0)
        first, last = np.searchsorted(self.cum, (at_m - reach_m, at_m + reach_m), side="right")
        return {p.way_id for p in self.points[max(int(first) - 1, 0) : int(last)]}

    def place(self, at_m: float) -> LatLon:
        lat, lon = (
            float(np.interp(at_m, self.cum, [getattr(p, axis) for p in self.points]))
            for axis in ("lat", "lon")
        )
        return Pin(lat=round(lat, 6), lon=round(lon, 6))

    def along_an_edge(self, from_m: float, to_m: float) -> float:
        """The middle of the longest edge between two distances: a corner is on several ways."""
        from_m, to_m = max(from_m, 0.0), min(to_m, float(self.cum[-1]))
        inside = self.cum[(self.cum > from_m) & (self.cum < to_m)]
        marks = np.array([from_m, *inside, to_m])
        longest = int(np.argmax(np.diff(marks)))
        return float(marks[longest] + marks[longest + 1]) / 2

    def meets(self, way: Route, from_m: float, to_m: float) -> bool:
        """Whether a way begins and ends on the line, and not on a bridge over it: the router
        starts from the nearest way to a place, and there two are as near."""
        ends = ((way.points[0], way.points[0], from_m), (way.points[-1], way.points[-2], to_m))
        for at, on, mark_m in ends:
            here = self.place(mark_m)
            if haversine_m(here.lat, here.lon, at.lat, at.lon) > SAME_GROUND_M:
                return False
            if on.way_id not in self._ways(mark_m, 0.0):
                return False
        return True

    def doublings(self) -> list[float]:
        """Where the line turns and goes back beside itself, one place to a turn."""
        length = float(self.cum[-1])
        marks = np.arange(TURNED_M, length - TURNED_M, EVERY_M)
        if not len(marks):
            return []
        ax, ay = self.at(marks - TURNED_M)
        bx, by = self.at(marks + TURNED_M)
        apart = np.hypot(ax - bx, ay - by)
        turned = np.flatnonzero(apart <= BESIDE_M)
        runs = np.split(turned, np.flatnonzero(np.diff(turned) > 1) + 1)
        return [float(marks[run[np.argmin(apart[run])]]) for run in runs if len(run)]

    def beside(self, at_m: float) -> tuple[float, float]:
        """How far the line runs up to a turn and back within a street's width of itself."""
        out_m = back_m = 0.0
        while out_m + EVERY_M <= at_m:
            x, y = self.at(np.array([at_m - out_m - EVERY_M]))
            nearest = self._nearest(
                float(x[0]), float(y[0]), at_m + back_m, at_m + back_m + 2 * BESIDE_M
            )
            if nearest is None or nearest[0] > BESIDE_M:
                break
            out_m += EVERY_M
            back_m = max(back_m, nearest[1] - at_m)
        return out_m, back_m

    def onward(self, at_m: float) -> list[RoutePoint]:
        """The line from there to its end, beginning on the way it is on there."""
        after = int(np.searchsorted(self.cum, at_m - 1.0))
        if after < len(self.cum) and self.cum[after] <= at_m + 1.0:
            return self.points[after:]
        lat, lon = (
            float(np.interp(at_m, self.cum, [getattr(p, axis) for p in self.points]))
            for axis in ("lat", "lon")
        )
        here = self.points[after - 1].model_copy(update={"lat": lat, "lon": lon, "ele_m": None})
        return [here, *self.points[after:]]


__all__ = ["SPUR_M", "Join", "joiner", "without_doubling", "without_spurs"]
