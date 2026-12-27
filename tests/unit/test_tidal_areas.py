"""A run on a beach or a tidal flat is told of the tide, way or no way (scope 7.6, ADR 0156).

A beach is an area on the map. Only ways were read, none of which is one, so 4 km along Ocean Beach
at high water had no word of it.
"""

from __future__ import annotations

import warnings
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from shapely import from_wkb
from shapely.geometry import LineString, Polygon, box
from tests.unit.test_scorer_access import (
    HIGH_WATER,
    TIDE_LAT,
    TIDE_LON,
    TIDE_STEP_DEG,
    _record_tide,
    _summary,
    _tide_ctx,
    _tide_route,
)
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.data.cache import SqliteCache
from longrun.core.data.tidal_areas import create_statements, ground_kind
from longrun.core.geo.gpx import gpx_write, normalize
from longrun.core.geo.segments import segment_route
from longrun.core.models.geometry import Route
from longrun.core.models.measurement import FlagKind, Tier
from longrun.core.models.plan import Plan
from longrun.core.models.request import PlanRequest, TimeWindow
from longrun.core.plan.opening import when_open
from longrun.core.scorers.access_hours import access_hours
from longrun.core.scorers.start_time_optimizer import start_time_optimizer

#: About a metre of longitude there.
M = 1.0 / 88_000.0

#: The whole of `_tide_route`, 100 m to either side.
ALL_OF_IT = box(TIDE_LON - 100 * M, TIDE_LAT - 0.001, TIDE_LON + 100 * M, TIDE_LAT + 0.011)


def _ground(root: Path, *areas: tuple[str, Any]) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        gpd.GeoDataFrame(
            {"area_id": range(len(areas)), "kind": [kind for kind, _ in areas]},
            geometry=[shape for _, shape in areas],
            crs="EPSG:4326",
        ).to_file(root / "tidal_areas.gpkg", driver="GPKG")


def _way(root: Path, tags: dict[str, str], east_m: float = 0.0) -> None:
    """One way as long as the route, so far beside it. With no tags, one nobody is on."""
    x = TIDE_LON + east_m * M
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        gpd.GeoDataFrame(
            [{"way_id": 1, "highway": "path", **tags}],
            geometry=[LineString([(x, TIDE_LAT), (x, TIDE_LAT + 11 * TIDE_STEP_DEG)])],
            crs="EPSG:4326",
        ).to_file(root / "ways.gpkg", driver="GPKG")


def _score(
    root: Path, arrival: datetime = HIGH_WATER, *, on_way: bool = False, route: Route | None = None
) -> Any:
    route = route or _tide_route()
    ways: list[int | None] = [1 if on_way else None] * len(route.points)
    segments = segment_route(route, way_ids=ways, max_len_m=10_000.0)
    _record_tide(root / "tide.sqlite")
    with SqliteCache(root / "tide.sqlite", offline=True) as cache:
        return access_hours(route, segments, _tide_ctx(root, cache), [arrival] * len(route.points))


def _tide_rows(result: Any) -> list[Any]:
    return [row for row in result.coverage if row.kind == "tidal_ground"]


# --- the ground the line is on ---------------------------------------------------------


def test_a_line_drawn_on_a_beach_is_told_of_high_water(tmp_path: Path) -> None:
    _way(tmp_path, {})
    _ground(tmp_path, ("beach", ALL_OF_IT))
    result = _score(tmp_path)
    [flag] = result.flags
    assert (flag.reason_code, flag.kind, flag.tier) == (
        "tide_conflict_at_eta",
        FlagKind.SOFT,
        Tier.COMFORT,
    )
    said = flag.detail or ""
    assert said.startswith("1.10 km on a beach, near high water when you get there, at 10:02")
    assert "high water 10:02 at 1.69 m MLLW" in said
    assert said.endswith("The map does not say how far up the beach the tide comes")
    assert "under water" not in said and "clear" not in said
    assert _summary(result)["tide_conflicts"] == 1


