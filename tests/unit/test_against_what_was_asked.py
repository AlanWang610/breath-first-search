"""A way passed over is not offered once it goes against what was asked of the run since, and a line
that runs through an area to avoid says so.

San Francisco: an area drawn round one block, the line drawn again round it, and "Use 1C anyway" ran
straight back through, with "8 passed, 0 failed" and not a word on the sheet (results/186).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import LineString, shape
from tests.unit.test_chat import _plan, _read

from longrun.core.data.file_store import FileLayerStore
from longrun.core.export.sheet_html import passed_over
from longrun.core.export.sheet_md import render_markdown
from longrun.core.geo.gpx import normalize
from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.plan import Attempt
from longrun.core.plan.attempts import _most_in_order, attempt, carried, way_on
from longrun.core.plan.avoided import marked_against, through_areas
from longrun.core.plan.refresh import checked_for_request
from longrun.core.routing.avoid import area_from_polygon

LAT, LON = 39.0, -94.6
UP, ACROSS = 1 / 111_195, 1 / (111_195 * 0.777146)


def _at(x: float, y: float) -> tuple[float, float]:
    return (LAT + y * UP, LON + x * ACROSS)


def _line(*corners: tuple[float, float]) -> Route:
    points: list[tuple[float, float]] = []
    for (ax, ay), (bx, by) in zip(corners, corners[1:], strict=False):
        n = max(1, int(((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5 // 25))
        points += [(ax + (bx - ax) * i / n, ay + (by - ay) * i / n) for i in range(n)]
    found = [(*_at(x, y), None) for x, y in [*points, corners[-1]]]
    return Route(id="r", points=normalize(found), source="generated")


def _area(x: float, y: float, half: float) -> dict[str, Any]:
    ring = [(-1, -1), (1, -1), (1, 1), (-1, 1), (-1, -1)]
    corners = [_at(x + half * a, y + half * b)[::-1] for a, b in ring]
    return {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [corners]}}


def _crossed(x: float, y: float, half: float) -> dict[str, Any]:
    """The same square with two corners clicked out of order, so that two edges cross."""
    ring = [(-1, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]
    corners = [_at(x + half * a, y + half * b)[::-1] for a, b in ring]
    return {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [corners]}}


STRAIGHT = _line((0, 0), (3000, 0))
ROUND = _line((0, 0), (1000, 0), (1000, 300), (2000, 300), (2000, 0), (3000, 0))


def _tried(kept: Route = STRAIGHT, other: Route = ROUND) -> Attempt:
    return attempt(
        round=1,
        segment_id="s00001",
        span=(1400.0, 1600.0),
        kept=("original", kept, []),
        passed_over=[("alternative 1", other, [])],
    )


def _against(tried: Attempt) -> str | None:
    return tried.options[0].against


def _request(**fields: Any) -> Any:
    return _plan().request.model_copy(update={"via": [], **fields})


def test_a_way_through_an_area_to_avoid_goes_against_it() -> None:
    [there] = marked_against([_tried()], STRAIGHT, _request(avoid_polygons=[_area(1500, 300, 50)]))
    assert _against(there) == "it runs through an area you asked to avoid"
    assert "it runs through an area you asked to avoid" in there.options[0].difference
    # An area it goes by is nothing against it, and one that is asked for no more is not either.
    beside = _request(avoid_polygons=[_area(1500, 600, 50)])
    assert _against(marked_against([there], STRAIGHT, beside)[0]) is None
    assert _against(marked_against([there], STRAIGHT, _request())[0]) is None


def test_a_way_along_a_street_to_avoid_goes_against_it(tmp_path: Path) -> None:
    line = LineString([_at(900, 300)[::-1], _at(2100, 300)[::-1]])
    street = {"name": ["Foothill Road"], "ref": [None], "highway": ["primary"]}
    gpd.GeoDataFrame(street, geometry=[line], crs="EPSG:4326").to_file(
        tmp_path / "ways.gpkg", driver="GPKG"
    )
    request = _request(avoid_names=["Foothill Road"])
    [there] = marked_against([_tried()], STRAIGHT, request, FileLayerStore(tmp_path))
    assert _against(there) == "it runs along Foothill Road, which you asked to avoid"
    # Where there is no map to look on, what was found with one stands.
    assert _against(marked_against([there], STRAIGHT, request)[0]) == _against(there)


def test_a_way_past_a_point_to_go_by_goes_against_it() -> None:
    lat, lon = _at(1500, 0)
    [there] = marked_against([_tried()], STRAIGHT, _request(via=[LatLon(lat=lat, lon=lon)]))
    assert (_against(there) or "").startswith("it goes past via point 1 (39.00000")
    lat, lon = _at(500, 0)
    [clear] = marked_against([_tried()], STRAIGHT, _request(via=[LatLon(lat=lat, lon=lon)]))
    assert _against(clear) is None


def test_a_line_through_an_area_to_avoid_says_how_far_and_from_where() -> None:
    assert through_areas(ROUND, [_area(1500, 300, 100)]) == [
        "200 m of this route run through an area you asked to avoid, from km 1.7."
    ]
    assert through_areas(STRAIGHT, [_area(1500, 300, 100)]) == []
    assert through_areas(STRAIGHT, []) == []


def test_an_area_whose_edges_cross_is_ground_like_any_other() -> None:
    """GEOS will not cut one: "TopologyException: side location conflict", and the area drawn on the
    map was lost with the edit (results/187)."""
    area = _crossed(1500, 300, 100)
    [said] = through_areas(ROUND, [area])
    assert "run through an area you asked to avoid" in said
    [there] = marked_against([_tried()], STRAIGHT, _request(avoid_polygons=[area]))
    assert _against(there) == "it runs through an area you asked to avoid"
    assert through_areas(STRAIGHT, [area]) == []

    plan = _plan()  # One stored before `area_from_polygon` saw to it.
    at = plan.route.points[14]
    corners = [
        (at.lon + 0.0003 * a, at.lat + 0.0003 * b)
        for a, b in [(-1, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]
    ]
    area = {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [corners]}}
    request = plan.request.model_copy(update={"avoid_polygons": [area]})
    over = checked_for_request(plan.model_copy(update={"request": request}))
    assert [t for t in over.warnings if "run through an area you asked to avoid" in t]


def test_a_drawn_area_is_kept_and_measured_without_its_crossing() -> None:
    kept, refusal = area_from_polygon(_crossed(1500, 300, 100))
    assert kept is not None and refusal is None
    assert shape(kept["geometry"]).is_valid
    # A figure of eight's halves take from each other: 18 km2 was "encloses no area".
    kept, refusal = area_from_polygon(_crossed(1500, 300, 3000))
    assert kept is None and "km2 cap" in (refusal or "")


def test_a_place_the_line_passes_twice_at_one_spot_is_kept_once() -> None:
    assert _most_in_order([[5.0, 5.0, 5.0], [1.0], [2.0]]) == [None, 1.0, 2.0]


def test_an_area_drawn_on_a_plan_is_told_of_at_once_and_its_ways_are_not_offered() -> None:
    plan = _plan()
    points = plan.route.points
    leaves, joins = points[12], points[17]
    way = [(leaves.lat, leaves.lon), (39.001, -94.585), (joins.lat, joins.lon)]
    segment = plan.segments[14]
    tried = _tried().model_copy(
        update={
            "start_m": segment.cum_start_m,
            "end_m": segment.cum_start_m + segment.length_m,
            "options": [
                _tried().options[0].model_copy(update={"points": way, "length_delta_m": 56.0})
            ],
        }
    )
    plan = plan.model_copy(update={"attempts": [tried]})
    assert _read("use 1B for segment 14", plan).proposals
    assert len(passed_over(plan)) == 1

    half = 0.0003
    ring = [(-1, -1), (1, -1), (1, 1), (-1, 1), (-1, -1)]
    corners = [(-94.585 + half * a, 39.001 + half * b) for a, b in ring]
    area = {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [corners]}}
    request = plan.request.model_copy(update={"avoid_polygons": [area]})
    drawn = checked_for_request(plan.model_copy(update={"request": request}))

    said = _read("use 1B for segment 14", drawn)
    assert not said.proposals
    assert "1B is not offered: it runs through an area you asked to avoid." in said.text
    assert passed_over(drawn) == []
    assert "it runs through an area you asked to avoid" in render_markdown(drawn)
    assert not [text for text in drawn.warnings if "area you asked to avoid" in text]

    at = points[14]
    corners = [(at.lon + half * a, at.lat + half * b) for a, b in ring]
    area = {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [corners]}}
    request = plan.request.model_copy(update={"avoid_polygons": [area]})
    over = checked_for_request(plan.model_copy(update={"request": request}))
    again = checked_for_request(over)
    assert len([t for t in again.warnings if "run through an area you asked to avoid" in t]) == 1


@pytest.mark.parametrize("detour_m", [50.0, 150.0, 300.0, 800.0])
def test_tries_keep_their_place_where_both_ways_of_an_out_and_back_changed(detour_m: float) -> None:
    """Near the turn it is neither the old metres nor the old and all of the change: "ground this
    line no longer covers", of two tunnels it still ran (results/186)."""
    before = _line((0, 0), (5000, 0), (0, 0))
    off = [(1000, 0), (1000, detour_m), (1400, detour_m), (1400, 0)]
    after = _line((0, 0), *off, (5000, 0), *off[::-1], (0, 0))
    longer = 2 * detour_m
    # Not the detours' own ground, which is gone.
    starts = [s for s in range(0, 9900, 100) if not (900 < s + 100 < 1600 or 8500 < s + 100 < 9200)]
    tried = [
        _tried().model_copy(update={"start_m": float(s), "end_m": s + 100.0, "options": []})
        for s in starts
    ]
    for start, now in zip(starts, carried(tried, before, after), strict=True):
        moved = longer * ((start >= 1400) + (start >= 9000))
        assert (now.start_m, now.end_m) == pytest.approx(
            (start + moved, start + 100 + moved), abs=60
        )


def test_a_dead_end_at_the_start_or_the_finish_can_be_put_in() -> None:
    for x in (0, 3000):
        spur = [(x, 0), (x, 400), (x, 0)]
        other = _line(*spur, (3000, 0)) if x == 0 else _line((0, 0), *spur)
        tried = _tried(STRAIGHT, other).model_copy(update={"start_m": 0.0, "end_m": 3000.0})
        found = way_on(STRAIGHT, tried.options[0], 0.0, 3000.0)
        assert found is not None
        begins, ends, more = found
        assert 0 < begins < ends < STRAIGHT.length_m
        assert more == pytest.approx(800.0, abs=30.0)
