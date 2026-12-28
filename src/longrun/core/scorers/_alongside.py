"""Where a run goes along something drawn on the ground, and does not only cross it.

Gate 2 of ADR 0013 compared one direction of the route with one of the closure. A run up a shut
street that turns off it has its next street's direction at the corner, and an L-shaped closure
under an L-shaped run has nobody's, so both were read as a cross street (results/114). Here the two
are compared piece by piece, wherever they lie together. Each stretch of that is judged by itself: a
street crossed on the way out and on the way back is crossed twice, and not run along (results/121).
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, NamedTuple

import numpy as np

from longrun.core.geo.unmoved import Span, joined
from longrun.core.scorers._common import vertices

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.scorers._closed_road import Roads
    from longrun.core.scorers._common import RouteFrame

#: How often along the route the two are compared.
STEP_M = 2.0

#: The way a line goes at a place is the way to where it is this much further on. Shorter follows
#: the jitter of a trace, longer sees round corners.
CHORD_M = 10.0

#: Going one way for less than this is what a crossing does: a jog of some 20 m between the two
#: halves of a staggered crossroads, which looks 4 m longer at each end to `CHORD_M`.
CROSSED_WITHIN_M = 30.0

#: How much of something shorter than that has to be run to be run along. Half of a 40 m block is
#: what a staggered crossing of it does.
MOST_OF_IT = 0.8

#: Two stretches this close together are one: a trace that shakes, or a kink in either line. At 8 m
#: the two halves of a street corner were joined, and a run over it was along the street.
ONE_STRETCH_M = 6.0


def along(
    frame: RouteFrame,
    geometry: dict[str, Any],
    within_m: float,
    angle_deg: float,
    roads: Roads | None = None,
) -> tuple[Span, ...]:
    """The stretches of the route that run along a geometry, or none if it only crosses it.

    A line is run along where the route is `within_m` of it and going its way, and by `roads` is not
    on another way than the one the line is on. An area is where the route is in it, but for a strip
    crossed from side to side. Something shorter than a crossing is run along when most of it is.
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
    size = float(np.sum(shapely.length(lines)) + np.sum(shapely.length(edges)) / 2)

    def stretches(here: Any) -> tuple[Span, ...]:
        half = STEP_M / 2
        spans = [(float(m) - half, float(m) + half) for m in at[here]]
        # Under a step short of it is the rounding of where a stretch was looked at.
        least = min(CROSSED_WITHIN_M, size * MOST_OF_IT) - half
        return tuple((a, b) for a, b in joined(spans, ONE_STRETCH_M) if b - a > least)

    inside = np.zeros(at.size, dtype=bool)
    if areas.size:
        inside = shapely.intersects(shapely.union_all(areas), points)
        deep = shapely.distance(shapely.union_all(edges), points) > within_m
        inside &= deep | _same_way(frame, at, _nearest(points, edges), angle_deg)
    if not lines.size:
        return stretches(inside)
    works = _nearest(points, lines)
    beside = _same_way(frame, at, works, angle_deg)
    found = stretches(inside | beside)
    # The map is only asked about a closure that would count.
    if roads is None or not found or not beside.any():
        return found
    works = Nearest(*(each[beside] for each in works))
    beside[beside] = ~roads.elsewhere(at[beside], works, angle_deg)
    return stretches(inside | beside)


def _place(frame: RouteFrame, cum_m: Any) -> Any:
    """The route's own metres east and north at these distances along it."""
    return np.column_stack([np.interp(cum_m, frame.cum, axis) for axis in frame.xy.T])


class Nearest(NamedTuple):
    """Where some lines are nearest to each of some places."""

    #: Which line that is, and how far along it.
    line: Any
    met_m: Any

    @property
    def on_it(self) -> Any:
        """Whether it is on the line and not at an end of it."""
        import shapely

        inside = (self.met_m > 0.0) & (self.met_m < shapely.length(self.line))
        return shapely.is_closed(self.line) | inside

    def ways(self) -> tuple[Any, Any, Any]:
        """The place itself, in metres east and north, and which way the line goes there: from it,
        and to it."""
        import shapely

        most = shapely.length(self.line)
        behind, here, ahead = (
            shapely.get_coordinates(
                shapely.line_interpolate_point(self.line, np.clip(m, 0.0, most))
            )
            for m in (self.met_m - CHORD_M, self.met_m, self.met_m + CHORD_M)
        )
        return here, ahead - here, here - behind


def _nearest(points: Any, lines: Any) -> Nearest:
    import shapely

    line = lines[np.argmin(shapely.distance(points[:, None], lines[None, :]), axis=1)]
    return Nearest(line, shapely.line_locate_point(line, points))


def _same_way(frame: RouteFrame, at: Any, works: Nearest, angle_deg: float) -> Any:
    """Whether the route at each place goes the way of the line nearest to it.

    To and from the place are both tried, of the route and of the line, for either may turn there.
    Past the end of a line is not along it.
    """
    here = _place(frame, at)
    _, *goes = works.ways()
    same = np.zeros(at.size, dtype=bool)
    for one in (_place(frame, at + CHORD_M) - here, here - _place(frame, at - CHORD_M)):
        for other in goes:
            size = np.hypot(*one.T) * np.hypot(*other.T)
            straight = np.abs(np.sum(one * other, axis=1)) >= size * math.cos(
                math.radians(angle_deg)
            )
            same |= straight & (size > 1.0)
    return same & works.on_it


__all__ = [
    "CHORD_M",
    "CROSSED_WITHIN_M",
    "MOST_OF_IT",
    "ONE_STRETCH_M",
    "STEP_M",
    "Nearest",
    "along",
]