def test_a_beach_away_from_high_water_is_asked_and_not_flagged(tmp_path: Path) -> None:
    _way(tmp_path, {})
    _ground(tmp_path, ("beach", ALL_OF_IT))
    result = _score(tmp_path, HIGH_WATER + timedelta(minutes=95))
    assert result.flags == []
    [row] = _tide_rows(result)
    assert row.checked and row.source == "noaa_coops"


@pytest.mark.parametrize("edge_m", [0.0, 3.0])
def test_beside_a_beach_or_along_its_edge_is_not_on_it(tmp_path: Path, edge_m: float) -> None:
    """A promenade is a few metres from the sand, and is often what a beach is drawn to."""
    _way(tmp_path, {})
    west, south, _, north = ALL_OF_IT.bounds
    _ground(tmp_path, ("beach", box(west, south, TIDE_LON - edge_m * M, north)))
    result = _score(tmp_path)
    assert result.flags == [] and _tide_rows(result) == []


@pytest.mark.parametrize("kind", ["beach", "tidal"])
@pytest.mark.parametrize(
    "tags",
    [
        {"bridge": "yes", "surface": "dirt"},
        {"bridge": "boardwalk"},
        {"tunnel": "yes"},
        {"man_made": "pier"},
        {"surface": "asphalt"},
        {"surface": "wood"},
        {"highway": "residential"},
        {"highway": "footway", "footway": "sidewalk"},
        {"tidal": "no"},
    ],
    ids=str,
)
def test_what_crosses_it_on_something_built_is_not_on_it(
    tmp_path: Path, tags: dict[str, str], kind: str
) -> None:
    _way(tmp_path, tags)
    _ground(tmp_path, (kind, ALL_OF_IT))
    result = _score(tmp_path, on_way=True)
    assert result.flags == [] and _tide_rows(result) == []


@pytest.mark.parametrize("tags", [{}, {"surface": "sand"}, {"highway": "footway"}], ids=str)
def test_a_path_over_a_beach_is_on_it(tmp_path: Path, tags: dict[str, str]) -> None:
    _way(tmp_path, tags)
    _ground(tmp_path, ("beach", ALL_OF_IT))
    assert len(_score(tmp_path, on_way=True).flags) == 1


def test_a_line_on_the_sand_matched_to_the_road_beside_it_is_on_the_sand(tmp_path: Path) -> None:
    """Revere Beach is 30 m wide, and a match reaches 25 m."""
    _way(tmp_path, {"highway": "secondary", "surface": "asphalt"}, east_m=20.0)
    _ground(tmp_path, ("beach", ALL_OF_IT))
    [flag] = _score(tmp_path, on_way=True).flags
    assert "1.10 km on a beach" in (flag.detail or "")


def _wandering(off_m: float) -> Route:
    """`_tide_route` as a watch has it: a point each 10 m, up to so far to either side."""
    turn = [0.0, 0.6, 1.0, 0.6, 0.0, -0.6, -1.0, -0.6]
    raw = [
        (TIDE_LAT + i * TIDE_STEP_DEG / 10, TIDE_LON + off_m * turn[i % 8] * M, None)
        for i in range(111)
    ]
    return Route(id="watch", points=normalize(raw))


def _flat_east_of(root: Path, edge_m: float, kind: str = "tidal") -> None:
    _, south, east, north = ALL_OF_IT.bounds
    _ground(root, (kind, box(TIDE_LON + edge_m * M, south, east, north)))


@pytest.mark.parametrize("kind", ["beach", "tidal"])
@pytest.mark.parametrize("surface", ["compacted", "gravel", "dirt", None])
def test_a_watch_beside_the_mud_is_not_a_run_in_it(
    tmp_path: Path, surface: str | None, kind: str
) -> None:
    """Hamilton Field's levee is 3 m from a flat, and its path is no more paved than the flat is."""
    _way(tmp_path, {"surface": surface} if surface else {})
    _flat_east_of(tmp_path, 3.0, kind)
    result = _score(tmp_path, on_way=True, route=_wandering(12.0))
    assert result.flags == [] and _tide_rows(result) == []


