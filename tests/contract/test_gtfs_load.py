"""GTFS feeds reach PostGIS one row per feed, and keep one vintage each (M26.2).

The summarising itself is `test_transit.py`'s, in CI with no database. What needs a live one
is the write: that `load_gtfs` records each feed under its own `meta.layer_vintage` row and
its own `gtfs.feeds` row, so a region with two feeds no longer keeps the vintage of
whichever loaded last.

Loaded into a throwaway schema and region, the way `test_national_load.py` does, so a run
never touches a real region's rows.

    docker compose -f deploy/docker-compose.yml up -d
    uv run pytest tests/contract/test_gtfs_load.py -m network
"""

from __future__ import annotations

import os
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from longrun.core.data.gtfs import FeedSource, feed_gaps, load_gtfs, read_feed_records

pytestmark = [pytest.mark.network, pytest.mark.postgis]

DSN = os.environ.get("LONGRUN_POSTGIS_DSN", "postgresql://longrun:longrun@localhost:5432/longrun")

SCHEMA = "gtfs_contract_scratch"
REGION = "gtfs-contract-scratch"


@pytest.fixture(scope="module")
def conn() -> Iterator[Any]:
    psycopg = pytest.importorskip("psycopg")
    try:
        connection = psycopg.connect(DSN, connect_timeout=5)
    except psycopg.OperationalError as exc:
        pytest.skip(f"no PostGIS at {DSN}: {exc}")

    def clean() -> None:
        with connection.cursor() as cur:
            cur.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
            cur.execute("DELETE FROM meta.layer_vintage WHERE region = %s", (REGION,))
        connection.commit()

    with connection:
        clean()
        yield connection
        clean()


def _feed(directory: Path, name: str, version: str, lat: float) -> Path:
    files = {
        "feed_info.txt": (
            "feed_publisher_name,feed_publisher_url,feed_lang,feed_version\n"
            f"{name},https://example.org,en,{version}\n"
        ),
        "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\nA,A,https://a.example,America/Los_Angeles\n",
        "stops.txt": f"stop_id,stop_name,stop_lat,stop_lon\nS1,{name} Stop,{lat},-122.4\n",
        "routes.txt": "route_id,route_short_name,route_type\nR1,1,3\n",
        "trips.txt": "trip_id,route_id,service_id\nT1,R1,WEEK\n",
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
            "start_date,end_date\nWEEK,1,1,1,1,1,0,0,20260801,20270131\n"
        ),
        "stop_times.txt": (
            "trip_id,stop_id,arrival_time,departure_time,stop_sequence\n"
            # An onward stop, so S1 is not the trip's last and is a departure (M26.15).
            "T1,S1,08:00:00,08:00:00,1\nT1,END,08:20:00,08:20:00,2\n"
        ),
    }
    path = directory / f"{name}.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for member, body in files.items():
            archive.writestr(member, body)
    return path


def _vintages(conn: Any) -> dict[str, str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT source, vintage FROM meta.layer_vintage "
            "WHERE layer_schema = %s AND region = %s",
            (SCHEMA, REGION),
        )
        return dict(cur.fetchall())


def test_two_feeds_in_one_region_keep_two_vintages(conn: Any, tmp_path: Path) -> None:
    # The shape every region had before M26.2: one `gtfs` row for the whole schema.
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO meta.layer_vintage (layer_schema, source, region, vintage) "
            "VALUES (%s, 'gtfs', %s, 'gtfs-old')",
            (SCHEMA, REGION),
        )
    conn.commit()

    counts = load_gtfs(
        conn,
        REGION,
        {
            "one": _feed(tmp_path, "one", "7", 37.79),
            "two": _feed(tmp_path, "two", "2026-09", 37.80),
        },
        sources={"one": FeedSource(path=tmp_path / "one.zip", url="https://example.org/one.zip")},
        schema=SCHEMA,
    )

    assert counts == {"one": 1, "two": 1}
    assert _vintages(conn) == {"gtfs_one": "gtfs-one@7", "gtfs_two": "gtfs-two@2026-09"}
    records = {r.feed: r for r in read_feed_records(conn, REGION, schema=SCHEMA)}
    assert set(records) == {"one", "two"}
    assert records["one"].source_url == "https://example.org/one.zip"
    assert records["two"].source_url is None
    assert records["one"].timezone == "America/Los_Angeles"


def test_a_reload_replaces_a_feeds_row_rather_than_adding_one(conn: Any, tmp_path: Path) -> None:
    load_gtfs(conn, REGION, {"one": _feed(tmp_path, "one", "8", 37.79)}, schema=SCHEMA)

    assert _vintages(conn)["gtfs_one"] == "gtfs-one@8"
    versions = [
        r.version for r in read_feed_records(conn, REGION, schema=SCHEMA) if r.feed == "one"
    ]
    assert versions == ["8"]


