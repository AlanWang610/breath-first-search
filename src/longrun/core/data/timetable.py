"""Departures read from a frozen timetable, at the time a runner reaches the stop (ADR 0065).

**A timetable reaches a plan through its own seam, not through `LayerStore`.** ADR 0043's
first obstacle was that every `LayerStore` method is a corridor query and a departure board
is a lookup by stop and time; widening the protocol would have given `PostGISLayerStore` a
method only this module calls, and every duck-typed test store a stub to grow. So
`Timetable` is a protocol of its own, injected on
`ScorerContext.timetable` the way ADR 0014 injects `FeatureSource`, and coverage survives
the bypass because a `DepartureBoard` carries `checked`, a reason and a vintage, which is
what a scorer records coverage from.

**Three stages, each doing what only it can.** A region build loads the timetable by
service (`core.data.gtfs.load_timetable`), because the date is unknown then. A freeze writes
the slice a corridor's stops use, as `transit_timetable.json` beside the GeoPackages. A plan
resolves which services run on its date and reads the board here - pure, with no I/O after
the slice is loaded and no cache, because a schedule is not a forecast (ADR 0043's third
obstacle does not arise).

**The calendar decides validity, not `feed_info.txt`** (ADR 0065). BART's version 72
declares 2026-01-12 to 2026-08-30 and its own calendar rows run to 2027-01-10; a date in
between is read, and the board carries the declared window as a caveat.

**Whether a stop is served is asked of the date too** (ADR 0113). `leaving` gives a scorer the
times things leave many stops, from the same services on the same dates a board reads, so "in
service" and the board under it are one answer. A date outside the feed's calendar is not known,
and is never read as service.

**Outside the calendar is judged at the stop** (ADR 0122). One route with dates to 15 January keeps
the calendar of a feed whose other routes end on 31 December, and on 4 January "nothing runs" at
their stops would be a guess about a timetable nobody has published yet. A stop all of whose
services have ended, or none of whose has begun, is not known for that date. A service's day is
not the calendar's: GTFS writes the 01:58 after its last evening as 25:58 of that evening. So a
departure the timetable holds is always given, and only its absence is left unsaid.
"""

from __future__ import annotations

import json
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field

from longrun.core.data.loads import Loads, of_files
from longrun.core.geo.gpx import haversine_m
from longrun.core.models.transit import BoardLine, DepartureBoard, UnreadReason, bound_for

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable, Iterable, Sequence

    from longrun.core.data.realtime import LiveTransit, LiveTrips

#: The file a freeze writes beside a fixture's GeoPackages.
SLICE_FILE = "transit_timetable.json"

#: Bumped when the layout changes, so a fixture written by another version is refused by
#: name rather than misread.
FORMAT = 1

#: How far past an arrival a board looks. Two hours covers the longest ordinary headway on a
#: rail line and stops a board turning into tomorrow's timetable.
HORIZON_MIN = 120

#: Departures shown per route and direction. Three is enough to see the headway.
PER_LINE = 3

#: Stops of one feed within this distance of the asked stop board together, so the bus stop
#: across the street from the one the route passes is on the same board.
CLUSTER_M = 150.0

#: Degrees of latitude that are further than that everywhere: 220 m.
CLUSTER_LAT_DEG = 0.002

#: "Tonight" ends here, for the last-departure-tonight line: a train at 00:57 is tonight's.
NIGHT_ENDS = time(4, 0)

#: Walking pace to a stop, metres per second, over the straight-line distance (ADR 0065).
#: Slower than an ordinary walk on purpose: this is the walk at the end of a long run, and a
#: board read for a runner who arrives later than it assumed shows a train they have missed.
#: Here rather than in a scorer so `boards_near` can use it: `core/data` may not import from
#: `core/scorers`.
WALK_TO_STOP_M_PER_S = 1.2

#: What a board says of a live feed that was read and has nothing about its times: its trips are
#: other ones, or have ids this timetable does not.
SILENT = "the live feed names none of these departures"

#: Boards `boards_near` returns at most, nearest station first.
NEAR_LIMIT = 5


class SliceFeed(BaseModel):
    """A feed as `gtfs.feeds` recorded it, carried into the slice."""

    model_config = ConfigDict(frozen=True)

    feed: str
    version: str
    publisher: str | None = None
    declared_start: date | None = None
    declared_end: date | None = None
    calendar_start: date | None = None
    calendar_end: date | None = None
    timezone: str | None = None
    uses_frequencies: bool = False
    untimed_rows: int | None = None
    source_url: str | None = None
    licence: str | None = None
    licence_url: str | None = None
    redistribution: str | None = None
    attribution: str | None = None
    #: Where the agency publishes GTFS-realtime, when it does and a plan may ask (ADR 0079).
    realtime_trips: str | None = None
    realtime_alerts: str | None = None

    @property
    def vintage(self) -> str:
        return f"{self.called}@{self.version}"

    @property
    def called(self) -> str:
        """What a sentence calls it. The version is a timestamp for some agencies, and it stands
        on the sheet's schedule credit rather than in the middle of every reason."""
        return f"gtfs-{self.feed}"


class SliceStop(BaseModel):
    """Where a stop boards, and the station a board names it by."""

    model_config = ConfigDict(frozen=True)

    station: str
    name: str
    lat: float
    lon: float


class SliceService(BaseModel):
    """A service's weekly pattern and the dates it runs between, as `calendar.txt` says."""

    model_config = ConfigDict(frozen=True)

    #: Seven 0/1 characters, Monday first.
    days: str
    start: date | None = None
    end: date | None = None


