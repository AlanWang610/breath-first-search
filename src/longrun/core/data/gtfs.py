"""Transit stops, with the service at each summarised (scope 7.7, 13 step 2).

`bailouts` asks "if this goes wrong at 32 km, can I get out?" and `transit` asks "what
serves the start and the finish, and when". Both are questions about **whether a stop is
useful at a time**, not about the next three departures — so what a region build stores is
a *service summary* per stop, not a timetable.

That is a real decision and not a shortcut, for two reasons.

**A scorer reaches a layer through `LayerStore`, and every method on it is spatial.** The
four corridor queries are what the whole seam is; a timetable lookup is not one of them, so
a `departures` table would sit in the database unreachable by anything a scorer can call.
Precomputing the summary onto the stop makes "which stops can get me out of here at 17:30
on a Saturday" a corridor query like every other scorer's.

**Precomputation is what a region build is for.** Scope 13 loads national sources once and
slices them per region; collapsing 50,000 BART stop times into 50 stop summaries at build
time is exactly that, and it moves the cost off the ~3-minute plan budget (§6.4).

**The departure board has its own path now (M26, ADR 0065)**, and it is the one M16 said it
should be: not a table smuggled onto a stop for nothing to read, but the timetable by
service (`load_timetable`, below), a slice of it frozen beside a corridor's fixtures, and a
`Timetable` seam a scorer is handed. It reads the *schedule*, not GTFS-RT: a plan is made
for a date ahead, and a live feed describes the next hour. RT stays unbuilt for the reasons
[ADR 0043](../../../../docs/decisions/0043-gtfs-rt-departure-boards-are-not-built.md)
gives.

**Feeds are named by the caller, not discovered.** §13 step 2 says "all intersecting GTFS
feeds", and discovery needs a registry (the Mobility Database, transit.land) with its own
key and its own licence. `load_gtfs` takes the feeds a region declares, the same way
`load_tiger` takes the states it crosses.

**`calendar_dates.txt` is read, and until M16 it was not — which was a silent correctness
bug, not a missing feature.** GTFS lets a feed define service in either of two files, and
`calendar.txt` is the *optional* one: a feed may carry no `calendar.txt` at all and
enumerate every service day in `calendar_dates.txt` instead. Those feeds exist in the wild
and small agencies publish them routinely. Against such a feed the old code built an empty
`services` map, so every `observe()` was handed an empty day-type set, every stop's `span`
stayed empty, `served` was False for all of them, and `summarise_feed` returned **zero
rows**. The feed then vanished: `transit` and `bailouts` reported *"no stop within reach"*
for a station with a train every twenty minutes, which is the one thing `in_service`'s
tri-state exists to prevent — and it happened a layer below it, where the tri-state cannot
see, because a dropped stop is not an unknown stop.

**A service speaks for a day type by the days it runs, whichever file says so** (ADR 0113). Its
days are its `calendar.txt` pattern from the row's first date to its last, less the dates
`calendar_dates.txt` takes away, and the dates it adds. A service that runs on fewer than
`ORDINARY_SHARE` of the feed's weekdays is not what a weekday is like, and is left out of the
weekday summary unless nothing else runs on one; the same for Saturdays and Sundays. So one
added Saturday for a street fair does not give a weekday line Saturday departures, one cancelled
Tuesday does not take its weekdays away, and a row whose start and end are both New Year's Eve
is a holiday and not every Thursday. That last one was read as a pattern until ADR 0113, and
91 of VTA's stops were served at 00:20 on any weekday by a service that ran once.

**The summary is what an ordinary day is like, and a plan has a date.** Where a timetable is at
hand, what a scorer says of a stop is read from it for that date (`timetable.leaving`), and the
summary is not asked. It speaks where there is none: a corridor frozen without one, or a stop the
frozen slice left out.

**Since M26.15 a departure is one a passenger can board**: drop-off-only stop times and a
trip's last stop are not counted, as the board (M26.5) never counted them. What the summary
still over-claims is a pair of *alternating* services - BART's two Saturday services run on
alternate weeks, both say `saturday=1`, and Embarcadero's Saturday count is their sum. Fixing
that means summarising a representative resolved date per day type, and that rule disagrees
with the one above about added dates; ADR 0065 records it as a follow-up rather than this
module choosing between them silently. A departure board resolves the date and is exact.

**Since M26.2 each feed says what it is.** `gtfs.feeds` holds one row per feed: its version,
the window its publisher declares, the window its own calendar actually covers, its clock and
where it came from. The two windows are recorded separately because they disagree in the
wild - BART's version 72 declares 2026-01-12 to 2026-08-30 in `feed_info.txt` and runs
calendar rows to 2027-01-10 - and the vintage on `meta.layer_vintage` is per feed, as
`gtfs-<feed>@<version>`, rather than one `gtfs` row that a second feed overwrote.
"""

from __future__ import annotations

import csv
import hashlib
import io
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from pydantic import BaseModel, ConfigDict

from longrun.core.data.ddl import ensure, fetched_at
from longrun.core.data.national import NationalSource

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Collection, Iterator, Mapping

    from geopandas import GeoDataFrame

    from longrun.core.data.timetable import SliceFeed, TimetableSlice

#: Where the summary lands, and the layer name a scorer asks for.
GTFS_STOPS = NationalSource(
    layer="transit_stops",
    schema="gtfs",
    table="stops",
    key="stop_key",
    geometry="Point",
    columns={
        "feed": "text",
        "stop_id": "text",
        "name": "text",
        "routes": "text",
        "modes": "text",
        # Departures per day type. Zero and NULL are different answers: zero means the
        # timetable was read and this stop has no Sunday service, NULL means neither
        # `calendar.txt` nor `calendar_dates.txt` gave this service a day to run on.
        "weekday_departures": "integer",
        "saturday_departures": "integer",
        "sunday_departures": "integer",
        # Service span in seconds after midnight, **per day type**. One combined span
        # would over-claim: a stop running 05:00-24:00 on weekdays and 08:00-22:00 on
        # Sunday would report Sunday 06:00 as served. GTFS times run past 24:00:00 for
        # trips after midnight and that is kept, not wrapped - a stop whose last departure
        # is 25:10 is served at 01:10, and wrapping would make it the *first* of the day.
        "weekday_first_s": "integer",
        "weekday_last_s": "integer",
        "saturday_first_s": "integer",
        "saturday_last_s": "integer",
        "sunday_first_s": "integer",
        "sunday_last_s": "integer",
    },
    source="gtfs",
    licence="per agency",
    url_template="{url}",
    vintage="gtfs",
)

#: `route_type` values, as GTFS enumerates them. Carried as words because the plan sheet
#: reads "BART is heavy rail" better than it reads "route_type 1".
ROUTE_MODES: dict[str, str] = {
    "0": "tram",
    "1": "subway",
    "2": "rail",
    "3": "bus",
    "4": "ferry",
    "5": "cable_tram",
    "6": "aerial",
    "7": "funicular",
    "11": "trolleybus",
    "12": "monorail",
}

#: `location_type` values that are a place a passenger boards. 1 is a station (its child
#: platforms carry the times), 2-4 are entrances, nodes and boarding areas.
BOARDABLE_LOCATION_TYPES = frozenset({"", "0"})

#: GTFS calendar columns in weekday order, so `days[weekday()]` indexes them directly.
CALENDAR_DAYS: tuple[str, ...] = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


@dataclass
class StopSummary:
    """One stop, with what serves it collapsed to the questions a scorer asks.

    A stop with rows in `stop_times.txt` and no service calendar anywhere - neither a
    `calendar.txt` row that ever runs nor an added date - has an unreadable service pattern,
    not an empty one. It is dropped (`served`), so `bailouts` reports the *stop* as absent
    rather than as never served. One that only a holiday's service calls at is kept: no
    ordinary day has a departure there, and the timetable of that date does.
    """

    stop_id: str
    name: str
    lat: float
    lon: float
    routes: set[str] = field(default_factory=set)
    modes: set[str] = field(default_factory=set)
    #: Departure counts keyed by day type: "weekday", "saturday", "sunday".
    departures: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    #: First and last departure per day type, for the same reason the counts are per type.
    span: dict[str, tuple[int, int]] = field(default_factory=dict)
    #: Whether anything leaves here on any date at all, an ordinary one or not.
    served: bool = False

    def observe(self, seconds: int, day_types: set[str], *, runs: bool = True) -> None:
        self.served = self.served or runs
        for day_type in day_types:
            self.departures[day_type] += 1
            first, last = self.span.get(day_type, (seconds, seconds))
            self.span[day_type] = (min(first, seconds), max(last, seconds))


