"""The GraphHopper adapter and route conditioning (scope 4.3, 6.1; ADR 0001).

No server here. What is tested is the request body, the response parsing and the two
geometry corrections a routed path needs — everything that can be wrong while the HTTP
works fine. The live half is `tests/contract/test_graphhopper.py`.

The request body earns most of the attention because it is the whole contract with the
router and two of its fields are silently wrong rather than loudly wrong: `points` is
**[lon, lat]** where everything else in this codebase is (lat, lon), and without
`ch.disable` a custom model is ignored on a CH-prepared profile rather than rejected. Both
produce a route. Neither produces the right one.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from longrun.core.geo.gpx import DEFAULT_MAX_SPACING_M, densify, haversine_m, normalize
from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.routing.base import NoRouteError, RouterUnavailable
from longrun.core.routing.cached import route_args
from longrun.core.routing.graphhopper import (
    NO_FERRY,
    _routing_error,
    path_to_route,
    route_body,
    url_from_env,
)

FERRY = LatLon(lat=37.7955, lon=-122.3937)
DEYOUNG = LatLon(lat=37.7715, lon=-122.4686)


# --- the request body -------------------------------------------------------


def test_points_go_out_as_lon_lat() -> None:
    """Everything else in this codebase is (lat, lon). GraphHopper is not, and a swap
    routes across the Indian Ocean or, worse, somewhere plausible."""
    body = route_body([FERRY, DEYOUNG])
    assert body["points"] == [[-122.3937, 37.7955], [-122.4686, 37.7715]]


def test_flexible_mode_is_always_on() -> None:
    """A custom model on a CH-prepared profile is *ignored*, not rejected. The route comes
    back looking fine and costed by the wrong model."""
    assert route_body([FERRY, DEYOUNG])["ch.disable"] is True
    assert route_body([FERRY, DEYOUNG], custom_model={"priority": []})["ch.disable"] is True


def test_a_custom_model_is_sent_only_when_there_is_one() -> None:
    """An empty `custom_model` key is not the same as no key: GraphHopper validates it."""
    assert "custom_model" not in route_body([FERRY, DEYOUNG], profile="car")
    model = {"priority": [{"if": "lts >= 3", "multiply_by": "0.2"}]}
    assert route_body([FERRY, DEYOUNG], "car", custom_model=model)["custom_model"] == model


def test_no_run_goes_by_boat() -> None:
    """GraphHopper's foot profile takes a ferry: Long Wharf to East Boston was 1.8 km, half of it
    by water, and the plan paced the boat as running (ADR 0130). A crew's car may take one."""
    keep = {"if": "lts >= 3", "multiply_by": "0.2"}
    for given, before in ((None, []), ({"priority": [keep]}, [keep])):
        body = route_body([FERRY, DEYOUNG], custom_model=given)
        assert body["custom_model"]["priority"] == [*before, NO_FERRY]
    assert "FERRY" not in str(route_body([FERRY, DEYOUNG], profile="car"))


def test_avoid_polygons_become_inline_areas_with_a_priority_rule() -> None:
    """Named `custom_areas` are an import-time artefact of the graph, so a per-plan
    avoidance has to travel in the body - as a FeatureCollection the model refers to."""
    polygon = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}
    model = route_body([FERRY, DEYOUNG], avoid_polygons=[polygon])["custom_model"]
    assert model["areas"]["type"] == "FeatureCollection"
    feature = model["areas"]["features"][0]
    assert feature["geometry"] == polygon
    assert {"if": f"in_{feature['id']}", "multiply_by": "0"} in model["priority"]