class TimetableSlice(BaseModel):
    """The part of a region's timetable a corridor's stops use."""

    format: int = FORMAT
    feeds: dict[str, SliceFeed] = Field(default_factory=dict)
    #: stop_key -> stop.
    stops: dict[str, SliceStop] = Field(default_factory=dict)
    #: "feed:service_id" -> service.
    services: dict[str, SliceService] = Field(default_factory=dict)
    #: ("feed:service_id", date, added): a date added to or removed from a service.
    exceptions: list[tuple[str, date, bool]] = Field(default_factory=list)
    #: (route, mode, headsign), indexed by `departures`. Dictionary-encoded because a station
    #: has a handful of these and thousands of departures.
    patterns: list[tuple[str, str, str]] = Field(default_factory=list)
    #: (stop_key, "feed:service_id", seconds after the service day's midnight, pattern).
    departures: list[tuple[str, str, int, int]] = Field(default_factory=list)
    #: The trip behind each departure, in the same order, or empty in a slice that carries
    #: none. A live update names a trip, so without this a prediction has nothing to amend.
    trips: list[str] = Field(default_factory=list)
    #: "feed:route_id" -> the pattern's route label. A live alert names a route by its id.
    routes: dict[str, str] = Field(default_factory=dict)


#: `SliceFeed` fields written only when set, so a slice frozen before them re-freezes to the
#: same bytes.
_OPTIONAL_FEED_FIELDS = ("realtime_trips", "realtime_alerts")


def write_slice(timetable: TimetableSlice, path: Path) -> int:
    """Write a slice deterministically, one departure per line, and return the byte count.

    One per line so that re-freezing against a newer feed version reads, in review, as the
    timetable change it is rather than as one rewritten line. Patterns are sorted and the
    departures re-indexed against the sorted order, so the same timetable always writes the
    same bytes.
    """
    order = sorted(set(timetable.patterns))
    position = {pattern: index for index, pattern in enumerate(order)}
    trips = timetable.trips or [""] * len(timetable.departures)
    rows = sorted(
        (stop, service, seconds, position[timetable.patterns[pattern]], trip)
        for (stop, service, seconds, pattern), trip in zip(timetable.departures, trips, strict=True)
    )
    data = timetable.model_dump(mode="json")
    for feed in data["feeds"].values():
        for name in _OPTIONAL_FEED_FIELDS:
            if feed[name] is None:
                del feed[name]
    sections: list[str] = [f'"format": {timetable.format}']
    for name in ("feeds", "stops", "services"):
        entries = [
            f"  {json.dumps(key)}: {json.dumps(value, sort_keys=True)}"
            for key, value in sorted(data[name].items())
        ]
        sections.append(_block(name, entries, "{", "}"))
    exceptions = sorted(
        [service, day.isoformat(), added] for service, day, added in timetable.exceptions
    )
    sections.append(_block("exceptions", [f"  {json.dumps(row)}" for row in exceptions]))
    sections.append(_block("patterns", [f"  {json.dumps(list(row))}" for row in order]))
    sections.append(_block("departures", [f"  {json.dumps(list(row[:4]))}" for row in rows]))
    if timetable.trips:
        sections.append(_block("trips", [f"  {json.dumps(row[4])}" for row in rows]))
    if timetable.routes:
        entries = [f"  {json.dumps(k)}: {json.dumps(v)}" for k, v in timetable.routes.items()]
        sections.append(_block("routes", sorted(entries), "{", "}"))
    text = "{\n" + ",\n".join(sections) + "\n}\n"
    path.write_text(text, encoding="utf-8", newline="\n")
    return len(text.encode("utf-8"))


def _block(name: str, entries: list[str], opening: str = "[", closing: str = "]") -> str:
    if not entries:
        return f'"{name}": {opening}{closing}'
    return f'"{name}": {opening}\n' + ",\n".join(entries) + f"\n{closing}"


def read_slice(path: Path) -> TimetableSlice:
    """Read a slice, refusing one written in another layout."""
    timetable = TimetableSlice.model_validate_json(path.read_text(encoding="utf-8"))
    if timetable.format != FORMAT:
        raise ValueError(f"{path.name} is timetable format {timetable.format}; expected {FORMAT}")
    return timetable


# --- resolving a date ---------------------------------------------------------------


class _Index:
    """The slice, indexed for boards: departures by stop, exceptions by service and day."""

    def __init__(self, timetable: TimetableSlice) -> None:
        self.slice = timetable
        self.by_stop: dict[str, list[tuple[str, int, int, str]]] = defaultdict(list)
        trips = timetable.trips or [""] * len(timetable.departures)
        for (stop, service, seconds, pattern), trip in zip(
            timetable.departures, trips, strict=True
        ):
            self.by_stop[stop].append((service, seconds, pattern, trip))
        self.exceptions: dict[tuple[str, date], bool] = {
            (service, day): added for service, day, added in timetable.exceptions
        }
        self._active: dict[tuple[str, date], set[str]] = {}
        self._spans: dict[str, tuple[date, date]] | None = None
        #: The stops boarded together with a stop, and what leaves them around a day. A plan
        #: reads one board again for every way round it tries, a few minutes on.
        self._beside: dict[str, list[str]] = {}
        self._leaving: dict[tuple[str, date], list[_Departure]] = {}

    def spans(self) -> dict[str, tuple[date, date]]:
        """The first and the last day each service can run on. One with no day at all has none."""
        if self._spans is None:
            spans = {
                service: (spec.start or date.min, spec.end or date.max)
                for service, spec in self.slice.services.items()
                if "1" in spec.days
            }
            for (service, day), added in self.exceptions.items():
                if added:
                    first, last = spans.get(service, (day, day))
                    spans[service] = (min(first, day), max(last, day))
            self._spans = spans
        return self._spans

    def scheduled(
        self, feed: str, stop_key: str, stop: SliceStop, day: date
    ) -> tuple[list[str], list[_Departure]]:
        """`_cluster` and its `_candidates`, worked out once."""
        if stop_key not in self._beside:
            self._beside[stop_key] = _cluster(self, feed, stop_key, stop)
        cluster = self._beside[stop_key]
        if (stop_key, day) not in self._leaving:
            self._leaving[stop_key, day] = _candidates(self, feed, cluster, day)
        return cluster, self._leaving[stop_key, day]

    def active(self, feed: str, day: date) -> set[str]:
        """The services of `feed` that run on `day`.

        The weekly pattern within the service's dates, then the day's exceptions on top: an
        added date runs whatever the pattern says, a removed one does not.
        """
        key = (feed, day)
        if key not in self._active:
            prefix = f"{feed}:"
            running: set[str] = set()
            for service, spec in self.slice.services.items():
                if not service.startswith(prefix):
                    continue
                runs = (
                    spec.days[day.weekday()] == "1"
                    and (spec.start is None or spec.start <= day)
                    and (spec.end is None or day <= spec.end)
                )
                runs = self.exceptions.get((service, day), runs)
                if runs:
                    running.add(service)
            for (service, when), added in self.exceptions.items():
                if when == day and added and service.startswith(prefix):
                    running.add(service)
            self._active[key] = running
        return self._active[key]


