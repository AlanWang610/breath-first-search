"""Assigning OSM ways to route points without a router (scope 6.1, 7.1).

Repair mode is the entry path scope 6.1 expects most experienced users to take, and it
never invokes a router — so `map_match` is not available and nothing has told us which
way each point lies on. Without that, every way-tag scorer (hostility, legality, surface)
has nothing to read and reports `unknown` for the whole route, which makes the common
entry mode the least useful one.

This is nearest-way snapping, and it is deliberately not called map matching. A real map
matcher is a hidden Markov model over the road graph that uses topology and travel
direction to resolve ambiguity. This picks the closest line within a tolerance, point by
point. It is adequate for reading tags off an urban corridor and it is *not* adequate for
building the accepted-road set in scope 6.2, which is why that waits for the router
(risk R4, retired: GraphHopper returns real `osm_way_id` values from `POST /match`).

Two safeguards keep it honest: a point further than `tolerance_m` from every way gets
`None` rather than the least-bad guess, and the whole result carries a match rate the
caller can report.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from longrun.core.geo.projections import local_crs, transformer_to
from longrun.core.models.geometry import Route

if TYPE_CHECKING:  # pragma: no cover
    from geopandas import GeoDataFrame

#: How far a route point may sit from a way and still be considered on it.
#:
#: Wide enough to cover a sidewalk mapped separately from its roadway centreline and
#: ordinary GPS drift; narrow enough not to snap across a divided highway's carriageways.
DEFAULT_TOLERANCE_M = 25.0

#: Two ways a stretch follows to within this of each other are followed equally well.
SAME_M = 0.25


class WayMatch(BaseModel):
    """Per-point way assignment plus how well it went."""

    way_ids: list[int | None] = Field(default_factory=list)
    distances_m: list[float] = Field(default_factory=list)
    tolerance_m: float = DEFAULT_TOLERANCE_M

    @property
    def matched(self) -> int:
        return sum(1 for w in self.way_ids if w is not None)

    @property
    def match_rate(self) -> float:
        return self.matched / len(self.way_ids) if self.way_ids else 0.0

    @property
    def is_usable(self) -> bool:
        """Whether enough of the route matched to be worth reporting tags from.

        Below this the tag-driven scorers are describing a minority of the route, and
        saying so is more useful than a mostly-empty measurement.
        """
        return self.match_rate >= 0.5


def assign_way_ids(
    route: Route,
    ways: GeoDataFrame,
    tolerance_m: float = DEFAULT_TOLERANCE_M,
    id_column: str = "way_id",
) -> WayMatch:
    """Snap each route point to the nearest way within `tolerance_m`.

    Distances are computed in the route's local metric CRS, never in degrees.

    A point is on the way that the stretch *leaving* it follows, as a router says it. The way
    nearest the point alone is no answer at a junction, where every way that meets there is
    equally near: read so, a third of a line drawn through Boston was on a street it only
    crossed, one of them private. Of two ways a stretch follows equally well it keeps the one
    the runner is already on, and failing that the lowest id, so that the answer does not
    depend on how much of the city was read around the route.
    """
    if ways is None or len(ways) == 0 or id_column not in ways.columns:
        return WayMatch(
            way_ids=[None] * len(route.points),
            distances_m=[float("inf")] * len(route.points),
            tolerance_m=tolerance_m,
        )

    import numpy as np
    import shapely
    from shapely.strtree import STRtree

    crs = local_crs(route)
    to_local = transformer_to(crs)

    projected = ways.to_crs(crs.to_epsg())
    identifiers = [_as_int(value) for value in projected[id_column]]
    lines = projected.geometry.to_numpy()
    tree = STRtree(lines)

    xs, ys = to_local.transform([p.lon for p in route.points], [p.lat for p in route.points])
    here = np.column_stack([xs, ys])
    distances = [float("inf")] * len(route.points)
    (at, _), away = tree.query_nearest(shapely.points(here), return_distance=True)
    for point, distance in zip(at.tolist(), away.tolist(), strict=True):
        distances[point] = distance

    # The last point has no stretch leaving it, and is on the way that reached it.
    ahead = np.vstack([here[1:], here[-1:]])
    at, near = tree.query(shapely.points(here), predicate="dwithin", distance=tolerance_m)
    off = np.mean(
        [
            shapely.distance(shapely.points(where[at]), lines[near])
            for where in (here, (here + ahead) / 2.0, ahead)
        ],
        axis=0,
    )
    followed: dict[int, list[tuple[float, int]]] = {}
    for point, way, metres in zip(at.tolist(), near.tolist(), off.tolist(), strict=True):
        found = identifiers[way]
        if found is not None:
            followed.setdefault(point, []).append((metres, found))

    way_ids: list[int | None] = [None] * len(route.points)
    for index, candidates in sorted(followed.items()):
        best = min(metres for metres, _ in candidates) + SAME_M
        equal = {found for metres, found in candidates if metres <= best}
        before = way_ids[index - 1] if index else None
        way_ids[index] = before if before in equal else min(equal)

    return WayMatch(way_ids=way_ids, distances_m=distances, tolerance_m=tolerance_m)


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