def parse_time(value: str) -> int | None:
    """GTFS `HH:MM:SS` to seconds after midnight, hours past 24 kept as they are.

    A trip departing at 25:10:00 is the 01:10 service *of the previous service day*, and
    collapsing it to 3,600 s would make it look like the first departure of the morning.
    """
    parts = value.strip().split(":")
    if len(parts) != 3:
        return None
    try:
        hours, minutes, seconds = (int(p) for p in parts)
    except ValueError:
        return None
    return hours * 3600 + minutes * 60 + seconds


def parse_service_date(value: str) -> date | None:
    """A GTFS `YYYYMMDD` service date, or None when it is not one.

    None rather than an exception: one malformed row in `calendar_dates.txt` must not take
    a whole feed's service calendar down with it, which is the same rule `parse_time` and
    the stop reader already follow.
    """
    text = value.strip()
    if len(text) != 8 or not text.isdigit():
        return None
    try:
        return date(int(text[:4]), int(text[4:6]), int(text[6:]))
    except ValueError:
        return None


def day_types_for(day: date) -> set[str]:
    """Which day type a calendar date falls on.

    Weekday is any of Monday to Friday: a commuter service that runs Monday to Thursday is
    still weekday service, and a runner asking whether they can get home on a Tuesday is not
    helped by an all-five test.

    Derived from `CALENDAR_DAYS` rather than from a second weekday tuple. `transit.py`
    carries its own `DAY_TYPES` for the read side and may not be imported from here — a
    data module reaching into `core/scorers` is the arrow `test_layering.py` forbids — so
    the constant stays single-sourced on this side at least.
    """
    return _type_of(day.weekday())


def _type_of(weekday: int) -> set[str]:
    named = CALENDAR_DAYS[weekday]
    return {named if named in ("saturday", "sunday") else "weekday"}


def added_service_days(rows: Any) -> dict[str, set[date]]:
    """Dates each service is **added** on, from `calendar_dates.txt`: how far a feed reaches."""
    added: dict[str, set[date]] = {}
    for row in rows:
        if (row.get("exception_type") or "").strip() != "1":
            continue
        when = parse_service_date(row.get("date") or "")
        if when is None:
            continue
        added.setdefault(row.get("service_id") or "", set()).add(when)
    return added


#: The least share of a feed's weekdays, Saturdays or Sundays a service has to run on to say what
#: an ordinary one is like. The holidays in the loaded feeds are on 1 to 5 in a hundred, and an
#: agency that writes a service for each day of the week is on 20.
ORDINARY_SHARE = 0.1

#: The most days of a calendar that are counted. A row may run to 2099 for want of a last day.
YEAR = 366

#: A service as `calendar.txt` writes it: seven 0/1 characters, its first day and its last.
Pattern = tuple[str, date | None, date | None]


def service_day_types(
    services: dict[str, Pattern], exceptions: dict[tuple[str, date], bool]
) -> dict[str, set[str]]:
    """The day types each service speaks for, by the days it runs. One that never runs is absent.

    **A row that names no day is no pattern.** C-TRAN writes seven zeros for every service and
    runs all of them by `calendar_dates.txt`; read as a description, that row said none of them
    ever ran, and the feed loaded 182,040 departures and not one stop. Its dates are its days.

    **A date or two is not a day type**, whichever file names them. New Year's Eve has a service
    of its own: C-TRAN's, added by date, made 205 stops served at 01:30 on any weekday, and VTA's
    is a `calendar.txt` row that starts and ends on it. So a service speaks for a day type when it
    is on `ORDINARY_SHARE` of such days between the feed's first and last, or when no service of
    the feed speaks for that type otherwise.

    A row with no dates at all is taken at its word: there is nothing to count.
    """
    stated = [day for _, first, last in services.values() for day in (first, last) if day]
    span = [*stated, *(day for (_, day), added in exceptions.items() if added)]
    days = _days_by_type(span)
    runs: dict[str, Counter[str]] = {}
    merged: dict[str, set[str]] = {}
    for service, (pattern, first, last) in services.items():
        named = {k for n, runs_on in enumerate(pattern) if runs_on == "1" for k in _type_of(n)}
        if not named:
            continue
        if first is None or last is None:
            merged[service] = named
            continue
        counted = min((last - first).days + 1, YEAR)
        dates = (first + timedelta(days=n) for n in range(counted))
        runs[service] = Counter(
            kind
            for day in dates
            if pattern[day.weekday()] == "1" and exceptions.get((service, day), True)
            for kind in day_types_for(day)
        )
    for (service, day), added in exceptions.items():
        pattern, first, last = services.get(service, ("0" * 7, None, None))
        listed = pattern[day.weekday()] == "1" and first and last and first <= day <= last
        if added and not listed and service not in merged:
            runs.setdefault(service, Counter()).update(day_types_for(day))
    rarely: list[tuple[str, str]] = []
    for service, counts in runs.items():
        if not counts.total():
            continue
        kinds = merged.setdefault(service, set())
        for kind, count in counts.items():
            if count >= ORDINARY_SHARE * days[kind]:
                kinds.add(kind)
            else:
                rarely.append((service, kind))
    spoken_for = set().union(*merged.values())
    for service, kind in rarely:
        if kind not in spoken_for:
            merged[service].add(kind)
    return merged


def _days_by_type(within: list[date]) -> Counter[str]:
    """How many weekdays, Saturdays and Sundays there are from the first of these to the last,
    of a `YEAR` at most."""
    if not within:
        return Counter()
    first = min(within)
    length = min((max(within) - first).days + 1, YEAR)
    return Counter(k for n in range(length) for k in day_types_for(first + timedelta(days=n)))


class FeedNotAZip(ValueError):
    """A file named as a GTFS feed that is not a zip archive at all (M26.1).

    `data/gtfs/caltrain.zip` was 628 KB of HTML: the agency's developer page, saved under the
    name the feed should have had. `zipfile` refuses it with "File is not a zip file", which
    names the symptom and not the cause, and a region build that met it would have stopped
    with every other feed unloaded behind it.
    """


#: How many leading bytes a refusal quotes. Enough to show `<!DOCTYPE html>`, which is what
#: a download that landed on a web page instead of a file almost always starts with.
SNIFF_BYTES = 40


def check_feed(path: Path) -> None:
    """Refuse a feed that is not a zip, and say what it is instead.

    Checked before anything is read rather than left to `zipfile` to discover, because the
    useful sentence is "this is an HTML page" - which is the usual way a hand download of a
    GTFS feed goes wrong - and only the first bytes can say it.
    """
    if zipfile.is_zipfile(path):
        return
    with open(path, "rb") as handle:
        head = handle.read(SNIFF_BYTES)
    lowered = head.lstrip().lower()
    what = (
        "an HTML page" if lowered.startswith((b"<!doctype html", b"<html")) else "not a zip archive"
    )
    shown = head.decode("utf-8", errors="replace").strip()
    raise FeedNotAZip(f"{path.name} is {what}, not a GTFS zip (it starts {shown!r})")


def usable_feeds(feeds: dict[str, Path]) -> tuple[dict[str, Path], list[str]]:
    """The feeds a build can load, and a sentence for each it cannot.

    A missing file is skipped without a sentence, as it always was: a spec may name a feed
    nobody has downloaded on this machine. A file that is present and is not a zip is a
    different fact - somebody downloaded *something* - so it is named, and the other feeds
    load anyway rather than waiting behind it.
    """
    usable: dict[str, Path] = {}
    refused: list[str] = []
    for name, path in feeds.items():
        if not path.exists():
            continue
        try:
            check_feed(path)
        except FeedNotAZip as exc:
            refused.append(f"gtfs {name}: {exc}")
            continue
        usable[name] = path
    return usable, refused


