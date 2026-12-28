"""Closing a street to running along it, and to nothing else (scope 6.4).

"Avoid El Camino" asks not to run on it. It does not ask never to cross it, and a closed
strip says both: GraphHopper drops every edge that touches a closed area, so a 2.1 km run
from Palo Alto station to Stanford went 10.9 km round the end of the street.

That rule is also the way out. An edge runs from one junction to the next, so touching it
anywhere closes all of it, and the area need not cover the street - only touch each stretch
that runs *along* it. So the street and whatever lies within `pad_m` of it is cut at its
junctions, as the router's graph is, and each piece is one of four things:

* **along** - `RUN_M` or more of it is parallel to the street: the carriageways, and the
  sidewalks and paths beside them. The area touches it and it is closed.
* **a corner** - a shorter parallel piece beside a place where the street can be crossed: the
  few metres of sidewalk from a side street to its crosswalk. Open at `CORNER_COST` times
  its length, so a crossing can be reached and a chain of them is no way down the street.
  Away from a crossing it is one more piece of a sidewalk cut up by driveways, and closed.
* **partly along** - less than half of it is parallel: a trail that comes in from the river,
  follows the street for forty metres and leaves again. An edge has one price from end to end,
  so it gets the one that makes the metres beside the street cost `CORNER_COST` times their
  length and the rest nothing. Closed or `CORNER_COST` times dear, 3.3 km of path was lost for
  41 m of it, and 589 m for 8.
* **across** - everything else: side streets, crosswalks, driveways, bridges and underpasses.
  The area keeps clear of it.

A bridge needs no rule of its own. It shares no junction with the street, so the street under
it is one long piece, and is touched somewhere the bridge is not.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NamedTuple

import numpy as np
import shapely

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Sequence

    from numpy.typing import NDArray

#: Metres along the street in one go that make a stretch of it, rather than a way over it.
RUN_M = 30.0

#: How nearly parallel "along" is.
PARALLEL_DEG = 25.0

#: How many times its own length a corner costs.
CORNER_COST = 20

#: How far from a place the street can be crossed a corner may be: a wide street's half width
#: and the reach of its crosswalks.
CORNER_REACH_M = 40.0

#: The least share of a piece that is told apart, as a power of a half: one part in 64.
_LEAST_SHARE = 6

#: A dot's radius: more than the metre or so by which a graph's own geometry is simplified.
#: Smaller where an open way is close, down to where rounding would decide what it touches.
_DOT_M = 3.0
_ROOM_M = 6.0
_TIGHT_M = 0.5

#: Ways are looked at in pieces this long.
_STEP_M = 5.0

#: Not ways anybody runs on: a junction with one is no junction in the router's graph.
NOT_WALKED = frozenset(
    "motorway motorway_link construction proposed planned abandoned razed platform corridor "
    "elevator raceway bus_guideway".split()
)


class Block(NamedTuple):
    """Areas in the caller's metres, any of which may be empty."""

    closed: Any
    corners: Any
    #: How many times its length each area's pieces cost, for those only partly along.
    partly: dict[float, Any]


class _Pieces(NamedTuple):
    """Ways cut at their junctions. `lines[i]` runs between two of the graph's nodes."""

    lines: NDArray[Any]
    is_street: NDArray[np.bool_]


class _Steps(NamedTuple):
    """Every piece again, in `_STEP_M` lengths, each against the street nearest to it."""

    lines: NDArray[Any]
    owner: NDArray[np.intp]
    beside: NDArray[np.bool_]
    parallel: NDArray[np.bool_]