def test_a_line_well_off_the_path_beside_the_mud_is_in_it(tmp_path: Path) -> None:
    _way(tmp_path, {"surface": "gravel"}, east_m=-20.0)
    _flat_east_of(tmp_path, -3.0)
    [flag] = _score(tmp_path, on_way=True).flags
    assert "1.10 km of tidal flat" in (flag.detail or "")


def test_a_watch_on_a_path_across_the_mud_is_in_it(tmp_path: Path) -> None:
    """The path's two ends are dry, and that says nothing of its middle."""
    _way(tmp_path, {"surface": "gravel"})
    west, _, east, _ = ALL_OF_IT.bounds
    low, high = TIDE_LAT + 3 * TIDE_STEP_DEG, TIDE_LAT + 7 * TIDE_STEP_DEG
    _ground(tmp_path, ("tidal", box(west, low, east, high)))
    [flag] = _score(tmp_path, on_way=True, route=_wandering(5.0)).flags
    [[start, end]] = flag.ground_m
    assert end - start == pytest.approx(400 * _wandering(5.0).length_m / 1100, abs=5.0)


@pytest.mark.parametrize(("long_m", "flags"), [(8.0, 0), (25.0, 0), (40.0, 1)])
def test_a_few_metres_of_an_outline_are_not_said(tmp_path: Path, long_m: float, flags: int) -> None:
    _way(tmp_path, {})
    west, _, east, _ = ALL_OF_IT.bounds
    low = TIDE_LAT + 5 * TIDE_STEP_DEG
    _ground(tmp_path, ("beach", box(west, low, east, low + long_m / 100 * TIDE_STEP_DEG)))
    result = _score(tmp_path)
    assert len(result.flags) == flags and len(_tide_rows(result)) == flags


