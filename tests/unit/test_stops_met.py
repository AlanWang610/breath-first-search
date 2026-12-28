"""`stop_density` counts the places a runner stops at, and not the nodes of the map (ADR 0127).

The shapes are San Francisco's, where the 12 nodes at Church and Market were 12 stops.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest
from shapely.geometry import LineString, Point
from tests.unit.test_scorers import _close_caches, _ctx, _segments, _write, _write_points

from longrun.core.geo.gpx import normalize
from longrun.core.models.geometry import Route
from longrun.core.scorers._common import RouteFrame
from longrun.core.scorers.stop_density import stops_on_route

__all__ = ["_close_caches"]

LAT, LON = 37.767, -122.429
NORTH, EAST = 1 / 111_195.0, 1 / (111_195.0 * math.cos(math.radians(LAT)))

STREET, PATH, SIDE, RAILS = 1, 2, 3, 4


def at(x: float, y: float) -> tuple[float, float]:
    return LON + x * EAST, LAT + y * NORTH


def line(*metres: tuple[float, float]) -> LineString:
    return LineString([at(x, y) for x, y in metres])


class Ground:
    """A runner going a kilometre north at x = 0, and what is mapped about them."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.ways: list[tuple[dict[str, Any], LineString]] = []
        self.rails: list[LineString] = []
        self.nodes: list[tuple[str, Point]] = []

    def way(self, way_id: int, highway: str, *metres: tuple[float, float]) -> None:
        self.ways.append(({"way_id": way_id, "highway": highway}, line(*metres)))

    def side_street(self, y: float, highway: str = "residential") -> None:
        self.way(SIDE + int(y) * 10, highway, (-200, y), (0, y), (200, y))

    def node(self, kind: str, *places: tuple[float, float]) -> None:
        self.nodes += [(kind, Point(at(x, y))) for x, y in places]

    def stops(self, way_id: int | None = STREET) -> list[tuple[int, str]]:
        route = Route(
            id="r", points=normalize([(*at(0, y)[::-1], None) for y in range(0, 1001, 20)])
        )
        if self.ways:
            _write(self.root / "ways.gpkg", [t for t, _ in self.ways], [g for _, g in self.ways])
        if self.rails:
            _write(self.root / "railways.gpkg", [{"railway": "tram"}] * len(self.rails), self.rails)
        # A crosswalk's signal is a crossing with a tag, and the rest are kinds of their own.
        _write_points(
            self.root,
            [
                {"kind": "crossing", "crossing": "traffic_signals"}
                if kind == "crosswalk"
                else {"kind": kind, "crossing": None}
                for kind, _ in self.nodes
            ],
            [place for _, place in self.nodes],
        )
        segments = _segments(route, [way_id] * 51)  # type: ignore[list-item]
        found = stops_on_route(route, segments, _ctx(self.root), RouteFrame(route))
        return [(round(at_m), kind) for at_m, kind in found]


@pytest.fixture
def ground(tmp_path: Path) -> Ground:
    found = Ground(tmp_path)
    found.way(STREET, "residential", *[(0, y) for y in range(0, 1001, 20)])
    return found


def test_a_junction_with_a_node_on_every_arm_is_one_stop(ground: Ground) -> None:
    ground.side_street(500, "primary")
    ground.node("traffic_signals", (0, 500), (12, 500), (-12, 500))
    ground.node("crosswalk", (0, 488), (0, 512), (9, 500), (-9, 500))

    assert ground.stops() == [(488, "signal")]


def test_a_signal_mapped_only_on_the_road_crossed_is_met(ground: Ground) -> None:
    ground.side_street(500, "primary")
    ground.node("traffic_signals", (11, 500))

    assert ground.stops() == [(500, "signal")]


def test_a_signal_on_the_road_beside_a_path_is_not_the_runners(tmp_path: Path) -> None:
    ground = Ground(tmp_path)
    ground.way(PATH, "footway", (0, 0), (0, 1000))
    ground.way(STREET, "primary", (10, 0), (10, 300), (10, 1000))
    ground.node("traffic_signals", (10, 300))
    assert ground.stops(PATH) == []

    # Where the path goes over a street that has one, it is.
    ground.side_street(700)
    ground.node("traffic_signals", (8, 700))
    assert ground.stops(PATH) == [(700, "signal")]


def test_a_crosswalk_that_meets_the_path_is_not_a_stop_on_it(tmp_path: Path) -> None:
    """It is the arm somebody else crosses, and begins at the pavement being run on."""
    ground = Ground(tmp_path)
    ground.way(PATH, "footway", (0, 0), (0, 300), (0, 1000))
    ground.way(SIDE, "footway", (0, 300), (10, 300), (20, 300))
    ground.node("crosswalk", (10, 300))

    assert ground.stops(PATH) == []


def test_a_gate_is_a_stop_on_the_way_it_closes(ground: Ground) -> None:
    ground.way(SIDE, "service", (0, 300), (9, 300), (80, 300))
    ground.node("gate", (9, 300), (0, 700))

    assert ground.stops() == [(700, "gate")]


def test_a_tram_crossing_on_a_side_street_is_not_met_by_who_runs_beside_the_track(
    ground: Ground,
) -> None:
    ground.side_street(300)
    ground.rails.append(line((8, 0), (8, 300), (8, 600), (-8, 640), (-8, 1000)))
    ground.node("level_crossing", (8, 300))
    assert ground.stops() == []

    # Where the track goes over to the other side, it is.
    ground.node("level_crossing", (0, 620))
    assert ground.stops() == [(620, "gate")]


def test_a_run_of_short_blocks_is_not_one_long_junction(ground: Ground) -> None:
    """Central Portland: never 40 m from one node to the next, for four streets."""
    for y in (400, 430, 460, 490):
        ground.side_street(y)
        ground.node("traffic_signals", (0, y))

    assert ground.stops() == [(400, "signal"), (460, "signal")]


def test_the_widest_junction_there_is_is_one(ground: Ground) -> None:
    """Phoenix, 49 m from its first head to its last."""
    for y in (211, 241, 260):
        ground.side_street(y)
        ground.node("traffic_signals", (0, y))

    assert ground.stops() == [(211, "signal")]


def test_with_no_way_known_what_is_beside_the_line_counts(tmp_path: Path) -> None:
    ground = Ground(tmp_path)
    ground.node("traffic_signals", (10, 300), (0, 320))
    ground.node("gate", (12, 700))
    assert ground.stops(None) == [(300, "signal"), (700, "gate")]

    ground.way(STREET, "primary", (10, 0), (10, 1000))
    assert ground.stops(None) == [(300, "signal"), (700, "gate")]