def _read_csv(archive: zipfile.ZipFile, member: str) -> Any:
    """Stream one GTFS table. A missing optional member is an empty table, not an error."""
    try:
        raw = archive.read(member)
    except KeyError:
        return iter(())
    # utf-8-sig: GTFS files in the wild routinely carry a byte-order mark, and without this
    # the first column's name comes back as "﻿stop_id" and every lookup of it misses.
    return csv.DictReader(io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8-sig", newline=""))


def summarise_feed(path: Path, feed: str) -> list[StopSummary]:
    """Collapse one GTFS zip into one row per boardable stop.

    Streams `stop_times.txt`, which is the only member large enough to matter — 50,000 rows
    for BART, and two orders of magnitude more for a large bus operator.
    """
    check_feed(path)
    with zipfile.ZipFile(path) as archive:
        stops: dict[str, StopSummary] = {}
        for row in _read_csv(archive, "stops.txt"):
            if (row.get("location_type") or "") not in BOARDABLE_LOCATION_TYPES:
                continue
            try:
                lat, lon = float(row["stop_lat"]), float(row["stop_lon"])
            except (KeyError, TypeError, ValueError):
                continue
            stop_id = row.get("stop_id") or ""
            stops[stop_id] = StopSummary(
                stop_id=stop_id, name=row.get("stop_name") or stop_id, lat=lat, lon=lon
            )

        routes: dict[str, tuple[str, str]] = {}
        for row in _read_csv(archive, "routes.txt"):
            label = (row.get("route_short_name") or row.get("route_long_name") or "").strip()
            mode = ROUTE_MODES.get((row.get("route_type") or "").strip(), "other")
            routes[row.get("route_id") or ""] = (label, mode)

        # Both files, because either may be absent and `calendar.txt` is the optional one.
        # `_read_csv` already treats a missing member as an empty table, so a feed with
        # only one of them reads as it should rather than raising.
        services = service_day_types(*read_calendar(archive))

        trips: dict[str, tuple[str, str]] = {}
        for row in _read_csv(archive, "trips.txt"):
            trips[row.get("trip_id") or ""] = (
                row.get("route_id") or "",
                row.get("service_id") or "",
            )

        headways = read_headways(archive)
        for row, shifts in _boardable(_stream_csv(archive, "stop_times.txt"), headways):
            stop = stops.get(row.get("stop_id") or "")
            if stop is None:
                continue
            seconds = parse_time(row.get("departure_time") or row.get("arrival_time") or "")
            if seconds is None:
                continue
            route_id, service_id = trips.get(row.get("trip_id") or "", ("", ""))
            label, mode = routes.get(route_id, ("", "other"))
            if label:
                stop.routes.add(label)
            stop.modes.add(mode)
            for shift in shifts:
                stop.observe(
                    seconds + shift, services.get(service_id, set()), runs=service_id in services
                )

    return [s for s in stops.values() if s.served]


@dataclass(frozen=True)
class Headways:
    """A trip `frequencies.txt` repeats instead of timetabling (ADR 0079)."""

    #: (start, end, headway), seconds after the service day's midnight; the end is exclusive.
    windows: tuple[tuple[int, int, int], ...]
    #: `exact_times=1`: a schedule written compactly. Otherwise the vehicles keep a headway
    #: and no clock, and the expanded times are approximate.
    exact: bool

    def shifts(self, first_departure: int) -> list[int]:
        """How far each run of the trip is from the one `stop_times.txt` writes out."""
        return [
            at - first_departure
            for start, end, headway in self.windows
            for at in range(start, end, headway)
        ]

    def label(self) -> str:
        """What a board says after the headsign: nothing for exact times."""
        if self.exact:
            return ""
        minutes = sorted({max(1, round(headway / 60)) for _, _, headway in self.windows})
        span = f"{minutes[0]}" if len(minutes) == 1 else f"{minutes[0]}-{minutes[-1]}"
        return f" (about every {span} min)"


def read_headways(archive: zipfile.ZipFile) -> dict[str, Headways]:
    """`frequencies.txt` by trip. A row that does not parse is left out of its trip."""
    windows: dict[str, list[tuple[int, int, int]]] = defaultdict(list)
    exact: dict[str, bool] = {}
    for row in _read_csv(archive, "frequencies.txt"):
        parsed = _window(row)
        if parsed is not None:
            trip = row.get("trip_id") or ""
            windows[trip].append(parsed)
            exact[trip] = (row.get("exact_times") or "").strip() == "1"
    return {trip: Headways(tuple(sorted(rows)), exact[trip]) for trip, rows in windows.items()}


def _window(row: dict[str, str]) -> tuple[int, int, int] | None:
    start, end = parse_time(row.get("start_time") or ""), parse_time(row.get("end_time") or "")
    headway = _sequence(row.get("headway_secs"))
    # Under half a minute is not a service, and would expand a day into thousands of rows.
    return None if start is None or end is None or headway < 30 else (start, end, headway)


def _shifts(rows: list[dict[str, str]], headways: Headways | None) -> list[int]:
    """How often a trip runs, as offsets from its written times: once, unless by headway."""
    if headways is None:
        return [0]
    first = parse_time(rows[0].get("departure_time") or rows[0].get("arrival_time") or "")
    return [] if first is None else headways.shifts(first)


def _boardable(
    rows: Any, headways: dict[str, Headways]
) -> Iterator[tuple[dict[str, str], list[int]]]:
    """Stop times a passenger can board at: not `pickup_type=1`, not a trip's last stop (M26.15).

    The summary counted both, so it over-claimed "a departure here": MBTA has 154,446
    drop-off-only rows, and every trip's last stop is where everyone gets off. The board
    excluded them from the start (M26.5), and a summary that disagreed with the board about
    what a departure is would be two answers to one question. A trip's rows are buffered
    while contiguous to find its last stop, as `departures` does.
    """
    buffered: list[dict[str, str]] = []
    current: str | None = None
    for row in rows:
        trip = row.get("trip_id") or ""
        if trip != current and buffered:
            yield from _boardable_trip(buffered, headways)
            buffered = []
        current = trip
        buffered.append(row)
    if buffered:
        yield from _boardable_trip(buffered, headways)


def _boardable_trip(
    rows: list[dict[str, str]], headways: dict[str, Headways]
) -> Iterator[tuple[dict[str, str], list[int]]]:
    ordered = sorted(rows, key=lambda r: _sequence(r.get("stop_sequence")))
    shifts = _shifts(ordered, headways.get(ordered[0].get("trip_id") or ""))
    for row in ordered[:-1]:
        if (row.get("pickup_type") or "").strip() != "1":
            yield row, shifts


def summaries_to_frame(summaries: list[StopSummary], feed: str) -> GeoDataFrame:
    """Stop summaries as the frame `load_frame` writes."""
    import geopandas as gpd
    from shapely.geometry import Point

    records = [
        {
            "stop_key": f"{feed}:{s.stop_id}",
            "feed": feed,
            "stop_id": s.stop_id,
            "name": s.name,
            "routes": ",".join(sorted(s.routes)) or None,
            "modes": ",".join(sorted(s.modes)) or None,
            "weekday_departures": s.departures.get("weekday", 0),
            "saturday_departures": s.departures.get("saturday", 0),
            "sunday_departures": s.departures.get("sunday", 0),
            **{
                f"{day}_{edge}_s": value
                for day in ("weekday", "saturday", "sunday")
                for edge, value in zip(
                    ("first", "last"), s.span.get(day, (None, None)), strict=True
                )
            },
        }
        for s in summaries
    ]
    if not records:
        columns = ["stop_key", *GTFS_STOPS.columns]
        return gpd.GeoDataFrame({c: [] for c in columns}, geometry=[], crs="EPSG:4326")
    return gpd.GeoDataFrame(
        records, geometry=[Point(s.lon, s.lat) for s in summaries], crs="EPSG:4326"
    )


# --- what a feed is (M26.2) ---------------------------------------------------------


class FeedSource(BaseModel):
    """Where a feed came from and on what terms, as a region spec declares it.

    A spec may still name a bare path (`bart: ../../data/gtfs/bart.zip`); `RegionSpec.load`
    reads that as a `FeedSource` with nothing else known. The terms are declared rather than
    read because GTFS has nowhere to carry them: neither `feed_info.txt` nor any other member
    the standard names has a licence field, so ADR 0038's "a feed declares its own licence"
    cannot be applied to the payload and has to be recorded beside it (ADR 0066).
    """

    model_config = ConfigDict(extra="forbid")

    path: Path
    #: Where the zip was downloaded from, credential-free.
    url: str | None = None
    #: The Mobility Database's own copy, read when the agency's address does not answer. It
    #: can be older; the feed's calendar is what says whether it still covers a date.
    mirror_url: str | None = None
    #: The terms the agency publishes its feed under, by name; or that it publishes none, with
    #: the day and the places they were looked for (ADR 0135). A sheet prints it as it is.
    licence: str | None = None
    licence_url: str | None = None
    #: On what basis a slice of this feed may be committed to the repository, or `None` when
    #: nobody has granted one. ADR 0066: a grant the repository owner made by name.
    redistribution: str | None = None
    #: The credit the licence requires, in the words a plan sheet prints. MassDOT's terms
    #: oblige a licensee to "clearly acknowledge MassDOT as the provider of the Data".
    attribution: str | None = None
    #: Where the agency publishes GTFS-realtime trip updates and service alerts, credential-
    #: free (ADR 0079). A feed that needs a key is not named here: the region spec is
    #: committed, and a plan prints where it asked.
    realtime_trips: str | None = None
    realtime_alerts: str | None = None


@dataclass(frozen=True)
class FeedRecord:
    """One feed as its own files describe it, plus what the spec declared about it."""

    feed: str
    #: `feed_info.feed_version`, else the first twelve hex digits of the zip's sha256, so a
    #: feed that publishes no version still has a vintage that changes when it does.
    version: str
    publisher: str | None
    #: The window `feed_info.txt` declares. Optional in GTFS, and observed to lag the feed's
    #: own calendar by months; the coverage report says so when it does.
    declared_start: date | None
    declared_end: date | None
    #: The window the feed's calendar rows actually cover: `calendar.txt` start and end dates
    #: widened by any added date in `calendar_dates.txt`. This is the one that decides
    #: whether a departure can be read for a date (ADR 0065).
    calendar_start: date | None
    calendar_end: date | None
    #: `agency_timezone`, when every agency in the feed agrees on one; `"mixed"` when they
    #: do not; `None` when the feed states none.
    timezone: str | None
    #: Whether `frequencies.txt` holds a row this could not expand into departures, so the
    #: timetable is missing some. Before ADR 0079 nothing was expanded and any row set it.
    uses_frequencies: bool
    sha256: str
    source_url: str | None = None
    licence: str | None = None
    licence_url: str | None = None
    redistribution: str | None = None
    attribution: str | None = None
    realtime_trips: str | None = None
    realtime_alerts: str | None = None
    #: Boardable stop times with neither a departure nor an arrival time, which GTFS allows
    #: for interpolated stops and which a timetable read here does not interpolate. Counted
    #: when the departures are loaded (M26.5); `None` before that.
    untimed_rows: int | None = None
    #: The day by which most of its routes have run for the last time. The calendar above is the
    #: longest route's, and one with dates into January held it open over a feed whose others
    #: ended with the year (ADR 0122). `None` for a feed loaded before this was read.
    routes_end: date | None = None

    @property
    def vintage(self) -> str:
        """What `meta.layer_vintage` and every coverage entry carry for this feed."""
        return f"gtfs-{self.feed}@{self.version}"

    def warnings(self, today: date) -> list[str]:
        """What a region build's coverage report should say about this feed's windows.

        What a plan made from the feed would otherwise discover only as a timetable that does
        not answer: a calendar that has not begun, one that runs out within
        `EXPIRY_WARNING_DAYS`, and a declared window that ends before the calendar does (whose
        word to trust is ADR 0065's question, and the calendar wins).
        """
        found: list[str] = []
        if (
            (away := self.not_running(today))
            and self.calendar_start
            and today < self.calendar_start
        ):
            found.append(f"{away}; a plan before that has no times from it")
        if (
            self.declared_end is not None
            and self.calendar_end is not None
            and self.declared_end < self.calendar_end
        ):
            found.append(
                f"its declared window ends {self.declared_end}, before its own calendar "
                f"does ({self.calendar_end}); departures are read from the calendar"
            )
        if self.calendar_end is not None and self.calendar_end < today + timedelta(
            days=EXPIRY_WARNING_DAYS
        ):
            verb = "ended" if self.calendar_end < today else "ends"
            found.append(f"its calendar {verb} {self.calendar_end}; download a newer feed")
        if (ending := self.routes_ending(today)) is not None:
            found.append(f"{ending}; a plan after that has no times from them")
        return found

    def routes_ending(self, today: date) -> str | None:
        """That most of its routes end soon, or have, while its calendar goes on."""
        ends = self.routes_end
        if ends is None or self.calendar_end is None:
            return None
        if self.calendar_end - ends < timedelta(days=7):
            return None  # The Friday before the calendar's Sunday, which the calendar says.
        if self.calendar_end < today or ends >= today + timedelta(days=EXPIRY_WARNING_DAYS):
            return None
        return f"most of its routes {'ended' if ends < today else 'end'} {ends}"

    def not_running(self, today: date) -> str | None:
        """That today is outside the feed's own calendar, however new its file is.

        An agency publishes the next timetable before this one ends, and a feed downloaded then
        is current by its age and says nothing of today.
        """
        if self.calendar_start is not None and today < self.calendar_start:
            return f"its calendar begins {self.calendar_start}"
        if self.calendar_end is not None and today > self.calendar_end:
            return f"its calendar ended {self.calendar_end}"
        return None


#: How close to the end of a feed's calendar the coverage report starts warning. A month is
#: about how often agencies republish, so a feed inside it is one republication behind.
EXPIRY_WARNING_DAYS = 30


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def describe_feed(path: Path, feed: str, source: FeedSource | None = None) -> FeedRecord:
    """Read what a feed says about itself, without streaming `stop_times.txt`.

    Everything here comes from the small members - `feed_info`, `agency`, `calendar`,
    `calendar_dates`, `frequencies` - so describing MBTA costs a hash of 30 MB and not a pass
    over four million stop times.
    """
    check_feed(path)
    sha = _sha256(path)
    with zipfile.ZipFile(path) as archive:
        info: dict[str, str] = next(iter(_read_csv(archive, "feed_info.txt")), {})
        zones = {
            (row.get("agency_timezone") or "").strip()
            for row in _read_csv(archive, "agency.txt")
            if (row.get("agency_timezone") or "").strip()
        }
        bounds: list[date] = []
        for row in _read_csv(archive, "calendar.txt"):
            for column in ("start_date", "end_date"):
                parsed = parse_service_date(row.get(column) or "")
                if parsed is not None:
                    bounds.append(parsed)
        for day_set in added_service_days(_read_csv(archive, "calendar_dates.txt")).values():
            bounds.extend(day_set)
        uses_frequencies = any(
            _window(row) is None for row in _read_csv(archive, "frequencies.txt")
        )
        routes_end = _routes_end(archive)

    version = (info.get("feed_version") or "").strip() or sha[:12]
    return FeedRecord(
        feed=feed,
        version=version,
        publisher=(info.get("feed_publisher_name") or "").strip() or None,
        declared_start=parse_service_date(info.get("feed_start_date") or ""),
        declared_end=parse_service_date(info.get("feed_end_date") or ""),
        calendar_start=min(bounds) if bounds else None,
        calendar_end=max(bounds) if bounds else None,
        timezone=None if not zones else zones.pop() if len(zones) == 1 else "mixed",
        uses_frequencies=uses_frequencies,
        sha256=sha,
        source_url=None if source is None else source.url,
        licence=None if source is None else source.licence,
        licence_url=None if source is None else source.licence_url,
        redistribution=None if source is None else source.redistribution,
        attribution=None if source is None else source.attribution,
        realtime_trips=None if source is None else source.realtime_trips,
        realtime_alerts=None if source is None else source.realtime_alerts,
        routes_end=routes_end,
    )


def _routes_end(archive: zipfile.ZipFile) -> date | None:
    """The first day by which more than half of the routes with a trip have had their last."""
    services, exceptions = read_calendar(archive)
    last = {s: end for s, (days, _start, end) in services.items() if end and "1" in days}
    for (service, day), added in exceptions.items():
        if added:
            last[service] = max(last.get(service, day), day)
    routes: dict[str, date] = {}
    for row in _read_csv(archive, "trips.txt"):
        route, end = row.get("route_id") or "", last.get(row.get("service_id") or "")
        if end is not None:
            routes[route] = max(routes.get(route, end), end)
    return sorted(routes.values())[len(routes) // 2] if routes else None


#: `gtfs.feeds`: one row per feed, written beside its stops. Not a `NationalSource` because it
#: has no geometry, and `load_frame` is a writer for layers a corridor query can reach.
FEEDS_COLUMNS: dict[str, str] = {
    "region": "text",
    "version": "text NOT NULL",
    "publisher": "text",
    "declared_start": "date",
    "declared_end": "date",
    "calendar_start": "date",
    "calendar_end": "date",
    "timezone": "text",
    "uses_frequencies": "boolean NOT NULL DEFAULT false",
    "sha256": "text NOT NULL",
    "source_url": "text",
    "licence": "text",
    "licence_url": "text",
    "redistribution": "text",
    "attribution": "text",
    "untimed_rows": "integer",
    "realtime_trips": "text",
    "realtime_alerts": "text",
    "routes_end": "date",
}


def record_feed(connection: Any, region: str, record: FeedRecord, *, schema: str = "gtfs") -> None:
    """Upsert one feed's row into `<schema>.feeds`. The caller commits."""
    columns = ", ".join(f"{name} {sql}" for name, sql in FEEDS_COLUMNS.items())
    names = ["feed", *FEEDS_COLUMNS]
    values = [record.feed, region, *(getattr(record, name) for name in names[2:])]
    updates = ", ".join(f"{name} = EXCLUDED.{name}" for name in FEEDS_COLUMNS)
    with connection.cursor() as cursor:
        cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        cursor.execute(
            f"CREATE TABLE IF NOT EXISTS {schema}.feeds (feed text PRIMARY KEY, {columns}, "
            "loaded_at timestamptz NOT NULL DEFAULT now())"
        )
        for name, sql in FEEDS_COLUMNS.items():
            # Bare type for the ALTER: a NOT NULL added to an existing table with rows fails.
            ensure(
                cursor,
                f"ALTER TABLE {schema}.feeds ADD COLUMN IF NOT EXISTS {name} {sql.split()[0]}",
            )
        cursor.execute(
            f"INSERT INTO {schema}.feeds ({', '.join(names)}) "
            f"VALUES ({', '.join(['%s'] * len(names))}) "
            f"ON CONFLICT (feed) DO UPDATE SET {updates}, loaded_at = now()",
            values,
        )


#: What a region spec says of a feed that no reading of the zip could.
_TERMS = ("licence", "licence_url", "redistribution", "attribution")
_LIVE = ("realtime_trips", "realtime_alerts")


def record_feed_terms(
    connection: Any, region: str, sources: Mapping[str, FeedSource], *, schema: str = "gtfs"
) -> tuple[list[str], list[str]]:
    """Write a spec's terms and live addresses over a loaded region's, and nothing else of the
    feed. The caller commits. Returns the feeds that changed, and the ones this region has not
    loaded.
    """
    changed, absent = [], []
    said = (*_TERMS, *_LIVE)
    names = ", ".join(said)
    marks = ", ".join(["%s"] * len(said))
    with connection.cursor() as cursor:
        for name in _LIVE if sources else ():
            # A region loaded before ADR 0079 has no column for them.
            ensure(cursor, f"ALTER TABLE {schema}.feeds ADD COLUMN IF NOT EXISTS {name} text")
        for feed, source in sorted(sources.items()):
            terms = [getattr(source, name) for name in said]
            cursor.execute(
                f"SELECT {names} FROM {schema}.feeds WHERE feed = %s AND region = %s",
                (feed, region),
            )
            had = cursor.fetchone()
            if had is None:
                absent.append(feed)
            elif list(had) != terms:
                cursor.execute(
                    f"UPDATE {schema}.feeds SET ({names}) = ({marks}) "
                    "WHERE feed = %s AND region = %s",
                    (*terms, feed, region),
                )
                changed.append(feed)
    return changed, absent


def read_feed_records(connection: Any, region: str, *, schema: str = "gtfs") -> list[FeedRecord]:
    """The feeds a region loaded, as `record_feed` wrote them. Empty when none ever was."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass(%s) IS NOT NULL", (f"{schema}.feeds",))
        exists = cursor.fetchone()
        if not (exists and exists[0]):
            return []
        names = ["feed", *(name for name in FEEDS_COLUMNS if name != "region")]
        names = [n for n in names if n == "feed" or _has_column(cursor, schema, "feeds", n)]
        cursor.execute(
            f"SELECT {', '.join(names)} FROM {schema}.feeds WHERE region = %s ORDER BY feed",
            (region,),
        )
        rows = cursor.fetchall()
    return [FeedRecord(**dict(zip(names, row, strict=True))) for row in rows]


def feed_gaps(connection: Any, region: str, *, schema: str = "gtfs") -> list[str]:
    """Feeds that loaded half of what a plan reads, each in a sentence.

    `<schema>.stops` is what a plan finds a stop in and `<schema>.departures` is what it reads
    a time from, and they are written from different readings of the calendar. A feed with one and
    not the other says "no stop near here", or shows a stop nothing leaves from, and every date
    on it is current.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT to_regclass(%s), to_regclass(%s), to_regclass(%s), to_regclass(%s)",
            tuple(f"{schema}.{table}" for table in ("feeds", "stops", "stations", "departures")),
        )
        if not all(cursor.fetchone() or [None]):
            return []
        # Departures are looked for by stop, which is what they are indexed on.
        cursor.execute(
            f"SELECT f.feed, EXISTS (SELECT 1 FROM {schema}.stops s WHERE s.feed = f.feed), "
            f"EXISTS (SELECT 1 FROM {schema}.stations s JOIN {schema}.departures d "
            "ON d.stop_key = s.stop_key WHERE s.feed = f.feed) "
            f"FROM {schema}.feeds f WHERE f.region = %s ORDER BY f.feed",
            (region,),
        )
        rows = cursor.fetchall()
    found = []
    for feed, stops, leaves in rows:
        if leaves and not stops:
            found.append(f"gtfs {feed} has departures and no stop, so no plan can find it")
        elif not leaves:
            has = "stops" if stops else "no stop with a service"
            found.append(f"gtfs {feed} has {has} and no departures, so no plan can read a time")
    return found


# --- the timetable, by service (M26.5) ------------------------------------------------
#
# What a departure board needs, loaded at region build as GTFS itself stores it: services
# and their exceptions, and departures keyed by service rather than by date. Resolving every
# date in advance would multiply the rows by the number of days a feed covers - 150 to 365 -
# and the service-id indirection is the compression GTFS already chose. Which services run on
# a date is resolved at plan time, by `core.data.timetable`, from these same rows.


@dataclass(frozen=True)
class Departure:
    """One boardable stop time: a place a passenger can get on, and when."""

    stop_key: str
    service_id: str
    #: Seconds after the service day's midnight, kept past 24:00 as `parse_time` keeps it.
    seconds: int
    route: str
    mode: str
    headsign: str
    #: The trip, so a live update can amend it. Empty for a trip run by headway: its id names
    #: every run of the day at once.
    trip_id: str = ""


@dataclass
class FeedTimetable:
    """A feed's services, exceptions and stations, read whole; departures streamed."""

    feed: str
    #: service_id -> (seven 0/1 characters Monday first, start date, end date).
    services: dict[str, tuple[str, date | None, date | None]] = field(default_factory=dict)
    #: (service_id, date) -> added (True) or removed (False). Removals are kept here, unlike
    #: in the per-stop summary: a board is about one date and can say "not this Tuesday".
    exceptions: dict[tuple[str, date], bool] = field(default_factory=dict)
    #: stop_key -> (station_key, station name, lat, lon), for every boardable stop.
    stations: dict[str, tuple[str, str, float, float]] = field(default_factory=dict)
    #: route_id -> the label a board shows, because a live alert names a route by its id.
    routes: dict[str, str] = field(default_factory=dict)
    #: Filled while `departures()` runs, so read them after it is exhausted.
    untimed: int = 0
    trips: int = 0
    no_pickup: int = 0
    scattered_trips: int = 0


def _stream_csv(archive: zipfile.ZipFile, member: str) -> Any:
    """One member as a stream, for the one that does not fit comfortably in memory.

    `_read_csv` reads the whole member, which is fine for every table but `stop_times.txt`:
    MBTA's is 180 MB uncompressed.
    """
    try:
        handle = archive.open(member)
    except KeyError:
        return iter(())
    return csv.DictReader(io.TextIOWrapper(handle, encoding="utf-8-sig", newline=""))


def read_calendar(
    archive: zipfile.ZipFile,
) -> tuple[dict[str, Pattern], dict[tuple[str, date], bool]]:
    """Each service's weekly pattern, and the dates added to one (`True`) or taken from it."""
    services: dict[str, Pattern] = {}
    for row in _read_csv(archive, "calendar.txt"):
        days = "".join("1" if row.get(day) == "1" else "0" for day in CALENDAR_DAYS)
        services[row.get("service_id") or ""] = (
            days,
            parse_service_date(row.get("start_date") or ""),
            parse_service_date(row.get("end_date") or ""),
        )
    exceptions: dict[tuple[str, date], bool] = {}
    for row in _read_csv(archive, "calendar_dates.txt"):
        when = parse_service_date(row.get("date") or "")
        kind = (row.get("exception_type") or "").strip()
        if when is None or kind not in ("1", "2"):
            continue
        exceptions[(row.get("service_id") or "", when)] = kind == "1"
    return services, exceptions


def read_timetable(archive: zipfile.ZipFile, feed: str) -> FeedTimetable:
    """Everything but the departures: services, exceptions, and where each stop boards."""
    table = FeedTimetable(feed=feed)
    table.services, table.exceptions = read_calendar(archive)

    rows = {row.get("stop_id") or "": row for row in _read_csv(archive, "stops.txt")}
    for stop_id, row in rows.items():
        if (row.get("location_type") or "") not in BOARDABLE_LOCATION_TYPES:
            continue
        try:
            lat, lon = float(row["stop_lat"]), float(row["stop_lon"])
        except (KeyError, TypeError, ValueError):
            continue
        parent = (row.get("parent_station") or "").strip()
        # A platform's station is its parent; a stop with none is its own station. Named by
        # the station, because "Embarcadero" is what a runner looks for, not "M16-2".
        station = rows.get(parent) if parent else None
        table.stations[f"{feed}:{stop_id}"] = (
            f"{feed}:{parent}" if station is not None else f"{feed}:{stop_id}",
            ((station or row).get("stop_name") or stop_id).strip(),
            lat,
            lon,
        )
    return table


def departures(archive: zipfile.ZipFile, table: FeedTimetable) -> Iterator[Departure]:
    """Every boardable stop time, streamed, in file order.

    Boardable means a passenger can get on: not `pickup_type=1`, and not a trip's last stop,
    which every trip has and nobody boards. A trip's rows are buffered while they are
    contiguous - true of every feed this project loads - to find its last stop by
    `stop_sequence`; a trip whose rows are scattered is counted (`scattered_trips`), because
    each scattered run would drop its own last row.
    """
    routes: dict[str, tuple[str, str, str]] = {}
    for row in _read_csv(archive, "routes.txt"):
        label = (row.get("route_short_name") or row.get("route_long_name") or "").strip()
        mode = ROUTE_MODES.get((row.get("route_type") or "").strip(), "other")
        long_name = (row.get("route_long_name") or "").strip()
        routes[row.get("route_id") or ""] = (label, mode, long_name)
        table.routes[row.get("route_id") or ""] = label
    headways = read_headways(archive)
    trips: dict[str, tuple[str, str, str]] = {}
    for row in _read_csv(archive, "trips.txt"):
        trips[row.get("trip_id") or ""] = (
            row.get("route_id") or "",
            row.get("service_id") or "",
            (row.get("trip_headsign") or "").strip(),
        )

    def boardable(trip: str, rows: list[dict[str, str]]) -> Iterator[Departure]:
        route_id, service_id, trip_headsign = trips.get(trip, ("", "", ""))
        label, mode, long_name = routes.get(route_id, ("", "other", ""))
        ordered = sorted(rows, key=lambda r: _sequence(r.get("stop_sequence")))
        table.trips += 1
        repeated = headways.get(trip)
        shifts = _shifts(ordered, repeated)
        for row in ordered[:-1]:
            stop_key = f"{table.feed}:{row.get('stop_id') or ''}"
            if stop_key not in table.stations:
                continue
            if (row.get("pickup_type") or "").strip() == "1":
                table.no_pickup += 1
                continue
            seconds = parse_time(row.get("departure_time") or row.get("arrival_time") or "")
            if seconds is None:
                table.untimed += 1
                continue
            headsign = (row.get("stop_headsign") or "").strip() or trip_headsign or long_name
            headsign = headsign or label
            if repeated is not None:
                headsign += repeated.label()
            for shift in shifts:
                yield Departure(
                    stop_key,
                    service_id,
                    seconds + shift,
                    label,
                    mode,
                    headsign,
                    trip if repeated is None else "",
                )

    seen: set[str] = set()
    buffered: list[dict[str, str]] = []
    current: str | None = None
    for row in _stream_csv(archive, "stop_times.txt"):
        trip = row.get("trip_id") or ""
        if trip != current:
            if current is not None:
                yield from boardable(current, buffered)
            if trip in seen:
                table.scattered_trips += 1
            seen.add(trip)
            current, buffered = trip, []
        buffered.append(row)
    if current is not None:
        yield from boardable(current, buffered)


def _sequence(value: str | None) -> int:
    try:
        return int((value or "").strip())
    except ValueError:
        return 0


#: The timetable tables, as DDL. Keyed by feed throughout, so a reload replaces one feed's
#: rows without touching another's.
TIMETABLE_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS {schema}.services (feed text NOT NULL, service_id text NOT NULL, "
    "days text NOT NULL, start_date date, end_date date, PRIMARY KEY (feed, service_id))",
    "CREATE TABLE IF NOT EXISTS {schema}.service_dates (feed text NOT NULL, "
    "service_id text NOT NULL, day date NOT NULL, added boolean NOT NULL, "
    "PRIMARY KEY (feed, service_id, day))",
    "CREATE TABLE IF NOT EXISTS {schema}.stations (stop_key text PRIMARY KEY, "
    "feed text NOT NULL, station_key text NOT NULL, station_name text, "
    "lat double precision NOT NULL, lon double precision NOT NULL)",
    "CREATE TABLE IF NOT EXISTS {schema}.departures (stop_key text NOT NULL, "
    "feed text NOT NULL, service_id text NOT NULL, departure_s integer NOT NULL, "
    "route text, mode text, headsign text)",
    "ALTER TABLE {schema}.departures ADD COLUMN IF NOT EXISTS trip_id text",
    "CREATE TABLE IF NOT EXISTS {schema}.routes (feed text NOT NULL, route_id text NOT NULL, "
    "label text NOT NULL, PRIMARY KEY (feed, route_id))",
)


def load_timetable(
    connection: Any, feed: str, path: Path, *, schema: str = "gtfs"
) -> dict[str, int]:
    """Replace one feed's services, exceptions, stations and departures. The caller commits.

    Streamed into `COPY` and never held whole: MBTA is 3.9 million stop times. The indexes
    are created after the rows land, which is the cheap order for a bulk load.
    """
    with zipfile.ZipFile(path) as archive, connection.cursor() as cursor:
        cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        for statement in TIMETABLE_DDL:
            ensure(cursor, statement.format(schema=schema))
        for name in TIMETABLE_TABLES:
            cursor.execute(f"DELETE FROM {schema}.{name} WHERE feed = %s", (feed,))

        table = read_timetable(archive, feed)
        with cursor.copy(
            f"COPY {schema}.services (feed, service_id, days, start_date, end_date) FROM STDIN"
        ) as copy:
            for service_id, (days, start, end) in table.services.items():
                copy.write_row((feed, service_id, days, start, end))
        with cursor.copy(
            f"COPY {schema}.service_dates (feed, service_id, day, added) FROM STDIN"
        ) as copy:
            for (service_id, day), added in table.exceptions.items():
                copy.write_row((feed, service_id, day, added))
        with cursor.copy(
            f"COPY {schema}.stations (stop_key, feed, station_key, station_name, lat, lon) "
            "FROM STDIN"
        ) as copy:
            for stop_key, (station_key, name, lat, lon) in table.stations.items():
                copy.write_row((stop_key, feed, station_key, name, lat, lon))
        written = 0
        with cursor.copy(
            f"COPY {schema}.departures "
            "(stop_key, feed, service_id, departure_s, route, mode, headsign, trip_id) "
            "FROM STDIN"
        ) as copy:
            for row in departures(archive, table):
                copy.write_row(
                    (
                        row.stop_key,
                        feed,
                        row.service_id,
                        row.seconds,
                        row.route,
                        row.mode,
                        row.headsign,
                        row.trip_id,
                    )
                )
                written += 1
        with cursor.copy(f"COPY {schema}.routes (feed, route_id, label) FROM STDIN") as copy:
            for route_id, label in table.routes.items():
                copy.write_row((feed, route_id, label))
        cursor.execute(
            f"CREATE INDEX IF NOT EXISTS departures_stop_key_idx ON {schema}.departures (stop_key)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS stations_station_key_idx "
            f"ON {schema}.stations (station_key)"
        )
    return {
        "services": len(table.services),
        "service_dates": len(table.exceptions),
        "stations": len(table.stations),
        "departures": written,
        "untimed": table.untimed,
        "no_pickup": table.no_pickup,
        "trips": table.trips,
        "scattered_trips": table.scattered_trips,
    }


def stops_beside(connection: Any, stop_key: str, *, schema: str = "gtfs") -> list[str]:
    """The nearest stop of each other feed within a board's reach of this one, nearest first."""
    from longrun.core.data.timetable import CLUSTER_LAT_DEG, nearest_of_each_feed

    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT o.stop_key, o.lat, o.lon, s.lat, s.lon FROM {schema}.stations s "
            f"JOIN {schema}.stations o ON o.feed <> s.feed "
            "AND o.lat BETWEEN s.lat - %(near)s AND s.lat + %(near)s "
            # A degree of longitude is half as long in Alaska.
            "AND o.lon BETWEEN s.lon - 3 * %(near)s AND s.lon + 3 * %(near)s "
            "WHERE s.stop_key = %(key)s ORDER BY o.stop_key",
            {"near": CLUSTER_LAT_DEG, "key": stop_key},
        )
        rows = cursor.fetchall()
    if not rows:
        return []
    return nearest_of_each_feed(stop_key, rows[0][3:], [row[:3] for row in rows])


