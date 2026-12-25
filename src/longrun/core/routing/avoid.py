"""A name the runner wants to stay off becomes an area the router will not enter (scope 6.4).

> **Via points** and **must-avoid ways/areas** by name or polygon.

The polygon half has worked since M1 and the *name* half has not: `PlanRequest.avoid_names`
was written by `agent/intent.py` and read by nothing, so "avoid El Camino" reached the
planner, was recorded on the request, and changed no route. `core/routing/detour.py` says as
much beside `round_coordinates`, which it made public for this.

**A name resolves to an extent, not a point.** A road is a line and a geocoder's `lat/lon`
is one arbitrary spot on it, so a disc around that spot would avoid two hundred metres of a
road somebody asked to stay off for its whole length. Nominatim's bounding box is the extent
it knows, so that is what is used where there is one.

**And an extent is capped.** A bounding box around a long expressway is tens of square
kilometres, and closing that much city takes the parallel streets with it - the streets a
detour was going to use. `detour_area` makes the same argument about boxes and buffers a
line instead. Past the cap the area is refused *by name*, with its size in the reason, which
is a thing the sheet can say and a runner can act on. Silently routing through an avoid they
asked for is the one outcome ruled out.

**A street is looked for in the ways layer first (M28).** The first real plan said "staying
off Ward Parkway", and Nominatim's best answer was the *neighbourhood* called Ward Parkway,
five kilometres south of the run; the boulevard itself came third, as one of its many ways.
The route missed the road by luck, and the plan said the avoid was honoured. A runner who
names a street means the one near where they run, and the layer the scorers already read
has it whole: every way of that name near the run's endpoints, buffered as lines, is the
area. The geocoder is for what is not a street there - a park, a neighbourhood, a landmark.

Rounding is `detour.round_coordinates` at `AREA_PRECISION`, and sharing it is not cosmetic:
an avoid-area travels inside `custom_model`, which `CachedRouter` hashes into its key, and
M5.13 is the milestone that was spent finding out what unrounded coordinates do to a cache
key across two platforms.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from longrun.core.routing.detour import round_coordinates

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Sequence

    from longrun.core.data.geocode import Place
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import LatLon

#: Radius closed around a geocoded point when the endpoint gave no bounding box. Enough to
#: cover a junction and its approaches, and small enough not to close the next street.
POINT_RADIUS_M = 150.0

#: The largest area one named avoid may close. A named road's box is long and thin, so this
#: admits a city street and refuses a whole expressway corridor - see the module docstring
#: for why refusing is better than closing it.
MAX_AREA_KM2 = 4.0

#: How far around the run's own endpoints a named street is looked for. The runner means
#: the street near where they run: "Ward Parkway" is a boulevard in Kansas City and a
#: subdivision in Topeka.
NAME_SEARCH_M = 3000.0

#: How far from the run's own points a *geocoded* place may be and still be the one meant.
GEOCODE_REACH_M = 50_000.0

#: Closed either side of a named street's centreline: its carriageways, its sidewalks and
#: the median between them, and not the parallel street a block over.
STREET_PAD_M = 20.0


def polygons_for_names(
    names: Sequence[str], ctx: ScorerContext, *, near: Sequence[LatLon] = ()
) -> tuple[list[dict[str, Any]], list[str]]:
    """Resolve each name to an avoid-area, and say what could not be resolved.

    `near` is where the run is - its start, vias and end. With it, a name is first looked
    for as a street in the ways layer around them (`street_area`); without it, or when no
    street there has that name, the geocoder answers.

    Returns the areas and the notes. Notes rather than exceptions, because scope 3.6's rule
    holds here too: a plan that quietly dropped an avoid is worse than one that says it
    could not honour it.
    """
    from longrun.core.data.geocode import MAX_LOOKUPS_PER_PLAN, geocode

    areas: list[dict[str, Any]] = []
    notes: list[str] = []
    asked = list(names)[:MAX_LOOKUPS_PER_PLAN]
    if len(names) > len(asked):
        notes.append(
            f"only the first {MAX_LOOKUPS_PER_PLAN} avoid-by-name lookups were made; "
            f"{len(names) - len(asked)} not looked up"
        )

    for index, name in enumerate(asked):
        street, refused = street_area(name, ctx, near, area_id=f"avoid-{index}")
        if refused is not None:
            notes.append(f"avoid {name!r} was not honoured: {refused}")
            continue
        if street is not None:
            areas.append(street)
            continue
        found = geocode(name, ctx)
        for entry in found.coverage():
            ctx.coverage.record(entry)
        place, away_m = _nearest(found.places, near)
        if place is None:
            notes.append(f"avoid {name!r} was not honoured: {found.reason or 'no match'}")
            continue
        if away_m > _reach_m(near):
            # Closing it would change nothing and report the avoid as kept.
            notes.append(
                f"avoid {name!r} was not honoured: the nearest place of that name is "
                f"{away_m / 1000:,.0f} km from this run"
            )
            continue
        area = area_for(place, area_id=f"avoid-{index}")
        if area is None:
            notes.append(
                f"avoid {name!r} was not honoured: its extent is larger than "
                f"{MAX_AREA_KM2:g} km2, and closing that much would take the streets "
                "around it with it"
            )
            continue
        areas.append(area)
    return areas, notes


def _nearest(places: Sequence[Place], near: Sequence[LatLon]) -> tuple[Place | None, float]:
    """The match closest to the run, and how far it is from the run's nearest named point.

    The geocoder ranks by its own idea of importance and is not told where the run is, so its
    first "Broadway Boulevard" may be in another country. With no `near` its order stands.
    """
    from longrun.core.data.geocode import to_latlon
    from longrun.core.geo.gpx import haversine_m

    if not places:
        return None, 0.0
    if not near:
        return places[0], 0.0

    def away(place: Place) -> float:
        at = to_latlon(place)
        return min(haversine_m(at.lat, at.lon, p.lat, p.lon) for p in near)

    best = min(places, key=away)
    return best, away(best)


def _reach_m(near: Sequence[LatLon]) -> float:
    """How far from its named points a run could plausibly go.

    A loop has one point and is up to 100 km round, so half of that; a run between two points
    a long way apart may bulge by as much as they are apart.
    """
    from longrun.core.geo.gpx import haversine_m

    if not near:
        return float("inf")
    first = near[0]
    spread = max(haversine_m(first.lat, first.lon, p.lat, p.lon) for p in near)
    return max(GEOCODE_REACH_M, spread)


def street_area(
    name: str, ctx: ScorerContext, near: Sequence[LatLon], *, area_id: str = "avoid"
) -> tuple[dict[str, Any] | None, str | None]:
    """Every way called `name` near the run, as one area - or why it cannot be closed.

    Returns `(area, None)` when the ways layer has a street of that name within
    `NAME_SEARCH_M` of the run's endpoints; `(None, reason)` when it has one too large to
    close; and `(None, None)` when it has none, or there is no layer or nowhere to look,
    which hands the name to the geocoder.

    Matched on `name` and on `ref`, case and spacing aside, never by substring: "Ward
    Parkway" must not close "Ward Parkway Frontage Road" as well as the street asked about.
    """
    if not near:
        return None, None
    from pyproj import CRS
    from shapely.geometry import Polygon, mapping
    from shapely.ops import transform as shapely_transform
    from shapely.ops import unary_union

    from longrun.core.data.file_store import LayerNotFound
    from longrun.core.geo.projections import transformer_from, transformer_to, utm_epsg
    from longrun.core.models.geometry import BBox, Corridor

    window = Corridor(
        route_id=area_id,
        buffer_m=NAME_SEARCH_M,
        bbox=BBox(
            min_lon=min(p.lon for p in near),
            min_lat=min(p.lat for p in near),
            max_lon=max(p.lon for p in near),
            max_lat=max(p.lat for p in near),
        ),
    )
    try:
        ways = ctx.layers.ways_in_corridor(window)
    except (LayerNotFound, FileNotFoundError, KeyError):
        return None, None

    wanted = _spelling(name)
    matched = None
    for column in ("name", "ref"):
        if column in ways.columns:
            hit = ways[column].map(lambda value: _spelling(value) == wanted)
            matched = hit if matched is None else matched | hit
    if matched is None or not matched.any():
        return None, None
    lines = [g for g in ways[matched].geometry if g is not None and not g.is_empty]
    if not lines:
        return None, None

    centre = unary_union(lines).centroid
    crs = CRS.from_epsg(utm_epsg(centre.y, centre.x))
    to_local, to_wgs = transformer_to(crs), transformer_from(crs)
    local = unary_union(
        [
            shapely_transform(lambda x, y: to_local.transform(x, y), line).buffer(STREET_PAD_M)
            for line in lines
        ]
    ).simplify(1.0)
    # Holes out: a ring of road around a block would otherwise leave the block open, and
    # the only way into it is across the street that was asked to be avoided.
    parts = [Polygon(part.exterior) for part in getattr(local, "geoms", [local])]
    local = unary_union(parts)

    km2 = local.area / 1_000_000
    if km2 > MAX_AREA_KM2:
        return None, (
            f"{len(lines)} way(s) of that name near the run close {km2:.1f} km2, larger "
            f"than the {MAX_AREA_KM2:g} km2 cap"
        )
    geometry = mapping(shapely_transform(lambda x, y: to_wgs.transform(x, y), local))
    return {
        "type": "Feature",
        "id": area_id,
        "properties": {},
        "geometry": round_coordinates(geometry),
    }, None


def _spelling(value: Any) -> str:
    """A street name compared the way a person would: case and runs of spaces aside."""
    return " ".join(str(value).split()).casefold() if isinstance(value, str) else ""


def area_from_polygon(
    geometry: dict[str, Any], *, area_id: str = "avoid"
) -> tuple[dict[str, Any] | None, str | None]:
    """A polygon somebody drew, as an area `route_body` can pass - or the reason it cannot.

    Scope 10.3's "draw an avoid polygon" arriving from a CLI or a map, and it needs the same
    two treatments a geocoded name gets, for the same two reasons.

    **Rounded at `AREA_PRECISION`, and that is not cosmetic.** An avoid-area travels inside
    `custom_model`, which `CachedRouter` hashes into its key, and M5.13 was the milestone
    spent finding out what unrounded coordinates do to a cache key across two platforms.
    A polygon a browser drew carries sixteen significant digits of float and is the worst
    case for it.

    **And capped at `MAX_AREA_KM2`, refused by name with its size.** Closing four square
    kilometres takes the parallel streets with it - the streets a detour was going to use -
    and a runner told "not honoured, that is 11 km2" can draw a smaller one. Silently
    routing through an avoid they asked for is the one outcome ruled out.

    Returns `(area, None)` or `(None, reason)`. A reason rather than an exception, because
    scope 3.6's rule holds here too: a plan that quietly dropped an avoid is worse than one
    that says it could not honour it.
    """
    from pyproj import CRS
    from shapely.geometry import mapping, shape
    from shapely.ops import transform as shapely_transform

    from longrun.core.geo.projections import transformer_from, transformer_to, utm_epsg

    raw = geometry.get("geometry", geometry) if geometry.get("type") == "Feature" else geometry
    try:
        polygon = shape(raw)
    except Exception as exc:  # noqa: BLE001 - any malformed GeoJSON is one answer
        return None, f"could not read the polygon: {exc}"
    if polygon.is_empty or polygon.area <= 0:
        return None, "the polygon encloses no area"

    centre = polygon.centroid
    crs = CRS.from_epsg(utm_epsg(centre.y, centre.x))
    to_local, to_wgs = transformer_to(crs), transformer_from(crs)
    local = shapely_transform(lambda x, y: to_local.transform(x, y), polygon)
    km2 = local.area / 1_000_000
    if km2 > MAX_AREA_KM2:
        return None, (
            f"the polygon covers {km2:.1f} km2, larger than the {MAX_AREA_KM2:g} km2 cap; "
            f"closing that much would take the streets around it with it"
        )

    back = shapely_transform(lambda x, y: to_wgs.transform(x, y), local)
    return {
        "type": "Feature",
        "id": area_id,
        "properties": {},
        "geometry": round_coordinates(mapping(back)),
    }, None


def area_for(place: Place, *, area_id: str = "avoid") -> dict[str, Any] | None:
    """One place as a GeoJSON feature `route_body` can pass as an area, or `None` if too big."""
    from pyproj import CRS
    from shapely.geometry import Point, box, mapping
    from shapely.ops import transform as shapely_transform

    from longrun.core.geo.projections import transformer_from, transformer_to, utm_epsg

    crs = CRS.from_epsg(utm_epsg(place.lat, place.lon))
    to_local, to_wgs = transformer_to(crs), transformer_from(crs)

    if place.bbox is not None:
        south, north, west, east = place.bbox
        xs, ys = to_local.transform([west, east], [south, north])
        local = box(min(xs), min(ys), max(xs), max(ys))
        # A box is the extent Nominatim knows, and a *degenerate* box is a point that
        # happened to carry one - a zero-width road bbox is not an area, so it is buffered
        # like any other point rather than sent as an empty polygon.
        if local.area <= 0:
            local = local.centroid.buffer(POINT_RADIUS_M)
    else:
        x, y = to_local.transform(place.lon, place.lat)
        local = Point(x, y).buffer(POINT_RADIUS_M)

    if local.area / 1_000_000 > MAX_AREA_KM2:
        return None

    geometry = mapping(shapely_transform(lambda x, y: to_wgs.transform(x, y), local))
    return {
        "type": "Feature",
        "id": area_id,
        "properties": {},
        "geometry": round_coordinates(geometry),
    }


__all__ = [
    "MAX_AREA_KM2",
    "NAME_SEARCH_M",
    "POINT_RADIUS_M",
    "STREET_PAD_M",
    "area_for",
    "area_from_polygon",
    "polygons_for_names",
    "street_area",
]
