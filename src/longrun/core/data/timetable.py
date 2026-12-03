"""Departures read from a frozen timetable, at the time a runner reaches the stop (ADR 0065).

**A timetable reaches a plan through its own seam, not through `LayerStore`.** ADR 0043's
first obstacle was that every `LayerStore` method is a corridor query and a departure board
is a lookup by stop and time; widening the protocol would have given `PostGISLayerStore` a
method nothing calls at plan time - a plan always reads files - and every duck-typed test
store a stub to grow. So `Timetable` is a protocol of its own, injected on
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
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field

from longrun.core.geo.gpx import haversine_m
from longrun.core.models.transit import BoardLine, DepartureBoard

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

#: "Tonight" ends here, for the last-departure-tonight line: a train at 00:57 is tonight's.
NIGHT_ENDS = time(4, 0)

#: Walking pace to a stop, metres per second, over the straight-line distance (ADR 0065).
#: Slower than an ordinary walk on purpose: this is the walk at the end of a long run, and a
#: board read for a runner who arrives later than it assumed shows a train they have missed.
#: Here rather than in a scorer so `boards_near` can use it: `core/data` may not import from
#: `core/scorers`.
WALK_TO_STOP_M_PER_S = 1.2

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

    @property
    def vintage(self) -> str:
        return f"gtfs-{self.feed}@{self.version}"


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


def write_slice(timetable: TimetableSlice, path: Path) -> int:
    """Write a slice deterministically, one departure per line, and return the byte count.

    One per line so that re-freezing against a newer feed version reads, in review, as the
    timetable change it is rather than as one rewritten line. Patterns are sorted and the
    departures re-indexed against the sorted order, so the same timetable always writes the
    same bytes.
    """
    order = sorted(set(timetable.patterns))
    position = {pattern: index for index, pattern in enumerate(order)}
    departures = sorted(
        (stop, service, seconds, position[timetable.patterns[pattern]])
        for stop, service, seconds, pattern in timetable.departures
    )
    data = timetable.model_dump(mode="json")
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
    sections.append(_block("departures", [f"  {json.dumps(list(row))}" for row in departures]))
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
        self.by_stop: dict[str, list[tuple[str, int, int]]] = defaultdict(list)
        for stop, service, seconds, pattern in timetable.departures:
            self.by_stop[stop].append((service, seconds, pattern))
        self.exceptions: dict[tuple[str, date], bool] = {
            (service, day): added for service, day, added in timetable.exceptions
        }
        self._active: dict[tuple[str, date], set[str]] = {}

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


def board(
    index: _Index | None,
    stop_key: str,
    arrive_at: datetime,
    *,
    utc_offset_hours: float | None,
) -> DepartureBoard:
    """What leaves `stop_key`'s station after `arrive_at`, or why that could not be read.

    `arrive_at` is local wall-clock time, as every ETA is (ADR 0045), and GTFS times are the
    agency's wall clock. The two are compared only when the agency's clock and the route's
    agree on that date; when they do not, the board refuses rather than converts.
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
        "attribution": feed.attribution,
    }

    def no(code: Any, reason: str) -> DepartureBoard:
        return unread(code, reason, station=stop.name).model_copy(update=terms)

    if feed.uses_frequencies:
        return no(
            "frequency_based",
            f"{feed.vintage} defines trips by headway, which this reader does not expand",
        )
    if feed.untimed_rows:
        return no(
            "untimed_departures",
            f"{feed.vintage} has {feed.untimed_rows} stop times with no time, "
            "which this reader does not interpolate",
        )
    if utc_offset_hours is None:
        return no(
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
        return no(
            "timezone_mismatch",
            f"{feed.vintage} keeps {clock} and the route is UTC{utc_offset_hours:+g}",
        )

    day = arrive_at.date()
    if (feed.calendar_start is not None and day < feed.calendar_start) or (
        feed.calendar_end is not None and day > feed.calendar_end
    ):
        return no(
            "date_outside_calendar",
            f"{feed.vintage}'s calendar runs {feed.calendar_start} to {feed.calendar_end}, "
            f"and {day} is outside it",
        )

    candidates = _candidates(index, feed_name, stop_key, stop, day)
    horizon = arrive_at + timedelta(minutes=HORIZON_MIN)
    tonight = datetime.combine(day + timedelta(days=1), NIGHT_ENDS)
    caveat = None
    if (feed.declared_start is not None and day < feed.declared_start) or (
        feed.declared_end is not None and day > feed.declared_end
    ):
        caveat = (
            f"outside the window {feed.vintage} declares, {feed.declared_start} to "
            f"{feed.declared_end}; read from its calendar"
        )
    after = sorted(t for t, _ in candidates if t > arrive_at)
    answered = DepartureBoard(
        stop_key=stop_key,
        station=stop.name,
        arrive_at=arrive_at,
        checked=True,
        caveat=caveat,
        vintage=feed.vintage,
        licence=feed.licence,
        attribution=feed.attribution,
    )

    if not any(t.date() == day for t, _ in candidates):
        return answered.model_copy(
            update={
                "reason_code": "no_service_on_date",
                "reason": f"nothing runs at {stop.name} on {day:%a %Y-%m-%d}",
                "first_after": after[0] if after else None,
            }
        )

    by_line: dict[int, list[datetime]] = defaultdict(list)
    for when, pattern in candidates:
        by_line[pattern].append(when)
    lines: list[BoardLine] = []
    for pattern, times in by_line.items():
        ordered = sorted(t for t in times if t >= arrive_at)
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
            )
        )
    lines.sort(key=lambda line: (line.next[0], line.route, line.headsign))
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


