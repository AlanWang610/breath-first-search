"""A departure board, read from a frozen timetable at the time a runner reaches the stop (M26.6).

Every board is an answer with a reason, so every reason has a case here: the eight a board
cannot be read for, the two that are confident non-departures, and the one that is a caveat
on a real answer. The slices are hand-built and small enough to reason about entirely;
the real BART one is pinned by the goldens that carry it.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from longrun.core.data.base import Timetable
from longrun.core.data.timetable import (
    HORIZON_MIN,
    SLICE_FILE,
    FileTimetable,
    SliceFeed,
    SliceService,
    SliceStop,
    TimetableSlice,
    read_slice,
    write_slice,
)
from longrun.core.models.transit import DepartureBoard

PACIFIC_DAYLIGHT = -7.0

#: 2026-09-12 is a Saturday, 2026-09-07 Labor Day (a Monday), 2026-09-14 a Monday.
SATURDAY = date(2026, 9, 12)


def _slice(**override: object) -> TimetableSlice:
    """BART-shaped: two platforms under one station, a bus stop across the street, a stop
    a kilometre away. Saturday and weekday services, Labor Day removed from the weekday."""
    feed = SliceFeed(
        feed="t",
        version="72",
        declared_start=date(2026, 1, 12),
        declared_end=date(2026, 8, 30),
        calendar_start=date(2026, 8, 10),
        calendar_end=date(2027, 1, 10),
        timezone="America/Los_Angeles",
        untimed_rows=0,
    )
    values: dict[str, object] = {
        "feeds": {"t": feed},
        "stops": {
            "t:P1": SliceStop(station="t:EMBR", name="Embarcadero", lat=37.7930, lon=-122.3970),
            "t:P2": SliceStop(station="t:EMBR", name="Embarcadero", lat=37.7931, lon=-122.3971),
            "t:BUS": SliceStop(station="t:BUS", name="Market St", lat=37.7935, lon=-122.3965),
            "t:FAR": SliceStop(station="t:FAR", name="Far Stop", lat=37.8030, lon=-122.3970),
        },
        "services": {
            "t:SAT": SliceService(days="0000010", start=date(2026, 8, 10), end=date(2027, 1, 10)),
            "t:WK": SliceService(days="1111100", start=date(2026, 8, 10), end=date(2027, 1, 10)),
        },
        "exceptions": [("t:WK", date(2026, 9, 7), False)],
        "patterns": [
            ("Red-S", "subway", "Millbrae"),
            ("Blue-S", "subway", "Dublin"),
            ("14", "bus", "Daly City"),
        ],
        "departures": [
            ("t:P1", "t:SAT", 18 * 3600 + 28 * 60, 0),
            ("t:P1", "t:SAT", 18 * 3600 + 48 * 60, 0),
            ("t:P1", "t:SAT", 19 * 3600 + 8 * 60, 0),
            ("t:P1", "t:SAT", 19 * 3600 + 28 * 60, 0),
            ("t:P1", "t:SAT", 20 * 3600 + 8 * 60, 0),
            ("t:P2", "t:SAT", 18 * 3600 + 32 * 60, 1),
            ("t:P2", "t:SAT", 24 * 3600 + 57 * 60, 1),
            ("t:BUS", "t:SAT", 18 * 3600 + 15 * 60, 2),
            ("t:P1", "t:WK", 7 * 3600, 0),
            ("t:FAR", "t:SAT", 18 * 3600 + 30 * 60, 0),
        ],
    }
    values.update(override)
    return TimetableSlice.model_validate(values)


def _timetable(tmp_path: Path, timetable: TimetableSlice | None = None) -> FileTimetable:
    tmp_path.mkdir(exist_ok=True)
    write_slice(timetable or _slice(), tmp_path / SLICE_FILE)
    return FileTimetable(tmp_path)


def _board(tmp_path: Path, at: datetime, stop: str = "t:P1", **override: object):  # type: ignore[no-untyped-def]
    offset = override.pop("offset", PACIFIC_DAYLIGHT)
    return _timetable(tmp_path, _slice(**override) if override else None).board(
        stop,
        at,
        utc_offset_hours=offset,  # type: ignore[arg-type]
    )


# --- a board that answers -------------------------------------------------------------


def test_the_next_departures_at_a_station_cover_its_platforms_and_the_stop_across_the_street(
    tmp_path: Path,
) -> None:
    """bay-urban's finish: the runner reaches Embarcadero about 18:09 on a Saturday."""
    board = _board(tmp_path, datetime(2026, 9, 12, 18, 9))

    assert board.checked and board.reason_code is None
    assert board.station == "Embarcadero"
    assert [(line.route, [f"{t:%H:%M}" for t in line.next]) for line in board.lines] == [
        ("14", ["18:15"]),
        ("Red-S", ["18:28", "18:48", "19:08"]),
        ("Blue-S", ["18:32"]),
    ]
    assert board.next_in_min == 6.0
    assert "t:FAR" not in {line.route for line in board.lines}, "a kilometre is not a cluster"


