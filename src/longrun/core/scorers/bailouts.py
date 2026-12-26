"""Where you can get off the route, and where you cannot (scope 7.7).

Scope's wording is *"transit stops and rideshare-plausible pickup points within reach of
each segment, with plausibility flags"*, and the word doing the work is **plausible**. A
stop 400 m away that has no service until Monday is not a bailout. A road on the map that
is a private fire track is not a pickup point. So each segment gets two independent
measurements and a flag only where both fail:

* **metres to the nearest transit stop that is in service at that segment's ETA** —
  something leaves it within a departure board's two hours of the runner getting there, on
  that date, so a run on Christmas Day is not told about a weekday's buses (ADR 0113). A
  stop no timetable is at hand for is judged by the summary `core.data.gtfs` precomputed
  for that kind of day, and one whose timetable does not cover the date is not known;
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

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, NamedTuple

import numpy as np

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.timetable import HORIZON_MIN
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
    NO_CALENDAR,
    STOPS_LAYER,
    WALK_TO_STOP_M_PER_S,
    departure_board,
    in_service,
    record_departures,
)

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.timetable import StopTimes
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
#: scorer's time to find it (ADR 0090). A wider strip is read only beside those segments that have
#: no likely pickup in the one before, which is when what lies outside it could be the answer: for
#: one place in a wood the whole of Boston was read, in every pass (ADR 0129).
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
    judged: dict[tuple[Any, ...], tuple[bool, str]] = {}
    verdicts: list[tuple[bool, str]] = []
    for row in tags:
        get = row.get
        key = (get("highway"), get("access"), get("motor_vehicle"), get("service"), get("surface"))
        verdict = judged.get(key)
        if verdict is None:
            verdict = judged[key] = (is_drivable(row), pickup_plausibility(row) or "")
        verdicts.append(verdict)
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

    from shapely.geometry import Point

    from longrun.core.geo.projections import local_crs, transformer_to

    crs = local_crs(route)
    to_local = transformer_to(crs)
    places = [_middle(route, segment) for segment in segments]
    midpoints = [
        Point(*to_local.transform(at.lon, at.lat)) for at in (route.points[i] for i in places)
    ]
    ways_read, by_road = _ways_out(route, ctx, crs, places, midpoints)
    if stops is None and not ways_read:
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
    unknown_service: list[str] = []
    markers: list[tuple[PlanWaypoint, _Pickup]] = []

    reached = [_eta_for(etas, segment, route, index) for index, segment in enumerate(segments)]
    served = exits.nearest_served(midpoints, reached, _asking(route, ctx, reached))
    if ctx.timetable is not None:
        ctx.timetable.hold(
            str(row["stop_key"])
            for stop_m, _at, row, *_ in served
            if row and row.get("stop_key") and stop_m is not None and stop_m <= BAILOUT_REACH_M
        )

    for index, segment in enumerate(segments):
        eta = reached[index]
        stop_m, stop_at, stop_row, unread, unread_m = served[index]
        if unread is not None:
            unknown_service.append(unread)
        road_m, pickup = by_road[index]
        pickup_m = None if pickup is None else pickup.distance_m

        # An exit nobody can vouch for is not one, and it is not the lack of one either.
        maybe = (
            f"; whether anything leaves the stop {unread_m:.0f} m away then is not known"
            if unread_m is not None and unread_m <= BAILOUT_REACH_M
            else ""
        )

        candidates = [d for d in (stop_m, pickup_m) if d is not None]
        nearest = min(candidates) if candidates else None
        sources = (stops is not None) + ways_read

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
                        f"{'no exit known' if maybe else 'nothing'} within "
                        f"{BAILOUT_REACH_M / 1000:.0f} km at {segment.cum_start_m / 1000:.1f} km"
                        + ("" if nearest is None else f"; nearest exit {nearest / 1000:.1f} km")
                        + maybe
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
                            f"the only exit {'known ' if maybe else ''}within "
                            f"{BAILOUT_REACH_M / 1000:.0f} km at "
                            f"{segment.cum_start_m / 1000:.1f} km is {pickup.label}, where a "
                            f"driver may not be able to reach you{maybe}"
                        ),
                    )
                )
            if pickup.distance_m >= PICKUP_MARKER_M:
                _mark_pickup(markers, pickup, segment, eta, crs, known=unread is None)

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
                "roads_checked": ways_read,
            },
            confidence=1.0,
        )
    )

    _record(result, ctx, stops, ways_read, unknown_service)
    record_departures(result, "bailout_departures")
    return result


def _record(
    result: ScorerResult,
    ctx: ScorerContext,
    stops: Any,
    ways_read: bool,
    unknown_service: list[str],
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
                    f"{len(unknown_service)} segment(s) had a nearer stop whose service at the "
                    f"ETA is not established: {unknown_service[0]}"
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

    if not ways_read:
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


def _middle(route: Route, segment: Segment) -> int:
    """The segment's middle point. Middle rather than start: a 250 m segment's start can be 250 m
    nearer an exit than the place you actually stop."""
    return min((segment.start_idx + segment.end_idx) // 2, len(route.points) - 1)


def _eta_for(
    etas: list[datetime] | None, segment: Segment, route: Route, index: int
) -> datetime | None:
    if not etas:
        return None
    return etas[min(segment.start_idx, len(etas) - 1)]


class _Served(NamedTuple):
    """The nearest stop in service: how far, where and what."""

    distance_m: float | None = None
    at: LatLon | None = None
    stop: dict[str, Any] | None = None
    #: Why a nearer stop could not be judged, when one could not.
    unread: str | None = None
    #: And how far off that one is.
    unread_m: float | None = None


#: Every nearer stop could be judged.
_READ: tuple[str | None, float | None] = (None, None)

#: The longest walk to a stop allowed for in asking whether it is served. A stop beyond the reach
#: is reported for its distance, and not as somewhere a runner would arrive in three hours.
LONGEST_WALK = timedelta(seconds=BAILOUT_REACH_M / WALK_TO_STOP_M_PER_S)

#: How many of each segment's nearest stops are asked about first. By day one of them is served,
#: and a city's other five thousand need not be read; each time none is, four times as many are.
FIRST_ASKED = 8

#: The departure times of these stops while the route is run, as `Timetable.leaving` gives them.
_Asking = Callable[[list[str]], "dict[str, StopTimes]"]


def _asking(route: Route, ctx: ScorerContext, reached: list[datetime | None]) -> _Asking | None:
    """The timetable, asked for the hours of this run, or `None` with none configured."""
    from longrun.core.geo.solar import utc_offset_for

    timetable = ctx.timetable
    times = [at for at in reached if at is not None]
    if timetable is None or not times:
        return None
    start = min(times)
    end = max(times) + LONGEST_WALK + timedelta(minutes=HORIZON_MIN)
    where = route.points[0]
    offset, _how = utc_offset_for(where.lat, where.lon, start, ctx.utc_offset_hours)
    return lambda keys: timetable.leaving(keys, start, end, utc_offset_hours=offset)


class _Stops:
    """The corridor's stops, asked for each segment which is nearest and running.

    A long run has thousands of stops in reach and hundreds of segments, so the question is
    put to the nearest stops first and stops at the first that answers.
    """

    def __init__(self, frame: Any, to_local: Any) -> None:
        import shapely

        rows: list[dict[str, Any]] = []
        lon = lat = np.empty(0)
        if frame is not None and len(frame) > 0:
            shapes = np.asarray(frame.geometry, dtype=object)
            somewhere = ~(shapely.is_missing(shapes) | shapely.is_empty(shapes))
            kept = frame[somewhere]
            rows = kept.drop(columns=frame.geometry.name).to_dict("records")
            lon, lat = shapely.get_x(shapes[somewhere]), shapely.get_y(shapes[somewhere])
        self._rows, self._lon, self._lat = rows, lon, lat
        self._keys = [str(row.get("stop_key") or "") for row in rows]
        self._at = np.column_stack(to_local.transform(lon, lat)).reshape(-1, 2)
        self._times: dict[str, StopTimes] = {}
        self._asked: set[str] = set()
        #: The stops nothing leaves at any hour of the run. At night that is thousands of them,
        #: and every segment comes past them all.
        self._idle: set[int] = set()
        #: And those the timetable has no departure of in those hours, and cannot say there is none.
        #: None is ever an exit; the nearest is why a nearer one is not known of. Where a city's
        #: calendar begins after the run that is every stop there is (ADR 0129).
        self._mute: set[int] = set()

    def nearest_served(
        self, wheres: list[Any], reached: list[datetime | None], asking: _Asking | None
    ) -> list[_Served]:
        """For each place and time, the nearest stop something leaves.

        A stop whose service is not known is skipped rather than counted either way, and the
        caller is told why - reporting an unknown as an exit is the failure this scorer exists
        to avoid, and reporting it as no exit is the opposite one.

        The winner's position and attributes used to be dropped on the return. They are the
        only bailout worth putting on a course: a *named place* a runner can walk to and
        leave from.
        """
        found: dict[int, _Served] = {}
        unread: dict[int, tuple[str, float]] = {}
        looked = 0
        size = FIRST_ASKED
        while len(found) < len(wheres):
            size = min(size, len(self._rows))
            near = {
                i: self._nearest(where, size) for i, where in enumerate(wheres) if i not in found
            }
            self._ask({n for order, _ in near.values() for n in order[looked:]}, asking)
            for i, (order, away) in near.items():
                for n in order[looked:]:
                    if n in self._idle or (i in unread and n in self._mute):
                        continue
                    distance = float(away[n])
                    served, why = self._served(n, reached[i], distance)
                    if served:
                        at = LatLon(lat=float(self._lat[n]), lon=float(self._lon[n]))
                        found[i] = _Served(distance, at, self._rows[n], *unread.get(i, _READ))
                        break
                    if why is not None:
                        unread.setdefault(i, (why, distance))
                else:
                    if size == len(self._rows):
                        why_not, at_m = unread.get(i, _READ)
                        found[i] = _Served(unread=why_not, unread_m=at_m)
            looked, size = size, size * 4
        return [found[i] for i in range(len(wheres))]

    def _nearest(self, where: Any, size: int) -> tuple[list[int], Any]:
        """The nearest `size` stops in order, ties in the layer's, and every stop's distance."""
        away = np.hypot(self._at[:, 0] - where.x, self._at[:, 1] - where.y)
        among = np.arange(away.size)
        if 0 < size < away.size:
            # Those no farther than the last of them, so a tie at the end is in it whole.
            among = np.nonzero(away <= np.partition(away, size - 1)[size - 1])[0]
        return among[np.argsort(away[among], kind="stable")][:size].tolist(), away

    def _ask(self, stops: set[int], asking: _Asking | None) -> None:
        keys = {self._keys[n] for n in stops if self._keys[n]} - self._asked
        if asking is not None and keys:
            self._asked |= keys
            self._times.update(asking(sorted(keys)))
            for n in stops:
                times = self._times.get(self._keys[n])
                if times is not None and not times.times:
                    (self._idle if times.idle else self._mute).add(n)

    def _served(
        self, n: int, when: datetime | None, distance_m: float
    ) -> tuple[bool | None, str | None]:
        if when is None:
            return True, None
        times = self._times.get(self._keys[n])
        if times is None:
            # No timetable of this stop is at hand: what an ordinary such day is like.
            served = in_service(self._rows[n], when)
            return served, None if served is not None else NO_CALENDAR
        walk = min(timedelta(seconds=distance_m / WALK_TO_STOP_M_PER_S), LONGEST_WALK)
        served = times.served(when + walk)
        return served, None if served is not None else times.why(when + walk)


class _Pickups(NamedTuple):
    """Every way of one plausibility, projected and indexed, with its name if it has one."""

    plausibility: str
    tree: Any
    names: list[Any]


class _WayOut(NamedTuple):
    """The nearest road a car can use at all, and the best place on one to be fetched from."""

    road_m: float | None = None
    pickup: _Pickup | None = None


def _ways_out(
    route: Route, ctx: ScorerContext, crs: Any, places: list[int], midpoints: list[Any]
) -> tuple[bool, list[_WayOut]]:
    """The way out by road from each of these places on the line, and whether the ways were read.

    A strip has everything within its width of the places it was read for, so a road found
    nearer than that is the nearest there is, and only the others are asked about again.
    """
    found = [_WayOut()] * len(places)
    left = list(range(len(places)))
    for buffer_m in ROAD_STRIPS_M:
        whole = len(left) == len(places)
        for some in [left] if whole else _stretches(route, places, left, buffer_m):
            line = route
            if not whole:
                first, last = places[some[0]], places[some[-1]]
                # Of two points at least, or it is no line.
                points = route.points[max(min(first, len(route.points) - 2), 0) : last + 2]
                line = route.model_copy(update={"points": points})
            if not _look(line, ctx, crs, buffer_m, some, midpoints, found):
                return False, found
        left = [i for i in left if not _is_the_nearest(found[i].pickup, buffer_m)]
        if not left:
            return True, found
    # Nothing in eight kilometres: the nearest of what lies beside the rest of the line.
    return _look(route, ctx, crs, SEARCH_BUFFER_M, left, midpoints, found), found


def _is_the_nearest(pickup: _Pickup | None, read_m: float) -> bool:
    """Whether no road farther out than was read could be a better pickup than this one."""
    if pickup is None or pickup.distance_m > read_m:
        return False
    return pickup.plausibility == "likely" or read_m >= SEARCH_BUFFER_M


def _stretches(route: Route, places: list[int], left: list[int], gap_m: float) -> list[list[int]]:
    """Those of the places that are `left`, those together whose strips would run into another."""
    out: list[list[int]] = []
    for i in left:
        at = route.points[places[i]].cum_dist_m
        if out and at - route.points[places[out[-1][-1]]].cum_dist_m <= 2 * gap_m:
            out[-1].append(i)
        else:
            out.append([i])
    return out


def _look(
    line: Route,
    ctx: ScorerContext,
    crs: Any,
    buffer_m: float,
    some: list[int],
    midpoints: list[Any],
    found: list[_WayOut],
) -> bool:
    """Put what the strip along a line has for `some` of the midpoints into `found`."""
    from shapely.strtree import STRtree

    ways = _drivable_ways(line, ctx, buffer_m)
    if ways is None:
        return False
    local = ways.to_crs(crs.to_epsg())
    tree = STRtree(list(local.geometry)) if len(local) else None
    pickups = []
    for plausibility in ("likely", "possible"):
        rows = local[local["pickup"] == plausibility]
        if len(rows) > 0:
            pickups.append(_Pickups(plausibility, STRtree(list(rows.geometry)), list(rows["name"])))
    for i in some:
        where = midpoints[i]
        found[i] = _WayOut(_nearest_road(tree, where), _best_pickup(pickups, where))
    return True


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
                # Pandas reads a column of names and gaps back with NaN in the gaps.
                label=name if isinstance(name, str) and name else unnamed,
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
    *,
    known: bool,
) -> None:
    """One marker per stretch that would leave by the same road, at its nearest approach."""
    from longrun.core.geo.projections import transformer_from

    if markers:
        _, last = markers[-1]
        if last.way == pickup.way or (last.label == pickup.label and "unnamed" not in last.label):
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
                detail=f"{pickup.plausibility} car pickup; "
                + ("no transit in reach" if known else "whether transit runs is not known"),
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
