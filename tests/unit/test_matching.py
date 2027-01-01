"""Nearest-way snapping (scope 6.1, 7.1).

Repair mode has no router, so this is what lets the way-tag scorers read anything at all.
It is deliberately not map matching, and the tests pin the honesty guarantees rather than
pretending to topological correctness.
"""

from __future__ import annotations

import re
import warnings
from types import SimpleNamespace
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import LineString, box

from longrun.core.data.file_store import LayerNotFound
from longrun.core.geo.matching import DEFAULT_TOLERANCE_M, assign_way_ids
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.plan.between import between_points
from longrun.core.plan.pipeline import filled_along_roads, walkable_distances
from longrun.core.verify.checks import check_2_on_network, check_3_no_gaps

LAT, LON = 37.7955, -122.3937


def _route(n: int = 20) -> Route:
    return Route(
        id="r",
        points=[RoutePoint(lat=LAT, lon=LON + i * 0.00045, cum_dist_m=i * 40.0) for i in range(n)],
    )


def _ways(**columns: object) -> gpd.GeoDataFrame:
    """Two collinear ways: the first half of the route, then the second."""
    mid = LON + 10 * 0.00045
    end = LON + 19 * 0.00045
    data = {"way_id": [1, 2], **columns}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return gpd.GeoDataFrame(
            data,
            geometry=[
                LineString([(LON, LAT), (mid, LAT)]),
                LineString([(mid, LAT), (end, LAT)]),
            ],
            crs="EPSG:4326",
        )


def test_points_snap_to_the_way_beneath_them() -> None:
    match = assign_way_ids(_route(), _ways())
    assert match.way_ids[0] == 1
    assert match.way_ids[-1] == 2
    assert match.match_rate == 1.0


def test_a_point_is_on_the_way_its_stretch_follows_and_not_on_one_it_crosses() -> None:
    """At a junction every way that meets there is equally near. The private drive had the lowest
    id, so a course drawn along the street was flagged illegal and rerouted off itself."""
    corner = LON + 10 * 0.00045
    line = Route(
        id="corner",
        points=[
            RoutePoint(lat=LAT, lon=LON, cum_dist_m=0.0),
            RoutePoint(lat=LAT, lon=corner, cum_dist_m=396.0),
            RoutePoint(lat=LAT + 0.001, lon=corner, cum_dist_m=507.0),
            RoutePoint(lat=LAT + 0.002, lon=corner, cum_dist_m=618.0),
        ],
    )
    ways = gpd.GeoDataFrame(
        {"way_id": [1, 7, 8]},
        geometry=[
            LineString([(corner, LAT), (corner + 0.002, LAT)]),
            LineString([(LON, LAT), (corner, LAT)]),
            LineString([(corner, LAT), (corner, LAT + 0.002)]),
        ],
        crs="EPSG:4326",
    )

    assert assign_way_ids(line, ways).way_ids == [7, 8, 8, 8]


def test_distances_are_metric_not_degrees() -> None:
    match = assign_way_ids(_route(), _ways())
    assert all(d < 1.0 for d in match.distances_m)


def test_a_point_beyond_tolerance_is_unmatched_not_least_bad() -> None:
    """Scope 12: no nearest way within reach means unknown, not the closest guess."""
    far = Route(
        id="far",
        points=[
            RoutePoint(lat=LAT + 0.01, lon=LON + i * 0.00045, cum_dist_m=i * 40.0) for i in range(5)
        ],
    )
    match = assign_way_ids(far, _ways())
    assert match.way_ids == [None] * 5
    assert match.match_rate == 0.0


def test_tolerance_is_configurable() -> None:
    offset = Route(
        id="o",
        points=[
            RoutePoint(lat=LAT + 0.0004, lon=LON + i * 0.00045, cum_dist_m=i * 40.0)
            for i in range(5)
        ],
    )
    assert assign_way_ids(offset, _ways(), tolerance_m=10.0).match_rate == 0.0
    assert assign_way_ids(offset, _ways(), tolerance_m=100.0).match_rate == 1.0


