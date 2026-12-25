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

**One street has several names.** The scope's own example is "avoid El Camino", and on the
ground that street is "El Camino Real" in one town and "South", "West" or "East El Camino
Real" in the next. Matched on the bare name alone, a plan from San Francisco to San Jose
kept off the first and ran 16 km beside the others. So a name given without a compass point
takes every compass point's stretch of it (one given with, "West 63rd Street", means that
one), and a name that is only the start of a street's - "El Camino" - is completed.

Rounding is `detour.round_coordinates` at `AREA_PRECISION`, and sharing it is not cosmetic:
an avoid-area travels inside `custom_model`, which `CachedRouter` hashes into its key, and
M5.13 is the milestone that was spent finding out what unrounded coordinates do to a cache
key across two platforms.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from longrun.core.data.frames import tagged_rows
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

#: Closed either side of a named street's centreline: its carriageways, its sidewalks and
#: the median between them, and not the parallel street a block over.
STREET_PAD_M = 20.0

#: What a town puts before or after a street's name to say which part of it this is.
COMPASS = frozenset(
    "n s e w ne nw se sw north south east west northeast northwest southeast southwest".split()
)

#: Words that make a different thing of the name before them. "Loose Park" is a park and not
#: the start of "Loose Park Drive", so a name is never completed with one of these.
STREET_WORDS = frozenset(
    "alley avenue ave boulevard blvd bridge bypass circle connector court crossing drive "
    "expressway extension freeway frontage highway hwy lane loop parkway path pkwy place plaza "
    "ramp road rd route square street st terrace trail tunnel walk way".split()
)


def polygons_for_names(
    names: Sequence[str], ctx: ScorerContext, *, near: Sequence[LatLon] = ()
) -> tuple[list[dict[str, Any]], list[str]]:
    """Resolve each name to an avoid-area, and say what could not be resolved.

    `near` is where the run is - its start, vias and end. With it, a name is first looked
    for as a street in the ways layer around them (`street_area`); without it, or when no
    street there has that name, the geocoder answers. A name that had to be completed is
    noted with the street it was taken for.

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
        street, said = street_area(name, ctx, near, area_id=f"avoid-{index}")
        if street is None and said is not None:
            notes.append(f"avoid {name!r} was not honoured: {said}")
            continue
        if street is not None:
            if said is not None:
                notes.append(f"avoid {name!r}: {said}")
            areas.append(street)
            continue
        found = geocode(name, ctx)
        for entry in found.coverage():
            ctx.coverage.record(entry)
        place = found.best
        if place is None:
            notes.append(f"avoid {name!r} was not honoured: {found.reason or 'no match'}")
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


def street_area(
    name: str, ctx: ScorerContext, near: Sequence[LatLon], *, area_id: str = "avoid"
) -> tuple[dict[str, Any] | None, str | None]:
    """Every way called `name` near the run, as one area - or why it cannot be closed.

    Returns `(area, None)` when the ways layer has a street of that name within
    `NAME_SEARCH_M` of the run's endpoints, `(area, note)` when the name had to be completed
    to find it; `(None, reason)` when it has one too large to close; and `(None, None)` when
    it has none, or there is no layer or nowhere to look, which hands the name to the
    geocoder.

    Matched on `name` and on `ref`, case, spacing and compass points aside (`_same_street`),
    never by substring: "Ward Parkway" must not close "Ward Parkway Frontage Road" as well as
    the street asked about. Only when nothing matches is the name completed (`_completed`).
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

    named = [
        (_spelling(tags.get("name")), _spelling(tags.get("ref")), shape)
        for tags, shape in tagged_rows(ways)
        if shape is not None and not shape.is_empty
    ]
    wanted, said = _spelling(name), None
    lines = [s for called, ref, s in named if _same_street(wanted, called) or wanted == ref]
    if not lines:
        full = _completed(wanted, [(called, shape.length) for called, _, shape in named])
        if full is None:
            return None, None
        said = f"taken for {full.title()}, the longest street near the run that starts with it"
        lines = [shape for called, _, shape in named if _same_street(full, called)]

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
    }, said


def _spelling(value: Any) -> str:
    """A street name compared the way a person would: case and runs of spaces aside."""
    return " ".join(str(value).split()).casefold() if isinstance(value, str) else ""


def _bare(called: str) -> str:
    """A spelled name without the compass point a town puts at either end of it."""
    words = called.split()
    if len(words) > 1 and words[0] in COMPASS:
        words = words[1:]
    if len(words) > 1 and words[-1] in COMPASS:
        words = words[:-1]
    return " ".join(words)


def _same_street(wanted: str, called: str) -> bool:
    """Whether `called` is the street asked for. Both spelled.

    A name asked for with a compass point, "west 63rd street", is only that part. "North
    Avenue" is safe too: what is left of it, "avenue", is nobody's street.
    """
    return bool(wanted) and wanted in (called, _bare(called))


def _completed(wanted: str, named: Sequence[tuple[str, float]]) -> str | None:
    """The street `wanted` is the start of: the one with the most metres near the run.

    Two words at least, because "Ward" or "Main" starts too many things, and never completed
    with a word that makes another thing of it (`STREET_WORDS`).
    """
    if len(wanted.split()) < 2:
        return None
    metres: dict[str, float] = {}
    for called, length in named:
        full = _bare(called)
        rest = full.removeprefix(f"{wanted} ")
        if rest != full and not STREET_WORDS & set(rest.split()):
            metres[full] = metres.get(full, 0.0) + length
    return max(sorted(metres), key=lambda full: metres[full]) if metres else None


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