def stations_of(
    connection: Any, stop_keys: Collection[str], *, schema: str = "gtfs"
) -> dict[str, tuple[str, str]]:
    """The key and the name of the station each of these stops is part of."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT stop_key, station_key, coalesce(station_name, '') FROM {schema}.stations "
            "WHERE stop_key = ANY(%s)",
            (list(stop_keys),),
        )
        return {key: (station, name) for key, station, name in cursor.fetchall()}


def timetable_slice(
    connection: Any, stop_keys: Any, *, schema: str = "gtfs", every_trip: bool = False
) -> TimetableSlice:
    """The part of a region's timetable these stops board from, for a fixture (M26.7).

    Each stop brings its station's other platforms and any stop of its feed within
    `CLUSTER_M`, because that is what a board at plan time groups together: a fixture
    holding one platform of Embarcadero would print half a board. Then every departure from
    those stops, the services and exceptions those departures name, and each feed's record
    - licence, attribution and redistribution basis included - so the slice carries the
    terms it was committed under.

    `every_trip` keeps the trip behind every departure, which is how a board tells one bus at
    two of a station's stops from two buses. A slice that is only held in memory asks for it; a
    fixture is a file in the repository, and names the trips of a feed that can be asked live.
    """
    from longrun.core.data.timetable import (
        CLUSTER_M,
        SliceService,
        SliceStop,
        TimetableSlice,
    )
    from longrun.core.geo.gpx import haversine_m

    asked = sorted({str(key) for key in stop_keys if key})
    if not asked:
        return TimetableSlice()
    #: Degrees comfortably wider than `CLUSTER_M` at any US latitude, as a prefilter.
    margin = 0.005
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT stop_key, feed, station_key, station_name, lat, lon FROM {schema}.stations "
            "WHERE stop_key = ANY(%s)",
            (asked,),
        )
        seeds = cursor.fetchall()
        # The feeds' stops in one reading: a question for each stop asked about was 250 of them
        # on a hundred kilometres, and a feed has a few thousand stops in all (ADR 0125). In one
        # order, since the server has none of its own and a tie would go to whichever came first.
        cursor.execute(
            f"SELECT feed, stop_key, station_key, station_name, lat, lon FROM {schema}.stations "
            "WHERE feed = ANY(%s) ORDER BY feed, stop_key",
            (sorted({feed for _key, feed, *_ in seeds}),),
        )
        of_feed: dict[str, list[Any]] = {}
        for feed, *row in cursor.fetchall():
            of_feed.setdefault(feed, []).append(row)
        where = {
            feed: np.array([row[3:] for row in rows], dtype=float) for feed, rows in of_feed.items()
        }
        platforms: dict[tuple[str, str], list[int]] = {}
        for feed, rows in of_feed.items():
            for index, row in enumerate(rows):
                platforms.setdefault((feed, row[1]), []).append(index)
        stops: dict[str, SliceStop] = {}
        for _key, feed, station, _name, lat, lon in seeds:
            if feed not in where:
                continue  # taken out since the last question, by somebody loading it again
            beside = (np.abs(where[feed] - (lat, lon)) <= margin).all(axis=1).nonzero()[0]
            for index in sorted({*platforms.get((feed, station), ()), *beside.tolist()}):
                key, other_station, name, other_lat, other_lon = of_feed[feed][index]
                if (
                    other_station == station
                    or haversine_m(lat, lon, other_lat, other_lon) <= CLUSTER_M
                ):
                    stops[key] = SliceStop(
                        station=other_station, name=name or key, lat=other_lat, lon=other_lon
                    )
        keys = sorted(stops)
        # A region loaded before ADR 0079 has no trip ids and no routes table. Its slice is
        # what it always was, and a board against it says a live feed could not be used.
        there = _columns(cursor, schema)
        named = ("departures", "trip_id") in there
        cursor.execute(
            f"SELECT stop_key, feed, service_id, departure_s, route, mode, headsign, "
            f"{'trip_id' if named else 'NULL'} "
            f"FROM {schema}.departures WHERE stop_key = ANY(%s)",
            (keys,),
        )
        rows = cursor.fetchall()
        patterns: dict[tuple[str, str, str], int] = {}
        departures: list[tuple[str, str, int, int]] = []
        trips: list[str] = []
        services_used: set[str] = set()
        feeds_used: set[str] = set()
        for key, feed, service_id, seconds, route, mode, headsign, trip in rows:
            trips.append(trip or "")
            pattern = (route or "", mode or "other", headsign or "")
            index = patterns.setdefault(pattern, len(patterns))
            service = f"{feed}:{service_id}"
            departures.append((key, service, int(seconds), index))
            services_used.add(service)
            feeds_used.add(feed)
        used = sorted(services_used)
        cursor.execute(
            f"SELECT feed, service_id, days, start_date, end_date FROM {schema}.services "
            "WHERE feed || ':' || service_id = ANY(%s)",
            (used,),
        )
        services = {
            f"{feed}:{service_id}": SliceService(days=days, start=start, end=end)
            for feed, service_id, days, start, end in cursor.fetchall()
        }
        cursor.execute(
            f"SELECT feed, service_id, day, added FROM {schema}.service_dates "
            "WHERE feed || ':' || service_id = ANY(%s)",
            (used,),
        )
        exceptions = [
            (f"{feed}:{service_id}", day, bool(added))
            for feed, service_id, day, added in cursor.fetchall()
        ]
        feeds = _slice_feeds(
            cursor, sorted(feeds_used | {key.partition(":")[0] for key in keys}), schema, there
        )
        # Trip and route ids are otherwise carried only for a feed a plan can ask about live, so
        # a frozen slice of any other feed stays the size it was.
        live = {name for name, feed in feeds.items() if feed.realtime_trips}
        alerted = {name for name, feed in feeds.items() if feed.realtime_alerts}
        trips = [
            trip if every_trip or key.partition(":")[0] in live else ""
            for trip, (key, *_) in zip(trips, departures, strict=True)
        ]
        routes: dict[str, str] = {}
        if alerted and ("routes", "label") in there:
            cursor.execute(
                f"SELECT feed, route_id, label FROM {schema}.routes WHERE feed = ANY(%s)",
                (sorted(alerted),),
            )
            labels = {route for route, _mode, _headsign in patterns}
            routes = {
                f"{feed}:{route_id}": label
                for feed, route_id, label in cursor.fetchall()
                if label in labels
            }
    return TimetableSlice(
        feeds=feeds,
        stops=stops,
        services=services,
        exceptions=exceptions,
        patterns=list(patterns),
        departures=departures,
        trips=trips if any(trips) else [],
        routes=routes,
    )


def feed_calendars(
    connection: Any, feeds: Collection[str], *, schema: str = "gtfs"
) -> TimetableSlice:
    """What runs when in these feeds, with no stop and no departure: which services are on a date
    is a question about the whole feed, and is asked once however many stops ask it."""
    from longrun.core.data.timetable import SliceService, TimetableSlice

    wanted = sorted(feeds)
    with connection.cursor() as cursor:
        named = _slice_feeds(cursor, wanted, schema, _columns(cursor, schema))
        cursor.execute(
            f"SELECT feed, service_id, days, start_date, end_date FROM {schema}.services "
            "WHERE feed = ANY(%s)",
            (wanted,),
        )
        services = {
            f"{feed}:{service_id}": SliceService(days=days, start=start, end=end)
            for feed, service_id, days, start, end in cursor.fetchall()
        }
        cursor.execute(
            f"SELECT feed, service_id, day, added FROM {schema}.service_dates WHERE feed = ANY(%s)",
            (wanted,),
        )
        exceptions = [
            (f"{feed}:{service_id}", day, bool(added))
            for feed, service_id, day, added in cursor.fetchall()
        ]
    return TimetableSlice(feeds=named, services=services, exceptions=exceptions)


def departure_times(
    connection: Any,
    stop_keys: Collection[str],
    runs: Collection[tuple[str, datetime, int, int]],
    *,
    schema: str = "gtfs",
) -> dict[str, list[datetime]]:
    """When these services leave each stop that is in the timetable, earliest first.

    `runs` is `timetable.service_runs`: a "feed:service_id", the time its seconds are counted from,
    and the seconds after it to look between.
    """
    keys = sorted(set(stop_keys))
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT stop_key FROM {schema}.stations WHERE stop_key = ANY(%s)",
            (keys,),
        )
        found: dict[str, list[datetime]] = {key: [] for (key,) in cursor.fetchall()}
        if not found or not runs:
            return found
        services, midnights, lows, highs = zip(*runs, strict=True)
        # The stops first: they are what the table is indexed on, and a service names a city.
        cursor.execute(
            f"WITH here AS MATERIALIZED (SELECT stop_key, feed || ':' || service_id AS service, "
            f"departure_s FROM {schema}.departures WHERE stop_key = ANY(%s) "
            "AND departure_s BETWEEN %s AND %s) "
            "SELECT DISTINCT h.stop_key, r.midnight + h.departure_s * interval '1 second' "
            "FROM here h JOIN unnest(%s::text[], %s::timestamp[], %s::int[], %s::int[]) "
            "AS r(service, midnight, low, high) "
            "ON h.service = r.service AND h.departure_s BETWEEN r.low AND r.high "
            "ORDER BY 1, 2",
            (
                sorted(found),
                min(lows),
                max(highs),
                list(services),
                list(midnights),
                list(lows),
                list(highs),
            ),
        )
        for key, leaves in cursor.fetchall():
            found[key].append(leaves)
    return found


def stop_services(
    connection: Any, stop_keys: Collection[str], *, schema: str = "gtfs"
) -> dict[str, set[str]]:
    """The services that call at each stop, on whatever date, as "feed:service_id"."""
    found: dict[str, set[str]] = {}
    if not stop_keys:
        return found
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT DISTINCT stop_key, feed || ':' || service_id FROM {schema}.departures "
            "WHERE stop_key = ANY(%s)",
            (sorted(set(stop_keys)),),
        )
        for key, service in cursor.fetchall():
            found.setdefault(key, set()).add(service)
    return found


def _slice_feeds(
    cursor: Any, feeds: list[str], schema: str, there: set[tuple[str, str]]
) -> dict[str, SliceFeed]:
    from longrun.core.data.timetable import SliceFeed

    names = ["feed", *(name for name in FEEDS_COLUMNS if name != "region")]
    names = [n for n in names if n == "feed" or ("feeds", n) in there]
    cursor.execute(f"SELECT {', '.join(names)} FROM {schema}.feeds WHERE feed = ANY(%s)", (feeds,))
    return {
        row[0]: SliceFeed(
            **{
                name: value
                for name, value in zip(names, row, strict=True)
                if name in SliceFeed.model_fields
            }
        )
        for row in cursor.fetchall()
    }


def _columns(cursor: Any, schema: str) -> set[tuple[str, str]]:
    """Every `(table, column)` of a schema, in one question: a plan takes a slice for each stop
    it passes, and asked one column at a time that was 18 more a stop."""
    cursor.execute(
        "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = %s",
        (schema,),
    )
    return {(table, column) for table, column in cursor.fetchall()}


def _has_column(cursor: Any, schema: str, table: str, column: str) -> bool:
    cursor.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s AND column_name = %s",
        (schema, table, column),
    )
    return cursor.fetchone() is not None


class FeedIdTaken(ValueError):
    """Two regions gave one feed id to two different feeds."""


def _refuse_a_taken_id(
    connection: Any, region: str, record: FeedRecord, *, schema: str = "gtfs"
) -> None:
    """Stop before one agency's stops and timetable replace another's (ADR 0088).

    The id keys every GTFS table, so `rtd` in Denver and `rtd` in Stockton are one feed to the
    database, and whichever loaded last would answer in both cities. The same feed in two
    regions that share it is not that: its URL is the same.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass(%s)", (f"{schema}.feeds",))
        found = cursor.fetchone()
        if not found or found[0] is None:
            return
        cursor.execute(
            f"SELECT region, source_url FROM {schema}.feeds WHERE feed = %s", (record.feed,)
        )
        held = cursor.fetchone()
    if held is None or held[0] == region or held[1] == record.source_url:
        return
    raise FeedIdTaken(
        f"feed id {record.feed!r} is {held[0]}'s, from {held[1] or 'no stated URL'}; "
        f"give {region}'s feed from {record.source_url or 'no stated URL'} another id"
    )


