"""What an agency says is happening now: GTFS-realtime, beside a frozen schedule (ADR 0079).

ADR 0043 named four obstacles and ADR 0065 answered one. The other three are answered here:

* **Two data paths.** A trip update amends a timetable, so the timetable has to say which trip
  a departure is. A slice frozen since ADR 0079 does (`TimetableSlice.trips`); against an
  older one, updates are not asked for and the board says why.
* **A day-keyed cache.** A prediction is good for about a minute. The cache key carries the
  minute it was asked in, so nothing later than that can reuse the answer, and a feed is
  downloaded once in it for all of a plan's boards (ADR 0154). Offline is never asked at all: a
  recorded prediction replayed on a later day would be a train that left months ago, presented
  as the next one. The one exception is a plan made again from its own record, which has that
  plan's minute (ADR 0116).
* **Cassettes.** None is ever recorded, for the same reason, so no agency's feed is committed.

**A live feed is asked only when it can answer.** Trip updates describe roughly the next two
hours, so a plan for Saturday never asks for them. Alerts are different: an agency posts "no
service this weekend" days ahead, with the dates, so a plan up to `ALERT_LEAD_DAYS` away asks
for those - and an alert that is open-ended *now* is not carried onto another day.

The decoder reads the four messages this needs from the wire format directly. The published
bindings bring the protobuf runtime for what is a tag, a length and a varint; the field
numbers are gtfs-realtime.proto's, read 2026-12-24.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from longrun.core.data.outage import MAX_SILENCES, guarded, within
from longrun.core.models.transit import ServiceAlert

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.base import Cache
    from longrun.core.models.context import Budget

#: Cache tool names.
TRIPS_TOOL = "gtfs_rt.trips"
ALERTS_TOOL = "gtfs_rt.alerts"

#: How far ahead a trip update can say anything. Agencies predict one to two hours.
LIVE_HORIZON = timedelta(hours=2)

#: How far from its schedule a run may be and still be the one an undated update is about.
#: Under half a day, so that of a daily trip's runs at most one qualifies.
UNDATED_REACH = timedelta(hours=6)

#: How far ahead alerts are asked for. Planned work is posted one to two weeks out.
ALERT_LEAD_DAYS = 14

#: A feed whose header is older than this is not live, whatever its URL says.
STALE_AFTER = timedelta(minutes=10)

#: The largest feed read. MBTA's trip updates were 1.0 MB on 2026-12-24.
MAX_BYTES = 16 * 1024 * 1024

TIMEOUT_S = 10.0

#: gtfs-realtime.proto `Alert.Effect`.
EFFECTS: dict[int, str] = {
    1: "no service",
    2: "reduced service",
    3: "significant delays",
    4: "detour",
    5: "additional service",
    6: "modified service",
    7: "other",
    8: "unknown",
    9: "stop moved",
    10: "no effect",
    11: "accessibility",
}

#: Why a board has nothing live on it, in a plan made offline that follows no other.
NOT_ASKED = "live departures and service alerts were not asked for, offline"

#: Effects that change nothing about whether a runner can get on: a lift out of order, and an
#: alert that says itself it has none.
QUIET_EFFECTS = frozenset({"no effect", "accessibility"})

# --- the wire format -----------------------------------------------------------------


class NotAFeed(ValueError):
    """Bytes that are not a GTFS-realtime message: an error page, or a truncated body."""


def _varint(data: bytes, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if at >= len(data) or shift > 63:
            raise NotAFeed("a varint runs past the end of the message")
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, at
        shift += 7


def _fields(data: bytes) -> Iterator[tuple[int, int | bytes]]:
    """(field number, value) for every field: an int for a varint, bytes for the rest."""
    at = 0
    while at < len(data):
        tag, at = _varint(data, at)
        number, wire = tag >> 3, tag & 7
        if number == 0:
            raise NotAFeed("field number 0")
        if wire == 0:
            value, at = _varint(data, at)
            yield number, value
            continue
        if wire == 2:
            size, at = _varint(data, at)
        elif wire in (1, 5):
            size = 8 if wire == 1 else 4
        else:
            raise NotAFeed(f"wire type {wire}")
        if at + size > len(data):
            raise NotAFeed("a field runs past the end of the message")
        yield number, data[at : at + size]
        at += size


def _signed(value: int) -> int:
    """A protobuf int32/int64, which writes a negative as its 64-bit two's complement."""
    return value - (1 << 64) if value >> 63 else value


def _message(data: bytes) -> dict[int, list[Any]]:
    found: dict[int, list[Any]] = {}
    for number, value in _fields(data):
        found.setdefault(number, []).append(value)
    return found