def test_a_line_says_when_its_last_train_tonight_is_including_after_midnight(
    tmp_path: Path,
) -> None:
    lines = {line.route: line for line in _board(tmp_path, datetime(2026, 9, 12, 18, 9)).lines}

    assert lines["Red-S"].last == datetime(2026, 9, 12, 20, 8)
    assert lines["Blue-S"].last == datetime(2026, 9, 13, 0, 57), "24:57 is tonight's 00:57"


def test_yesterdays_service_runs_past_midnight_into_today(tmp_path: Path) -> None:
    """At 00:30 on Sunday the Saturday service's 24:57 is still to come."""
    board = _board(tmp_path, datetime(2026, 9, 13, 0, 30))

    assert board.checked
    assert [(line.route, f"{line.next[0]:%H:%M}") for line in board.lines] == [("Blue-S", "00:57")]


def test_after_midnight_tonight_is_the_night_under_way(tmp_path: Path) -> None:
    """At 00:30 on Sunday the last train tonight is the 00:57, and not Sunday's own 23:57. A
    runner who trusted that one missed the train that was there."""
    services = dict(_slice().services)
    services["t:SUN"] = SliceService(days="0000001", start=date(2026, 8, 10), end=date(2027, 1, 10))
    departures = [
        ("t:P2", "t:SAT", 24 * 3600 + 57 * 60, 1),
        ("t:P2", "t:SUN", 23 * 3600 + 57 * 60, 1),
    ]
    night = {"services": services, "departures": departures}
    (line,) = _board(tmp_path, datetime(2026, 9, 13, 0, 30), **night).lines
    assert line.last == datetime(2026, 9, 13, 0, 57)
    (line,) = _board(tmp_path, datetime(2026, 9, 13, 22, 30), **night).lines
    assert line.last == datetime(2026, 9, 13, 23, 57)


def test_a_date_outside_the_declared_window_is_read_from_the_calendar_and_says_so(
    tmp_path: Path,
) -> None:
    """ADR 0065: BART v72 declares an end of 2026-08-30 and its calendar runs to 2027-01-10."""
    board = _board(tmp_path, datetime(2026, 9, 12, 18, 9))

    assert board.caveat is not None and "declares, 2026-01-12 to 2026-08-30" in board.caveat
    assert board.vintage == "gtfs-t@72"
    assert board.summary().endswith(f"({board.caveat})")


# --- a board that answers with a non-departure ------------------------------------------


def test_a_removed_date_is_a_day_with_no_service(tmp_path: Path) -> None:
    """Labor Day removes the weekday service; the per-stop summary could not have said so."""
    board = _board(tmp_path, datetime(2026, 9, 7, 6, 30))

    assert board.checked and board.reason_code == "no_service_on_date"
    assert board.reason == "nothing runs at Embarcadero on Mon 2026-09-07"
    assert board.first_after == datetime(2026, 9, 8, 7, 0), "and when the next train is"


def test_service_beyond_the_horizon_is_an_empty_board_that_says_when(tmp_path: Path) -> None:
    board = _board(tmp_path, datetime(2026, 9, 12, 9, 0))

    assert board.checked and board.reason_code == "nothing_within_horizon"
    assert board.lines == []
    assert board.first_after == datetime(2026, 9, 12, 18, 15)
    assert "next Sat 18:15" in board.summary()


# --- a board that cannot be read ---------------------------------------------------------


def test_no_slice_is_no_timetable(tmp_path: Path) -> None:
    board = FileTimetable(tmp_path).board(
        "t:P1", datetime(2026, 9, 12, 18, 9), utc_offset_hours=PACIFIC_DAYLIGHT
    )
    assert (board.checked, board.reason_code) == (False, "no_timetable")
    assert FileTimetable(tmp_path).has_timetable() is False


def test_a_stop_of_a_feed_the_slice_lacks_and_a_stop_it_lacks_are_different(
    tmp_path: Path,
) -> None:
    at = datetime(2026, 9, 12, 18, 9)
    assert _board(tmp_path, at, stop="other:S1").reason_code == "feed_not_in_timetable"
    assert _board(tmp_path, at, stop="t:NOPE").reason_code == "stop_not_in_timetable"