def drop_feeds(
    connection: Any, region: str, wanted: Collection[str], *, schema: str = "gtfs"
) -> list[str]:
    """Remove the feeds a region loaded that its spec no longer names, and say which.

    A feed that was renamed would otherwise answer twice for every stop, and its date would
    keep the region stale for good. A feed another region also reads keeps its rows.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT source FROM meta.layer_vintage WHERE layer_schema = %s AND region = %s "
            "AND source LIKE 'gtfs\\_%%'",
            (schema, region),
        )
        held = [str(row[0]).removeprefix("gtfs_") for row in cursor.fetchall()]
        gone = sorted(set(held) - set(wanted))
        for feed in gone:
            cursor.execute(
                "DELETE FROM meta.layer_vintage "
                "WHERE layer_schema = %s AND region = %s AND source = %s",
                (schema, region, f"gtfs_{feed}"),
            )
            cursor.execute(
                "SELECT region FROM meta.layer_vintage WHERE layer_schema = %s AND source = %s "
                "ORDER BY region LIMIT 1",
                (schema, f"gtfs_{feed}"),
            )
            other = cursor.fetchone()
            if other is not None:
                cursor.execute(
                    f"UPDATE {schema}.feeds SET region = %s WHERE feed = %s", (other[0], feed)
                )
                continue
            for table in (*TIMETABLE_TABLES, "stops", "feeds"):
                cursor.execute("SELECT to_regclass(%s)", (f"{schema}.{table}",))
                exists = cursor.fetchone()
                if exists and exists[0] is not None:
                    cursor.execute(f"DELETE FROM {schema}.{table} WHERE feed = %s", (feed,))
    connection.commit()
    return gone


def drop_withdrawn_stops(
    connection: Any, feed: str, kept: Collection[str], *, schema: str = "gtfs"
) -> int:
    """Remove a feed's stops that its new version does not have. The caller commits.

    The timetable is replaced whole and the stops are upserted, so a stop an agency had closed
    stayed, still claiming the buses it had: five of TriMet's did, with no departure at any. Only
    this feed's rows are looked at. A stop another feed serves is that feed's own row.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass(%s)", (f"{schema}.stops",))
        found = cursor.fetchone()
        if not found or found[0] is None:
            return 0
        cursor.execute(
            f"DELETE FROM {schema}.stops WHERE feed = %s AND NOT stop_key = ANY(%s)",
            (feed, list(kept)),
        )
        return int(cursor.rowcount)


