"""`osm.way_aadt` against the live database (M31, ADR 0012 as amended).

What only a database can get wrong: the vintage recorded where `regions/lts` reads it, moving
when the volumes move, and gone when none is merged. One real way is given a section along
its own geometry under a throwaway region name. The table is keyed by way, so that displaces
a real region's row: nothing here is committed, and the rollback puts it back.

    docker compose -f deploy/docker-compose.yml up -d
    uv run pytest tests/contract/test_way_aadt_table.py -m network
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

pytestmark = pytest.mark.network

DSN = os.environ.get("LONGRUN_POSTGIS_DSN", "postgresql://longrun:longrun@localhost:5432/longrun")
REGION = "contract-test-m31"


@pytest.fixture
def conn() -> Iterator[Any]:
    psycopg = pytest.importorskip("psycopg")
    try:
        connection = psycopg.connect(DSN, connect_timeout=5)
    except psycopg.OperationalError as exc:
        pytest.skip(f"no PostGIS at {DSN}: {exc}")
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT to_regclass('osm.ways'), to_regclass('osm.way_aadt')")
            ways, volumes = cur.fetchone()
        if ways is None or volumes is None:
            pytest.skip("no region built with HPMS volumes; run build-region first")
        yield connection
    finally:
        connection.rollback()
        connection.close()


class _NeverCommits:
    """The connection with `commit` a no-op, so the fixture's rollback undoes it all."""

    def __init__(self, connection: Any) -> None:
        self._connection = connection

    def cursor(self) -> Any:
        return self._connection.cursor()

    def commit(self) -> None:
        return None


def test_the_recorded_vintage_follows_the_volumes_and_goes_with_them(conn: Any) -> None:
    from shapely import from_wkb

    from longrun.regions import hpms
    from longrun.regions.lts import aadt_vintage

    with conn.cursor() as cur:
        cur.execute(
            "SELECT way_id, ST_AsBinary(geom) FROM osm.ways "
            "WHERE tags->>'highway' IN ('secondary', 'tertiary') AND ST_Length(geom::geography) "
            "BETWEEN 200 AND 2000 ORDER BY way_id LIMIT 1"
        )
        row = cur.fetchone()
    if row is None:
        pytest.skip("no secondary or tertiary way loaded; run build-region first")
    line = from_wkb(bytes(row[1]))
    held = _NeverCommits(conn)

    def build(*volumes: float) -> tuple[hpms.HpmsReport, bool]:
        sections = [hpms.Section(aadt=v, line=line, year=2025) for v in volumes]
        return hpms.compute(
            held, region=REGION, region_wkt=line.envelope.wkt, sections={"KS": (2025, sections)}
        )

    first, changed = build(12_000)
    assert changed and first.matched >= 1
    assert aadt_vintage(conn, REGION) == first.vintage

    again, changed = build(12_000)
    assert not changed and again.vintage == first.vintage

    moved, changed = build(15_000)
    assert changed and moved.vintage != first.vintage
    assert aadt_vintage(conn, REGION) == moved.vintage

    cleared, changed = build()
    assert changed and cleared.vintage is None
    assert aadt_vintage(conn, REGION) is None