def _candidates(
    index: _Index, feed: str, stop_key: str, stop: SliceStop, day: date
) -> list[tuple[datetime, int]]:
    """Every departure from the stop's cluster on service days D-1, D and D+1.

    Three service days, because GTFS times run past 24:00: yesterday's 24:57 is this
    morning's 00:57, and an arrival at 23:30 wants tomorrow's first train when tonight's are
    gone.
    """
    cluster = [
        key
        for key, other in index.slice.stops.items()
        if key.startswith(f"{feed}:")
        and (
            other.station == stop.station
            or haversine_m(stop.lat, stop.lon, other.lat, other.lon) <= CLUSTER_M
        )
    ]
    found: list[tuple[datetime, int]] = []
    for offset in (-1, 0, 1):
        service_day = day + timedelta(days=offset)
        running = index.active(feed, service_day)
        if not running:
            continue
        midnight = datetime.combine(service_day, time())
        for key in cluster:
            for service, seconds, pattern in index.by_stop.get(key, ()):
                if service in running:
                    found.append((midnight + timedelta(seconds=seconds), pattern))
    return found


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
    seen: set[str] = set()
    for distance, key in sorted(found):
        arrive = at + timedelta(seconds=distance / WALK_TO_STOP_M_PER_S)
        offset, _how = utc_offset_for(lat, lon, arrive, None)
        board = timetable.board(key, arrive, utc_offset_hours=offset)
        station = board.station or key
        if station in seen:
            continue
        seen.add(station)
        boards.append((board, round(distance, 1)))
        if len(boards) >= limit:
            break
    return boards


class FileTimetable:
    """The `Timetable` a plan reads: the slice beside a fixture's GeoPackages, or none.

    Loaded once, on first use. A missing file is not an error: it is the answer
    `no_timetable` gives for every stop, which is what a corridor frozen before M26 has.
    """

    def __init__(self, root: Path) -> None:
        self._path = Path(root) / SLICE_FILE
        self._index: _Index | None = None
        self._loaded = False

    def _load(self) -> _Index | None:
        if not self._loaded:
            self._loaded = True
            if self._path.exists():
                self._index = _Index(read_slice(self._path))
        return self._index

    def has_timetable(self) -> bool:
        return self._load() is not None

    def feeds(self) -> list[SliceFeed]:
        index = self._load()
        return [] if index is None else [index.slice.feeds[k] for k in sorted(index.slice.feeds)]

    def vintage(self) -> str | None:
        feeds = self.feeds()
        return "+".join(feed.vintage for feed in feeds) or None

    def board(
        self, stop_key: str, arrive_at: datetime, *, utc_offset_hours: float | None
    ) -> DepartureBoard:
        return board(self._load(), stop_key, arrive_at, utc_offset_hours=utc_offset_hours)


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
    "TimetableSlice",
    "board",
    "boards_near",
    "read_slice",
    "write_slice",
]