#: What `load_timetable` replaces for a feed.
TIMETABLE_TABLES = ("services", "service_dates", "stations", "departures", "routes")


def load_gtfs(
    connection: Any,
    region: str,
    feeds: dict[str, Path],
    *,
    sources: dict[str, FeedSource] | None = None,
    schema: str = "gtfs",
    log: Any = None,
) -> dict[str, int]:
    """Load one summary row per stop, for each named feed, into `gtfs.stops`.

    `feeds` maps a short feed id — which becomes half the primary key — to a local zip.
    The id has to be stable across builds: it is what keeps two agencies that both number
    a stop `1` from overwriting each other, and what lets a reload replace a feed's rows
    rather than duplicate them.

    **One vintage row per feed** (M26.2), as `source = gtfs_<feed>`. Until then every feed
    wrote `source = gtfs`, so a region with two feeds kept the vintage of whichever loaded
    last, and a reader had no way to know there had been a first. The region's old shared
    row is removed once its feeds have their own.

    `schema` exists for the contract tier, which loads into a throwaway schema the way
    `test_national_load.py` does, so a test run never touches a real region's rows.
    """
    from dataclasses import replace

    from longrun.core.data.national import load_frame

    spec = GTFS_STOPS if schema == GTFS_STOPS.schema else replace(GTFS_STOPS, schema=schema)
    declared = sources or {}
    counts: dict[str, int] = {}
    for feed, path in feeds.items():
        record = describe_feed(path, feed, declared.get(feed))
        _refuse_a_taken_id(connection, region, record, schema=schema)
        frame = summaries_to_frame(summarise_feed(path, feed), feed)
        # M26.5: the timetable the summary was collapsed from, for a departure board. First,
        # because `load_frame` commits, and the feed is only at its new version whole.
        timetable = load_timetable(connection, feed, path, schema=schema)
        record = replace(record, untimed_rows=timetable["untimed"])
        record_feed(connection, region, record, schema=schema)
        withdrawn = drop_withdrawn_stops(connection, feed, list(frame["stop_key"]), schema=schema)
        counts[feed] = load_frame(
            connection,
            frame,
            spec,
            region=region,
            vintage=record.vintage,
            source=f"gtfs_{feed}",
            source_url=record.source_url,
            as_of=fetched_at(path),
        )
        if log is not None:
            log(
                f"  gtfs {feed}: {timetable['departures']:,} departure(s) from "
                f"{timetable['trips']:,} trip(s), {timetable['services']} service(s), "
                f"{timetable['untimed']} untimed, {timetable['scattered_trips']} scattered"
                + (f", {withdrawn} stop(s) withdrawn" if withdrawn else "")
            )
    if counts:
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM meta.layer_vintage "
                "WHERE layer_schema = %s AND source = 'gtfs' AND region = %s",
                (schema, region),
            )
    connection.commit()
    return counts


__all__ = [
    "BOARDABLE_LOCATION_TYPES",
    "CALENDAR_DAYS",
    "EXPIRY_WARNING_DAYS",
    "FEEDS_COLUMNS",
    "GTFS_STOPS",
    "ROUTE_MODES",
    "FeedIdTaken",
    "FeedNotAZip",
    "FeedRecord",
    "FeedSource",
    "StopSummary",
    "added_service_days",
    "check_feed",
    "drop_feeds",
    "drop_withdrawn_stops",
    "day_types_for",
    "Departure",
    "FeedTimetable",
    "Headways",
    "read_headways",
    "TIMETABLE_DDL",
    "departure_times",
    "departures",
    "feed_calendars",
    "feed_gaps",
    "describe_feed",
    "load_timetable",
    "read_timetable",
    "load_gtfs",
    "read_feed_records",
    "record_feed",
    "record_feed_terms",
    "service_day_types",
    "parse_service_date",
    "parse_time",
    "summaries_to_frame",
    "summarise_feed",
    "timetable_slice",
    "usable_feeds",
]