def test_a_few_metres_of_a_way_the_tide_covers_are_said(tmp_path: Path) -> None:
    """A ford is as shut as a causeway."""
    route = _wandering(0.0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ends = [(p.lon, p.lat) for p in route.points]
        gpd.GeoDataFrame(
            {"way_id": [1, 2], "highway": "path", "tidal": [None, "yes"]},
            geometry=[LineString(ends), LineString(ends[50:53])],
            crs="EPSG:4326",
        ).to_file(tmp_path / "ways.gpkg", driver="GPKG")
    _ground(
        tmp_path,
        ("beach", box(0.0, 0.0, 1.0, 1.0)),
        ("tidal", LineString(ends[51:53]).buffer(5 * M)),
    )
    ways: list[int | None] = [2 if 50 <= i < 52 else 1 for i in range(len(route.points))]
    segments = segment_route(route, way_ids=ways, max_len_m=10_000.0)
    _record_tide(tmp_path / "tide.sqlite")
    with SqliteCache(tmp_path / "tide.sqlite", offline=True) as cache:
        result = access_hours(
            route, segments, _tide_ctx(tmp_path, cache), [HIGH_WATER] * len(route.points)
        )
    assert [flag.reason_code for flag in result.flags] == ["tide_conflict_at_eta"]


def test_a_beach_run_in_and_out_of_is_one_visit(tmp_path: Path) -> None:
    """Only what is inside is counted, and only that is where the flag is."""
    _way(tmp_path, {})
    west, south, east, north = ALL_OF_IT.bounds
    low, high = TIDE_LAT + 3 * TIDE_STEP_DEG, TIDE_LAT + 5 * TIDE_STEP_DEG
    _ground(
        tmp_path, ("beach", box(west, south, east, low)), ("beach", box(west, high, east, north))
    )
    [flag] = _score(tmp_path).flags
    assert "0.90 km on a beach" in (flag.detail or "")
    assert [[round(at, -1) for at in span] for span in flag.ground_m] == [[0, 300], [500, 1100]]


def test_a_tidal_flat_is_ground_the_tide_covers(tmp_path: Path) -> None:
    """In the safety tier, as a way that says `tidal=yes` is, and until half tide."""
    _way(tmp_path, {})
    _ground(tmp_path, ("tidal", ALL_OF_IT), ("beach", ALL_OF_IT))
    [flag] = _score(tmp_path, HIGH_WATER - timedelta(hours=2)).flags
    assert flag.tier is Tier.SAFETY and flag.kind is FlagKind.SOFT
    said = flag.detail or ""
    assert said.startswith("1.10 km of tidal flat, less than half a tide from high water")
    assert "taken to be clear from 13:02" in said
    late = _score(tmp_path, HIGH_WATER + timedelta(minutes=185))
    assert late.flags == [] and len(_tide_rows(late)) == 1


# --- none loaded, and none there -------------------------------------------------------


def _at_height(ele_m: float | None) -> Route:
    points = [(TIDE_LAT + i * TIDE_STEP_DEG, TIDE_LON, ele_m) for i in range(12)]
    return Route(id="tide", points=normalize(points))


def test_with_none_loaded_it_is_said_by_the_sea_and_nowhere_else(tmp_path: Path) -> None:
    _way(tmp_path, {})
    low = _score(tmp_path, route=_at_height(3.0))
    [row] = _tide_rows(low)
    assert (row.source, row.checked) == ("tidal_areas", False)
    assert "no beaches or tidal flats are loaded here" in row.reason
    assert low.flags == []
    # Phoenix is 330 m up, and nobody is told that its tides were not looked at.
    assert _tide_rows(_score(tmp_path, route=_at_height(330.0))) == []


def test_loaded_with_none_there_is_an_answer_and_says_nothing(tmp_path: Path) -> None:
    _way(tmp_path, {})
    (tmp_path / "tidal_areas.geojson").write_text('{"type": "FeatureCollection", "features": []}')
    assert _tide_rows(_score(tmp_path, route=_at_height(3.0))) == []


# --- what a plan and a start say of it -------------------------------------------------


def test_a_repair_of_a_line_on_a_beach_warns_of_it(tmp_path: Path) -> None:
    _way(tmp_path, {})
    _ground(tmp_path, ("beach", ALL_OF_IT))
    _record_tide(tmp_path / "tide.sqlite")
    line, out = tmp_path / "line.gpx", tmp_path / "out"
    gpx_write(_at_height(3.0), line)
    made = CliRunner().invoke(
        app,
        [
            *("repair", str(line), "--date", "2026-09-15", "--start", "10:00", "--score-only"),
            *("--offline", "--fixtures", str(tmp_path), "--cache", str(tmp_path / "tide.sqlite")),
            *("--out", str(out)),
        ],
    )
    assert made.exit_code == 0, made.output
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    [said] = [text for text in plan.warnings if "AT YOUR HOUR" in text]
    assert said.startswith("HIGH WATER AT YOUR HOUR, km 0.0: 1.10 km on a beach")
    assert "clear of it" not in said
    assert "how far up the beach the tide comes" in (out / "sheet.md").read_text(encoding="utf-8")


def test_a_start_is_chosen_away_from_high_water_on_a_beach(tmp_path: Path) -> None:
    """And is not said to be clear of it: which part of a beach is dry nobody knows."""
    _way(tmp_path, {})
    _ground(tmp_path, ("beach", ALL_OF_IT))
    route = _tide_route()
    segments = segment_route(route, way_ids=[None] * len(route.points), max_len_m=10_000.0)
    _record_tide(tmp_path / "tide.sqlite")
    etas = [HIGH_WATER.replace(hour=9, minute=i) for i in range(len(route.points))]
    with SqliteCache(tmp_path / "tide.sqlite", offline=True) as cache:
        ctx = _tide_ctx(tmp_path, cache)
        ctx.start_window = TimeWindow(earliest=time(9), latest=time(13))
        swept = start_time_optimizer(route, segments, ctx, etas)
        found = access_hours(route, segments, ctx, etas)
    request = PlanRequest(mode="repair", date=HIGH_WATER.date(), start_window=ctx.start_window)
    [said] = when_open([found, swept], etas, request)
    assert said.endswith("gets there away from high water.")


# --- what is loaded --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tags", "kind"),
    [
        ({"natural": "beach"}, "beach"),
        ({"natural": "beach", "tidal": "yes"}, "tidal"),
        ({"natural": "beach", "tidal": "no"}, None),
        ({"natural": "sand", "tidal": "yes"}, "tidal"),
        ({"natural": "shoal", "tidal": "yes"}, "tidal"),
        ({"natural": "sand"}, None),
        ({"natural": "wetland", "wetland": "tidalflat"}, "tidal"),
        ({"natural": "wetland", "wetland": "saltmarsh", "tidal": "yes"}, None),
        ({"natural": "wetland", "wetland": "marsh", "tidal": "yes"}, None),
        ({"natural": "water", "tidal": "yes"}, None),
        ({"waterway": "riverbank", "tidal": "yes"}, None),
        ({"leisure": "park"}, None),
    ],
    ids=str,
)
def test_what_an_area_is_to_the_tide(tags: dict[str, str], kind: str | None) -> None:
    assert ground_kind(tags) == kind


