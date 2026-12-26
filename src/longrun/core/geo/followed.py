"""Whether a line runs along the ways on the map, and not only near some of them.

Every point of a straight line through the blocks of a town is a few metres from one street or
another. Of 5,000 such lines in five cities, 782 were within 15 m of a way at each point, and most
of those went through buildings (ADR 0124). What tells them from a line along a road is that the
ways near them are pieces of streets they cross, joined to nothing. So the ways are cut to a band
around the line, what is left is joined where it meets, and each joined piece says how far it goes
along.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely

from longrun.core.geo.around import around

if TYPE_CHECKING:  # pragma: no cover
    from geopandas import GeoDataFrame

    from longrun.core.models.geometry import Route

#: How far to the side of the ways a straight run may be and still follow them. At 8 m a line drawn
#: 5 m to the side of its road is known 97 times in 100 or more, and one down the middle of a
#: divided road 55 to 100 times, by the city. At 10 m nearly three times as many lines through
#: buildings are taken for a road (ADR 0124).
BESIDE_M = 8.0

#: Ways whose ends are this near meet. They share a point on the map; this is for rounding.
_MEET_M = 0.5


def runs_along(line: Any, ways: Any, tree: Any, within_m: float) -> list[tuple[float, float]]:
    """From where to where on `line` each joined piece of the ways within `within_m` goes with it.

    All of it in metres of one projection; `tree` is over `ways`.
    """
    band = around(line, within_m)
    near = ways[tree.query(band, predicate="intersects")]
    parts = shapely.get_parts(shapely.intersection(near, band))
    parts = parts[shapely.length(parts) > 0]
    if not len(parts):
        return []
    piece = _joined(parts)
    corners, of = shapely.get_coordinates(parts, return_index=True)
    at = shapely.line_locate_point(line, shapely.points(corners))
    spans = [at[piece[of] == each] for each in range(piece.max() + 1)]
    return [(float(span.min()), float(span.max())) for span in spans]


def _joined(parts: Any) -> Any:
    """Which joined piece each of `parts` belongs to."""
    label = np.arange(len(parts))
    one, other = shapely.STRtree(parts).query(parts, predicate="dwithin", distance=_MEET_M)
    while True:
        low = label.copy()
        np.minimum.at(low, one, label[other])
        if (low == label).all():
            return np.unique(label, return_inverse=True)[1]
        label = low


def follow_a_way(route: Route, ends: Sequence[int], ways: GeoDataFrame) -> list[bool]:
    """Whether the straight step to each of these points runs along one way, or ways that meet."""
    here, lines, tree = _projected(route, ways)
    if tree is None:
        return [False] * len(ends)
    out = []
    for end in ends:
        step = shapely.linestrings(here[end - 1 : end + 1])
        last = float(step.length) - BESIDE_M
        spans = runs_along(step, lines, tree, BESIDE_M)
        out.append(any(start <= BESIDE_M and stop >= last for start, stop in spans))
    return out


def _piece(here: Any, at: Any, start: float, stop: float) -> Any:
    """The line from metre to metre, `at` being the metres of its points."""
    first, last = np.searchsorted(at, start, "right"), np.searchsorted(at, stop, "left")
    ends = [[np.interp(m, at, here[:, axis]) for axis in (0, 1)] for m in (start, stop)]
    return shapely.linestrings(np.vstack([ends[0], here[first:last], ends[1]]))


def _projected(route: Route, ways: GeoDataFrame) -> tuple[Any, Any, Any]:
    """The route's points and the ways in metres, and an index over the ways."""
    from longrun.core.geo.projections import local_crs, transformer_to

    crs = local_crs(route)
    to = transformer_to(crs).transform
    here = np.column_stack(to([p.lon for p in route.points], [p.lat for p in route.points]))
    if ways is None or len(ways) == 0:
        return here, None, None
    lines = shapely.transform(ways.geometry.to_numpy(), to, interleaved=False)
    return here, lines, shapely.STRtree(lines)


#: A track that a watch wrote down is this far from its street and no further, but for a moment.
_TRACK_WITHIN_M = 15.0

#: Less of a way than this along the line is one it crosses, not one it runs along.
_ALONG_M = 60.0

#: A line is looked at in pieces of this length, each from this far after the last, so that one
#: that comes back along its own street is never two places at once.
_PIECE_M = 150.0
_STEP_M = 50.0


def off_the_ways(route: Route, ways: GeoDataFrame) -> list[tuple[float, float]]:
    """The stretches of a line that no way runs along: from metre to metre.

    A line in three points and one in three thousand are read alike: it is the line that is held
    against the ways and not its points.
    """
    here, lines, tree = _projected(route, ways)
    at = np.r_[0.0, np.cumsum(np.hypot(*np.diff(here, axis=0).T))]
    long_m = float(at[-1])
    along: list[tuple[float, float]] = []
    if tree is not None:
        for start in np.arange(0.0, max(long_m - _PIECE_M, 0.0) + _STEP_M, _STEP_M):
            stop = min(start + _PIECE_M, long_m)
            if stop - start < BESIDE_M:
                continue
            least = min(_ALONG_M, 0.9 * (stop - start))
            found = runs_along(_piece(here, at, start, stop), lines, tree, _TRACK_WITHIN_M)
            along += [(start + a, start + b) for a, b in found if b - a >= least]
    out, reached = [], 0.0
    for begins, ends in [*sorted(along), (long_m, long_m)]:
        if begins - reached > 1.0:
            out.append((reached, begins))
        reached = max(reached, ends)
    # The route's own metres, which the plan's kilometres are.
    cum = [p.cum_dist_m for p in route.points]
    return [
        (float(np.interp(begins, at, cum)), float(np.interp(ends, at, cum))) for begins, ends in out
    ]


__all__ = ["BESIDE_M", "follow_a_way", "off_the_ways", "runs_along"]