def test_a_stop_a_new_version_lacks_goes_and_another_feeds_does_not(
    conn: Any, tmp_path: Path
) -> None:
    """Five stops TriMet had closed still claimed 14 to 55 buses a weekday, with no departure."""

    def stops() -> dict[str, str]:
        with conn.cursor() as cur:
            cur.execute(f"SELECT stop_key, name FROM {SCHEMA}.stops WHERE feed IN ('city', 'next')")
            return dict(cur.fetchall())

    old = _feed(tmp_path, "city", "1", 37.79)
    load_gtfs(
        conn,
        REGION,
        {"city": old, "next": _feed(tmp_path, "next", "1", 37.80)},
        schema=SCHEMA,
    )
    assert set(stops()) == {"city:S1", "next:S1"}

    # The new version serves S2 where the old one served S1.
    new = tmp_path / "new.zip"
    with zipfile.ZipFile(old) as before, zipfile.ZipFile(new, "w") as after:
        for member in before.namelist():
            text = before.read(member).decode()
            after.writestr(member, text.replace("S1,", "S2,"))
    load_gtfs(conn, REGION, {"city": new}, schema=SCHEMA)
    assert stops() == {"city:S2": "city Stop", "next:S1": "next Stop"}


def test_a_feeds_timetable_lands_by_service_and_a_reload_replaces_it(
    conn: Any, tmp_path: Path
) -> None:
    """M26.5: the rows a departure board is read from. One trip, S1 then a stop not in
    `stops.txt`: one departure at S1, and the trip's last stop dropped."""
    load_gtfs(conn, REGION, {"three": _feed(tmp_path, "three", "1", 37.81)}, schema=SCHEMA)

    with conn.cursor() as cur:
        cur.execute(f"SELECT feed, service_id, days FROM {SCHEMA}.services WHERE feed = 'three'")
        assert cur.fetchall() == [("three", "WEEK", "1111100")]
        cur.execute(f"SELECT count(*) FROM {SCHEMA}.departures WHERE feed = 'three'")
        assert cur.fetchone()[0] == 1
        cur.execute(f"SELECT station_key, station_name FROM {SCHEMA}.stations WHERE feed = 'three'")
        assert cur.fetchall() == [("three:S1", "three Stop")]

    load_gtfs(conn, REGION, {"three": _feed(tmp_path, "three", "2", 37.81)}, schema=SCHEMA)
    with conn.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM {SCHEMA}.services WHERE feed = 'three'")
        assert cur.fetchone()[0] == 1, "a reload replaces a feed's rows rather than adding"
    assert [
        r.untimed_rows for r in read_feed_records(conn, REGION, schema=SCHEMA) if r.feed == "three"
    ] == [0]


def test_a_feed_with_half_of_what_a_plan_reads_is_named(conn: Any, tmp_path: Path) -> None:
    """C-TRAN had departures and no stop, and `region-status` called the feed current."""
    load_gtfs(
        conn,
        REGION,
        {name: _feed(tmp_path, name, "1", 37.82) for name in ("four", "five", "six")},
        schema=SCHEMA,
    )

    def gaps() -> list[str]:
        ours = ("gtfs four", "gtfs five", "gtfs six")
        return [gap for gap in feed_gaps(conn, REGION, schema=SCHEMA) if gap.startswith(ours)]

    assert gaps() == []
    with conn.cursor() as cur:
        cur.execute(f"DELETE FROM {SCHEMA}.stops WHERE feed IN ('four', 'six')")
        cur.execute(f"DELETE FROM {SCHEMA}.departures WHERE feed IN ('five', 'six')")
    assert gaps() == [
        "gtfs five has stops and no departures, so no plan can read a time",
        "gtfs four has departures and no stop, so no plan can find it",
        "gtfs six has no stop with a service and no departures, so no plan can read a time",
    ]
    conn.rollback()
    assert feed_gaps(conn, REGION, schema="no_such_schema") == []


def _questions(conn: Any, work: Callable[[], Any]) -> int:
    """How many statements `work` sends, by the cursors it opens."""
    import psycopg

    sent: list[str] = []

    class Counting(psycopg.Cursor[Any]):
        def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
            sent.append(str(query))
            return super().execute(query, *args, **kwargs)

    before, conn.cursor_factory = conn.cursor_factory, Counting
    try:
        work()
    finally:
        conn.cursor_factory = before
    return len(sent)


