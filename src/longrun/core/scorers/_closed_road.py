"""Which road a closure lies on by the map, and whether the run is on another way (ADR 0013).

A feed draws a line and says what is shut on it in words. Highland Avenue's on-ramp in Phoenix was
closed, and a runner on the footbridge over it was sent 2 km round, because the zigzag up to that
bridge goes the ramp's way for 40 m. Nobody runs on a ramp, so its closure is news of no path beside
it. The words do not say which road it is; the ways under the line do.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from typing import TYPE_CHECKING, Any

import numpy as np

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.frames import frame_tags
from longrun.core.scorers._alongside import Nearest
from longrun.core.scorers._common import WAY_ID_COLUMN
from longrun.core.scorers.legality import MOTORWAY_CLASSES

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route, Segment
    from longrun.core.scorers._common import RouteFrame

#: A way this near a closure's line can be the one it lies on: some feeds draw a divided road down
#: its middle.
UNDER_M = 20.0

#: Of two ways, one this much further from the line than the other may be the one that is meant.
UNSURE_M = 5.0

#: How far along its own line a closure is followed to where it is plain what road it is on. A ramp
#: and the street it leaves are side by side for some tens of metres.
FOLLOWED_M = 100.0

#: How often along that line the ways beside it are looked at.
_EVERY_M = 4.0

#: A degree is at least this many metres in the regions there are, as `routing.avoid` has it.
_DEGREE_M = 80_000.0

#: Nothing is closed on a way that is not there.
_NOT_THERE = frozenset({"proposed", "planned", "abandoned", "razed", "corridor", "platform"})

_TRUNKS = frozenset({"trunk", "trunk_link"})
_ON_FOOT = frozenset({"footway", "path", "cycleway", "steps", "pedestrian", "bridleway", "track"})
_FALSE = frozenset({"no", "false", "0", ""})
_READ = (
    WAY_ID_COLUMN,
    *("highway", "construction", "motorroad", "bridge", "tunnel", "layer", "oneway", "name"),
)


class Roads:
    """The ways beside one route, read where a closure goes along it."""

    def __init__(
        self, route: Route, frame: RouteFrame, segments: list[Segment], ctx: ScorerContext
    ) -> None:
        self._route, self._frame, self._ctx = route, frame, ctx
        self._starts = [s.cum_start_m for s in segments]
        self._on = [s.way_id for s in segments]

    def elsewhere(self, at: Any, works: Nearest, angle_deg: float) -> Any:
        """Whether what is closed beside each of these places is a road the run is not on.

        `works` is where the closure is nearest to each. The run has to be apart from every way the
        closure may be drawn along: where the map does not settle it, or there is no map, it is on
        the closed one.
        """
        import shapely

        found = np.zeros(at.size, dtype=bool)
        ways = self._ways(at)
        if ways is None:
            return found
        tags, lines = ways
        by_id = {each.get(WAY_ID_COLUMN): i for i, each in enumerate(tags)}
        own = [by_id.get(way) for way in self._run_on(at)]
        barred = [_nobody_runs_on(each) for each in tags]
        halves = [None if no else _half_of(each) for no, each in zip(barred, tags, strict=True)]
        near = _Beside(lines, angle_deg, halves)

        apart: dict[tuple[int, int], bool] = {}

        def past(run_on: int, way: int) -> bool:
            if (run_on, way) not in apart:
                # A footbridge over a creek is beside the street it goes with, and not over it.
                over = lines[run_on].crosses(lines[way])
                freed = barred[way] and not barred[run_on]
                if freed and not over:
                    freed = not _may_be_its_walkway(tags[run_on], tags[way])
                apart[run_on, way] = run_on != way and bool(
                    freed or (over and _over_or_under(tags[run_on], tags[way]))
                )
            return apart[run_on, way]

        for line in {id(each): each for each in works.line}.values():
            here = np.array([each is line for each in works.line]).nonzero()[0]
            met = works.met_m[here]
            first = max(float(met.min()) - FOLLOWED_M, 0.0)
            last = min(float(met.max()) + FOLLOWED_M, float(shapely.length(line)))
            marks = np.linspace(first, last, max(2, math.ceil((last - first) / _EVERY_M) + 1))
            may_be = near.ways(line, marks)
            freeway = _followed([{barred[way] for way in each} for each in may_be])
            nearest = np.rint((met - first) / (marks[1] - marks[0])).astype(int)
            for i, mark in zip(here.tolist(), nearest.tolist(), strict=True):
                run_on, on = own[i], may_be[mark]
                if run_on is None or not on:
                    continue
                if freeway[mark] and not barred[run_on]:
                    on = {way for way in on if barred[way]}
                found[i] = all(past(run_on, way) for way in on)
        return found

    def _run_on(self, at: Any) -> list[int | None]:
        """The way the run is on at each place, by the map."""
        if not self._starts:
            return [None] * at.size
        return [self._on[max(bisect_right(self._starts, m) - 1, 0)] for m in at.tolist()]

    def _ways(self, at: Any) -> tuple[list[dict[str, Any]], Any] | None:
        """The ways that may be the closed one or the run's, with their lines in its own metres."""
        import shapely

        points, cum = self._route.points, self._frame.cum
        drawn = [
            shapely.LineString([(p.lon, p.lat) for p in points[i - 1 : i + 1]])
            for i in sorted({min(max(bisect_right(cum, m), 1), len(cum) - 1) for m in at.tolist()})
        ]
        try:
            # The closure is as far from the run as its road is from the closure, at the most.
            reach_m = FOLLOWED_M + 2 * UNDER_M
            ways = self._ctx.layers.ways_beside(np.array(drawn), reach_m / _DEGREE_M)
        except (LayerNotFound, FileNotFoundError):
            return None
        tags = frame_tags(ways, only=_READ) if len(ways) else []
        there = [i for i, each in enumerate(tags) if _road(each) not in _NOT_THERE | {""}]
        if not there:
            return None
        lines = self._frame.local(ways.geometry.values[there])
        return [tags[i] for i in there], lines