def test_an_area_id_reaches_the_router_in_the_spelling_it_accepts() -> None:
    """GraphHopper 11 refuses `avoid-0` with a 400 ("Only letters, numbers and underscore are
    allowed"), and `avoid-0` is what every avoid gesture in this project mints. Found by the
    first live router on this host; the goldens replay cassettes and avoid nothing."""
    polygon = {"type": "Polygon", "coordinates": []}
    areas = [{"id": "avoid-0", "geometry": polygon}, {"id": "avoid_0", "geometry": polygon}]
    model = route_body([FERRY, DEYOUNG], avoid_polygons=areas)["custom_model"]
    ids = [feature["id"] for feature in model["areas"]["features"]]

    assert ids[0] == "avoid_0"
    assert len(set(ids)) == 2, "two areas whose ids collide once mapped stay two areas"
    assert all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", area_id) for area_id in ids)
    assert {f"in_{area_id}" for area_id in ids} <= {rule["if"] for rule in model["priority"]}


def test_avoid_polygons_do_not_discard_an_existing_priority_rule() -> None:
    """Both are `priority` entries, and overwriting one with the other would silently
    drop whichever the caller cared about."""
    keep = {"if": "lts >= 3", "multiply_by": "0.2"}
    model = route_body(
        [FERRY, DEYOUNG],
        avoid_polygons=[{"type": "Polygon", "coordinates": []}],
        custom_model={"priority": [keep]},
    )["custom_model"]
    assert keep in model["priority"]
    assert len(model["priority"]) == 3, "the rule, the area and no ferry"


def test_alternatives_are_asked_for_explicitly() -> None:
    body = route_body([FERRY, DEYOUNG], alternatives=3)
    assert body["algorithm"] == "alternative_route"
    assert body["alternative_route.max_paths"] == 3
    assert "algorithm" not in route_body([FERRY, DEYOUNG])


def test_the_url_comes_from_the_environment_or_the_default() -> None:
    assert url_from_env({}) == "http://localhost:8989"
    assert url_from_env({"LONGRUN_GRAPHHOPPER_URL": "http://elsewhere:1"}) == "http://elsewhere:1"
    assert url_from_env({"LONGRUN_GRAPHHOPPER_URL": "  "}) == "http://localhost:8989"


# --- the response -----------------------------------------------------------


def _path(coords: list[list[float]]) -> dict[str, Any]:
    return {"points": {"type": "LineString", "coordinates": coords}}


def test_a_path_becomes_a_route_with_its_own_cumulative_distance() -> None:
    """Recomputed, never interpolated from `path["distance"]`: `cum_dist_m` is what every
    segment boundary and every ETA keys off, and a router's points are unevenly spaced."""
    route = path_to_route(_path([[-122.4, 37.79], [-122.4, 37.80], [-122.4, 37.81]]), "r")
    assert route.points[0].cum_dist_m == 0.0
    assert route.points[-1].cum_dist_m == pytest.approx(route.length_m, rel=1e-9)


def test_a_routed_path_is_densified() -> None:
    """A router emits points at junctions only - 133 m apart on a straight San Francisco
    street - and every per-point measurement in the system is that much coarser."""
    route = path_to_route(_path([[-122.4, 37.79], [-122.4, 37.81]]), "r")
    gaps = [
        haversine_m(a.lat, a.lon, b.lat, b.lon)
        for a, b in zip(route.points[:-1], route.points[1:], strict=True)
    ]
    assert len(route.points) > 2
    assert max(gaps) <= DEFAULT_MAX_SPACING_M + 1e-6


def test_a_path_with_fewer_than_two_points_is_not_a_route() -> None:
    with pytest.raises(NoRouteError):
        path_to_route(_path([[-122.4, 37.79]]), "r")


def test_a_client_error_is_a_routing_failure_and_a_server_error_is_an_outage() -> None:
    """They need different things done about them: one is a route to change, the other a
    service to restart, and scope 6.4 asks for the graceful version of the first."""

    class _Response:
        def __init__(self, status: int, payload: dict) -> None:
            self.status_code = status
            self._payload = payload
            self.text = ""

        def json(self) -> dict:
            return self._payload

    bad = _routing_error(
        _Response(400, {"message": "Connection between locations not found"}), [FERRY, DEYOUNG]
    )
    assert isinstance(bad, NoRouteError)
    assert "Connection between locations" in str(bad)
    assert isinstance(_routing_error(_Response(503, {}), [FERRY, DEYOUNG]), RouterUnavailable)


