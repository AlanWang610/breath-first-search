"""Getting to the start and home from the finish (scope 7.7).

The narrower half of the transit question, and the half a runner asks first. `bailouts`
asks whether you can leave a route *in the middle*; this asks whether the two ends work at
all — a 60 km point-to-point that finishes at a station whose last train left an hour ago
is a logistics failure the plan should have named before anyone set off.

Measures three things and decides none of them:

* whether the start is served by anything, and by what
* whether the finish is served **at the projected finish time**, which is where the
  service-span data earns its place
* how far each end is from its nearest stop

The flags are soft and COMFORT, following ADR 0011's reasoning: a run you have to arrange
a lift home from is a logistics problem, not a safety one, and lexicographic tiers mean
anything in SAFETY outranks every heat and traffic consideration on the route.

**Whether a stop is served is read from the timetable of that date** (`served_at`, ADR 0113):
the board under the finish and `finish_served` are one answer, so a sheet cannot say that
nothing runs there on Christmas Day and that the finish is served. A date the feed's calendar
does not cover is not known, and is said as such.

**The day-type summary answers only where no timetable is at hand** (`in_service`): a corridor
frozen without one, or a stop its slice left out. It is what `core.data.gtfs` precomputed onto
the stop, a span per day type because one combined span over-claims — a station running
05:00–24:00 on weekdays and 08:00–22:00 on Sunday would otherwise report a Sunday 06:00 finish
as served.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.timetable import HORIZON_MIN
from longrun.core.data.timetable import WALK_TO_STOP_M_PER_S as TIMETABLE_WALK_M_PER_S
from longrun.core.geo.segments import corridor
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.scorers.base import record_coverage, unavailable

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.transit import DepartureBoard

name = "transit"

STOPS_LAYER = "transit_stops"

#: How far from an endpoint a stop still counts as serving it. A kilometre is twelve
#: minutes' walk at the end of a long run, which is a different thing from twelve minutes'
#: walk at the start of one — hence one threshold and an honest distance reported beside it.
ENDPOINT_REACH_M = 1000.0

#: How wide to search for endpoint stops. Wider than the reach so the *nearest* stop can be
#: reported with its true distance even when nothing is within reach: "the closest station
#: is 2.4 km away" is a useful answer and "none found" is not.
SEARCH_BUFFER_M = 5000.0

#: The walk to a stop, defined beside the board it feeds (ADR 0065), and named here too
#: because this is where a reader of the scorer looks for it.
WALK_TO_STOP_M_PER_S = TIMETABLE_WALK_M_PER_S

#: Where a departure board's coverage line comes from: the timetable, not the stop layer.
TIMETABLE_SOURCE = "transit_timetable"

#: What the agencies' live feeds are called there, when nobody asked them.
LIVE_SOURCE, LIVE_KIND = "transit_live", "service_alerts"

SEVERITY_BY_CODE: dict[str, float] = {
    "finish_unserved": 0.7,
    "finish_after_last_departure": 0.8,
    "start_unserved": 0.3,
    # The agency's own notice, in force when the runner gets there (ADR 0079).
    "finish_no_service_alert": 0.7,
}

#: Why the day-type summary cannot say, where it is what there is to ask.
NO_CALENDAR = "the feed carried no calendar"

#: Day-type column prefix per `datetime.weekday()`.
DAY_TYPES: tuple[str, ...] = (
    "weekday",
    "weekday",
    "weekday",
    "weekday",
    "weekday",
    "saturday",
    "sunday",
)


def day_type(when: datetime) -> str:
    return DAY_TYPES[when.weekday()]


def seconds_of_day(when: datetime) -> int:
    return when.hour * 3600 + when.minute * 60 + when.second


def in_service(stop: dict[str, Any], when: datetime) -> bool | None:
    """Whether a stop is served at an instant of an ordinary such day, or None when the feed does
    not say. For a stop no timetable is at hand for; a date has its own answer in `served_at`.

    Three states, and the third is load-bearing: a stop loaded from a feed with no
    `calendar.txt` has an unreadable service pattern, and reporting that as "not served"
    would tell a runner to arrange a lift they may not need.
    """
    prefix = day_type(when)
    departures = stop.get(f"{prefix}_departures")
    first, last = stop.get(f"{prefix}_first_s"), stop.get(f"{prefix}_last_s")
    if departures is None:
        return None
    # Zero departures is checked *before* the span, and the order is the whole point: a
    # stop with no Sunday service has no Sunday span either, so testing the span first
    # turns a definite "not served on a Sunday" into "we cannot say". That reads on the
    # sheet as a station worth walking to.
    if int(departures) <= 0:
        return False
    if first is None or last is None:
        return None
    # Compared against the *service* day, so a 25:10 last departure is still reachable at
    # 01:10 by a runner finishing after midnight on the same service day.
    now = seconds_of_day(when)
    return int(first) <= now <= int(last) or int(first) <= now + 86_400 <= int(last)


def _stops(route: Route, ctx: ScorerContext) -> Any | None:
    try:
        return ctx.layers.points_in_corridor(
            corridor(route, buffer_m=SEARCH_BUFFER_M), [], layer=STOPS_LAYER
        )
    except (LayerNotFound, FileNotFoundError):
        return None


def nearest_stop(frame: Any, lat: float, lon: float, route: Route) -> tuple[dict, float] | None:
    """The closest stop to a point, with its distance in metres, or None if there are none.

    Distances go through the route's local metric CRS, never degrees — scope's units rule,
    and at this latitude a degree of longitude is 79% of a degree of latitude.
    """
    import numpy as np
    import shapely
    from shapely.geometry import Point

    from longrun.core.geo.projections import local_crs, transformer_to

    if frame is None or len(frame) == 0:
        return None

    to_local = transformer_to(local_crs(route))
    here = Point(*to_local.transform(lon, lat))

    shapes = np.asarray(frame.geometry, dtype=object)
    some = np.flatnonzero(~(shapely.is_missing(shapes) | shapely.is_empty(shapes)))
    if not some.size:
        return None
    there = to_local.transform(shapely.get_x(shapes[some]), shapely.get_y(shapes[some]))
    away = shapely.distance(shapely.points(*there), here)
    # The first of those as near, as the layer has them.
    best = int(np.argmin(away))
    row = frame.iloc[int(some[best])].drop(labels=[frame.geometry.name])
    return dict(row), float(away[best])


def departure_board(
    ctx: ScorerContext,
    stop: dict[str, Any],
    at: datetime,
    distance_m: float,
    lat: float,
    lon: float,
) -> DepartureBoard | None:
    """The board at `stop` for a runner who leaves the route at `at` and walks `distance_m`.

    `None` when no timetable is configured on the context at all, which is a hand-built
    context rather than a plan; a plan always has one, and a corridor frozen before M26 answers
    `no_timetable` for every stop. The clock is resolved for the stop's own time and place
    (ADR 0008), so a board on the night the clocks change compares like with like.
    """
    from longrun.core.geo.solar import utc_offset_for

    if ctx.timetable is None or not stop.get("stop_key"):
        return None
    arrive = at + timedelta(seconds=distance_m / WALK_TO_STOP_M_PER_S)
    offset, _how = utc_offset_for(lat, lon, arrive, ctx.utc_offset_hours)
    return ctx.timetable.board(str(stop["stop_key"]), arrive, utc_offset_hours=offset)


def served_at(
    ctx: ScorerContext,
    stop: dict[str, Any],
    at: datetime,
    board: DepartureBoard | None,
    lat: float,
    lon: float,
) -> tuple[bool | None, str | None]:
    """Whether something leaves this stop for a runner who gets there when `board` says, and
    why that is not known when it is not. The board's answer, where there is one."""
    if board is not None and board.checked:
        return bool(board.lines), None
    if board is not None and board.asked_key is not None:
        # This one's has nothing, and another's at the same place cannot be read.
        return None, board.reason
    return stop_served(ctx, stop, at, at if board is None else board.arrive_at, lat, lon)


