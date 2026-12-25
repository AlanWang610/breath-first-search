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
has it whole: every way of that name near the run's endpoints. The geocoder is for what is
not a street there - a park, a neighbourhood, a landmark.

**Closed to running along it, and open to crossing.** A closed strip is both, and turned
2.1 km across El Camino into 10.9 km round the end of it. `street_block` draws the area that
touches each stretch of the street and none of the ways over it. That is for a street found by
name; a place, and a polygon somebody drew, stay closed all over.

**One street has several names.** The scope's own example is "avoid El Camino", and on the
ground that street is "El Camino Real" in one town and "South", "West" or "East El Camino
Real" in the next. Matched on the bare name alone, a plan from San Francisco to San Jose
kept off the first and ran 16 km beside the others. So a name given without a compass point
takes every compass point's stretch of it (one given with, "West 63rd Street", means that
one), one given without its kind takes "Hawthorne Boulevard" for "Hawthorne", and a name that is
only the start of a street's - "El Camino" - is completed. All of them are closed, in every town
between the start and the finish, and the plan says which: the note is how a runner who meant
one of them finds out.

Rounding is `detour.round_coordinates` at `AREA_PRECISION`, and sharing it is not cosmetic:
an avoid-area travels inside `custom_model`, which `CachedRouter` hashes into its key, and
M5.13 is the milestone that was spent finding out what unrounded coordinates do to a cache
key across two platforms.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from longrun.core.data.frames import frame_tags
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

#: The most street one name may close, counting each carriageway. Only pieces of it are closed
#: and not the ground around it, so this is a bound on the request and no guard for the streets
#: beside it: El Camino Real from San Francisco to San Jose is about 150.
MAX_STREET_KM = 600.0

#: Ways of one name further apart than this are two streets, and not one with a gap.
APART_M = 500.0

#: How far around the run a named street is looked for, at least. The runner means the street
#: near where they run: "Ward Parkway" is a boulevard in Kansas City and a subdivision in
#: Topeka. A run of an asked-for length can go further than this from its ends, and is looked
#: along as far (`plan.avoided.reach_m`).
NAME_SEARCH_M = 3000.0

#: How far from a named street's centreline a way still belongs to it: its carriageways, its
#: sidewalks and the median between them, and not the parallel street a block over.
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
    names: Sequence[str],
    ctx: ScorerContext,
    *,
    near: Sequence[LatLon] = (),
    reach_m: float = NAME_SEARCH_M,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Resolve each name to an avoid-area, and say what could not be resolved.

    `near` is where the run is - its start, vias and end - and `reach_m` how far from there it
    can go. With them, a name is first looked for as a street in the ways layer around them
    (`street_area`); without, or when no street there has that name, the geocoder answers. Each
    street closed is noted, with the names it was found under. Each area says in its properties
    which name `asked` for it.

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
        street, said = street_area(name, ctx, near, area_id=f"avoid-{index}", reach_m=reach_m)
        if street is None and said is not None and reach_m > NAME_SEARCH_M:
            # Too much of it over all that ground. What is nearest the run is worth closing.
            close, less = street_area(name, ctx, near, area_id=f"avoid-{index}")
            if close is not None:
                street, said = close, f"{less}. That is within {NAME_SEARCH_M / 1000:g} km: {said}"
        if street is None and said is not None:
            notes.append(f"avoid {name!r} was not honoured: {said}")
            continue
        if street is not None:
            if said is not None:
                notes.append(f"avoid {name!r}: {said}")
            areas.extend(street)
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
        areas.append({**area, "properties": {**area["properties"], "asked": name}})
    return areas, notes


