"""Where a line is in the water, it is said, and where (ADR 0157).

A person rating a recorded route found from a photograph that it was in San Francisco Bay for most
of a kilometre. The sheet said that it was "not on the walking network".
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import geopandas as gpd
import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, Point, box
from tests.unit.test_tidal_areas import _Recording, _square
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.water_areas import create_statements, pieces, sea, water_or_ground
from longrun.core.geo.gpx import normalize
from longrun.core.models.geometry import Route
from longrun.core.plan.between import between_points

LAT, LON = 37.80, -122.40
UP, EAST = 1 / 111_000, 1 / 88_000

# --- what is said of a line ------------------------------------------------------------


def _at(x: float, y: float) -> tuple[float, float]:
    return LON + x * EAST, LAT + y * UP


def _block(west: float, south: float, east: float, north: float) -> Any:
    return box(*_at(west, south), *_at(east, north))


class _Shore:
    """A street along y = 0, and whatever water and buildings there are to the north of it."""

    def __init__(
        self, *water: Any, kind: str = "inland", houses: tuple[Any, ...] = (), lacks: str = ""
    ) -> None:
        self.areas = {
            "water_areas": gpd.GeoDataFrame(
                {"kind": [kind] * len(water)}, geometry=list(water), crs=4326
            ),
            "buildings": gpd.GeoDataFrame(geometry=list(houses), crs=4326),
        }
        self.lacks = lacks

    def ways_in_corridor(self, corridor: object) -> gpd.GeoDataFrame:
        street = LineString([_at(-100, 0), _at(1100, 0)])
        return gpd.GeoDataFrame(
            {"way_id": [1], "highway": ["footway"]}, geometry=[street], crs=4326
        )

    def polygons_intersecting(self, corridor: object, layer: str) -> gpd.GeoDataFrame:
        if layer == self.lacks:
            raise LayerNotFound(layer)
        return self.areas[layer]


def _line(*metres: tuple[float, float]) -> Route:
    return Route(
        id="shore", points=normalize([(lat, lon, None) for lon, lat in (_at(*m) for m in metres)])
    )


#: A line 60 m out from the street, with a point every 20 m of it.
OUT = _line(*((x, 60.0) for x in range(0, 1001, 20)))


def _said(shore: _Shore, line: Route = OUT) -> list[str]:
    layers: Any = shore
    return between_points(line, layers)


def test_a_line_over_water_is_said_with_how_far_and_from_where_to_where() -> None:
    [said] = _said(_Shore(_block(100, 30, 400, 200), _block(700, 30, 900, 200)))
    assert "is in the water for 500 m where the map has no way over it" in said
    assert "at km 0.1 to 0.4, 0.7 to 0.9." in said
    assert "tide" not in said, "a lake has none"


def test_a_line_in_and_out_from_under_piers_is_in_one_place() -> None:
    water = [_block(x, 30, x + 60, 200) for x in range(100, 500, 100)]
    [said] = _said(_Shore(*water, kind="sea"))
    assert "for 240 m" in said and "at km 0.1 to 0.5." in said
    assert "or the tide was out" in said


def test_a_way_over_water_is_a_way_and_so_is_its_edge_to_a_watch() -> None:
    lake = _block(100, -100, 900, 200)
    assert _said(_Shore(lake), _line(*((x, 0.0) for x in range(0, 1001, 20)))) == []
    assert _said(_Shore(lake), _line(*((x, 6.0) for x in range(0, 1001, 20)))) == []
    corner = _block(500, 30, 512, 200)
    assert _said(_Shore(corner)) == [], "12 m is a corner cut, or a map that is a little off"


def test_ground_a_line_comes_back_over_counts_both_times() -> None:
    there = [(float(x), 60.0) for x in range(0, 501, 20)]
    back = _line(*there, *reversed(there[:-1]))
    [said] = _said(_Shore(_block(100, 30, 300, 200)), back)
    assert "for 400 m" in said and "at km 0.1 to 0.3, 0.7 to 0.9." in said


def test_a_building_on_piles_is_a_building() -> None:
    houses = (_block(100, 30, 200, 200),)
    indoors, afloat = _said(_Shore(_block(100, 30, 400, 200), kind="sea", houses=houses))
    assert "through buildings for 100 m" in indoors and "in the water for 200 m" in afloat


def test_with_no_map_of_the_water_it_is_said_that_nobody_looked() -> None:
    [said] = _said(_Shore(lacks="water_areas"))
    assert "goes into the water was not looked at everywhere" in said
    assert "no map of the water here" in said
    along = _line(*((x, 0.0) for x in range(0, 1001, 20)))
    assert _said(_Shore(lacks="water_areas"), along) == []
    drawn = [point.model_copy(update={"way_id": 1}) for point in OUT.points]
    water = _Shore(_block(100, 30, 400, 200))
    assert _said(water, OUT.model_copy(update={"points": drawn})) == [], "a router's own line"


# --- the sea, out of the coastline -----------------------------------------------------


def _holds(areas: list[Any], *where: tuple[float, float]) -> list[bool]:
    return [any(area.covers(Point(at)) for area in areas) for at in where]


def test_the_sea_is_to_the_right_of_the_coastline_and_an_island_is_not() -> None:
    shore = LineString([(0.0, -1.0), (0.0, 1.0)])
    # Land is to the left of it, so an island goes round against the clock.
    island = LineString([(0.4, 0.0), (0.5, 0.0), (0.5, 0.1), (0.4, 0.1), (0.4, 0.0)])
    places = (0.2, 0.3), (0.45, 0.05), (-0.2, 0.3)
    wet, unclear = sea(np.array([shore, island]), (-0.5, -0.5, 1.0, 0.5))
    assert (_holds(wet, *places), unclear) == ([True, False, False], 0)
    wet, _ = sea(np.array([shapely.reverse(shore)]), (-0.5, -0.5, 1.0, 0.5))
    assert _holds(wet, *places) == [False, False, True]


def test_a_coastline_with_a_piece_missing_is_no_sea_rather_than_a_town() -> None:
    broken = np.array([LineString([(0.0, -1.0), (0.0, 0.0)]), LineString([(0.0, 0.1), (0.0, 1.0)])])
    assert sea(broken, (-0.5, -0.5, 1.0, 0.5)) == ([], 1)


def test_a_large_area_is_cut_into_pieces_that_make_it_up() -> None:
    lake = Point(0, 0).buffer(1.0, quad_segs=500).difference(Point(0, 0).buffer(0.2))
    cut = list(pieces(lake))
    assert len(cut) > 4 and max(shapely.get_num_coordinates(cut)) <= 256
    assert shapely.union_all(cut).symmetric_difference(lake).area < 1e-9
    assert sum(each.area for each in cut) == pytest.approx(lake.area), "and none of it twice"


@pytest.mark.parametrize(
    ("tags", "what"),
    [
        ({"natural": "water"}, "water"),
        ({"natural": "water", "water": "river"}, "water"),
        ({"waterway": "riverbank"}, "water"),
        ({"landuse": "reservoir"}, "water"),
        ({"natural": "water", "intermittent": "yes"}, None),
        ({"landuse": "reservoir", "location": "underground"}, None),
        ({"man_made": "pier"}, "ground"),
        ({"natural": "beach"}, "ground"),
        ({"natural": "wetland"}, "ground"),
        ({"landuse": "basin"}, None),
        ({"natural": "wood"}, None),
    ],
)
def test_what_an_area_is_to_a_line_over_it(tags: dict[str, str], what: str | None) -> None:
    assert water_or_ground(tags) == what


# --- loading it --------------------------------------------------------------------------


def _extract(path: Path) -> Path:
    """The coast is x = 0. A pier out from it, a lake with a part of it dry, a pond in summer."""
    osmium = pytest.importorskip("osmium")
    from osmium.osm.mutable import Node, Relation, Way

    pier, lake, pond = _square(-0.005, 0.0), _square(-0.3, 0.0), _square(-0.3, 0.05)
    at = [(0.0, -0.1), (0.0, 0.1), *pier, *lake, *pond]
    clipped = osmium.io.Header()
    clipped.add_box(osmium.osm.Box(-0.5, -0.1, 0.5, 0.1))
    writer = osmium.SimpleWriter(str(path), header=clipped, overwrite=True)
    for ref, where in enumerate(at, start=1):
        writer.add_node(Node(id=ref, location=where, tags={}))
    for way, nodes, tags in (
        (10, [1, 2], {"natural": "coastline"}),
        (11, [3, 4, 5, 6, 3], {"man_made": "pier"}),
        (12, [7, 8, 9, 10, 7], {"natural": "water"}),
        (13, [11, 12, 13, 14, 11], {"natural": "water", "intermittent": "yes"}),
    ):
        writer.add_way(Way(id=way, nodes=nodes, tags=tags))
    gone = {"type": "multipolygon", "natural": "water"}
    writer.add_relation(Relation(id=8, members=[("w", 99, "outer")], tags=gone))
    writer.close()
    return path


@pytest.fixture
def extract(tmp_path: Path) -> Path:
    return _extract(tmp_path / "a.osm.pbf")


def test_lakes_and_the_sea_are_read_without_the_piers(extract: Path) -> None:
    from longrun.core.data.water_areas import read_water_areas

    areas, report = read_water_areas(extract)
    assert {(area.area_id, area.part, area.kind) for area in areas} == {
        (1, 0, "sea"),
        (12, 0, "inland"),
    }
    [salt] = [area.shape for area in areas if area.kind == "sea"]
    assert _holds([salt], (0.3, 0.05), (-0.1, 0.05)) == [True, False]
    assert not salt.covers(Point(0.003, 0.005)), "the pier is ground"
    assert (report.counts, report.broken, report.unclear) == ({"sea": 1, "inland": 1}, 1, 0)
    assert "2 piece(s) of open water (1 inland, 1 sea)" in report.line()


def test_a_load_puts_a_regions_water_in_place_of_its_own_and_dates_it(
    extract: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.cli import region as cli

    told = _Recording()
    monkeypatch.setattr(cli, "_connect", lambda dsn: told)
    made = CliRunner().invoke(app, ["load-water-areas", str(extract), "--region", "here"])
    assert made.exit_code == 0, made.output
    assert "here: 2 piece(s) of open water" in made.output
    gone, put, dated, done = told.told[len(create_statements()) :]
    assert gone == ("DELETE FROM osm_water.water_areas WHERE region = %s", ("here",))
    assert [row[:4] for row in put[1]] == [("here", "sea", 1, 0), ("here", "inland", 12, 0)]
    assert dated[1][:3] == ("osm_water", "openstreetmap", "here")
    assert done[0] == "COMMIT"


@pytest.mark.parametrize("refresh", [set(), {"osm"}, {"water_areas"}], ids=str)
def test_a_region_build_fills_the_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refresh: set[str]
) -> None:
    from longrun.core.data import osm, tidal_areas, water_areas
    from longrun.regions.build import (
        BuildContext,
        BuildManifest,
        RegionSpec,
        StepRecord,
        step_layers,
    )

    extract = tmp_path / "here.osm.pbf"
    extract.write_bytes(b"")
    loads: list[str] = []

    class Stop(Exception):
        """What comes after is other sources'."""

    def water(path: Path, connection: Any, region: str) -> Any:
        assert (path, region) == (extract, "here")
        loads.append("water_areas")
        raise Stop

    nothing = SimpleNamespace(total=0, line=lambda: "none")
    monkeypatch.setattr(osm, "load_extract", lambda *_, **__: osm.LoadReport(vintage="2026-12-24"))
    monkeypatch.setattr(tidal_areas, "load_tidal_areas", lambda *_, **__: nothing)
    monkeypatch.setattr(water_areas, "load_water_areas", water)
    manifest = BuildManifest(region="here")
    if refresh:
        manifest.record("layers", StepRecord(status="done"))
    ctx = BuildContext(
        spec=RegionSpec(name="here", polygon=tmp_path / "here.geojson", osm_extract=extract),
        connection=_Recording(),
        manifest=manifest,
        manifest_path=tmp_path / "b.json",
        refresh=frozenset(refresh),
    )
    with pytest.raises(Stop):
        step_layers(ctx)
    assert loads == ["water_areas"]
