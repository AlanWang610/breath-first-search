"""Scope 6.4: a route that cannot be drawn names the two points that could not be joined."""

from __future__ import annotations

from typing import Any

from longrun.core.models.context import BudgetExceeded
from longrun.core.models.geometry import LatLon
from longrun.core.routing.base import NoRouteError
from longrun.core.routing.noroute import locate_failure

A, B, C, D = (LatLon(lat=39.0, lon=-94.6 + 0.02 * i) for i in range(4))
AREA = [{"id": "avoid_0"}]
WHOLE = NoRouteError(A, D, detail="the router's own words")


def _router(broken: Any) -> Any:
    def route(points: list[LatLon], *, avoid_polygons: Any = None, **_: Any) -> str:
        if broken(points[0], points[1], avoid_polygons):
            raise NoRouteError(points[0], points[1], detail="connection not found")
        return "a line"

    return route


def test_the_first_pair_that_fails_is_named_with_how_near_it_gets() -> None:
    # Nothing east of 600 m short of C can be reached.
    wall = C.lon - 600 / (111_195 * 0.777)
    found = locate_failure(_router(lambda a, b, _: a.lon < wall < b.lon), [A, B, C, D], WHOLE)

    assert (found.start, found.end) == (B, C)
    assert found.nearest_connected_m == 1000.0
    assert "via point 1 could not be joined to via point 2" in str(found)
    assert "connection not found" in str(found)


def test_an_avoided_area_that_closes_the_way_is_what_gets_blamed() -> None:
    found = locate_failure(
        _router(lambda a, b, areas: bool(areas) and b == D), [A, D], WHOLE, avoid_polygons=AREA
    )
    assert "the start could not be joined to the finish" in str(found)
    assert "an avoid closes the way" in str(found)


def test_a_loop_says_it_could_not_get_back() -> None:
    found = locate_failure(_router(lambda a, b, _: a == B), [A, B, A], WHOLE)
    assert "via point 1 could not be joined to the start again" in str(found)


def test_what_cannot_be_narrowed_is_returned_as_it_was() -> None:
    assert locate_failure(_router(lambda *_: False), [A, D], WHOLE) is WHOLE

    def spent(*_: Any, **__: Any) -> None:
        raise BudgetExceeded("200 external calls")

    assert locate_failure(spent, [A, D], WHOLE) is WHOLE