def test_a_routing_error_keeps_the_hint_the_server_gave() -> None:
    """ "Could not route" is useless where "nearest connected point is 240 m away" is
    actionable, and GraphHopper puts that in `hints`."""

    class _Response:
        status_code = 400
        text = ""

        @staticmethod
        def json() -> dict:
            return {"hints": [{"message": "Cannot find point 1: 37.8,-122.4"}]}

    assert "Cannot find point 1" in str(_routing_error(_Response(), [FERRY, DEYOUNG]))


# --- way id details ---------------------------------------------------------


def _path(coordinates: list[list[float]], ranges: list[list[Any]] | None = None) -> dict:
    details = {} if ranges is None else {"osm_way_id": ranges}
    return {"points": {"coordinates": coordinates}, "details": details}


#: 100 m north, a 0.2 m stub the router emits where two edges meet, then 100 m more.
_NORTH = [[-94.5, 39.0], [-94.5, 39.0009], [-94.5, 39.0009018], [-94.5, 39.0018]]


def test_a_drawn_point_is_on_the_way_it_was_drawn_along() -> None:
    """The off-by-one here is invisible: the route still scores, with every way id shifted
    along, and every tag-driven scorer quietly describes the wrong way.

    The ranges count four points and the route has seven others: the stub's second point is
    dropped as a duplicate and each 100 m edge gains its middle ones.
    """
    points = path_to_route(_path(_NORTH, [[0, 1, 111], [1, 2, 222], [2, 3, 333]]), "r").points

    assert [round(p.cum_dist_m) for p in points] == [0, 33, 67, 100, 133, 167, 200]
    assert [p.way_id for p in points] == [111, 111, 111, 333, 333, 333, 333]


def test_the_finish_is_on_the_way_it_ends() -> None:
    points = path_to_route(_path(_NORTH, [[0, 99, 111]]), "r").points
    assert {p.way_id for p in points} == {111}


def test_an_edge_with_no_id_says_so_and_leaves_its_neighbours_alone() -> None:
    points = path_to_route(_path(_NORTH, [[0, 2, None], [2, 3, 333]]), "r").points
    assert [p.way_id for p in points] == [None, None, None, 333, 333, 333, 333]


def test_no_details_is_no_ids_rather_than_an_error() -> None:
    assert {p.way_id for p in path_to_route(_path(_NORTH), "r").points} == {None}


def test_a_plan_does_not_store_the_way_of_every_point() -> None:
    route = path_to_route(_path(_NORTH, [[0, 3, 111]]), "r")
    assert "way_id" not in route.model_dump_json()


def test_a_drawn_line_is_not_matched_again() -> None:
    """A match is a guess at what the router already said, and it was a different line."""
    from longrun.core.plan.pipeline import matched_way_ids

    class _Matcher:
        asked = 0

        def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
            self.asked += 1
            return track, [7] * len(track.points)

    matcher = _Matcher()
    drawn = path_to_route(_path(_NORTH, [[0, 3, 111]]), "r")
    assert matched_way_ids(drawn, matcher) == (drawn, [111] * len(drawn.points))
    assert matcher.asked == 0

    recorded_before = path_to_route(_path(_NORTH), "r")
    assert matched_way_ids(recorded_before, matcher) == (recorded_before, [7] * 7)
    assert matcher.asked == 1


def test_asking_for_way_ids_does_not_rekey_a_recorded_route() -> None:
    """And asking for any other detail still does (M23)."""
    waypoints = [FERRY, DEYOUNG]
    bare = route_args(route_body(waypoints), waypoints, "g")
    assert route_args(route_body(waypoints, details=("osm_way_id",)), waypoints, "g") == bare
    keyed = route_args(route_body(waypoints, details=("osm_way_id", "lts")), waypoints, "g")
    assert keyed["details"] == ["lts"]


# --- densify ----------------------------------------------------------------