def test_no_ways_yields_all_unmatched() -> None:
    empty = gpd.GeoDataFrame({"way_id": []}, geometry=[], crs="EPSG:4326")
    match = assign_way_ids(_route(n=4), empty)
    assert match.way_ids == [None] * 4
    assert match.is_usable is False


def test_missing_id_column_is_handled() -> None:
    ways = _ways().rename(columns={"way_id": "osm_id"})
    assert assign_way_ids(_route(n=4), ways).match_rate == 0.0


def test_usability_threshold_reflects_partial_coverage() -> None:
    """Below half matched, the tag scorers describe a minority of the route."""
    half = Route(
        id="h",
        points=[
            RoutePoint(
                lat=LAT if i < 2 else LAT + 0.01,
                lon=LON + i * 0.00045,
                cum_dist_m=i * 40.0,
            )
            for i in range(10)
        ],
    )
    match = assign_way_ids(half, _ways())
    assert 0.0 < match.match_rate < 0.5
    assert match.is_usable is False


def test_default_tolerance_is_sane_for_a_sidewalk_offset() -> None:
    """Wide enough for a separately-mapped sidewalk, narrow enough not to cross a median."""
    assert 10.0 <= DEFAULT_TOLERANCE_M <= 40.0


# --- check 2's distance, which is to a way a runner may be on ------------------


class _Layers:
    def __init__(self, ways: gpd.GeoDataFrame) -> None:
        self.ways = ways

    def ways_in_corridor(self, corridor: object) -> gpd.GeoDataFrame:
        return self.ways


@pytest.mark.parametrize("live", [False, True])
def test_a_barred_way_is_read_for_its_tags_and_is_not_a_way_to_be_on(live: bool) -> None:
    """Scope 7.9 check 2 is "a routable way with `foot != no`". The snap finds the barred way
    so that `legality` can name it, and check 2 passed the same point as on the network.
    A live region holds the tags in one column, a fixture in one each."""
    street = {"highway": "residential"}
    ways = (
        _ways(tags=[street, street | {"foot": "no"}])
        if live
        else _ways(highway=["residential"] * 2, foot=[None, "no"])
    )
    ctx: Any = SimpleNamespace(layers=_Layers(ways))
    route = _route()
    match = assign_way_ids(route, ctx.layers.ways)

    distances = walkable_distances(route, ctx, match)

    assert match.way_ids[-1] == 2 and match.distances_m[-1] < 1.0
    assert distances[0] < 1.0
    assert distances[-1] == pytest.approx(9 * 40.0, rel=0.05), "back to the way that is allowed"
    check = check_2_on_network(route, distances)
    assert check.status == "failed" and len(check.offenders) == 9


def test_with_nothing_barred_the_snap_is_the_answer() -> None:
    ctx: Any = SimpleNamespace(layers=_Layers(_ways(highway=["residential", "footway"])))
    match = assign_way_ids(_route(), ctx.layers.ways)
    assert walkable_distances(_route(), ctx, match) == match.distances_m


# --- a gap that is a straight road --------------------------------------------


def _sparse(*at: tuple[float, float]) -> Route:
    from longrun.core.geo.gpx import normalize

    return Route(id="r", points=normalize([(lat, lon, None) for lat, lon in at]))


def test_a_line_saved_by_its_turns_has_no_gap_along_a_road() -> None:
    """Kansas City streets traced corner to corner failed check 3 forty times, and the rounds
    after it went to joining a street to itself."""
    ctx: Any = SimpleNamespace(layers=_Layers(_ways(highway=["residential", "footway"])))
    line = _sparse((LAT, LON), (LAT, LON + 10 * 0.00045), (LAT, LON + 19 * 0.00045))
    assert check_3_no_gaps(line).status == "failed"

    filled = filled_along_roads(line, ctx)

    assert check_3_no_gaps(filled).status == "passed"
    assert filled.length_m == pytest.approx(line.length_m)
    assert {p.lat for p in filled.points} == {LAT}, "nothing of the line has moved"
    assert set(line.points) <= set(filled.points)


