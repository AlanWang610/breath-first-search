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

Three details worth stating:

* **The buffer is a real distance from the line**, not the corridor bounding box. A
  fountain 350 m off the route is a 700 m round trip, which is not a refill a runner takes.
* **A fountain is water only if somebody says it is** (ADR 0078). OSM's `amenity=fountain`
  is the ornamental kind by definition, and drinkable where it also says `drinking_water=yes`.
  Counting every one as a refill put 19 basins tagged `drinking_water=no` into the water of
  a desert golden, and hid the dry gap a runner would have carried for.
* **A missing parks layer degrades one value, not the scorer.** `in_park` becomes unknown,
  confidence drops, and an unchecked coverage entry says so — while water and toilets carry
  on being reported (scope 3.6).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from shapely.geometry import Point
from shapely.strtree import STRtree

from longrun.core.data.file_store import LayerNotFound
from longrun.core.geo.gpx import haversine_m
from longrun.core.geo.segments import DEFAULT_CORRIDOR_BUFFER_M, corridor
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.geometry import LatLon, Route, Segment
from longrun.core.models.measurement import ScorerResult, SegmentMeasurement
from longrun.core.models.waypoint import PlanWaypoint, WaypointKind
from longrun.core.scorers._common import ROUTE_SUMMARY_ID, RouteFrame, frame_tags, tagged_rows
from longrun.core.scorers.base import record_coverage, unavailable
from longrun.core.scorers.crossings import NODES_LAYER

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext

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

PARKS_LAYER = "parks"

#: Confidence for a segment measured without park boundaries.
PARKS_UNKNOWN_CONFIDENCE = 0.8


def category_of(tags: dict[str, Any]) -> WaypointKind | None:
    """Which service category a point belongs to, or None if it is not a service.

    None too for a water source nobody may drink from, a fountain nobody says is for
    drinking, and a clinic or hospital that does not say it takes emergencies.
    """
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
        return category
    return None


def _drinkable(kind: str, tags: dict[str, Any]) -> bool:
    said = {str(tags.get(key, "") or "").strip().lower() for key in DRINKABLE_TAGS}
    if "no" in said:
        return False
    return kind not in DRINKABLE_IF_TAGGED or "yes" in said


def _takes_walk_ins(kind: str, tags: dict[str, Any]) -> bool:
    """Whether a runner who is hurt can turn up. An OSM `hospital` may be a psychiatric
    unit and a `clinic` a dermatologist, so those two must say so."""
    if kind not in ("hospital", "clinic"):
        return True
    if str(tags.get("emergency", "") or "").strip().lower() == "yes":
        return True
    if str(tags.get("urgent_care", "") or "").strip().lower() == "yes":
        return True
    return kind == "clinic" and "urgent" in str(tags.get("name", "") or "").lower()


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
) -> list[Service]:
    """OSM's services beside the route, and Overture's that OSM does not have (ADR 0078).

    The one reader of both layers, so `services_along`, `resupply_schedule` and the
    start-time sweep cannot disagree about where the water is. Raises `LayerNotFound` when
    there are no `amenities`; a missing `places` layer is the ordinary case and adds nothing.

    OSM first, whole and in its own order. A place it already has is not added again, and
    OSM's copy is the one kept because it may carry opening hours, which Overture's cannot.
    """
    frame = frame or RouteFrame(route)
    around, kinds = corridor(route, buffer_m=buffer_m), all_kinds(categories)
    found = _located(
        ctx.layers.points_in_corridor(around, kinds), frame, buffer_m, categories, "amenities"
    )
    try:
        places = ctx.layers.points_in_corridor(around, kinds, layer=PLACES_LAYER)
    except (LayerNotFound, FileNotFoundError):
        return found
    for place in _located(places, frame, buffer_m, categories, PLACES_LAYER):
        # A second pass of one place carries the very same tags, and is not a duplicate of it.
        if not any(held.tags is not place.tags and _same_place(place, held) for held in found):
            found.append(place)
    return found