def block(street: Sequence[Any], ways: Sequence[Any], *, pad_m: float) -> Block:
    """What to lay on the map so that `street` can be crossed and not run along.

    `street` is its own lines and `ways` every other way anybody can walk, all in metres. A
    way that shares a vertex with another meets it there, which is what OSM means by it.
    """
    own = np.array([line for line in street if line.length > 0], dtype=object)
    near = shapely.STRtree(own)
    others = np.array([w for w in ways if w.geom_type == "LineString"], dtype=object)
    if len(others):
        found = near.query(others, predicate="dwithin", distance=pad_m)[0]
        others = others[np.unique(found)]
    pieces = _cut(own, others)
    steps = steps_beside(pieces.lines, own, pad_m)

    along_m = np.bincount(
        steps.owner,
        weights=shapely.length(steps.lines) * steps.parallel,
        minlength=len(pieces.lines),
    )
    # The step a corner turns in is parallel by accident, and a crosswalk is not a corner.
    across = along_m <= _STEP_M
    short = ~across & (along_m < RUN_M)
    partly = ~across & (along_m < shapely.length(pieces.lines) / 2)
    crossing = _by_a_crossing(pieces, across, own)
    # A trail that passes and has ten metres beside the street is not a piece of its sidewalk.
    across |= short & partly & ~crossing
    partly &= ~across
    corner = short & crossing & ~partly
    along = ~across & ~corner & ~partly

    closed = _dots(steps, along, ~along)
    share = along_m / np.maximum(shapely.length(pieces.lines), _STEP_M)
    # To the nearest halving, so there are a few areas and not one for every piece.
    halvings = np.round(-np.log2(np.maximum(share, 2.0**-_LEAST_SHARE))).astype(int)
    dear: dict[float, Any] = {}
    for level in np.unique(halvings[partly]).tolist():
        these = partly & (halvings == level)
        area = _dots(steps, these, ~these & ~along).difference(closed)
        if not area.is_empty:
            dear[1 + (CORNER_COST - 1) * 0.5**level] = area
    return Block(closed, _dots(steps, corner, across | partly).difference(closed), dear)


def _dots(steps: _Steps, chosen: NDArray[np.bool_], clear_of: NDArray[np.bool_]) -> Any:
    """One dot on every chosen piece, where it is furthest from the pieces to keep clear of.

    One is enough, because an edge is closed by being touched, and a dot apiece is a tenth
    of the request that a strip along the street would be.
    """
    mine = np.flatnonzero(steps.parallel & chosen[steps.owner])
    if not len(mine):
        return shapely.MultiPolygon()
    at = shapely.centroid(steps.lines[mine])
    room = np.full(len(mine), _ROOM_M)
    others = steps.lines[steps.beside & clear_of[steps.owner]]
    if len(others):
        (row, _), away = shapely.STRtree(others).query_nearest(
            at, max_distance=_ROOM_M, return_distance=True, all_matches=False
        )
        # Beside a straight way every step has the same room but for its last bits, and those are
        # the machine's: one closed the street in another place on Windows than on Linux.
        room[row] = np.round(away, 3)
    # The roomiest first, then the nearest its piece's middle, where it is on nothing else's.
    owner = steps.owner[mine]
    first = np.r_[True, owner[1:] != owner[:-1]]
    began = np.flatnonzero(first)[np.cumsum(first) - 1]
    count = np.bincount(owner)[owner]
    off_middle = np.abs(np.arange(len(mine)) - began - (count - 1) / 2)
    order = np.lexsort((off_middle, -room, owner))
    best = order[np.r_[True, owner[order][1:] != owner[order][:-1]]]
    best = best[room[best] >= _TIGHT_M]
    radius = np.minimum(_DOT_M, room[best] * 0.6)
    return shapely.union_all(shapely.buffer(at[best], radius, quad_segs=1))


def _cut(own: NDArray[Any], others: NDArray[Any]) -> _Pieces:
    """Every way, cut where it meets another."""
    ways = np.concatenate([own, others])
    at, owner = shapely.get_coordinates(ways, return_index=True)
    # Millimetres: two ways that meet carry the same node, so they project to the same point.
    keys = np.round(at * 1000).astype(np.int64)
    _, node, uses = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
    shared = uses[node.reshape(-1)] > 1

    lines, is_street = [], []
    starts = np.flatnonzero(np.r_[True, owner[1:] != owner[:-1]])
    for first, last in zip(starts, np.r_[starts[1:], len(owner)], strict=True):
        inner = np.flatnonzero(shared[first + 1 : last - 1]) + first + 1
        ends = np.r_[first, inner, last - 1]
        for a, b in zip(ends[:-1], ends[1:], strict=True):
            if b > a:
                lines.append(shapely.linestrings(at[a : b + 1]))
                is_street.append(owner[first] < len(own))
    return _Pieces(np.array(lines, dtype=object), np.array(is_street, dtype=bool))