def _why_outside(feed: SliceFeed, day: date) -> tuple[UnreadReason, str] | None:
    """Why this feed's calendar says nothing of a day, or `None`."""
    if (feed.calendar_start is not None and day < feed.calendar_start) or (
        feed.calendar_end is not None and day > feed.calendar_end
    ):
        return (
            "date_outside_calendar",
            f"{feed.called}'s calendar runs {feed.calendar_start} to {feed.calendar_end}, "
            f"and {day} is outside it",
        )
    return None


def _why_clock(
    feed: SliceFeed, arrive_at: datetime, utc_offset_hours: float | None
) -> tuple[UnreadReason, str] | None:
    """Why an arrival cannot be put on this feed's clock, or `None`."""
    if utc_offset_hours is None:
        return (
            "route_clock_unresolved",
            "the route's UTC offset is unknown, so an arrival cannot be put on the agency's clock",
        )
    agency_offset = _offset(feed.timezone, arrive_at)
    if agency_offset is None or abs(agency_offset - utc_offset_hours) > 1e-6:
        clock = (
            f"{feed.timezone} (UTC{agency_offset:+g})"
            if agency_offset is not None
            else f"{feed.timezone or 'no stated timezone'}"
        )
        return (
            "timezone_mismatch",
            f"{feed.called} keeps {clock} and the route is UTC{utc_offset_hours:+g}",
        )
    return None


def _span(index: _Index, services: Iterable[str]) -> tuple[date, date] | None:
    """From the first day any of these services can run to the last, or `None` with no day."""
    spans = index.spans()
    held = [spans[service] for service in services if service in spans]
    return (min(first for first, _ in held), max(last for _, last in held)) if held else None


def why_out_of_dates(
    index: _Index, feed: SliceFeed, services: Iterable[str], day: date
) -> str | None:
    """Why nothing is known on `day` of a stop these services call at, or `None`.

    Between the first of them and the last, a day with none is a day nothing runs: the agency has
    published both sides of it.
    """
    span = _span(index, services)
    if span is None or span[0] <= day <= span[1]:
        return None
    if day > span[1]:
        return f"{feed.called}'s services at this stop ended {span[1]}, before {day}"
    return f"{feed.called}'s services at this stop begin {span[0]}, after {day}"


def _nights(arrive_at: datetime) -> tuple[date, ...]:
    """The service days a runner's hour can belong to: the date, and in the small hours the one
    before it too, whose last departures are written past 24:00."""
    day = arrive_at.date()
    return (day, day - timedelta(days=1)) if arrive_at.time() < NIGHT_ENDS else (day,)


def stop_unread_days(
    index: _Index, feed: SliceFeed, services: Iterable[str], start: datetime, end: datetime
) -> dict[date, str]:
    """Each date from the day before `start` to `end` that the feed's calendar or the stop's own
    services do not reach, and why."""
    held = tuple(services)
    found: dict[date, str] = {}
    for day in _dates(start, end):
        outside = _why_outside(feed, day)
        why = outside[1] if outside else why_out_of_dates(index, feed, held, day)
        if why is not None:
            found[day] = why
    return found


def _dates(start: datetime, end: datetime) -> list[date]:
    """The service days that can have a departure between two times, by GTFS's 24:57."""
    first = start.date() - timedelta(days=1)
    return [first + timedelta(days=n) for n in range((end.date() - first).days + 1)]


def _why_partial(feed: SliceFeed) -> tuple[UnreadReason, str] | None:
    """Why this feed's times are not all of its departures, or `None` when they are."""
    if feed.uses_frequencies:
        return (
            "frequency_based",
            f"{feed.called} defines trips by headway that are not expanded in this timetable",
        )
    if feed.untimed_rows:
        return (
            "untimed_departures",
            f"{feed.called} has {feed.untimed_rows} stop times with no time, "
            "which this reader does not interpolate",
        )
    return None


@dataclass(frozen=True)
class StopTimes:
    """When things leave one stop, over the hours somebody asked about."""

    #: Local wall-clock times, earliest first.
    times: Sequence[datetime]
    #: The service days in those hours that this stop's timetable does not reach, and why. A time
    #: that is there is still a departure; none is not a no.
    unread: dict[date, str] = field(default_factory=dict)
    #: Why the times are not all there are. One of them is still a departure; none is not a no.
    partial: str | None = None
    #: From when to when an arrival is not on the agency's clock, and why. Nothing is said then.
    off_clock: tuple[tuple[datetime, datetime, str], ...] = ()

    @property
    def idle(self) -> bool:
        """Nothing leaves in all the hours asked about, and that is known."""
        return not (self.times or self.unread or self.partial or self.off_clock)

    def served(self, arrive_at: datetime) -> bool | None:
        """Whether something leaves within a board's horizon of `arrive_at`; `None`: not known.

        The board's own question, so a stop called served has a board with a time on it.
        """
        if self._off_clock(arrive_at) is not None:
            return None
        at = bisect_left(self.times, arrive_at)
        if at < len(self.times):
            if self.times[at] <= arrive_at + timedelta(minutes=HORIZON_MIN):
                return True
        return None if self._unread(arrive_at) or self.partial else False

    def why(self, arrive_at: datetime) -> str | None:
        return self._unread(arrive_at) or self._off_clock(arrive_at) or self.partial

    def _unread(self, arrive_at: datetime) -> str | None:
        return next((self.unread[day] for day in _nights(arrive_at) if day in self.unread), None)

    def _off_clock(self, arrive_at: datetime) -> str | None:
        return next((why for a, b, why in self.off_clock if a <= arrive_at <= b), None)


