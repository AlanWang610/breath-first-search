"""Where you can get off the route, and where you cannot (scope 7.7).

Scope's wording is *"transit stops and rideshare-plausible pickup points within reach of
each segment, with plausibility flags"*, and the word doing the work is **plausible**. A
stop 400 m away that has no service until Monday is not a bailout. A road on the map that
is a private fire track is not a pickup point. So each segment gets two independent
measurements and a flag only where both fail:

* **metres to the nearest transit stop that is in service at that segment's ETA** —
  service tested per day type against what `core.data.gtfs` precomputed, so a Sunday
  afternoon run is not told about a commuter-peak station;
* **metres to the nearest place a car could plausibly pick you up** — a public street is
  `likely`; a car-park aisle, an unnamed service road, a dirt road or a trunk road is
  `possible`; a motorway, a driveway and a gated road are not pickup points at all, however
  close. OSM cannot tell us whether a driver will accept the fare, and `likely` claims only
  that one could stop.

A segment whose only way out is a `possible` pickup is flagged `pickup_doubtful`: it has an
exit, and the runner should know what kind before relying on it.

**A segment with neither is the finding.** On a 20 km run it rarely matters; on a 100 km
run, a 9 km stretch with no exit is precisely the thing a plan should surface before
someone is standing in it with a hamstring gone.

Soft flags in COMFORT (ADR 0011). Being far from an exit is a logistics fact, and putting
it in the safety tier would make one remote segment outrank every heat and traffic finding
on the route — which is the failure ADR 0002 described.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, NamedTuple

import numpy as np

from longrun.core.data.file_store import LayerNotFound
from longrun.core.geo.segments import DEFAULT_CORRIDOR_BUFFER_M, corridor
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.geometry import LatLon, Route, Segment
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.waypoint import PlanWaypoint
from longrun.core.scorers._common import ROUTE_SUMMARY_ID, WAYS_LAYER, frame_tags
from longrun.core.scorers.base import record_coverage, unavailable
from longrun.core.scorers.transit import (
    STOPS_LAYER,
    day_type,
    departure_board,
    in_service,
    record_departures,
)

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext

name = "bailouts"

#: How far a runner in trouble will walk to an exit. Beyond this the segment is flagged.
#:
#: 2 km is roughly twenty-five minutes at a limp. Not a safety floor and not
#: profile-adjustable: scope 8.3 sets neither, and this is a reporting threshold rather
#: than a limit — the measured distance goes in the sheet whatever the flag says.
BAILOUT_REACH_M = 2000.0

#: How far out to look. Wider than the reach, so an out-of-reach segment can still report
#: how far the nearest exit actually is: "6.2 km to the nearest road" is information and
#: "beyond 2 km" is not.
SEARCH_BUFFER_M = 8000.0

#: How far out the roads are read, nearest first. In a city every segment has a street a few
#: metres off, and reading 8 km either side of an 85 km line was 138,000 ways and half of this
#: scorer's time to find it (ADR 0090). A wider strip is read only while some segment has no
#: likely pickup in the one before, which is when what lies outside it could be the answer.
ROAD_STRIPS_M = (DEFAULT_CORRIDOR_BUFFER_M, BAILOUT_REACH_M, SEARCH_BUFFER_M)

#: OSM highway classes a car can reach you on. `track` is excluded deliberately: it is
#: routinely a farm or fire road behind a locked gate, and a bailout you cannot be met on
#: is worse than one you know you do not have.
DRIVABLE_CLASSES = frozenset(
    {
        "motorway",
        "trunk",
        "primary",
        "secondary",
        "tertiary",
        "unclassified",
        "residential",
        "living_street",
        "service",
        "motorway_link",
        "trunk_link",
        "primary_link",
        "secondary_link",
        "tertiary_link",
    }
)

SEVERITY_BY_CODE: dict[str, float] = {"no_bailout_in_reach": 0.6, "pickup_doubtful": 0.2}

#: Streets a driver can find by name and stop on.
LIKELY_CLASSES = frozenset(
    {
        "primary",
        "secondary",
        "tertiary",
        "unclassified",
        "residential",
        "living_street",
        "primary_link",
        "secondary_link",
        "tertiary_link",
    }
)

#: Nobody may stop on one, or walk to it.
NO_STOPPING_CLASSES = frozenset({"motorway", "motorway_link"})

#: `service=*` values that lead to one building or are not for the public.
PRIVATE_SERVICE = frozenset({"driveway", "drive-through", "emergency_access"})

#: `access` or `motor_vehicle` values that keep a driver without a permit out.
PERMIT_ONLY = frozenset({"permit", "agricultural", "forestry", "delivery"})

UNPAVED = frozenset(
    {"unpaved", "dirt", "earth", "ground", "grass", "gravel", "fine_gravel", "mud", "sand"}
)

#: How far off the route a pickup has to be before it earns a marker. Nearer than this the
#: runner is standing beside it.
PICKUP_MARKER_M = 100.0

#: Confidence for a segment measured with only one of the two sources.
ONE_SOURCE_CONFIDENCE = 0.6


#: All that `is_drivable` reads, and all that this scorer does.
ACCESS_TAGS = ("highway", "access", "motor_vehicle")
KIND_TAGS = (*ACCESS_TAGS, "service", "surface")
PICKUP_TAGS = (*KIND_TAGS, "name")


def is_drivable(tags: dict[str, Any]) -> bool:
    """Whether a way is one a car could reach a runner on."""
    if str(tags.get("highway", "")).strip().lower() not in DRIVABLE_CLASSES:
        return False
    if str(tags.get("motor_vehicle", "")).strip().lower() == "no":
        return False
    return str(tags.get("access", "")).strip().lower() not in ("private", "no")


def pickup_plausibility(tags: dict[str, Any]) -> str | None:
    """`likely`, `possible`, or None where a car could not or may not stop for a runner."""

    def value(key: str) -> str:
        return str(tags.get(key, "")).strip().lower()

    highway = value("highway")
    if not is_drivable(tags) or highway in NO_STOPPING_CLASSES:
        return None
    if value("service") in PRIVATE_SERVICE:
        return None
    if PERMIT_ONLY & {value("access"), value("motor_vehicle")}:
        return None
    if highway in LIKELY_CLASSES and value("surface") not in UNPAVED:
        return "likely"
    return "possible"


def _served_stops(route: Route, ctx: ScorerContext) -> Any | None:
    """Stops in the wide corridor, or None when there is no layer to ask.

    None and an empty frame are different answers and both reach the sheet: no layer means
    exits were measured from roads alone, an empty frame means the corridor was searched
    and holds no stop.
    """
    try:
        return ctx.layers.points_in_corridor(
            corridor(route, buffer_m=SEARCH_BUFFER_M), [], layer=STOPS_LAYER
        )
    except (LayerNotFound, FileNotFoundError):
        return None


def _drivable_ways(route: Route, ctx: ScorerContext, buffer_m: float) -> Any | None:
    """The ways a car can use, each with a `pickup` column saying how good a pickup it is."""
    try:
        frame = ctx.layers.ways_in_corridor(corridor(route, buffer_m=buffer_m))
    except (LayerNotFound, FileNotFoundError):
        return None
    tags = frame_tags(frame, only=PICKUP_TAGS)
    # A city's 60,000 ways carry a few hundred combinations of these tags between them.
    judged: dict[tuple[str, ...], tuple[bool, str]] = {}
    verdicts: list[tuple[bool, str]] = []
    for row in tags:
        key = tuple(str(row.get(tag, "")) for tag in KIND_TAGS)
        if key not in judged:
            judged[key] = (is_drivable(row), pickup_plausibility(row) or "")
        verdicts.append(judged[key])
    drivable = [verdict[0] for verdict in verdicts]
    kept = frame[["geometry"]].loc[drivable].copy()
    kept["pickup"] = [pickup for keep, pickup in verdicts if keep]
    kept["name"] = [row.get("name") for row, keep in zip(tags, drivable, strict=True) if keep]
    return kept


def bailouts(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """Distance from each segment to the nearest usable exit (scope 7.7)."""
    stops = _served_stops(route, ctx)

    from longrun.core.geo.projections import local_crs, transformer_to

    crs = local_crs(route)
    to_local = transformer_to(crs)
    midpoints = [_midpoint(route, segment, to_local) for segment in segments]
    ways, road_tree, pickups = _roads(route, ctx, crs, midpoints)
    if stops is None and ways is None:
        return unavailable(name, "no transit stops and no ways layer: bailouts not established")
    result = ScorerResult(name=name)

    # Stops are tested for service at the segment's own ETA, so the set is rebuilt per
    # segment rather than once: a 90 km run finishing after the last train has a different
    # set of exits at 8 km than it does at 85 km, and that difference is the measurement.
    # The WGS84 position is kept alongside the projected point rather than inverted back
    # later: an inverse transform would add numerical error to a coordinate we already have.
    exits = _Stops(stops, to_local)
    marked: set[tuple[float, float]] = set()

    worst_m = 0.0
    flagged = 0
    doubtful = 0
    unknown_service = 0
    markers: list[tuple[PlanWaypoint, _Pickup]] = []

    reached = [_eta_for(etas, segment, route, index) for index, segment in enumerate(segments)]
    served = [exits.nearest_served(*each) for each in zip(midpoints, reached, strict=True)]
    if ctx.timetable is not None:
        ctx.timetable.hold(
            str(row["stop_key"])
            for stop_m, _at, row, _unreadable in served
            if row and row.get("stop_key") and stop_m is not None and stop_m <= BAILOUT_REACH_M
        )

    for index, segment in enumerate(segments):
        midpoint, eta = midpoints[index], reached[index]
        stop_m, stop_at, stop_row, unreadable = served[index]
        unknown_service += 1 if unreadable else 0
        road_m = _nearest_road(road_tree, midpoint)

        pickup = _best_pickup(pickups, midpoint)
        pickup_m = None if pickup is None else pickup.distance_m

        candidates = [d for d in (stop_m, pickup_m) if d is not None]
        nearest = min(candidates) if candidates else None
        sources = sum(1 for source in (stops, ways) if source is not None)

        if nearest is not None:
            worst_m = max(worst_m, nearest)
        if nearest is None or nearest > BAILOUT_REACH_M:
            flagged += 1
            result.flags.append(
                Flag(
                    scorer=name,
                    segment_id=segment.id,
                    kind=FlagKind.SOFT,
                    tier=Tier.COMFORT,
                    severity=SEVERITY_BY_CODE["no_bailout_in_reach"],
                    reason_code="no_bailout_in_reach",
                    detail=(
                        f"nothing within {BAILOUT_REACH_M / 1000:.0f} km at "
                        f"{segment.cum_start_m / 1000:.1f} km"
                        + ("" if nearest is None else f"; nearest exit {nearest / 1000:.1f} km")
                    ),
                )
            )

        stop_in_reach = stop_m is not None and stop_m <= BAILOUT_REACH_M
        if pickup is not None and pickup.distance_m <= BAILOUT_REACH_M and not stop_in_reach:
            if pickup.plausibility == "possible":
                doubtful += 1
                result.flags.append(
                    Flag(
                        scorer=name,
                        segment_id=segment.id,
                        kind=FlagKind.SOFT,
                        tier=Tier.COMFORT,
                        severity=SEVERITY_BY_CODE["pickup_doubtful"],
                        reason_code="pickup_doubtful",
                        detail=(
                            f"the only exit within {BAILOUT_REACH_M / 1000:.0f} km at "
                            f"{segment.cum_start_m / 1000:.1f} km is {pickup.label}, where a "
                            f"driver may not be able to reach you"
                        ),
                    )
                )
            if pickup.distance_m >= PICKUP_MARKER_M:
                _mark_pickup(markers, pickup, segment, eta, crs)

        result.measurements.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values={
                    "transit_stop_m": None if stop_m is None else round(stop_m, 1),
                    "drivable_road_m": None if road_m is None else round(road_m, 1),
                    "pickup_m": None if pickup_m is None else round(pickup_m, 1),
                    "pickup_plausibility": None if pickup is None else pickup.plausibility,
                    "nearest_exit_m": None if nearest is None else round(nearest, 1),
                },
                confidence=1.0 if sources == 2 else ONE_SOURCE_CONFIDENCE,
            )
        )

        # A waypoint where the exit is a *served transit stop*, and deliberately not for
        # every road. The nearest drivable road for a city segment is the unnamed
        # street the runner is already standing on, forty metres away: on `loop-bayarea`
        # that is 126 markers of no information, and a course nobody can read. A pickup that
        # is a walk away, on a stretch no stop serves, is marked by `_mark_pickup`. Where there
        # is no exit at all, nothing is emitted either - the `no_bailout_in_reach` flag
        # already says so, and a marker at a place you cannot leave from would be a lie.
        if stop_at is not None and stop_m is not None and stop_m <= BAILOUT_REACH_M:
            label = str((stop_row or {}).get("name") or "transit stop")
            if (stop_at.lat, stop_at.lon) not in marked:
                marked.add((stop_at.lat, stop_at.lon))
                detail = f"in service at {eta:%H:%M}" if eta else None
                # M26.9: when the next train leaves, read at the time the runner reaches the
                # stop. A corridor with no frozen timetable keeps the old line rather than
                # trading a true statement for "no timetable"; its coverage says the rest.
                board = (
                    departure_board(ctx, stop_row or {}, eta, stop_m, stop_at.lat, stop_at.lon)
                    if eta is not None
                    else None
                )
                if board is not None:
                    result.departures.append(board)
                    if board.reason_code != "no_timetable":
                        detail = board.summary()
                result.waypoints.append(
                    PlanWaypoint(
                        position=stop_at,
                        kind="bailout",
                        label=label,
                        cum_dist_m=segment.cum_start_m,
                        scorer=name,
                        offset_m=round(stop_m, 1),
                        eta=eta,
                        detail=detail,
                    )
                )

    result.waypoints.extend(waypoint for waypoint, _ in markers)
    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "reach_m": BAILOUT_REACH_M,
                "segments_out_of_reach": flagged,
                "segments_pickup_doubtful": doubtful,
                "worst_exit_m": round(worst_m, 1),
                "transit_checked": stops is not None,
                "roads_checked": ways is not None,
            },
            confidence=1.0,
        )
    )

    _record(result, ctx, stops, ways, unknown_service)
    record_departures(result, "bailout_departures")
    return result


def _record(
    result: ScorerResult,
    ctx: ScorerContext,
    stops: Any,
    ways: Any,
    unknown_service: int,
) -> None:
    """Two sources, two coverage entries, and neither absence hidden by the other."""
    if stops is None:
        result.coverage.append(
            CoverageEntry(
                source=STOPS_LAYER,
                kind="bailout_transit",
                checked=False,
                reason="no transit stops layer: exits measured from roads only",
            )
        )
    elif unknown_service:
        result.coverage.append(
            CoverageEntry(
                source=STOPS_LAYER,
                kind="bailout_transit",
                checked=False,
                reason=(
                    f"{unknown_service} segment(s) had stops whose feed carried no calendar; "
                    f"service at the ETA not established"
                ),
            )
        )
    else:
        record_coverage(
            result,
            source=STOPS_LAYER,
            kind="bailout_transit",
            vintage=ctx.layers.vintage(STOPS_LAYER),
        )

    if ways is None:
        result.coverage.append(
            CoverageEntry(
                source=WAYS_LAYER,
                kind="bailout_roads",
                checked=False,
                reason="no ways layer: pickup points not established",
            )
        )
    else:
        record_coverage(
            result,
            source=WAYS_LAYER,
            kind="bailout_roads",
            vintage=ctx.layers.vintage(WAYS_LAYER),
        )


def _midpoint(route: Route, segment: Segment, to_local: Any) -> Any:
    """The segment's middle point, projected. Middle rather than start: a 250 m segment's
    start can be 250 m nearer an exit than the place you actually stop."""
    from shapely.geometry import Point

    index = (segment.start_idx + segment.end_idx) // 2
    point = route.points[min(index, len(route.points) - 1)]
    return Point(*to_local.transform(point.lon, point.lat))


def _eta_for(
    etas: list[datetime] | None, segment: Segment, route: Route, index: int
) -> datetime | None:
    if not etas:
        return None
    return etas[min(segment.start_idx, len(etas) - 1)]


class _Stops:
    """The corridor's stops, asked once per segment which is nearest and running.

    A long run has thousands of stops in reach and hundreds of segments, so the question is
    put to the nearest stops first and stops at the first that answers. Whether a stop's
    service can be *read* depends on the kind of day and not on the time, so the unreadable
    ones are found once per kind of day.
    """

    def __init__(self, frame: Any, to_local: Any) -> None:
        rows: list[dict[str, Any]] = []
        places: list[LatLon] = []
        if frame is not None and len(frame) > 0:
            attributes = frame.drop(columns=frame.geometry.name).to_dict("records")
            for row, geometry in zip(attributes, frame.geometry, strict=True):
                if geometry is None or geometry.is_empty:
                    continue
                rows.append(row)
                places.append(LatLon(lat=geometry.y, lon=geometry.x))
        self._rows, self._places = rows, places
        self._at = np.array([to_local.transform(p.lon, p.lat) for p in places]).reshape(-1, 2)
        self._unread: dict[str, frozenset[int]] = {}

    def _unreadable(self, when: datetime) -> frozenset[int]:
        kind = day_type(when)
        if kind not in self._unread:
            self._unread[kind] = frozenset(
                index for index, row in enumerate(self._rows) if in_service(row, when) is None
            )
        return self._unread[kind]

    def nearest_served(
        self, where: Any, when: datetime | None
    ) -> tuple[float | None, LatLon | None, dict[str, Any] | None, bool]:
        """The nearest stop in service: how far, where, what, and whether any was unreadable.

        A stop whose service is unreadable is skipped rather than counted either way, and the
        caller is told it happened - reporting an unknown as an exit is the failure this
        scorer exists to avoid, and reporting it as no exit is the opposite one.

        The winner's position and attributes used to be dropped on the return. They are the
        only bailout worth putting on a course: a *named place* a runner can walk to and
        leave from.
        """
        if not self._rows:
            return None, None, None, False
        unread = frozenset[int]() if when is None else self._unreadable(when)
        away = np.hypot(self._at[:, 0] - where.x, self._at[:, 1] - where.y)
        for index in np.argsort(away, kind="stable").tolist():
            if index in unread or (when is not None and not in_service(self._rows[index], when)):
                continue
            return float(away[index]), self._places[index], self._rows[index], bool(unread)
        return None, None, None, bool(unread)


class _Pickups(NamedTuple):
    """Every way of one plausibility, projected and indexed, with its name if it has one."""

    plausibility: str
    tree: Any
    names: list[Any]


def _roads(
    route: Route, ctx: ScorerContext, crs: Any, midpoints: list[Any]
) -> tuple[Any | None, Any | None, list[_Pickups]]:
    """The ways a car can use, all of them indexed, and indexed by how good a pickup they are."""
    from shapely.strtree import STRtree

    ways: Any | None = None
    tree: STRtree | None = None
    pickups: list[_Pickups] = []
    for buffer_m in ROAD_STRIPS_M:
        ways = _drivable_ways(route, ctx, buffer_m)
        if ways is None:
            break
        local = ways.to_crs(crs.to_epsg())
        tree = STRtree(list(local.geometry)) if len(local) else None
        pickups = []
        for plausibility in ("likely", "possible"):
            rows = local[local["pickup"] == plausibility]
            if len(rows) > 0:
                pickups.append(
                    _Pickups(plausibility, STRtree(list(rows.geometry)), list(rows["name"]))
                )
        likely = next((group.tree for group in pickups if group.plausibility == "likely"), None)
        if likely is not None and all(
            float(likely.geometries[int(likely.nearest(at))].distance(at)) <= buffer_m
            for at in midpoints
        ):
            break
    return ways, tree, pickups


class _Pickup(NamedTuple):
    distance_m: float
    plausibility: str
    #: The road's name, or what it is called when it has none.
    label: str
    way: Any
    #: The point on the road nearest the segment, projected.
    at: Any


def _best_pickup(pickups: list[_Pickups], where: Any) -> _Pickup | None:
    """The nearest likely pickup in reach, else the nearest of any kind.

    A street 600 m off is a better answer than a car-park aisle 200 m off: the first is an
    address, and both are a walk a runner in trouble can make.
    """
    from shapely.ops import nearest_points

    found: list[_Pickup] = []
    for group in pickups:
        index = int(group.tree.nearest(where))
        way = group.tree.geometries[index]
        name = group.names[index]
        unnamed = "an unnamed street" if group.plausibility == "likely" else "an unnamed road"
        found.append(
            _Pickup(
                distance_m=float(way.distance(where)),
                plausibility=group.plausibility,
                label=str(name) if name else unnamed,
                way=way,
                at=nearest_points(way, where)[0],
            )
        )
        if group.plausibility == "likely" and found[-1].distance_m <= BAILOUT_REACH_M:
            return found[-1]
    return min(found, key=lambda p: p.distance_m) if found else None


def _mark_pickup(
    markers: list[tuple[PlanWaypoint, _Pickup]],
    pickup: _Pickup,
    segment: Segment,
    eta: datetime | None,
    crs: Any,
) -> None:
    """One marker per stretch that would leave by the same road, at its nearest approach."""
    from longrun.core.geo.projections import transformer_from

    if markers:
        _, last = markers[-1]
        if last.way is pickup.way or (last.label == pickup.label and "unnamed" not in last.label):
            if last.distance_m <= pickup.distance_m:
                return
            markers.pop()
    lon, lat = transformer_from(crs).transform(pickup.at.x, pickup.at.y)
    markers.append(
        (
            PlanWaypoint(
                position=LatLon(lat=lat, lon=lon),
                kind="bailout",
                label=pickup.label,
                cum_dist_m=segment.cum_start_m,
                scorer=name,
                offset_m=round(pickup.distance_m, 1),
                eta=eta,
                detail=f"{pickup.plausibility} car pickup; no transit in reach",
            ),
            pickup,
        )
    )


def _nearest_road(tree: Any, where: Any) -> float | None:
    if tree is None:
        return None
    index = tree.nearest(where)
    if index is None:
        return None
    return float(tree.geometries[int(index)].distance(where))


score = bailouts

__all__ = [
    "BAILOUT_REACH_M",
    "DRIVABLE_CLASSES",
    "ONE_SOURCE_CONFIDENCE",
    "SEARCH_BUFFER_M",
    "SEVERITY_BY_CODE",
    "bailouts",
    "is_drivable",
    "name",
    "pickup_plausibility",
    "score",
]