def _text(message: dict[int, list[Any]], number: int) -> str:
    values = message.get(number)
    if not values or not isinstance(values[-1], bytes):
        return ""
    return values[-1].decode("utf-8", errors="replace").strip()


def _int(message: dict[int, list[Any]], number: int) -> int | None:
    values = message.get(number)
    return _signed(values[-1]) if values and isinstance(values[-1], int) else None


def _parts(message: dict[int, list[Any]], number: int) -> Iterator[dict[int, list[Any]]]:
    for value in message.get(number, ()):
        if isinstance(value, bytes):
            yield _message(value)


def _translated(message: dict[int, list[Any]], number: int) -> str:
    """A TranslatedString: English when it is marked, else the first."""
    first = ""
    for holder in _parts(message, number):
        for translation in _parts(holder, 1):
            text, language = _text(translation, 1), _text(translation, 2)
            if language.lower().startswith("en"):
                return text
            first = first or text
    return first


def _headline(header: str, description: str) -> str:
    """What an alert says, in a line. BART heads every one "BART.gov Alert" and puts the news
    in the description, so a header of a few words gives way to it."""
    text = " ".join((header if len(header.split()) > 3 or not description else description).split())
    return text if len(text) <= 200 else text[:199].rstrip() + "\u2026"


def _entities(data: bytes) -> tuple[int | None, list[dict[int, list[Any]]]]:
    """The header's timestamp and the entities, or `NotAFeed`."""
    feed = _message(data)
    header = next(_parts(feed, 1), None)
    if header is None or not _text(header, 1):
        raise NotAFeed("no GTFS-realtime header")
    return _int(header, 3), [e for e in _parts(feed, 2) if not _int(e, 2)]


def decode_trips(data: bytes, stops: Iterable[str]) -> dict[str, Any]:
    """The predictions and cancellations a feed holds for these stops, as plain JSON.

    Reduced to the stops a corridor's timetable has before it is cached: a whole city's
    predictions are a megabyte, and a plan reads a dozen of them.
    """
    wanted = set(stops)
    stamp, entities = _entities(data)
    trips: dict[str, Any] = {}
    for entity in entities:
        for update in _parts(entity, 3):
            trip = next(_parts(update, 1), {})
            trip_id = _text(trip, 1)
            if not trip_id:
                continue
            record: dict[str, Any] = {
                "date": _text(trip, 3) or None,
                # 3 CANCELED and 7 DELETED: neither runs, and only the first is announced.
                "cancelled": _int(trip, 4) in (3, 7),
                "stops": {},
            }
            # One for each time the trip calls at a stop, in the order it does (`calls_said`). A
            # loop comes back to where it began, and with one for each stop the return took the
            # departure's place: a bus on time was 40 min late.
            calls: dict[str, list[tuple[int, dict[str, Any]]]] = {}
            for stop in _parts(update, 2):
                stop_id = _text(stop, 4)
                if stop_id not in wanted:
                    continue
                said: dict[str, Any] = {}
                calls.setdefault(stop_id, []).append((_int(stop, 1) or 0, said))
                relation = _int(stop, 5) or 0
                if relation == 1:
                    said["skipped"] = True
                    continue
                if relation == 2:
                    continue
                # The departure, or the arrival where a feed gives only that.
                event = next(_parts(stop, 3), None) or next(_parts(stop, 2), None)
                if event is None:
                    continue
                told = {"time": _int(event, 2), "delay": _int(event, 1)}
                if told["time"] is not None or told["delay"] is not None:
                    said.update(told)
            for stop_id, each in calls.items():
                if any(said for _, said in each):
                    each.sort(key=lambda call: call[0])
                    record["stops"][stop_id] = [said for _, said in each]
            if record["cancelled"] or record["stops"]:
                trips[f"{trip_id}|{record['date'] or ''}"] = record
    return {"at": stamp, "trips": trips}


def calls_said(told: Any, scheduled: Sequence[datetime]) -> list[dict[str, Any]]:
    """What an update says of each time its trip leaves a stop, `scheduled` in order and in UTC.

    In order where there is one for each, and what is over is the return to a loop's last stop,
    which nobody boards at. Where there are fewer, a feed has dropped the calls that are past: a
    time is about the departure nearest it, and a bare delay about the last ones.
    """
    said = told if isinstance(told, list) else [told] if told else []  # One, in an older record.
    if len(said) >= len(scheduled):
        return list(said[: len(scheduled)])
    found: list[dict[str, Any]] = [{} for _ in scheduled]
    free = list(range(len(scheduled)))
    for at, each in enumerate(said, len(scheduled) - len(said)):
        time = each.get("time")
        which = at if at in free else free[-1]
        if time is not None:
            about = datetime.fromtimestamp(time, tz=UTC)
            which = min(free, key=lambda i: abs(scheduled[i] - about))
        found[which] = each
        free.remove(which)
    return found


