"""What a drawn line crosses, and what it only passes under (ADR 0090).

Seven of the hard flags on a real 88 km loop were a motorway crossed on foot. Each was an
underpass whose bridge carried no `bridge` tag on the piece of road that happened to be above
the path, and the map had said so in another way: two ways that meet share a node.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import LineString

from longrun.core.data.cache import SqliteCache
from longrun.core.geo.segments import segment_route
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.profile import PreferenceProfile
from longrun.core.scorers._common import RouteFrame
from longrun.core.scorers.crossings import crossings
from longrun.core.scorers.hazards import hazards

LAT = 39.0
M_LON = 1 / 86_500.0  # one metre of longitude here, near enough
M_LAT = 1 / 111_000.0


def _east(*, drawn: bool, length_m: int = 1000) -> Route:
    return Route(
        id="east",
        points=[
            RoutePoint(
                lat=LAT,
                lon=-94.5 + m * M_LON,
                cum_dist_m=float(m),
                way_id=1 if drawn else None,
            )
            for m in range(0, length_m + 1, 50)
        ],
    )


def _road(at_m: float, *, node_on_line: bool, **tags: Any) -> dict[str, Any]:
    """A road running north across the route at `at_m`, with or without a node on it."""
    lon = -94.5 + at_m * M_LON
    lats = [LAT - 200 * M_LAT, LAT + 150 * M_LAT]
    if node_on_line:
        lats.insert(1, LAT)
    return {**tags, "geometry": LineString([(lon, lat) for lat in lats])}


class _Layers:
    def __init__(self, ways: list[dict[str, Any]], rails: list[dict[str, Any]]) -> None:
        self._frames = {
            name: gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326")
            for name, rows in (("ways", ways), ("railways", rails))
            if rows
        }

    def _get(self, layer: str) -> Any:
        from longrun.core.data.file_store import LayerNotFound

        if layer == "nodes":
            return gpd.GeoDataFrame({"kind": []}, geometry=[], crs="EPSG:4326")
        if layer not in self._frames:
            raise LayerNotFound(layer)
        return self._frames[layer]

    def lines_crossing(self, route: Route, layer: str) -> Any:
        return self._get(layer)

    def ways_in_corridor(self, corridor: Any) -> Any:
        return self._get("ways")

    def points_in_corridor(self, corridor: Any, kinds: list[str], layer: str = "amenities") -> Any:
        return self._get(layer)

    def polygons_intersecting(self, corridor: Any, layer: str) -> Any:
        return self._get(layer)

    def vintage(self, layer: str) -> str | None:
        return "test"


def _run(ctx: Any, scorer: Any, route: Route, ways: list[Any], rails: list[Any]) -> Any:
    ctx.layers = _Layers(ways, rails)
    segments = segment_route(route, way_ids=[p.way_id for p in route.points])
    return scorer(route, segments, ctx, [datetime(2026, 12, 26, 13, tzinfo=UTC)] * 21)


def _summary(result: Any) -> dict[str, Any]:
    return next(m.values for m in result.measurements if m.segment_id == "route")


class _Rasters:
    def read_window_meta(self, layer: str, bbox: Any) -> None:
        return None

    def has_layer(self, layer: str) -> bool:
        return False


@pytest.fixture
def ctx() -> ScorerContext:
    return ScorerContext(
        layers=_Layers([], []),
        rasters=_Rasters(),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(datetime(2026, 12, 26, 7, 0)),
        coverage=CoverageManifest(),
        profile=PreferenceProfile(),
        budget=Budget(),
    )


OWN = {
    "way_id": 1,
    "highway": "footway",
    "geometry": LineString([(-94.5, LAT), (-94.5 + 1000 * M_LON, LAT)]),
}
NO_RAILS = [{"way_id": 90, "geometry": LineString([(0, 0), (1, 1)])}]


def test_an_untagged_motorway_overhead_is_not_a_crossing(ctx: Any) -> None:
    ways = [OWN, _road(410, node_on_line=False, way_id=2, highway="motorway", maxspeed="65 mph")]
    result = _run(ctx, crossings, _east(drawn=True), ways, NO_RAILS)
    assert result.flags == []
    assert _summary(result)["crossings"] == 0 and _summary(result)["grade_separated"] == 1


def test_a_road_that_shares_a_node_is_still_a_crossing(ctx: Any) -> None:
    ways = [OWN, _road(410, node_on_line=True, way_id=2, highway="primary", maxspeed="45 mph")]
    result = _run(ctx, crossings, _east(drawn=True), ways, NO_RAILS)
    assert [f.reason_code for f in result.flags] == ["unsignalized_primary_crossing"]


def test_a_line_nobody_drew_is_judged_by_tags_alone(ctx: Any) -> None:
    """A GPS trace crosses a road wherever it stood, so a missing node proves nothing."""
    ways = [OWN, _road(410, node_on_line=False, way_id=2, highway="primary", maxspeed="45 mph")]
    result = _run(ctx, crossings, _east(drawn=False), ways, NO_RAILS)
    assert _summary(result)["crossings"] == 1


def test_two_carriageways_are_one_road_and_the_faster_speaks(ctx: Any) -> None:
    road = {"highway": "primary", "name": "Broadway"}
    ways = [
        OWN,
        _road(400, node_on_line=True, way_id=2, maxspeed="25 mph", **road),
        _road(418, node_on_line=True, way_id=3, maxspeed="45 mph", **road),
        _road(700, node_on_line=True, way_id=4, maxspeed="45 mph", **road),
    ]
    result = _run(ctx, crossings, _east(drawn=True), ways, NO_RAILS)
    assert _summary(result)["crossings"] == 2
    assert ["at 0.40 km" in f.detail and "72 kph" in f.detail for f in result.flags] == [
        True,
        False,
    ]


def test_two_different_roads_close_together_are_two_crossings(ctx: Any) -> None:
    ways = [
        OWN,
        _road(400, node_on_line=True, way_id=2, highway="primary", name="Broadway"),
        _road(420, node_on_line=True, way_id=3, highway="primary", name="Main Street"),
    ]
    assert _summary(_run(ctx, crossings, _east(drawn=True), ways, NO_RAILS))["crossings"] == 2


@pytest.mark.parametrize(("drawn", "found"), [(True, 1), (False, 2)])
def test_a_yard_is_one_place_and_a_rail_bridge_is_none(ctx: Any, drawn: bool, found: int) -> None:
    rails = [
        _road(400, node_on_line=True, way_id=20),
        _road(405, node_on_line=True, way_id=21),
        _road(410, node_on_line=True, way_id=22),
        _road(800, node_on_line=False, way_id=23),
    ]
    result = _run(ctx, hazards, _east(drawn=drawn), [OWN], rails)
    assert [f.reason_code for f in result.flags].count("rail_at_grade") == found


def test_a_route_with_one_unknown_way_is_not_a_drawn_one() -> None:
    route = _east(drawn=True)
    points = [*route.points[:-1], route.points[-1].model_copy(update={"way_id": None})]
    road = _road(410, node_on_line=False)["geometry"]
    at = (-94.5 + 410 * M_LON, LAT)
    assert RouteFrame(route).meets_at_a_node(road, *at) is False
    mixed = RouteFrame(route.model_copy(update={"points": points}))
    assert mixed.meets_at_a_node(road, *at) is None
