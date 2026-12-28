"""GTFS-realtime beside a frozen schedule (scope 7.7, ADR 0079).

The messages are written here, field by field, rather than recorded: a recorded feed is an
agency's copy and a minute old by the time it is committed. The field numbers were read from
gtfs-realtime.proto, and the decoder was run on MBTA's and BART's own feeds on 2026-12-24.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from longrun.core.data.cache import SqliteCache
from longrun.core.data.realtime import (
    NOT_ASKED,
    LiveTransit,
    NotAFeed,
    alerts_during,
    decode_alerts,
    decode_trips,
)
from longrun.core.data.replay import Tape
from longrun.core.data.timetable import (
    SLICE_FILE,
    FileTimetable,
    SliceFeed,
    SliceService,
    SliceStop,
    TimetableSlice,
    write_slice,
)
from longrun.core.models.context import Budget
from longrun.core.models.measurement import ScorerResult
from longrun.core.scorers.transit import LIVE_SOURCE, TIMETABLE_SOURCE, record_departures

#: Saturday 2026-09-12, 18:20 in California.
NOW = datetime(2026, 9, 13, 1, 20, tzinfo=UTC)
HERE = datetime(2026, 9, 12, 18, 20)
OFFSET = -7.0
TRIPS, ALERTS = "https://agency.example/trips.pb", "https://agency.example/alerts.pb"


# --- a writer, small enough to check by eye ----------------------------------------------


def _varint(value: int) -> bytes:
    value &= (1 << 64) - 1
    out = bytearray()
    while value > 0x7F:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes([*out, value])


def _field(number: int, value: int | str | bytes) -> bytes:
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    body = value.encode() if isinstance(value, str) else value
    return _varint(number << 3 | 2) + _varint(len(body)) + body


def _feed(*entities: bytes, at: datetime = NOW) -> bytes:
    header = _field(1, "2.0") + _field(3, int(at.timestamp()))
    return _field(1, header) + b"".join(
        _field(2, _field(1, str(i)) + e) for i, e in enumerate(entities)
    )


def _update(trip: str, *stops: bytes, relation: int = 0, day: str = "20260912") -> bytes:
    described = _field(1, trip) + _field(3, day) + _field(4, relation)
    return _field(3, _field(1, described) + b"".join(_field(2, s) for s in stops))


def _stop(stop_id: str, *, time: datetime | None = None, delay: int | None = None) -> bytes:
    event = b"" if delay is None else _field(1, delay)
    event += b"" if time is None else _field(2, int(time.timestamp()))
    return _field(4, stop_id) + _field(3, event)


def _alert(
    header: str,
    *,
    effect: int = 1,
    route: str = "",
    stop: str = "",
    period: tuple[datetime | None, datetime | None] | None = None,
    impact: bool = False,
) -> bytes:
    selector = (_field(2, route) if route else b"") + (_field(5, stop) if stop else b"")
    body = _field(5, selector or _field(1, "AGENCY")) + _field(7, effect)
    body += _field(10, _field(1, _field(1, header) + _field(2, "en")))
    if period is not None:
        span = b"".join(
            _field(i, int(when.timestamp())) for i, when in enumerate(period, 1) if when
        )
        body += _field(3 if impact else 1, span)
    return _field(5, body)


# --- the timetable it amends --------------------------------------------------------------


def _slice(**feed: Any) -> TimetableSlice:
    at = lambda h, m: h * 3600 + m * 60  # noqa: E731
    return TimetableSlice(
        feeds={
            "t": SliceFeed(
                **{
                    "feed": "t",
                    "version": "72",
                    "calendar_start": date(2026, 8, 10),
                    "calendar_end": date(2027, 1, 10),
                    "timezone": "America/Los_Angeles",
                    "realtime_trips": TRIPS,
                    "realtime_alerts": ALERTS,
                    **feed,
                }
            )
        },
        stops={"t:P1": SliceStop(station="t:EMBR", name="Embarcadero", lat=37.79, lon=-122.39)},
        services={
            "t:SAT": SliceService(days="0000010", start=date(2026, 8, 10), end=date(2027, 1, 10))
        },
        patterns=[("Red", "subway", "Millbrae")],
        # Out of order on purpose: the writer sorts departures, and the trips move with them.
        departures=[
            ("t:P1", "t:SAT", at(19, 8), 0),
            ("t:P1", "t:SAT", at(18, 28), 0),
            ("t:P1", "t:SAT", at(18, 48), 0),
        ],
        trips=["C", "A", "B"],
        routes={"t:7": "Red"},
    )


class _Agency:
    """A feed by URL, and how often each was asked for."""

    def __init__(self, **bodies: bytes) -> None:
        self.bodies = {TRIPS: bodies.get("trips", _feed()), ALERTS: bodies.get("alerts", _feed())}
        self.asked: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.asked.append(url)
        return self.bodies[url]


def _board(
    tmp_path: Path,
    agency: Any,
    at: datetime = HERE,
    *,
    now: datetime = NOW,
    offline: bool = False,
    **feed: Any,
) -> Any:
    write_slice(_slice(**feed), tmp_path / SLICE_FILE)
    live = LiveTransit(SqliteCache(offline=offline), Budget(), now=lambda: now, get=agency)
    return FileTimetable(tmp_path, live=live).board("t:P1", at, utc_offset_hours=OFFSET)


def test_a_predicted_departure_replaces_the_scheduled_one(tmp_path: Path) -> None:
    late = datetime(2026, 9, 13, 1, 34, tzinfo=UTC)
    agency = _Agency(
        trips=_feed(_update("A", _stop("P1", time=late)), _update("B", _stop("P1", delay=-60)))
    )
    board = _board(tmp_path, agency)
    (line,) = board.lines
    assert [f"{t:%H:%M}" for t in line.next] == ["18:34", "18:47", "19:08"]
    assert line.late_min == [6.0, -1.0, None], "the third is still the schedule's"
    assert board.live_at == NOW
    assert board.summary().startswith("live: Red to Millbrae 18:34 (+6 min), 18:47 (-1 min), 19:08")


def test_a_cancelled_trip_is_taken_off_the_board_and_named(tmp_path: Path) -> None:
    skipped = _field(4, "P1") + _field(5, 1)
    agency = _Agency(trips=_feed(_update("A", relation=3), _update("B", skipped)))
    board = _board(tmp_path, agency)
    assert [f"{t:%H:%M}" for t in board.lines[0].next] == ["19:08"]
    assert board.cancelled == ["18:28 Red to Millbrae", "18:48 Red to Millbrae"]
    assert "cancelled: 18:28 Red to Millbrae" in board.summary()


def test_an_update_for_another_day_amends_nothing_and_is_not_called_live(tmp_path: Path) -> None:
    """The same trip id runs every Saturday, and a feed may hold tomorrow's."""
    agency = _Agency(trips=_feed(_update("A", _stop("P1", delay=600), day="20260919")))
    board = _board(tmp_path, agency)
    assert [f"{t:%H:%M}" for t in board.lines[0].next] == ["18:28", "18:48", "19:08"]
    assert board.live_at is None and "names none of these" in board.live_reason