def off_clock(
    feed: SliceFeed, start: datetime, end: datetime, utc_offset_hours: float | None
) -> tuple[tuple[datetime, datetime, str], ...]:
    """The hours from `start` to `end` in which the agency's clock is not the route's, and why.

    Asked by the hour, because clocks change in a night: a run that sets out before the change
    has the departures up to it.
    """
    found: list[tuple[datetime, datetime, str]] = []
    at = start
    while True:
        until = min(at.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1), end)
        why = _why_clock(feed, at, utc_offset_hours)
        if why is not None:
            joined = found and found[-1][1] >= at - timedelta(microseconds=1)
            since = found.pop()[0] if joined else at
            # Up to the next hour and not into it, which may be on the route's clock.
            last = until if until == end else until - timedelta(microseconds=1)
            found.append((since, last, why[1]))
        if until >= end:
            break
        at = until
    return tuple(found)


@lru_cache(maxsize=512)
def _clocks_change(zone: str | None, day: date) -> tuple[int, int] | None:
    """When the clocks change in the night after a service day: the seconds after its midnight, and
    how many the clock then jumps. `None` on every other night.

    A GTFS time is counted from the service day's midnight and not read off a clock: 26:30 on the
    evening summer time begins is 03:30, and no clock shows 02:30.
    """
    noon = datetime.combine(day, time(12))
    before, after = _offset(zone, noon), _offset(zone, noon + timedelta(days=1))
    if before is None or after is None or before == after:
        return None
    midnight = datetime.combine(day, time(), tzinfo=UTC) - timedelta(hours=before)
    for hour in range(24, 37):
        there = (midnight + timedelta(hours=hour)).astimezone(ZoneInfo(str(zone)))
        if there.utcoffset() == timedelta(hours=after):
            return hour * 3600, round((after - before) * 3600)
    return None


def _wall(service_day: date, seconds: int, change: tuple[int, int] | None) -> datetime:
    """What the clock shows at a GTFS time, across a night the clocks change."""
    if change is not None and seconds >= change[0]:
        seconds += change[1]
    return datetime.combine(service_day, time()) + timedelta(seconds=seconds)


def service_runs(
    index: _Index, feed: str, start: datetime, end: datetime
) -> list[tuple[str, datetime, int, int]]:
    """What of `feed` runs between two times: each service with the time its seconds are counted
    from, and the seconds after it that lie between them. The day before counts, for GTFS's 24:57,
    and in two parts when the clocks change in its night."""
    found: list[tuple[str, datetime, int, int]] = []
    zone = index.slice.feeds[feed].timezone if feed in index.slice.feeds else None
    for day in _dates(start, end):
        services = sorted(index.active(feed, day))
        midnight = datetime.combine(day, time())
        change = _clocks_change(zone, day)
        cut, jump = change or (None, 0)
        parts = [(midnight, 0, None if cut is None else cut - 1)]
        if cut is not None:
            parts.append((midnight + timedelta(seconds=jump), cut, None))
        for base, first, last in parts:
            low, high = (int((edge - base).total_seconds()) for edge in (start, end))
            low = max(low, first)
            high = high if last is None else min(high, last)
            if low <= high:
                found += [(service, base, low, high) for service in services]
    return found


def leaving(
    index: _Index | None,
    stop_keys: Iterable[str],
    start: datetime,
    end: datetime,
    *,
    utc_offset_hours: float | None,
) -> dict[str, StopTimes]:
    """When things leave each stop between two times. A stop not in the timetable is absent."""
    found: dict[str, StopTimes] = {}
    if index is None:
        return found
    runs: dict[str, dict[str, list[tuple[datetime, int, int]]]] = {}
    clocks: dict[str, tuple[tuple[datetime, datetime, str], ...]] = {}
    for key in stop_keys:
        name = key.partition(":")[0]
        feed = index.slice.feeds.get(name)
        if feed is None:
            continue
        if name not in runs:
            runs[name] = defaultdict(list)
            for service, midnight, low, high in service_runs(index, name, start, end):
                runs[name][service].append((midnight, low, high))
            clocks[name] = off_clock(feed, start, end, utc_offset_hours)
        if key not in index.slice.stops:
            # A date outside the calendar is outside it for every stop of the feed, in the
            # slice or not. Otherwise a stop the slice left out is not at hand.
            outside = stop_unread_days(index, feed, (), start, end)
            if clocks[name] or any(day >= start.date() for day in outside):
                left_out = f"{key} is not in the frozen timetable"
                found[key] = StopTimes((), outside, left_out, clocks[name])
            continue
        times = sorted(
            midnight + timedelta(seconds=seconds)
            for service, seconds, _pattern, _trip in index.by_stop.get(key, ())
            for midnight, low, high in runs[name].get(service, ())
            if low <= seconds <= high
        )
        partial = _why_partial(feed)
        services = {service for service, *_ in index.by_stop.get(key, ())}
        found[key] = StopTimes(
            times,
            stop_unread_days(index, feed, services, start, end),
            None if partial is None else partial[1],
            clocks[name],
        )
    return found


def board(
    index: _Index | None,
    stop_key: str,
    arrive_at: datetime,
    *,
    utc_offset_hours: float | None,
    live: LiveTransit | None = None,
) -> DepartureBoard:
    """What leaves `stop_key`'s station after `arrive_at`, or another agency's stop at that pole.

    The agencies of a city share poles, and each publishes a stop of its own there. A runner takes
    whichever bus comes, so where the asked agency has none the others' boards are asked. Where it
    has one, the board is its own and the others are not on it. A stop
    of 153 departures was said to have nothing running, by the timetable of the agency with six.
    Where one of them cannot be read, "nothing" is not known either.
    """

    def ask(key: str) -> DepartureBoard:
        return board_of_one(index, key, arrive_at, utc_offset_hours=utc_offset_hours, live=live)

    return board_of_all(stop_key, ask, lambda: _others_at(index, stop_key))