def _square(x: float, y: float) -> list[tuple[float, float]]:
    return [(x, y), (x + 0.01, y), (x + 0.01, y + 0.01), (x, y + 0.01)]


def _extract(path: Path) -> Path:
    """The coast is x = 0. A beach on it, one drawn as a relation, a lake's, a flat, a marsh."""
    osmium = pytest.importorskip("osmium")
    from osmium.osm.mutable import Node, Relation, Way

    beach, whole, lake = _square(0.0, 0.0), _square(0.001, 0.02), _square(0.3, 0.0)
    flat, marsh = _square(0.3, 0.05), _square(0.0, 0.05)
    at = [(0.0, -0.1), (0.0, 0.1), *beach, *whole, *lake, *flat, *marsh]
    writer = osmium.SimpleWriter(str(path), overwrite=True)
    for ref, where in enumerate(at, start=1):
        writer.add_node(Node(id=ref, location=where, tags={}))
    tidal = {"natural": "wetland", "wetland": "tidalflat"}
    for way, nodes, tags in (
        (10, [1, 2], {"natural": "coastline"}),
        (11, [3, 4, 5, 6, 3], {"natural": "beach"}),
        (12, [7, 8, 9], {}),
        (13, [9, 10, 7], {}),
        (14, [11, 12, 13, 14, 11], {"natural": "beach"}),
        (15, [15, 16, 17, 18, 15], tidal),
        (16, [19, 20, 21, 22, 19], {"natural": "wetland", "wetland": "saltmarsh"}),
    ):
        writer.add_way(Way(id=way, nodes=nodes, tags=tags))
    given = {"type": "multipolygon", "natural": "beach"}
    ring = [("w", 12, "outer"), ("w", 13, "outer")]
    writer.add_relation(Relation(id=7, members=ring, tags=given))
    writer.add_relation(Relation(id=8, members=[("w", 99, "outer")], tags=given))
    writer.close()
    return path