def _line(count: int, step_deg: float) -> list[RoutePoint]:
    return normalize([(37.79 + i * step_deg, -122.4, None) for i in range(count)])


def test_densify_leaves_a_dense_route_alone() -> None:
    dense = _line(5, 0.0002)  # ~22 m apart
    assert len(densify(dense)) == len(dense)


def test_densify_recomputes_every_distance_after_an_inserted_point() -> None:
    """Inserting a point changes every cumulative distance after it, and `cum_dist_m` is
    what the pacing model integrates and what segment boundaries are cut on."""
    sparse = _line(3, 0.002)  # ~222 m apart
    filled = densify(sparse)
    assert filled[0].cum_dist_m == 0.0
    for a, b in zip(filled[:-1], filled[1:], strict=True):
        assert b.cum_dist_m > a.cum_dist_m
    route = Route(id="r", points=filled)
    assert filled[-1].cum_dist_m == pytest.approx(route.length_m, rel=1e-9)


def test_densify_does_not_invent_elevation() -> None:
    """Elevation comes from the terrain model, never from the route (scope 7.1). An
    interpolated one would be a number nobody measured, indistinguishable from one
    `sample_elevation` produced."""
    sparse = [
        RoutePoint(lat=37.79, lon=-122.4, ele_m=10.0, cum_dist_m=0.0),
        RoutePoint(lat=37.80, lon=-122.4, ele_m=90.0, cum_dist_m=1112.0),
    ]
    inserted = [p for p in densify(sparse) if p.ele_m is None]
    assert inserted, "nothing was inserted, so this proves nothing"


def test_densify_is_a_no_op_on_a_route_too_short_to_have_a_gap() -> None:
    assert densify([]) == []
    single = [RoutePoint(lat=37.79, lon=-122.4, cum_dist_m=0.0)]
    assert densify(single) == single


def test_a_way_id_stays_on_its_own_ground_when_the_line_is_densified() -> None:
    """The details index the server's points and the route has more of them. Expanded over
    the route's points instead, a live 18.5 km Kansas City match put 821 of 863 ids on the
    wrong point and left the last 124 with none."""
    from longrun.core.routing.graphhopper import _way_ids_on, path_to_route

    # Three edges: 1 km of way 1, a 0.3 m stub the decoder drops, 1 km of way 2.
    lats = [39.0, 39.009, 39.0090027, 39.018]
    path = {
        "points": {"coordinates": [[-94.6, lat] for lat in lats]},
        "details": {"osm_way_id": [[0, 1, 1], [1, 2, 9], [2, 3, 2]]},
    }
    route = path_to_route(path, "t")
    ids = _way_ids_on(path, route)

    assert len(route.points) > len(lats)
    assert len(ids) == len(route.points)
    for point, way in zip(route.points, ids, strict=True):
        assert way == (1 if point.lat < 39.0089 else 2), point


def test_a_dropped_point_moves_no_boundary() -> None:
    """Review #11: the dropped points were spread over the line by one scale factor, so where
    they bunched, the next boundary came up short and its point kept the way before it."""
    from longrun.core.routing.graphhopper import _way_ids_on, path_to_route

    metre = 1 / 111_195  # of latitude
    # Twelve points 0.9 m apart at one end, then three blocks, the middle one a crossing.
    north = [0.0] + [100.0 + 0.9 * i for i in range(12)] + [160.0, 172.0, 260.0]
    path = {
        "points": {"coordinates": [[-94.0, 39.0 + y * metre] for y in north]},
        "details": {"osm_way_id": [[0, 12, 1], [12, 13, 2], [13, 14, 3], [14, 15, 4]]},
    }
    route = path_to_route(path, route_id="r")
    ids = _way_ids_on(path, route)

    assert len(ids) == len(route.points)
    for (a, b), way in zip(zip(route.points, route.points[1:], strict=False), ids, strict=False):
        middle = ((a.lat + b.lat) / 2 - 39.0) / metre
        assert way == (1 if middle < 109.9 else 2 if middle < 160 else 3 if middle < 172 else 4)