def board_of_all(
    stop_key: str, ask: Callable[[str], DepartureBoard], beside: Callable[[], Iterable[str]]
) -> DepartureBoard:
    """`ask`'s board of a stop, or that of a stop of another agency's `beside` it (see `board`)."""
    asked = ask(stop_key)
    if asked.lines:
        return asked
    others = [ask(key).model_copy(update={"asked_key": stop_key}) for key in beside()]
    if leaving := next((each for each in others if each.lines), None):
        silent = [each.reason for each in (asked, *others) if not each.checked and each.reason]
        return leaving.model_copy(update={"not_read": list(dict.fromkeys(silent))})
    if not asked.checked:
        return asked
    if unread := next((each for each in others if not each.checked), None):
        return unread

    def soonest(each: DepartureBoard) -> tuple[bool, datetime]:
        return each.reason_code == "no_service_on_date", each.first_after or datetime.max

    return min([asked, *others], key=soonest)


def _others_at(index: _Index | None, stop_key: str) -> list[str]:
    stop = None if index is None else index.slice.stops.get(stop_key)
    if index is None or stop is None:
        return []
    stops = ((key, other.lat, other.lon) for key, other in index.slice.stops.items())
    return nearest_of_each_feed(stop_key, (stop.lat, stop.lon), stops)


def nearest_of_each_feed(
    stop_key: str, at: tuple[float, float], stops: Iterable[tuple[str, float, float]]
) -> list[str]:
    """The nearest stop of each other feed that boards with this one, nearest first."""
    mine = stop_key.partition(":")[0]
    nearest: dict[str, tuple[float, str]] = {}
    for key, lat, lon in stops:
        feed = key.partition(":")[0]
        if feed == mine or abs(lat - at[0]) >= CLUSTER_LAT_DEG:
            continue
        away = haversine_m(*at, lat, lon)
        if away <= CLUSTER_M:
            nearest[feed] = min(nearest.get(feed, (away, key)), (away, key))
    return [key for _, key in sorted(nearest.values())]


def board_of_one(
    index: _Index | None,
    stop_key: str,
    arrive_at: datetime,
    *,
    utc_offset_hours: float | None,
    live: LiveTransit | None = None,
) -> DepartureBoard:
    """What one agency has leaving `stop_key`'s station, or why that could not be read.

    `arrive_at` is local wall-clock time, as every ETA is (ADR 0045), and GTFS times are the
    agency's wall clock. The two are compared only when the agency's clock and the route's
    agree on that date; when they do not, the board refuses rather than converts.

    `live` amends the answer where the agency publishes GTFS-realtime and the arrival is near
    enough for it to speak: predicted times, cancellations and service alerts (ADR 0079).
    """

    def unread(code: Any, reason: str, *, station: str | None = None) -> DepartureBoard:
        return DepartureBoard(
            stop_key=stop_key,
            station=station,
            arrive_at=arrive_at,
            checked=False,
            reason_code=code,
            reason=reason,
        )

    if index is None:
        return unread("no_timetable", "no timetable was frozen for this corridor")
    timetable = index.slice
    feed_name = stop_key.partition(":")[0]
    feed = timetable.feeds.get(feed_name)
    if feed is None:
        return unread(
            "feed_not_in_timetable", f"the {feed_name} timetable is not in this corridor's slice"
        )
    stop = timetable.stops.get(stop_key)
    if stop is None:
        return unread("stop_not_in_timetable", f"{stop_key} is not in the frozen timetable")

    terms: dict[str, Any] = {
        "vintage": feed.vintage,
        "licence": feed.licence,
        "licence_url": feed.licence_url,
        "attribution": feed.attribution,
    }

    def no(code: Any, reason: str) -> DepartureBoard:
        return unread(code, reason, station=stop.name).model_copy(update=terms)

    day, night = arrive_at.date(), min(_nights(arrive_at))
    outside = _why_outside(feed, day) or _why_outside(feed, night)
    why = _why_clock(feed, arrive_at, utc_offset_hours) or _why_partial(feed)
    if why is not None:
        return no(*(outside or why))

    cluster, scheduled = index.scheduled(feed_name, stop_key, stop, day)
    services = {service for key in cluster for service, *_ in index.by_stop.get(key, ())}
    departures = scheduled
    amended: dict[str, Any] = {}
    if live is not None and utc_offset_hours is not None:
        departures, amended = _amend(
            index, feed, cluster, departures, arrive_at, utc_offset_hours, live
        )
    horizon = arrive_at + timedelta(minutes=HORIZON_MIN)
    leaves = any(arrive_at <= one.when <= horizon for one in (*scheduled, *departures))
    if not leaves:
        # Nothing the timetable holds, which is an answer only for days it reaches.
        if outside is not None:
            return no(*outside)
        gone = why_out_of_dates(index, feed, services, day) or why_out_of_dates(
            index, feed, services, night
        )
        if gone is not None:
            return no("date_outside_calendar", gone)
    departures = _each_trip_once(departures, stop_key, arrive_at)
    ended = _ended_lines(
        index, cluster, night, {one.pattern for one in departures if one.when >= arrive_at}
    )
    candidates = [(d.when, d.pattern) for d in departures]
    # The night that is under way: at 00:45 the last train is the 01:10, not the next evening's.
    tonight = datetime.combine(night + timedelta(days=1), NIGHT_ENDS)
    caveats = []
    if (feed.declared_start is not None and day < feed.declared_start) or (
        feed.declared_end is not None and night > feed.declared_end
    ):
        caveats.append(
            f"outside the window {feed.called} declares, {feed.declared_start} to "
            f"{feed.declared_end}; read from its calendar"
        )
    caveats += ended
    after = sorted(t for t, _ in candidates if t > arrive_at)
    answered = DepartureBoard(
        stop_key=stop_key,
        station=stop.name,
        arrive_at=arrive_at,
        checked=True,
        caveat="; ".join(caveats) or None,
        **terms,
        **amended,
    )

    if not leaves and not any(t.date() == day for t, _ in candidates):
        return answered.model_copy(
            update={
                "reason_code": "no_service_on_date",
                "reason": f"nothing runs at {stop.name} on {day:%a %Y-%m-%d}",
                "first_after": after[0] if after else None,
            }
        )

    by_line: dict[int, list[datetime]] = defaultdict(list)
    late: dict[tuple[int, datetime], float | None] = {}
    for departure in departures:
        by_line[departure.pattern].append(departure.when)
        late[departure.pattern, departure.when] = departure.late_min
    lines: list[BoardLine] = []
    for pattern, times in by_line.items():
        # Two vehicles of one line at one minute read as one time.
        ordered = sorted({t for t in times if t >= arrive_at})
        upcoming = [t for t in ordered if t <= horizon][:PER_LINE]
        if not upcoming:
            continue
        route, mode, headsign = timetable.patterns[pattern]
        remaining = [t for t in ordered if t < tonight]
        lines.append(
            BoardLine(
                route=route,
                mode=mode,
                headsign=headsign,
                next=upcoming,
                last=remaining[-1] if remaining else None,
                late_min=[late[pattern, t] for t in upcoming] if answered.live_at else [],
            )
        )
    lines.sort(key=lambda line: (line.next[0], line.route, line.headsign))
    if (
        answered.live_at
        and lines
        and not answered.cancelled
        and not any(minutes is not None for line in lines for minutes in line.late_min)
    ):
        # What the feed amended is not on the board: a bus that has gone, or tomorrow's. These
        # times are the schedule's, and called live they read as on time.
        lines = [line.model_copy(update={"late_min": []}) for line in lines]
        answered = answered.model_copy(
            update={"live_at": None, "live_reason": _silent(answered.live_reason)}
        )
    if not lines:
        return answered.model_copy(
            update={
                "reason_code": "nothing_within_horizon",
                "reason": (
                    f"nothing leaves {stop.name} within {HORIZON_MIN} min of {arrive_at:%H:%M}"
                ),
                "first_after": after[0] if after else None,
            }
        )
    return answered.model_copy(update={"lines": lines})