def test_beaches_by_the_sea_and_flats_are_read_from_an_extract(tmp_path: Path) -> None:
    from longrun.core.data.tidal_areas import read_tidal_areas

    areas, report = read_tidal_areas(_extract(tmp_path / "a.osm.pbf"))
    assert {area.area_id: area.kind for area in areas} == {11: "beach", -7: "beach", 15: "tidal"}
    [drawn] = [area for area in areas if area.area_id == -7]
    ring: Any = from_wkb(bytes.fromhex(drawn.wkb_hex))
    assert ring.equals(Polygon(_square(0.001, 0.02))), "a relation's ways put together"
    assert report.counts == {"beach": 2, "tidal": 1}
    assert (report.inland, report.broken) == (1, 1)
    assert "1 beach(es) not by the sea, 1 not whole" in report.line()


class _Recording:
    """A connection that keeps what it is told, and in which order."""

    def __init__(self) -> None:
        self.told: list[tuple[str, Any]] = []

    def __enter__(self) -> _Recording:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def cursor(self) -> _Recording:
        return self

    def execute(self, statement: str, given: Any = None) -> None:
        self.told.append((statement, given))

    executemany = execute

    def commit(self) -> None:
        self.told.append(("COMMIT", None))


def test_a_load_puts_a_regions_areas_in_place_of_its_own_and_dates_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.cli import region as cli

    told = _Recording()
    monkeypatch.setattr(cli, "_connect", lambda dsn: told)
    extract = _extract(tmp_path / "a.osm.pbf")
    made = CliRunner().invoke(app, ["load-tidal-areas", str(extract), "--region", "here"])
    assert made.exit_code == 0, made.output
    assert "here: 3 area(s) the tide comes to (2 beach, 1 tidal)" in made.output
    statements = [statement for statement, _ in told.told]
    assert statements[: len(create_statements())] == create_statements()
    gone, put, dated, done = told.told[len(create_statements()) :]
    assert gone == ("DELETE FROM osm_tidal.tidal_areas WHERE region = %s", ("here",))
    assert put[0].startswith("INSERT INTO osm_tidal.tidal_areas")
    assert sorted(row[:3] for row in put[1]) == [
        ("here", -7, "beach"),
        ("here", 11, "beach"),
        ("here", 15, "tidal"),
    ]
    assert "meta.layer_vintage" in dated[0]
    assert dated[1][:3] == ("osm_tidal", "openstreetmap", "here")
    assert done[0] == "COMMIT"
    touched = {word for statement in statements for word in statement.split() if "." in word}
    assert not [name for name in touched if name.startswith(("osm.", "osm_lts."))]


@pytest.mark.parametrize("refresh", [set(), {"osm"}, {"tidal_areas"}], ids=str)
def test_a_region_build_fills_the_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refresh: set[str]
) -> None:
    from longrun.core.data import osm, tidal_areas
    from longrun.regions.build import (
        BuildContext,
        BuildManifest,
        RegionSpec,
        StepRecord,
        step_layers,
    )

    extract = _extract(tmp_path / "here.osm.pbf")
    loads: list[str] = []

    class Stop(Exception):
        """What comes after is other sources'."""

    def tidal(path: Path, connection: Any, region: str) -> Any:
        assert (path, region) == (extract, "here")
        loads.append("tidal_areas")
        raise Stop

    def streets(*_: Any, **__: Any) -> Any:
        loads.append("osm")
        return osm.LoadReport(vintage="2026-12-24")

    monkeypatch.setattr(osm, "load_extract", streets)
    monkeypatch.setattr(tidal_areas, "load_tidal_areas", tidal)
    manifest = BuildManifest(region="here")
    if refresh:
        manifest.record("layers", StepRecord(status="done"))
    spec = RegionSpec(name="here", polygon=tmp_path / "here.geojson", osm_extract=extract)
    ctx = BuildContext(
        spec=spec,
        connection=_Recording(),
        manifest=manifest,
        manifest_path=tmp_path / "b.json",
        refresh=frozenset(refresh),
    )
    with pytest.raises(Stop):
        step_layers(ctx)
    assert loads == (["tidal_areas"] if refresh == {"tidal_areas"} else ["osm", "tidal_areas"])
