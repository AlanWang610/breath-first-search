"""Points that make a line the length somebody asked for (scope 6.1, ADR 0068).

The router here is a town of right angles: it joins two points by going north or south and
then east or west. It draws every line, as the real one does; the code under test only says
where to pass.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import pytest

from longrun.core.geo.gpx import haversine_m, normalize
from longrun.core.models.context import BudgetExceeded
from longrun.core.models.geometry import LatLon, Route
from longrun.core.routing.base import NoRouteError
from longrun.core.routing.shape import BEARINGS, RESIZES, retraced, shape_to_distance

HOME = LatLon(lat=39.05, lon=-94.58)
FAR = LatLon(lat=39.05, lon=-94.46)


def _street(a: LatLon, b: LatLon) -> list[tuple[float, float, None]]:
    corner = LatLon(lat=b.lat, lon=a.lon)
    out: list[tuple[float, float, None]] = []
    for p, q in ((a, corner), (corner, b)):
        steps = max(1, math.ceil(haversine_m(p.lat, p.lon, q.lat, q.lon) / 50.0))
        out += [
            (p.lat + (q.lat - p.lat) * i / steps, p.lon + (q.lon - p.lon) * i / steps, None)
            for i in range(steps)
        ]
    return out


class Town:
    def __init__(self) -> None:
        self.asked: list[list[LatLon]] = []

    def draw(self, points: Sequence[LatLon]) -> tuple[Route, float]:
        self.asked.append(list(points))
        raw = [p for a, b in zip(points[:-1], points[1:], strict=True) for p in _street(a, b)]
        raw.append((points[-1].lat, points[-1].lon, None))
        return Route(id="r", source="generated", points=normalize(raw)), 0.0


@pytest.mark.parametrize("km", [10.0, 30.0, 50.0])
def test_a_loop_comes_out_the_length_asked_for(km: float) -> None:
    town = Town()
    shaped = shape_to_distance(town.draw, [HOME, HOME], km * 1000, km * 100)

    assert shaped.note is None
    assert abs(shaped.route.length_m - km * 1000) <= km * 100
    first, last = shaped.route.points[0], shaped.route.points[-1]
    assert (first.lat, first.lon) == (last.lat, last.lon) == (HOME.lat, HOME.lon)
    # A loop, and not a street run out and back.
    assert retraced(shaped.route) < 0.2
    assert len(shaped.shape_via) == 3
    # Two draws a size at most: the shape, and the shape with its dead ends moved.
    assert len(town.asked) <= BEARINGS * RESIZES * 2


def test_the_same_request_gives_the_same_loop() -> None:
    first, second = (
        shape_to_distance(Town().draw, [HOME, HOME], 20_000, 2_000).shape_via for _ in range(2)
    )
    assert first == second


def test_a_longer_point_to_point_bends_rather_than_moving_its_ends() -> None:
    town = Town()
    direct, _ = town.draw([HOME, FAR])
    target = direct.length_m * 1.6
    shaped = shape_to_distance(town.draw, [HOME, FAR], target, target * 0.05)

    assert abs(shaped.route.length_m - target) <= target * 0.05
    assert (shaped.route.points[0].lon, shaped.route.points[-1].lon) == (HOME.lon, FAR.lon)


def test_a_line_already_long_enough_is_left_alone() -> None:
    town = Town()
    direct, _ = town.draw([HOME, FAR])
    town.asked.clear()
    shaped = shape_to_distance(town.draw, [HOME, FAR], direct.length_m + 100, 500)
    assert shaped.shape_via == [] and shaped.note is None
    assert len(town.asked) == 1


def test_a_target_shorter_than_the_way_there_is_said_and_not_met() -> None:
    shaped = shape_to_distance(Town().draw, [HOME, FAR], 3_000, 300)
    assert shaped.shape_via == []
    assert shaped.note is not None and "longer than the 3.0 km asked for" in shaped.note


def test_a_direction_the_router_cannot_reach_costs_only_that_direction() -> None:
    town = Town()

    def coast(points: Sequence[LatLon]) -> tuple[Route, float]:
        for p in points:
            if p.lon < HOME.lon - 0.001:
                raise NoRouteError(HOME, p, detail="water")
        return town.draw(points)

    shaped = shape_to_distance(coast, [HOME, HOME], 20_000, 3_000)
    assert abs(shaped.route.length_m - 20_000) <= 3_000

    def island(points: Sequence[LatLon]) -> tuple[Route, float]:
        raise NoRouteError(points[0], points[1], detail="water")

    with pytest.raises(NoRouteError, match="water"):
        shape_to_distance(island, [HOME, HOME], 20_000, 3_000)


def test_a_spent_call_budget_keeps_the_best_line_so_far() -> None:
    town = Town()

    def metered(points: Sequence[LatLon]) -> tuple[Route, float]:
        if len(town.asked) >= 6:
            raise BudgetExceeded("200 external calls")
        return town.draw(points)

    shaped = shape_to_distance(metered, [HOME, HOME], 20_000, 2_000)
    assert shaped.route.length_m > 10_000


def _fenced(town: Town, south_km: float, north_km: float, side_km: float) -> object:
    """A graph with edges, which it names when it refuses, as GraphHopper does."""
    up = 1 / 111.195
    west, east = (HOME.lon + s * side_km * up / 0.777 for s in (-1, 1))
    bounds = (west, HOME.lat - south_km * up, east, HOME.lat + north_km * up)

    def draw(points: Sequence[LatLon]) -> tuple[Route, float]:
        for p in points:
            if not (bounds[0] <= p.lon <= bounds[2] and bounds[1] <= p.lat <= bounds[3]):
                raise NoRouteError(HOME, p, detail="out of bounds", bounds=bounds)
        return town.draw(points)

    return draw


def test_a_ring_that_would_leave_the_graph_is_pressed_against_its_edge() -> None:
    """100 km from the Nelson-Atkins, 13 km from the graph's south edge: every ring left the
    map, and a region 40 km across had "no loop" of 100 km in it (ADR 0090)."""
    draw = _fenced(Town(), south_km=13, north_km=25, side_km=20)
    shaped = shape_to_distance(draw, [HOME, HOME], 100_000, 5_000)  # type: ignore[arg-type]

    assert shaped.note is None
    assert abs(shaped.route.length_m - 100_000) <= 5_000


def test_a_size_that_cannot_be_drawn_does_not_lose_one_that_was() -> None:
    town = Town()
    calls = 0

    def one_then_water(points: Sequence[LatLon]) -> tuple[Route, float]:
        nonlocal calls
        calls += 1
        if calls % 2 == 0:
            raise NoRouteError(HOME, points[1], detail="water")
        return town.draw(points)

    shaped = shape_to_distance(one_then_water, [HOME, HOME], 200_000, 100)
    assert shaped.route.length_m > 50_000


def test_a_length_that_jumps_is_closed_in_on_from_both_sides() -> None:
    """A ring that grows across a river gains the detour to the bridge all at once: sizes
    either side of 80 km came out 62.6 and 107.1, and the search stopped at 94."""
    town = Town()

    def river(points: Sequence[LatLon]) -> tuple[Route, float]:
        route, stress = town.draw(points)
        if max(p.lat for p in points) > HOME.lat + 0.12:
            far = [*points[:-1], LatLon(lat=HOME.lat + 0.12, lon=HOME.lon - 0.1), points[-1]]
            route, stress = town.draw(far)
        return route, stress

    shaped = shape_to_distance(river, [HOME, HOME], 60_000, 1_500)
    assert shaped.note is None


def test_the_graphs_edges_are_read_from_its_refusal() -> None:
    from longrun.core.routing.graphhopper import no_route

    said = (
        "Point 1 is out of bounds: 39.045,-94.88, the bounds are: "
        "-94.8235376,-94.3658773,38.9263808,39.2709152"
    )
    assert no_route([HOME, HOME], said).bounds == (-94.8235376, 38.9263808, -94.3658773, 39.2709152)
    assert no_route([HOME, HOME], "Cannot find point 2").bounds is None


@pytest.mark.parametrize("calls", [0, 1])
def test_a_search_with_no_calls_left_does_not_say_there_is_no_route(calls: int) -> None:
    """`no pedestrian route ... no loop could be drawn` sent the runner to change a request
    there was nothing wrong with."""
    town = Town()

    def draw(points: Sequence[LatLon]) -> tuple[Route, float]:
        if len(town.asked) >= calls:
            raise BudgetExceeded(f"external API budget exhausted ({calls} calls)")
        town.asked.append(list(points))
        raise NoRouteError(points[0], points[-1], detail="water")

    with pytest.raises(BudgetExceeded, match="budget exhausted"):
        shape_to_distance(draw, [HOME, HOME], 8000, 800)


def test_a_search_cut_short_says_so_beside_the_line_it_settled_for() -> None:
    town = Town()

    def draw(points: Sequence[LatLon]) -> tuple[Route, float]:
        if len(town.asked) >= 1:
            raise BudgetExceeded("external API budget exhausted (1 calls)")
        return town.draw(points)

    shaped = shape_to_distance(draw, [HOME, FAR], 90_000, 900)
    assert shaped.note is not None and "budget exhausted" in shaped.note


def test_two_loops_from_one_start_when_no_single_one_fits() -> None:
    """A 50 km loop from the middle of Portland was a third out-and-back: the map ends on one
    side and there are rivers on two."""
    town = Town()
    km = 1 / 111.195

    def two_banks(points: Sequence[LatLon]) -> tuple[Route, float]:
        for p in points:
            north, east = (p.lat - HOME.lat) / km, (p.lon - HOME.lon) / km * 0.777
            if north * east < -0.5 or max(abs(north), abs(east)) > 5.3:
                raise NoRouteError(HOME, p, detail="water")
        return town.draw(points)

    shaped = shape_to_distance(two_banks, [HOME, HOME], 40_000, 2_000)
    assert abs(shaped.route.length_m - 40_000) <= 2_000
    assert shaped.note is None and retraced(shaped.route) < 0.1
    norths = [p.lat - HOME.lat for p in shaped.shape_via]
    assert max(norths) > 2 * km and min(norths) < -2 * km, "one loop on each side"


def test_a_line_that_has_to_repeat_itself_says_so() -> None:
    town = Town()

    def causeway(points: Sequence[LatLon]) -> tuple[Route, float]:
        return town.draw([LatLon(lat=HOME.lat, lon=p.lon) for p in points])

    shaped = shape_to_distance(causeway, [HOME, HOME], 20_000, 2_000)
    assert shaped.note is not None and "run twice" in shaped.note