@dataclass(frozen=True, slots=True)
class _Departure:
    """One departure on one service day, amended by a live feed or not."""

    when: datetime
    pattern: int
    stop_key: str
    trip: str
    service_day: date
    late_min: float | None = None


def _cluster(index: _Index, feed: str, stop_key: str, stop: SliceStop) -> list[str]:
    """The stops that board together with this one: its station, and any within `CLUSTER_M`."""
    return [
        key
        for key, other in index.slice.stops.items()
        if key.startswith(f"{feed}:")
        and (
            other.station == stop.station
            # A slice may hold a whole line's stops, and most are nowhere near this one.
            or abs(other.lat - stop.lat) < CLUSTER_LAT_DEG
            and haversine_m(stop.lat, stop.lon, other.lat, other.lon) <= CLUSTER_M
        )
    ]


def _ended_lines(index: _Index, cluster: list[str], day: date, leaving: set[int]) -> list[str]:
    """The routes at a cluster of stops whose every service has ended by the service day `day`, by
    the day it did. Not one of a pattern still `leaving`: its last night runs into this morning.

    Said beside the times there are: they are the other routes', and what takes over from these is
    not published here.
    """
    routes: dict[str, set[str]] = defaultdict(set)
    for key in cluster:
        for service, _seconds, pattern, _trip in index.by_stop.get(key, ()):
            routes[index.slice.patterns[pattern][0]].add(service)
    ended: dict[date, list[str]] = defaultdict(list)
    still = {index.slice.patterns[pattern][0] for pattern in leaving}
    for route, services in sorted(routes.items()):
        span = _span(index, services)
        if span is not None and span[1] < day and route not in still:
            ended[span[1]].append(route or "an unnamed line")
    return [f"no times after {last} for {', '.join(ended[last])}" for last in sorted(ended)]


def _candidates(index: _Index, feed: str, cluster: list[str], day: date) -> list[_Departure]:
    """Every scheduled departure from a cluster of stops on service days D-1, D and D+1.

    Three service days, because GTFS times run past 24:00: yesterday's 24:57 is this
    morning's 00:57, and an arrival at 23:30 wants tomorrow's first train when tonight's are
    gone.
    """
    found: list[_Departure] = []
    for offset in (-1, 0, 1):
        service_day = day + timedelta(days=offset)
        running = index.active(feed, service_day)
        if not running:
            continue
        change = _clocks_change(index.slice.feeds[feed].timezone, service_day)
        for key in cluster:
            for service, seconds, pattern, trip in index.by_stop.get(key, ()):
                if service in running:
                    when = _wall(service_day, seconds, change)
                    found.append(_Departure(when, pattern, key, trip, service_day))
    return found


def _each_trip_once(
    departures: list[_Departure], stop_key: str, arrive_at: datetime
) -> list[_Departure]:
    """One stop's calls for a trip that calls at several of the station's.

    A bus that stops on both sides of a junction is on the board of each, and boarded together
    it was two departures a minute apart. The asked stop's call is kept, which is where the
    runner is, or the first one they can still catch. A trip with no id - a slice frozen without
    them, a service by headway - cannot be told from the next one, and stays.
    """
    calls: dict[tuple[str, date], dict[str, list[datetime]]] = defaultdict(dict)
    for one in departures:
        if one.trip:
            calls[one.trip, one.service_day].setdefault(one.stop_key, []).append(one.when)
    kept: dict[tuple[str, date], str] = {}
    for run, stops in calls.items():
        if len(stops) == 1:
            continue  # it calls at one of them, which is the one
        ahead = {
            k: min(t) for k, whens in stops.items() if (t := [w for w in whens if w >= arrive_at])
        }
        choice = ahead or {k: min(whens) for k, whens in stops.items()}
        kept[run] = stop_key if stop_key in choice else min(choice, key=lambda k: (choice[k], k))
    if not kept:
        return departures
    return [
        d
        for d in departures
        if not d.trip or kept.get((d.trip, d.service_day), d.stop_key) == d.stop_key
    ]


