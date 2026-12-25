"""A source is as old as its data, whatever a build went through since (ADR 0088).

A refresh killed at its download, and the plain build after it, once left year-old terrain, counts
and rivers dated today: the build had loaded the same files again. `region-status` called them
current, and nothing would have renewed them for a year.

Each source is killed here with a real SIGKILL half way through its own download, and failed at the
same place, over a real PostGIS. The database is made for this file and dropped after it, and
the network is a handful of files.

    uv run pytest tests/contract/test_refresh_dating.py -m network
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import signal
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import LineString, box

from longrun.regions.build import RegionSpec, build_region
from longrun.regions.freshness import SOURCES, Age, ages

pytestmark = [pytest.mark.network, pytest.mark.postgis]

DSN = os.environ.get("LONGRUN_POSTGIS_DSN", "postgresql://longrun:longrun@localhost:5432/longrun")
INIT = Path(__file__).parents[2] / "deploy/postgis/init"

#: Longer ago than any source's cadence.
OLD = datetime.now(UTC).replace(microsecond=0) - timedelta(days=800)

#: The street in the extract, and the one a traffic count is of.
STREET = [(0.2, 0.5), (0.21, 0.5)]
STEPS = ["osm_graph", "layers", "hpms", "terrain"]

#: Read from their source at every load, with no file kept: a plain build does renew them.
LIVE = ("places", "buildings")
KEPT = ("osm", "gtfs", "hpms", "nhd", "tiger", "terrain")


@pytest.fixture(scope="module")
def dsn() -> Iterator[str]:
    """A database of this file's own."""
    psycopg = pytest.importorskip("psycopg")
    pytest.importorskip("osmium")
    name = f"longrun_dating_{os.getpid()}"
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
            yield own
        finally:
            server.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


