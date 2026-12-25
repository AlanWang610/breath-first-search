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

from typing import TYPE_CHECKING, Any

from shapely.geometry import LineString, Point
from shapely.ops import nearest_points

from longrun.core.geo.projections import local_crs, transformer_to
from longrun.core.geo.segments import DEFAULT_CORRIDOR_BUFFER_M, corridor
from longrun.core.geo.unmoved import UNMOVED_M, Span, joined
from longrun.core.models.geometry import Route, Segment

# Re-exported: they moved beside `lts_from_tags` when a way's LTS inputs got one reader
# (`lts_for_way`, M18), and `regions/lts.py` and the tests still name them here.
from longrun.core.routing.lts import AADT_COLUMNS, aadt_of

if TYPE_CHECKING:  # pragma: no cover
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
    for _, row in frame.iterrows():
        try:
            way_id = int(row[WAY_ID_COLUMN])
        except (TypeError, ValueError):
            continue
        by_way[way_id] = row_tags(row)
    return by_way


def way_tags_in_corridor(
    route: Route, ctx: ScorerContext, buffer_m: float = DEFAULT_CORRIDOR_BUFFER_M
) -> dict[int, dict[str, Any]]:
    """Tags of every way in the route corridor, keyed by way id.

    Raises `LayerNotFound` when the layer is absent; callers turn that into an
    `unavailable()` result rather than letting it escape (scope 3.6).
    """
    return frame_tags_by_way(ctx.layers.ways_in_corridor(corridor(route, buffer_m=buffer_m)))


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
        import numpy as np
        import shapely

        to_local = transformer_to(local_crs(route))
        xs, ys = to_local.transform([p.lon for p in route.points], [p.lat for p in route.points])
        self._to_local = to_local
        self.line = LineString(list(zip(xs, ys, strict=True)))
        self.length_m = route.length_m
        self._scale = self.length_m / self.line.length if self.line.length > 0 else 1.0
        #: Each point of the route in metres east and north, and how far along it is.
        self.xy = np.column_stack([xs, ys])
        self.cum = [point.cum_dist_m for point in route.points]
        self._edges = shapely.linestrings(np.stack([self.xy[:-1], self.xy[1:]], axis=1))

    def locate(self, lon: float, lat: float) -> tuple[float, float]:
        """`(cum_dist_m of the nearest point on the route, perpendicular distance in m)`."""
        x, y = self._to_local.transform(lon, lat)
        point = Point(x, y)
        return self.line.project(point) * self._scale, self.line.distance(point)

    def going_by(self, lon: float, lat: float, within_m: float) -> list[float]:
        """`locate`, once for each time the route comes within `within_m` of the place."""
        import numpy as np
        import shapely

        point = Point(*self._to_local.transform(lon, lat))
        near = []
        for edge in np.flatnonzero(shapely.dwithin(self._edges, point, within_m)):
            part = self._edges[edge].project(point, normalized=True)
            cum_m = float(self.cum[edge] + part * (self.cum[edge + 1] - self.cum[edge]))
            near.append((self._edges[edge].distance(point), cum_m))
        if not near:
            return []
        # The circle `_beside` draws has corners, and a line just within reach can miss it.
        passes = self._beside(point, within_m * 1.02)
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

    def beside(self, geometry: dict[str, Any], within_m: float) -> tuple[Span, ...]:
        """Every stretch of the route within `within_m` of a GeoJSON geometry, in order.

        Asked of each edge of the line, because a line that runs back over itself is one line to
        an intersection, and both ways are run. Inside an area is within it. Distances are the
        route's own `cum_dist_m`, point by point.
        """
        return self._beside(self._local_shape(geometry), within_m)

    def _beside(self, shape: Any, within_m: float) -> tuple[Span, ...]:
        import numpy as np
        import shapely

        if shape is None or shape.is_empty:
            return ()
        at = np.flatnonzero(shapely.dwithin(self._edges, shape, within_m))
        parts, which = shapely.get_parts(
            shapely.intersection(self._edges[at], shape.buffer(within_m)), return_index=True
        )
        spans = []
        for part, edge in zip(parts, at[which], strict=True):
            if part.is_empty:
                continue
            line, start, end = self._edges[edge], self.cum[edge], self.cum[edge + 1]
            ends = [
                line.project(Point(c), normalized=True) for c in (part.coords[0], part.coords[-1])
            ]
            spans.append((start + min(ends) * (end - start), start + max(ends) * (end - start)))
        return tuple((float(a), float(b)) for a, b in joined(spans))

    def ground(self, geometry: dict[str, Any], within_m: float, cum_m: float) -> tuple[Span, ...]:
        """`beside`, or the one place already found when the geometry cannot be drawn."""
        return self.beside(geometry, within_m) or ((cum_m, cum_m),)

    def passes(self, lon: float, lat: float, within_m: float = PLACE_M) -> tuple[Span, ...]:
        """`beside` for one place: a few metres of the line each time it goes by."""
        return self.beside({"type": "Point", "coordinates": [lon, lat]}, within_m)

    def passes_at(self, x: float, y: float, within_m: float = PLACE_M) -> tuple[Span, ...]:
        """`passes`, for a place in the route's own metres."""
        return self._beside(Point(x, y), within_m)

    def local(self, geometry: Any) -> Any:
        """A WGS84 shape in the route's own metres, flat."""
        import numpy as np
        import shapely

        return shapely.transform(
            shapely.force_2d(geometry),
            lambda points: np.column_stack(self._to_local.transform(points[:, 0], points[:, 1])),
        )

    def around(self, geometry: dict[str, Any]) -> bool:
        """Whether the whole route is inside an area, and so near no part of its edge."""
        shape = self._local_shape(geometry)
        return shape is not None and shape.area > 0 and bool(shape.contains(self.line))

    def _local_shape(self, geometry: dict[str, Any]) -> Any:
        import shapely

        try:
            return shapely.make_valid(self.local(shapely.geometry.shape(geometry)))
        except (AttributeError, KeyError, TypeError, ValueError, shapely.errors.ShapelyError):
            return None  # what a feed calls a geometry is not always one


def segment_at(segments: list[Segment], cum_m: float) -> Segment | None:
    """The segment containing a distance-along-route, or None when it falls outside."""
    if not segments:
        return None
    for segment in segments:
        if cum_m < segment.cum_end_m:
            return segment
    last = segments[-1]
    return last if cum_m <= last.cum_end_m + 1.0 else None


__all__ = [
    "AADT_COLUMNS",
    "ROUTE_SUMMARY_ID",
    "UNKNOWN_WAY_CONFIDENCE",
    "WAYS_LAYER",
    "WAY_ID_COLUMN",
    "RouteFrame",
    "aadt_of",
    "frame_tags_by_way",
    "row_tags",
    "segment_at",
    "segment_tags",
    "way_tags_in_corridor",
]
