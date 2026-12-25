"""Cutting out dead ends nobody asked to run (scope 3.1, 8.1 step 6; ADR 0090).

A shortest line never goes up a street and straight back. Two things here make a router draw
one that does. A loop is drawn through shaping points, and the street nearest to one can be a
cul-de-sac or the far bank's only road; and GraphHopper's alternatives go by way of some other
junction, which can be at the end of anything. An 80 km line ran 1.2 km out along a service road
and back for the second reason, and a 100 km loop did it three times, 2.1 to 3.9 km each way,
for the first.

The line is cut at the mouth of the dead end and joined there. Every metre left is still the
router's. A place the runner asked to pass is never cut off.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from longrun.core.geo.gpx import haversine_m, joined
from longrun.core.models.geometry import LatLon, Route

#: A dead end this long each way is worth cutting. A shorter one is a corner, or a crossing.
SPUR_M = 60.0
#: Out and back are the same street this close together: its two sidewalks are.
SAME_STREET_M = 15.0
#: How often a line is looked at, and how far either side of a place it must have turned round.
EVERY_M = 5.0
TURN_M = 20.0
#: What cutting may add to how far the line stays from a place the runner asked for.
MISS_M = 20.0
#: Dead ends off dead ends come out one at a time.
MOST = 40


def without_spurs(line: Route, keep: Sequence[LatLon] = ()) -> Route:
    """`line` with its dead ends cut out, or `line` itself when it has none.

    A spur that reaches one of `keep` stays: somebody wants to go there.
    """
    kept: set[tuple[float, float]] = set()
    for _ in range(MOST):
        shorter = _cut_one(line, keep, kept)
        if shorter is None:
            break
        line = shorter
    return line


def _cut_one(line: Route, keep: Sequence[LatLon], kept: set[tuple[float, float]]) -> Route | None:
    """`line` without its first dead end. `kept` remembers the tips that are to stay."""
    from longrun.core.plan.edits import _at, _run_along

    for tip_m in _turns(line):
        here = _at(line.points, tip_m)
        name = (round(here.lat, 4), round(here.lon, 4))
        if name in kept:
            continue
        ahead = [here, *(p for p in line.points if p.cum_dist_m > tip_m)]
        behind = [here, *(p for p in reversed(line.points) if p.cum_dist_m < tip_m)]
        back_m, out_m = _run_along(ahead, behind, SAME_STREET_M)
        if min(out_m, back_m) < SPUR_M:
            continue
        from_m, to_m = max(tip_m - out_m, 0.0), min(tip_m + back_m, line.length_m)
        points = joined(
            [
                *(p for p in line.points if p.cum_dist_m < from_m),
                _at(line.points, from_m),
                *(p for p in line.points if p.cum_dist_m > to_m),
            ]
        )
        if len(points) < 2:
            continue
        cut = line.model_copy(update={"points": points})
        if any(_off_m(cut, p) > _off_m(line, p) + MISS_M for p in keep):
            kept.add(name)
            continue
        return cut
    return None


def _turns(line: Route) -> list[float]:
    """Where the line turns back on itself, in metres along it."""
    first = line.points[0]
    scale = 111_195.0 * math.cos(math.radians(first.lat))
    cum = np.array([p.cum_dist_m for p in line.points])
    at = np.arange(0.0, cum[-1], EVERY_M)
    x = np.interp(at, cum, [(p.lon - first.lon) * scale for p in line.points])
    y = np.interp(at, cum, [(p.lat - first.lat) * 111_195.0 for p in line.points])
    k = int(TURN_M / EVERY_M)
    if len(at) <= 2 * k:
        return []
    apart = np.hypot(x[2 * k :] - x[: -2 * k], y[2 * k :] - y[: -2 * k])
    near = np.flatnonzero(apart < SAME_STREET_M)
    # One turn is near itself for several looks in a row: the tightest of them is the tip.
    runs = np.split(near, np.flatnonzero(np.diff(near) > 1) + 1) if len(near) else []
    return [float(at[run[np.argmin(apart[run])] + k]) for run in runs]


def _off_m(line: Route, point: LatLon) -> float:
    return min(haversine_m(point.lat, point.lon, p.lat, p.lon) for p in line.points)


__all__ = ["SPUR_M", "without_spurs"]
