"""Water, toilets, food and parks along the route (scope 7.5).

`services_along` from scope 7.5, and only that. **`resupply_schedule` is deliberately not
here**: "which services are open at arrival" and "max dry gap in minutes" need opening
hours and an ETA vector, and until the pacing model is wired in, a gap in minutes would be
a gap in metres with a guessed pace stapled to it. Distance is what the layers actually
support, so distance is what this returns.

That is also why this scorer raises **no flags**. Every services threshold scope 8.3 states
is in minutes and belongs to the profile's `water_gap_max_min` / `toilet_gap_max_min`;
converting metres to minutes here would be inventing the very number that is missing. The
measurements — per-segment distance to the next service of each kind, and the largest gap
on the route — are the honest half, and they are exactly what `resupply_schedule` will
divide by pace.

Urgent care is the exception to both: nothing else asks about its hours, so they are read here,
at the hour the run is nearest to it (ADR 0153).

Three details worth stating:

* **The buffer is a real distance from the line**, not the corridor bounding box. A
  fountain 350 m off the route is a 700 m round trip, which is not a refill a runner takes.
* **A fountain is water only if somebody says it is** (ADR 0078). OSM's `amenity=fountain`
  is the ornamental kind by definition, and drinkable where it also says `drinking_water=yes`.
  Counting every one as a refill put 19 basins tagged `drinking_water=no` into the water of
  a desert golden, and hid the dry gap a runner would have carried for.
* **Urgent care is a place, once** (ADR 0113). Overture files physicians, wards and a pet
  hospital under `emergency_department`, and lists one emergency room under each of its doctors;
  OSM draws the hospital round them all. So an emergency department has to say it is one, a
  doctor's name is not a place to be taken to, and a hospital with its emergency room is one
  entry.
* **A missing parks layer degrades one value, not the scorer.** `in_park` becomes unknown,
  confidence drops, and an unchecked coverage entry says so — while water and toilets carry
  on being reported (scope 3.6).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, NamedTuple

import shapely
from shapely.geometry import Point
from shapely.strtree import STRtree

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.jurisdictions import UNNAMED_PARK
from longrun.core.geo.gpx import haversine_m
from longrun.core.geo.segments import DEFAULT_CORRIDOR_BUFFER_M, corridor
from longrun.core.models.context import once_a_pass
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.geometry import LatLon, Route, Segment
from longrun.core.models.measurement import ScorerResult, SegmentMeasurement
from longrun.core.models.waypoint import PlanWaypoint, WaypointKind
from longrun.core.pacing.model import eta_at_distance
from longrun.core.scorers._common import (
    ROUTE_SUMMARY_ID,
    RouteFrame,
    frame_tags,
    route_frame,
    tagged_rows,
)
from longrun.core.scorers._hours import is_open, next_open, sun_at
from longrun.core.scorers.base import record_coverage, unavailable
from longrun.core.scorers.crossings import NODES_LAYER

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.features import FeatureKind, FeatureSet
    from longrun.core.scorers._hours import SunOn

name = "services_along"

#: Categories the plan sheet reports, and the raw amenity kinds that feed each. OSM and
#: Overture disagree about singular and plural, so both are accepted.
#: These four keys are `WaypointKind` members verbatim, which is why nothing here maps
#: between the two vocabularies. If another category is ever added it needs a kind too, or
#: it silently stops reaching the GPX.
SERVICE_CATEGORIES: dict[WaypointKind, tuple[str, ...]] = {
    "water": (
        "water",
        "drinking_water",
        "water_point",
        "drinking_fountain",
        "fountain",
        "water_tap",
    ),
    "toilet": ("toilet", "toilets"),
    "food": ("food", "cafe", "convenience", "supermarket", "fast_food", "restaurant", "deli"),
    "medical": ("medical", "urgent_care", "emergency_department", "hospital", "clinic"),
}

#: The categories with a gap worth measuring: what a runner uses up between stops.
#: Medical care is asked a different question - how near is the nearest - below.
RESUPPLY_CATEGORIES: tuple[WaypointKind, ...] = ("water", "toilet", "food")

#: Water kinds that are drinkable only where a tag says so. A `man_made=water_tap` on a
#: cemetery wall is for watering cans as often as for people.
DRINKABLE_IF_TAGGED = frozenset({"fountain", "water_tap"})

#: Tags by which OSM says a source is or is not for drinking.
DRINKABLE_TAGS = ("drinking_water", "drinkable")

#: What OSM's `access` says of a tap or a toilet that a runner going by may not use.
NOT_FOR_RUNNERS = frozenset(
    "private no permit residents employees staff guests members students school passengers "
    "key".split()
)

#: How a tap or a toilet says that it does not work, is gone, or is past an airport's security.
OF_NO_USE = {
    "disused": {"yes"},
    "abandoned": {"yes"},
    "working": {"no"},
    "airside": {"yes"},
    "operational_status": {"broken", "closed", "out_of_order"},
    "wetap:status": {"broken"},
    "condition": {"broken", "not working"},
}

#: The months of each season, as OSM's `seasonal` names them.
SEASONS = {
    "winter": (12, 1, 2),
    "spring": (3, 4, 5),
    "summer": (6, 7, 8),
    "autumn": (9, 10, 11),
    "fall": (9, 10, 11),
}

#: When a place that says it is seasonal, and not which season, is taken to be shut: the months
#: in which a pipe out of doors is drained.
DRAINED = (11, 12, 1, 2, 3)

#: What a place says of its hours where it is not known to be open and not known to be shut. The
#: watch files choose between two places by these words (`export/course.py`).
NO_HOURS = "hours not on the map"
UNREAD_HOURS = "hours on the map not understood; may be shut"

#: Of urgent care, which nobody arrives at: the hour is when the run is nearest to it.
OPEN_IN_PASSING = "open when you pass"

#: Scope 7.5's `buffer_m`. 200 m off the line is a 400 m round trip: a detour a runner
#: will take for water and would not take for a view.
DEFAULT_BUFFER_M = 200.0

#: How far off the route urgent care still counts (ADR 0078). Not a detour a runner takes:
#: it is where somebody drives them, or where an hour's walk becomes twenty minutes'.
MEDICAL_REACH_M = 2_000.0

#: How many of them are marked on the map: a downtown has a dozen, and the nearest few are
#: the answer.
MEDICAL_WAYPOINTS = 5

#: Overture's shops, cafes and clinics, beside OSM's `amenities`. Optional everywhere.
PLACES_LAYER = "places"

#: An Overture place this near an OSM service of the same category is the same place. The
#: two are placed by different people - a rooftop, a street address, a door - and a block
#: of cafes is not one cafe, so a shared name is believed further than a shared category.
SAME_PLACE_M = 40.0
SAME_NAME_M = 150.0

#: And this near one that OSM says is private or broken, which the other source does not say. Less
#: than the first, because a public tap across a yard from a private one is worth having.
SAME_REFUSED_M = 20.0

#: An emergency room this near a hospital, or another emergency room, is that hospital's: a
#: ward block across, and less than from one hospital of a medical district to the next.
SAME_WARD_M = 150.0

#: Two medical places of one name this near one another are one campus, drawn at its middle by
#: one source and at its door by the other.
SAME_CAMPUS_M = 400.0

#: What a hospital's name says besides which one it is.
CARE_WORDS = frozenset(
    "a and at the of er ed emergency room department dept division urgent care walk in clinic "
    "hospital medical medicine center centre health healthcare campus services trauma".split()
)

#: A hospital for children is another hospital, whatever else its name has.
CHILDRENS = frozenset("children childrens child kids pediatric pediatrics".split())

#: How an emergency department's name says that it is one, rather than a doctor or a ward of it.
SAYS_EMERGENCY = re.compile(
    r"\b(emergenc|emergeny|urgent|hospital\b|medical cent|express ?care|complete care|er\b|ed\b)",
    re.IGNORECASE,
)

#: A hospital of the Department of Veterans Affairs, by its name. A town's own "Veterans Memorial
#: Hospital" is not one.
VETERANS = re.compile(r"\bVA\b|\bveterans\b(?! memorial)", re.IGNORECASE)
FOR_CHILDREN = re.compile(r"\bchildren(['’]?s)?\b|\bpa?ediatric", re.IGNORECASE)

#: A clinician's degree, after a name: "Florence Bourgeois, MD, MPH", "Adrienne Hughes, M.D.".
DEGREE = re.compile(r"[\s,](M\.? ?[Dd]|D\.?O|D\.?P\.?M|PA-C|[AFP]?\.?N\.?P)\.?(?=$|[\s,:|])")

#: How a place's own name says that it is no use to a runner: "Via Lago (Closed)", "7-Eleven -
#: Closed", "Jettison.md Boston, No Walk Ins". The last was the nearest urgent care of a run.
SAYS_SHUT = re.compile(r"[(\-]\s*(\w+ )?closed\b|\bis closed\b|\bno walk[- ]?ins?\b", re.IGNORECASE)

#: The adapter kind that holds a city's own fountains and toilets, and what coverage calls it.
FACILITY_KIND: FeatureKind = "park_facility"

PARKS_LAYER = "parks"

#: Confidence for a segment measured without park boundaries.
PARKS_UNKNOWN_CONFIDENCE = 0.8


def category_of(tags: dict[str, Any], *, refused: bool = False) -> WaypointKind | None:
    """Which service category a point belongs to, or None if it is not a service.

    None too for a water source nobody may drink from, a fountain nobody says is for
    drinking, a clinic or hospital that does not say it takes emergencies, and a place whose own
    name says it is closed. And for a tap, a toilet or a shop that is private, broken or gone:
    a runner told to carry less for one goes without (ADR 0137). `refused` asks for those, and
    for nothing else: what each would have been.
    """
    if SAYS_SHUT.search(str(tags.get("name", "") or "")):
        return None
    kind = str(tags.get("kind", "")).strip().lower()
    amenity = str(tags.get("amenity", "")).strip().lower()
    for category, kinds in SERVICE_CATEGORIES.items():
        matched = next((word for word in (kind, amenity) if word in kinds), None)
        if matched is None:
            continue
        if category == "water" and not _drinkable(matched, tags):
            return None
        if category == "medical" and not _takes_walk_ins(matched, tags):
            return None
        shut_out = category in RESUPPLY_CATEGORIES and not _to_be_used(tags)
        return category if shut_out is refused else None
    return None


def _said(tags: dict[str, Any], key: str) -> set[str]:
    """The values of a tag, of which OSM allows several: `spring;summer;autumn`."""
    words = str(tags.get(key, "") or "").lower().split(";")
    return {word.strip() for word in words} - {"", "nan"}


def _to_be_used(tags: dict[str, Any]) -> bool:
    access = _said(tags, "access")
    if access and access <= NOT_FOR_RUNNERS:
        return False
    return not any(words & _said(tags, key) for key, words in OF_NO_USE.items())


def for_customers(tags: dict[str, Any]) -> bool:
    """Whether a place is for those who buy something there."""
    return "customers" in (access := _said(tags, "access")) and access <= {
        "customers",
        *NOT_FOR_RUNNERS,
    }


def _season(tags: dict[str, Any]) -> set[str]:
    return (_said(tags, "seasonal") | _said(tags, "drinking_water:seasonal")) - {"no"}


def _odd_season(tags: dict[str, Any]) -> bool:
    """Whether it says it has a season that is not one of those known here."""
    return bool(_season(tags) - SEASONS.keys() - {"yes"})


def no_hours(tags: dict[str, Any]) -> bool:
    """Whether the map says nothing of when a place is open, which is not the same as saying
    something that is not understood."""
    return not _said(tags, "opening_hours") and not _odd_season(tags)


def open_when(tags: dict[str, Any], when: datetime, sun: SunOn | None = None) -> bool | None:
    """Whether a place is open, by its season and by its hours. `None` where that is not known:
    what it says is not understood, or it says nothing (`no_hours`; ADR 0153)."""
    season = _season(tags)
    if season and season <= SEASONS.keys():
        if not any(when.month in SEASONS[each] for each in season):
            return False
    elif season == {"yes"} and when.month in DRAINED:
        return False
    if not _said(tags, "opening_hours"):
        return None
    state = is_open(str(tags["opening_hours"]), when, sun)
    return None if state and _odd_season(tags) else state


def hours_said(tags: dict[str, Any], state: bool | None, if_open: str) -> str:
    """What to say of a place that is not known to be shut."""
    if state:
        return if_open
    return NO_HOURS if no_hours(tags) else UNREAD_HOURS


def sun_over(route: Route, etas: list[datetime], ctx: ScorerContext) -> SunOn:
    """The day's sun at the start, for hours written as `sunrise-sunset`.

    One place for the whole route: a park's dawn-to-dusk fountain fifteen kilometres on
    sees the same sunrise to within a minute, and the events are computed only if some
    service's hours actually mention the sun.
    """
    from longrun.core.geo.solar import utc_offset_for

    lat, lon = route.points[0].lat, route.points[0].lon
    offset, _ = utc_offset_for(lat, lon, etas[0], ctx.utc_offset_hours)
    return sun_at(lat, lon, offset)


def _drinkable(kind: str, tags: dict[str, Any]) -> bool:
    said = {str(tags.get(key, "") or "").strip().lower() for key in DRINKABLE_TAGS}
    if "no" in said:
        return False
    return kind not in DRINKABLE_IF_TAGGED or "yes" in said


def _takes_walk_ins(kind: str, tags: dict[str, Any]) -> bool:
    """Whether a runner who is hurt can turn up. An OSM `hospital` may be a psychiatric
    unit and a `clinic` a dermatologist, so those two must say so. Overture's own category says
    it of the rest, except of a doctor, or of an "emergency department" that is a laboratory."""
    name = str(tags.get("name", "") or "")
    if kind not in ("hospital", "clinic"):
        # A surgeon's own name can hold the word: "Physician, MD: Emergency Medicine".
        if DEGREE.search(name) or re.search(r"\bpet\b|veterinar", name, re.IGNORECASE):
            return False
        return kind != "emergency_department" or not name or bool(SAYS_EMERGENCY.search(name))
    if str(tags.get("emergency", "") or "").strip().lower() == "yes":
        return True
    if str(tags.get("urgent_care", "") or "").strip().lower() == "yes":
        return True
    return kind == "clinic" and "urgent" in name.lower()


def all_kinds(categories: Iterable[WaypointKind] = RESUPPLY_CATEGORIES) -> list[str]:
    """Every raw kind worth asking the store for."""
    return [kind for category in categories for kind in SERVICE_CATEGORIES[category]]


@dataclass(frozen=True)
class Service:
    """One place a runner can use, found beside the route."""

    category: WaypointKind
    lat: float
    lon: float
    cum_m: float
    offset_m: float
    tags: dict[str, Any] = field(repr=False)
    layer: str = "amenities"

    @property
    def label(self) -> str:
        return str(self.tags.get("name") or self.category)


def find_services(
    route: Route,
    ctx: ScorerContext,
    *,
    buffer_m: float = DEFAULT_BUFFER_M,
    categories: Sequence[WaypointKind] = RESUPPLY_CATEGORIES,
    frame: RouteFrame | None = None,
    ground: tuple[float, float] | None = None,
) -> list[Service]:
    """OSM's services beside the route, and those only Overture or the city has (ADR 0078).

    The one reader of all three, so `services_along`, `resupply_schedule` and the
    start-time sweep cannot disagree about where the water is. Raises `LayerNotFound` when
    there are no `amenities`; a missing `places` layer is the ordinary case and adds nothing.

    OSM first, whole and in its own order. A place it already has is not added again, and
    OSM's copy is the one kept: it may carry opening hours, which Overture's cannot, and
    somebody has stood in front of it.

    `ground` is a stretch of the route, in metres along it: how near each place is to that and
    where on it, whatever the rest of the route goes past.
    """
    asked = ("services", buffer_m, tuple(categories), ground)

    def look() -> list[Service]:
        if ground is None:
            line = frame or route_frame(route, ctx)
            return _find(route, ctx, buffer_m, categories, line)
        points = [p for p in route.points if ground[0] <= p.cum_dist_m <= ground[1]]
        if len(points) < 2:
            return []
        first_m = points[0].cum_dist_m
        rebased = [p.model_copy(update={"cum_dist_m": p.cum_dist_m - first_m}) for p in points]
        part = RouteFrame(route.model_copy(update={"points": rebased}))
        found = _find(route, ctx, buffer_m, categories, part)
        return [replace(each, cum_m=first_m + each.cum_m) for each in found]

    return [*once_a_pass(ctx, route, asked, look)]


def _find(
    route: Route,
    ctx: ScorerContext,
    buffer_m: float,
    categories: Sequence[WaypointKind],
    frame: RouteFrame,
) -> list[Service]:
    around, kinds = corridor(route, buffer_m=buffer_m), all_kinds(categories)
    mapped = ctx.layers.points_in_corridor(around, kinds)
    found = _located(mapped, frame, buffer_m, categories, "amenities")
    others: list[Service] = []
    try:
        places = ctx.layers.points_in_corridor(around, kinds, layer=PLACES_LAYER)
        others += _located(places, frame, buffer_m, categories, PLACES_LAYER)
    except (LayerNotFound, FileNotFoundError):
        pass
    if {"water", "toilet"} & set(categories):
        others += _facilities(park_facilities(route, ctx, buffer_m), frame, buffer_m, categories)
    refused = (
        _located(mapped, frame, buffer_m + SAME_REFUSED_M, categories, "amenities", refused=True)
        if others
        else []
    )
    for place in others:
        if any(
            place.category == each.category
            and haversine_m(place.lat, place.lon, each.lat, each.lon) <= SAME_REFUSED_M
            for each in refused
        ):
            continue
        # A second pass of one place carries the very same tags, and is not a duplicate of it.
        if not any(held.tags is not place.tags and _same_place(place, held) for held in found):
            found.append(place)
    return _each_campus_once(found) if "medical" in categories else found


class CityLists(NamedTuple):
    """What the cities on a route list, and whose each list is."""

    found: FeatureSet
    #: Adapter name to attribution source. Coverage names the publisher rather than the kind,
    #: because some of these lists are CC BY and the sheet owes the credit.
    sources: dict[str, str]


def park_facilities(
    route: Route, ctx: ScorerContext, buffer_m: float = DEFAULT_BUFFER_M
) -> CityLists | None:
    """The fountains and toilets a city lists as its own (scope 7.5's "local park-facility
    datasets as optional adapters"), or None where no city on the route has such a dataset.

    Optional is the difference from `closures`: only a jurisdiction somebody claims is asked,
    so a city that publishes no list is not reported as a place nobody checked.
    """
    from longrun.core.data.jurisdictions import jurisdictions_for, route_jurisdictions
    from longrun.core.geo.segments import corridor_polygon

    if ctx.features is None:
        return None
    scan = route_jurisdictions(route, ctx)
    claims = {
        j.id: ctx.features.adapters_for(FACILITY_KIND, j)
        for j in jurisdictions_for(FACILITY_KIND, scan)
    }
    asked = [j for j in scan.jurisdictions if claims.get(j.id)]
    if not asked:
        return None
    around = corridor(route, buffer_m=max(buffer_m, DEFAULT_CORRIDOR_BUFFER_M))
    found = ctx.features.fetch(
        FACILITY_KIND, asked, corridor_polygon(around), ctx.clock.now().date()
    )
    return CityLists(found, {c.name: c.source for claim in claims.values() for c in claim})


def _facilities(
    listed: CityLists | None,
    frame: RouteFrame,
    buffer_m: float,
    categories: Collection[WaypointKind],
) -> list[Service]:
    out: list[tuple[WaypointKind, float, float, dict[str, Any]]] = []
    for feature in listed.found.features if listed is not None else ():
        if feature.geometry.get("type") != "Point":
            continue
        tags: dict[str, Any] = {"kind": feature.category, "name": feature.name}
        # Written in OSM's syntax by the catalog row; a clock with seconds is not in it.
        hours = re.sub(r"(\d\d:\d\d):\d\d", r"\1", feature.hours or "")
        if re.search(r"\d", hours):
            tags["opening_hours"] = hours
        category = category_of(tags)
        if category is None or category not in categories:
            continue
        lon, lat = (float(v) for v in feature.geometry["coordinates"][:2])
        out.append((category, lon, lat, tags))
    return _passed(out, frame, buffer_m, FACILITY_KIND)


def _passed(
    asked: Sequence[tuple[WaypointKind, float, float, dict[str, Any]]],
    frame: RouteFrame,
    buffer_m: float,
    layer: str,
) -> list[Service]:
    """Each place, once for each time the route comes by it.

    Every pass, because a shop shut at kilometre 10 may be open at kilometre 70 and a tap
    beside an out-and-back is met twice (ADR 0090). Urgent care is asked how near it is and
    not when it is met, so a clinic is one clinic.
    """
    lons, lats = [lon for _, lon, _, _ in asked], [lat for _, _, lat, _ in asked]
    out: list[Service] = []
    for (category, lon, lat, tags), near in zip(
        asked, frame.all_passes(lons, lats, buffer_m), strict=True
    ):
        if category not in RESUPPLY_CATEGORIES:
            near = [at for at in (frame.locate(lon, lat),) if at[1] <= buffer_m]
        out += [Service(category, lat, lon, cum_m, off_m, tags, layer) for cum_m, off_m in near]
    return out


def _located(
    points: Any,
    frame: RouteFrame,
    buffer_m: float,
    categories: Collection[WaypointKind],
    layer: str,
    *,
    refused: bool = False,
) -> list[Service]:
    if len(points) == 0:
        return []
    out: list[tuple[WaypointKind, float, float, dict[str, Any]]] = []
    for tags, geometry in tagged_rows(points[frame.goes_near(points.geometry, buffer_m)]):
        category = category_of(tags, refused=refused)
        if category is None or category not in categories:
            continue
        # `geometry.y` is the latitude and `.x` the longitude: the layers are WGS84.
        out.append((category, geometry.x, geometry.y, tags))
    return _passed(out, frame, buffer_m, layer)


#: No two places this far apart in latitude alone are one, whatever they are called.
_FAR_APART_DEG = max(SAME_PLACE_M, SAME_NAME_M, SAME_WARD_M, SAME_CAMPUS_M) / 100_000.0


def _same_place(place: Service, held: Service) -> bool:
    if place.category != held.category or abs(place.lat - held.lat) > _FAR_APART_DEG:
        return False
    apart = haversine_m(place.lat, place.lon, held.lat, held.lon)
    if apart <= SAME_PLACE_M:
        return True
    if place.category == "medical":
        kinds = {str(s.tags.get("kind") or "") for s in (place, held)}
        ward = "emergency_department" in kinds and kinds <= {"emergency_department", "hospital"}
        return (ward and apart <= SAME_WARD_M) or _same_campus(place, held)
    name, other = (str(s.tags.get("name") or "").casefold().strip() for s in (place, held))
    return bool(name) and name == other and apart <= SAME_NAME_M


def _same_campus(place: Service, held: Service) -> bool:
    """Whether two medical places are one by name: "Boston Medical Center" and "Trauma and
    Emergency Services at Boston Medical Center".

    A hospital inside another's name is not that one. Two of OSM's are one only when their
    names say the same, and nothing for children is one with what is not: a runner in Portland
    was sent to Randall Children's at Legacy Emanuel, with Legacy Emanuel not on the sheet.
    """
    if haversine_m(place.lat, place.lon, held.lat, held.lon) > SAME_CAMPUS_M:
        return False
    if _takes_emergencies(place) != _takes_emergencies(held):
        return False
    which, other = _which_one(place), _which_one(held)
    if not (which and other):
        return False
    if which == other:
        return True
    if (which ^ other) & CHILDRENS or place.layer == held.layer == "amenities":
        return False
    return other < which


def _which_one(place: Service) -> frozenset[str]:
    """The words of a medical place's name that say which one it is."""
    name = re.sub(r"['’.]", "", str(place.tags.get("name") or "")).lower()
    return frozenset(re.findall(r"[^\W_]+", name)) - CARE_WORDS


def _takes_emergencies(place: Service) -> bool:
    kind = str(place.tags.get("kind") or "")
    return kind in {"hospital", "emergency_department"} or place.tags.get("emergency") == "yes"


def _each_campus_once(found: list[Service]) -> list[Service]:
    """Two places of one source and one name, as the nearer of the two."""
    kept: list[Service] = []
    for service in sorted(found, key=lambda s: s.offset_m if s.category == "medical" else -1.0):
        if service.category != "medical" or not any(
            held.category == "medical"
            and held.layer == service.layer
            and (_same_campus(service, held) or _same_campus(held, service))
            for held in kept
        ):
            kept.append(service)
    return kept


def max_gap_m(positions: list[float], length_m: float) -> float:
    """The longest stretch with nothing ahead of you, start and finish included.

    An empty list is a gap of the whole route, which is the correct answer and not a
    missing one: it is what a route with no water on it looks like.
    """
    marks = [0.0, *sorted(positions), length_m]
    return max(b - a for a, b in zip(marks[:-1], marks[1:], strict=True))


def _next_ahead(positions: list[float], cum_m: float) -> float | None:
    ahead = [position for position in positions if position >= cum_m]
    return min(ahead) - cum_m if ahead else None


def _parks(route: Route, ctx: ScorerContext, buffer_m: float) -> list[tuple[Any, str]] | None:
    """Park polygons meeting the corridor with their names, or None when no layer exists."""
    try:
        frame = ctx.layers.polygons_intersecting(corridor(route, buffer_m=buffer_m), PARKS_LAYER)
    except LayerNotFound:
        return None
    # A national forest has a hundred thousand corners, and is asked about every segment and tap.
    shapely.prepare(frame.geometry.values)
    named = zip(frame.geometry, frame_tags(frame), strict=True)
    return [
        (shape, str(tags.get("name") or "").strip()) for shape, tags in named if shape is not None
    ]


def services_along(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
    buffer_m: float = DEFAULT_BUFFER_M,
    types: Collection[WaypointKind] | None = None,
) -> ScorerResult:
    """Distance to the next water, toilet and food, and the nearest urgent care (scope 7.5).

    `etas` is read for urgent care alone, whose hours nothing else asks about (ADR 0153): the
    hours of the rest are `resupply_schedule`'s. The day matters besides: a city's own list is
    fetched on the clock's date, and a refresh asks again.

    `types` narrows the answer to some of `SERVICE_CATEGORIES` - scope 7.5's own argument,
    for a caller asking one question of the tool. A plan asks about all of them.
    """
    wanted = tuple(c for c in SERVICE_CATEGORIES if types is None or c in types)
    resupply = tuple(c for c in wanted if c in RESUPPLY_CATEGORIES)
    frame = route_frame(route, ctx)
    try:
        found = find_services(route, ctx, buffer_m=buffer_m, categories=resupply, frame=frame)
    except LayerNotFound:
        return unavailable(name, "no amenities layer: services not established")

    parks = _parks(route, ctx, max(buffer_m, DEFAULT_CORRIDOR_BUFFER_M))
    positions: dict[WaypointKind, list[float]] = {c: [] for c in resupply}
    watered: set[int] = set()
    # The lat/lon was in hand here from M1 and thrown away on the next line, so a stored
    # plan could not say where the water was (scope 9).
    result = ScorerResult(name=name)
    for service in found:
        positions[service.category].append(service.cum_m)
        inside = _containing(service, parks) if service.category == "water" else []
        watered.update(inside)
        named = [parks[i][1] for i in inside if parks and parks[i][1] not in ("", UNNAMED_PARK)]
        result.waypoints.append(_waypoint(service, f"in {named[0]}" if named else None))
    for marks in positions.values():
        marks.sort()

    shapes = None if parks is None else STRtree([shape for shape, _ in parks])
    for segment in segments:
        values: dict[str, float | int | str | bool | None] = {}
        for category, marks in positions.items():
            values[f"dist_to_{category}_m"] = _next_ahead(marks, segment.cum_start_m)
        values["in_park"] = None if shapes is None else _in_park(route, segment, shapes)
        result.measurements.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values=values,
                confidence=PARKS_UNKNOWN_CONFIDENCE if parks is None else 1.0,
            )
        )

    summary: dict[str, float | int | str | bool | None] = {"buffer_m": buffer_m}
    for category, marks in positions.items():
        summary[f"{category}_count"] = len(marks)
        summary[f"max_{category}_gap_m"] = max_gap_m(marks, route.length_m)
    summary["parks_checked"] = parks is not None
    # Scope 7.5's "parks with fountains", counted only where there is one to count.
    if watered:
        summary["parks_with_water_count"] = len(watered)
    if "medical" in wanted:
        _add_medical(route, ctx, frame, result, summary, etas)
    result.measurements.append(SegmentMeasurement(segment_id=ROUTE_SUMMARY_ID, values=summary))

    # The registry has the answer already; asking again here is a look in its memo.
    facilities = park_facilities(route, ctx, buffer_m) if resupply else None
    _cover(result, ctx, facilities, parks_checked=parks is not None)
    return result