@pytest.mark.parametrize("ahead", [timedelta(days=7), timedelta(days=-7)])
def test_a_run_on_another_day_never_asks_for_predictions(tmp_path: Path, ahead: timedelta) -> None:
    agency = _Agency(trips=_feed(_update("A", _stop("P1", delay=600))))
    board = _board(tmp_path, agency, HERE, now=NOW - ahead)
    assert TRIPS not in agency.asked
    assert board.live_at is None and board.live_reason is None
    assert board.lines[0].late_min == []


def test_offline_asks_for_nothing_live(tmp_path: Path) -> None:
    agency = _Agency()
    board = _board(tmp_path, agency, offline=True)
    assert agency.asked == [] and board.checked and board.live_reason is None


def test_a_plan_made_again_offline_has_the_live_departures_it_had(tmp_path: Path) -> None:
    """They were left out, so a stop that was closed that evening was served in the replay, and
    the way out of the run went by it (ADR 0116)."""
    skipped = _update("A", _field(4, "P1") + _field(5, 1))
    agency = _Agency(
        trips=_feed(skipped, _update("B", _stop("P1", delay=300))),
        alerts=_feed(_alert("Trains are not stopping at Embarcadero tonight", stop="P1")),
    )
    write_slice(_slice(), tmp_path / SLICE_FILE)

    def board(cache: SqliteCache) -> Any:
        live = LiveTransit(cache, Budget(), now=lambda: NOW, get=agency)
        return FileTimetable(tmp_path, live=live).board("t:P1", HERE, utc_offset_hours=OFFSET)

    with SqliteCache(tmp_path / "c.sqlite") as cache:
        cache.tape = Tape()
        made, kept = board(cache), cache.tape.to_keep()
    asked = list(agency.asked)
    assert made.live_at == NOW and made.cancelled and made.alerts
    with SqliteCache(tmp_path / "c.sqlite", offline=True) as cache:
        cache.own, cache.tape = True, Tape(kept)
        assert board(cache) == made
        assert cache.tape.missing is None and agency.asked == asked
        # With no plan to follow, nobody was asked, and that is not the same as no news.
        cache.tape = None
        alone = board(cache)
    assert alone.live_reason == NOT_ASKED and alone.alerts == [] and alone.cancelled == []