def _shared_pole(**theirs: Any) -> dict[str, Any]:
    """Another agency's stop at the bus stop of `_slice`, with a Monday service of its own."""
    base = _slice()
    feed = base.feeds["t"].model_copy(update={"feed": "city", **theirs})
    pole = SliceStop(station="city:POLE", name="Market St (city)", lat=37.7935, lon=-122.3965)
    return {
        "feeds": {**base.feeds, "city": feed},
        "stops": {**base.stops, "city:POLE": pole},
        "services": {
            **base.services,
            "city:WK": SliceService(
                days="1000000", start=feed.calendar_start, end=feed.calendar_end
            ),
        },
        "departures": [*base.departures, ("city:POLE", "city:WK", 18 * 3600 + 28 * 60, 2)],
    }


def test_a_pole_two_agencies_share_has_the_buses_of_both(tmp_path: Path) -> None:
    """Review #145: "nothing runs" at a stop of 153 departures, from the agency with six."""
    monday = datetime(2026, 9, 14, 18, 20)
    alone = _board(tmp_path / "a", monday, stop="t:BUS")
    assert alone.checked and not alone.lines
    board = _board(tmp_path / "b", monday, stop="t:BUS", **_shared_pole())
    assert (board.stop_key, board.asked_key) == ("city:POLE", "t:BUS") and [
        f"{t:%H:%M}" for t in board.lines[0].next
    ] == ["18:28"]
    # Too late for that bus: it ran today, so it is not "nothing runs on Monday".
    late = _board(tmp_path / "c", datetime(2026, 9, 14, 19, 0), stop="t:BUS", **_shared_pole())
    assert late.checked and not late.lines and late.reason_code == "nothing_within_horizon"


def test_nothing_is_not_said_to_run_while_another_agency_there_is_not_known(
    tmp_path: Path,
) -> None:
    begins = {"calendar_start": date(2026, 10, 1), "declared_start": date(2026, 10, 1)}
    monday, shared = datetime(2026, 9, 14, 18, 20), _shared_pole(**begins)
    board = _board(tmp_path, monday, stop="t:BUS", **shared)
    assert not board.checked and board.reason_code == "date_outside_calendar"
    assert "2026-10-01" in (board.reason or "")
    # What the asked agency has is said, whatever is known of the other.
    saturday = _board(tmp_path, datetime(2026, 9, 12, 18, 0), stop="t:BUS", **shared)
    assert saturday.checked and saturday.stop_key == "t:BUS" and saturday.lines

    from types import SimpleNamespace

    from longrun.core.scorers.transit import served_at

    ctx: Any = SimpleNamespace(timetable=None)
    served, why = served_at(ctx, {"stop_key": "t:BUS"}, monday, board, 37.79, -122.39)
    assert served is None and why == board.reason


def test_a_board_says_which_agency_at_the_pole_is_not_on_it(tmp_path: Path) -> None:
    """Acceptance #156: Kansas City's Union Station showed Johnson County's two buses and not a
    word of the city's own thirty, whose calendar began a week later."""
    shared = _shared_pole()
    begins = {"calendar_start": date(2026, 10, 1), "declared_start": date(2026, 10, 1)}
    shared["feeds"]["t"] = shared["feeds"]["t"].model_copy(update=begins)
    board = _board(tmp_path, datetime(2026, 9, 14, 18, 20), stop="t:BUS", **shared)
    assert board.checked and board.stop_key == "city:POLE" and board.lines
    (why,) = board.not_read
    assert "2026-10-01" in why and f"not on this board: {why}" in board.notes()


def test_every_agency_near_a_point_has_its_nearest_stop(tmp_path: Path) -> None:
    """Four bus stops filled the list, and the railway under them was not on it."""
    from types import SimpleNamespace

    import geopandas as gpd
    from shapely.geometry import Point

    from longrun.core.data.timetable import boards_near

    keys = [*(f"bus:{i}" for i in range(6)), "rail:1", "rail:2", "rail:shared"]
    at = [*(0.0001 * i for i in range(6)), 0.001, 0.0011, 0.0012]
    frame = gpd.GeoDataFrame({"stop_key": keys}, geometry=[Point(-122.4, 37.79 + d) for d in at])

    def board(key: str, arrive: datetime, **_: Any) -> DepartureBoard:
        silent = ["rail's calendar begins later"] if key == "rail:1" else []
        return DepartureBoard(
            stop_key=key,
            station="bus:0" if key == "rail:1" else key,
            arrive_at=arrive,
            checked=True,
            not_read=silent,
        )

    layers: Any = SimpleNamespace(points_in_corridor=lambda *_, **__: frame)
    found = boards_near(
        layers,
        SimpleNamespace(board=board, leaving=lambda *_, **__: {}),
        37.79,
        -122.4,
        datetime(2026, 9, 14, 8),
        limit=4,
    )
    assert [b.stop_key for b, _ in found] == ["bus:0", "bus:1", "bus:2", "bus:3"]
    # The rail stop is of the same station as the first: what its board could not read is kept.
    assert found[0][0].not_read == ["rail's calendar begins later"]


