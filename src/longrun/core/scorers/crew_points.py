"""Where a support crew can meet the runner (scope 7.7).

Scope's wording: *"for supported runs: road-accessible meet points with parking, drive time
from the previous point, runner ETA"*. Three things, and only two of them can be measured
from data a region build holds:

* **Where.** A car park within reach of the route, and near enough to a drivable road that
  a car can actually get to it. Both halves are checked: `amenity=parking` on an island
  with no road to it is not a meet point, and OSM has plenty of those.
* **When.** The runner's ETA there, straight off the pacing model.
* **Drive time from the previous point**, on GraphHopper's `car` profile, when the plan has
  a router. It is a free-flow time - the graph knows speed limits and not traffic - and the
  sheet says so.

A line that is only scored need not have a router: scope 6.1 lets the user supply the geometry
precisely so that none is required. Then the drive is reported as **unknown**, in the coverage
manifest, with the reason, because a crew table with a made-up drive time is worse than one that
says the drive was not computed. The distance along the route since the last point is there
either way.

**Only for supported runs**, so nothing here flags. A route with no parking near it is not
a defect — most are — and turning that into a flag would put a soft finding on every
unsupported run in the system. The measurement is there for the runs that want it.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

from longrun.core.data.file_store import LayerNotFound
from longrun.core.geo.segments import corridor
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.geometry import LatLon, Route, Segment
from longrun.core.models.measurement import ScorerResult, SegmentMeasurement
from longrun.core.models.waypoint import PlanWaypoint
from longrun.core.routing.base import NoRouteError, RoutingError
from longrun.core.scorers._common import (
    ROUTE_SUMMARY_ID,
    WAYS_LAYER,
    RouteFrame,
    eta_at,
    frame_tags,
    route_frame,
    tagged_rows,
)
from longrun.core.scorers.bailouts import ACCESS_TAGS, is_drivable
from longrun.core.scorers.base import record_coverage, unavailable

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.routing.graphhopper import DriveLeg

name = "crew_points"

AMENITIES_LAYER = "amenities"

#: `amenity` values that are somewhere a car can wait.
PARKING_KINDS = frozenset({"parking", "parking_space", "parking_entrance"})

#: How far off the route a meet point can be. 400 m is the corridor buffer: further than
#: that and the runner is leaving the route to reach the crew, which is a different plan.
MEET_REACH_M = 400.0

#: How far a car park may be from a drivable way and still be reachable by car. Generous,
#: because a large car park's centroid is properly inside it and away from the road.
ROAD_REACH_M = 150.0

#: One meet point is offered per this much of the route. A crew drives on by kilometres and not
#: by car parks: 82 km down the San Francisco peninsula passes 5,996 of them, which was one
#: drive asked for through 5,996 places and a course with as many entries (ADR 0090).
MEET_EVERY_M = 1000.0

#: And never fewer stretches than this, so that a short run still has a choice.
MEET_STRETCHES = 12

#: Prefix for a meet point's measurement id, following `ROUTE_SUMMARY_ID`'s precedent that
#: a `segment_id` may name something that is not a segment.
#:
#: The suffix is an ordinal rather than the distance. Distance reads better and does not
#: work: a city start has three car parks that all project to 0.0 km along the route, and
#: `meet@0.0km` three times is two measurements lost. The distance is in the values.
MEET_PREFIX = "meet#"

#: Legs asked for one at a time after the whole tour fails, which one unreachable car park is
#: enough to make it do. Each is a request, so a city's two hundred are not all asked.
MAX_SINGLE_LEGS = 20

#: Meet points a sheet's table shows before it is thinned by spacing. One golden route has 201 of
#: them, and a table of all 201 is a table nobody reads.
MEET_ROWS = 12

#: What a car park with no name is called.
UNNAMED = "unnamed parking"

#: On a meet point that a thinned table shows: the drive to it from the one shown before it, and
#: which one that was.
SHOWN_DRIVE_MIN = "shown_drive_min"
SHOWN_DRIVE_FROM = "shown_drive_from"

#: The coverage entry that says whether the drives were answered.
DRIVE_KIND = "crew_drive_time"

#: Confidence for a meet point whose road access could not be checked.
NO_ROADS_CONFIDENCE = 0.5


def is_parking(tags: dict[str, Any]) -> bool:
    """Whether a point is somewhere a support vehicle can stop.

    `access=private` and `customers` are excluded: a hotel's car park is not a meet point
    for a crew that is not staying there, and a barrier that says so is information.
    """
    if str(tags.get("access", "")).strip().lower() in ("private", "no", "customers"):
        return False
    kind = str(tags.get("kind", "")).strip().lower()
    amenity = str(tags.get("amenity", "")).strip().lower()
    return kind in PARKING_KINDS or amenity in PARKING_KINDS


def crew_points(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """Road-accessible parking near the route, with the runner's ETA at each (scope 7.7)."""
    try:
        frame = ctx.layers.points_in_corridor(
            corridor(route, buffer_m=MEET_REACH_M), sorted(PARKING_KINDS), layer=AMENITIES_LAYER
        )
    except (LayerNotFound, FileNotFoundError):
        return unavailable(name, "no amenities layer: meet points not established")

    positions = route_frame(route, ctx)
    result = ScorerResult(name=name)

    if len(frame):
        frame = frame[positions.goes_near(frame.geometry, MEET_REACH_M)]
    beside = tagged_rows(frame)
    road_from = _drivable(route, ctx, positions, [place for _, place in beside])
    found: list[dict[str, Any]] = []

    each = positions.all_passes(
        [place.x for _, place in beside], [place.y for _, place in beside], MEET_REACH_M
    )
    for at, ((tags, geometry), visits) in enumerate(zip(beside, each, strict=True)):
        if not visits or not is_parking(tags):
            continue

        road_m: float | None = None
        if road_from is not None:
            road_m = road_from[at]
            if road_m > ROAD_REACH_M:
                # Mapped parking with no road within 150 m is an artefact often enough
                # that including it would put a crew on a track they cannot drive.
                continue

        found.extend(
            {
                "cum_dist_m": round(cum_m, 1),
                "offset_m": round(offset_m, 1),
                "road_m": None if road_m is None else round(road_m, 1),
                "name": str(tags.get("name") or UNNAMED),
                "eta": eta_at(route, etas, cum_m) if etas else None,
                # Kept so the waypoint can carry the true position. The measurement below
                # keeps only `cum_dist_m`, from which a coordinate is recoverable only by
                # interpolating back against the route - which is the wrong place for a
                # car park, since the crew drives to the car park and not to the line.
                "lat": geometry.y,
                "lon": geometry.x,
            }
            # A crew can meet the runner at one car park twice, and wants both times.
            for cum_m, offset_m in visits
        )

    # Sorted on three keys, not one, because the id is derived from the position and two
    # ids that collide would overwrite each other in the sheet and in the golden digest.
    # A city start has several car parks projecting to 0.0 km along the route; distance
    # alone cannot tell them apart, and the order has to be the same on every run.
    found.sort(key=lambda item: (item["cum_dist_m"], item["offset_m"], item["name"]))
    in_reach = found
    found = _one_a_stretch(in_reach, route.length_m)
    legs, no_drive = _drive_legs(ctx, found)
    previous: float | None = None
    for index, item in enumerate(found):
        leg = legs[index - 1] if index and legs else None
        gap = None if previous is None else round(item["cum_dist_m"] - previous, 1)
        previous = item["cum_dist_m"]
        result.measurements.append(
            SegmentMeasurement(
                segment_id=f"{MEET_PREFIX}{index:02d}",
                values={
                    "cum_dist_m": item["cum_dist_m"],
                    "offset_m": item["offset_m"],
                    "road_m": item["road_m"],
                    "name": item["name"],
                    # Formatted here, so `values` still holds a scalar and the golden
                    # content hash does not move; `eta_at` returns the datetime the
                    # waypoint needs.
                    "runner_eta": None if item["eta"] is None else item["eta"].strftime("%H:%M"),
                    # Along-route metres from the previous meet point. **Not** a drive
                    # time and not a road distance.
                    "since_previous_m": gap,
                    # Only when a router answered: a null on every plan with none would say
                    # nothing the coverage entry does not, and move every recorded hash.
                    **(
                        {}
                        if leg is None
                        else {
                            "drive_min": round(leg.seconds / 60.0, 1),
                            "drive_m": round(leg.metres, 1),
                        }
                    ),
                },
                confidence=1.0 if road_from is not None else NO_ROADS_CONFIDENCE,
            )
        )
        result.waypoints.append(
            PlanWaypoint(
                position=LatLon(lat=item["lat"], lon=item["lon"]),
                kind="crew",
                label=item["name"],
                cum_dist_m=item["cum_dist_m"],
                scorer=name,
                offset_m=item["offset_m"],
                eta=item["eta"],
                detail=_detail(item["road_m"], leg),
            )
        )

    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "meet_points": len(found),
                "car_parks_in_reach": len(in_reach),
                "reach_m": MEET_REACH_M,
                "road_access_checked": road_from is not None,
                "largest_gap_m": _largest_gap(route, in_reach),
            },
            confidence=1.0,
        )
    )

    record_coverage(
        result,
        source=AMENITIES_LAYER,
        kind="crew_parking",
        vintage=ctx.layers.vintage(AMENITIES_LAYER),
    )
    if road_from is None:
        result.coverage.append(
            CoverageEntry(
                source=WAYS_LAYER,
                kind="crew_road_access",
                checked=False,
                reason="no ways layer: meet points not checked for road access",
            )
        )
    else:
        record_coverage(
            result,
            source=WAYS_LAYER,
            kind="crew_road_access",
            vintage=ctx.layers.vintage(WAYS_LAYER),
        )
    if no_drive is None:
        record_coverage(result, source="router", kind=DRIVE_KIND)
    else:
        result.coverage.append(
            CoverageEntry(source="router", kind=DRIVE_KIND, checked=False, reason=no_drive)
        )
    return result