def street_area(
    name: str,
    ctx: ScorerContext,
    near: Sequence[LatLon],
    *,
    area_id: str = "avoid",
    reach_m: float = NAME_SEARCH_M,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """The street called `name` near the run, closed to running along it - or why it cannot be.

    Returns `(areas, note)` when the ways layer has a street of that name within `reach_m` of
    the box around `near`, where the note says which names were closed and how
    many pieces and streets that is; `(None, reason)` when there is too much of it to close;
    and `(None, None)` when it has none, or there is no layer or nowhere to look, which hands
    the name to the geocoder.

    Every street the name could mean is closed (`own_rows`). One the runner did not mean costs
    a detour they can read about, and one left open is the road they asked to stay off.

    The areas touch what runs along the street and leave open what crosses it
    (`street_block`). Those after the first, where there are any, are what is dear: the corners
    beside its crossings, and longer ways that are partly along it.
    """
    if not near:
        return None, None
    import numpy as np
    import shapely
    from pyproj import CRS
    from shapely.geometry import mapping

    from longrun.core.data.file_store import LayerNotFound
    from longrun.core.geo.projections import transformer_from, transformer_to, utm_epsg
    from longrun.core.models.geometry import BBox, Corridor
    from longrun.core.routing.street_block import CORNER_COST, NOT_WALKED, block

    window = Corridor(
        route_id=area_id,
        buffer_m=reach_m,
        bbox=BBox(
            min_lon=min(p.lon for p in near),
            min_lat=min(p.lat for p in near),
            max_lon=max(p.lon for p in near),
            max_lat=max(p.lat for p in near),
        ),
    )
    try:
        ways = ctx.layers.ways_named(window, _telling(name))
    except (LayerNotFound, FileNotFoundError, KeyError):
        return None, None

    tags, shapes = frame_tags(ways, only=("name", "ref")), ways.geometry.to_numpy()
    own, full = own_rows(name, tags, shapes)
    if not own.any():
        return None, None

    centre = shapely.centroid(shapely.union_all(shapes[own]))
    crs = CRS.from_epsg(utm_epsg(centre.y, centre.x))

    def local(lines: Any) -> Any:
        return shapely.transform(lines, transformer_to(crs).transform, interleaved=False)

    street = local(shapes[own])
    km = float(shapely.length(street).sum()) / 1000
    said = _what_it_took(
        [str(t.get("name") or t.get("ref")) for t, is_own in zip(tags, own, strict=True) if is_own],
        street,
    )
    if km > MAX_STREET_KM:
        return None, (
            f"{said} near the run come to {km:.0f} km, more than the {MAX_STREET_KM:g} km that "
            "one name may close"
        )
    # In degrees, at least the pad anywhere below 60 north.
    beside = ctx.layers.ways_beside(shapes[own], 2 * STREET_PAD_M / 80_000)
    held = frame_tags(beside, only=("highway",))
    around = beside.geometry.to_numpy()
    same = set(shapely.to_wkb(shapes[own]))
    others = [
        way.get("highway") not in NOT_WALKED and wkb not in same
        for way, wkb in zip(held, shapely.to_wkb(around), strict=True)
    ]
    found = block(street, local(around[np.array(others, dtype=bool)]), pad_m=STREET_PAD_M)

    def feature(area: Any, suffix: str, properties: dict[str, Any]) -> dict[str, Any]:
        back = shapely.transform(area, transformer_from(crs).transform, interleaved=False)
        return {
            "type": "Feature",
            "id": f"{area_id}{suffix}",
            "properties": {"street": full, "asked": name, **properties},
            "geometry": round_coordinates(mapping(back)),
        }

    areas = []
    if not found.closed.is_empty:
        areas.append(feature(found.closed, "", {}))
    if not found.corners.is_empty:
        areas.append(feature(found.corners, "-corners", {"multiply_by": 1 / CORNER_COST}))
    for level, (cost, area) in enumerate(sorted(found.partly.items())):
        areas.append(feature(area, f"-partly-{level}", {"multiply_by": round(1 / cost, 4)}))
    return areas, f"closed to running along it, not to crossing it: {said}"


def _what_it_took(names: Sequence[str], street: Any) -> str:
    """What a name was taken for: each street by its name on the map, and how many there are.

    The longest four by name. `street` is their lines in metres, a line for each name.
    """
    import shapely

    metres: dict[str, float] = {}
    ways: dict[str, int] = {}
    first: dict[str, str] = {}  # "el Camino Drive" and "El Camino Drive" are one name
    for name, line in zip(names, street, strict=True):
        shown = first.setdefault(_shown(name).casefold(), _shown(name))
        metres[shown] = metres.get(shown, 0.0) + line.length
        ways[shown] = ways.get(shown, 0) + 1
    order = sorted(metres, key=lambda shown: (-metres[shown], shown))
    listed = [f"{shown} ({ways[shown]} piece{'s'[: ways[shown] > 1]})" for shown in order[:4]]
    if len(order) > 4:
        rest = sum(ways[shown] for shown in order[4:])
        listed.append(f"{len(order) - 4} more ({rest} piece{'s'[: rest > 1]})")
    text = " and ".join([", ".join(listed[:-1]), listed[-1]] if len(listed) > 1 else listed)
    apart = shapely.get_num_geometries(shapely.union_all(shapely.buffer(street, APART_M / 2)))
    return text + (f", {apart} separate streets" if apart > 1 else "")


def _shown(name: str) -> str:
    """A street's name as the map has it, without the compass point its town gave it."""
    words = name.split()
    spelled, bare = _spelling(name), _bare(_spelling(name))
    if spelled != bare and len(words) == len(spelled.split()):
        lead = not bare.startswith(spelled.split()[0])
        words = words[lead : lead + len(bare.split())]
    return " ".join(words)


#: On an area that would have been closed and is not: nothing keeps a line off that street.
LOOSENED = "loosened"


def closed_streets(areas: Sequence[dict[str, Any]]) -> list[str]:
    """The names, as the runner gave them, whose streets these areas close."""
    return list(dict.fromkeys(a["properties"]["asked"] for a in areas if _is_closed_street(a)))


def without_streets(areas: Sequence[dict[str, Any]], names: Sequence[str]) -> list[dict[str, Any]]:
    """The areas with the streets `names` asked for open again."""
    return [a for a in areas if not (_is_closed_street(a) and a["properties"]["asked"] in names)]


def loosened(
    areas: Sequence[dict[str, Any]],
    names: Sequence[str],
    *,
    near: Sequence[LatLon] = (),
    within_m: float | None = None,
) -> list[dict[str, Any]]:
    """The areas with the streets `names` asked for dear instead of closed.

    For a run that starts at a house on the street it is to stay off: there is no line that
    does not run along it, and the least of it is better than no plan. With `within_m`, only
    within that of a point of `near`: a start that thirteen metres of a street shut in is no
    reason to open the other nine kilometres of it.
    """
    from longrun.core.routing.street_block import CORNER_COST

    out: list[dict[str, Any]] = []
    for area in areas:
        if not (_is_closed_street(area) and area["properties"]["asked"] in names):
            out.append(area)
            continue
        said = {**area["properties"], "multiply_by": 1 / CORNER_COST, LOOSENED: True}
        if within_m is None:
            out.append({**area, "properties": said})
            continue
        here, beyond = _parted(area["geometry"], near, within_m)
        if beyond:
            out.append({**area, "geometry": {"type": "MultiPolygon", "coordinates": beyond}})
        if here:
            geometry = {"type": "MultiPolygon", "coordinates": here}
            id_ = f"{area['id']}-dear"
            out.append({**area, "id": id_, "properties": said, "geometry": geometry})
    return out


def _is_closed_street(area: dict[str, Any]) -> bool:
    said = area.get("properties") or {}
    return bool(said.get("street")) and "multiply_by" not in said


def _parted(
    geometry: dict[str, Any], near: Sequence[LatLon], within_m: float
) -> tuple[list[Any], list[Any]]:
    """A street's dots, as polygon coordinates: those within reach of a point, and the rest."""
    from longrun.core.geo.gpx import haversine_m

    dots = geometry["coordinates"]
    if geometry["type"] == "Polygon":
        dots = [dots]
    here: list[Any] = []
    beyond: list[Any] = []
    for dot in dots:
        lon, lat = dot[0][0]
        close = any(haversine_m(lat, lon, p.lat, p.lon) <= within_m for p in near)
        (here if close else beyond).append(dot)
    return here, beyond


def own_rows(name: str, tags: Sequence[dict[str, Any]], shapes: Any) -> tuple[Any, str]:
    """Which rows are the street `name`, and what the most metres of them are called.

    Every way that answers to the name (`_answers`). A name that says no kind of street may
    also be only the start of one, and is then completed (`_completed`): "El Camino" is a
    lane in Larkspur and forty kilometres of El Camino Real south of it, and closing the lane
    alone would leave the runner on the road they meant. So the longer street is closed too,
    and never instead.
    """
    import numpy as np

    wanted = _spelling(name)
    called = [_spelling(t.get("name")) for t in tags]
    refs = [_spelling(t.get("ref")) for t in tags]
    lines = np.array([s is not None and s.geom_type == "LineString" for s in shapes], dtype=bool)
    metres = np.array([0.0 if s is None else s.length for s in shapes])

    def rows(asked: str) -> Any:
        # A town has far fewer names than ways.
        same = {c: _answers(asked, c) for c in set(called)}
        hit = [
            bool(asked) and (same[c] or asked == ref) for c, ref in zip(called, refs, strict=True)
        ]
        return np.array(hit, dtype=bool) & lines

    own = rows(wanted)
    if not own.any() and _bare(wanted) != wanted:
        # "West Main Street" where no town says West: the one there is.
        plain = [c == _bare(wanted) for c in called]
        own = np.array(plain, dtype=bool) & lines
    if (full := _completed(wanted, list(zip(called, metres, strict=True)))) is not None:
        longer = rows(full)
        exact = np.array([c == wanted for c in called], dtype=bool) & lines
        if metres[longer].sum() > metres[exact].sum():
            own |= longer
    if not own.any():
        return own, wanted
    by_name: dict[str, float] = {}
    for row in np.flatnonzero(own):
        base = _bare(called[row]) if _bare(wanted) == wanted else called[row]
        by_name[base] = by_name.get(base, 0.0) + metres[row]
    return own, max(sorted(by_name), key=lambda base: by_name[base])


#: The kinds of street a town shortens, on a sign or in a request.
SHORT = {
    "aly": "alley", "ave": "avenue", "av": "avenue", "blvd": "boulevard", "cir": "circle",
    "ct": "court", "dr": "drive", "expy": "expressway", "fwy": "freeway", "hwy": "highway",
    "ln": "lane", "pkwy": "parkway", "pl": "place", "rd": "road", "st": "street",
    "ter": "terrace", "tpke": "turnpike", "trl": "trail",
}  # fmt: skip

#: What kind of street it is, which a runner leaves off: "Hawthorne" for Hawthorne Boulevard.
KINDS = frozenset(SHORT.values()) | {"loop", "path", "pike", "route", "walk", "way"}

#: A name that ends in one of these is somewhere, and a street called after it is another
#: thing: "Loose Park" is not Loose Park Drive, nor "Central Park" the street west of it.
PLACES = frozenset(
    "airport beach campus cemetery creek field forest garden gardens island lake park plaza "
    "pond reservoir river square stadium zoo".split()
)


def _telling(name: str) -> list[str]:
    """The words a way must have in its name to answer to `name`, however its town writes it.

    None of what `_answers` forgives - a compass point, the kind of street, "the" - unless it is
    all there is, and nothing a database may fold another way.
    """
    words = [w for w in _spelling(name).split() if w not in KINDS and w.isascii()]
    return [w for w in words if w not in COMPASS] or words


def _spelling(value: Any) -> str:
    """A name compared the way a person would: case, spaces, "the" and "Blvd" aside."""
    if not isinstance(value, str):
        return ""
    words = value.casefold().replace(".", "").split()
    if len(words) > 1 and words[0] == "the":
        words = words[1:]
    # The kind is the last word, or the last before "7th Ave South"'s compass point.
    for at in (-1, -2) if len(words) > 2 and words[-1] in COMPASS else (-1,):
        if len(words) > 1:
            words[at] = SHORT.get(words[at], words[at])
    return " ".join(words)


def _bare(called: str) -> str:
    """A spelled name without the compass point a town puts at either end of it.

    Not the one after a place: "Central Park West" is a street and Central Park is not.
    """
    words = called.split()
    if len(words) > 1 and words[0] in COMPASS and not set(words[1:]) <= KINDS:
        words = words[1:]
    if len(words) > 1 and words[-1] in COMPASS and words[-2] not in PLACES:
        words = words[:-1]
    return " ".join(words)


def _kindless(called: str) -> str:
    """A spelled name without the kind of street it is, where what is left still names one."""
    *rest, last = called.split() or [""]
    if last not in KINDS or not rest or rest[-1] in KINDS | PLACES or set(rest) <= COMPASS:
        return called
    return " ".join(rest)


def _answers(wanted: str, called: str) -> bool:
    """Whether a way called `called` is the street asked for. Both spelled.

    With or without a compass point, and with or without the kind of street, on either side:
    "Hawthorne" is Hawthorne Boulevard and "Main Street" is a way somebody mapped as "Main".
    Said, both are held to: "West 63rd Street" is only that part of it, and "Main Street" is
    not Main Avenue. Never by substring: "Ward Parkway" is not its frontage road.
    """
    if not wanted or not called:
        return False
    names = {called, _bare(called)}
    return wanted in names | {_kindless(n) for n in names} or _kindless(wanted) in names


def _completed(wanted: str, named: Sequence[tuple[str, float]]) -> str | None:
    """The street `wanted` is the start of: the one with the most metres near the run.

    Two words at least, because "Ward" or "Main" starts too many things; none that says a
    kind of street or a place, which is a whole name; and never completed with a word that
    makes another thing of it (`STREET_WORDS`).
    """
    words = wanted.split()
    if len(words) < 2 or words[-1] in KINDS | PLACES:
        return None
    metres: dict[str, float] = {}
    for called, length in named:
        full = _bare(called)
        rest = full.removeprefix(f"{wanted} ")
        if rest != full and not (STREET_WORDS | COMPASS) & set(rest.split()):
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
    "MAX_STREET_KM",
    "NAME_SEARCH_M",
    "POINT_RADIUS_M",
    "STREET_PAD_M",
    "area_for",
    "area_from_polygon",
    "LOOSENED",
    "closed_streets",
    "loosened",
    "own_rows",
    "polygons_for_names",
    "street_area",
    "without_streets",
]
