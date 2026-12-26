"""One region's load leaves every other region's rows alone (scope 13, ADR 0088).

Every region shares one set of tables. A load therefore has two ways to be wrong that no
single-region test can see: it can overwrite a row another region put there, and it can keep
a row its own source has since withdrawn. Both are asked here of the real SQL, in a scratch
schema that is dropped afterwards.

    uv run pytest tests/contract/test_region_scoping.py -m network
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import box

from longrun.core.data.ddl import EmptyAnswer
from longrun.core.data.national import load_frame
from longrun.core.data.padus import PADUS
from longrun.core.models.geometry import BBox

pytestmark = [pytest.mark.network, pytest.mark.postgis]

DSN = os.environ.get("LONGRUN_POSTGIS_DSN", "postgresql://longrun:longrun@localhost:5432/longrun")
SCHEMA = "scoping_contract_scratch"
HERE, THERE = "scoping-here", "scoping-there"

#: Two regions' boxes, well apart.
HERE_BOX = (0.0, 0.0, 1.0, 1.0)
THERE_BOX = (10.0, 0.0, 11.0, 1.0)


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
        connection.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        connection.execute(
            "DELETE FROM meta.layer_vintage WHERE region = ANY(%s)", ([HERE, THERE],)
        )
        connection.commit()


def _parks(*units: tuple[str, float]) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(
        [{"unit_id": name, "name": name, "agency": "CITY"} for name, _ in units],
        geometry=[box(x, 0.1, x + 0.1, 0.2) for _, x in units],
        crs="EPSG:4326",
    )


def _ids(conn: Any, table: str, key: str) -> list[Any]:
    return [r[0] for r in conn.execute(f"SELECT {key} FROM {SCHEMA}.{table} ORDER BY 1").fetchall()]


def test_a_withdrawn_park_goes_and_another_regions_parks_stay(conn: Any) -> None:
    spec = replace(PADUS, schema=SCHEMA)
    load_frame(conn, _parks(("there", 10.2)), spec, region=THERE, replaces=THERE_BOX)
    load_frame(conn, _parks(("kept", 0.2), ("gone", 0.6)), spec, region=HERE, replaces=HERE_BOX)
    load_frame(conn, _parks(("kept", 0.2), ("new", 0.4)), spec, region=HERE, replaces=HERE_BOX)
    assert _ids(conn, "units", "unit_id") == ["kept", "new", "there"]


def test_a_source_that_answered_nothing_empties_nothing(conn: Any) -> None:
    spec = replace(PADUS, schema=SCHEMA)
    load_frame(conn, _parks(("kept", 0.2)), spec, region=HERE, replaces=HERE_BOX)
    first = _loaded_at(conn)
    with pytest.raises(EmptyAnswer):
        load_frame(conn, _parks(), spec, region=HERE, replaces=HERE_BOX)
    conn.rollback()
    assert _ids(conn, "units", "unit_id") == ["kept"]
    assert _loaded_at(conn) == first, "nor is the old layer dated today"


def _loaded_at(conn: Any) -> Any:
    return conn.execute(
        "SELECT loaded_at, vintage FROM meta.layer_vintage WHERE region = %s AND layer_schema = %s",
        (HERE, SCHEMA),
    ).fetchall()


def _extract(path: Path, bounds: tuple[float, float, float, float], ways: dict[int, float]) -> Path:
    """A `.pbf` clipped to `bounds` holding one short street per id, at the given longitude."""
    osmium = pytest.importorskip("osmium")
    from osmium.osm.mutable import Node, Way

    header = osmium.io.Header()
    header.add_box(osmium.osm.Box(*bounds))
    writer = osmium.SimpleWriter(str(path), header=header, overwrite=True)
    for way, lon in ways.items():
        writer.add_node(Node(id=way * 10, location=(lon, 0.5), tags={}))
        writer.add_node(Node(id=way * 10 + 1, location=(lon + 0.01, 0.5), tags={}))
    for way in ways:
        nodes = [way * 10, way * 10 + 1]
        writer.add_way(Way(id=way, nodes=nodes, tags={"highway": "residential"}))
    writer.close()
    return path


def test_a_street_osm_deleted_goes_and_another_regions_streets_stay(
    conn: Any, tmp_path: Path
) -> None:
    from longrun.core.data.osm import load_extract

    there = _extract(tmp_path / "there.osm.pbf", THERE_BOX, {9: 10.5})
    first = _extract(tmp_path / "first.osm.pbf", HERE_BOX, {1: 0.2, 2: 0.4})
    second = _extract(tmp_path / "second.osm.pbf", HERE_BOX, {1: 0.2, 3: 0.6})
    load_extract(there, conn, region=THERE, schema=SCHEMA)
    load_extract(first, conn, region=HERE, schema=SCHEMA)
    report = load_extract(second, conn, region=HERE, schema=SCHEMA)
    assert _ids(conn, "ways", "way_id") == [1, 3, 9]
    assert report.removed == 1


def test_an_older_extract_over_a_newer_ones_edge_takes_nothing_from_it(
    conn: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #17, minor 2: a region rebuilt from last month's clip took out the streets its
    neighbour had brought last week."""
    from longrun.core.data import osm

    west, east = (0.0, 0.0, 1.0, 1.0), (0.5, 0.0, 1.5, 1.0)
    days = {"old": "2026-11-01T00:00:00Z", "new": "2026-12-01T00:00:00Z"}
    monkeypatch.setattr(osm, "extract_vintage", lambda path: days[Path(path).name.split(".")[0]])
    old = _extract(tmp_path / "old.osm.pbf", west, {1: 0.2, 2: 0.7, 4: 0.8})
    new = _extract(tmp_path / "new.osm.pbf", east, {2: 0.6, 3: 0.9})
    osm.load_extract(old, conn, region=HERE, schema=SCHEMA)
    osm.load_extract(new, conn, region=THERE, schema=SCHEMA)
    assert _ids(conn, "ways", "way_id") == [1, 2, 3], "4 is gone from the newer one"
    osm.load_extract(old, conn, region=HERE, schema=SCHEMA)
    assert _ids(conn, "ways", "way_id") == [1, 2, 3]
    (at,) = conn.execute(f"SELECT ST_XMin(geom) FROM {SCHEMA}.ways WHERE way_id = 2").fetchone()
    assert at == pytest.approx(0.6), "nor does the older one move a street back"


