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
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from longrun.core.data.gtfs import FeedSource, load_gtfs, read_feed_records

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
            "trip_id,stop_id,arrival_time,departure_time,stop_sequence\nT1,S1,08:00:00,08:00:00,1\n"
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


def test_a_feeds_timetable_lands_by_service_and_a_reload_replaces_it(
    conn: Any, tmp_path: Path
) -> None:
    """M26.5: the rows a departure board is read from. One stop time per trip here, and it
    is the trip's last, so nobody boards there: zero departures, the terminal dropped."""
    load_gtfs(conn, REGION, {"three": _feed(tmp_path, "three", "1", 37.81)}, schema=SCHEMA)

    with conn.cursor() as cur:
        cur.execute(f"SELECT feed, service_id, days FROM {SCHEMA}.services WHERE feed = 'three'")
        assert cur.fetchall() == [("three", "WEEK", "1111100")]
        cur.execute(f"SELECT count(*) FROM {SCHEMA}.departures WHERE feed = 'three'")
        assert cur.fetchone()[0] == 0
        cur.execute(f"SELECT station_key, station_name FROM {SCHEMA}.stations WHERE feed = 'three'")
        assert cur.fetchall() == [("three:S1", "three Stop")]

    load_gtfs(conn, REGION, {"three": _feed(tmp_path, "three", "2", 37.81)}, schema=SCHEMA)
    with conn.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM {SCHEMA}.services WHERE feed = 'three'")
        assert cur.fetchone()[0] == 1, "a reload replaces a feed's rows rather than adding"
    assert [
        r.untimed_rows for r in read_feed_records(conn, REGION, schema=SCHEMA) if r.feed == "three"
    ] == [0]
