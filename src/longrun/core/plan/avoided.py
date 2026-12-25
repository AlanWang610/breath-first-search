"""What avoiding a street by name did to the line, for the plan to say (scope 6.4, 9).

Two things a runner who said "avoid El Camino" cannot see on a map of the result. That the
line is on it after all for a stretch, because the only way there is along it; and that
staying off it is why the line is three kilometres longer than they expected.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.frames import frame_tags
from longrun.core.geo.projections import local_crs, transformer_to
from longrun.core.geo.segments import corridor
from longrun.core.routing.avoid import own_rows
from longrun.core.routing.street_block import RUN_M, steps_beside

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Sequence

    from longrun.core.data.base import LayerStore
    from longrun.core.models.geometry import Route

#: How far from the street's centreline its own sidewalk can be. A little more than what is
#: closed, so what the closing missed is still seen.
BESIDE_M = 25.0

#: Steps along the street less than this apart are one stretch of it: a curb ramp, the kink of
#: a driveway, the crosswalk of a side street that the line follows askew.
JOINED_M = 10.0

#: How the second statement starts, which is how a refresh knows the one it carries over.
COST_SAID = "Staying off "


def along_avoided(route: Route, names: Sequence[str], layers: LayerStore | None) -> list[str]:
    """One line for each avoided street the route still runs along, and nothing otherwise."""
    out = []
    for name, runs in _runs_by_name(route, names, layers):
        total = sum(length for _, length in runs)
        where = ", ".join(f"{at / 1000:.1f}" for at, _ in runs[:5])
        more = f" and {len(runs) - 5} more" if len(runs) > 5 else ""
        out.append(
            f"{total:.0f} m of this route run along {name}, which you asked to avoid, "
            f"from km {where}{more}."
        )
    return out


def metres_along(route: Route, names: Sequence[str], layers: LayerStore | None) -> float:
    """How much of the route runs along the streets it was to stay off."""
    return sum(m for _, runs in _runs_by_name(route, names, layers) for _, m in runs)


def _runs_by_name(
    route: Route, names: Sequence[str], layers: LayerStore | None
) -> list[tuple[str, list[tuple[float, float]]]]:
    if not names or layers is None or len(route.points) < 2:
        return []
    try:
        ways = layers.ways_in_corridor(corridor(route, buffer_m=2 * BESIDE_M))
    except (LayerNotFound, FileNotFoundError, KeyError):
        return []
    tags = frame_tags(ways, only=("name", "ref"))
    shapes = ways.geometry.to_numpy()
    out = []
    for name in names:
        rows, _ = own_rows(name, tags, shapes)
        if rows.any() and (runs := _runs(route, shapes[rows])):
            out.append((name, runs))
    return out


def _runs(route: Route, street: Any) -> list[tuple[float, float]]:
    """Where the line is on the street or beside it for `RUN_M` or more: (from metre, metres)."""
    to = transformer_to(local_crs(route)).transform
    line = shapely.linestrings(
        np.stack(to([p.lon for p in route.points], [p.lat for p in route.points]), axis=1)
    )
    steps = steps_beside(
        np.array([line], dtype=object), shapely.transform(street, to, interleaved=False), BESIDE_M
    )
    if not len(steps.lines):
        return []
    lengths = shapely.length(steps.lines)
    starts = np.r_[0.0, np.cumsum(lengths)[:-1]]
    # The route's own metres, which the plan's kilometres are.
    starts = starts * route.length_m / max(float(lengths.sum()), 1.0)
    edges = np.flatnonzero(np.diff(np.r_[False, steps.parallel, False].astype(np.int8)))
    runs: list[tuple[float, float]] = []
    ended = -math.inf
    for a, b in zip(edges[::2], edges[1::2], strict=True):
        length = float(lengths[a:b].sum())
        if starts[a] - ended <= JOINED_M:
            at, before = runs.pop()
            runs.append((at, before + float(starts[a] - ended) + length))
        else:
            runs.append((float(starts[a]), length))
        ended = float(starts[a]) + length
    return [(at, length) for at, length in runs if length >= RUN_M]


def cost_of_avoiding(
    names: Sequence[str], with_m: float, without_m: float, tolerance_pct: float
) -> str | None:
    """What staying off cost, when it is more than the runner said a detour may be.

    Both are the router's first line, not the route: the rounds move the route for other
    reasons, and the difference would then be theirs too.
    """
    if without_m <= 0 or with_m <= without_m * (1 + tolerance_pct / 100.0):
        return None
    return (
        f"{COST_SAID}{' and '.join(names)} makes the router's line {with_m / 1000:.1f} km "
        f"instead of {without_m / 1000:.1f} km. That is more than the {tolerance_pct:g}% longer "
        "you accept for a detour."
    )


__all__ = ["BESIDE_M", "COST_SAID", "along_avoided", "cost_of_avoiding", "metres_along"]
