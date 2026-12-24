"""Drawing a line of about the length somebody asked for (scope 6.1, 8.1 step 3; ADR 0068).

"30 km loop from X" names one point and a length, and a router joins points. So this chooses
points - a ring beside the start for a loop, a bulge on the longest leg for a point-to-point
that should be longer than its shortest line - and lets the router draw through them. Scope
3.1 holds: nothing here is a line, only places to pass, and every metre is the router's.

GraphHopper's own `round_trip` was measured first and not used: six seeds asking for 30 km in
Kansas City came back 22.1-27.7 km, one of them after 39.6 s (ADR 0068). Rings through plain
`route` answer in about 0.1 s, are the same every time, and need nothing of the engine.

Several shapes are drawn and one is kept: inside the tolerance first, then least of the line
run twice or beside fast traffic. The loop (scope 8.1 step 6) improves it from there.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import numpy as np

from longrun.core.geo.gpx import haversine_m
from longrun.core.models.context import BudgetExceeded
from longrun.core.models.geometry import LatLon, Route
from longrun.core.routing.base import NoRouteError

#: Draws one line through the points and says what share of it is LTS 3 or worse.
Draw = Callable[[Sequence[LatLon]], tuple[Route, float]]

#: Directions a loop's ring is tried in, and how often each is resized towards the target.
BEARINGS = 8
RESIZES = 3

#: How much longer a street route is than the smooth curve it follows. Only a first guess.
WIGGLE = 1.25

#: Two stretches this close, this far apart along the line, are the same street run twice.
SAME_STREET_M = 15.0
APART_M = 200.0

#: A dead-end spur longer than this at a shaping point is worth moving the point for.
SPUR_M = 60.0

_M_PER_DEG = 111_195.0


@dataclass(frozen=True)
class Shaped:
    """A line near the asked-for length, and the points that made it so."""

    route: Route
    shape_via: list[LatLon] = field(default_factory=list)
    #: What the runner should know: that no line of that length was found, and what was.
    note: str | None = None


@dataclass(frozen=True)
class _Layout:
    """One family of shaping points on one leg, sized by a single number of metres."""

    leg: int
    bearing_deg: float
    ring: bool

    def points(self, a: LatLon, b: LatLon, size_m: float) -> list[LatLon]:
        if self.ring:
            # A circle through the start: its centre is `size_m` away, and three quarter
            # points of it are passed. The start is the fourth.
            centre = _offset(a, self.bearing_deg, size_m)
            return [_offset(centre, self.bearing_deg + turn, size_m) for turn in (-90.0, 0.0, 90.0)]
        out = []
        for f in (0.25, 0.5, 0.75):
            on = LatLon(lat=a.lat + (b.lat - a.lat) * f, lon=a.lon + (b.lon - a.lon) * f)
            out.append(_offset(on, self.bearing_deg, size_m * math.sin(math.pi * f)))
        return out


def shape_to_distance(
    draw: Draw, waypoints: Sequence[LatLon], target_m: float, tolerance_m: float
) -> Shaped:
    """The best line through `waypoints` that is about `target_m` long.

    Raises `NoRouteError` only when the runner's own points cannot be joined; a shaping point
    that cannot be reached costs that shape and nothing else.
    """
    points = list(waypoints)
    bare_loop = len(points) == 2 and points[0] == points[1]
    base: Route | None = None
    if not bare_loop:
        base, _ = draw(points)
        if abs(base.length_m - target_m) <= tolerance_m:
            return Shaped(base)
        if base.length_m > target_m:
            return Shaped(
                base,
                note=f"the shortest line found through these points is "
                f"{base.length_m / 1000:.1f} km, longer than the "
                f"{target_m / 1000:.1f} km asked for",
            )

    base_m = base.length_m if base is not None else 0.0
    tried: list[tuple[tuple[float, float], Shaped]] = []
    failure: NoRouteError | None = None
    for layout in _layouts(points):
        try:
            found = _fit(draw, points, layout, base_m, target_m, tolerance_m)
        except NoRouteError as exc:
            failure = exc
            continue
        except BudgetExceeded:
            break
        if found is not None:
            tried.append(found)

    if not tried:
        if base is None:
            raise failure or NoRouteError(points[0], points[-1], detail="no loop could be drawn")
        return Shaped(
            base,
            note=f"nothing longer than {base.length_m / 1000:.1f} km could be drawn "
            f"towards the {target_m / 1000:.1f} km asked for",
        )
    (miss_m, _), best = min(tried, key=lambda pair: pair[0])
    if miss_m > 0:
        return Shaped(
            best.route,
            best.shape_via,
            f"the closest line found is {best.route.length_m / 1000:.1f} km against the "
            f"{target_m / 1000:.1f} km asked for",
        )
    return best


def _layouts(points: list[LatLon]) -> list[_Layout]:
    """A ring in every direction for a leg that returns, a bulge either side for one that does
    not. The longest leg takes the extra length: it has the most room to bend."""
    legs = list(zip(points[:-1], points[1:], strict=True))
    leg = max(range(len(legs)), key=lambda i: _gap_m(*legs[i]))
    a, b = legs[leg]
    if _gap_m(a, b) < APART_M:
        return [_Layout(leg, 360.0 * i / BEARINGS, ring=True) for i in range(BEARINGS)]
    along = _bearing(a, b)
    return [_Layout(leg, along + side, ring=False) for side in (90.0, -90.0)]


def _fit(
    draw: Draw,
    points: list[LatLon],
    layout: _Layout,
    base_m: float,
    target_m: float,
    tolerance_m: float,
) -> tuple[tuple[float, float], Shaped] | None:
    """Resize one layout until its line is long enough, and keep the best size tried."""
    a, b = points[layout.leg], points[layout.leg + 1]
    want = target_m - base_m
    if layout.ring:
        size = want / (2 * math.pi * WIGGLE)
    else:
        # Half the extra length each way is what an out-and-back bulge would need.
        chord = _gap_m(a, b)
        size = math.sqrt(max((chord + want / WIGGLE) ** 2 - chord**2, 1.0)) / 2

    best: tuple[tuple[float, float], Shaped] | None = None
    for _ in range(RESIZES):
        shape = layout.points(a, b, size)
        route, stress = draw(_threaded(points, layout.leg, shape))
        moved = _off_spurs(route, shape)
        if moved != shape:
            shape = moved
            route, stress = draw(_threaded(points, layout.leg, shape))
        miss = max(0.0, abs(route.length_m - target_m) - tolerance_m)
        # A metre run twice and a metre beside fast traffic cost the same here. The loop
        # weighs them properly; this only picks where it starts.
        rank = (round(miss), retraced(route) + stress)
        if best is None or rank < best[0]:
            best = (rank, Shaped(route, shape))
        if miss == 0:
            break
        extra = max(route.length_m - base_m, 1.0)
        size *= min(max(want / extra, 0.4), 2.5)
    return best


def _threaded(points: list[LatLon], leg: int, shape: list[LatLon]) -> list[LatLon]:
    return [*points[: leg + 1], *shape, *points[leg + 1 :]]


def retraced(route: Route) -> float:
    """The share of the line that runs along another part of itself."""
    x, y, cum = _local(route)
    twice = 0
    for i in range(len(x)):
        near = (x - x[i]) ** 2 + (y - y[i]) ** 2 < SAME_STREET_M**2
        # Along a closed loop the finish is next to the start, and that is not a repeat.
        along = np.abs(cum - cum[i])
        along = np.minimum(along, cum[-1] - along)
        twice += bool(np.any(near & (along > APART_M)))
    return twice / len(x)


def _off_spurs(route: Route, shape: list[LatLon]) -> list[LatLon]:
    """`shape` with each point at the end of a dead end moved back to where it began.

    A shaping point is a place on a map, not a place to visit: when the nearest street to it
    is a cul-de-sac the line runs in and straight back out, for nothing.
    """
    x, y, cum = _local(route)
    out = []
    for point in shape:
        px = (
            (point.lon - route.points[0].lon)
            * _M_PER_DEG
            * math.cos(math.radians(route.points[0].lat))
        )
        py = (point.lat - route.points[0].lat) * _M_PER_DEG
        tip = int(np.argmin((x - px) ** 2 + (y - py) ** 2))
        reach = 0
        while (
            tip - reach - 1 >= 0
            and tip + reach + 1 < len(x)
            and math.hypot(
                x[tip - reach - 1] - x[tip + reach + 1], y[tip - reach - 1] - y[tip + reach + 1]
            )
            < SAME_STREET_M
        ):
            reach += 1
        if reach and cum[tip] - cum[tip - reach] > SPUR_M:
            mouth = route.points[tip - reach]
            out.append(LatLon(lat=mouth.lat, lon=mouth.lon))
        else:
            out.append(point)
    return out


def _local(route: Route) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Metres east and north of the start. Flat-earth, which 15 m comparisons do not notice."""
    lat = np.array([p.lat for p in route.points])
    lon = np.array([p.lon for p in route.points])
    scale = _M_PER_DEG * math.cos(math.radians(float(lat[0])))
    cum = np.array([p.cum_dist_m for p in route.points])
    return (lon - lon[0]) * scale, (lat - lat[0]) * _M_PER_DEG, cum


def _gap_m(a: LatLon, b: LatLon) -> float:
    return haversine_m(a.lat, a.lon, b.lat, b.lon)


def _bearing(a: LatLon, b: LatLon) -> float:
    east = (b.lon - a.lon) * math.cos(math.radians(a.lat))
    return math.degrees(math.atan2(east, b.lat - a.lat))


def _offset(point: LatLon, bearing_deg: float, distance_m: float) -> LatLon:
    """Rounded, because a shaping point goes into a routing request's cache key."""
    turn = math.radians(bearing_deg)
    north = distance_m * math.cos(turn) / _M_PER_DEG
    east = distance_m * math.sin(turn) / (_M_PER_DEG * math.cos(math.radians(point.lat)))
    return LatLon(lat=round(point.lat + north, 5), lon=round(point.lon + east, 5))


__all__ = ["Draw", "Shaped", "retraced", "shape_to_distance"]