def test_a_slice_read_from_postgis_survives_the_file_and_boards(conn: Any, tmp_path: Path) -> None:
    """M26.7: one model, two readers. The slice a freeze takes from the database is the one
    `FileTimetable` reads back, platform siblings included, with the feed's terms on it."""
    from datetime import datetime

    from longrun.core.data.gtfs import stops_beside, timetable_slice
    from longrun.core.data.timetable import SLICE_FILE, FileTimetable, read_slice, write_slice

    files = {
        "feed_info.txt": "feed_publisher_name,feed_publisher_url,feed_lang,feed_version\nA,https://a.example,en,9\n",
        "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\nA,A,https://a.example,America/Los_Angeles\n",
        "stops.txt": (
            "stop_id,stop_name,stop_lat,stop_lon,location_type,parent_station\n"
            "STN,Central,37.79,-122.4,1,\nP1,Central 1,37.79,-122.4,0,STN\n"
            "P2,Central 2,37.7901,-122.4001,0,STN\n"
            "P3,Central 3,37.795,-122.4,0,STN\nEND,End,37.80,-122.4,0,\n"
        ),
        "routes.txt": "route_id,route_short_name,route_type\nR1,1,1\n",
        "trips.txt": "trip_id,route_id,service_id,trip_headsign\nT1,R1,SAT,End\nT2,R1,SAT,End\n",
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
            "start_date,end_date\nSAT,0,0,0,0,0,1,0,20260801,20270131\n"
        ),
        "calendar_dates.txt": "service_id,date,exception_type\nSAT,20260919,2\n",
        "stop_times.txt": (
            "trip_id,stop_id,arrival_time,departure_time,stop_sequence\n"
            "T1,P1,18:28:00,18:28:00,1\nT1,END,18:40:00,18:40:00,2\n"
            "T2,P2,18:32:00,18:32:00,1\nT2,END,18:44:00,18:44:00,2\n"
        ),
    }
    path = tmp_path / "four.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for member, body in files.items():
            archive.writestr(member, body)
    load_gtfs(
        conn,
        REGION,
        {"four": path},
        sources={
            "four": FeedSource(
                path=path,
                licence="A licence",
                redistribution="granted",
                realtime_trips="https://agency.example/trips.pb",
                realtime_alerts="https://agency.example/alerts.pb",
            )
        },
        schema=SCHEMA,
    )

    taken = timetable_slice(conn, ["four:P1"], schema=SCHEMA)
    asked = _questions(conn, lambda: timetable_slice(conn, ["four:P1"], schema=SCHEMA))
    every = _questions(conn, lambda: timetable_slice(conn, ["four:P1", "four:END"], schema=SCHEMA))
    assert asked == every, "a stop more is not a question more (ADR 0125)"
    assert sorted(taken.stops) == ["four:P1", "four:P2", "four:P3"], (
        "a platform brings its siblings, the one along the street too"
    )
    assert taken.feeds["four"].redistribution == "granted"
    assert taken.exceptions == [("four:SAT", date(2026, 9, 19), False)]
    # What a live feed names a departure by (ADR 0079).
    assert sorted(taken.trips) == ["T1", "T2"] and taken.routes == {"four:R1": "1"}

    write_slice(taken, tmp_path / SLICE_FILE)
    assert read_slice(tmp_path / SLICE_FILE).feeds == taken.feeds
    board = FileTimetable(tmp_path).board(
        "four:P1", datetime(2026, 9, 12, 18, 9), utc_offset_hours=-7.0
    )
    assert [f"{t:%H:%M}" for line in board.lines for t in line.next] == ["18:28", "18:32"]

    # Another agency's stop at the same pole, and none of this one's own (review #145).
    # Other tests' feeds may be at the place as well.
    before = stops_beside(conn, "four:P1", schema=SCHEMA)
    assert not any(key.startswith(("four:", "five:")) for key in before)
    load_gtfs(conn, "there", {"five": path}, schema=SCHEMA)
    assert sorted([*before, "five:P1"]) == sorted(stops_beside(conn, "four:P1", schema=SCHEMA))
    assert "five:END" in stops_beside(conn, "four:END", schema=SCHEMA)
    for table in ("departures", "services", "stations", "stops", "feeds"):
        conn.execute(f"DELETE FROM {SCHEMA}.{table} WHERE feed = 'five'")
    conn.commit()

    # A live plan asks the tables whether a stop is served, and is told what the file says
    # (ADR 0113): on a Saturday, on the one taken away, and outside the calendar.
    from longrun.core.data.gtfs import departure_times, feed_calendars, stop_services
    from longrun.core.data.timetable import _Index, service_runs

    index = _Index(feed_calendars(conn, {"four"}, schema=SCHEMA))
    assert index.slice.feeds == taken.feeds
    for day, times in (("2026-09-12", ["18:28"]), ("2026-09-19", []), ("2027-02-06", [])):
        start = datetime.fromisoformat(f"{day} 17:00")
        end = datetime.fromisoformat(f"{day} 19:00")
        runs = service_runs(index, "four", start, end)
        read = departure_times(conn, ["four:P1", "four:NOPE"], runs, schema=SCHEMA)
        assert {k: [f"{t:%H:%M}" for t in v] for k, v in read.items()} == {"four:P1": times}
        filed = FileTimetable(tmp_path).leaving(["four:P1"], start, end, utc_offset_hours=-7.0)
        assert list(filed["four:P1"].times) == read["four:P1"]
    called = stop_services(conn, ["four:P1", "four:END", "four:NOPE"], schema=SCHEMA)
    assert called == {"four:P1": {"four:SAT"}}, "END is each trip's last stop, where nobody boards"