def test_a_stop_with_departures_past_the_nearest_five_is_listed_when_they_have_none() -> None:
    """`limit` is how many are listed, and not how far anybody looked (ADR 0146)."""
    from types import SimpleNamespace

    import geopandas as gpd
    from shapely.geometry import Point

    from longrun.core.data.timetable import StopTimes, boards_near
    from longrun.core.models.transit import BoardLine

    keys = [f"bus:{i}" for i in range(9)]
    at = [Point(-122.4, 37.79 + 0.0005 * i) for i in range(9)]
    frame = gpd.GeoDataFrame({"stop_key": keys}, geometry=at)
    eight = datetime(2026, 9, 14, 8)
    runs = {"bus:6", "bus:7"}
    questions: list[list[str]] = []

    def board(key: str, arrive: datetime, **_: Any) -> DepartureBoard:
        lines = (
            [BoardLine(route="1", mode="bus", headsign="", next=[arrive])] if key in runs else []
        )
        return DepartureBoard(
            stop_key=key, station=key, arrive_at=arrive, checked=True, lines=lines
        )

    def leaving(stops: Any, *_: Any, **__: Any) -> dict[str, StopTimes]:
        questions.append(list(stops))
        later = [eight + timedelta(minutes=30)]
        return {key: StopTimes(later if key in runs else []) for key in stops}

    layers: Any = SimpleNamespace(points_in_corridor=lambda *_, **__: frame)
    timetable = SimpleNamespace(board=board, leaving=leaving)
    found = boards_near(layers, timetable, 37.79, -122.4, eight)
    assert [b.stop_key for b, _ in found] == [*keys[:5], "bus:6"]
    assert questions == [keys[5:]], "in one question"
    # Not where one of the five has something: there the list is the nearest five, as it was.
    runs.add("bus:2")
    assert [b.stop_key for b, _ in boards_near(layers, timetable, 37.79, -122.4, eight)] == keys[:5]
    assert len(questions) == 1


@pytest.mark.parametrize(
    ("last", "said"), [((23, 48), "last tonight 23:48"), ((8, 48), "last today 08:48")]
)
def test_a_last_bus_in_the_morning_is_not_tonights(last: tuple[int, int], said: str) -> None:
    from longrun.core.models.transit import BoardLine, last_said

    line = BoardLine(
        route="520", mode="bus", headsign="", next=[], last=datetime(2026, 12, 28, *last)
    )
    assert last_said(line) == said


def test_a_line_that_runs_all_night_has_no_last_bus() -> None:
    from longrun.core.models.transit import BoardLine, last_said

    times = [datetime(2027, 1, 12, 3, 50), datetime(2027, 1, 12, 4, 20)]
    line = BoardLine(route="38", mode="bus", headsign="", next=times, last=times[0])
    assert last_said(line) == ""


def test_a_date_past_the_calendar_is_unread_and_names_the_window(tmp_path: Path) -> None:
    """boston-winter's case: a January route read against a fall timetable."""
    # January is Pacific *Standard* time: a summer offset here would be a clock mismatch.
    board = _board(tmp_path, datetime(2026, 1, 15, 17, 0), offset=-8.0)

    assert (board.checked, board.reason_code) == (False, "date_outside_calendar")
    assert "runs 2026-08-10 to 2027-01-10, and 2026-01-15 is outside it" in (board.reason or "")