@pytest.mark.parametrize(
    ("own", "now", "says"),
    [(True, NOW, True), (False, NOW, False), (True, NOW - timedelta(days=30), False)],
    ids=["own", "recording", "too far ahead"],
)
def test_offline_the_sheet_says_nobody_was_asked_for_live_alerts(
    tmp_path: Path, own: bool, now: datetime, says: bool
) -> None:
    write_slice(_slice(), tmp_path / SLICE_FILE)
    with SqliteCache(offline=True) as cache:
        cache.own = own
        live = LiveTransit(cache, Budget(), now=lambda: now, get=_Agency())
        board = FileTimetable(tmp_path, live=live).board("t:P1", HERE, utc_offset_hours=OFFSET)
    result = ScorerResult(name="transit_access", version="1", departures=[board])
    record_departures(result, "departures")
    read = [entry for entry in result.coverage if entry.source == TIMETABLE_SOURCE]
    live_ones = [entry for entry in result.coverage if entry.source == LIVE_SOURCE]
    assert [entry.checked for entry in read] == [True], "the timetable itself was read"
    assert NOT_ASKED not in str(read[0].reason)
    assert [(e.checked, e.reason) for e in live_ones] == ([(False, NOT_ASKED)] if says else [])


def test_one_plan_is_of_one_moment(tmp_path: Path) -> None:
    """The feeds' answers are kept by the minute, and a plan is three of them."""
    from longrun.runtime import live_transit

    budget = Budget(tape=Tape())
    live = live_transit(SqliteCache(), budget)
    first = live.now()
    assert live.now() == first
    assert budget.tape is not None
    again = live_transit(SqliteCache(offline=True), Budget(tape=Tape(budget.tape.to_keep())))
    assert again.now() == first


def test_one_plan_asks_a_feed_once_a_minute(tmp_path: Path) -> None:
    write_slice(_slice(), tmp_path / SLICE_FILE)
    agency, clock = _Agency(trips=_feed(_update("A", _stop("P1", delay=60)))), [NOW]
    live = LiveTransit(SqliteCache(), Budget(), now=lambda: clock[0], get=agency)
    timetable = FileTimetable(tmp_path, live=live)
    for minutes in (0, 5):
        timetable.board("t:P1", HERE + timedelta(minutes=minutes), utc_offset_hours=OFFSET)
    assert agency.asked.count(TRIPS) == 1
    clock[0] += timedelta(minutes=1)
    timetable.board("t:P1", HERE, utc_offset_hours=OFFSET)
    assert agency.asked.count(TRIPS) == 2, "a minute-old prediction is not reused"