class _Beside:
    """The ways beside a closure's line that it may be drawn along."""

    def __init__(self, lines: Any, angle_deg: float, halves: list[Any]) -> None:
        """`halves` is the divided road that each way is one side of, or None."""
        import shapely

        self._halves = halves
        corners, of = shapely.get_coordinates(lines, return_index=True)
        joins = of[1:] == of[:-1]
        self._starts, self._step = corners[:-1][joins], np.diff(corners, axis=0)[joins]
        self._of = of[1:][joins]
        self._edges = shapely.linestrings(
            np.stack([self._starts, self._starts + self._step], axis=1)
        )
        self._tree = shapely.STRtree(self._edges)
        self._cos = math.cos(math.radians(angle_deg))

    def ways(self, line: Any, marks: Any) -> list[set[int]]:
        """At each of these places along it, the way nearest to it of those that go its way, and
        whatever is nearly as near. So may a divided road be that has the line down its middle,
        whatever stands between its two sides."""
        import shapely

        here, *goes = Nearest(np.full(marks.size, line, dtype=object), marks).ways()
        places = shapely.points(here)
        place, edge = self._tree.query(places, predicate="dwithin", distance=UNDER_M)
        step = self._step[edge]
        parallel = np.zeros(place.size, dtype=bool)
        for way in goes:
            size = np.hypot(*step.T) * np.hypot(*way[place].T)
            parallel |= (size > 0) & (np.abs(np.sum(step * way[place], axis=1)) >= size * self._cos)
        place, edge = place[parallel], edge[parallel]
        far = shapely.distance(places[place], self._edges[edge])
        nearest = np.full(marks.size, np.inf)
        np.minimum.at(nearest, place, far)
        maybe = far <= nearest[place] + UNSURE_M
        out: list[set[int]] = [set() for _ in range(marks.size)]
        for i, way in zip(place[maybe].tolist(), self._of[edge[maybe]].tolist(), strict=True):
            out[i].add(way)

        off = self._starts[edge] - here[place]
        east, north = (goes[0][place] + goes[1][place]).T
        left = east * off[:, 1] > north * off[:, 0]
        sides: dict[tuple[int, Any], dict[bool, tuple[float, int]]] = {}
        for i, way, side, m in zip(
            place.tolist(), self._of[edge].tolist(), left.tolist(), far.tolist(), strict=True
        ):
            if self._halves[way] is not None:
                of = sides.setdefault((i, self._halves[way]), {})
                of[side] = min(of.get(side, (m, way)), (m, way))
        for (i, _), of in sides.items():
            if len(of) == 2 and abs(of[True][0] - of[False][0]) <= UNSURE_M:
                out[i] |= {of[True][1], of[False][1]}
        return out