def steps_beside(lines: NDArray[Any], street: NDArray[Any], within_m: float) -> _Steps:
    """`lines` in short steps: which are within reach of `street`, and which run with it."""
    at, owner = shapely.get_coordinates(shapely.segmentize(lines, _STEP_M), return_index=True)
    inside = owner[1:] == owner[:-1]
    a, b, mine = at[:-1][inside], at[1:][inside], owner[1:][inside]
    steps = shapely.linestrings(np.stack([a, b], axis=1))

    street_at, street_owner = shapely.get_coordinates(street, return_index=True)
    joined = street_owner[1:] == street_owner[:-1]
    c, d = street_at[:-1][joined], street_at[1:][joined]
    moved = np.any(c != d, axis=1)
    c, d = c[moved], d[moved]
    tree = shapely.STRtree(shapely.linestrings(np.stack([c, d], axis=1)))
    # The middle of a step has one nearest street segment, or two that share a corner.
    (row, segment), _ = tree.query_nearest(
        shapely.points((a + b) / 2), max_distance=within_m, return_distance=True, all_matches=False
    )
    beside = np.zeros(len(steps), dtype=bool)
    parallel = np.zeros(len(steps), dtype=bool)
    beside[row] = True
    run, way = (b - a)[row], (d - c)[segment]
    size = np.hypot(*run.T) * np.hypot(*way.T)
    cosine = np.abs((run * way).sum(axis=1)) / np.where(size > 0, size, 1.0)
    # On past the end of the street is another street's business, not beside this one.
    length = np.hypot(*way.T)
    ahead = (((a + b) / 2)[row] - c[segment]) * way
    ahead = ahead.sum(axis=1) / length
    within = (ahead > -_STEP_M) & (ahead < length + _STEP_M)
    parallel[row] = within & (cosine >= np.cos(np.radians(PARALLEL_DEG)))
    return _Steps(steps, mine, beside, parallel)


def _by_a_crossing(
    pieces: _Pieces, across: NDArray[np.bool_], street: NDArray[Any]
) -> NDArray[np.bool_]:
    """Which pieces are near a node of the street with a way across on either side of it.

    A driveway meets the street too, from one side, and nobody crosses there.
    """
    lines = pieces.lines
    out: NDArray[np.bool_] = np.zeros(len(lines), dtype=bool)
    ways = np.flatnonzero(across & ~pieces.is_street)
    if not len(ways):
        return out
    tree = shapely.STRtree(street)
    places: dict[tuple[int, int], set[bool]] = {}
    where: dict[tuple[int, int], Any] = {}
    for index in ways:
        line = lines[index]
        for end, inward in ((0.0, 3.0), (line.length, line.length - 3.0)):
            node = line.interpolate(end)
            for on in tree.query(node, predicate="dwithin", distance=0.01):
                own = street[on]
                s = own.project(node)
                p = own.interpolate(max(s - 2.0, 0.0))
                q = own.interpolate(min(s + 2.0, own.length))
                away = line.interpolate(min(max(inward, 0.0), line.length))
                turn = (q.x - p.x) * (away.y - node.y) - (q.y - p.y) * (away.x - node.x)
                # Which way the street's own line was drawn must not change the side.
                if (q.x, q.y) < (p.x, p.y):
                    turn = -turn
                key = (round(node.x * 1000), round(node.y * 1000))
                places.setdefault(key, set()).add(turn > 0)
                where[key] = node
    crossings = [where[key] for key, sides in places.items() if len(sides) == 2]
    if crossings:
        near = shapely.STRtree(lines).query(
            np.array(crossings, dtype=object), predicate="dwithin", distance=CORNER_REACH_M
        )[1]
        out[np.unique(near)] = True
    return out


__all__ = ["CORNER_COST", "NOT_WALKED", "RUN_M", "Block", "block", "steps_beside"]