def test_boards_of_other_stops_share_one_download_of_a_feed(tmp_path: Path) -> None:
    """A region reads each stop's timetable by itself, so each board asked about other stops than
    the last and downloaded the whole feed again: 41 times in a 21 km plan of Boston (ADR 0154)."""
    said = _alert("No trains from here", stop="P1")
    agency = _Agency(trips=_feed(_update("A", _stop("P1", delay=60))), alerts=_feed(said))
    clock, budget, cache = [NOW], Budget(), SqliteCache()
    live = LiveTransit(cache, budget, now=lambda: clock[0], get=agency)
    assert live.trips(TRIPS, ["P1"]).trips and not live.trips(TRIPS, ["P2"]).trips
    assert live.alerts(ALERTS, ["P1"], [])[0] and live.alerts(ALERTS, ["P2"], []) == ([], None)
    assert sorted(agency.asked) == sorted([TRIPS, ALERTS]) and budget.api_calls_used == 2
    assert len(cache.keys()) == 4, "what is kept is still by what was asked"
    clock[0] += timedelta(minutes=1)
    live.alerts(ALERTS, ["P3"], [])
    assert agency.asked.count(ALERTS) == 2 and budget.api_calls_used == 3


@pytest.mark.parametrize(
    ("body", "why"),
    [
        (b"<html>Down for maintenance</html>", "did not answer with GTFS-realtime"),
        (b"", "did not answer with GTFS-realtime"),
        (_feed(_update("A", _stop("P1", delay=60)))[:-3], "did not answer with GTFS-realtime"),
        (_feed(_update("A", _stop("P1", delay=60)), at=NOW - timedelta(hours=1)), "last written"),
    ],
)
def test_a_feed_that_is_not_live_leaves_the_schedule_and_says_why(
    tmp_path: Path, body: bytes, why: str
) -> None:
    board = _board(tmp_path, _Agency(trips=body))
    assert board.checked and [f"{t:%H:%M}" for t in board.lines[0].next][0] == "18:28"
    assert why in board.live_reason and board.live_at is None


def test_a_dead_feed_and_a_spent_budget_never_fail_the_board(tmp_path: Path) -> None:
    def dead(url: str) -> bytes:
        raise OSError("unreachable")

    assert "did not answer: OSError" in _board(tmp_path, dead).live_reason
    write_slice(_slice(), tmp_path / SLICE_FILE)
    live = LiveTransit(SqliteCache(), Budget(api_calls_max=0), now=lambda: NOW, get=_Agency())
    board = FileTimetable(tmp_path, live=live).board("t:P1", HERE, utc_offset_hours=OFFSET)
    assert board.checked and "budget" in board.live_reason


def test_a_slice_with_no_trips_says_to_freeze_it_again(tmp_path: Path) -> None:
    bare = _slice().model_copy(update={"trips": []})
    write_slice(bare, tmp_path / SLICE_FILE)
    assert '"trips"' not in (tmp_path / SLICE_FILE).read_text(encoding="utf-8")
    agency = _Agency()
    live = LiveTransit(SqliteCache(), now=lambda: NOW, get=agency)
    board = FileTimetable(tmp_path, live=live).board("t:P1", HERE, utc_offset_hours=OFFSET)
    assert "freeze it again" in board.live_reason and TRIPS not in agency.asked


# --- alerts -------------------------------------------------------------------------------


def _hours(n: float) -> datetime:
    return NOW + timedelta(hours=n)


def test_planned_work_is_read_days_ahead_and_only_for_its_dates(tmp_path: Path) -> None:
    work = _alert("No Red Line service this weekend", route="7", period=(_hours(-20), _hours(20)))
    agency = _Agency(alerts=_feed(work, at=NOW - timedelta(days=5)))
    board = _board(tmp_path, agency, now=NOW - timedelta(days=5))
    (alert,) = board.alerts
    assert (alert.effect, f"{alert.until:%a %H:%M}") == ("no service", "Sun 14:20")
    assert "alert: No Red Line service this weekend" in board.summary()

    over = _board(tmp_path, agency, HERE + timedelta(days=7), now=NOW)
    assert over.alerts == []


