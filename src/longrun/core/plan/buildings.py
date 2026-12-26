"""What to say of a line that goes through buildings where no way does (ADR 0124).

Check 2 asks whether each point is near some way, and check 3 whether two points are far apart. A
line with a point every 25 m straight through the blocks of a town passes both, and one that hops
90 m from street to street does too. No check looks at the line between its points.
"""

from __future__ import annotations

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

#: Places named before the rest are counted.
_PLACES = 6


def through_buildings(route: Route, layers: LayerStore | None) -> list[str]:
    """One sentence where the line goes through buildings and no way runs along it, or nothing.

    Nothing of a line a router drew, which is on ways all along, and nothing where there is no map
    of the ways or of the buildings. A gap that check 3 fails on is said there.
    """
    if layers is None or all(point.way_id is not None for point in route.points):
        return []
    try:
        off = off_the_ways(route, layers.ways_in_corridor(corridor(route)))
    except (LayerNotFound, FileNotFoundError):
        return []
    points = route.points
    gaps = [(points[i - 1].cum_dist_m, points[i].cum_dist_m) for i in gap_indices(route)]
    off = [(a, b) for a, b in off if not any(start < b and end > a for start, end in gaps)]
    to = transformer_to(local_crs(route)).transform
    found = []
    for begins, ends in off:
        if ends - begins <= INSIDE_M:
            continue
        part = route.model_copy(update={"points": _part(route, begins, ends)})
        line = shapely.linestrings([(p.lon, p.lat) for p in part.points])
        try:
            footprints = layers.polygons_intersecting(corridor(part), "buildings")
        except (LayerNotFound, FileNotFoundError):
            return []
        shapes = footprints.geometry.to_numpy()
        shapes = shapely.make_valid(shapes[shapely.intersects(shapes, line)])
        if not len(shapes):
            continue
        inside = shapely.intersection(shapely.union_all(shapes), line)
        metres = float(shapely.length(shapely.transform(inside, to, interleaved=False)))
        if metres > INSIDE_M:
            found.append((begins, metres))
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