def _add_medical(
    route: Route,
    ctx: ScorerContext,
    frame: RouteFrame,
    result: ScorerResult,
    summary: dict[str, float | int | str | bool | None],
    etas: list[datetime] | None,
) -> None:
    """The urgent care within reach of the route, and which is nearest to it.

    One that is shut when the run is nearest to it is counted and is no waypoint, as with a
    shop: a watch has room for a name, and would announce it like any other.

    **An empty answer is reported only from a layer that could have held one.** An OSM
    extract loaded before ADR 0078 kept no clinics at all, so with no Overture places
    beside it "none within 2 km" would be a statement about the loader.
    """
    found = find_services(
        route, ctx, buffer_m=MEDICAL_REACH_M, categories=("medical",), frame=frame
    )
    if not found and not ctx.layers.has_layer(PLACES_LAYER):
        result.coverage.append(
            CoverageEntry(
                source=PLACES_LAYER,
                kind="urgent_care",
                checked=False,
                reason="no places layer: urgent care near the route not established",
            )
        )
        return
    summary["medical_count"] = len(found)
    sun = sun_over(route, etas, ctx) if etas and found else None
    not_shut: list[PlanWaypoint] = []
    shut: list[tuple[Service, datetime]] = []
    for service in sorted(found, key=lambda s: (s.offset_m, s.cum_m)):
        passed = eta_at_distance(route, etas, service.cum_m) if etas else None
        state = open_when(service.tags, passed, sun) if passed else None
        if passed is not None and state is False:
            shut.append((service, passed))
            continue
        # With no hour to ask about, what can be said is that there are none on the map.
        asked = passed is not None or no_hours(service.tags)
        hours = f"; {hours_said(service.tags, state, OPEN_IN_PASSING)}" if asked else ""
        not_shut.append(_waypoint(service, _urgent_care(service) + hours, passed))
    summary["nearest_medical_m"] = not_shut[0].offset_m if not_shut else None
    if shut:
        summary["medical_shut_count"] = len(shut)
        nearest, passed = shut[0]
        summary["nearest_shut_medical"] = nearest.label
        summary["nearest_shut_medical_m"] = round(nearest.offset_m, 1)
        summary["nearest_shut_medical_at"] = f"{passed:%H:%M}"
        summary["nearest_shut_medical_cum_m"] = round(nearest.cum_m, 1)
        opens = next_open(str(nearest.tags.get("opening_hours") or ""), passed, sun)
        # Not where the season is what shuts it, or where it is another day's business.
        if opens and opens.date() == passed.date() and open_when(nearest.tags, opens, sun):
            summary["nearest_shut_medical_opens"] = f"{opens:%H:%M}"
    marked = not_shut[:MEDICAL_WAYPOINTS]
    if not any(_known_open(each) for each in marked):
        # The nearest known to be open has a place, however many without hours are nearer.
        known = next((each for each in not_shut if _known_open(each)), None)
        marked = [*marked[: MEDICAL_WAYPOINTS - 1], known] if known else marked
    result.waypoints.extend(marked)