def test_todays_open_ended_alert_is_not_carried_to_another_day(tmp_path: Path) -> None:
    agency = _Agency(alerts=_feed(_alert("Delays at Embarcadero", stop="P1")))
    assert [a.header for a in _board(tmp_path, agency).alerts] == ["Delays at Embarcadero"]
    assert _board(tmp_path, agency, now=NOW - timedelta(days=3)).alerts == []


def test_an_alert_about_somewhere_else_or_a_lift_is_left_out(tmp_path: Path) -> None:
    agency = _Agency(
        alerts=_feed(
            _alert("Another line", route="99"),
            _alert("Another stop", stop="P9"),
            _alert("Elevator out", stop="P1", effect=11),
            _alert("At the station", stop="EMBR", effect=4),
            _alert("The whole agency", effect=8),
        )
    )
    assert [a.header for a in _board(tmp_path, agency).alerts] == [
        "At the station",
        "The whole agency",
    ]


def test_an_impact_period_is_preferred_and_an_alert_on_both_needs_both() -> None:
    late = _alert("Later", stop="P1", period=(_hours(5), None), impact=True)
    both = _alert("Both", route="7", stop="P1")
    found = decode_alerts(_feed(late, both), ["P1", "P2"], ["7"])["alerts"]
    assert found[0]["periods"] == [[int(_hours(5).timestamp()), None]]
    span: dict[str, Any] = {"now": NOW, "offset_hours": OFFSET}
    headers = [
        a.header for a in alerts_during(found, NOW, _hours(2), stops={"P2"}, routes={"7"}, **span)
    ]
    assert headers == []


def test_a_header_with_no_news_in_it_gives_way_to_the_description() -> None:
    """BART heads every alert "BART.gov Alert"."""
    news = "10-minute delay at Daly City"
    body = _field(5, _field(1, "BART")) + _field(10, _field(1, _field(1, "BART.gov Alert")))
    body += _field(11, _field(1, _field(1, news)))
    (alert,) = decode_alerts(_feed(_field(5, body)), [], [])["alerts"]
    assert alert["header"] == news


def test_a_message_that_is_not_gtfs_realtime_is_refused() -> None:
    for body in (b"\x08", b"\x0a\xff", b"\x0b\x01", _field(1, "")):
        with pytest.raises(NotAFeed):
            decode_trips(body, ["P1"])


# --- an update that names no service day ---------------------------------------------------


def _daily_board(tmp_path: Path, *entities: bytes) -> Any:
    daily = _slice()
    daily.services["t:SAT"] = daily.services["t:SAT"].model_copy(update={"days": "1111111"})
    write_slice(daily, tmp_path / SLICE_FILE)
    live = LiveTransit(
        SqliteCache(), Budget(), now=lambda: NOW, get=_Agency(trips=_feed(*entities))
    )
    return FileTimetable(tmp_path, live=live).board("t:P1", HERE, utc_offset_hours=OFFSET)


def test_an_undated_update_is_about_one_run_and_not_three(tmp_path: Path) -> None:
    """All of BART's updates leave `start_date` out. The board holds yesterday's, today's and
    tomorrow's runs of a trip, and each took today's prediction."""
    predicted = datetime(2026, 9, 13, 1, 34, tzinfo=UTC)
    (line,) = _daily_board(tmp_path, _update("A", _stop("P1", time=predicted), day="")).lines
    assert [f"{t:%H:%M}" for t in line.next] == ["18:34", "18:48", "19:08"]
    assert line.late_min == [6.0, None, None]


def test_an_undated_delay_or_cancellation_is_about_the_run_nearest_now(tmp_path: Path) -> None:
    board = _daily_board(
        tmp_path, _update("A", _stop("P1", delay=300), day=""), _update("B", relation=3, day="")
    )
    (line,) = board.lines
    assert [f"{t:%H:%M}" for t in line.next] == ["18:33", "19:08"]
    assert board.cancelled == ["18:48 Red to Millbrae"]