def stop_served(
    ctx: ScorerContext, stop: dict[str, Any], at: datetime, since: datetime, lat: float, lon: float
) -> tuple[bool | None, str | None]:
    """Whether something leaves this very stop within a board's horizon of `since`, on that date,
    and why that is not known when it is not. `at` is the hour the day-type summary is asked about,
    for a stop no timetable is at hand for.

    A feed some of whose stop times carry no time has no board, and the times it does carry are
    still departures: one of them is a yes, and none is not a no.
    """
    from longrun.core.geo.solar import utc_offset_for

    key = str(stop.get("stop_key") or "")
    if ctx.timetable is not None and key:
        until = since + timedelta(minutes=HORIZON_MIN)
        offset, _how = utc_offset_for(lat, lon, since, ctx.utc_offset_hours)
        times = ctx.timetable.leaving([key], since, until, utc_offset_hours=offset).get(key)
        if times is not None:
            served = times.served(since)
            return served, None if served is not None else times.why(since)
    served = in_service(stop, at)
    return served, None if served is not None else NO_CALENDAR


def record_departures(result: ScorerResult, kind: str) -> None:
    """One coverage line for the boards a scorer read, or none when it read none.

    Checked when every board was read, with any caveat kept in the reason, as `access_hours`
    keeps one. Otherwise unchecked, saying how many stops and why the first could not be read:
    a board nobody could read is a source that did not answer, and the sheet has to say so.
    """
    from longrun.core.data.realtime import NOT_ASKED

    boards = result.departures
    if not boards:
        return
    if any(b.live_reason == NOT_ASKED for b in boards):
        # Of its own: the timetable was read, and says nothing of what is happening on it.
        result.coverage.append(
            CoverageEntry(source=LIVE_SOURCE, kind=LIVE_KIND, checked=False, reason=NOT_ASKED)
        )
    vintage = "+".join(sorted({b.vintage for b in boards if b.vintage})) or None
    unread = [b for b in boards if not b.checked]
    if unread:
        result.coverage.append(
            CoverageEntry(
                source=TIMETABLE_SOURCE,
                kind=kind,
                checked=False,
                reason=f"{len(unread)} of {len(boards)} stop(s): {unread[0].reason}",
                vintage=vintage,
            )
        )
        return
    said = [b.caveat for b in boards] + [b.live_reason for b in boards]
    caveats = sorted({why for why in said if why and why != NOT_ASKED})
    result.coverage.append(
        CoverageEntry(
            source=TIMETABLE_SOURCE,
            kind=kind,
            checked=True,
            reason="; ".join(caveats) or None,
            vintage=vintage,
        )
    )