def _one_a_stretch(found: list[dict[str, Any]], length_m: float) -> list[dict[str, Any]]:
    """The best car park of each stretch: one with a name a driver can look up, then the one
    nearest the line. The gaps are measured over all of them."""
    stretch_m = max(min(MEET_EVERY_M, length_m / MEET_STRETCHES), 1.0)
    best: dict[int, dict[str, Any]] = {}
    for item in found:
        stretch = int(item["cum_dist_m"] // stretch_m)
        held = best.get(stretch)
        if held is None or _worth(item) < _worth(held):
            best[stretch] = item
    return list(best.values())


def _worth(item: dict[str, Any]) -> tuple[bool, float]:
    return item["name"] == UNNAMED, float(item["offset_m"])


def shown_of(result: ScorerResult, length_m: float) -> list[SegmentMeasurement]:
    """The meet points a table has room for: all of a few, and of many the first in each twelfth of
    the run. Thinned and not cut off, so that the crew sees the whole of it."""
    meets = [m for m in result.measurements if m.segment_id.startswith(MEET_PREFIX)]
    if len(meets) <= MEET_ROWS:
        return meets
    spacing = length_m / MEET_ROWS
    shown: list[SegmentMeasurement] = []
    last = -spacing - 1.0
    for meet in meets:
        at = meet.values.get("cum_dist_m")
        if isinstance(at, int | float) and float(at) - last >= spacing:
            shown.append(meet)
            last = float(at)
    return shown


def with_shown_drives(
    results: Sequence[ScorerResult],
    length_m: float,
    ctx: ScorerContext,
    coverage: CoverageManifest,
) -> list[ScorerResult]:
    """`results`, with the drive to each meet point a thinned table shows from the one shown before.

    Asked of the router and never added up: the legs between them go by every car park that is not
    shown (ADR 0134). Asked once, of the line that is kept, since no way round is chosen by it.
    Where there is no answer the table has no drives, and the result's own coverage and the plan's,
    `coverage`, say why (ADR 0154).
    """
    return [
        _with_shown_drives(r, length_m, ctx, coverage) if r.name == name else r for r in results
    ]


def no_drives(result: ScorerResult) -> str | None:
    """Why a drive between two meet points is missing, where a plan says so."""
    said = (entry.reason for entry in result.coverage if entry.kind == DRIVE_KIND)
    return next((reason for reason in said if reason), None)


def _with_shown_drives(
    result: ScorerResult, length_m: float, ctx: ScorerContext, coverage: CoverageManifest
) -> ScorerResult:
    meets = [m for m in result.measurements if m.segment_id.startswith(MEET_PREFIX)]
    shown = shown_of(result, length_m)
    if len(shown) == len(meets) or len(result.waypoints) != len(meets):
        return result
    if not any("drive_min" in m.values for m in meets):
        return result  # No router, or none that answered for any two of them.
    at = {m.segment_id: w.position for m, w in zip(meets, result.waypoints, strict=True)}
    stops = [{"lat": at[m.segment_id].lat, "lon": at[m.segment_id].lon} for m in shown]
    legs, missing = _drive_legs(ctx, stops, singly=MEET_ROWS - 1)
    drives = {
        there.segment_id: {
            SHOWN_DRIVE_MIN: round(leg.seconds / 60.0, 1),
            SHOWN_DRIVE_FROM: here.segment_id,
        }
        for here, there, leg in zip(shown, shown[1:], legs, strict=False)
        if leg is not None
    }
    measured = [
        m.model_copy(update={"values": {**m.values, **drives.get(m.segment_id, {})}})
        for m in result.measurements
    ]
    result = result.model_copy(update={"measurements": measured})
    if missing is None:
        return result
    unknown = CoverageEntry(
        source="router",
        kind=DRIVE_KIND,
        checked=False,
        reason=f"{missing} (for the {len(shown)} of {len(meets)} meet points that the table shows)",
    )

    def said(entries: list[CoverageEntry]) -> list[CoverageEntry]:
        return [unknown if entry.kind == DRIVE_KIND else entry for entry in entries]

    coverage.entries = said(coverage.entries)
    return result.model_copy(update={"coverage": said(result.coverage)})


def _drive_legs(
    ctx: ScorerContext, found: list[dict[str, Any]], *, singly: int = MAX_SINGLE_LEGS
) -> tuple[list[DriveLeg | None], str | None]:
    """The drive to each meet point from the one before, and why it is missing if it is. Where one
    of them cannot be driven to, the first `singly` drives are each asked for alone."""
    from longrun.core.data.cache import CacheMiss
    from longrun.core.models.context import BudgetExceeded

    ask = getattr(ctx.router, "drive_legs", None)
    if ask is None:
        return [], (
            "no router in repair mode: distances between meet points are along the "
            "route, not driving times"
        )
    stops = [LatLon(lat=item["lat"], lon=item["lon"]) for item in found]
    if len(stops) < 2:
        return [], None
    legs: list[DriveLeg | None]
    try:
        legs = list(ask(stops))
        if len(legs) == len(stops) - 1:
            return legs, None
        return [], "the router's answer has no time for each drive between meet points"
    except NoRouteError:
        pass
    except CacheMiss:
        return [], "no drive between these meet points is recorded, and this plan is offline"
    except (RoutingError, BudgetExceeded) as exc:
        return [], f"drives between meet points not computed: {exc}"
    legs = []
    for start, end in zip(stops[:-1], stops[1:], strict=True):
        try:
            answer = ask([start, end]) if len(legs) < singly else []
        except (CacheMiss, RoutingError, BudgetExceeded):
            answer = []
        legs.append(answer[0] if answer else None)
    known = sum(1 for leg in legs if leg is not None)
    return legs, f"a drive was found for {known} of {len(legs)} gaps between meet points"


def _detail(road_m: float | None, leg: DriveLeg | None) -> str | None:
    said = [] if road_m is None else [f"{road_m:.0f} m from a drivable road"]
    if leg is not None:
        said.append(f"{leg.seconds / 60.0:.0f} min drive from the last meet point")
    return "; ".join(said) or None


def _drivable(
    route: Route, ctx: ScorerContext, line: RouteFrame, places: list[Any]
) -> list[float] | None:
    """How far each place is from a road a car can use, or infinity where that is farther than
    `ROAD_REACH_M`. `None` where there are no such roads to ask about.

    The roads near a place and not all there are in the strip: a hundred kilometres have 60,000,
    and every one was put into metres to find the nearest of each car park (ADR 0129).
    """
    import numpy as np
    import shapely

    try:
        frame = ctx.layers.ways_in_corridor(corridor(route, buffer_m=MEET_REACH_M * 3))
    except (LayerNotFound, FileNotFoundError):
        return None
    # 60,000 ways carry a few dozen combinations of these tags between them.
    judged: dict[tuple[Any, ...], bool] = {}
    keep = np.zeros(len(frame), dtype=bool)
    for i, tags in enumerate(frame_tags(frame, only=ACCESS_TAGS)):
        key = tuple(map(tags.get, ACCESS_TAGS))
        if key not in judged:
            judged[key] = is_drivable(tags)
        keep[i] = judged[key]
    ways = frame.geometry.to_numpy()[keep] if len(frame) else np.empty(0, dtype=object)
    if not len(ways):
        return None
    away = [math.inf] * len(places)
    if not places:
        return away
    # In degrees, and only to leave out what is nowhere near.
    widest = max(abs(place.y) for place in places)
    reach = 1.1 * ROAD_REACH_M / (111_000.0 * max(math.cos(math.radians(widest)), 0.01))
    which, near = shapely.STRtree(ways).query(places, predicate="dwithin", distance=reach)
    if len(near):
        asked, back = np.unique(near, return_inverse=True)
        here, roads = line.local(np.asarray(places, dtype=object)), line.local(ways[asked])
        metres = shapely.distance(here[which], roads[back])
        for at, each in zip(which.tolist(), metres.tolist(), strict=True):
            away[at] = min(away[at], each)
    return away


def _largest_gap(route: Route, found: list[dict[str, Any]]) -> float:
    """The longest stretch with no meet point, start and finish included.

    Empty is a gap of the whole route, which is the correct answer for an unsupported
    stretch and not a missing one — the same rule `services.max_gap_m` follows.
    """
    marks = [0.0, *sorted(item["cum_dist_m"] for item in found), route.length_m]
    return round(max(b - a for a, b in zip(marks[:-1], marks[1:], strict=True)), 1)


score = crew_points

__all__ = [
    "MEET_PREFIX",
    "MEET_REACH_M",
    "MEET_ROWS",
    "PARKING_KINDS",
    "ROAD_REACH_M",
    "crew_points",
    "is_parking",
    "name",
    "no_drives",
    "score",
    "shown_of",
    "with_shown_drives",
]