def test_a_feed_the_spec_no_longer_names_goes_with_its_date(conn: Any, tmp_path: Path) -> None:
    """Review #17, minor 1: its vintage row stayed, so `gtfs` was stale for ever."""
    from longrun.core.data.gtfs import drop_feeds

    feeds = {
        "kept": _feed(tmp_path, "kept", "1", 37.79),
        "gone": _feed(tmp_path, "gone", "1", 37.8),
    }
    load_gtfs(conn, REGION, feeds, schema=SCHEMA)
    dropped = drop_feeds(conn, REGION, ["kept"], schema=SCHEMA)
    assert "gone" in dropped and "kept" not in dropped
    assert set(_vintages(conn)) == {"gtfs_kept"}
    assert [r.feed for r in read_feed_records(conn, REGION, schema=SCHEMA)] == ["kept"]
    left = conn.execute(f"SELECT DISTINCT feed FROM {SCHEMA}.stops").fetchall()
    assert left == [("kept",)]


def test_a_specs_terms_are_written_over_a_loaded_feeds_and_nothing_else_is(
    conn: Any, tmp_path: Path
) -> None:
    """ADR 0135: 43 feeds were loaded before anyone had read their terms, and a rebuild to say what
    they are would load every timetable again."""
    from longrun.core.data.gtfs import record_feed_terms

    path = _feed(tmp_path, "alpha", "a-1", 37.79)
    bare = FeedSource(path=path, url="https://example.org/alpha.zip")
    load_gtfs(conn, REGION, {"alpha": path}, schema=SCHEMA, sources={"alpha": bare})
    [before] = [r for r in read_feed_records(conn, REGION, schema=SCHEMA) if r.feed == "alpha"]

    terms = {"licence": "The terms", "licence_url": "https://example.org/t", "attribution": "Alpha"}
    spec = {"alpha": bare.model_copy(update=terms), "unloaded": bare}
    assert record_feed_terms(conn, REGION, spec, schema=SCHEMA) == (["alpha"], ["unloaded"])
    [after] = [r for r in read_feed_records(conn, REGION, schema=SCHEMA) if r.feed == "alpha"]
    assert after == replace(before, **terms)
    assert record_feed_terms(conn, REGION, spec, schema=SCHEMA) == ([], ["unloaded"])
    assert record_feed_terms(conn, "elsewhere", spec, schema=SCHEMA) == ([], ["alpha", "unloaded"])


def test_a_specs_live_addresses_are_written_without_loading_a_timetable_again(
    conn: Any, tmp_path: Path
) -> None:
    """ADR 0079: nine feeds were found to publish live after their timetables were loaded. A region
    loaded before there were columns for them takes them as well."""
    from longrun.core.data.gtfs import record_feed_terms

    path = _feed(tmp_path, "alpha", "a-1", 37.79)
    bare = FeedSource(path=path, licence="The terms")
    load_gtfs(conn, REGION, {"alpha": path}, schema=SCHEMA, sources={"alpha": bare})
    [before] = [r for r in read_feed_records(conn, REGION, schema=SCHEMA) if r.feed == "alpha"]
    conn.execute(
        f"ALTER TABLE {SCHEMA}.feeds DROP COLUMN realtime_trips, DROP COLUMN realtime_alerts"
    )

    live = {"realtime_trips": "https://a.example/t.pb", "realtime_alerts": "https://a.example/a.pb"}
    spec = {"alpha": bare.model_copy(update=live)}
    assert record_feed_terms(conn, REGION, spec, schema=SCHEMA) == (["alpha"], [])
    [after] = [r for r in read_feed_records(conn, REGION, schema=SCHEMA) if r.feed == "alpha"]
    assert after == replace(before, **live)
    assert record_feed_terms(conn, REGION, spec, schema=SCHEMA) == ([], [])
    # A feed that stopped publishing is no longer asked.
    assert record_feed_terms(conn, REGION, {"alpha": bare}, schema=SCHEMA) == (["alpha"], [])
    [gone] = [r for r in read_feed_records(conn, REGION, schema=SCHEMA) if r.feed == "alpha"]
    assert gone == before
    # A region with no transit has nothing to write, and may have no table to write it in.
    assert record_feed_terms(conn, REGION, {}, schema="no_such_schema") == ([], [])
