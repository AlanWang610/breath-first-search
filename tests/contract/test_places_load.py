"""Overture Places load, and come back through the store a scorer reads (ADR 0078).

    uv run pytest tests/contract/test_places_load.py -m network

A scratch schema, dropped afterwards. The database test hands the loader its rows; only
the last test reaches S3.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

from longrun.core.data.ddl import EmptyAnswer
from longrun.core.data.places import PlaceRow, load_places, read_places
from longrun.core.models.geometry import BBox

pytestmark = [pytest.mark.network]

DSN = os.environ.get("LONGRUN_POSTGIS_DSN", "postgresql://longrun:longrun@localhost:5432/longrun")
SCHEMA = "places_contract_scratch"
REGION = "places-contract-scratch"
BOX = BBox(min_lon=-94.60, min_lat=39.03, max_lon=-94.57, max_lat=39.06)


@pytest.fixture
def conn() -> Iterator[Any]:
    psycopg = pytest.importorskip("psycopg")
    try:
        connection = psycopg.connect(DSN, connect_timeout=5)
    except psycopg.OperationalError as exc:
        pytest.skip(f"no PostGIS at {DSN}: {exc}")
    with connection:
        yield connection
        with connection.cursor() as cur:
            cur.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
            cur.execute("DELETE FROM meta.layer_vintage WHERE region = %s", (REGION,))


def _row(place_id: str, kind: str = "cafe") -> PlaceRow:
    return PlaceRow(place_id, kind, -94.585, 39.045, {"name": place_id})


@pytest.mark.postgis
def test_a_reload_replaces_what_the_box_held(conn: Any) -> None:
    from longrun.core.data.postgis import PostGISLayerStore
    from longrun.core.models.geometry import Corridor

    def load(*rows: PlaceRow, release: str) -> int:
        return load_places(
            conn, REGION, BOX, release=release, schema=SCHEMA, reader=lambda *_: list(rows)
        )

    assert load(_row("stays"), _row("closes"), release="r1") == 2
    assert load(_row("stays"), _row("opens", "urgent_care"), release="r2") == 2
    conn.commit()

    with pytest.raises(EmptyAnswer):
        load(release="r3")
    conn.rollback()

    store = PostGISLayerStore(conn, tables={"places": f"{SCHEMA}.places"}, region=REGION)
    around = Corridor(route_id="r", buffer_m=100.0, bbox=BOX)
    frame = store.points_in_corridor(around, [], layer="places")
    assert sorted(frame["name"]) == ["opens", "stays"]
    assert list(store.points_in_corridor(around, ["cafe"], layer="places")["name"]) == ["stays"]
    assert store.vintage("places") == "overture-places-r2"


def test_overture_still_publishes_what_the_query_asks_for() -> None:
    """The schema has changed once already: `categories` became `taxonomy`."""
    pytest.importorskip("duckdb")
    from longrun.core.data.overture import resolve_release

    rows = read_places(BOX, resolve_release())
    assert {"cafe", "convenience"} <= {row.kind for row in rows}
