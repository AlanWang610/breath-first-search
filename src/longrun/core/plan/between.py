"""What to say of a line that goes through buildings or into the water where no way does.

Check 2 asks whether each point is near some way, and check 3 whether two points are far apart. A
line with a point every 25 m straight through the blocks of a town passes both, and one that hops
90 m from street to street does too. No check looks at the line between its points (ADR 0124).

A line over a bay does fail check 2, which says "not on the walking network" and no more. A person
who was shown one had to find out from a photograph that it was in the water (ADR 0157).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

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

#: Less of a stretch than this inside buildings, or over water, is a corner cut, or a map that is a
#: little off.
INSIDE_M = 15.0

_NOT_LOOKED_AT = (
    "Whether this line goes {} was not looked at everywhere: there is no map of the {} here. No "
    "check looks at the line between its points."
)

_MAPS = {"buildings": "buildings", "water_areas": "water"}

#: Places named before the rest are counted.
_PLACES = 6

#: Water this near to the last is the same place: a line beside a pier goes in and out of it.
_ONE_PLACE_M = 100.0

_THROUGH_BUILDINGS = (
    "This line goes through buildings for {} m where the map has no way along it, at km {}. The "
    "checks look at its points and not between them. If a watch recorded it, the watch may have "
    "been off there. If not, replace it there with a line along the streets."
)
#: Not "open water", which a sheet says of a fountain that is not shut.
_IN_WATER = (
    "This line is in the water for {} m where the map has no way over it, at km {}. If a watch "
    "recorded it, the watch may have been off there{}. If not, replace it there with a line on "
    "land."
)

#: From where to where on the route, in metres, and how many of them are inside something.
_Place = tuple[float, float, float]


def between_points(route: Route, layers: LayerStore | None) -> list[str]:
    """Where the line goes through buildings, and where it is in the water, with no way along it.

    A sentence for each, or nothing. Nothing of a line a router drew, which is on ways all along. A
    gap that check 3 fails on is said there, and the line to either side of it is looked at like any
    other. Where there is no map to look at, that is said: silence would read as "through none".
    """
    if layers is None or all(point.way_id is not None for point in route.points):
        return []
    try:
        off = off_the_ways(route, layers.ways_in_corridor(corridor(route)))
    except (LayerNotFound, FileNotFoundError):
        return [_NOT_LOOKED_AT.format("through buildings or into the water", "ways")]
    points = route.points
    gaps = [(points[i - 1].cum_dist_m, points[i].cum_dist_m) for i in gap_indices(route)]
    to = transformer_to(local_crs(route)).transform
    indoors: list[_Place] = []
    afloat: list[_Place] = []
    kinds: set[str] = set()
    unseen: dict[str, str] = {}

    def under(part: Route, layer: str, what: str) -> Any:
        """The areas of a layer this part goes through, as one, or None with no map of them."""
        if layer in unseen:
            return None
        try:
            areas = layers.polygons_intersecting(corridor(part), layer)
        except (LayerNotFound, FileNotFoundError):
            unseen[layer] = what
            return None
        line = shapely.linestrings([(p.lon, p.lat) for p in part.points])
        areas = areas[shapely.intersects(areas.geometry.to_numpy(), line)]
        if "kind" in areas.columns:
            kinds.update(areas["kind"])
        return shapely.union_all(shapely.make_valid(areas.geometry.to_numpy()))

    for begins, ends in _without(off, gaps):
        if ends - begins <= INSIDE_M:
            continue
        part = route.model_copy(update={"points": _part(route, begins, ends)})
        houses = under(part, "buildings", "through buildings")
        water = under(part, "water_areas", "into the water")
        if houses is not None:
            metres = sum(length for *_, length in _inside(part, houses, to))
            if metres > INSIDE_M:
                indoors.append((begins, begins, metres))
            if water is not None:
                water = shapely.difference(water, houses)  # a building on piles is a building
        if water is not None:
            places = _inside(part, water, to)
            if sum(length for *_, length in places) > INSIDE_M:
                afloat += places
    tide = ", or the tide was out" if "sea" in kinds else ""
    return [
        *_said(indoors, _THROUGH_BUILDINGS),
        *_said(afloat, _IN_WATER, tide),
        *(_NOT_LOOKED_AT.format(what, _MAPS[layer]) for layer, what in unseen.items()),
    ]


def _inside(part: Route, area: Any, to: Any) -> list[_Place]:
    """Each place where this part is inside `area`.

    A step at a time, so that ground a line comes back over counts twice, as the runner would.
    """
    here = [(p.lon, p.lat) for p in part.points]
    steps = shapely.linestrings(list(zip(here[:-1], here[1:], strict=True)))
    found: list[_Place] = []
    for which in shapely.STRtree(steps).query(area, predicate="intersects"):
        start_m, stop_m = part.points[which].cum_dist_m, part.points[which + 1].cum_dist_m
        step = shapely.transform(steps[which], to, interleaved=False)
        if step.length == 0:
            continue
        cut = shapely.transform(shapely.intersection(steps[which], area), to, interleaved=False)
        ends = shapely.points(shapely.get_coordinates(cut))
        along = shapely.line_locate_point(step, ends) / step.length * (stop_m - start_m)
        if cut.length > 0:
            found.append((start_m + along.min(), start_m + along.max(), float(cut.length)))
    joined: list[_Place] = []
    for start, stop, length in sorted(found):
        if joined and start - joined[-1][1] < _ONE_PLACE_M:
            first, last, so_far = joined.pop()
            start, stop, length = first, max(last, stop), so_far + length
        joined.append((start, stop, length))
    return joined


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


def _said(found: Sequence[_Place], sentence: str, *more: str) -> list[str]:
    if not found:
        return []
    ends = [(f"{start / 1000:.1f}", f"{stop / 1000:.1f}") for start, stop, _ in found]
    places = list(dict.fromkeys(a if a == b else f"{a} to {b}" for a, b in ends))
    rest = f" and {len(places) - _PLACES} more" if len(places) > _PLACES else ""
    metres = f"{sum(length for *_, length in found):.0f}"
    return [sentence.format(metres, ", ".join(places[:_PLACES]) + rest, *more)]


def _part(route: Route, begins: float, ends: float) -> list[RoutePoint]:
    """The line between two of its metres, both ends included."""

    def at(metres: float) -> RoutePoint:
        place = at_metres(route, metres)
        return RoutePoint(lat=place.lat, lon=place.lon, cum_dist_m=metres)

    return [at(begins), *(p for p in route.points if begins < p.cum_dist_m < ends), at(ends)]


__all__ = ["INSIDE_M", "between_points"]
