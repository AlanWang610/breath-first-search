"""All the ground near a line, and never less.

`line.buffer(r)` can leave out ground, and does not say so. GEOS thins a line by a hundredth of the
distance before it buffers it, and from one that comes back over itself that can take whole
stretches: 95 of the 745 points of an out-and-back through Kansas City were outside their own
strip, so no scorer read what is there (ADR 0126). So a line is buffered in short pieces, what GEOS
answers is proved, and a piece that fails is taken step by step: a step has nothing to thin.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import shapely

#: How many steps of a line are buffered at once. Joining these is quicker than one buffer of a
#: long line that crosses itself (23 ms against 88 for 100 km there and back), and than single
#: steps (250 ms).
_STEPS = 30

#: A shape of no more points than this is buffered in one first: it is as quick, and where that is
#: whole it is what it always was, to the last digit a router's recorded answer is kept by.
_SHORT = 200

#: What GEOS thins a line by, as a share of the distance, and a tenth of that for rounding.
_THINNED = 0.011


def around(shape: Any, within: float, quad_segs: int = 16, least: float | None = None) -> Any:
    """`shape.buffer(within)`, and never without ground that is within `least` of the shape.

    In the plane the shape is in. `least` is what a sound buffer is good for unless it is said:
    its arcs are drawn inside the circle, and the line is thinned. Where even single steps do not
    join into that, it is the box round it all: too much ground, and with everything in it.
    """
    if shape.is_empty or shape.geom_type == "Point" or shapely.get_num_points(shape) == 2:
        return shapely.buffer(shape, within, quad_segs=quad_segs)
    arcs = math.cos(math.pi / (4 * quad_segs))
    least = within * (arcs - _THINNED) if least is None else least
    if shapely.get_num_coordinates(shape) <= _SHORT:
        ground = shapely.buffer(shape, within, quad_segs=quad_segs)
        if is_whole(ground, shape, least):
            return ground
    pieces, steps = _pieces(shape)
    parts = []
    left = np.arange(len(pieces))
    # As it is, then with what the thinning takes added, then by its steps.
    for reach in (within, within * (1 + _THINNED)):
        grounds = shapely.buffer(pieces[left], reach, quad_segs=quad_segs)
        whole = is_whole(grounds, pieces[left], least)
        parts += [*grounds[whole]]
        left = left[~whole]
    parts += [shapely.buffer(step, within, quad_segs=quad_segs) for i in left for step in steps[i]]
    ground = shapely.union_all(parts)
    if is_whole(ground, shape, least):
        return ground
    min_x, min_y, max_x, max_y = shape.bounds
    return shapely.box(min_x - within, min_y - within, max_x + within, max_y + within)


def is_whole(ground: Any, shape: Any, least: float) -> Any:
    """Whether everything within `least` of a shape is in `ground`, for one or for arrays of them.

    It is when the shape is, and the edge of the ground is nowhere nearer than that: to leave the
    ground one has to cross its edge.
    """
    shapely.prepare(ground)
    shapely.prepare(shape)
    near = shapely.dwithin(shape, shapely.boundary(ground), least)
    return shapely.covers(ground, shape) & ~near


def _pieces(shape: Any) -> tuple[Any, list[Any]]:
    """A shape as short lines and whatever is no line, and the single steps of each."""
    pieces: list[Any] = []
    steps: list[Any] = []
    todo = [shape]
    while todo:
        part = todo.pop()
        if part.is_empty:
            continue
        if hasattr(part, "geoms"):
            todo.extend(part.geoms)
        elif part.geom_type == "Point":
            pieces.append(part)
            steps.append([part])
        elif part.geom_type == "Polygon":
            pieces.append(part)
            # Its inside, and the ground round its edge.
            rings = [part.exterior, *part.interiors]
            steps.append([part, *(step for ring in rings for step in _of(ring))])
        else:
            at = shapely.get_coordinates(part)
            for i in range(0, len(at) - 1, _STEPS):
                run = shapely.linestrings(at[i : i + _STEPS + 1])
                pieces.append(run)
                steps.append(_of(run))
    return np.array(pieces, dtype=object), steps


def _of(line: Any) -> Any:
    at = shapely.get_coordinates(line)
    return shapely.linestrings(np.stack([at[:-1], at[1:]], axis=1))


__all__ = ["around", "is_whole"]
