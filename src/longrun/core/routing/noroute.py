"""Saying *which* two points could not be joined (scope 6.4's graceful no-route).

"The router adapter returns the nearest-connected failure (which via-point pair could not be
joined) rather than a bare error". A router refuses the whole request, so a route through
five points that fails on one gap named only its first and last. This asks again pair by
pair, and then walks back along the failing gap for the nearest place that does connect.

Only `Router.route` is used, so any engine behind the protocol gets it. Each question is a
metered call, and there are at most `len(waypoints) + len(PROBE_M) + 1` of them.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from longrun.core.geo.gpx import haversine_m
from longrun.core.models.context import BudgetExceeded
from longrun.core.models.geometry import LatLon
from longrun.core.routing.base import NoRouteError, RouterUnavailable

#: How far back from the unreachable point to look for somewhere reachable, in metres.
PROBE_M: tuple[float, ...] = (100.0, 250.0, 500.0, 1000.0, 2000.0)


def label_of(index: int, count: int, *, loop: bool = False) -> str:
    if index == 0:
        return "the start"
    if index == count - 1:
        return "the start again" if loop else "the finish"
    return f"via point {index}"


def locate_failure(
    route: Callable[..., Any],
    waypoints: Sequence[LatLon],
    error: NoRouteError,
    *,
    avoid_polygons: list[dict[str, Any]] | None = None,
    **costing: Any,
) -> NoRouteError:
    """`error`, narrowed to the first pair that cannot be joined. Never raises a new kind."""

    def joins(a: LatLon, b: LatLon, areas: list[dict[str, Any]] | None) -> NoRouteError | None:
        try:
            route([a, b], avoid_polygons=areas, **costing)
        except NoRouteError as exc:
            return exc
        return None

    try:
        for index, (a, b) in enumerate(zip(waypoints[:-1], waypoints[1:], strict=True)):
            failed = joins(a, b, avoid_polygons)
            if failed is None:
                continue
            count = len(waypoints)
            loop = waypoints[0] == waypoints[-1]
            names = (label_of(index, count, loop=loop), label_of(index + 1, count, loop=loop))
            detail = f"{names[0]} could not be joined to {names[1]}"
            if avoid_polygons and joins(a, b, None) is None:
                detail += "; they join when the avoided areas are open, so an avoid closes the way"
                return NoRouteError(a, b, detail=detail)
            if failed.detail:
                detail += f" ({failed.detail})"
            return NoRouteError(a, b, _nearest_m(a, b, joins, avoid_polygons), detail)
    except (RouterUnavailable, BudgetExceeded):
        pass
    return error


def _nearest_m(
    a: LatLon, b: LatLon, joins: Callable[..., Any], areas: list[dict[str, Any]] | None
) -> float | None:
    """How far short of `b`, on the straight line to it, `a` can still get."""
    gap = haversine_m(a.lat, a.lon, b.lat, b.lon)
    for back in PROBE_M:
        if back >= gap:
            break
        f = back / gap
        probe = LatLon(lat=b.lat + (a.lat - b.lat) * f, lon=b.lon + (a.lon - b.lon) * f)
        if joins(a, probe, areas) is None:
            return back
    return None


__all__ = ["PROBE_M", "label_of", "locate_failure"]
