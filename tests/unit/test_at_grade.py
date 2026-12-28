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
from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.models.profile import PreferenceProfile
from longrun.core.scorers._common import RouteFrame
from longrun.core.scorers.crossings import crossings
from longrun.core.scorers.hazards import hazards, rail_passes_clear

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
    assert ["at 0.40 km" in f.detail and "45 mph (72 km/h)" in f.detail for f in result.flags] == [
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


def test_only_where_a_way_is_unknown_can_nobody_say() -> None:
    """One bare point used to answer for the whole line: a stretch put in at km 49 of a run made
    the freeway it passes under at km 18 a hard crossing (results/175)."""
    route = _east(drawn=True)
    road = _road(410, node_on_line=False)["geometry"]
    at = (-94.5 + 410 * M_LON, LAT)
    assert RouteFrame(route).meets_at_a_node(road, *at) is False

    def without(index: int) -> RouteFrame:
        points = list(route.points)
        points[index] = points[index].model_copy(update={"way_id": None})
        return RouteFrame(route.model_copy(update={"points": points}))

    # The road is over the edge that leaves the point at 400 m.
    assert without(8).meets_at_a_node(road, *at) is None
    for elsewhere in (7, 9, 0):
        assert without(elsewhere).meets_at_a_node(road, *at) is False
    corner = (-94.5 + 400 * M_LON, LAT)
    assert without(7).meets_at_a_node(road, *corner) is None, "it ends at that corner"
    assert RouteFrame(_east(drawn=False)).meets_at_a_node(road, *at) is None


TUNNEL = {"railway": "subway", "tunnel": "yes", "layer": "-1"}
OVERHEAD = {"railway": "subway", "bridge": "yes", "layer": "1"}
IN_THE_STREET = {"railway": "tram"}


def _rail_flags(ctx: Any, drawn: bool, *rails: dict[str, Any], own: Any = OWN) -> list[str]:
    result = _run(ctx, hazards, _east(drawn=drawn), [own], list(rails))
    return [f.detail for f in result.flags if f.reason_code == "rail_at_grade"]


@pytest.mark.parametrize("drawn", [True, False])
@pytest.mark.parametrize("in_one_column", [True, False])
def test_a_railway_is_asked_about_its_own_tunnel_and_bridge(
    ctx: Any, drawn: bool, in_one_column: bool
) -> None:
    """The Red Line under Cambridge was four crossings of a railway at grade. With a node of the
    tunnel right under the street, which is how the two that a drawn line kept came about, and
    with the tags as a region's tables hold them and as a fixture's file does."""

    def rail(at_m: float, tags: dict[str, Any]) -> dict[str, Any]:
        held = {"tags": tags} if in_one_column else tags
        return _road(at_m, node_on_line=True, way_id=int(at_m), **held)

    found = _rail_flags(
        ctx, drawn, rail(200, TUNNEL), rail(500, OVERHEAD), rail(800, IN_THE_STREET)
    )
    assert [detail[-7:] for detail in found] == ["0.80 km"]


@pytest.mark.parametrize("drawn", [True, False])
def test_a_tram_beside_a_tunnel_is_still_reported(ctx: Any, drawn: bool) -> None:
    """The tracks within `ONE_CROSSING_M` are one place, and the tunnel was the one looked at."""
    subway = _road(400, node_on_line=True, way_id=20, **TUNNEL)
    tram = _road(420, node_on_line=True, way_id=21, **IN_THE_STREET)
    assert len(_rail_flags(ctx, drawn, subway, tram)) == 1


def test_a_building_passage_is_at_street_level(ctx: Any) -> None:
    rail = _road(400, node_on_line=True, way_id=20, railway="rail", tunnel="building_passage")
    assert len(_rail_flags(ctx, False, rail)) == 1


def test_the_tracks_a_bridges_own_footway_crosses_are_at_grade(ctx: Any) -> None:
    own = {**OWN, "bridge": "yes", "layer": "1"}
    joined = _road(400, node_on_line=True, way_id=20, **OVERHEAD)
    passed = _road(700, node_on_line=False, way_id=21, **OVERHEAD)
    under = _road(900, node_on_line=False, way_id=22, railway="rail")
    assert len(_rail_flags(ctx, True, joined, passed, under, own=own)) == 1
    # Nobody drew it, so a node in common proves nothing and the bridge has the last word.
    assert rail_passes_clear(OVERHEAD, own, joined=None) is True


@pytest.mark.parametrize(("mapped", "found"), [(True, 1), (False, 0)])
def test_a_layer_alone_is_believed_unless_a_crossing_is_mapped_there(
    ctx: Any, monkeypatch: pytest.MonkeyPatch, mapped: bool, found: int
) -> None:
    from shapely.geometry import Point

    at = Point(-94.5 + 400 * M_LON, LAT)
    nodes = gpd.GeoDataFrame(
        {"kind": ["crossing"], "tags": [{"railway": "crossing"} if mapped else {"highway": "x"}]},
        geometry=[at],
        crs="EPSG:4326",
    )
    monkeypatch.setattr(
        _Layers,
        "points_in_corridor",
        lambda self, corridor, kinds, layer="amenities": nodes[nodes["kind"].isin(kinds)],
    )
    rail = _road(400, node_on_line=True, way_id=20, railway="rail", layer="-1")
    assert len(_rail_flags(ctx, False, rail)) == found
    assert len(_rail_flags(ctx, True, rail)) == 1, "a node in common is a crossing"


@pytest.mark.parametrize("says_so", [True, False])
def test_a_stored_plan_scored_again_finds_no_railway_it_passed_over(
    ctx: Any, tmp_path: Any, says_so: bool
) -> None:
    """Way ids are not in the file, and without them a refresh of an unchanged plan judged its
    crossings by tags alone. `says_so` is a plan stored before it recorded that it was drawn."""
    from longrun.core.models.plan import Manifest, Plan
    from longrun.core.models.request import PlanRequest
    from longrun.core.plan.pipeline import build_plan, score_once
    from longrun.core.plan.refresh import rescore_plan
    from longrun.core.scorers.registry import SCORERS

    class Router:
        def map_match(self, track: Route) -> Any:
            raise AssertionError("a drawn line says which way it is on")

    at = datetime(2026, 12, 26, 13)
    ways = [OWN, _road(610, node_on_line=False, way_id=2, highway="motorway", maxspeed="65 mph")]
    ctx.layers = _Layers(ways, [_road(400, node_on_line=False, way_id=20, railway="rail")])
    ends = [LatLon(lat=p.lat, lon=p.lon) for p in _east(drawn=True).points]
    request = PlanRequest(start=ends[0], end=ends[-1], date=at.date(), start_time=at.time())
    manifest = Manifest()
    drawn = _east(drawn=True).model_copy(update={"source": "generated"})
    scored = score_once(drawn, request, ctx, start_at=at, router=Router(), manifest=manifest)
    plan = build_plan(
        scored, request, profile=ctx.profile, coverage=scored.coverage, manifest=manifest
    )
    assert plan.drawn_on_ways is True
    if not says_so:
        plan = plan.model_copy(update={"drawn_on_ways": None})

    def flagged(some: Plan) -> list[tuple[str, str]]:
        return [
            (f.scorer, f.reason_code)
            for r in some.results
            if r.name in ("hazards", "crossings")
            for f in r.flags
        ]

    stored = Plan.model_validate_json(plan.model_dump_json())
    again = rescore_plan(stored, ctx, start_at=at, only=set(SCORERS)).plan
    assert flagged(again) == flagged(plan) == []
    assert Plan.model_validate_json(again.model_dump_json()).drawn_on_ways is True


def test_a_runners_own_line_is_not_taken_for_a_drawn_one_when_scored_again(ctx: Any) -> None:
    from longrun.core.models.plan import Plan
    from longrun.core.models.request import PlanRequest
    from longrun.core.plan.ways import with_way_ids

    route = _east(drawn=False)
    segments = segment_route(route, way_ids=[1] * len(route.points))
    plan = Plan(
        id="p",
        request=PlanRequest(mode="repair", date=datetime(2026, 12, 26).date()),
        route=route,
        segments=segments,
        drawn_on_ways=False,
    )
    assert with_way_ids(plan) is plan
    assert with_way_ids(plan.model_copy(update={"drawn_on_ways": None})).route == route