def test_an_undated_update_about_a_run_that_is_not_here_amends_nothing(tmp_path: Path) -> None:
    morning = datetime(2026, 9, 13, 15, 0, tzinfo=UTC)
    board = _daily_board(tmp_path, _update("A", _stop("P1", time=morning), day=""))
    assert [f"{t:%H:%M}" for t in board.lines[0].next] == ["18:28", "18:48", "19:08"]
    assert board.live_at is None


# --- a feed that is live and not about this timetable ---------------------------------------


def test_a_feed_with_another_timetables_ids_says_so_and_not_that_buses_are_on_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sandy's and Clackamas's live trips are of the vendor's own copy of the timetable. Such a
    feed answers, is fresh, and knows neither the trips nor the stops here."""
    import geopandas as gpd
    from shapely.geometry import Point

    from longrun.tools.base import ToolSettings
    from longrun.tools.server import build_server

    due = datetime(2026, 9, 13, 1, 28, tzinfo=UTC)
    agency = _Agency(
        trips=_feed(_update("1017198", _stop("9001", time=due)), _update("1017199", relation=3)),
        alerts=_feed(_alert("Buses are on detour")),
    )
    monkeypatch.setattr(
        "longrun.runtime.live_transit",
        lambda cache, budget=None, *, offline=False: LiveTransit(
            cache, budget, offline=offline, now=lambda: NOW, get=agency
        ),
    )
    write_slice(_slice(), tmp_path / SLICE_FILE)
    gpd.GeoDataFrame(
        {"stop_key": ["t:P1"], "feed": ["t"], "name": ["Embarcadero"]},
        geometry=[Point(-122.39, 37.79)],
        crs="EPSG:4326",
    ).to_file(tmp_path / "transit_stops.gpkg", driver="GPKG")
    server = build_server(ToolSettings(root=tmp_path))
    tool = next(t for t in server._tool_manager.list_tools() if t.name == "transit_at")

    (board,) = tool.fn(lat=37.79, lon=-122.39, date="2026-09-12", time="18:20")["boards"]
    assert TRIPS in agency.asked
    assert board["live_at"] is None
    assert board["live_reason"] == "the live feed names none of these departures"
    assert board["summary"].startswith("Red to Millbrae 18:28, 18:48, 19:08")
    assert [line["late_min"] for line in board["lines"]] == [[]]
    # An alert for the whole agency needs no id, and is why such a feed is still worth asking.
    assert [alert["header"] for alert in board["alerts"]] == ["Buses are on detour"]


def test_a_bus_that_has_gone_does_not_make_the_ones_after_it_live(tmp_path: Path) -> None:
    """The feed named the 18:28, which the runner had missed. The board said "live: 18:48", a time
    nothing live had been said of."""
    gone = datetime(2026, 9, 13, 1, 30, tzinfo=UTC)
    agency = _Agency(trips=_feed(_update("A", _stop("P1", time=gone))))
    board = _board(tmp_path, agency, HERE + timedelta(minutes=20))
    assert [f"{t:%H:%M}" for t in board.lines[0].next] == ["18:48", "19:08"]
    assert board.live_at is None and "names none of these" in board.live_reason
    assert not board.summary().startswith("live") and board.lines[0].late_min == []


@pytest.mark.parametrize("first", ["on time", "no data", "skipped"])
def test_a_loops_return_to_a_stop_is_not_its_departure(tmp_path: Path, first: str) -> None:
    """Emery Go-Round's 19:00 from MacArthur came back at 19:40, and read as 40 min late."""
    leaves, returns = NOW + timedelta(minutes=8), NOW + timedelta(minutes=48)
    said = {
        "on time": _stop("P1", time=leaves),
        "no data": _field(4, "P1") + _field(5, 2),
        "skipped": _field(4, "P1") + _field(5, 1),
    }[first]
    loop = _update("A", said, _stop("P2", delay=60), _stop("P1", time=returns))
    board = _board(tmp_path, _Agency(trips=_feed(loop)))
    shown = [f"{t:%H:%M}" for t in board.lines[0].next]
    assert "19:08" in shown and all(not late for late in board.lines[0].late_min)
    assert ("18:28" in shown) is (first != "skipped")


