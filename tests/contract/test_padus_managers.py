"""Who manages a park, through the real tables (ADR 0121).

A region is loaded and a plan is made by two different queries, and both have to give a park's
manager one id. And `padus.units` was there before the manager's name was read, so a load has to
add the column without touching a region nobody reloaded. In a database of this file's own,
dropped afterwards.

    uv run pytest tests/contract/test_padus_managers.py -m network
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import box

from longrun.core.data.national import load_frame
from longrun.core.data.padus import PADUS
from longrun.core.data.postgis import PostGISLayerStore

pytestmark = [pytest.mark.network, pytest.mark.postgis]

DSN = os.environ.get("LONGRUN_POSTGIS_DSN", "postgresql://longrun:longrun@localhost:5432/longrun")
INIT = Path(__file__).parents[2] / "deploy/postgis/init"

#: `padus.units` as every region was loaded before the manager's name was read.
BEFORE = replace(PADUS, columns={k: v for k, v in PADUS.columns.items() if k != "manager"})

HERE_BOX = (0.0, 0.0, 2.0, 1.0)
THERE_BOX = (10.0, 0.0, 11.0, 1.0)


@pytest.fixture
def conn() -> Iterator[Any]:
    psycopg = pytest.importorskip("psycopg")
    name = f"longrun_managers_{os.getpid()}"
    try:
        server = psycopg.connect(DSN, connect_timeout=5, autocommit=True)
    except psycopg.OperationalError as exc:
        pytest.skip(f"no PostGIS at {DSN}: {exc}")
    with server:
        server.execute(f"CREATE DATABASE {name}")
        try:
            own = psycopg.conninfo.make_conninfo(DSN, dbname=name)
            with psycopg.connect(own, autocommit=True) as connection:
                for script in sorted(INIT.glob("*.sql")):
                    connection.execute(script.read_text(encoding="utf-8"))
                yield connection
        finally:
            server.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def _units(*rows: tuple[str, str, float, float]) -> gpd.GeoDataFrame:
    """Parks as `(name, manager, west, south)`, a tenth of a degree a side."""
    return gpd.GeoDataFrame(
        [
            {"unit_id": n, "name": n, "agency": "CITY", "agency_type": "LOC", "manager": m}
            for n, m, *_ in rows
        ],
        geometry=[box(x, y, x + 0.1, y + 0.1) for *_, x, y in rows],
        crs="EPSG:4326",
    )


def test_a_load_adds_the_managers_name_and_leaves_other_regions_as_they_were(conn: Any) -> None:
    old = _units(("There", "", 10.2, 0.1)).drop(columns="manager")
    load_frame(conn, old, BEFORE, region="there", replaces=THERE_BOX)
    load_frame(
        conn,
        _units(("Here", "City of Shawnee", 0.2, 0.1)),
        PADUS,
        region="here",
        replaces=HERE_BOX,
    )
    rows = conn.execute("SELECT name, manager FROM padus.units ORDER BY name").fetchall()
    assert rows == [("Here", "City of Shawnee"), ("There", None)]


def test_a_region_and_a_route_give_a_parks_manager_one_id(conn: Any) -> None:
    """Two states, so neither can fall back on the only one there is: the state a park is in
    comes from the ground both times."""
    from longrun.core.data.jurisdictions import route_jurisdictions
    from longrun.core.models.geometry import Route, RoutePoint
    from longrun.regions.build import jurisdictions_in

    conn.execute("CREATE SCHEMA IF NOT EXISTS tiger")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS tiger.boundaries (level text, geoid text, name text, "
        "statefp text, geom geometry(MultiPolygon, 4326))"
    )
    for level, geoid, statefp, west in (
        ("state", "20", "20", 0),
        ("state", "29", "29", 1),
        ("county", "20091", "20", 0),
        ("county", "29095", "29", 1),
    ):
        conn.execute(
            "INSERT INTO tiger.boundaries (level, geoid, name, statefp, geom) "
            "VALUES (%s, %s, %s, %s, ST_Multi(ST_MakeEnvelope(%s, 0, %s, 1, 4326)))",
            (level, geoid, geoid, statefp, west, west + 1),
        )
    parks = _units(
        ("Shawnee Mission", "City of Shawnee", 0.2, 0.45),
        ("Penn Valley Park", "Kansas City, City of", 1.4, 0.45),
        ("Nobody's", "Unknown", 1.7, 0.45),
        ("On the line", "City of Two States", 0.95, 0.45),
    )
    wanted = {
        "padus:CITY",
        "padus:CITY:20:city-of-shawnee",
        "padus:CITY:29",
        "padus:CITY:29:city-of-kansas-city",
    }

    spec = SimpleNamespace(name="here", shape=lambda: box(*HERE_BOX))
    route = Route(
        id="r",
        points=[RoutePoint(lat=0.5, lon=0.05 + i * 0.05, cum_dist_m=i * 5000.0) for i in range(38)],
    )

    def both() -> tuple[set[str], set[str]]:
        built = jurisdictions_in(SimpleNamespace(connection=conn, spec=spec))  # type: ignore[arg-type]
        store = PostGISLayerStore(conn)
        asked = route_jurisdictions(route, SimpleNamespace(layers=store))  # type: ignore[arg-type]
        return (
            {j.id for j in built if j.source == "padus"},
            {j.id for j in asked.jurisdictions if j.source == "padus"},
        )

    load_frame(conn, parks.drop(columns="manager"), BEFORE, region="here", replaces=HERE_BOX)
    old = {"padus:CITY", "padus:CITY:20", "padus:CITY:29"}
    assert both() == (old, old), "a region nobody has reloaded is asked about by class"

    load_frame(conn, parks, PADUS, region="here", replaces=HERE_BOX)
    assert both() == (wanted, wanted)


def test_who_runs_a_park_is_asked_of_its_own_state_and_box(conn: Any) -> None:
    from longrun.core.data.padus import managers_of

    conn.execute("CREATE SCHEMA IF NOT EXISTS tiger")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS tiger.boundaries (level text, geoid text, name text, "
        "statefp text, geom geometry(MultiPolygon, 4326))"
    )
    for statefp, west in (("20", 0), ("29", 1)):
        conn.execute(
            "INSERT INTO tiger.boundaries (level, geoid, name, statefp, geom) "
            "VALUES ('county', %s, 'x', %s, ST_Multi(ST_MakeEnvelope(%s, 0, %s, 1, 4326)))",
            (f"{statefp}001", statefp, west, west + 1),
        )
    parks = _units(
        ("Shawnee Mission", "City of Shawnee", 0.2, 0.45),
        ("Caenen", "City of Merriam", 0.5, 0.45),
        ("Nobody's", "DPW", 0.7, 0.45),
        ("Shawnee Mission", "City of Kansas City", 1.4, 0.45),
    )
    load_frame(conn, parks, PADUS, region="here", replaces=HERE_BOX)

    def found(box: tuple[float, float, float, float], park: str | None = None) -> list[str]:
        return managers_of(conn, "padus:CITY:20", box, park)

    shawnee, merriam = "padus:CITY:20:city-of-shawnee", "padus:CITY:20:city-of-merriam"
    assert found(HERE_BOX, "shawnee mission") == [shawnee], "Missouri has one of that name"
    assert found((0.0, 0.0, 0.4, 1.0), "Not A Park") == [], "not whoever is in the box"
    assert found((0.0, 0.0, 0.4, 1.0)) == [shawnee]
    assert found((0.0, 0.0, 0.65, 1.0)) == [merriam, shawnee]
    assert found((0.65, 0.0, 0.95, 1.0)) == ["padus:CITY:20"], "a department is not named"
    assert found((0.85, 0.0, 0.95, 1.0)) == []
