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

**And only where the line can go.** The geocoder's best "Broadway" was in Melbourne and its best
"Highway 19" in Kazakhstan; each was closed there and the plan said it stayed off. It is asked
within the ground the run can use, nothing outside that is closed, and a name that found
nothing is said to have found nothing.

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
only the start of a street's - "El Camino" - is completed. `street_match` says which ways those
are, the frontage roads beside them included, and `core/data/street_names` how a name is
spelled. All of them are closed, in every town between the start and the finish, and the plan
says which: the note is how a runner who meant one of them finds out.

**A name spelled wrong is read as the one it can only be** (ADR 0117). Where nothing here has the
name, and one street does within a letter or two of it (`street_near`), that street is closed
and the plan says so; otherwise the note names the nearest there are.

Rounding is `detour.round_coordinates` at `AREA_PRECISION`, and sharing it is not cosmetic:
an avoid-area travels inside `custom_model`, which `CachedRouter` hashes into its key, and
M5.13 is the milestone that was spent finding out what unrounded coordinates do to a cache
key across two platforms.
"""

from __future__ import annotations

from math import ceil, floor
from typing import TYPE_CHECKING, Any, NamedTuple

from longrun.core.data.frames import frame_tags
from longrun.core.routing.detour import round_coordinates

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Sequence

    from longrun.core.data.geocode import Place
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Corridor, LatLon
    from longrun.core.models.routing import RoutingPolicy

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

#: How far around the run a named street is looked for, at least. The runner means the street
#: near where they run: "Ward Parkway" is a boulevard in Kansas City and a subdivision in
#: Topeka. A run of an asked-for length can go further than this from its ends, and is looked
#: along as far (`plan.avoided.reach_m`).
NAME_SEARCH_M = 3000.0


#: How far around the run the names are read for one that is spelled wrong. Past it a street is not
#: one of "here", and every name of a whole metro area is a question of seconds.
NAMES_READ_M = 20_000.0

#: How far from the run the map is read for a name that nothing near it has: all of it. No region
#: is as wide.
MAP_M = 200_000.0

#: How the statement begins that a name was read as another.
READ_AS_SAID = "Avoiding "

#: What Nominatim calls ground that has a name of its own, so that a street called after it does
#: not make a street of it.
GROUNDS = frozenset({"boundary", "landuse", "leisure", "natural", "place", "tourism"})

#: What is mapped on a street and named for it, or for two of them.
NOT_A_STREET = frozenset({"bus_stop", "crossing", "platform", "stop", "traffic_signals"})


class Looked(NamedTuple):
    """What looking a name up among the streets gave."""

    #: The street, closed; None where there is none, or it cannot be closed.
    areas: list[dict[str, Any]] | None = None
    #: What was closed, or why it could not be.
    said: str | None = None
    #: Whether there was a map of streets to look in, and somewhere on it to look.
    searched: bool = False
    #: What the map calls it, where that has not the compass point that was asked for.
    pointless: str | None = None


def polygons_for_names(
    names: Sequence[str],
    ctx: ScorerContext,
    *,
    near: Sequence[LatLon] = (),
    reach_m: float = NAME_SEARCH_M,
    home: Sequence[LatLon] = (),
) -> tuple[list[dict[str, Any]], list[str]]:
    """Resolve each name to an avoid-area, and say what could not be resolved.

    `near` is the ground to look on and `reach_m` how far past it the run can go. A name is
    looked for there and nowhere else: first as a street in the ways layer (`street_area`), then,
    if it does not say it is a street, as a place (`_place_area`). `home` is the run's own points,
    where `near` has more than those: of two streets the name could mean, the one beside them is
    the one meant.

    Returns the areas and the notes. Each area says in its properties which name `asked` for it,
    and each name has a note: what it was taken for, or that it was not honoured. Notes rather
    than exceptions, because scope 3.6's rule holds here too: a plan that quietly dropped an
    avoid is worse than one that says it could not honour it.
    """
    from longrun.core.data.geocode import MAX_LOOKUPS_PER_PLAN
    from longrun.core.data.street_names import folded

    areas: list[dict[str, Any]] = []
    notes: list[str] = []
    asked = list(names)[:MAX_LOOKUPS_PER_PLAN]
    if len(names) > len(asked):
        notes.append(
            f"only the first {MAX_LOOKUPS_PER_PLAN} avoid-by-name lookups were made; "
            f"{len(names) - len(asked)} not looked up"
        )

    for index, name in enumerate(asked):
        id_ = f"avoid-{index}"
        if folded(name).strip():
            found, said, searched, _ = street_area(
                name, ctx, near, area_id=id_, reach_m=reach_m, home=home
            )
        else:
            found, said, searched = None, "there is no name in it to look up", False
        if found is None and said is not None and reach_m > NAME_SEARCH_M:
            # Too much of it over all that ground. What is nearest the run is worth closing.
            close = street_area(name, ctx, near, area_id=id_, home=home)
            if close.areas is not None:
                found = close.areas
                said = f"{close.said}. That is within {NAME_SEARCH_M / 1000:g} km: {said}"
        if found is None and said is None:
            found, said = _place_area(name, ctx, near, reach_m, id_, streets=searched)
            if found is None and searched and said.startswith(_NOT_HERE):
                other, why = _read_as(name, ctx, near, reach_m, id_, home)
                if other is not None:
                    found, said = other.areas, other.said
                    notes.append(why)
                else:
                    said += why
        unhonoured = _UNHONOURED if found is None else ""
        notes.append(f"avoid {name!r}{unhonoured}: {said}")
        areas.extend(found or [])
    return areas, notes


class _ReadAs(NamedTuple):
    areas: list[dict[str, Any]]
    said: str


def _read_as(
    name: str,
    ctx: ScorerContext,
    near: Sequence[LatLon],
    reach_m: float,
    area_id: str,
    home: Sequence[LatLon],
) -> tuple[_ReadAs | None, str]:
    """The street `name` can only be, closed, and the sentence that says so; or None, and where
    on the map there is one of that name, and which names here are the nearest to it.

    Only a name that no street on the whole map has is read as another. One that is ten kilometres
    off is a street the runner knows, and closing the one here that is spelled nearly so was a
    street they had never named.

    Each area keeps what the runner typed in `asked`, as every other does, and says in `read_as`
    what that was read as. So the request is as it was typed, and is looked up afresh for the
    next line (ADR 0117).
    """
    from longrun.core.data.street_names import telling
    from longrun.core.routing.street_near import meant, nearest

    if not telling(name):
        return None, (
            ". The streets could not be searched for it: it has no letter or number that this "
            "map can be searched by"
        )
    here = ctx.layers.street_names(ground(near, min(reach_m, NAMES_READ_M)))
    known = _on_the_map(name, ctx, home or near)
    if known is None and (one := meant(name, here)) is not None:
        found = street_area(
            one.name, ctx, near, area_id=area_id, reach_m=reach_m, home=home, read_as=True
        )
        if found.areas:
            areas = [
                {**area, "properties": {**area["properties"], "asked": name, "read_as": one.name}}
                for area in found.areas
            ]
            how = (
                "and that is the same name written another way"
                if one.letters == 0
                else "and that is the only name near this run within a letter or two of it"
            )
            if found.pointless is not None:
                how += ", but for the direction"
            return _ReadAs(areas, str(found.said)), (
                f"{READ_AS_SAID}{name!r} was read as {found.pointless or one.name}: no street on "
                f"this map has the name you gave, {how}."
            )
    if known is not None and known.really:
        where = (
            "near this run"
            if known.away_m <= NAME_SEARCH_M
            else f"{known.away_m / 1000:.0f} km from this run"
        )
        return None, (
            f". The map has it as another name of {known.really}, {where}: a street is avoided by "
            "the name it has on the map"
        )
    there = (
        f". The map has a street of that name {known.away_m / 1000:.0f} km from this run, and it "
        "is avoided once the line is drawn again near it"
        if known is not None
        else ""
    )
    like = nearest(name, here)
    if not like:
        return None, f"{there}. No street here has a name like it"
    return None, f"{there}. The nearest names here are {', '.join(like)}"


class _OnTheMap(NamedTuple):
    """A street called what the runner typed, somewhere on the whole map."""

    #: From the run's own points to the nearest of it.
    away_m: float
    #: What the map calls it, where what was typed is only another name of it.
    really: str | None = None


def _on_the_map(name: str, ctx: ScorerContext, run: Sequence[LatLon]) -> _OnTheMap | None:
    """The nearest street called `name` wherever on the whole map it is, by the comparison that
    closes one; `None` where no street has the name, or had it. Asked once for a plan.

    A street that has the name now comes before one that has it as another: Panos Place is also what
    Corbin Place is called, and was read as Palos Place.
    """
    asked = (name, tuple((p.lat, p.lon) for p in run))
    if asked not in ctx.names_asked:
        ctx.names_asked[asked] = _look_on_the_map(name, ctx, run)
    found: _OnTheMap | None = ctx.names_asked[asked]
    return found


def _look_on_the_map(name: str, ctx: ScorerContext, run: Sequence[LatLon]) -> _OnTheMap | None:
    import numpy as np
    import shapely
    from pyproj import CRS
    from shapely.geometry import MultiPoint

    from longrun.core.data.street_names import OTHER_NAMES, telling
    from longrun.core.geo.projections import transformer_to, utm_epsg
    from longrun.core.routing.street_match import own_rows, shown

    ways = ctx.layers.ways_named(ground(run, MAP_M), telling(name), others=True)
    shapes = ways.geometry.to_numpy()
    to = transformer_to(CRS.from_epsg(utm_epsg(run[0].lat, run[0].lon))).transform
    points = shapely.transform(MultiPoint([(p.lon, p.lat) for p in run]), to, interleaved=False)

    def away(lines: Any) -> Any:
        return shapely.distance(shapely.transform(lines, to, interleaved=False), points)

    tags = frame_tags(ways, only=("name", "ref", *OTHER_NAMES))
    own = own_rows(name, tags, shapes).rows
    if own.any():
        return _OnTheMap(float(away(shapes[own]).min()))
    others = [
        (row, piece)
        for row, each in enumerate(tags)
        for key in OTHER_NAMES
        for piece in str(each.get(key) or "").split(";")
    ]
    rows = np.array([row for row, _ in others], dtype=int)
    if not len(rows):
        return None
    own = own_rows(name, [{"name": piece} for _, piece in others], shapes[rows]).rows
    if not own.any():
        return None
    metres = away(shapes[rows[own]])
    nearest = int(metres.argmin())
    called = tags[int(rows[own][nearest])].get("name")
    really = shown(called) if isinstance(called, str) else "a street with no name of its own"
    return _OnTheMap(float(metres[nearest]), really)


def not_honoured(name: str, policy: RoutingPolicy) -> str | None:
    """Why `policy` closes nothing for `name`, or None when it does.

    Asked of the areas and not of the notes: a name past the lookup cap has neither.
    """
    if any((a.get("properties") or {}).get("asked") == name for a in policy.avoid_polygons):
        return None
    said = [note for note in policy.notes if note.startswith(f"avoid {name!r}")]
    if said and not said[0].startswith(f"avoid {name!r}{_UNHONOURED}"):
        return None  # The ground of it is closed already, under another spelling.
    return said[0] if said else f"avoid {name!r} was not honoured: it was not looked up"


def not_near(name: str) -> str:
    """What the note says of a name nothing near the run has, as it says it."""
    return f"{name!r}{_UNHONOURED}: {_NOT_HERE}"


def ground(near: Sequence[LatLon], buffer_m: float) -> Corridor:
    """The box around these points and `buffer_m` more."""
    from longrun.core.models.geometry import BBox, Corridor

    lats, lons = [p.lat for p in near], [p.lon for p in near]
    box = BBox(min_lon=min(lons), min_lat=min(lats), max_lon=max(lons), max_lat=max(lats))
    return Corridor(route_id="avoid", buffer_m=buffer_m, bbox=box)


def _title(place: Place) -> str:
    """What a place is called, without where it is."""
    return place.name.partition(",")[0].strip()


_UNHONOURED = " was not honoured"

#: What is added of a name that was taken for a place where nobody could say it was no street.
NO_STREETS_SAID = "No map of the streets here is loaded, so no street of that name was looked for"

#: How the reason begins where no street and no place here has the name.
_NOT_HERE = "no street called "


def _place_area(
    name: str,
    ctx: ScorerContext,
    near: Sequence[LatLon],
    reach_m: float,
    area_id: str,
    *,
    streets: bool,
) -> tuple[list[dict[str, Any]] | None, str]:
    """The place called `name` where the run can go, closed all over - or why it is not.

    The geocoder is asked only about that ground (`viewbox`), and what it answers is held to it:
    left to itself its best "Highway 19" is in Kazakhstan, and closing that is reported as an
    avoid that was kept. The nearest to the run is the one meant. `streets` is whether the
    street layer was searched, and then a name that says it is a street's is not asked about.
    """
    from shapely.geometry import MultiPoint, Point, box

    from longrun.core.data.geocode import geocode
    from longrun.core.data.street_names import says_a_street, spelled
    from longrun.core.geo.segments import corridor_polygon
    from longrun.core.routing.street_match import shown

    if not near:
        return None, "the run has no point yet for it to be near, so it was not avoided"
    none = f"{_NOT_HERE}{name} was found near this route, so it was not avoided"
    if streets and says_a_street(name):
        return None, none
    if not streets:
        none += " (no map of the streets here is loaded)"
    here = corridor_polygon(ground(near, reach_m))
    west, south, east, north = here.bounds
    # Outward to a tenth of a degree, so that a line drawn a little otherwise asks the same.
    view = (floor(west * 10), floor(south * 10), ceil(east * 10), ceil(north * 10))
    found = geocode(name, ctx, viewbox=tuple(edge / 10 for edge in view))

    def extent(place: Place) -> Any:
        if place.bbox is None:
            return Point(place.lon, place.lat)
        south, north, west, east = place.bbox
        return box(west, south, east, north)

    close = [place for place in found.places if extent(place).intersects(here)]
    if not close:
        failed = f". It could not be looked up as a place: {found.reason}" if found.failed else ""
        return None, none + failed
    exact = [p for p in close if p.category in GROUNDS and spelled(_title(p)) == spelled(name)]
    if not exact and (roads := [p for p in close if p.category == "highway"]):
        # The box of one block of it would be closed, and the rest of the street left open.
        called = dict.fromkeys(shown(_title(p)) for p in roads if p.kind not in NOT_A_STREET)
        if not called:
            return None, f"{none}. What the geocoder has of that name is a stop or a junction"
        return None, (
            f"{none}. The geocoder has {' and '.join(called)} for it: a street is avoided by "
            "the name it has on the map"
        )
    points = MultiPoint([(p.lon, p.lat) for p in near])
    place = min(exact or close, key=lambda place: extent(place).distance(points))
    area = area_for(place, area_id=area_id)
    if area is None:
        return None, (
            f"its extent is larger than {MAX_AREA_KM2:g} km2, and closing that much would take "
            "the streets around it with it"
        )
    closed = {**area, "properties": {**area["properties"], "asked": name}}
    ctx.budget.looked_up.append(found.coverage(place.name))
    said = f"closed whole, as a place and not a street: {place.name}"
    return [closed], said if streets else f"{said}. {NO_STREETS_SAID}"


def street_area(
    name: str,
    ctx: ScorerContext,
    near: Sequence[LatLon],
    *,
    area_id: str = "avoid",
    reach_m: float = NAME_SEARCH_M,
    home: Sequence[LatLon] = (),
    read_as: bool = False,
) -> Looked:
    """The street called `name` near the run, closed to running along it - or why it cannot be.

    It is looked for within `reach_m` of the box around `near`. `said` is which names were closed
    and how many pieces and streets that is, or that there is too much of it to close. Neither is
    given where there is no such street, which hands the name to `_place_area`.

    Every street the name could mean is closed (`own_rows`). One the runner did not mean costs
    a detour they can read about, and one left open is the road they asked to stay off. A street
    is said to be far when all of it is, `NAME_SEARCH_M` from the run's own points: it is closed
    in case the line goes there, and the runner may have meant another.

    The areas touch what runs along the street and leave open what crosses it
    (`street_block`). Those after the first, where there are any, are what is dear: the corners
    beside its crossings, and longer ways that are partly along it.
    """
    if not near:
        return Looked()
    import numpy as np
    import shapely
    from pyproj import CRS
    from shapely.geometry import mapping

    from longrun.core.data.file_store import LayerNotFound
    from longrun.core.data.street_names import telling
    from longrun.core.geo.projections import transformer_from, transformer_to, utm_epsg
    from longrun.core.geo.segments import corridor_polygon
    from longrun.core.routing.street_block import CORNER_COST, NOT_WALKED, block
    from longrun.core.routing.street_match import STREET_PAD_M, own_rows, shown, what_it_took

    if not (words := telling(name)):
        return Looked(searched=True)  # Nothing to search by, and with that every way answers.
    try:
        ways = ctx.layers.ways_named(ground(near, reach_m), words)
    except (LayerNotFound, FileNotFoundError, KeyError):
        return Looked()

    beside_home = corridor_polygon(ground(home or near, NAME_SEARCH_M))
    tags, shapes = frame_tags(ways, only=("name", "ref")), ways.geometry.to_numpy()
    match = own_rows(name, tags, shapes, near=beside_home)
    own = match.rows
    if not own.any():
        return Looked(searched=True)

    centre = shapely.centroid(shapely.union_all(shapes[own]))
    crs = CRS.from_epsg(utm_epsg(centre.y, centre.x))

    def local(lines: Any) -> Any:
        return shapely.transform(lines, transformer_to(crs).transform, interleaved=False)

    street = local(shapes[own])
    km = float(shapely.length(street).sum()) / 1000
    took = what_it_took(match.labels, street)
    if km > MAX_STREET_KM:
        said = (
            f"{took} near the run come to {km:.0f} km, more than the {MAX_STREET_KM:g} km that "
            "one name may close"
        )
        return Looked(said=said, searched=True)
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
            "properties": {"street": match.street, "asked": name, **properties},
            "geometry": round_coordinates(mapping(back)),
        }

    areas = []
    if not found.closed.is_empty:
        areas.append(feature(found.closed, "", {}))
    if not found.corners.is_empty:
        areas.append(feature(found.corners, "-corners", {"multiply_by": 1 / CORNER_COST}))
    for level, (cost, area) in enumerate(sorted(found.partly.items())):
        areas.append(feature(area, f"-partly-{level}", {"multiply_by": round(1 / cost, 4)}))
    said = f"closed to running along it, not to crossing it: {took}"
    # Of a name that was read as another, the sentence on that says it, by what was typed.
    if match.directionless and not read_as:
        said = (
            f"no street near this run is called {name}. The one whose name differs only by the "
            f"direction is {said}"
        )
    if not shapely.intersects(shapes[own], beside_home).any():
        points = local(shapely.points([(p.lon, p.lat) for p in home or near]))
        away = float(shapely.distance(points[:, None], street[None, :]).min()) / 1000
        said = (
            f"no street of that name is within {NAME_SEARCH_M / 1000:g} km of the run's own "
            f"points. The nearest is {away:.0f} km from them, and is {said}"
        )
    longest = str(match.labels[int(shapely.length(street).argmax())])
    pointless = shown(longest) if match.directionless else None
    return Looked(areas, said, searched=True, pointless=pointless)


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


def named_area(area: dict[str, Any]) -> str | None:
    """The name a runner gave for an area to avoid, or `None` for one they drew."""
    asked = (area.get("properties") or {}).get("asked")
    return str(asked) if asked else None


def drawn_ground(area: dict[str, Any]) -> Any:
    """The ground an area to avoid takes in, as a shape that can be cut and measured.

    Corners clicked out of order make edges that cross, and GEOS will not cut such a shape: it
    raised, and the edit was lost with it (results/187). By "structure", as `standing.Note.covers`
    does and for its reason. A plan stored before `area_from_polygon` saw to it may hold one.
    """
    from shapely.geometry import shape

    return _uncrossed(shape(area.get("geometry") or area))


def _uncrossed(ground: Any) -> Any:
    from shapely import make_valid

    if ground.is_valid:
        return ground
    return make_valid(ground, method="structure", keep_collapsed=False)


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
        # Before it is measured: the two halves of a figure of eight take from each other.
        polygon = _uncrossed(shape(raw))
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
    "Looked",
    "MAX_AREA_KM2",
    "MAX_STREET_KM",
    "NAME_SEARCH_M",
    "POINT_RADIUS_M",
    "area_for",
    "area_from_polygon",
    "LOOSENED",
    "closed_streets",
    "named_area",
    "ground",
    "loosened",
    "not_honoured",
    "not_near",
    "READ_AS_SAID",
    "polygons_for_names",
    "street_area",
    "without_streets",
]
