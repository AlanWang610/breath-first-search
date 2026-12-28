"""What to say of a line that goes through buildings where no way does (ADR 0124).

Check 2 asks whether each point is near some way, and check 3 whether two points are far apart. A
line with a point every 25 m straight through the blocks of a town passes both, and one that hops
90 m from street to street does too. No check looks at the line between its points.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

import shapely

from longrun.core.data.file_store import LayerNotFound
from longrun.core.geo.followed import off_the_ways
from longrun.core.geo.projections import local_crs, transformer_to
from longrun.core.geo.segments import corridor
from longrun.core.models.geometry import RoutePoint
from longrun.core.plan.jumps import at_metres
from longrun.core.verify.checks import gap_indices

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.base import LayerStore
    from longrun.core.models.geometry import Route

#: Less of a stretch than this inside buildings is a corner cut, or a map that is a little off.
INSIDE_M = 15.0

_NOT_LOOKED_AT = (
    "Whether this line goes through buildings was not looked at everywhere: there is no map of the "
    "{} here. No check looks at the line between its points."
)

#: Places named before the rest are counted.
_PLACES = 6


def through_buildings(route: Route, layers: LayerStore | None) -> list[str]:
    """One sentence where the line goes through buildings and no way runs along it, or nothing.

    Nothing of a line a router drew, which is on ways all along. A gap that check 3 fails on is
    said there, and the line to either side of it is looked at like any other. Where there is no map
    of the ways or the buildings to look at, that is said: silence would read as "through none".
    """
    if layers is None or all(point.way_id is not None for point in route.points):
        return []
    try:
        off = off_the_ways(route, layers.ways_in_corridor(corridor(route)))
    except (LayerNotFound, FileNotFoundError):
        return [_NOT_LOOKED_AT.format("ways")]
    points = route.points
    gaps = [(points[i - 1].cum_dist_m, points[i].cum_dist_m) for i in gap_indices(route)]
    to = transformer_to(local_crs(route)).transform
    found: list[tuple[float, float]] = []
    for begins, ends in _without(off, gaps):
        if ends - begins <= INSIDE_M:
            continue
        part = route.model_copy(update={"points": _part(route, begins, ends)})
        line = shapely.linestrings([(p.lon, p.lat) for p in part.points])
        try:
            footprints = layers.polygons_intersecting(corridor(part), "buildings")
        except (LayerNotFound, FileNotFoundError):
            return [*_said(found), _NOT_LOOKED_AT.format("buildings")]
        shapes = footprints.geometry.to_numpy()
        shapes = shapely.make_valid(shapes[shapely.intersects(shapes, line)])
        if not len(shapes):
            continue
        inside = shapely.intersection(shapely.union_all(shapes), line)
        metres = float(shapely.length(shapely.transform(inside, to, interleaved=False)))
        if metres > INSIDE_M:
            found.append((begins, metres))
    return _said(found)


def _without(
    stretches: Sequence[tuple[float, float]], gaps: Sequence[tuple[float, float]]
) -> list[tuple[float, float]]:
    """What is left of each stretch once the gaps are cut out of it."""
    left = []
    for begins, ends in stretches:
        for start, end in gaps:
            if start < ends and end > begins:
                left.append((begins, start))
                begins = max(begins, end)
        left.append((begins, ends))
    return left


def _said(found: Sequence[tuple[float, float]]) -> list[str]:
    if not found:
        return []
    places = list(dict.fromkeys(f"{begins / 1000:.1f}" for begins, _ in found))
    more = f" and {len(places) - _PLACES} more" if len(places) > _PLACES else ""
    return [
        f"This line goes through buildings for {sum(m for _, m in found):.0f} m where the map has "
        f"no way along it, at km {', '.join(places[:_PLACES])}{more}. The checks look at its "
        "points and not between them. If a watch recorded it, the watch may have been off there. "
        "If not, replace it there with a line along the streets."
    ]


def _part(route: Route, begins: float, ends: float) -> list[RoutePoint]:
    """The line between two of its metres, both ends included."""

    def at(metres: float) -> RoutePoint:
        place = at_metres(route, metres)
        return RoutePoint(lat=place.lat, lon=place.lon, cum_dist_m=metres)

    return [at(begins), *(p for p in route.points if begins < p.cum_dist_m < ends), at(ends)]


__all__ = ["INSIDE_M", "through_buildings"]