def test_an_extract_with_no_street_replaces_nothing(conn: Any, tmp_path: Path) -> None:
    from longrun.core.data.osm import load_extract

    load_extract(
        _extract(tmp_path / "a.osm.pbf", HERE_BOX, {1: 0.2}), conn, region=HERE, schema=SCHEMA
    )
    with pytest.raises(EmptyAnswer):
        load_extract(
            _extract(tmp_path / "b.osm.pbf", HERE_BOX, {}), conn, region=HERE, schema=SCHEMA
        )
    conn.rollback()
    assert _ids(conn, "ways", "way_id") == [1]


class _Duck:
    """Stands in for duckdb: hands back rows the way `fetchmany` does."""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def execute(self, _: str) -> _Duck:
        return self

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        taken, self.rows = self.rows[:size], self.rows[size:]
        return taken

    def close(self) -> None: ...


def test_a_demolished_building_goes_and_another_regions_stay(
    conn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.core.data import overture

    def load(region: str, bounds: tuple[float, float, float, float], **at: float) -> None:
        rows = [
            (name, 12.5, None, box(x, 0.1, x + 0.001, 0.101).wkb, ["ODbL-1.0"])
            for name, x in at.items()
        ]
        monkeypatch.setattr(overture, "connect", lambda: _Duck(rows))
        area = BBox(min_lon=bounds[0], min_lat=bounds[1], max_lon=bounds[2], max_lat=bounds[3])
        loaded = overture.load_buildings(conn, region, area, release="2026-12-16.0", schema=SCHEMA)
        assert loaded.count == len(at) and loaded.licences == {"ODbL-1.0": len(at)}

    load(THERE, THERE_BOX, there=10.2)
    load(HERE, HERE_BOX, kept=0.2, gone=0.6)
    load(HERE, HERE_BOX, kept=0.2, new=0.4)
    first = _loaded_at(conn)
    with pytest.raises(EmptyAnswer):
        load(HERE, HERE_BOX)
    conn.rollback()
    assert _loaded_at(conn) == first
    assert _ids(conn, "buildings", "id") == ["kept", "new", "there"]
    vintage = conn.execute(
        "SELECT vintage FROM meta.layer_vintage WHERE region = %s AND layer_schema = %s",
        (HERE, SCHEMA),
    ).fetchone()
    assert vintage == ("overture-2026-12-16.0",)


def test_two_layers_in_one_schema_are_dated_apart(conn: Any) -> None:
    """Places are renewed weekly and buildings quarterly, and both are `overture`. Joined, a
    plan pinned its buildings to `<buildings>+<places>`."""
    from longrun.core.data.postgis import PostGISLayerStore

    for source, vintage in (("overture_buildings", "b1"), ("overture_places", "p1")):
        conn.execute(
            "INSERT INTO meta.layer_vintage (layer_schema, source, region, vintage) "
            "VALUES ('overture', %s, %s, %s)",
            (source, HERE, vintage),
        )
    store = PostGISLayerStore(conn, region=HERE)
    assert (store.vintage("buildings"), store.vintage("places")) == ("b1", "p1")


def test_a_plan_is_pinned_to_the_ground_its_graph_was_built_over(conn: Any) -> None:
    """A route drawn with a hills term is a function of it, and the pin is the route's cache key."""
    from longrun.core.data.live import pin_region
    from longrun.core.models.plan import SnapshotPins
    from longrun.regions.build import record_elevation

    def pinned() -> str | None:
        return pin_region(SnapshotPins(), conn, HERE).graph_identity

    conn.execute(
        "INSERT INTO meta.layer_vintage (layer_schema, source, region, vintage) "
        "VALUES ('osm_lts', 'lts', %s, '2026+lts1')",
        (HERE,),
    )
    assert pinned() == "2026+lts1", "a graph from before elevation keys as it always did"
    for ground in ("3dep-13@2025-01-01", "3dep-13@2026-01-01"):
        record_elevation(conn, HERE, ground)
        assert pinned() == f"2026+lts1+{ground}"
    # One rebuilt to know its sidewalks is another graph: what it holds is remembered by name.
    record_elevation(conn, HERE, "3dep-13@2026-01-01", sidewalks=True)
    assert pinned() == "2026+lts1+3dep-13@2026-01-01+sidewalks"
    record_elevation(conn, HERE, None)
    assert pinned() == "2026+lts1"


def test_a_plan_is_pinned_to_the_traffic_counts_its_ways_carry(conn: Any) -> None:
    """The sheet had a line for it that nothing ever set (results/90)."""
    from longrun.core.data.live import pin_region
    from longrun.core.models.plan import SnapshotPins

    assert pin_region(SnapshotPins(), conn, HERE).hpms_vintage is None
    conn.execute(
        "INSERT INTO meta.layer_vintage (layer_schema, source, region, vintage) "
        "VALUES ('hpms', 'hpms', %s, 'KS2025.MO2025')",
        (HERE,),
    )
    assert pin_region(SnapshotPins(), conn, HERE).hpms_vintage == "KS2025.MO2025"


# --- which load a plan read (ADR 0116) --------------------------------------------------


def _loads(conn: Any, layer: str, table: str, region: str = HERE) -> dict[str, str]:
    from longrun.core.data.postgis import PostGISLayerStore

    return PostGISLayerStore(conn, {layer: f"{SCHEMA}.{table}"}, region=region).load_of(layer)


def test_a_second_load_of_the_same_release_is_another_load(conn: Any) -> None:
    """PAD-US is `padus-4.1` both times, and a kept file is dated the day it was fetched."""
    spec, then = replace(PADUS, schema=SCHEMA), datetime(2026, 12, 1, tzinfo=UTC)
    mine: dict[str, Any] = {"region": HERE, "replaces": HERE_BOX, "vintage": "padus-4.1"}
    load_frame(conn, _parks(("kept", 0.2)), spec, **mine, as_of=then)
    first, dated = _loads(conn, "parks", "units"), _loaded_at(conn)
    assert first and _loads(conn, "parks", "units") == first
    load_frame(conn, _parks(("there", 10.2)), spec, region=THERE, replaces=THERE_BOX)
    assert _loads(conn, "parks", "units") == first, "another region's load is not this one's"
    load_frame(conn, _parks(("new", 0.4)), spec, **mine, as_of=then)
    second = _loads(conn, "parks", "units")
    assert _loaded_at(conn) == dated, "neither its date nor its vintage says so"
    assert second.keys() == first.keys() and second != first
    assert _loads(conn, "parks", "nowhere") == {}


def _recorded(conn: Any, source: str, region: str = HERE, schema: str = SCHEMA) -> None:
    conn.execute(
        "INSERT INTO meta.layer_vintage (layer_schema, source, region, vintage) "
        "VALUES (%s, %s, %s, 'v') ON CONFLICT (layer_schema, source, region) "
        "DO UPDATE SET vintage = excluded.vintage",
        (schema, source, region),
    )
    conn.commit()


def test_a_layer_is_of_its_own_sources_and_of_what_is_read_beside_it(conn: Any) -> None:
    conn.execute(f"CREATE SCHEMA {SCHEMA}")
    for table in ("buildings", "ways", "stops"):
        conn.execute(f"CREATE TABLE {SCHEMA}.{table} (id int)")
    conn.execute(f"CREATE TABLE {SCHEMA}.feeds (feed text, loaded_at timestamptz DEFAULT now())")
    conn.execute(f"INSERT INTO {SCHEMA}.feeds VALUES ('bus'), ('ferry')")
    for source in ("overture_buildings", "overture_places", "gtfs_bus"):
        _recorded(conn, source)
    buildings = _loads(conn, "buildings", "buildings")
    _recorded(conn, "overture_places")
    assert set(buildings) == {"overture_buildings"}
    assert _loads(conn, "buildings", "buildings") == buildings

    streets = _loads(conn, "ways", "ways")
    _recorded(conn, "hpms", schema="hpms")
    assert set(_loads(conn, "ways", "ways")) - set(streets) == {"hpms"}, "its counts are joined on"

    stops = _loads(conn, "transit_stops", "stops")
    conn.execute(f"UPDATE {SCHEMA}.feeds SET loaded_at = now() WHERE feed = 'ferry'")
    conn.commit()
    assert _loads(conn, "transit_stops", "stops") == stops, "a feed this region does not have"
    conn.execute(f"UPDATE {SCHEMA}.feeds SET loaded_at = now() WHERE feed = 'bus'")
    conn.commit()
    moved = _loads(conn, "transit_stops", "stops")
    assert {name for name in stops if stops[name] != moved[name]} == {"gtfs_bus"}


def _boundaries(conn: Any, monkeypatch: pytest.MonkeyPatch, *names: str) -> Any:
    """The real `load_tiger` over a scratch table; a state with no name fails to download."""
    from longrun.core.data import national

    def download(url: str, *_: Any, **__: Any) -> Path:
        name = dict(zip(("20", "29"), names, strict=False)).get(url.split("_")[2])
        if name is None:
            raise ConnectionError(url)
        return Path(name)

    def read(path: Path) -> gpd.GeoDataFrame:
        row = {"GEOID": f"{path}"[-7:], "NAME": f"{path}"[:-8]}
        return gpd.GeoDataFrame([row], geometry=[box(0.1, 0.1, 0.2, 0.2)], crs="EPSG:4326")

    monkeypatch.setattr(national, "TIGER", replace(national.TIGER, schema=SCHEMA))
    monkeypatch.setattr(national, "download", download)
    monkeypatch.setattr(national, "read_zipped_vector", read)
    monkeypatch.setattr(national, "fetched_at", lambda *_: datetime(2026, 12, 1, tzinfo=UTC))
    return lambda region: national.load_tiger(conn, region, ["20", "29"], levels=["place"])


def test_boundaries_that_failed_on_the_last_state_are_still_the_old_ones(
    conn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #141, 1: the names had changed, on a sheet that said it was the same map."""
    import psycopg

    _boundaries(conn, monkeypatch, "Lenexa 2039075", "Joplin 2937592")(HERE)
    first = _loads(conn, "boundaries", "boundaries")
    load = _boundaries(conn, monkeypatch, "Rose City 2039075")
    with pytest.raises(ConnectionError):
        load(HERE)
    with psycopg.connect(DSN) as reader:
        names = reader.execute(f"SELECT name FROM {SCHEMA}.boundaries ORDER BY 1").fetchall()
        assert [name for (name,) in names] == ["Joplin", "Lenexa"]
        assert _loads(reader, "boundaries", "boundaries") == first
    conn.rollback()


def test_a_column_to_add_shuts_nobody_out_while_the_files_are_downloaded(
    conn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #144, B1: its lock was held over every download, and a plan has 20 s for a read."""
    import psycopg

    from longrun.core.data import national

    load = _boundaries(conn, monkeypatch, "Lenexa 2039075", "Joplin 2937592")
    load(HERE)
    conn.execute(f"ALTER TABLE {SCHEMA}.boundaries DROP COLUMN name")
    conn.commit()
    given, read = national.download, []

    def download(url: str, *args: Any, **kwargs: Any) -> Path:
        with psycopg.connect(DSN, options="-c statement_timeout=2000") as reader:
            read.append(reader.execute(f"SELECT count(*) FROM {SCHEMA}.boundaries").fetchone())
        return given(url, *args, **kwargs)

    monkeypatch.setattr(national, "download", download)
    load(HERE)
    assert read == [(2,), (2,)]


def test_a_state_two_regions_share_is_loaded_for_both(
    conn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #141, 2: Kansas City and the Ozarks read one set of Missouri's places."""
    load = _boundaries(conn, monkeypatch, "Lenexa 2039075", "Joplin 2937592")
    load(HERE)
    first = _loads(conn, "boundaries", "boundaries")
    load(THERE)
    assert _loads(conn, "boundaries", "boundaries") != first
    assert _loads(conn, "parks", "boundaries").keys() == first.keys(), "and only for these layers"


def test_every_regions_map_is_another_when_the_tables_were_emptied(
    conn: Any, tmp_path: Path
) -> None:
    from longrun.core.data.osm import load_extract

    here = _extract(tmp_path / "here.osm.pbf", HERE_BOX, {1: 0.2})
    there = _extract(tmp_path / "there.osm.pbf", THERE_BOX, {9: 10.5})
    load_extract(here, conn, region=HERE, schema=SCHEMA)
    first = _loads(conn, "ways", "ways")
    load_extract(there, conn, region=THERE, schema=SCHEMA)
    assert _loads(conn, "ways", "ways") == first
    load_extract(there, conn, region=THERE, schema=SCHEMA, truncate=True)
    assert _ids(conn, "ways", "way_id") == [9]
    assert _loads(conn, "ways", "ways") != first
