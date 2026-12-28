"""Getting to the start and home from the finish (scope 7.7).

The narrower half of the transit question, and the half a runner asks first. `bailouts`
asks whether you can leave a route *in the middle*; this asks whether the two ends work at
all — a 60 km point-to-point that finishes at a station whose last train left an hour ago
is a logistics failure the plan should have named before anyone set off.

Measures three things and decides none of them:

* whether the start is served by anything, and by what
* whether the finish is served **at the projected finish time**, which is where the
  service-span data earns its place
* how far each end is from the stop that serves it, or from the nearest where none does

The flags are soft and COMFORT, following ADR 0011's reasoning: a run you have to arrange
a lift home from is a logistics problem, not a safety one, and lexicographic tiers mean
anything in SAFETY outranks every heat and traffic consideration on the route.

**Whether a stop is served is read from the timetable of that date** (`served_at`, ADR 0113):
the board under the finish and `finish_served` are one answer, so a sheet cannot say that
nothing runs there on Christmas Day and that the finish is served. A date the feed's calendar
does not cover is not known, and is said as such.

**The stop that is asked is the nearest one with a departure** (`StopsInReach`, ADR 0146). The
nearest of all was asked alone, and a school's stop beside the finish hid the ten lines at the
corner after it. Nothing leaves an end of the line only when nothing leaves any stop in reach.

**The nearest on foot, where a router can say.** Swan Island in Portland is 365 m below a stop
that is four kilometres' walk away. Without one it is the straight line, and is called that.

**The day-type summary answers only where no timetable is at hand** (`in_service`): a corridor
frozen without one, or a stop its slice left out. It is what `core.data.gtfs` precomputed onto
the stop, a span per day type because one combined span over-claims — a station running
05:00–24:00 on weekdays and 08:00–22:00 on Sunday would otherwise report a Sunday 06:00 finish
as served.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import cached_property
from heapq import heappop, heappush
from math import inf, isfinite
from typing import TYPE_CHECKING, Any

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.timetable import HORIZON_MIN
from longrun.core.data.timetable import WALK_TO_STOP_M_PER_S as TIMETABLE_WALK_M_PER_S
from longrun.core.geo.segments import corridor
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.geometry import LatLon, Route, Segment
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.routing.base import NoRouteError, RoutingError
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.scorers.base import record_coverage, unavailable

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.timetable import StopTimes
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.transit import DepartureBoard

name = "transit"

STOPS_LAYER = "transit_stops"

#: How far from an endpoint a stop still counts as serving it. A kilometre is twelve
#: minutes' walk at the end of a long run, which is a different thing from twelve minutes'
#: walk at the start of one — hence one threshold and an honest distance reported beside it.
ENDPOINT_REACH_M = 1000.0

#: And how long the walk to it may be, where a router can say. Streets make about 1.3 km of a
#: kilometre, so this leaves out a stop over a river, up a bluff or round a railway yard, and not
#: one round a block.
WALK_REACH_M = 1500.0

#: How many walks go in one request, and how many requests one end of a line may make. Twenty
#: walks there and back were answered in 0.2 s.
WALKS_AT_ONCE, MAX_WALK_REQUESTS = 20, 8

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
    """The closest stop to a point, with its distance in metres, or None if there are none."""
    return next(iter(nearest_stops(frame, lat, lon, route, within_m=0.0)), None)


def nearest_stops(
    frame: Any, lat: float, lon: float, route: Route, within_m: float = ENDPOINT_REACH_M
) -> list[tuple[dict[str, Any], float]]:
    """The stops within `within_m` of a point with their distances in a straight line, nearest
    first, or the nearest alone where none is that near. Where each stands is its `at`.

    Distances go through the route's local metric CRS, never degrees — scope's units rule,
    and at this latitude a degree of longitude is 79% of a degree of latitude.
    """
    import numpy as np
    import shapely
    from shapely.geometry import Point

    from longrun.core.geo.projections import local_crs, transformer_to

    if frame is None or len(frame) == 0:
        return []

    to_local = transformer_to(local_crs(route))
    here = Point(*to_local.transform(lon, lat))

    shapes = np.asarray(frame.geometry, dtype=object)
    some = np.flatnonzero(~(shapely.is_missing(shapes) | shapely.is_empty(shapes)))
    if not some.size:
        return []
    there = to_local.transform(shapely.get_x(shapes[some]), shapely.get_y(shapes[some]))
    away = shapely.distance(shapely.points(*there), here)
    near = np.flatnonzero(away <= within_m)
    # Of those as near as each other, the first as the layer has them.
    order = near[np.argsort(away[near], kind="stable")] if near.size else [int(np.argmin(away))]
    rows = frame.iloc[some[order]].drop(columns=[frame.geometry.name]).to_dict("records")
    for row, n in zip(rows, order, strict=True):
        shape = shapes[some[n]]
        row["at"] = LatLon(lat=float(shape.y), lon=float(shape.x))
    return list(zip(rows, (float(away[n]) for n in order), strict=True))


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
    arrive = at + walk_to(distance_m)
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
    times = None
    if ctx.timetable is not None and key:
        until = since + timedelta(minutes=HORIZON_MIN)
        offset, _how = utc_offset_for(lat, lon, since, ctx.utc_offset_hours)
        times = ctx.timetable.leaving([key], since, until, utc_offset_hours=offset).get(key)
    return _said(stop, at, since, times)


def _said(
    stop: dict[str, Any], at: datetime, since: datetime, times: StopTimes | None
) -> tuple[bool | None, str | None]:
    """`stop_served` from the times that were read of the stop, or the summary where none were."""
    if times is not None:
        served = times.served(since)
        return served, None if served is not None else times.why(since)
    served = in_service(stop, at)
    return served, None if served is not None else NO_CALENDAR


def walk_to(distance_m: float) -> timedelta:
    return timedelta(seconds=distance_m / WALK_TO_STOP_M_PER_S)


@dataclass(frozen=True)
class EndStop:
    """The stop one end of a line goes by, how far it is, and whether anything leaves it then."""

    stop: dict[str, Any]
    #: The walk to it, or the straight line where `walked` is false.
    distance_m: float
    served: bool | None
    #: Why that is not known, when it is not.
    why: str | None = None
    board: DepartureBoard | None = None
    #: What was found at the other stops in reach, where nothing leaves this one either.
    others: str | None = None
    #: A router said how far it is on foot.
    walked: bool = False
    #: The straight line to it.
    line_m: float = 0.0

    @property
    def name(self) -> str:
        station = self.board.station if self.board is not None else None
        return str(station or self.stop.get("name") or self.stop.get("stop_id") or "a stop")

    @property
    def away(self) -> str:
        """How far it is, and how that was measured."""
        return away_said(self.distance_m, walked=self.walked)


def away_said(metres: float, *, walked: bool) -> str:
    """A distance to a stop. A straight line says that it is one: a bluff or a creek between makes
    four kilometres of 365 m (ADR 0146)."""
    far = f"{metres:.0f} m" if metres < 1000.0 else f"{metres / 1000.0:.1f} km"
    return f"{far} {'on foot' if walked else 'in a straight line'}"


class StopsInReach:
    """The stops within a walk of one end of a line, asked which is nearest and has a departure.

    A stop with none says nothing of the one after it (ADR 0146). All of them are asked in one
    question, for all the hours anybody will ask about, and by day not at all: the nearest has a
    board with something on it nine times in ten.

    **The walk is the router's, where the context has one**, asked of a batch of stops in one
    request and in the order of their straight lines, for as long as a nearer one may still come.
    """

    def __init__(
        self,
        ctx: ScorerContext,
        frame: Any,
        route: Route,
        lat: float,
        lon: float,
        first: datetime,
        last: datetime,
        *,
        arriving: bool = False,
    ) -> None:
        """`first` and `last` are the hours between which something may leave a stop. `arriving` is
        for a start, which is walked to from the stop."""
        self.stops = nearest_stops(frame, lat, lon, route)
        self._ctx, self._lat, self._lon = ctx, lat, lon
        self._first, self._last = first, last
        self._back = arriving
        self._ask = next(
            (
                walks
                for router in (ctx.router, ctx.matcher)
                if (walks := getattr(router, "walks_m", None)) is not None
            ),
            None,
        )
        self._asks_left = MAX_WALK_REQUESTS
        #: The walk to each stop that was asked about, by its place in `stops`: endless where there
        #: is no way on foot, and `None` where nobody could say.
        self._walks: dict[int, float | None] = {}
        #: What was read of every stop, by the clock it was asked on: a night can have two.
        self._times: dict[float, dict[str, StopTimes]] = {}

    @property
    def within(self) -> bool:
        """Whether any is within reach. If not, the nearest there is is all that is told of."""
        return self._nearest is not None and self._in_reach(self._nearest)

    @cached_property
    def _nearest(self) -> int | None:
        """The first a runner would come to, or the least far where none is in reach."""
        if not self.stops:
            return None
        found = next(self._by_walk(range(len(self.stops))), None)
        if found is not None:
            return found
        if self.stops[0][1] <= ENDPOINT_REACH_M and not any(
            isfinite(self._metres(n)) for n in self._walks
        ):
            # No way on foot to any of them says something of this end, and nothing of the stops.
            self._ask, self._walks = None, {}
            return 0
        return min(self._walks, key=lambda n: (self._metres(n), n), default=0)

    def _in_reach(self, n: int) -> bool:
        straight = self.stops[n][1]
        return straight <= ENDPOINT_REACH_M and self._metres(n) <= WALK_REACH_M

    def _metres(self, n: int) -> float:
        walk = self._walks.get(n)
        return self.stops[n][1] if walk is None else walk

    def _by_walk(self, which: Sequence[int]) -> Iterator[int]:
        """Those of `which` that are in reach, the shortest walk first. No walk is shorter than its
        straight line, so one that is no longer than the next line is the next."""
        waiting: list[tuple[float, int]] = []
        for place, n in enumerate(which):
            while waiting and waiting[0][0] <= self.stops[n][1]:
                yield heappop(waiting)[1]
            if n not in self._walks:
                unasked = [each for each in which[place:] if each not in self._walks]
                self._ask_walks(unasked[:WALKS_AT_ONCE])
            if self._in_reach(n):
                heappush(waiting, (self._metres(n), n))
        while waiting:
            yield heappop(waiting)[1]

    def _ask_walks(self, which: list[int]) -> None:
        """The walk to each of these. A request fails whole for one stop with no way to it, so it is
        then asked again without that one, or by halves where nobody says which it is."""
        from longrun.core.data.cache import CacheMiss
        from longrun.core.models.context import BudgetExceeded

        walks: list[float | None] = [None] * len(which)
        if self._ask is not None and self._asks_left > 0:
            self._asks_left -= 1
            places = [self.stops[n][0]["at"] for n in which]
            try:
                walks = list(
                    self._ask(LatLon(lat=self._lat, lon=self._lon), places, back=self._back)
                )
            except NoRouteError as exc:
                if exc.point is not None and exc.point % 2 and len(which) > 1:
                    # It says which has no way near it: out and back is two points for each.
                    shut = which[exc.point // 2]
                    self._walks[shut] = inf
                    self._ask_walks([n for n in which if n != shut])
                    return
                if len(which) > 1:
                    half = len(which) // 2
                    self._ask_walks(which[:half])
                    self._ask_walks(which[half:])
                    return
                walks = [inf]
            except (CacheMiss, RoutingError, BudgetExceeded):
                self._ask = None
        self._walks.update(zip(which, walks, strict=True))

    def _judged(
        self, stop: dict[str, Any], at: datetime, since: datetime
    ) -> tuple[bool | None, str | None]:
        from longrun.core.geo.solar import utc_offset_for

        timetable = self._ctx.timetable
        if timetable is None:
            return _said(stop, at, since, None)
        offset, _how = utc_offset_for(self._lat, self._lon, since, self._ctx.utc_offset_hours)
        if offset not in self._times:
            keys = [str(row["stop_key"]) for row, _ in self.stops if row.get("stop_key")]
            self._times[offset] = timetable.leaving(
                keys, self._first, self._last, utc_offset_hours=offset
            )
        return _said(stop, at, since, self._times[offset].get(str(stop.get("stop_key") or "")))

    def _end(self, n: int, served: bool | None, why: str | None = None) -> EndStop:
        (stop, line_m), walk = self.stops[n], self._walks.get(n)
        if walk is None or not isfinite(walk):
            return EndStop(stop, line_m, served, why, line_m=line_m)
        return EndStop(stop, walk, served, why, walked=True, line_m=line_m)

    def _read(self, n: int, at: datetime) -> EndStop:
        found = self._end(n, None)
        board = departure_board(self._ctx, found.stop, at, found.distance_m, self._lat, self._lon)
        served, why = served_at(self._ctx, found.stop, at, board, self._lat, self._lon)
        return replace(found, served=served, why=why, board=board)

    def leaving_at(self, at: datetime) -> EndStop | None:
        """The nearest stop something leaves for a runner who gets to this end at `at`.

        Where nothing leaves any of them, the nearest that nobody can say it of: then it is not
        known. Otherwise the nearest. The board has the live times, so a stop whose departures
        are all cancelled is passed by like any other with none.
        """
        first = self._nearest
        if first is None:
            return None
        nearest = self._read(first, at)
        if nearest.served or not self.within:
            return nearest
        unread = nearest if nearest.served is None else None
        # Asked by the straight line, before anybody is asked for the walk. A longer one leaves
        # less time for a bus, and the board is read for the walk.
        maybe = {
            n: served
            for n, (stop, straight) in enumerate(self.stops)
            if n != first
            and (served := self._judged(stop, at, at + walk_to(straight))[0]) is not False
        }
        for n in self._by_walk(list(maybe)):
            if maybe[n] is None and unread is not None:
                continue
            found = self._read(n, at)
            if found.served:
                return _instead(nearest, found)
            if found.served is None:
                unread = unread or found
        if unread is not None:
            return unread
        too_far = [self._end(n, None) for n in maybe if not self._in_reach(n)]
        return _none_of(nearest, len(self.stops) - 1 - len(too_far), too_far)

    def called_before(self, at: datetime) -> EndStop | None:
        """The nearest stop something called at in time for a runner to be here at `at`: in the
        two hours before the walk from it."""
        first = self._nearest
        if first is None:
            return None
        if not self.within:
            return self._end(first, False)

        def called(n: int, metres: float) -> tuple[bool | None, str | None]:
            since = at - walk_to(metres) - timedelta(minutes=HORIZON_MIN)
            return self._judged(self.stops[n][0], at, since)

        unread: EndStop | None = None
        maybe = [
            n
            for n, (_stop, straight) in enumerate(self.stops)
            if called(n, straight)[0] is not False
        ]
        for n in self._by_walk(maybe):
            served, why = called(n, self._metres(n))
            if served:
                return self._end(n, True)
            if served is None:
                unread = unread or self._end(n, None, why)
        return unread or self._end(first, False)


def _instead(nearest: EndStop, found: EndStop) -> EndStop:
    """`found`, whose board says why it is not the stop the runner will see first."""
    if found.board is None or nearest.name == found.name:
        return found
    stop = f"the nearest stop, {nearest.name} ({nearest.away})"
    if nearest.served is None:
        said = f"whether anything leaves {stop}, then is not known: {nearest.why}"
    elif nearest.board is not None and nearest.board.cancelled:
        said = f"what leaves {stop}, then is cancelled"
    else:
        said = f"{stop}, has nothing leaving then"
    return replace(found, board=found.board.model_copy(update={"others": said}))


def _none_of(nearest: EndStop, others: int, too_far: Sequence[EndStop]) -> EndStop:
    """`nearest`, whose board says that it was not the only one asked."""
    said = [f"{_others(others)} either"] if others else []
    if too_far:
        # The first anybody sees on a map, named so that nobody sets off for it.
        stop = too_far[0]
        way = f"is {stop.away}" if stop.walked else "has no way to it on foot"
        more = f"; {len(too_far) - 1} more are too far on foot" if len(too_far) > 1 else ""
        said.append(f"{stop.name}, {stop.line_m:.0f} m off in a straight line, {way}{more}")
    if not said:
        return nearest
    text = ", and ".join(said)
    board = nearest.board and nearest.board.model_copy(update={"others": text})
    return replace(nearest, others=text, board=board)


def _others(count: int) -> str:
    stops = "the other stop" if count == 1 else f"any of the other {count} stops"
    return f"nothing leaves {stops} within {ENDPOINT_REACH_M / 1000:.0f} km"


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
        # The finish's board, at the stop the runner would walk to, however far where none is in
        # reach: "the nearest station is 1.9 km away and the next train leaves at 18:28" is the
        # answer a runner deciding whether to walk it wants (M26.9). No start board: nobody
        # arrives at a start to leave from it. What is asked of a start is whether anything
        # called there in the two hours before, when a runner could have got off it.
        spare = walk_to(WALK_REACH_M) + timedelta(minutes=HORIZON_MIN)
        hours = (when, when + spare) if label == "finish" else (when - spare, when)
        near = StopsInReach(
            ctx, frame, route, point.lat, point.lon, *hours, arriving=label == "start"
        )
        found = near.leaving_at(when) if label == "finish" else near.called_before(when)
        if found is None:
            values[f"{label}_stop_m"] = None
            values[f"{label}_served"] = False
            continue
        stop, served, board = found.stop, found.served, found.board
        within = near.within
        values[f"{label}_stop_m"] = round(found.distance_m, 1)
        if found.walked:
            values[f"{label}_stop_walked"] = True
        values[f"{label}_stop"] = _describe(stop)
        values[f"{label}_served"] = None if served is None else (served and within)

        if label == "finish":
            unknown = found.why
            if board is not None:
                result.departures.append(board)
                stopped = [a for a in board.alerts if a.effect == "no service"]
                if stopped and within:
                    result.flags.append(
                        _flag(
                            "finish_no_service_alert",
                            f"{_describe(stop)}, {found.away} from the finish: {stopped[0].header}",
                            finish.cum_dist_m,
                        )
                    )

        if label == "finish" and within and served is False:
            beside = f"{_describe(stop)} is {found.away} from the finish but "
            result.flags.append(
                _flag(
                    "finish_after_last_departure",
                    # The board's own words, so the flag and the board under it are one answer.
                    (
                        beside + board.nothing()
                        if board is not None and board.checked
                        else f"{beside}has no service at {when:%H:%M} on a {when:%A}"
                    )
                    + (f", and {found.others}" if found.others else ""),
                    finish.cum_dist_m,
                )
            )
        elif label == "finish" and not within:
            result.flags.append(
                _flag(
                    "finish_unserved",
                    f"nearest transit to the finish is {_describe(stop)}, {found.away}",
                    finish.cum_dist_m,
                )
            )
        elif label == "start" and not within:
            result.flags.append(
                _flag(
                    "start_unserved",
                    f"nearest transit to the start is {_describe(stop)}, {found.away}",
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
    "EndStop",
    "WALK_REACH_M",
    "StopsInReach",
    "away_said",
    "day_type",
    "in_service",
    "name",
    "nearest_stop",
    "nearest_stops",
    "score",
    "seconds_of_day",
    "served_at",
    "stop_served",
    "transit",
    "walk_to",
]