def _new_year(ends: date = date(2026, 12, 31), begins: date = date(2026, 8, 10)) -> dict[str, Any]:
    """Johnson County's buses in Kansas City's feed: route 510 has dates to 15 January and the rest
    end with the year, so the feed's calendar covers a 4 January that only 510 is published for."""
    feed = (
        _slice()
        .feeds["t"]
        .model_copy(
            update={"declared_start": None, "declared_end": None, "calendar_end": date(2027, 1, 15)}
        )
    )
    return {
        "feeds": {"t": feed},
        "services": {
            "t:LOCAL": SliceService(days="1111100", start=begins, end=ends),
            "t:LONG": SliceService(days="1111100", start=date(2026, 8, 10), end=date(2027, 1, 15)),
        },
        "exceptions": [("t:LONG", date(2027, 1, 1), False)],
        "patterns": [("401", "bus", "Lenexa"), ("510", "bus", "Downtown")],
        "departures": [
            ("t:P1", "t:LOCAL", 18 * 3600, 0),
            ("t:FAR", "t:LOCAL", 18 * 3600, 0),
            ("t:FAR", "t:LONG", 18 * 3600 + 1800, 1),
        ],
    }


NEW_YEAR = datetime(2027, 1, 4, 17, 30)


def test_a_stop_whose_every_service_has_ended_is_not_known(tmp_path: Path) -> None:
    """Lenexa City Center on 4 January said "nothing runs", of a timetable nobody has published."""
    values = _new_year()
    board = _board(tmp_path, NEW_YEAR, offset=-8.0, **values)
    assert (board.checked, board.reason_code) == (False, "date_outside_calendar")
    assert board.station == "Embarcadero" and board.vintage == "gtfs-t@72"
    assert "services at this stop ended 2026-12-31, before 2027-01-04" in (board.reason or "")

    times = _leaving(tmp_path, NEW_YEAR, offset=-8.0, **values)
    assert times is not None and times.served(NEW_YEAR) is None
    assert times.why(NEW_YEAR) == board.reason

    # In the year it is published for, a Sunday is still a day nothing runs.
    sunday = datetime(2026, 12, 27, 17, 30)
    assert _board(tmp_path, sunday, offset=-8.0, **values).reason_code == "no_service_on_date"


def test_a_stop_with_one_route_ended_gives_the_others_times_and_says_so(tmp_path: Path) -> None:
    values = _new_year()
    board = _board(tmp_path, NEW_YEAR, stop="t:FAR", offset=-8.0, **values)
    assert board.checked and [line.route for line in board.lines] == ["510"]
    assert board.caveat == "no times after 2026-12-31 for 401"
    before = _board(tmp_path, datetime(2026, 12, 28, 17, 30), stop="t:FAR", offset=-8.0, **values)
    assert before.caveat is None and len(before.lines) == 2

    # New Year's Day is taken from the 510, which is published on both sides of it.
    holiday = datetime(2027, 1, 1, 17, 30)
    none = _board(tmp_path, holiday, stop="t:FAR", offset=-8.0, **values)
    assert (none.checked, none.reason_code) == (True, "no_service_on_date")
    times = _leaving(tmp_path, holiday, "t:FAR", offset=-8.0, **values)
    assert times is not None and times.served(holiday) is False


def test_a_stop_whose_services_have_not_begun_is_not_known(tmp_path: Path) -> None:
    values = _new_year(ends=date(2027, 4, 30), begins=date(2027, 1, 11))
    board = _board(tmp_path, NEW_YEAR, offset=-8.0, **values)
    assert (board.checked, board.reason_code) == (False, "date_outside_calendar")
    assert "services at this stop begin 2027-01-11, after 2027-01-04" in (board.reason or "")
    times = _leaving(tmp_path, NEW_YEAR, offset=-8.0, **values)
    assert times is not None and times.served(NEW_YEAR) is None


def test_a_day_between_two_services_is_a_day_nothing_runs(tmp_path: Path) -> None:
    """A timetable that ends on one Friday and its successor from the Monday after next: both are
    published, so the week between has none."""
    values = _new_year() | {
        "services": {
            "t:LOCAL": SliceService(days="1111100", start=date(2026, 8, 10), end=date(2027, 1, 1)),
            "t:LONG": SliceService(days="0000000"),
        },
        "exceptions": [("t:LONG", date(2027, 1, 11), True)],
        "departures": [("t:P1", "t:LOCAL", 18 * 3600, 0), ("t:P1", "t:LONG", 18 * 3600, 0)],
    }
    board = _board(tmp_path, NEW_YEAR, offset=-8.0, **values)
    assert (board.checked, board.reason_code) == (True, "no_service_on_date")


# --- the night after a last day, and before a first (review #125) ------------------------