class Network:
    """What every source answers with, and which of them the build dies at."""

    def __init__(self) -> None:
        self.dies: tuple[str, str] | None = None
        self.files: dict[str, bytes] = {}
        self.day = OLD

    def reach(self, source: str) -> None:
        import httpx

        if self.dies is None or self.dies[0] != source:
            return
        if self.dies[1] == "killed":
            os.kill(os.getpid(), signal.SIGKILL)
        raise httpx.ConnectError("the network went")

    def body(self, url: str) -> tuple[str, bytes]:
        if "tl_" in url:
            return "tiger", _boundary(url.rsplit("_", 1)[-1].removesuffix(".zip"))
        if "osm.invalid" in url:
            return "osm", _streets(self.day)
        return ("gtfs", _feed()) if "bus.invalid" in url else ("nhd", _rivers())

    @contextmanager
    def stream(self, method: str, url: str, **_: Any) -> Iterator[Any]:
        source, body = self.body(url)
        reach = self.reach

        class Response:
            status_code = 200

            def raise_for_status(self) -> None: ...

            def iter_bytes(self, size: int = 0) -> Iterator[bytes]:
                yield body[: len(body) // 2]
                reach(source)
                yield body[len(body) // 2 :]

        yield Response()

    def get(self, url: str, **_: Any) -> Any:
        import httpx

        text = hashlib.md5(self.body(url)[1]).hexdigest() if url.endswith(".md5") else "{}"
        return httpx.Response(200, text=text, request=httpx.Request("GET", url))


def _zip(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, body in files.items():
            archive.writestr(zipfile.ZipInfo(name, (2024, 5, 1, 0, 0, 0)), body)
    return out.getvalue()


def _boundary(level: str) -> bytes:
    row = {"GEOID": {"state": "29", "county": "29001", "place": "2900001"}[level]}
    frame = gpd.GeoDataFrame(
        [row | {"NAME": level, "STATEFP": "29"}], geometry=[box(0, 0, 1, 1)], crs="EPSG:4326"
    )
    return _zip({f"{level}.geojson": frame.to_json().encode()})


def _rivers() -> bytes:
    frame = gpd.GeoDataFrame(
        [{"permanent_identifier": "1", "gnis_name": "Creek", "ftype": 460}],
        geometry=[LineString([(0.5, 0.1), (0.5, 0.2)])],
        crs="EPSG:4326",
    )
    path = Path(os.environ["DATING_TMP"]) / "rivers.gpkg"
    if not path.exists():
        frame.to_file(path, layer="NHDFlowline", driver="GPKG")
    return _zip({"rivers.gpkg": path.read_bytes()})


def _streets(day: datetime) -> bytes:
    import osmium
    from osmium.osm.mutable import Node, Way

    path = Path(os.environ["DATING_TMP"]) / f"streets-{day:%Y%m%d}.osm.pbf"
    if not path.exists():
        header = osmium.io.Header()
        header.add_box(osmium.osm.Box(0, 0, 1, 1))
        header.set("osmosis_replication_timestamp", f"{day:%Y-%m-%dT%H:%M:%SZ}")
        writer = osmium.SimpleWriter(str(path), header=header)
        for node, at in enumerate(STREET, start=1):
            writer.add_node(Node(id=node, location=at, tags={}))
        writer.add_way(Way(id=1, nodes=[1, 2], tags={"highway": "primary", "name": "Main"}))
        writer.close()
    return path.read_bytes()


def _feed() -> bytes:
    return _zip(
        {
            "agency.txt": b"agency_id,agency_name,agency_url,agency_timezone\n"
            b"1,Bus,https://bus.invalid,America/Chicago\n",
            "stops.txt": b"stop_id,stop_name,stop_lat,stop_lon\na,A,0.5,0.2\nb,B,0.5,0.3\n",
            "routes.txt": b"route_id,agency_id,route_short_name,route_type\nr,1,1,3\n",
            "trips.txt": b"route_id,service_id,trip_id\nr,s,t\n",
            "stop_times.txt": b"trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            b"t,08:00:00,08:00:00,a,1\nt,08:10:00,08:10:00,b,2\n",
            "calendar.txt": b"service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
            b"start_date,end_date\ns,1,1,1,1,1,1,1,20240101,20301231\n",
        }
    )


class _Duck:
    """Stands in for duckdb over Overture's bucket."""

    def __init__(self, network: Network, source: str, rows: list[tuple[Any, ...]]) -> None:
        self.network, self.source, self.rows = network, source, rows

    def execute(self, _: str) -> _Duck:
        return self

    def fetchmany(self, _: int) -> list[tuple[Any, ...]]:
        taken, self.rows = self.rows, []
        if not taken:
            self.network.reach(self.source)  # Half way: some rows have come, and no more do.
        return taken

    def fetchall(self) -> list[tuple[Any, ...]]:
        self.network.reach(self.source)
        return self.rows

    def close(self) -> None: ...


@pytest.fixture
def network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Network:
    from longrun.core.data import national, overture, padus, places
    from longrun.regions import clip, hpms, terrain

    net = Network()
    (tmp_path / "made").mkdir()
    monkeypatch.setenv("DATING_TMP", str(tmp_path / "made"))
    monkeypatch.setenv("LONGRUN_TERRAIN_DIR", str(tmp_path / "terrain"))
    monkeypatch.setattr("httpx.stream", net.stream)
    monkeypatch.setattr("httpx.get", net.get)
    monkeypatch.setattr(national, "newest_tiger_year", lambda _: national.TIGER_YEAR)
    monkeypatch.setattr(padus, "load_padus", lambda *_: 1)
    monkeypatch.setattr(
        clip, "clip_extracts", lambda sources, out, *_, **__: shutil.copy(sources[0], out)
    )

    # Overture: a shop and a building.
    shop = ("p", "cafe", "Cafe", 0.99, None, 0.2, 0.5, ["meta"])
    house = ("h", 5.0, None, box(0.3, 0.3, 0.301, 0.301).wkb, ["ODbL-1.0"])
    for module, source, row in ((places, "places", shop), (overture, "buildings", house)):
        monkeypatch.setattr(module, "latest_release", lambda: "2026-12-16.0")
        monkeypatch.setattr(module, "connect", lambda s=source, r=row: _Duck(net, s, [r]))

    def counts(url: str, params: Any = None, **_: Any) -> dict[str, Any]:
        net.reach("hpms")
        section = {"aadt": 9000, "f_system": 3, "route_id": "1", "route_name": "Main"}
        line = {"type": "LineString", "coordinates": STREET}
        return {"features": [{"type": "Feature", "properties": section, "geometry": line}]}

    monkeypatch.setattr(national, "get_json", counts)
    monkeypatch.setattr(hpms, "newest_year", lambda *_: 2023)

    def dem(*args: Any) -> Path:
        net.reach("terrain")
        Path(args[-1]).write_bytes(b"dem")
        return Path(args[-1])

    monkeypatch.setattr(terrain, "stage_dem", dem)
    monkeypatch.setattr(terrain, "published_tiles", lambda _: ["n01e000"])
    monkeypatch.setattr(terrain, "_dated", lambda _, name: f"{name}@2024-01-01")
    monkeypatch.setattr(terrain, "index_bounds", lambda _: {"tiles": []})
    monkeypatch.setattr(terrain, "find_lidar", lambda *_: [])
    return net


class Region:
    """A region in a folder and a database, with everything in it `OLD`."""

    def __init__(self, root: Path, dsn: str, network: Network) -> None:
        self.root, self.dsn, self.network = root, dsn, network
        polygon = root / "here.geojson"
        gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)], crs="EPSG:4326").to_file(polygon)
        self.spec = RegionSpec(
            name="here",
            polygon=polygon,
            osm_extract=root / "osm/here.osm.pbf",
            osm_sources=["https://osm.invalid/state.osm.pbf"],
            huc4=["0101", "0102"],
            gtfs={"bus": {"path": root / "gtfs/bus.zip", "url": "https://bus.invalid/bus.zip"}},
            downloads=root / "national",
        )

    def build(self, *refresh: str) -> list[str]:
        import psycopg

        with psycopg.connect(self.dsn) as connection:
            manifest = build_region(
                self.spec,
                connection,
                self.root / "here.build.json",
                only=STEPS,
                refresh=list(refresh),
                log=lambda _: None,
            )
        return [f"{name}: {step.detail}" for name, step in manifest.steps.items() if not step.done]

    def ages(self) -> dict[str, Age]:
        import psycopg

        with psycopg.connect(self.dsn) as connection:
            return {age.source: age for age in ages(connection, self.spec)}

    def grow_old(self) -> None:
        import psycopg

        for folder in ("osm", "gtfs", "national"):
            for path in (self.root / folder).rglob("*"):
                os.utime(path, (OLD.timestamp(), OLD.timestamp()))
        with psycopg.connect(self.dsn) as connection:
            connection.execute("UPDATE meta.layer_vintage SET loaded_at = %s", (OLD,))
        index = self.root / "terrain/here/index.json"
        staged = json.loads(index.read_text(encoding="utf-8"))
        staged["staged_at"] = OLD.isoformat()
        for layer in staged["layers"].values():
            layer.pop("staged_at", None)  # As every index before this had it: one for them all.
        index.write_text(json.dumps(staged), encoding="utf-8")


