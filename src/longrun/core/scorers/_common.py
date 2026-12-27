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
from longrun.core.geo.unmoved import UNMOVED_M, Span, joined
from longrun.core.models.context import once_a_pass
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


def route_frame(route: Route, ctx: ScorerContext) -> RouteFrame:
    """The line in its own metres, drawn once a pass for all who measure along it."""
    return once_a_pass(ctx, route, RouteFrame, lambda: RouteFrame(route))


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


#: How near the line has to go by a place on it to be passing it again. Two drawings of one
#: street differ by less.
PLACE_M = UNMOVED_M


class RouteFrame:
    """The route in its own metric CRS: distance *along* it, and distance *to* it.

    Both queries are needed by half the scorers here — a crossing has to be placed at a
    kilometre mark, an amenity has to be shown to be beside the route rather than merely
    inside its bounding box — and neither may be computed in degrees (scope 4.1).

    Distances along are rescaled onto the route's own `cum_dist_m`, which is haversine, so
    a located point lands in the same coordinate the segments are indexed by.
    """

    def __init__(self, route: Route) -> None:
        import shapely

        to_local = transformer_to(local_crs(route))
        xs, ys = to_local.transform([p.lon for p in route.points], [p.lat for p in route.points])
        self._to_local = to_local
        self.line = LineString(list(zip(xs, ys, strict=True)))
        self.length_m = route.length_m
        #: The edges a router drew. A way id belongs to the edge that leaves its point.
        self._drawn = np.array([point.way_id is not None for point in route.points[:-1]])
        self._all_drawn, self._any_drawn = bool(self._drawn.all()), bool(self._drawn.any())
        self._scale = self.length_m / self.line.length if self.line.length > 0 else 1.0
        #: Each point of the route in metres east and north, and how far along it is.
        self.xy = np.column_stack([xs, ys])
        self.cum = [point.cum_dist_m for point in route.points]
        self._from, self._step = self.xy[:-1], np.diff(self.xy, axis=0)
        self._lengths = np.hypot(self._step[:, 0], self._step[:, 1])
        self._step_sq = np.where(self._lengths > 0, self._lengths**2, 1.0)
        self._marks = np.concatenate([[0.0], np.cumsum(self._lengths)[:-1]])
        self._edges = shapely.linestrings(np.stack([self.xy[:-1], self.xy[1:]], axis=1))
        self._tree = shapely.STRtree(self._edges)
        self._cum_m = np.asarray(self.cum, dtype=float)

    def goes_near(self, geometries: Any, within_m: float) -> Any:
        """Which of these WGS84 points the route may come within `within_m` of, as one array.

        Never without one that it does: a strip along 100 km has thousands of car parks and
        signals, `passes` and `going_by` ask of each, and nearly all of them are no (ADR 0129).
        """
        import shapely

        out = np.zeros(len(geometries), dtype=bool)
        points = np.asarray(geometries, dtype=object)
        some = np.flatnonzero(~(shapely.is_missing(points) | shapely.is_empty(points)))
        if some.size:
            places = shapely.points(
                *self._to_local.transform(shapely.get_x(points[some]), shapely.get_y(points[some]))
            )
            near = self._tree.query(places, predicate="dwithin", distance=within_m + 1.0)[0]
            out[some[np.unique(near)]] = True
        return out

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
        return self.all_passes([lon], [lat], within_m)[0]

    def all_passes(
        self, lons: Sequence[float], lats: Sequence[float], within_m: float
    ) -> list[list[tuple[float, float]]]:
        """`passes` of many points at once: a city has thousands of places beside a long line."""
        import shapely

        out: list[list[tuple[float, float]]] = [[] for _ in lons]
        if not out:
            return out
        x, y = self._to_local.transform(np.asarray(lons, float), np.asarray(lats, float))
        here = np.column_stack([x, y])
        # The index says which edges are worth measuring, a hair wider than asked: what is near
        # is decided below, by the measure there has always been.
        reach = within_m + 0.01
        which, at = self._tree.query(shapely.box(x - reach, y - reach, x + reach, y + reach))
        in_order = np.lexsort((at, which))
        which, at = which[in_order], at[in_order]
        begins, step = self._from[at], self._step[at]
        off = here[which] - begins
        along = np.clip(np.einsum("ij,ij->i", off, step) / self._step_sq[at], 0.0, 1.0)
        offsets = np.hypot(*(begins + along[:, None] * step - here[which]).T)
        close = offsets <= within_m
        if not close.any():
            return out
        which, near, along, offsets = which[close], at[close], along[close], offsets[close]
        marks = (self._marks[near] + along * self._lengths[near]) * self._scale
        breaks = np.nonzero((np.diff(which) != 0) | (np.diff(marks) > PASS_GAP_M))[0] + 1
        starts = np.concatenate([[0], breaks])
        for start, end in zip(starts.tolist(), [*breaks.tolist(), near.size], strict=True):
            best = start + int(np.argmin(offsets[start:end]))
            out[int(which[start])].append((float(marks[best]), float(offsets[best])))
        return out

    def meets_at_a_node(self, geometry: Any, lon: float, lat: float) -> bool | None:
        """Whether a way that crosses the line there joins it, or passes over or under it.

        Two OSM ways that meet at grade share a node and two that do not have none in common,
        whatever either is tagged - and a line the router drew is made of those ways, so its
        crossings can be asked exactly. Of 135 crossings on a drawn 88 km loop every real one
        was within 0.32 m of a node and every underpass was metres from one; seven of those
        carried no bridge, tunnel or layer tag and were reported as walking across an
        interstate (ADR 0090). None where nobody drew the line on the map: a GPS trace crosses
        a road wherever it was standing, and only the tags can say. That is asked of the place and
        not of the line: a stretch put in at km 49 made an underpass at km 18 a motorway to walk
        across.
        """
        return self.node_at(self.local(geometry), *self._to_local.transform(lon, lat))

    def node_at(self, line: Any, x: float, y: float) -> bool | None:
        """`meets_at_a_node`, for a line and a place in the route's own metres."""
        import shapely

        if not self._any_drawn or not (self._all_drawn or self._drawn_at(x, y)):
            return None
        return bool(
            np.min(np.hypot(*(shapely.get_coordinates(line) - [x, y]).T), initial=np.inf)
            <= SAME_NODE_M
        )

    def _drawn_at(self, x: float, y: float) -> bool:
        """Whether every edge of the line at this place is one a router drew."""
        here = Point(x, y)
        at = self._tree.query(here, predicate="dwithin", distance=SAME_NODE_M)
        return bool(self._drawn[at if at.size else self._tree.nearest(here)].all())

    def going_by(self, lon: float, lat: float, within_m: float) -> list[float]:
        """`locate`, once for each time the route comes within `within_m` of the place."""
        import shapely

        point = Point(*self._to_local.transform(lon, lat))
        at = self._edges_within(point, within_m)
        if not at.size:
            return []
        edges = self._edges[at]
        cums = self._cum_on(at, shapely.line_locate_point(edges, point, normalized=True))
        near = list(zip(shapely.distance(edges, point).tolist(), cums.tolist(), strict=True))
        turns = self.xy[at[1:]] - [point.x, point.y]
        if (np.diff(at) == 1).all() and (np.hypot(*turns.T) <= within_m).all():
            # In reach from the first of these edges to the last, with no corner outside: once.
            return [min(near)[1]]
        # The circle `_beside` draws has corners, and a line just within reach can miss it.
        passes = self.beside_local(point, within_m * 1.02)
        each = ([one for one in near if a - 0.1 <= one[1] <= b + 0.1] for a, b in passes)
        return [min(found)[1] for found in each if found]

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

    def beside(self, geometry: dict[str, Any], within_m: float) -> tuple[Span, ...]:
        """Every stretch of the route within `within_m` of a GeoJSON geometry, in order.

        Asked of each edge of the line, because a line that runs back over itself is one line to
        an intersection, and both ways are run. Inside an area is within it. Distances are the
        route's own `cum_dist_m`, point by point.
        """
        return self.beside_local(self.local_shape(geometry), within_m)

    def _edges_within(self, shape: Any, within_m: float) -> Any:
        """The route's edges that come so near a shape, in the order they are run.

        From an index: a city has thousands of signals beside a long line, and measuring every
        edge for each was about half of what `crossings` cost at 80 km.
        """
        return np.sort(self._tree.query(shape, predicate="dwithin", distance=within_m))

    def _cum_on(self, edges: Any, parts: Any) -> Any:
        """The route's metres that share of the way along each of these edges."""
        start = self._cum_m[edges]
        return start + parts * (self._cum_m[edges + 1] - start)

    def beside_local(self, shape: Any, within_m: float) -> tuple[Span, ...]:
        """The same, of a shape already in the route's own metres."""
        from longrun.core.geo.around import around

        if shape is None or shape.is_empty:
            return ()
        at = self._edges_within(shape, within_m)
        return self._spans(at, *self._cut(at, around(shape, within_m)))

    def inside(self, shape: Any) -> tuple[Span, ...]:
        """Every stretch of the route inside an area in the route's own metres, in order.

        Not one that only touches it or runs along its edge: a promenade is often drawn on the
        line a beach ends at.
        """
        import shapely

        at = self._edges_within(shape, 0.0)
        parts, which = self._cut(at, shape)
        long = shapely.length(parts) > 0.0
        parts, which = parts[long], which[long]
        middles = shapely.line_interpolate_point(parts, 0.5, normalized=True)
        within = shapely.contains_properly(shape, middles)
        return self._spans(at, parts[within], which[within])

    def _cut(self, edges: Any, ground: Any) -> tuple[Any, Any]:
        """The parts of these edges that are on some ground, and which edge each is of."""
        import shapely

        parts, which = shapely.get_parts(
            shapely.intersection(self._edges[edges], ground), return_index=True
        )
        some = ~shapely.is_empty(parts)
        return parts[some], which[some]

    def _spans(self, at: Any, parts: Any, which: Any) -> tuple[Span, ...]:
        import shapely

        edges = at[which]
        # Where an edge only touches the shape the part is a point, which is both its ends.
        dot = shapely.get_type_id(parts) == shapely.GeometryType.POINT
        ends = [
            shapely.line_locate_point(
                self._edges[edges],
                np.where(dot, parts, shapely.get_point(parts, i)),
                normalized=True,
            )
            for i in (0, -1)
        ]
        first = self._cum_on(edges, np.minimum(*ends))
        last = self._cum_on(edges, np.maximum(*ends))
        spans = list(zip(first.tolist(), last.tolist(), strict=True))
        return tuple((float(a), float(b)) for a, b in joined(spans))

    def ground(self, geometry: dict[str, Any], within_m: float, cum_m: float) -> tuple[Span, ...]:
        """`beside`, or the one place already found when the geometry cannot be drawn."""
        return self.beside(geometry, within_m) or ((cum_m, cum_m),)

    def ground_at(self, lon: float, lat: float, within_m: float = PLACE_M) -> tuple[Span, ...]:
        """`beside` for one place: a few metres of the line each time it goes by."""
        return self.beside({"type": "Point", "coordinates": [lon, lat]}, within_m)

    def visit(self, lon: float, lat: float, cum_m: float, within_m: float) -> tuple[Span, ...]:
        """`ground_at` for the one time by a place that `passes` put at `cum_m`."""
        visits: list[list[Span]] = []
        for span in self.ground_at(lon, lat, within_m):
            if visits and span[0] - visits[-1][-1][1] <= PASS_GAP_M:
                visits[-1].append(span)
            else:
                visits.append([span])
        here = [v for v in visits if v[0][0] - within_m <= cum_m <= v[-1][1] + within_m]
        return tuple(here[0]) if here else ((cum_m, cum_m),)

    def passes_at(self, x: float, y: float, within_m: float = PLACE_M) -> tuple[Span, ...]:
        """`ground_at`, for a place in the route's own metres."""
        return self.beside_local(Point(x, y), within_m)

    def stretch(self, from_m: float, to_m: float) -> LineString:
        """The line between two distances along it, in the route's own metres."""
        low, high = max(from_m, 0.0), min(to_m, float(self._cum_m[-1]))
        between = self.xy[(self._cum_m > low) & (self._cum_m < high)]
        ends = [
            [float(np.interp(at, self._cum_m, self.xy[:, i])) for i in (0, 1)] for at in (low, high)
        ]
        return LineString([ends[0], *between.tolist(), ends[1]])

    def local(self, geometry: Any) -> Any:
        """A WGS84 shape in the route's own metres, flat."""
        import shapely

        return shapely.transform(
            shapely.force_2d(geometry),
            lambda points: np.column_stack(self._to_local.transform(points[:, 0], points[:, 1])),
        )

    def local_shape(self, geometry: dict[str, Any]) -> Any:
        import shapely

        try:
            return shapely.make_valid(self.local(shapely.geometry.shape(geometry)))
        except (AttributeError, KeyError, TypeError, ValueError, shapely.errors.ShapelyError):
            return None  # what a feed calls a geometry is not always one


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
    "PLACE_M",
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