def _amend(
    index: _Index,
    feed: SliceFeed,
    cluster: list[str],
    departures: list[_Departure],
    arrive_at: datetime,
    offset_hours: float,
    live: LiveTransit,
) -> tuple[list[_Departure], dict[str, Any]]:
    """The departures as the agency's live feed has them, and what the board says about it.

    A trip the feed does not mention keeps its scheduled time: most feeds predict only the
    trips already running. A trip mentioned *without this stop* also keeps it, because a feed
    drops the stops a vehicle has passed and never says which case it is.
    """
    from longrun.core.data.realtime import alerts_during, calls_said

    offset = timedelta(hours=offset_hours)
    arrive = (arrive_at - offset).replace(tzinfo=UTC)
    prefix = f"{feed.feed}:"
    # Asked about every stop and route in the slice rather than this board's, so boards of one
    # slice are one cache entry. A region's slices differ, and share the download (ADR 0154).
    said: dict[str, Any] = {}
    if feed.realtime_trips or feed.realtime_alerts:
        said = {"live_reason": why} if (why := live.unasked(arrive)) else {}
    if feed.realtime_trips is not None and live.predicts(arrive):
        if not index.slice.trips:
            said["live_reason"] = "the frozen timetable names no trips; freeze it again"
        else:
            stops = [key[len(prefix) :] for key in index.slice.stops if key.startswith(prefix)]
            told = live.trips(feed.realtime_trips, stops)
            if told.reason is not None:
                said["live_reason"] = told.reason
            else:
                said["live_at"] = told.at
                kept: list[_Departure] = []
                cancelled: list[tuple[datetime, str]] = []
                runs = _undated_runs(departures, told, prefix, live.now(), offset)
                calls: dict[tuple[str, date, str], list[datetime]] = {}
                for one in sorted(departures, key=lambda one: one.when):
                    calls.setdefault((one.trip, one.service_day, one.stop_key), []).append(one.when)
                for one in departures:
                    update = told.of(one.trip, one.service_day)
                    if update is None and runs.get(one.trip) == one.service_day:
                        update = told.undated(one.trip)
                    leaves = calls[one.trip, one.service_day, one.stop_key]
                    at_stop = calls_said(
                        (update or {}).get("stops", {}).get(one.stop_key[len(prefix) :]),
                        [(when - offset).replace(tzinfo=UTC) for when in leaves],
                    )[leaves.index(one.when)]
                    if update is not None and (update["cancelled"] or at_stop.get("skipped")):
                        route, _mode, headsign = index.slice.patterns[one.pattern]
                        cancelled.append(
                            (one.when, f"{one.when:%H:%M} {bound_for(route, headsign)}")
                        )
                        continue
                    when = one.when
                    if at_stop.get("time") is not None:
                        when = datetime.fromtimestamp(at_stop["time"], tz=UTC) + offset
                        when = when.replace(tzinfo=None, second=0)
                    elif at_stop.get("delay") is not None:
                        when = one.when + timedelta(seconds=at_stop["delay"])
                    minutes = (
                        round((when - one.when).total_seconds() / 60.0, 1) if at_stop else None
                    )
                    kept.append(replace(one, when=when, late_min=minutes))
                departures = kept
                if departures and not cancelled and all(d.late_min is None for d in departures):
                    # Read, and it speaks about none of these: the times stay the schedule's
                    # and must not be shown as live ones.
                    said = {"live_reason": SILENT}
                horizon = arrive_at + timedelta(minutes=HORIZON_MIN)
                said["cancelled"] = [
                    text for when, text in sorted(cancelled) if arrive_at <= when <= horizon
                ]
    if feed.realtime_alerts is not None and live.announces(arrive):
        stops = [key[len(prefix) :] for key in index.slice.stops if key.startswith(prefix)]
        stops += [s.station[len(prefix) :] for k, s in index.slice.stops.items() if k in cluster]
        routes = {
            key[len(prefix) :]: label
            for key, label in index.slice.routes.items()
            if key.startswith(prefix)
        }
        found, reason = live.alerts(feed.realtime_alerts, stops, routes)
        if reason is not None:
            unread = f"service alerts: {reason}"
            if said.get("live_reason") == SILENT:
                said["live_reason"] = _silent(unread)
            said.setdefault("live_reason", unread)
        here = {key[len(prefix) :] for key in cluster}
        here |= {index.slice.stops[key].station[len(prefix) :] for key in cluster}
        lines = {index.slice.patterns[one.pattern][0] for one in departures}
        said["alerts"] = alerts_during(
            found,
            arrive,
            arrive + timedelta(minutes=HORIZON_MIN),
            now=live.now(),
            stops=here,
            routes={key for key, label in routes.items() if label in lines},
            offset_hours=offset_hours,
        )
    return departures, said


def _silent(alerts_unread: str | None) -> str:
    """That the trips' feed names none of a board's, and what went unread of its alerts."""
    return f"{SILENT}; {alerts_unread}" if alerts_unread else SILENT


def _undated_runs(
    departures: list[_Departure],
    told: LiveTrips,
    prefix: str,
    now: datetime,
    offset: timedelta,
) -> dict[str, date]:
    """Which service day each undated update is about: trip to day.

    The candidates hold three service days, and an update with no `start_date` matches a
    daily trip on all of them. Applied to each, tomorrow's 18:28 took today's prediction and
    left the board. It describes one run: the one scheduled nearest to the time it predicts,
    or nearest to now where it gives a delay or a cancellation. With none within
    `UNDATED_REACH` it is about a run that is not here, and amends nothing.
    """
    from longrun.core.data.realtime import UNDATED_REACH, calls_said

    nearest: dict[str, tuple[timedelta, date]] = {}
    for one in departures:
        update = told.undated(one.trip)
        if update is None:
            continue
        leaves = (one.when - offset).replace(tzinfo=UTC)
        [said] = calls_said(update["stops"].get(one.stop_key[len(prefix) :]), [leaves])
        about = now if said.get("time") is None else datetime.fromtimestamp(said["time"], tz=UTC)
        apart = abs(leaves - about)
        if apart <= UNDATED_REACH and (one.trip not in nearest or apart < nearest[one.trip][0]):
            nearest[one.trip] = (apart, one.service_day)
    return {trip: day for trip, (_, day) in nearest.items()}


def _offset(zone: str | None, when: datetime) -> float | None:
    """A timezone's UTC offset in hours at a local wall-clock time, or `None` if unknown."""
    if not zone or zone == "mixed":
        return None
    try:
        delta = when.replace(tzinfo=ZoneInfo(zone)).utcoffset()
    except (ZoneInfoNotFoundError, ValueError):
        return None
    return None if delta is None else delta.total_seconds() / 3600.0