def _said(tmp_path: Path, at: datetime, stop: str = "t:P1", **values: Any) -> tuple[Any, ...]:
    """The times on the board, its reason and caveat, and whether the stop is called served."""
    board = _board(tmp_path, at, stop=stop, **values)
    times = _leaving(tmp_path, at, stop, **values)
    assert times is not None
    served = times.served(at)
    assert (served is True) == bool(board.lines), "a stop called served has a time on its board"
    assert (served is None) == (not board.checked)
    listed = sorted(f"{when:%H:%M}" for line in board.lines for when in line.next)
    return listed, board.reason_code, board.caveat, served


def _nights(*seconds: int, **override: Any) -> dict[str, Any]:
    values = _new_year(**override)
    late = [("t:P1", "t:LOCAL", s, 0) for s in seconds]
    return values | {"departures": [*values["departures"], *late], "offset": -8.0}


LAST_NIGHT = datetime(2027, 1, 1, 1, 30)
H = 3600


def test_the_last_nights_buses_run_into_the_morning_after(tmp_path: Path) -> None:
    """25:58 on 31 December is 01:58 on 1 January. MBTA's 116 was on the board under "no times
    after 2027-04-02 for 116", and other stops were refused with a bus eight minutes off."""
    values = _nights(24 * H + 1200, 25 * H + 58 * 60)
    assert _said(tmp_path, LAST_NIGHT, **values) == (["01:58"], None, None, True)
    assert _said(tmp_path, LAST_NIGHT.replace(hour=0, minute=12), **values)[0] == ["00:20", "01:58"]
    # 401 is the only route here, and what follows its last bus nobody has published.
    gone = (None, False)
    for hour in (2, 9, 18):
        listed, code, _, served = _said(tmp_path, LAST_NIGHT.replace(hour=hour), **values)
        assert (listed, code, served) == ([], "date_outside_calendar", None), gone

    # The same night at the end of the feed's whole calendar.
    feed = values["feeds"]["t"].model_copy(update={"calendar_end": date(2026, 12, 31)})
    whole = values | {"feeds": {"t": feed}}
    assert _said(tmp_path, LAST_NIGHT, **whole) == (["01:58"], None, None, True)
    board = _board(tmp_path, LAST_NIGHT.replace(hour=9), **whole)
    assert "calendar runs 2026-08-10 to 2026-12-31" in (board.reason or "")


def test_a_route_is_not_said_to_have_ended_while_its_last_bus_is_to_come(tmp_path: Path) -> None:
    values = _nights()
    values["departures"] += [("t:FAR", "t:LOCAL", 28 * H + 1800, 0), ("t:FAR", "t:LONG", 5 * H, 1)]
    early = datetime(2027, 1, 1, 4, 10)
    assert _said(tmp_path, early, "t:FAR", **values) == (["04:30"], None, None, True)
    # New Year's Eve's service day lasts into the small hours, and the next one's is another.
    assert _said(tmp_path, LAST_NIGHT, "t:FAR", **values)[2] is None
    after = _said(tmp_path, datetime(2027, 1, 5, 4, 10), "t:FAR", **values)
    assert after == (["05:00"], None, "no times after 2026-12-31 for 401", True)


def test_the_night_before_a_first_day_has_that_days_first_bus(tmp_path: Path) -> None:
    begins = {"begins": date(2027, 1, 11), "ends": date(2027, 4, 30)}
    values = _nights(15 * 60, **begins)
    eve = datetime(2027, 1, 10, 23, 30)
    assert _said(tmp_path, eve, **values) == (["00:15"], None, None, True)
    assert _said(tmp_path, eve.replace(hour=20), **values)[1:] == (
        "date_outside_calendar",
        None,
        None,
    )
    # After it, the rest of the night belongs to a service day nobody has published.
    small_hours = datetime(2027, 1, 11, 0, 30)
    assert _said(tmp_path, small_hours, **values)[3] is None
    assert _said(tmp_path, small_hours.replace(hour=9), **values)[1] == "nothing_within_horizon"


@pytest.mark.parametrize(
    ("last", "at", "offset", "listed"),
    [
        # Summer time begins at 02:00 on 14 March: 25:58 is before it, and 26:30 is 03:30.
        (date(2027, 3, 13), datetime(2027, 3, 14, 1, 30), -8.0, ["01:58", "03:30"]),
        (date(2027, 3, 13), datetime(2027, 3, 14, 3, 5), -7.0, ["03:30"]),
        # It ends at 02:00 on 7 November: 26:30 is the second 01:30, and an hour that comes twice
        # is read as its first, on summer time.
        (date(2027, 11, 6), datetime(2027, 11, 7, 1, 10), -7.0, ["01:30", "01:58"]),
    ],
)
def test_a_last_night_the_clocks_change_in(
    tmp_path: Path, last: date, at: datetime, offset: float, listed: list[str]
) -> None:
    values = _nights(25 * H + 58 * 60, 26 * H + 1800, ends=last)
    values["services"]["t:LOCAL"] = SliceService(days="0000010", start=last, end=last)
    feed = values["feeds"]["t"].model_copy(update={"calendar_end": last})
    values |= {"feeds": {"t": feed}, "offset": offset}
    assert _said(tmp_path, at, **values) == (listed, None, None, True)


