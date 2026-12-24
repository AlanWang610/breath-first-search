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
