"""Where a run goes along something drawn on the ground, and does not only cross it.

Gate 2 of ADR 0013 compared one direction of the route with one of the closure. A run up a shut
street that turns off it has its next street's direction at the corner, and an L-shaped closure
under an L-shaped run has nobody's, so both were read as a cross street (results/114). Here the two
are compared piece by piece, wherever they lie together.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import numpy as np

from longrun.core.geo.unmoved import Span, joined
from longrun.core.scorers._common import vertices

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.scorers._common import RouteFrame

#: How often along the route the two are compared.
STEP_M = 2.0

#: The way a line goes at a place is the way to where it is this much further on. Shorter follows
#: the jitter of a trace, longer sees round corners.
CHORD_M = 10.0

#: Going one way for less than this is what a crossing does: a jog of some 20 m between the two
#: halves of a staggered crossroads, which looks 4 m longer at each end to `CHORD_M`.
CROSSED_WITHIN_M = 30.0


def along(
    frame: RouteFrame, geometry: dict[str, Any], within_m: float, angle_deg: float
) -> tuple[Span, ...]:
    """The stretches of the route that run along a geometry, or none if it only crosses it.

    A line is run along where the route is `within_m` of it and going its way. An area is where the
    route is in it, but for a strip crossed from side to side. Something shorter than a crossing is
    run along when half of it is.
    """
    import shapely

    if geometry.get("type") == "MultiPoint":
        # A road given as its two ends.
        geometry = {"type": "LineString", "coordinates": vertices(geometry)}
    shape = frame.local_shape(geometry)
    beside = frame.beside(geometry, within_m)
    if not beside:
        return ()
    at = np.concatenate([np.arange(a + STEP_M / 2, b, STEP_M) for a, b in beside])
    parts = shapely.get_parts(shapely.get_parts(shape))
    kinds = shapely.get_dimensions(parts)
    lines = shapely.get_parts(shapely.line_merge(shapely.multilinestrings(parts[kinds == 1])))
    areas = parts[kinds == 2]
    edges = shapely.get_parts(shapely.boundary(areas))
    if not at.size or not (lines.size or areas.size):
        return ()

    points = shapely.points(_place(frame, at))
    here = np.zeros(at.size, dtype=bool)
    if lines.size:
        here |= _same_way(frame, at, points, lines, angle_deg)
    if areas.size:
        inside = shapely.intersects(shapely.union_all(areas), points)
        deep = shapely.distance(shapely.union_all(edges), points) > within_m
        here |= inside & (deep | _same_way(frame, at, points, edges, angle_deg))

    size = float(np.sum(shapely.length(lines)) + np.sum(shapely.length(edges)) / 2)
    if np.count_nonzero(here) * STEP_M < min(CROSSED_WITHIN_M, size / 2):
        return ()
    half = STEP_M / 2
    return tuple(joined([(float(m) - half, float(m) + half) for m in at[here]]))


def _place(frame: RouteFrame, cum_m: Any) -> Any:
    """The route's own metres east and north at these distances along it."""
    return np.column_stack([np.interp(cum_m, frame.cum, axis) for axis in frame.xy.T])


def _same_way(frame: RouteFrame, at: Any, points: Any, lines: Any, angle_deg: float) -> Any:
    """Whether the route at each place goes the way of the line nearest to it.

    To and from the place are both tried, of the route and of the line, for either may turn there.
    Past the end of a line is not along it.
    """
    import shapely

    line = lines[np.argmin(shapely.distance(points[:, None], lines[None, :]), axis=1)]
    met, length = shapely.line_locate_point(line, points), shapely.length(line)

    def on_line(m: Any) -> Any:
        return shapely.get_coordinates(
            shapely.line_interpolate_point(line, np.clip(m, 0.0, length))
        )

    def on_route(m: Any) -> Any:
        return _place(frame, m)

    same = np.zeros(at.size, dtype=bool)
    for one in (on_route(at + CHORD_M) - on_route(at), on_route(at) - on_route(at - CHORD_M)):
        for other in (on_line(met + CHORD_M) - on_line(met), on_line(met) - on_line(met - CHORD_M)):
            size = np.hypot(*one.T) * np.hypot(*other.T)
            straight = np.abs(np.sum(one * other, axis=1)) >= size * math.cos(
                math.radians(angle_deg)
            )
            same |= straight & (size > 1.0)
    return same & (shapely.is_closed(line) | ((met > 0.0) & (met < length)))


__all__ = ["CHORD_M", "CROSSED_WITHIN_M", "STEP_M", "along"]