def decode_alerts(data: bytes, stops: Iterable[str], routes: Iterable[str]) -> dict[str, Any]:
    """The alerts that name one of these stops or routes, or the whole agency."""
    known_stops, known_routes = set(stops), set(routes)
    stamp, entities = _entities(data)
    kept: list[dict[str, Any]] = []
    for entity in entities:
        for alert in _parts(entity, 5):
            informed = []
            for selector in _parts(alert, 5):
                route, stop = _text(selector, 2), _text(selector, 5)
                trip = next(_parts(selector, 4), None)
                if trip is not None and not route and not stop:
                    route = _text(trip, 5)
                    if not route:
                        continue
                if stop and stop not in known_stops:
                    continue
                if route and route not in known_routes:
                    continue
                if not route and not stop and _int(selector, 3) is not None:
                    # A whole mode. The slice does not carry route types, so it is not guessed.
                    continue
                informed.append([route or None, stop or None])
            if not informed:
                continue
            # `impact_period` is when it bites; `active_period` is the older field, which
            # most feeds still use for both.
            periods = [
                [_int(period, 1), _int(period, 2)]
                for period in (list(_parts(alert, 3)) or list(_parts(alert, 1)))
            ]
            kept.append(
                {
                    "header": _headline(_translated(alert, 10), _translated(alert, 11)),
                    "effect": EFFECTS.get(_int(alert, 7) or 8, "unknown"),
                    "url": _translated(alert, 8) or None,
                    "periods": periods,
                    "informed": informed,
                }
            )
    return {"at": stamp, "alerts": kept}


# --- asking --------------------------------------------------------------------------


@dataclass(frozen=True)
class LiveTrips:
    """What a feed predicted, or why it was not read."""

    trips: dict[str, Any] = field(default_factory=dict)
    at: datetime | None = None
    reason: str | None = None

    def of(self, trip_id: str, service_day: date) -> dict[str, Any] | None:
        """The update for one trip on one service day, where the feed names the day."""
        found: dict[str, Any] | None = self.trips.get(f"{trip_id}|{service_day:%Y%m%d}")
        return found

    def undated(self, trip_id: str) -> dict[str, Any] | None:
        """The update for a trip whose service day the feed left out, as all of BART's are.
        It is about one run of the trip, and which one is the caller's to work out."""
        found: dict[str, Any] | None = self.trips.get(f"{trip_id}|")
        return found