def _describe(stop: dict[str, Any]) -> str:
    routes = str(stop.get("routes") or "").strip()
    modes = str(stop.get("modes") or "").strip()
    label = str(stop.get("name") or stop.get("stop_id") or "a stop")
    detail = routes or modes
    return f"{label} ({detail})" if detail else label


def transit(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """Whether the two ends of the route are reachable by transit (scope 7.7)."""
    frame = _stops(route, ctx)
    if frame is None:
        return unavailable(name, "no transit stops layer: getting to and from not established")

    result = ScorerResult(name=name)

    start, finish = route.points[0], route.points[-1]
    start_at = etas[0] if etas else ctx.clock.now()
    finish_at = etas[-1] if etas else start_at

    values: dict[str, Any] = {"stops_in_corridor": int(len(frame))}
    unknown: str | None = None
    for label, point, when in (("start", start, start_at), ("finish", finish, finish_at)):
        found = nearest_stop(frame, point.lat, point.lon, route)
        if found is None:
            values[f"{label}_stop_m"] = None
            values[f"{label}_served"] = False
            continue
        stop, distance = found
        within = distance <= ENDPOINT_REACH_M
        # The finish's board, at the stop the runner would walk to, however far: "the nearest
        # station is 1.9 km away and the next train leaves at 18:28" is the answer a runner
        # deciding whether to walk it wants (M26.9). No start board: nobody arrives at a start
        # to leave from it. What is asked of a start is whether anything called there in the
        # two hours before, when a runner could have got off it.
        if label == "finish":
            board = departure_board(ctx, stop, when, distance, point.lat, point.lon)
            served, why = served_at(ctx, stop, when, board, point.lat, point.lon)
        else:
            earlier = when - timedelta(minutes=HORIZON_MIN)
            served, why = stop_served(ctx, stop, when, earlier, point.lat, point.lon)
        values[f"{label}_stop_m"] = round(distance, 1)
        values[f"{label}_stop"] = _describe(stop)
        values[f"{label}_served"] = None if served is None else (served and within)

        if label == "finish":
            unknown = why
            if board is not None:
                result.departures.append(board)
                stopped = [a for a in board.alerts if a.effect == "no service"]
                if stopped and within:
                    result.flags.append(
                        _flag(
                            "finish_no_service_alert",
                            f"{_describe(stop)}, {distance:.0f} m from the finish: "
                            f"{stopped[0].header}",
                            finish.cum_dist_m,
                        )
                    )

        if label == "finish" and within and served is False:
            near = f"{_describe(stop)} is {distance:.0f} m from the finish but "
            result.flags.append(
                _flag(
                    "finish_after_last_departure",
                    # The board's own words, so the flag and the board under it are one answer.
                    near + board.nothing()
                    if board is not None and board.checked
                    else f"{near}has no service at {when:%H:%M} on a {when:%A}",
                    finish.cum_dist_m,
                )
            )
        elif label == "finish" and not within:
            result.flags.append(
                _flag(
                    "finish_unserved",
                    f"nearest transit to the finish is {_describe(stop)}, "
                    f"{distance / 1000:.1f} km away",
                    finish.cum_dist_m,
                )
            )
        elif label == "start" and not within:
            result.flags.append(
                _flag(
                    "start_unserved",
                    f"nearest transit to the start is {_describe(stop)}, "
                    f"{distance / 1000:.1f} km away",
                    start.cum_dist_m,
                )
            )

    # Whether the *feed* could answer, distinct from whether the answer was no.
    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values=values,
            confidence=0.5 if unknown else 1.0,
        )
    )
    if unknown:
        result.coverage.append(
            CoverageEntry(
                source=STOPS_LAYER,
                kind="transit_service",
                checked=False,
                reason=f"stops found, and service at the finish not established: {unknown}",
            )
        )
    else:
        record_coverage(
            result,
            source=STOPS_LAYER,
            kind="transit_service",
            vintage=ctx.layers.vintage(STOPS_LAYER),
        )
    record_departures(result, "transit_departures")
    return result


def _flag(code: str, detail: str, at_m: float) -> Flag:
    return Flag(
        scorer=name,
        # A route-wide finding with no position: `arbitrate` gives an unrecognised segment
        # id the base position weight of 1.0, which is right for something at neither end
        # of scope 8.2's ramp.
        segment_id=ROUTE_SUMMARY_ID,
        kind=FlagKind.SOFT,
        tier=Tier.COMFORT,
        severity=SEVERITY_BY_CODE[code],
        reason_code=code,
        detail=detail,
        # Which end it is about. A start that moved took its nearest stop with it.
        ground_m=((at_m, at_m),),
    )


score = transit

__all__ = [
    "ENDPOINT_REACH_M",
    "SEARCH_BUFFER_M",
    "SEVERITY_BY_CODE",
    "STOPS_LAYER",
    "day_type",
    "in_service",
    "name",
    "nearest_stop",
    "score",
    "seconds_of_day",
    "served_at",
    "stop_served",
    "transit",
]