def _known_open(place: PlanWaypoint) -> bool:
    return OPEN_IN_PASSING in (place.detail or "")


def who_for(label: str) -> str:
    """Whom a hospital takes, where that is not everybody who walks in."""
    whom = {"veterans": VETERANS, "children": FOR_CHILDREN}
    named = [who for who, says in whom.items() if says.search(label)]
    return f" ({' and '.join(named)}; anybody in an emergency)" if named else ""


def _urgent_care(service: Service) -> str:
    return f"urgent care, {service.offset_m:.0f} m from the route{who_for(service.label)}"


def _waypoint(
    service: Service, detail: str | None = None, eta: datetime | None = None
) -> PlanWaypoint:
    return PlanWaypoint(
        position=LatLon(lat=service.lat, lon=service.lon),
        kind=service.category,
        label=service.label,
        cum_dist_m=service.cum_m,
        scorer=name,
        offset_m=round(service.offset_m, 1),
        eta=eta,
        detail=detail,
    )


def _containing(service: Service, parks: list[tuple[Any, str]] | None) -> list[int]:
    point = Point(service.lon, service.lat)
    return [index for index, (shape, _) in enumerate(parks or ()) if shape.intersects(point)]


def _cover(
    result: ScorerResult,
    ctx: ScorerContext,
    facilities: CityLists | None,
    *,
    parks_checked: bool,
) -> None:
    record_coverage(
        result, source=NODES_LAYER, kind="services", vintage=ctx.layers.vintage(NODES_LAYER)
    )
    if ctx.layers.has_layer(PLACES_LAYER):
        record_coverage(
            result, source=PLACES_LAYER, kind="services", vintage=ctx.layers.vintage(PLACES_LAYER)
        )
    if facilities is not None:
        for answer in facilities.found.answers:
            # An answer two lists gave names both, and each is owed its own credit.
            names = (answer.adapter or "").split("; ") if answer.checked else [""]
            result.coverage += [
                answer.coverage(facilities.sources.get(name, FACILITY_KIND)) for name in names
            ]
    if parks_checked:
        record_coverage(
            result,
            source=PARKS_LAYER,
            kind="park_boundaries",
            vintage=ctx.layers.vintage(PARKS_LAYER),
        )
        return
    result.coverage.append(
        CoverageEntry(
            source=PARKS_LAYER,
            kind="park_boundaries",
            checked=False,
            reason="no park layer: park containment not established",
        )
    )


def _in_park(route: Route, segment: Segment, shapes: STRtree) -> bool:
    """Whether the segment's midpoint lies inside any park polygon.

    The midpoint is taken as the route point nearest the segment's mid-distance rather
    than by interpolating the WGS84 line: interpolating in degrees would place the point
    by longitude-stretched arithmetic, and the whole question is which polygon it is in.
    """
    target = segment.cum_start_m + segment.length_m / 2.0
    index = min(
        range(segment.start_idx, segment.end_idx + 1),
        key=lambda i: abs(route.points[i].cum_dist_m - target),
    )
    midpoint = Point(route.points[index].lon, route.points[index].lat)
    # The other way about from the index's own `intersects`, which prepares the point.
    return bool(shapely.intersects(shapes.geometries[shapes.query(midpoint)], midpoint).any())


#: The name the scorer registry loads. Aliased so a caller can dispatch on
#: `module.score` without knowing which scope tool this module implements.
score = services_along