def boards_near(
    layers: Any,
    timetable: Any,
    lat: float,
    lon: float,
    at: datetime,
    *,
    radius_m: float = 1000.0,
    limit: int = NEAR_LIMIT,
) -> list[tuple[DepartureBoard, float]]:
    """Boards at the stations within `radius_m` of a point, nearest first (`transit_at`).

    One board per station, read at the time a runner leaving the point now would reach it,
    with the walk beside it. Stops come from the stop layer, as a scorer's do; a station's
    other platforms are on its board already, so a station is not listed twice.

    `limit` stations, and past them the nearest of each agency that has none yet: four bus stops
    are no reason to leave out the railway under them. Where nothing leaves any of those, the
    nearest that something does leave as well (ADR 0146).
    """
    from longrun.core.geo.segments import corridor
    from longrun.core.geo.solar import utc_offset_for
    from longrun.core.models.geometry import Route, RoutePoint

    # A two-point "route" a metre long: `corridor` buffers a line, and this is a point.
    here = Route(
        id="transit_at",
        points=[
            RoutePoint(lat=lat, lon=lon, cum_dist_m=0.0),
            RoutePoint(lat=lat + 1e-5, lon=lon, cum_dist_m=1.1),
        ],
    )
    frame = layers.points_in_corridor(corridor(here, buffer_m=radius_m), [], layer="transit_stops")
    found: list[tuple[float, str]] = []
    for _, row in frame.iterrows():
        geometry = row.geometry
        key = row.get("stop_key")
        if geometry is None or geometry.is_empty or not key:
            continue
        distance = haversine_m(lat, lon, geometry.y, geometry.x)
        if distance <= radius_m:
            found.append((distance, str(key)))
    boards: list[tuple[DepartureBoard, float]] = []
    seen: dict[str, int] = {}
    agencies: set[str] = set()
    beyond: list[tuple[float, str]] = []

    def read(distance: float, key: str) -> DepartureBoard:
        arrive = at + timedelta(seconds=distance / WALK_TO_STOP_M_PER_S)
        offset, _how = utc_offset_for(lat, lon, arrive, None)
        board: DepartureBoard = timetable.board(key, arrive, utc_offset_hours=offset)
        return board

    for distance, key in sorted(found):
        agency = key.partition(":")[0]
        if len(boards) >= limit and agency in agencies:
            beyond.append((distance, key))
            continue
        agencies.add(agency)
        board = read(distance, key)
        station = board.station or key
        if station in seen:
            listed, walk = boards[seen[station]]
            silent = list(dict.fromkeys([*listed.not_read, *board.not_read]))
            boards[seen[station]] = (listed.model_copy(update={"not_read": silent}), walk)
            continue
        seen[station] = len(boards)
        boards.append((board, round(distance, 1)))
    if beyond and not any(board.lines for board, _ in boards):
        # All of them in one question, and a board for the one that answers it.
        until = at + timedelta(seconds=radius_m / WALK_TO_STOP_M_PER_S, minutes=HORIZON_MIN)
        offset, _how = utc_offset_for(lat, lon, at, None)
        keys = [key for _, key in beyond]
        times = timetable.leaving(keys, at, until, utc_offset_hours=offset)
        for distance, key in beyond:
            leaves = times.get(key)
            arrive = at + timedelta(seconds=distance / WALK_TO_STOP_M_PER_S)
            if leaves is not None and leaves.served(arrive) and (one := read(distance, key)).lines:
                boards.append((one, round(distance, 1)))
                break
    return boards


class FileTimetable:
    """The `Timetable` a plan reads: the slice beside a fixture's GeoPackages, or none.

    Loaded once, on first use. A missing file is not an error: it is the answer
    `no_timetable` gives for every stop, which is what a corridor frozen before M26 has.
    """

    def __init__(self, root: Path, live: LiveTransit | None = None) -> None:
        self._path = Path(root) / SLICE_FILE
        self._live = live
        self._index: _Index | None = None
        self._loaded = False
        self.loads = Loads(lambda _: of_files([self._path]))

    def _load(self) -> _Index | None:
        if not self._loaded:
            self._loaded = True
            self.loads.reading("transit_timetable")
            if self._path.exists():
                self._index = _Index(read_slice(self._path))
        return self._index

    def has_timetable(self) -> bool:
        return self._load() is not None

    def hold(self, stop_keys: Iterable[str]) -> None:
        """Nothing to do: the slice is one file."""

    def leaving(
        self,
        stop_keys: Iterable[str],
        start: datetime,
        end: datetime,
        *,
        utc_offset_hours: float | None,
    ) -> dict[str, StopTimes]:
        return leaving(self._load(), stop_keys, start, end, utc_offset_hours=utc_offset_hours)

    def stations(self, stop_keys: Iterable[str]) -> dict[str, tuple[str, str]]:
        index = self._load()
        stops = {} if index is None else index.slice.stops
        return {key: (stops[key].station, stops[key].name) for key in stop_keys if key in stops}

    def feeds(self) -> list[SliceFeed]:
        index = self._load()
        return [] if index is None else [index.slice.feeds[k] for k in sorted(index.slice.feeds)]

    def vintage(self) -> str | None:
        feeds = self.feeds()
        return "+".join(feed.vintage for feed in feeds) or None

    def board(
        self, stop_key: str, arrive_at: datetime, *, utc_offset_hours: float | None
    ) -> DepartureBoard:
        return board(
            self._load(), stop_key, arrive_at, utc_offset_hours=utc_offset_hours, live=self._live
        )


__all__ = [
    "CLUSTER_M",
    "FORMAT",
    "HORIZON_MIN",
    "NIGHT_ENDS",
    "PER_LINE",
    "SLICE_FILE",
    "WALK_TO_STOP_M_PER_S",
    "FileTimetable",
    "SliceFeed",
    "SliceService",
    "SliceStop",
    "StopTimes",
    "TimetableSlice",
    "board",
    "boards_near",
    "leaving",
    "read_slice",
    "write_slice",
]
