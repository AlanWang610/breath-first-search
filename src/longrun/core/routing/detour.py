"""Turning a flagged span of a route into a request for a different one (scope 8.1 step 6).

Measured against a live GraphHopper on the Bay Area LTS graph before this was written, and
the **control** is what settled the design. Ferry Building to the de Young, 7,695 m:

* via points pinned either side of the span, and nothing else: **7,695 m, diverging from
  the original by 0 m.** The via points sit *on* the route, so the router honours them by
  going exactly where it already went. They move nothing.
* the same via points plus an avoid-area over the span: 8,126 m (+5.6%), diverging by up
  to 325 m, and **no point of the answer inside the avoided box**.

So the avoid-area is the whole mechanism and the via points are the whole constraint: the
area is what makes the route different, and the pins are what stop it from being different
everywhere. Either alone is useless - one returns the original, the other re-plans a route
that was only wrong for 200 m of its length.

Both pieces are plain geometry over a `Route`, so they are testable with no router at all,
which is the same reason `arbitrate.py` takes scored candidates rather than a proposer.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from longrun.core.models.geometry import LatLon, Pin, Route

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.routing.base import CostingModel, Router

#: How far beyond the flagged span the avoid-area reaches. Wide enough that a router
#: cannot clip its corner and call that a detour; narrow enough that it does not also
#: close the parallel street, which is usually the answer.
DETOUR_PAD_M = 60.0

#: How far either side of the span the route is pinned. The pins hold the approach and
#: the exit, so the reroute is local; too small and the avoid-area swallows the pin
#: itself, which makes the request unsatisfiable.
DETOUR_MARGIN_M = 250.0

#: Decimal places the avoid-polygon's coordinates are rounded to before anybody sees them.
#:
#: Six is ~0.11 m at this latitude - far finer than any routing consequence, and seven
#: orders of magnitude coarser than the floating-point noise it exists to absorb.
#:
#: **This is a cache-key fix before it is a tidiness one, and it was found by CI rather
#: than by a test.** GEOS builds this buffer from 87 trigonometric vertices and PROJ
#: transforms every one of them back to WGS84, at 17 significant digits. The polygon goes
#: into `route_body`'s `areas`, `areas` goes inside `custom_model`, and `CachedRouter`
#: hashes `custom_model` into the cache key - so a last-bit difference between the Linux
#: and Windows builds of either library gives the same detour request two different keys.
#: The `loop-bayarea` golden replayed on Windows and missed its own cassette on Linux,
#: which is the M0 lesson exactly: "gates green" had meant "green on my laptop".
#:
#: Rounded here rather than only in the args builder so that the *request* is stable and
#: not merely its key - two platforms now send GraphHopper the same polygon, instead of
#: agreeing about a question they asked differently.
AREA_PRECISION = 6

#: Half the side of the square a shut gate is closed with: more than the router's own rounding.
GATE_M = 1.0


def index_at_distance(route: Route, distance_m: float) -> int:
    """The index of the last route point at or before `distance_m`.

    Clamped at both ends: a distance past the finish is the finish, not an error. Route
    points carry `cum_dist_m`, so this is a scan over a sorted list rather than a
    re-measurement of the geometry.
    """
    if distance_m <= 0:
        return 0
    last = len(route.points) - 1
    for index, point in enumerate(route.points):
        if point.cum_dist_m > distance_m:
            return max(0, index - 1)
    return last


def detour_waypoints(
    route: Route,
    start_m: float,
    end_m: float,
    *,
    margin_m: float = DETOUR_MARGIN_M,
) -> list[LatLon]:
    """Start, a pin before the span, a pin after it, finish.

    The pins are what keep the rest of the route. Without them the router is free to
    re-plan the whole thing, and a candidate that differs everywhere cannot be arbitrated
    against the original segment by segment.

    Degenerate cases collapse to the endpoints rather than raising: a span that reaches
    the start of the route has nothing to pin before it, and the honest answer is a
    whole-route request, which is what an empty middle produces.

    There is no guard for a route too short to have a middle, because `Route` will not
    validate with fewer than two points - the check belongs where it already is.
    """
    points = route.points
    first = Pin(lat=points[0].lat, lon=points[0].lon)
    last = Pin(lat=points[-1].lat, lon=points[-1].lon)

    before_index = index_at_distance(route, start_m - margin_m)
    after_index = index_at_distance(route, end_m + margin_m)

    middle: list[LatLon] = []
    if before_index > 0:
        middle.append(Pin(lat=points[before_index].lat, lon=points[before_index].lon))
    if after_index < len(points) - 1:
        middle.append(Pin(lat=points[after_index].lat, lon=points[after_index].lon))

    return [first, *middle, last]


def detour_area(
    route: Route,
    start_m: float,
    end_m: float,
    *,
    pad_m: float = DETOUR_PAD_M,
    area_id: str = "detour",
) -> dict[str, Any]:
    """A GeoJSON feature covering the flagged span, for `route_body`'s `areas`.

    Buffered in the route's local metric CRS and transformed back, never buffered in
    degrees - the rule `corridor_polygon` states and for the same reason: 60 m of
    longitude is not 60 m of latitude, and the error grows with latitude.
    """
    from pyproj import CRS
    from shapely.geometry import LineString, Point, mapping
    from shapely.ops import transform as shapely_transform

    from longrun.core.geo.around import around
    from longrun.core.geo.projections import transformer_from, transformer_to, utm_epsg

    start_index = index_at_distance(route, start_m)
    end_index = min(len(route.points) - 1, index_at_distance(route, end_m) + 1)
    span = route.points[start_index : end_index + 1] or route.points[start_index : start_index + 1]

    lats = [point.lat for point in span]
    lons = [point.lon for point in span]
    crs = CRS.from_epsg(utm_epsg(sum(lats) / len(lats), sum(lons) / len(lons)))
    to_local, to_wgs = transformer_to(crs), transformer_from(crs)

    xs, ys = to_local.transform(lons, lats)
    coords = list(zip(xs, ys, strict=True))
    # A buffered line, not the span's bounding box. A box around a diagonal 800 m span is
    # a quarter of a square kilometre of closed city - it takes the parallel street with
    # it, which is the street the detour was going to use.
    local = around(LineString(coords) if len(coords) > 1 else Point(coords[0]), pad_m)

    geometry = mapping(shapely_transform(lambda x, y: to_wgs.transform(x, y), local))
    return {
        "type": "Feature",
        "id": area_id,
        "properties": {},
        "geometry": round_coordinates(geometry),
    }


def gate_area(place: LatLon, area_id: str = "gate") -> dict[str, Any]:
    """A shut gate and nothing round it, for `route_body`'s `areas`.

    The router goes through a gate where ways meet as if it were not there. `detour_area` closes
    60 m about it, and the public way past is most often nearer than that."""
    to_deg = GATE_M / 111_195.0
    wide = to_deg / max(0.01, math.cos(math.radians(place.lat)))
    corners = [(-1, -1), (1, -1), (1, 1), (-1, 1), (-1, -1)]
    ring = [[place.lon + x * wide, place.lat + y * to_deg] for x, y in corners]
    return {
        "type": "Feature",
        "id": area_id,
        "properties": {},
        "geometry": round_coordinates({"type": "Polygon", "coordinates": [ring]}),
    }


def variants(
    router: Router,
    route: Route,
    start_m: float,
    end_m: float,
    *,
    k: int,
    custom_model: CostingModel | None = None,
    avoid_polygons: Sequence[dict[str, Any]] = (),
) -> list[Route]:
    """Up to `k` other lines for one stretch, each the whole route with that stretch replaced
    (scope 7.1). `avoid_polygons` are what the route is to stay off, beside the stretch itself.

    The router joins the two pins and nothing else. Asked for the whole route through them it
    can answer with one line only, since its search for alternatives takes two points, and
    that line redraws everything outside the pins.
    """
    from longrun.core.plan.edits import rejoin
    from longrun.core.routing.spurs import joiner, without_doubling, without_spurs

    a = index_at_distance(route, start_m - DETOUR_MARGIN_M)
    b = min(index_at_distance(route, end_m + DETOUR_MARGIN_M), len(route.points) - 1)
    if b <= a:
        return []
    origin = route.points[a].cum_dist_m
    between = route.model_copy(
        update={
            "points": [
                p.model_copy(update={"cum_dist_m": p.cum_dist_m - origin})
                for p in route.points[a : b + 1]
            ]
        }
    )
    areas = [*avoid_polygons, detour_area(route, start_m, end_m)]
    found = router.alternatives(
        between,
        None,
        k=k,
        avoid_polygons=areas,
        custom_model=custom_model,
    )
    join = joiner(router, areas, custom_model)
    return [
        rejoin(route, a, b, without_doubling(without_spurs(path), join))[0].model_copy(
            update={"id": path.id}
        )
        for path in found
    ]


def round_coordinates(value: Any, precision: int = AREA_PRECISION) -> Any:
    """Round every coordinate in a GeoJSON-shaped structure, in place of nothing.

    Walks `coordinates` nests of any depth, so a Point, a Polygon and a MultiPolygon are
    all handled by the same three lines. Tuples become lists on the way through, which is
    what `json.dumps` would have produced anyway and what makes the result comparable.

    Public because `CachedRouter` uses it on every custom model it keys, not only on the
    ones this module built: an avoid-polygon supplied by a user or geocoded from
    `PlanRequest.avoid_names` carries exactly the same risk and has no other owner.
    """
    if isinstance(value, dict):
        return {key: round_coordinates(item, precision) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [round_coordinates(item, precision) for item in value]
    if isinstance(value, float):
        return round(value, precision)
    return value


__all__ = [
    "DETOUR_MARGIN_M",
    "DETOUR_PAD_M",
    "detour_area",
    "detour_waypoints",
    "index_at_distance",
    "variants",
]