def test_a_run_into_a_clock_change_has_the_departures_up_to_it(tmp_path: Path) -> None:
    """The night was refused whole, for the clock it would have after 02:00."""
    values = _nights(24 * H + 1800, ends=date(2027, 4, 30))
    values["services"]["t:LOCAL"] = SliceService(days="1111111", start=None, end=None)
    feed = values["feeds"]["t"].model_copy(update={"calendar_end": date(2027, 4, 30)})
    timetable = _timetable(
        tmp_path,
        _slice(**{k: v for k, v in values.items() if k != "offset"} | {"feeds": {"t": feed}}),
    )
    start, end = datetime(2027, 3, 13, 21, 0), datetime(2027, 3, 14, 9, 0)
    times = timetable.leaving(["t:P1"], start, end, utc_offset_hours=-8.0)["t:P1"]
    assert times.served(datetime(2027, 3, 14, 0, 20)) is True
    assert times.served(datetime(2027, 3, 14, 1, 0)) is False
    late = datetime(2027, 3, 14, 4, 0)
    assert times.served(late) is None and "UTC-7" in (times.why(late) or "")


def test_an_agency_on_another_clock_is_refused_rather_than_converted(tmp_path: Path) -> None:
    eastern = _slice().feeds["t"].model_copy(update={"timezone": "America/New_York"})
    board = _board(tmp_path, datetime(2026, 9, 12, 18, 9), feeds={"t": eastern})

    assert (board.checked, board.reason_code) == (False, "timezone_mismatch")
    assert "America/New_York (UTC-4)" in (board.reason or "")


def test_an_unknown_route_clock_cannot_be_compared(tmp_path: Path) -> None:
    board = _board(tmp_path, datetime(2026, 9, 12, 18, 9), offset=None)
    assert (board.checked, board.reason_code) == (False, "route_clock_unresolved")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"uses_frequencies": True}, "frequency_based"),
        ({"untimed_rows": 12}, "untimed_departures"),
    ],
)
def test_a_feed_this_reader_cannot_read_whole_says_why(
    tmp_path: Path, change: dict[str, object], code: str
) -> None:
    feed = _slice().feeds["t"].model_copy(update=change)
    board = _board(tmp_path, datetime(2026, 9, 12, 18, 9), feeds={"t": feed})
    assert (board.checked, board.reason_code) == (False, code)


# --- the file -------------------------------------------------------------------------------


def test_a_slice_round_trips_and_writes_the_same_bytes_twice(tmp_path: Path) -> None:
    """Deterministic, so a re-freeze against the same feed is no diff at all."""
    first = tmp_path / "a.json"
    second = tmp_path / "b.json"
    write_slice(_slice(), first)
    write_slice(read_slice(first), second)

    assert first.read_bytes() == second.read_bytes()
    assert read_slice(first).departures[0][0] == "t:BUS", "sorted, one departure per line"
    block = first.read_text(encoding="utf-8").split('"departures": [')[1]
    assert block.count("\n  [") == len(_slice().departures)


def test_the_file_timetable_is_a_timetable_and_names_its_feeds(tmp_path: Path) -> None:
    timetable = _timetable(tmp_path)

    assert isinstance(timetable, Timetable)
    assert timetable.has_timetable()
    assert timetable.vintage() == "gtfs-t@72"


def test_a_slice_of_another_format_is_refused_by_name(tmp_path: Path) -> None:
    path = tmp_path / SLICE_FILE
    path.write_text('{"format": 99}', encoding="utf-8")
    with pytest.raises(ValueError, match="timetable format 99"):
        read_slice(path)


# --- one trip once (ADR 0113) ------------------------------------------------------------


