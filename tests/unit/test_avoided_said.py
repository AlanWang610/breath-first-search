"""A plan says where it runs along a street it was told to avoid, and what avoiding cost."""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import LineString

from longrun.core.data.file_store import FileLayerStore
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.plan.avoided import COST_SAID, along_avoided, cost_of_avoiding

#: About a metre of longitude at 39 north, and of latitude.
LON, LAT = 1 / 86_500, 1 / 111_000


def _route(*metres: tuple[float, float]) -> Route:
    line = LineString(metres)
    at = [line.interpolate(d) for d in [*range(0, int(line.length), 10), line.length]]
    points = [
        RoutePoint(lat=39.0 + p.y * LAT, lon=-94.6 + p.x * LON, cum_dist_m=10.0 * i)
        for i, p in enumerate(at)
    ]
    return Route(id="r", points=points, source="generated")


@pytest.fixture
def layers(tmp_path: Path) -> FileLayerStore:
    line = LineString([(-94.6, 39.0), (-94.6 + 1000 * LON, 39.0)])
    gpd.GeoDataFrame(
        {"name": ["West Main Street"], "ref": [None], "highway": ["primary"]},
        geometry=[line],
        crs="EPSG:4326",
    ).to_file(tmp_path / "ways.gpkg", driver="GPKG")
    return FileLayerStore(tmp_path)


def test_a_run_along_it_is_said_with_how_far_and_where(layers: FileLayerStore) -> None:
    route = _route((200, 500), (200, 12), (400, 12), (400, -300))

    [said] = along_avoided(route, ["Main Street"], layers)

    assert "along Main Street, which you asked to avoid, from km 0.5" in said
    assert 180 <= float(said.split(" m of")[0]) <= 220


@pytest.mark.parametrize(
    "line",
    [
        [(200, 500), (200, -500)],  # straight over it
        [(200, 500), (200, 12), (220, 12), (220, -300)],  # by way of a corner
        [(0, 100), (900, 100)],  # a block over
    ],
)
def test_crossing_it_or_passing_near_it_is_not(
    layers: FileLayerStore, line: list[tuple[float, float]]
) -> None:
    assert along_avoided(_route(*line), ["Main Street"], layers) == []


def test_a_sidewalk_beside_a_trail_is_not_the_trail(tmp_path: Path) -> None:
    """372 m "along Trolley Track Trail" were on the sidewalk of the street it follows. On a
    street, the same 20 m are its own sidewalk."""
    line = LineString([(-94.6, 39.0), (-94.6 + 1000 * LON, 39.0)])
    beside = _route((200, 500), (200, 20), (600, 20), (600, -300))
    on_it = _route((200, 500), (200, 4), (600, 4), (600, -300))
    for kind, told in (("cycleway", []), ("residential", [beside])):
        gpd.GeoDataFrame(
            {"name": ["Trolley Track Trail"], "ref": [None], "highway": [kind]},
            geometry=[line],
            crs="EPSG:4326",
        ).to_file(tmp_path / "ways.gpkg", driver="GPKG")
        layers = FileLayerStore(tmp_path)
        said = [r for r in (beside,) if along_avoided(r, ["Trolley Track Trail"], layers)]
        assert said == told
        assert along_avoided(on_it, ["Trolley Track Trail"], layers)


def test_a_kink_does_not_take_metres_off_what_is_said(layers: FileLayerStore) -> None:
    """The sheet said 592 m beside West Burnside where PostGIS measured 810: a curb ramp ended a
    run, and what was left of it under 30 m was dropped."""
    jogs = [(200 + 26 * i + dx, 12 + 6 * (i % 2)) for i in range(8) for dx in (0, 25)]
    route = _route((200, 500), *jogs, (jogs[-1][0], -300))

    [said] = along_avoided(route, ["Main Street"], layers)

    assert said.endswith("from km 0.5.")
    assert 200 <= float(said.split(" m of")[0]) <= 260


def test_two_stretches_apart_are_two(layers: FileLayerStore) -> None:
    route = _route((200, 200), (200, 12), (250, 12), (250, 100), (400, 100), (400, 12), (480, 12))

    [said] = along_avoided(route, ["Main Street"], layers)

    assert said.endswith("from km 0.2, 0.6.")


def test_a_kilometre_is_said_once(layers: FileLayerStore) -> None:
    """Review #55, minor 1: "from km 4.9, 4.9, 5.1, 5.4, 5.4"."""
    route = _route((200, 470), (200, 10), (240, 10), (240, 30), (240, 10), (280, 10), (280, -300))

    [said] = along_avoided(route, ["Main Street"], layers)

    assert said.startswith("80 m of") and said.endswith("from km 0.5.")


def test_no_layer_and_no_such_street_say_nothing(layers: FileLayerStore, tmp_path: Path) -> None:
    route = _route((0, 0), (500, 0))

    assert along_avoided(route, ["Main Street"], None) == []
    assert along_avoided(route, ["Loose Park"], layers) == []
    assert along_avoided(route, ["Main Street"], FileLayerStore(tmp_path / "none")) == []


def test_a_cost_past_the_runners_tolerance_gives_both_lengths() -> None:
    said = cost_of_avoiding(["El Camino"], 10_900, 2_100, 10.0)

    assert said is not None and said.startswith(f"{COST_SAID}El Camino")
    assert "10.9 km" in said and "2.1 km" in said and "10%" in said
    assert cost_of_avoiding(["El Camino"], 2_300, 2_100, 10.0) is None
