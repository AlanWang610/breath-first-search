"""Plumbing every scorer in this package shares (scope 4.1, 7.2).

Extracted from `hostility.py`, which carried it while this package had six modules and
said so: *"they are the first thing that should move when a `core/scorers/_common.py` is
allowed to exist."* The scope 7.4 environment scorers are the seventh through twelfth, so
it now exists.

Nothing here decides anything. It is the two joins every scorer needs before it can
measure — OSM tags for the way a segment lies on, and the route in a metric CRS so a point
feature can be placed at a kilometre mark — plus the vocabulary they agree on for "the
whole route" and "we could not tell".

Private by name because it is an internal contract between the scorers, not an API: a
caller outside this package that needs a route frame wants `core.geo`, not this.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

import numpy as np
from shapely import make_valid
from shapely.geometry import LineString, Point, shape
from shapely.ops import nearest_points, transform

from longrun.core.data.frames import frame_tags, tagged_rows
from longrun.core.geo.projections import local_crs, transformer_to
from longrun.core.geo.segments import DEFAULT_CORRIDOR_BUFFER_M, corridor
from longrun.core.models.geometry import Route, Segment

# Re-exported: they moved beside `lts_from_tags` when a way's LTS inputs got one reader
# (`lts_for_way`, M18), and `regions/lts.py` and the tests still name them here.
from longrun.core.routing.lts import AADT_COLUMNS, aadt_of

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Sequence
    from datetime import datetime

    from longrun.core.models.context import ScorerContext


#: The layer every tag-reading scorer opens.
WAYS_LAYER = "ways"

#: Column carrying the OSM way id in a `ways` frame; the join key to `Segment.way_id`.
WAY_ID_COLUMN = "way_id"

#: `SegmentMeasurement.segment_id` for the one row describing the whole route. Route
#: totals ("fraction of length at LTS >= 3", scope 7.1) have no segment to live on, and
#: real segment ids are `s00000`-shaped, so this cannot collide with one.
ROUTE_SUMMARY_ID = "route"

#: Confidence for a segment whose way is not in the layer at all. Not zero: we still know
#: where the segment is, only nothing about what it is made of.
UNKNOWN_WAY_CONFIDENCE = 0.3


#: How close a computed crossing point must be to the line to be on it. The point came from
#: intersecting the same line in degrees, so this absorbs a projection and nothing else.
ON_LINE_M = 2.0

#: How far a crossing may be from a node of the way it crosses and still be that node: the
#: router rounds its line to six decimal places and the map to seven.
SAME_NODE_M = 1.0

#: Lines of one road or railway this close together along the route are crossed as one: the
#: two carriageways of a divided road, the tracks of a yard throat.
ONE_CROSSING_M = 40.0

#: Running between two visits to one place before they are two (see `RouteFrame.passes`).
PASS_GAP_M = 500.0


def row_tags(row: Any) -> dict[str, Any]:
    """One GeoDataFrame row as an OSM tag dict, with geometry and nulls dropped.

    Nulls are dropped rather than carried as None so that `tags.get("sidewalk")` means
    "this way has no sidewalk tag" — which `has_sidewalk` reads as *unknown* — instead of
    a NaN that a later truthiness test would read as a value (scope 12).
    """
    tags: dict[str, Any] = {}
    for key, value in row.items():
        if key == "geometry" or value is None:
            continue
        try:
            if bool(value != value):  # NaN and pandas NA are not equal to themselves
                continue
        except (TypeError, ValueError):  # pragma: no cover - exotic array-valued cell
            pass
        tags[key] = value
    return tags


def frame_tags_by_way(frame: Any) -> dict[int, dict[str, Any]]:
    """Index an already-fetched ways frame by way id."""
    by_way: dict[int, dict[str, Any]] = {}
    if len(frame) == 0 or WAY_ID_COLUMN not in frame.columns:
        return by_way
    for tags in frame_tags(frame):
        try:
            by_way[int(tags[WAY_ID_COLUMN])] = tags
        except (KeyError, TypeError, ValueError):
            continue
    return by_way


#: The last few corridors' tags per layer store. Six scorers read the same corridor in one
#: pass, and the tags they share are read and never written.
_BY_WAY: WeakKeyDictionary[Any, OrderedDict[Any, dict[int, dict[str, Any]]]] = WeakKeyDictionary()
_BY_WAY_KEPT = 3


def way_tags_in_corridor(
    route: Route, ctx: ScorerContext, buffer_m: float = DEFAULT_CORRIDOR_BUFFER_M
) -> dict[int, dict[str, Any]]:
    """Tags of every way in the route corridor, keyed by way id.

    Raises `LayerNotFound` when the layer is absent; callers turn that into an
    `unavailable()` result rather than letting it escape (scope 3.6).
    """
    box = corridor(route, buffer_m=buffer_m)
    held = _BY_WAY.setdefault(ctx.layers, OrderedDict())
    if box not in held:
        held[box] = frame_tags_by_way(ctx.layers.ways_in_corridor(box))
        while len(held) > _BY_WAY_KEPT:
            held.popitem(last=False)
    return held[box]


def segment_tags(segment: Segment, by_way: dict[int, dict[str, Any]]) -> dict[str, Any] | None:
    """The tags of the way a segment lies on, or None when they are not known.

    None is a third answer, distinct from an empty tag dict: an unmatched segment has told
    us nothing, and every caller lowers confidence rather than assuming defaults.
    """
    if segment.way_id is None:
        return None
    return by_way.get(int(segment.way_id))


class RouteFrame:
    """The route in its own metric CRS: distance *along* it, and distance *to* it.

    Both queries are needed by half the scorers here — a crossing has to be placed at a
    kilometre mark, an amenity has to be shown to be beside the route rather than merely
    inside its bounding box — and neither may be computed in degrees (scope 4.1).

    Distances along are rescaled onto the route's own `cum_dist_m`, which is haversine, so
    a located point lands in the same coordinate the segments are indexed by.
    """

    def __init__(self, route: Route) -> None:
        to_local = transformer_to(local_crs(route))
        xs, ys = to_local.transform([p.lon for p in route.points], [p.lat for p in route.points])
        self._to_local = to_local
        self.line = LineString(list(zip(xs, ys, strict=True)))
        self.length_m = route.length_m
        self._drawn = all(point.way_id is not None for point in route.points)
        self._scale = self.length_m / self.line.length if self.line.length > 0 else 1.0
        at = np.column_stack([xs, ys])
        self._from, self._step = at[:-1], np.diff(at, axis=0)
        self._lengths = np.hypot(self._step[:, 0], self._step[:, 1])
        self._step_sq = np.where(self._lengths > 0, self._lengths**2, 1.0)
        self._marks = np.concatenate([[0.0], np.cumsum(self._lengths)[:-1]])

    def locate(self, lon: float, lat: float) -> tuple[float, float]:
        """`(cum_dist_m of the nearest point on the route, perpendicular distance in m)`."""
        x, y = self._to_local.transform(lon, lat)
        point = Point(x, y)
        return self.line.project(point) * self._scale, self.line.distance(point)

    def passes(self, lon: float, lat: float, within_m: float) -> list[tuple[float, float]]:
        """Every time the route comes within `within_m` of a point, as `locate` pairs.

        `locate` answers with the one nearest place, and a long run is rarely that simple: an
        out-and-back meets each fountain twice, and a loop's first and last kilometres are
        often one street. Placed once, the second pass read as a stretch with no water and a
        dry gap was reported over a tap the runner stands beside (ADR 0090). One pass is a
        run of the line inside the radius; two that are less than `PASS_GAP_M` of running
        apart are one visit, or a bend beside a tap would count it twice.
        """
        x, y = self._to_local.transform(lon, lat)
        here = np.array([x, y])
        along = np.clip(
            np.einsum("ij,ij->i", here - self._from, self._step) / self._step_sq, 0.0, 1.0
        )
        offsets = np.hypot(*(self._from + along[:, None] * self._step - here).T)
        near = np.nonzero(offsets <= within_m)[0]
        if near.size == 0:
            return []
        marks = (self._marks[near] + along[near] * self._lengths[near]) * self._scale
        breaks = np.nonzero(np.diff(marks) > PASS_GAP_M)[0] + 1
        found = []
        for run in np.split(np.arange(near.size), breaks):
            best = run[np.argmin(offsets[near[run]])]
            found.append((float(marks[best]), float(offsets[near[best]])))
        return found

    def meets_at_a_node(self, geometry: Any, lon: float, lat: float) -> bool | None:
        """Whether a way that crosses the line there joins it, or passes over or under it.

        Two OSM ways that meet at grade share a node and two that do not have none in common,
        whatever either is tagged - and a line the router drew is made of those ways, so its
        crossings can be asked exactly. Of 135 crossings on a drawn 88 km loop every real one
        was within 0.32 m of a node and every underpass was metres from one; seven of those
        carried no bridge, tunnel or layer tag and were reported as walking across an
        interstate (ADR 0090). None for a line nobody drew on the map: a GPS trace crosses a
        road wherever it was standing, and only the tags can say.
        """
        if not self._drawn:
            return None
        here = self._to_local.transform(lon, lat)
        nodes = np.concatenate(
            [np.asarray(part.coords)[:, :2] for part in getattr(geometry, "geoms", [geometry])]
        )
        xs, ys = self._to_local.transform(nodes[:, 0], nodes[:, 1])
        return bool(np.min(np.hypot(xs - here[0], ys - here[1])) <= SAME_NODE_M)

    def locate_path(self, coords: list[tuple[float, float]]) -> tuple[float, float]:
        """The same, for a whole (lon, lat) path rather than one point.

        Not a loop over `locate`, and the difference is not an optimisation. A street
        crossing the route at right angles has its nearest approach *between* its vertices -
        at the crossing itself - so a vertex-wise minimum reports the distance to its
        endpoints and concludes the two do not meet. A cross-street 200 m long would read as
        200 m away from a route it physically intersects.
        """
        if not coords:
            return 0.0, float("inf")
        if len(coords) == 1:
            return self.locate(*coords[0])
        xs, ys = self._to_local.transform([c[0] for c in coords], [c[1] for c in coords])
        other = LineString(list(zip(xs, ys, strict=True)))
        offset_m = self.line.distance(other)
        near_route, _ = nearest_points(self.line, other)
        return self.line.project(near_route) * self._scale, offset_m

    def locate_geometry(self, geometry: dict[str, Any]) -> tuple[float, float]:
        """The same, for a GeoJSON geometry of any type (ADR 0077).

        `locate_path` is given a geometry's vertices as one line, which is wrong twice for
        anything but a plain line. An **area** has an inside: a route wholly within a
        closed forest is kilometres from the closure's edge and was measured as that far
        from the closure. And the parts of a multi-part line are not joined, so the segment
        that flattening drew between them closed ground nobody closed.

        An area the route enters is placed where it first does, at offset 0. A geometry
        shapely will not build is placed by its vertices, as before.
        """
        coords = vertices(geometry)
        if len(coords) < 2:
            return self.locate_path(coords)
        try:
            other = make_valid(transform(self._to_local.transform, shape(geometry)))
            offset_m = self.line.distance(other)
            if other.is_empty or not math.isfinite(offset_m):
                return self.locate_path(coords)
            if offset_m == 0.0 and other.area > 0.0:
                inside = self.line.intersection(other)
                cum_m = min(self.line.project(Point(c)) for c in _points_of(inside))
            else:
                cum_m = self.line.project(nearest_points(self.line, other)[0])
        except Exception:  # noqa: BLE001 - a feed's odd geometry is not a broken plan
            return self.locate_path(coords)
        return cum_m * self._scale, offset_m


def vertices(geometry: dict[str, Any]) -> list[tuple[float, float]]:
    """Every (lon, lat) in a GeoJSON geometry, flattened. Type-agnostic by design: a feed
    that switches LineString for MultiLineString between releases must not go silent."""
    out: list[tuple[float, float]] = []

    def walk(node: Any) -> None:
        if isinstance(node, (list, tuple)):
            if len(node) >= 2 and all(isinstance(v, (int, float)) for v in node[:2]):
                out.append((float(node[0]), float(node[1])))
                return
            for child in node:
                walk(child)

    walk(geometry.get("coordinates"))
    return out


def _points_of(geometry: Any) -> list[tuple[float, ...]]:
    """The vertices of a line, a point, or a collection of them."""
    parts = getattr(geometry, "geoms", None)
    if parts is not None:
        return [point for part in parts for point in _points_of(part)]
    return list(geometry.coords)


def eta_at(route: Route, etas: Sequence[datetime], cum_m: float) -> datetime:
    """When the runner reaches this distance along the route, at the nearest route point."""
    points = route.points
    after = bisect_left(points, cum_m, key=lambda p: p.cum_dist_m)
    near = range(max(0, after - 1), min(len(points), after + 1))
    index = min(near, key=lambda i: abs(points[i].cum_dist_m - cum_m))
    return etas[min(index, len(etas) - 1)]


def segment_at(segments: list[Segment], cum_m: float) -> Segment | None:
    """The segment containing a distance-along-route, or None when it falls outside."""
    if not segments:
        return None
    index = bisect_right(segments, cum_m, key=lambda s: s.cum_end_m)
    if index < len(segments):
        return segments[index]
    last = segments[-1]
    return last if cum_m <= last.cum_end_m + 1.0 else None


__all__ = [
    "AADT_COLUMNS",
    "ONE_CROSSING_M",
    "ON_LINE_M",
    "ROUTE_SUMMARY_ID",
    "UNKNOWN_WAY_CONFIDENCE",
    "WAYS_LAYER",
    "WAY_ID_COLUMN",
    "RouteFrame",
    "aadt_of",
    "eta_at",
    "frame_tags",
    "frame_tags_by_way",
    "row_tags",
    "segment_at",
    "segment_tags",
    "tagged_rows",
    "vertices",
    "way_tags_in_corridor",
]
