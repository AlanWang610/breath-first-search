"""How many turns a line makes, for comparing it with another (scope 8.4, ADR 0136).

The cue sheet is the router's own list and is asked for once, about the line that is kept
(`core.plan.cues`). While lines are being compared there is none, and asking would cost up to 8 s
of a long plan for every way round. What a line that a router drew does have is its shape and the
OSM way under each point, so a turn here is where it goes onto another way and bends.
"""

from __future__ import annotations

import math
from itertools import pairwise
from typing import NamedTuple

import numpy as np

from longrun.core.models.geometry import Route
from longrun.core.models.routing import AMBIGUOUS_GAP_M

#: How far the line must bend where the way changes, and the metres either side it is read over:
#: at the corner itself, because over 20 m a jog across a street comes out straight.
TURN_DEG = 35.0
ARM_M = 3.0

#: Unread ground two lines may differ by and still be read alike.
_READ_ALIKE_M = 50.0


class Turns(NamedTuple):
    """The places a runner turns, and the metres no router drew, where nobody can say.

    A recording wanders a few metres about the street, and where it does so at a junction it reads
    as a turn: with 3 m of noise a line had up to 70% more of them than it makes.
    """

    places: int
    unread_m: float


def turns_of(route: Route) -> Turns:
    """The turns of a line. Two within `AMBIGUOUS_GAP_M` of each other are one place to look."""
    points = route.points
    unread_m = sum(b.cum_dist_m - a.cum_dist_m for a, b in pairwise(points) if a.way_id is None)
    at = np.array(
        [
            here.cum_dist_m
            for before, here in pairwise(points[:-1])
            if None not in (before.way_id, here.way_id) and before.way_id != here.way_id
        ]
    )
    if not len(at):
        return Turns(0, unread_m)
    along = np.array([p.cum_dist_m for p in points])
    north = np.array([p.lat for p in points])
    east = np.array([p.lon for p in points]) * math.cos(math.radians(points[0].lat))

    def heading(start: np.ndarray, end: np.ndarray) -> np.ndarray:
        x, y = (np.interp(end, along, c) - np.interp(start, along, c) for c in (east, north))
        return np.degrees(np.arctan2(x, y))

    bend = heading(at, at + ARM_M) - heading(at - ARM_M, at)
    places, last = 0, -math.inf
    for place in at[np.abs((bend + 180.0) % 360.0 - 180.0) >= TURN_DEG]:
        if place - last >= AMBIGUOUS_GAP_M:
            places, last = places + 1, place
    return Turns(places, unread_m)


def more_turns(way: Turns | None, line: Turns | None) -> int | None:
    """Turns `way` makes more than `line`, or `None` where they were not read on both alike."""
    if way is None or line is None or abs(way.unread_m - line.unread_m) > _READ_ALIKE_M:
        return None
    return way.places - line.places


__all__ = ["ARM_M", "TURN_DEG", "Turns", "more_turns", "turns_of"]