def _twice(tmp_path: Path, *stops: bytes, at: datetime = HERE, day: str = "20260912") -> Any:
    """MBTA's 238 at Granite St: one trip that leaves the stop at 18:28, and again at 18:48."""
    twice = _slice().model_copy(update={"trips": ["C", "A", "A"]})
    write_slice(twice, tmp_path / SLICE_FILE)
    agency = _Agency(trips=_feed(_update("A", *stops, day=day)))
    live = LiveTransit(SqliteCache(), Budget(), now=lambda: NOW, get=agency)
    return FileTimetable(tmp_path, live=live).board("t:P1", at, utc_offset_hours=OFFSET)


@pytest.mark.parametrize("day", ["20260912", ""])
def test_a_trip_that_leaves_a_stop_twice_keeps_both(tmp_path: Path, day: str) -> None:
    """One update went to both, so the 22:59 was "-4 min" and at 22:57 nothing left any more."""

    def shown(*stops: bytes) -> list[tuple[str, float | None]]:
        [line] = _twice(tmp_path, *stops, day=day).lines
        return list(
            zip([f"{t:%H:%M}" for t in line.next], line.late_min or [None] * 3, strict=True)
        )

    late, later = NOW + timedelta(minutes=9), NOW + timedelta(minutes=33)
    first, second = _stop("P1", time=late), _stop("P1", time=later)
    both = [("18:29", 1.0), ("18:53", 5.0), ("19:08", None)]
    assert shown(first, second) == both
    assert shown(_field(1, 9) + second, _field(1, 2) + first) == both, "by the order it calls in"
    # Only the second is left once the first has gone.
    assert shown(second) == [("18:28", None), ("18:53", 5.0), ("19:08", None)]
    assert shown(_stop("P1", delay=300)) == [("18:28", None), ("18:53", 5.0), ("19:08", None)]
    assert (
        _twice(tmp_path, first, second, at=HERE + timedelta(minutes=20)).lines[0].next[0].minute
        == 53
    )
    skipped = _twice(tmp_path, _field(4, "P1") + _field(5, 1), second, day=day)
    assert [f"{t:%H:%M}" for t in skipped.lines[0].next] == ["18:53", "19:08"]
    assert len(skipped.cancelled) == 1


def test_alerts_nobody_read_are_said_beside_trips_that_say_nothing(tmp_path: Path) -> None:
    def down(url: str) -> bytes:
        if url == ALERTS:
            raise OSError("gone")
        return _feed()

    said = _board(tmp_path, down).live_reason
    assert "names none of these departures; service alerts: " in said


def test_the_regions_ask_every_keyless_feed_whose_ids_are_the_timetables() -> None:
    """Scope 7.7, "GTFS-RT where published". Which publish, and which are left out and why, is
    ADR 0079's addendum."""
    from urllib.parse import parse_qs, urlsplit

    from longrun.regions.build import RegionSpec

    regions = Path(__file__).resolve().parents[2] / "deploy" / "regions"
    feeds = {
        name: source
        for path in regions.glob("*.yaml")
        if path.name != "routers.yaml"
        for name, source in RegionSpec.load(path).gtfs.items()
    }
    alerted = {name for name, source in feeds.items() if source.realtime_alerts}
    predicted = {name for name, source in feeds.items() if source.realtime_trips}
    assert predicted == {
        "bart",
        "mbta",
        "santa-cruz-metro",
        "emery-go-round",
        "mountain-view-community",
        "smart-wilsonville",
    }
    # Live trips with another timetable's ids, one with none to ask for without a key, and two
    # that run loops.
    assert alerted - predicted == {
        "clackamas-county",
        "sandy-area-metro",
        "washington-park-shuttle",
        "mvgo",
        "yamhill-county-transit",
    }
    assert predicted <= alerted
    for name in alerted:
        for url in filter(None, (feeds[name].realtime_trips, feeds[name].realtime_alerts)):
            parts = urlsplit(url)
            assert parts.scheme == "https" and parts.username is None, name
            assert set(parse_qs(parts.query)) <= {"types"}, f"{name} is asked with a key"
