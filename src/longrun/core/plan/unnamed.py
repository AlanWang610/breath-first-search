"""What to call a way that has no name (scope 7.2).

Most of a run on a pedestrian network is on ways nobody named: over 85 km of Kansas City 157
turns of 260 read "unnamed way", which tells a runner at a junction nothing. The map knows
what each of them is - a sidewalk, a crossing, a trail, an alley - and which street it runs
beside or crosses, and that is what somebody standing there can see (ADR 0090).

It is said beside the name and never instead of one: `Cue.street_name` stays None.
"""

from __future__ import annotations

import math
from collections.abc import Collection
from typing import TYPE_CHECKING, Any, NamedTuple

import numpy as np

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.frames import frame_tags
from longrun.core.geo.projections import local_crs, transformer_to
from longrun.core.geo.segments import corridor
from longrun.core.models.geometry import Route
from longrun.core.models.routing import UNNAMED_STREET, CueSheet, flag_ambiguity

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.base import LayerStore

#: How far a street may be from the path that runs beside it: a six-lane road's half width,
#: a verge and the sidewalk.
BESIDE_M = 30.0

#: How far a way may be from the line and still be the one it is on.
_ON_M = 6.0

#: How nearly parallel "beside" is, and how far on from a turn the way is looked at.
_PARALLEL_DEG = 25.0
_LOOK_AHEAD_M = 40.0

_TAGS = ("way_id", "highway", "footway", "path", "service", "name", "bicycle", "foot", "crossing")

_STREETS = frozenset(
    {
        "trunk",
        "primary",
        "secondary",
        "tertiary",
        "unclassified",
        "residential",
        "living_street",
    }
)

_KINDS = {
    "footway": "footpath",
    "path": "path",
    "pedestrian": "pedestrian street",
    "cycleway": "cycle path",
    "steps": "steps",
    "track": "track",
    "bridleway": "bridleway",
    "corridor": "indoor corridor",
}
_FOOTWAYS = {"sidewalk": "sidewalk", "crossing": "crossing", "access_aisle": "footpath"}
_SERVICES = {"driveway": "driveway", "alley": "alley", "parking_aisle": "parking lot"}


def way_kind(tags: dict[str, Any]) -> str | None:
    """What a way looks like to somebody standing on it, or None when the map does not say."""
    highway = str(tags.get("highway") or "").strip().lower()
    if highway in ("footway", "path", "cycleway"):
        kind = _FOOTWAYS.get(str(tags.get("footway") or tags.get("path") or "").strip().lower())
        if kind is not None:
            return kind
    if highway == "service":
        return _SERVICES.get(str(tags.get("service") or "").strip().lower(), "service road")
    if highway.removesuffix("_link") in _STREETS or highway == "motorway_link":
        return "ramp" if highway.endswith("_link") else UNNAMED_STREET
    return _KINDS.get(highway)


class _Leg(NamedTuple):
    x: float
    y: float
    bearing: float


def describe_ways(route: Route, sheet: CueSheet, layers: LayerStore | None) -> CueSheet:
    """The sheet with `way` filled in for every turn onto a way that has no name.

    Unchanged where there is no ways layer to read: an unnamed way is then still that.
    """
    wanted = [i for i, cue in enumerate(sheet.cues) if _is_unnamed(cue)]
    if layers is None or not wanted or len(route.points) < 2:
        return sheet
    try:
        frame = layers.ways_in_corridor(corridor(route, buffer_m=BESIDE_M))
    except (LayerNotFound, FileNotFoundError):
        return sheet
    if len(frame) == 0:
        return sheet
    ways = _Ways(route, frame)
    cues = list(sheet.cues)
    for index in wanted:
        cue = cues[index]
        said = ways.describe(cue.cum_dist_m, cue.distance_m)
        if said is not None:
            cues[index] = cue.model_copy(update={"way": said})
    return sheet.model_copy(update={"cues": flag_ambiguity(cues)})


def _is_unnamed(cue: Any) -> bool:
    return cue.street_name is None and not cue.manoeuvre.startswith("arrive")