@pytest.fixture
def region(tmp_path: Path, dsn: str, network: Network) -> Iterator[Region]:
    import psycopg

    here = Region(tmp_path, dsn, network)
    assert here.build() == []
    here.grow_old()
    yield here
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute("DELETE FROM meta.layer_vintage")


def _killed(build: Callable[[], Any]) -> None:
    """Run it in a process of its own, which has to end by a SIGKILL."""
    pid = os.fork()
    if pid == 0:  # pragma: no cover - the child, which nothing measures
        try:
            build()
        finally:
            os._exit(1)
    _, status = os.waitpid(pid, 0)
    assert os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL, status


@pytest.mark.skipif(not hasattr(os, "fork"), reason="kills a process it forks")
@pytest.mark.parametrize("how", ["killed", "failed"])
@pytest.mark.parametrize("source", [*KEPT, *LIVE])
def test_a_refresh_that_dies_renews_no_date(region: Region, source: str, how: str) -> None:
    known = {s.name for s in SOURCES} - {"padus"}
    before = region.ages()
    assert {name for name, age in before.items() if age.state == "STALE"} == known

    region.network.dies = (source, how)
    region.network.day = datetime.now(UTC)
    if how == "killed":
        _killed(lambda: region.build(source))
    else:
        region.build(source)
    assert region.ages()[source] == before[source]

    if source in LIVE:
        # The build after it asks the source again. Still down, it is as old as it was.
        region.network.dies = (source, "failed")
        region.build()
        assert region.ages()[source] == before[source]
        region.network.dies = None
        region.build(source)
    else:
        # The build after it loads what is on disk, which is what was there before.
        region.network.dies = None
        assert region.build() == []
        after = region.ages()
        assert {name: after[name] for name in KEPT} == {name: before[name] for name in KEPT}
        assert _status(region)[source] == "STALE"
        assert region.build(source) == []
    assert region.ages()[source].state == "current"


def _status(region: Region) -> dict[str, str]:
    """`longrun region-status here`, which has to exit as it does for old data."""
    from typer.testing import CliRunner

    from longrun.cli.main import app

    folder = region.root / "deploy/regions"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "routers.yaml").write_text("regions: {}\n", encoding="utf-8")
    (folder / "here.yaml").write_text(region.spec.model_dump_json(), encoding="utf-8")
    was = Path.cwd()
    os.chdir(region.root)
    try:
        result = CliRunner().invoke(app, ["region-status", "here", "--dsn", region.dsn])
    finally:
        os.chdir(was)
    assert result.exit_code == 1, result.output
    lines = [line.strip().split(": ", 1) for line in result.output.splitlines() if ": " in line]
    return {name: rest.split(",")[0] for name, rest in lines}


@pytest.mark.skipif(not hasattr(os, "fork"), reason="kills a process it forks")
def test_boundaries_of_which_half_are_new_are_not_new(region: Region) -> None:
    """The states and counties are in and the places are not. They are one source."""
    from longrun.core.data import national

    real = national.load_frame
    before = region.ages()["tiger"]

    def places_never_come(connection: Any, frame: Any, spec: Any, **kwargs: Any) -> int:
        if spec is national.TIGER and frame["level"].iloc[0] == "place":
            os.kill(os.getpid(), signal.SIGKILL)
        return real(connection, frame, spec, **kwargs)

    def build() -> None:
        national.load_frame = places_never_come
        region.build("tiger")

    _killed(build)
    assert region.ages()["tiger"] == before


def test_a_basin_the_spec_gained_is_missing_until_it_is_loaded(region: Region) -> None:
    region.spec.huc4.append("0103")
    assert region.ages()["nhd"].lacking == "not loaded: 0103"
    region.build("nhd")
    assert region.ages()["nhd"].state == "current"
