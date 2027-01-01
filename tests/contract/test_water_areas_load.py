"""Open water is read back through the store as they were loaded (ADR 0157).

The table and the query are written apart, and a table that is not there answers as one with a
column misnamed does. In a scratch schema, dropped afterwards, so no loaded region is touched.

    uv run pytest tests/contract/test_water_areas_load.py -m network
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_water_areas import _extract

from longrun.core.data.postgis import DEFAULT_LAYER_TABLES, PostGISLayerStore
from longrun.core.geo.gpx import normalize
from longrun.core.models.geometry import Route

pytestmark = [pytest.mark.network, pytest.mark.postgis]

DSN = os.environ.get("LONGRUN_POSTGIS_DSN", "postgresql://longrun:longrun@localhost:5432/longrun")
SCHEMA = "water_contract_scratch"
HERE, THERE = "water-here", "water-there"


@pytest.fixture
def conn() -> Iterator[Any]:
    psycopg = pytest.importorskip("psycopg")
    try:
        connection = psycopg.connect(DSN, connect_timeout=5)
    except psycopg.OperationalError as exc:
        pytest.skip(f"no PostGIS at {DSN}: {exc}")
    with connection:
        connection.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        connection.commit()
        yield connection
        connection.rollback()
        connection.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        connection.execute(
            "DELETE FROM meta.layer_vintage WHERE region = ANY(%s)", ([HERE, THERE],)
        )
        connection.commit()


def test_what_is_loaded_is_what_a_line_across_it_finds(conn: Any, tmp_path: Path) -> None:
    from longrun.core.data.water_areas import load_water_areas

    extract = _extract(tmp_path / "a.osm.pbf")
    for region in (THERE, HERE, HERE):
        assert load_water_areas(extract, conn, region, schema=SCHEMA).total == 2
    held = conn.execute(f"SELECT region, count(*) FROM {SCHEMA}.water_areas GROUP BY 1 ORDER BY 1")
    assert held.fetchall() == [(HERE, 2), (THERE, 2)], "loaded twice is there once"

    table = DEFAULT_LAYER_TABLES["water_areas"].partition(".")[2]
    store = PostGISLayerStore(conn, tables={"water_areas": f"{SCHEMA}.{table}"})
    line = normalize([(0.005, -0.295, None), (0.005, 0.1, None)])
    found = store.lines_crossing(Route(id="r", points=line), "water_areas")
    assert {(int(row.area_id), row.kind) for row in found.itertuples()} == {
        (12, "inland"),
        (1, "sea"),
    }