def test_a_gap_across_blocks_is_still_a_gap() -> None:
    ctx: Any = SimpleNamespace(layers=_Layers(_ways(highway=["residential"] * 2)))
    off = (LAT + 0.002, LON + 19 * 0.00045)
    line = _sparse((LAT, LON), (LAT, LON + 10 * 0.00045), off)

    filled = filled_along_roads(line, ctx)

    [left] = check_3_no_gaps(filled).offenders
    assert left.endswith(f"between points {len(filled.points) - 2} and {len(filled.points) - 1}")
    assert filled_along_roads(filled, ctx) is filled, "and it is looked at once"


#: Metres north and east of the start of the lines above.
UP, EAST = 1 / 110_990, 1 / 88_000


def _town(*ways: list[tuple[float, float]]) -> Any:
    """A context whose map is these ways, each its corners in metres east and north."""
    frame = gpd.GeoDataFrame(
        {"way_id": range(1, len(ways) + 1), "highway": ["residential"] * len(ways)},
        geometry=[LineString([(LON + x * EAST, LAT + y * UP) for x, y in way]) for way in ways],
        crs="EPSG:4326",
    )
    return SimpleNamespace(layers=_Layers(frame))


def _metres(*at: tuple[float, float]) -> Route:
    return _sparse(*((LAT + y * UP, LON + x * EAST) for x, y in at))


#: Streets 28 m apart that the line below crosses, and none that goes its way.
CROSSED = [[(float(x), -100.0), (float(x), 100.0)] for x in range(0, 401, 28)]


def test_a_gap_that_only_crosses_streets_is_still_a_gap() -> None:
    """Two points 511 m apart in Kansas City, 186 m of it inside buildings, passed every check:
    each point put in was within 15 m of a street, and it was another one each time."""
    line = _metres((0, 0), (392, 0))
    ctx = _town(*CROSSED)
    match = assign_way_ids(_metres(*((x, 0) for x in range(0, 393, 7))), ctx.layers.ways)
    assert max(match.distances_m) <= 15.0, "near some way at every point of it"
    assert filled_along_roads(line, ctx) is line
    # Even where they are joined, by a street further off than the line can be from its own.
    assert filled_along_roads(line, _town(*CROSSED, [(0.0, 60.0), (392.0, 60.0)])) is line


@pytest.mark.parametrize(
    ("road", "follows"),
    [
        ([[(0.0, 0.0), (400.0, 0.0)]], True),
        # In three pieces that meet, as the map has a street between its corners.
        ([[(0.0, 0.0), (90.0, 0.0)], [(300.0, 0.0), (90.0, 0.0)], [(300, 0), (420.0, 0.0)]], True),
        # One with a hole in it.
        ([[(0.0, 0.0), (190.0, 0.0)], [(215.0, 0.0), (400.0, 0.0)]], False),
        # A map that is a little off; a divided road, drawn down the middle; the next street.
        ([[(0.0, 5.0), (400.0, 5.0)]], True),
        ([[(0.0, 7.0), (400.0, 7.0)], [(400.0, -7.0), (0.0, -7.0)]], True),
        ([[(0.0, 14.0), (400.0, 14.0)]], False),
        # A slow bend, and one that a straight line cuts off.
        ([[(0.0, 0.0), (200.0, 6.0), (400.0, 0.0)]], True),
        ([[(0.0, 0.0), (200.0, 40.0), (400.0, 0.0)]], False),
        # A street that goes off at an angle from where the line begins.
        ([[(0.0, 0.0), (400.0, 60.0)]], False),
    ],
)  # fmt: skip
def test_a_gap_is_a_road_where_one_way_or_ways_that_meet_run_along_all_of_it(
    road: list[list[tuple[float, float]]], follows: bool
) -> None:
    filled = filled_along_roads(_metres((0, 0), (400, 0)), _town(*road))
    assert (check_3_no_gaps(filled).status == "passed") == follows


# --- a line through buildings that has points all along it --------------------


class _Built(_Layers):
    """Ways, one block of houses either side of the line from 100 to 300 m, and no water."""

    def polygons_intersecting(self, corridor: Any, layer: str) -> gpd.GeoDataFrame:
        if layer == "water_areas":
            return gpd.GeoDataFrame({"kind": []}, geometry=[], crs=4326)
        assert layer == "buildings"
        west, east = LON + 100 * EAST, LON + 300 * EAST
        return gpd.GeoDataFrame(geometry=[box(west, LAT - 30 * UP, east, LAT + 30 * UP)], crs=4326)