def _followed(kinds: list[set[bool]]) -> list[bool]:
    """Whether a closure is on a road nobody runs on at each of some places along its line.

    `kinds` is whether the ways it may be on there are such roads. Where some are and some are not
    it is on what it is on at the nearest plain place each way, if those agree.
    """
    plain = [None if len(kind) > 1 else kind == {True} for kind in kinds]

    def last(those: list[bool | None]) -> list[bool | None]:
        out: list[bool | None] = []
        for one in those:
            out.append(one if one is not None or not out else out[-1])
        return out

    before, after = last(plain), last(plain[::-1])[::-1]
    return [{a, b} - {None} == {True} for a, b in zip(before, after, strict=True)]


def _road(tags: dict[str, Any]) -> str:
    """What kind of way it is, or will be again when its works are done."""
    kind = _highway(tags)
    return str(tags.get("construction") or kind).strip().lower() if kind == "construction" else kind


def _highway(tags: dict[str, Any]) -> str:
    return str(tags.get("highway") or "").strip().lower()


def _nobody_runs_on(tags: dict[str, Any]) -> bool:
    """A motorway, a ramp, or a trunk road built as one.

    `foot=no` alone does not say it: on a street it is often there to send people to the pavement
    that is mapped beside it, as along Armour Road in North Kansas City.
    """
    road = _road(tags)
    return road in MOTORWAY_CLASSES or (road in _TRUNKS and _set(tags, "motorroad"))


def _half_of(tags: dict[str, Any]) -> tuple[str, str] | None:
    """The divided road that a way is one side of, as far as its tags can say."""
    name = str(tags.get("name") or "").strip()
    return (name, _road(tags)) if name and _set(tags, "oneway") else None


def _may_be_its_walkway(run_on: dict[str, Any], closed: dict[str, Any]) -> bool:
    """Whether a path beside a closed road may be on the same bridge or in the same tunnel. The map
    does not tell a bridge's own walkway from a footbridge next to it."""
    structure = _structure(run_on)
    return structure is not None and structure == _structure(closed) and _road(run_on) in _ON_FOOT


def _over_or_under(run_on: dict[str, Any], closed: dict[str, Any]) -> bool:
    """Whether one of the two is on a bridge or in a tunnel, and the other is not at its level."""
    mine, theirs = _structure(run_on), _structure(closed)
    if mine == theirs:
        # Two bridges side by side, unless both say how high they are.
        a, b = run_on.get("layer"), closed.get("layer")
        return mine is not None and a is not None and b is not None and _level(a) != _level(b)
    if mine is None and _road(run_on) in _ON_FOOT and not _level(run_on.get("layer")):
        # A bridge's own pavement is often drawn without saying that it is on the bridge.
        return False
    return _height(run_on) != _height(closed)


def _structure(tags: dict[str, Any]) -> str | None:
    if _set(tags, "bridge"):
        return "bridge"
    # A passage through a building is at the level of the street.
    through = str(tags.get("tunnel") or "").strip().lower() == "building_passage"
    return "tunnel" if _set(tags, "tunnel") and not through else None


def _height(tags: dict[str, Any]) -> float:
    default = {"bridge": 1.0, "tunnel": -1.0, None: 0.0}[_structure(tags)]
    return _level(tags.get("layer")) or default


def _level(layer: Any) -> float:
    try:
        return float(str(layer or 0))
    except ValueError:
        return 0.0


def _set(tags: dict[str, Any], key: str) -> bool:
    return str(tags.get(key) or "").strip().lower() not in _FALSE


__all__ = ["FOLLOWED_M", "UNDER_M", "UNSURE_M", "Roads"]