class _Ways:
    """The ways along a route, in its own metres."""

    def __init__(self, route: Route, frame: Any) -> None:
        import shapely

        crs = local_crs(route)
        self._tags = frame_tags(frame, only=_TAGS)
        self._lines = shapely.transform(
            frame.geometry.to_numpy(), transformer_to(crs).transform, interleaved=False
        )
        self._tree = shapely.STRtree(self._lines)
        self._marks = np.array([p.cum_dist_m for p in route.points])
        self._xs, self._ys = (
            np.asarray(each)
            for each in transformer_to(crs).transform(
                [p.lon for p in route.points], [p.lat for p in route.points]
            )
        )
        self._way_ids = [p.way_id for p in route.points]

    def describe(self, at_m: float, length_m: float) -> str | None:
        """What the line is on just after a turn at `at_m` that holds for `length_m`."""
        ahead = at_m + min(length_m / 2.0, _LOOK_AHEAD_M)
        leg = self._leg(ahead)
        own = self._under(leg, ahead)
        if own is None:
            return None
        kind = way_kind(self._tags[own])
        if kind is None:
            return None
        if kind == "crossing":
            street = self._crossed(own, leg)
            return f"crossing of {street}" if street else kind
        if kind in (UNNAMED_STREET, "ramp", "indoor corridor"):
            return kind
        street = self._beside(leg)
        return f"{kind} along {street}" if street else kind

    def _leg(self, at_m: float) -> _Leg:
        a, x, b = (max(at_m - 5.0, 0.0), at_m, at_m + 5.0)
        xs, ys = (np.interp([a, x, b], self._marks, each) for each in (self._xs, self._ys))
        return _Leg(float(xs[1]), float(ys[1]), math.atan2(ys[2] - ys[0], xs[2] - xs[0]))

    def _near(self, leg: _Leg, within_m: float) -> list[tuple[float, int]]:
        from shapely import Point

        here = Point(leg.x, leg.y)
        found = self._tree.query(here, predicate="dwithin", distance=within_m)
        return sorted((float(self._lines[i].distance(here)), int(i)) for i in found)

    def _under(self, leg: _Leg, at_m: float) -> int | None:
        """The row the line is on: the router's own answer when the point carries one."""
        near = self._near(leg, _ON_M)
        point = min(int(np.searchsorted(self._marks, at_m, side="right")) - 1, len(self._marks) - 1)
        way_id = self._way_ids[max(point, 0)]
        for _, row in near:
            if way_id is not None and self._tags[row].get("way_id") == way_id:
                return row
        return next((row for _, row in near if self._parallel(row, leg)), None)

    def _beside(self, leg: _Leg) -> str | None:
        return next(
            (
                str(self._tags[row]["name"])
                for _, row in self._near(leg, BESIDE_M)
                if self._is_named_street(row) and self._parallel(row, leg)
            ),
            None,
        )

    def _crossed(self, own: int, leg: _Leg) -> str | None:
        """The named street this way meets, rather than one it only runs near."""
        way = self._lines[own]
        return next(
            (
                str(self._tags[row]["name"])
                for _, row in self._near(leg, BESIDE_M)
                if self._is_named_street(row) and self._lines[row].intersects(way)
            ),
            None,
        )

    def _is_named_street(self, row: int) -> bool:
        tags = self._tags[row]
        return bool(tags.get("name")) and _is_one_of(tags.get("highway"), _STREETS)

    def _parallel(self, row: int, leg: _Leg) -> bool:
        from shapely import Point

        line = self._lines[row]
        if line.geom_type != "LineString" or line.length == 0:
            return False
        at = line.project(Point(leg.x, leg.y))
        a, b = line.interpolate(max(at - 5.0, 0.0)), line.interpolate(min(at + 5.0, line.length))
        turn = math.degrees(math.atan2(b.y - a.y, b.x - a.x) - leg.bearing) % 180.0
        return min(turn, 180.0 - turn) <= _PARALLEL_DEG


def _is_one_of(value: Any, allowed: Collection[str]) -> bool:
    return str(value or "").strip().lower() in allowed


__all__ = ["BESIDE_M", "describe_ways", "way_kind"]