def _through(line: Route, *ways: list[tuple[float, float]]) -> list[str]:
    return between_points(line, _Built(_town(*ways).layers.ways))


@pytest.mark.parametrize("step", [10, 25, 90])
def test_a_line_through_buildings_is_said_whatever_its_points_are(step: int) -> None:
    """With a point every 25 m it passed checks 2 and 3, and nothing was said of it."""
    line = _metres(*((x, 0) for x in [*range(0, 392, step), 392]))
    assert check_3_no_gaps(line).status == "passed"
    [said] = _through(line, *CROSSED)
    assert "goes through buildings for 200 m where the map has no way along it, at km 0.0" in said


def test_a_way_through_a_building_is_a_way() -> None:
    line = _metres(*((x, 0) for x in range(0, 401, 25)))
    assert _through(line, [(0.0, 0.0), (400.0, 0.0)], *CROSSED) == []
    # And a watch that is 12 m off, and comes back along the same street.
    there = [(float(x), 12.0) for x in range(0, 401, 25)]
    assert _through(_metres(*there, *reversed(there)), [(0.0, 0.0), (400.0, 0.0)]) == []


def test_a_line_a_router_drew_is_not_looked_at_and_a_gap_is_check_3s() -> None:
    line = _metres(*((x, 0) for x in range(0, 392, 25)))
    drawn = [point.model_copy(update={"way_id": 1}) for point in line.points]
    assert _through(line.model_copy(update={"points": drawn}), *CROSSED) == []
    assert _through(_metres((0, 0), (392, 0)), *CROSSED) == []


def test_the_line_to_either_side_of_a_gap_is_looked_at() -> None:
    """One step of 128 m in it, and all of the stretch before that went unsaid."""
    line = _metres(*((x, 0) for x in [*range(0, 176, 25), 303, 325, 350, 375, 392]))
    assert check_3_no_gaps(line).status == "failed"
    [said] = _through(line, *CROSSED)
    [alone] = _through(_metres(*((x, 0) for x in range(0, 176, 25))), *CROSSED)
    before, after = (int(re.findall(r"for (\d+) m", text)[0]) for text in (alone, said))
    assert "at km 0.0" in said and "at km 0.0" in alone
    assert before <= after < 200, "and nothing of the gap, which check 3 fails on"


def test_with_no_map_to_look_at_it_is_said_that_nobody_looked() -> None:
    """Silence reads as "through none"."""
    line = _metres(*((x, 0) for x in range(0, 392, 25)))
    town = _town(*CROSSED).layers.ways

    class _NoBuildings(_Built):
        def polygons_intersecting(self, corridor: Any, layer: str) -> gpd.GeoDataFrame:
            if layer == "buildings":
                raise LayerNotFound(layer)
            return super().polygons_intersecting(corridor, layer)

    class _NoWays(_Built):
        def ways_in_corridor(self, corridor: Any) -> gpd.GeoDataFrame:
            raise LayerNotFound("ways")

    [said] = between_points(line, _NoBuildings(town))
    assert "was not looked at everywhere: there is no map of the buildings here" in said
    [said] = between_points(line, _NoWays(town))
    assert "no map of the ways here" in said
    along = _town([(0.0, 0.0), (400.0, 0.0)]).layers.ways
    assert between_points(line, _NoBuildings(along)) == [], "a way runs along all of it"


def test_what_was_found_before_the_map_ran_out_is_still_said() -> None:
    line = _metres(*((x, 0) for x in [*range(0, 176, 25), 303, 325, 350, 375, 392]))

    class _HalfAMap(_Built):
        asked = 0

        def polygons_intersecting(self, corridor: Any, layer: str) -> gpd.GeoDataFrame:
            self.asked += layer == "buildings"
            if self.asked > 1 and layer == "buildings":
                raise LayerNotFound(layer)
            return super().polygons_intersecting(corridor, layer)

    found, unseen = between_points(line, _HalfAMap(_town(*CROSSED).layers.ways))
    assert "goes through buildings for " in found and "was not looked at everywhere" in unseen
    assert between_points(line, None) == []