def _located(
    points: Any,
    frame: RouteFrame,
    buffer_m: float,
    categories: Collection[WaypointKind],
    layer: str,
) -> list[Service]:
    out: list[Service] = []
    for tags, geometry in tagged_rows(points):
        if geometry is None or geometry.is_empty:
            continue
        category = category_of(tags)
        if category is None or category not in categories:
            continue
        # Every pass, because a shop shut at kilometre 10 may be open at kilometre 70 and a
        # tap beside an out-and-back is met twice (ADR 0090). Urgent care is asked how near
        # it is and not when it is met, so a clinic is one clinic.
        where = (geometry.x, geometry.y)
        near = (
            [frame.locate(*where)]
            if category not in RESUPPLY_CATEGORIES
            else frame.passes(*where, buffer_m)
        )
        for cum_m, offset_m in near:
            if offset_m <= buffer_m:
                # `geometry.y` is the latitude and `.x` the longitude: the layers are WGS84.
                out.append(Service(category, geometry.y, geometry.x, cum_m, offset_m, tags, layer))
    return out


def _same_place(place: Service, held: Service) -> bool:
    if place.category != held.category:
        return False
    apart = haversine_m(place.lat, place.lon, held.lat, held.lon)
    if apart <= SAME_PLACE_M:
        return True
    name, other = (str(s.tags.get("name") or "").casefold().strip() for s in (place, held))
    return bool(name) and name == other and apart <= SAME_NAME_M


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

    `etas` is accepted for contract conformance and unused: opening hours are
    `resupply_schedule`'s problem, and nothing measured here changes with the hour.

    `types` narrows the answer to some of `SERVICE_CATEGORIES` - scope 7.5's own argument,
    for a caller asking one question of the tool. A plan asks about all of them.
    """
    wanted = tuple(c for c in SERVICE_CATEGORIES if types is None or c in types)
    resupply = tuple(c for c in wanted if c in RESUPPLY_CATEGORIES)
    frame = RouteFrame(route)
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
        named = [parks[i][1] for i in inside if parks and parks[i][1]]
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
        _add_medical(route, ctx, frame, result, summary)
    result.measurements.append(SegmentMeasurement(segment_id=ROUTE_SUMMARY_ID, values=summary))

    _cover(result, ctx, parks_checked=parks is not None)
    return result


def _add_medical(
    route: Route,
    ctx: ScorerContext,
    frame: RouteFrame,
    result: ScorerResult,
    summary: dict[str, float | int | str | bool | None],
) -> None:
    """The urgent care within reach of the route, and which is nearest to it.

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
    summary["nearest_medical_m"] = round(min(s.offset_m for s in found), 1) if found else None
    nearest = sorted(found, key=lambda s: (s.offset_m, s.cum_m))[:MEDICAL_WAYPOINTS]
    result.waypoints.extend(
        _waypoint(service, f"urgent care, {service.offset_m:.0f} m from the route")
        for service in nearest
    )


def _waypoint(service: Service, detail: str | None = None) -> PlanWaypoint:
    return PlanWaypoint(
        position=LatLon(lat=service.lat, lon=service.lon),
        kind=service.category,
        label=service.label,
        cum_dist_m=service.cum_m,
        scorer=name,
        offset_m=round(service.offset_m, 1),
        detail=detail,
    )


def _containing(service: Service, parks: list[tuple[Any, str]] | None) -> list[int]:
    point = Point(service.lon, service.lat)
    return [index for index, (shape, _) in enumerate(parks or ()) if shape.intersects(point)]


def _cover(result: ScorerResult, ctx: ScorerContext, *, parks_checked: bool) -> None:
    record_coverage(
        result, source=NODES_LAYER, kind="services", vintage=ctx.layers.vintage(NODES_LAYER)
    )
    if ctx.layers.has_layer(PLACES_LAYER):
        record_coverage(
            result, source=PLACES_LAYER, kind="services", vintage=ctx.layers.vintage(PLACES_LAYER)
        )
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
    return len(shapes.query(midpoint, predicate="intersects")) > 0


#: The name the scorer registry loads. Aliased so a caller can dispatch on
#: `module.score` without knowing which scope tool this module implements.
score = services_along