class LiveTransit:
    """The live half of a timetable: one question per feed per minute, through the cache.

    `now` is the wall clock, not the plan's: whether a live feed can say anything about a run
    is a fact about when the plan is made.
    """

    def __init__(
        self,
        cache: Cache,
        budget: Budget | None = None,
        *,
        offline: bool = False,
        now: Callable[[], datetime],
        get: Callable[[str], bytes] | None = None,
    ) -> None:
        self._cache = cache
        self._budget = budget
        self._offline = offline or bool(getattr(cache, "offline", False))
        self._now = now
        self._get = get or self._download
        #: Failures kept for the life of the plan, so a dead feed is asked once.
        self._failed: dict[str, str] = {}
        #: The minute each feed was last read in, and all it said. What is cached is what it says
        #: of some stops, and the boards of one plan are of different stops (ADR 0154).
        self._read_at: dict[str, tuple[datetime, bytes]] = {}

    def now(self) -> datetime:
        return self._now()

    @property
    def _silent(self) -> bool:
        """Offline, but for a plan that is followed: it has the answers the first one had."""
        tape = getattr(self._cache, "tape", None)
        return self._offline and not (tape is not None and tape.following)

    def predicts(self, when: datetime) -> bool:
        """Whether a trip update could describe a departure at this instant."""
        ahead = when - self.now()
        return not self._silent and -LIVE_HORIZON / 4 <= ahead <= LIVE_HORIZON

    def announces(self, when: datetime) -> bool:
        """Whether an alert could already describe a run at this instant."""
        return not self._silent and self._in_reach(when)

    def unasked(self, when: datetime) -> str | None:
        """Why a runner is told nothing live of an instant that a feed could have spoken of. Not
        said of a recording, which never has any."""
        if not (self._silent and getattr(self._cache, "own", False) and self._in_reach(when)):
            return None
        return NOT_ASKED

    def _in_reach(self, when: datetime) -> bool:
        return -LIVE_HORIZON <= when - self.now() <= timedelta(days=ALERT_LEAD_DAYS)

    def trips(self, url: str, stops: Iterable[str]) -> LiveTrips:
        keys = sorted(set(stops))
        found, reason = self._ask(TRIPS_TOOL, url, keys, lambda body: decode_trips(body, keys))
        if found is None:
            return LiveTrips(reason=reason)
        at = _utc(found.get("at"))
        if at is not None and self.now() - at > STALE_AFTER:
            return LiveTrips(at=at, reason=f"the live feed was last written at {at:%H:%M} UTC")
        return LiveTrips(trips=found["trips"], at=at or self.now())

    def alerts(
        self, url: str, stops: Iterable[str], routes: Iterable[str]
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Every alert about these stops and routes, and why there are none if unread."""
        keys, lines = sorted(set(stops)), sorted(set(routes))
        found, reason = self._ask(
            ALERTS_TOOL, url, [keys, lines], lambda body: decode_alerts(body, keys, lines)
        )
        return ([], reason) if found is None else (found["alerts"], None)

    def _ask(
        self, tool: str, url: str, args: Any, decode: Callable[[bytes], dict[str, Any]]
    ) -> tuple[dict[str, Any] | None, str | None]:
        from longrun.core.data.cache import fetch
        from longrun.core.models.context import BudgetExceeded

        if url in self._failed:
            return None, self._failed[url]

        minute = self.now().replace(second=0, microsecond=0)

        def producer() -> dict[str, Any]:
            read_at, body = self._read_at.get(url, (None, b""))
            if read_at != minute:
                if self._budget is not None:
                    self._budget.check_deadline()
                    self._budget.spend_api_call()
                body = self._get(url)
                self._read_at[url] = minute, body
            return decode(body)

        try:
            found: dict[str, Any] = fetch(
                self._cache,
                tool,
                {"url": url, "for": args, "minute": minute.isoformat()},
                minute.date(),
                producer,
            )
        except BudgetExceeded as exc:
            reason = f"live feed not asked: {exc}"
        except NotAFeed as exc:
            reason = f"the live feed did not answer with GTFS-realtime: {exc}"
        except Exception as exc:
            reason = f"the live feed did not answer: {type(exc).__name__}"
        else:
            return found, None
        self._failed[url] = reason
        return None, reason

    def _download(self, url: str) -> bytes:
        import httpx

        if self._budget is None:
            return self._read(url)
        host = httpx.URL(url).host
        return guarded(self._budget, host, lambda: self._read(url), patience=MAX_SILENCES)

    def _read(self, url: str) -> bytes:
        import httpx

        with httpx.stream(
            "GET",
            url,
            timeout=within(TIMEOUT_S),
            follow_redirects=True,
            headers={"User-Agent": "longrun"},
        ) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise ValueError(f"the live feed ran past {MAX_BYTES:,} bytes")
                if self._budget is not None:
                    self._budget.check_deadline()
        return bytes(body)


def _utc(stamp: int | None) -> datetime | None:
    return None if not stamp else datetime.fromtimestamp(stamp, tz=UTC)


def alerts_during(
    alerts: Iterable[dict[str, Any]],
    start: datetime,
    end: datetime,
    *,
    now: datetime,
    stops: set[str],
    routes: set[str],
    offset_hours: float,
) -> list[ServiceAlert]:
    """The alerts in force at some moment between `start` and `end`, worst effect first.

    An alert that names both a route and a stop needs both. One already running with no end
    is today's news: it is kept for a run within `LIVE_HORIZON` and dropped for a later one,
    because nothing in it says it will still be true.
    """
    found: dict[str, ServiceAlert] = {}
    for alert in alerts:
        if alert["effect"] in QUIET_EFFECTS or not alert["header"]:
            continue
        if not any(
            (route is None or route in routes) and (stop is None or stop in stops)
            for route, stop in alert["informed"]
        ):
            continue
        for begins, ends in alert["periods"] or [[None, None]]:
            since, until = _utc(begins), _utc(ends)
            if (since is not None and since >= end) or (until is not None and until <= start):
                continue
            if until is None and (since is None or since <= now) and start - now > LIVE_HORIZON:
                continue
            local = timedelta(hours=offset_hours)
            found.setdefault(
                alert["header"],
                ServiceAlert(
                    header=alert["header"],
                    effect=alert["effect"],
                    since=None if since is None else (since + local).replace(tzinfo=None),
                    until=None if until is None else (until + local).replace(tzinfo=None),
                    url=alert["url"],
                ),
            )
            break
    order = {name: index for index, name in EFFECTS.items()}
    return sorted(found.values(), key=lambda a: (order.get(a.effect, 99), a.header))


__all__ = [
    "ALERTS_TOOL",
    "ALERT_LEAD_DAYS",
    "EFFECTS",
    "LIVE_HORIZON",
    "NOT_ASKED",
    "TRIPS_TOOL",
    "UNDATED_REACH",
    "LiveTransit",
    "LiveTrips",
    "NotAFeed",
    "alerts_during",
    "decode_alerts",
    "calls_said",
    "decode_trips",
]