def test_a_bus_that_calls_at_two_of_a_stations_stops_is_on_the_board_once(tmp_path: Path) -> None:
    """Phoenix, km 2.3: "17:37, 17:37" was trip 24732068 on both sides of a junction."""
    hour = 18 * 3600
    departures = [
        ("t:P1", "t:SAT", hour + 28 * 60, 0),
        ("t:P2", "t:SAT", hour + 27 * 60, 0),
        ("t:P1", "t:SAT", hour + 48 * 60, 0),
        ("t:P2", "t:SAT", hour + 58 * 60, 0),
    ]
    at = datetime(2026, 9, 12, 18, 9)

    def times(trips: list[str], when: datetime = at) -> list[str]:
        board = _board(tmp_path, when, departures=departures, trips=trips)
        return [f"{t:%H:%M}" for line in board.lines for t in line.next]

    assert times(["A", "A", "B", "C"]) == ["18:28", "18:48", "18:58"], "at the stop asked about"
    # Gone from the asked stop and not yet at the next: the one that can still be caught.
    assert times(["A", "A", "B", "B"], at.replace(minute=50)) == ["18:58"]
    # With no trip ids nothing says they are one bus, except one line at one minute.
    departures[1] = ("t:P2", "t:SAT", hour + 28 * 60, 0)
    assert times([]) == ["18:28", "18:48", "18:58"]


# --- whether a stop is served, asked of the date (ADR 0113) ------------------------------


def _leaving(tmp_path: Path, at: datetime, stop: str = "t:P1", **override: object):  # type: ignore[no-untyped-def]
    offset = override.pop("offset", PACIFIC_DAYLIGHT)
    timetable = _timetable(tmp_path, _slice(**override) if override else None)
    end = at + timedelta(minutes=HORIZON_MIN)
    return timetable.leaving([stop], at, end, utc_offset_hours=offset).get(stop)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("at", "served"),
    [
        (datetime(2026, 9, 12, 18, 9), True),
        (datetime(2026, 9, 12, 21, 0), False),
        (datetime(2026, 9, 14, 6, 30), True),
        (datetime(2026, 9, 7, 6, 30), False),  # Labor Day: a Monday with no service.
    ],
)
def test_a_stop_is_served_when_its_board_has_a_time_on_it(
    tmp_path: Path, at: datetime, served: bool
) -> None:
    times = _leaving(tmp_path, at)
    assert times is not None and times.served(at) is served
    # The station's other platform is on the board, and P1 alone is what was asked.
    if served:
        assert _board(tmp_path, at).lines


def test_last_nights_service_is_asked_after_midnight(tmp_path: Path) -> None:
    """00:30 on Sunday belongs to Saturday's 24:57, and 00:30 on Saturday to nothing."""
    sunday, saturday = datetime(2026, 9, 13, 0, 30), datetime(2026, 9, 12, 0, 30)
    after = _leaving(tmp_path, sunday, "t:P2")
    before = _leaving(tmp_path, saturday, "t:P2")
    assert after is not None and after.served(sunday) is True
    assert before is not None and before.served(saturday) is False


def test_a_date_outside_the_calendar_is_not_known_and_never_served(tmp_path: Path) -> None:
    at = datetime(2027, 1, 11, 7, 0)
    for stop in ("t:P1", "t:NOPE"):
        times = _leaving(tmp_path, at, stop, offset=-8.0)
        assert times is not None and times.served(at) is None
        assert "and 2027-01-11 is outside it" in (times.why(at) or "")
    assert _leaving(tmp_path, datetime(2026, 9, 14, 6, 30), "t:NOPE") is None, "not at hand"


def test_a_feed_with_untimed_stops_can_say_yes_and_not_no(tmp_path: Path) -> None:
    feed = _slice().feeds["t"].model_copy(update={"untimed_rows": 14})
    early, late = datetime(2026, 9, 14, 6, 30), datetime(2026, 9, 14, 12, 0)
    yes = _leaving(tmp_path, early, feeds={"t": feed})
    no = _leaving(tmp_path, late, feeds={"t": feed})
    assert yes is not None and yes.served(early) is True
    assert no is not None and no.served(late) is None and "14 stop times" in (no.why(late) or "")


def test_a_board_carries_where_its_feeds_terms_are(tmp_path: Path) -> None:
    """A feed whose region file had only a link read "terms not recorded" (ADR 0135)."""
    feed = _slice().feeds["t"].model_copy(update={"licence_url": "https://a.example/terms"})
    answered = _board(tmp_path, datetime(2026, 9, 12, 18, 9), feeds={"t": feed})
    unread = _board(tmp_path, datetime(2028, 9, 12, 18, 9), feeds={"t": feed})
    assert answered.checked and not unread.checked
    assert answered.licence_url == unread.licence_url == "https://a.example/terms"
