"""Where a stretch the runner chose does not reach the line it was put into (ADR 0117, 0124).

`splice` leaves the join to whoever drew the stretch, and only `longrun edit choose` looked at it:
3.5 km through houses went into a plan from the map or a chat client with no word of it. A warning
said so then until the next edit, which may have been one at the other end of the line. So the plan
keeps where the jumps are (`Plan.loose`) and every pass looks whether the line still makes them.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely

from longrun.core.data.file_store import LayerNotFound
from longrun.core.geo.followed import follow_a_way
from longrun.core.geo.gpx import haversine_m
from longrun.core.geo.projections import local_crs, transformer_to
from longrun.core.geo.segments import corridor
from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.models.plan import Jump, LooseStretch
from longrun.core.plan.warnings import JUMPS_SAID

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.base import LayerStore

#: Farther than this from the line, and a chosen stretch does not join it.
JUMP_M = 50.0

#: The line still makes a jump when this share of it is run in a straight line as it was. A redraw
#: keeps it from where the lock begins, and the points around it may be others.
_STILL_SHARE = 0.5
_ON_IT_M = 2.0

#: Passes of the line that come this near a place are all by it, and which is meant is told by how
#: far along the line it was.
_SAME_PLACE_M = 2.0


def loose_stretch(
    before: Route, line: Route, start_m: float, end_m: float, replacement: Route, ends_at_m: float
) -> LooseStretch | None:
    """Where `replacement` does not start or end on `before`, once it is in `line`.

    It took the place of `start_m` to `end_m`, and ends at `ends_at_m` of the new line. The jump is
    kept as the straight run the line makes there, from the metre the lock on the stretch begins.
    """
    begins, ends = at_metres(line, start_m), at_metres(line, ends_at_m)
    first, last = replacement.points[0], replacement.points[-1]
    jumps = []
    for was_m, at_m, here, end in (
        (start_m, start_m, begins, first),
        (end_m, ends_at_m, ends, last),
    ):
        gap_m = _apart(at_metres(before, was_m), end)
        if gap_m > JUMP_M:
            jumps.append(Jump(line=here, stretch=_place(end), gap_m=round(gap_m, 1), at_m=at_m))
    if not jumps:
        return None
    return LooseStretch(begins=begins, ends=ends, jumps=jumps, begins_m=start_m, ends_m=ends_at_m)


def outside(
    loose: Sequence[LooseStretch], line: Route, start_m: float, end_m: float
) -> list[LooseStretch]:
    """`loose` without the jumps in `start_m` to `end_m` of `line`, which is being replaced."""

    def replaced(jump: Jump) -> bool:
        ends = (_metre(line, p, jump.at_m) for p in (jump.line, jump.stretch))
        return all(start_m - 1 <= at <= end_m + 1 for at in ends)

    return _with_jumps(loose, lambda jump: not replaced(jump))


def moved(loose: Sequence[LooseStretch], to: Callable[[float], float]) -> list[LooseStretch]:
    """`loose` by the metres of a new line, of which `to` says where a metre of the old one is.

    Without it a jump on the way home was looked for where the way out now is, once an earlier
    stretch had become longer, and the runner was told to replace good line.
    """

    def at(metre: float | None) -> float | None:
        return None if metre is None else to(metre)

    return [
        each.model_copy(
            update={
                "begins_m": at(each.begins_m),
                "ends_m": at(each.ends_m),
                "jumps": [jump.model_copy(update={"at_m": at(jump.at_m)}) for jump in each.jumps],
            }
        )
        for each in loose
    ]


def after_a_cut(
    loose: Sequence[LooseStretch], line: Route, start_m: float, end_m: float, delta_m: float
) -> list[LooseStretch]:
    """`loose` on `line`, in which `start_m` to `end_m` was replaced by what is `delta_m` longer.

    A stretch that lost one end to it stops where the new ground does. Its old end is on the line no
    more, and the place nearest to that could be on the other way past.
    """
    out = []
    for each in moved(loose, lambda at_m: at_m + delta_m if at_m >= end_m else at_m):
        cut: dict[str, Any] = {}
        if each.begins_m is not None and start_m < each.begins_m < end_m:
            cut |= {"begins_m": end_m + delta_m, "begins": at_metres(line, end_m + delta_m)}
        if each.ends_m is not None and start_m < each.ends_m < end_m:
            cut |= {"ends_m": start_m, "ends": at_metres(line, start_m)}
        out.append(each.model_copy(update=cut))
    return out


def now_at(before: Route, after: Route) -> Callable[[float], float]:
    """Where a metre of `before` is on `after`, by the points that both have, in their order."""
    # To a metre, since a GPX file rounds what the plan has whole.
    old, new = (
        [(round(p.lat, 5), round(p.lon, 5)) for p in line.points] for line in (before, after)
    )
    same = SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks()
    pairs = [(b.a + i, b.b + i) for b in same for i in range(b.size)]
    then = [0.0, *(before.points[i].cum_dist_m for i, _ in pairs), before.length_m]
    now = [0.0, *(after.points[i].cum_dist_m for _, i in pairs), after.length_m]
    return lambda metre: float(np.interp(metre, then, now))


def still_loose(
    loose: Sequence[LooseStretch], line: Route, layers: LayerStore | None
) -> list[LooseStretch]:
    """What of `loose` the line still jumps to. One that is mended is gone for good.

    A jump along a street is none: the line is drawn along it, or was mended so.
    """
    if not loose:
        return []
    to = transformer_to(local_crs(line)).transform
    drawn = shapely.linestrings(_xy(line.points, to))

    def there(jump: Jump) -> bool:
        run = shapely.linestrings(_xy((jump.line, jump.stretch), to))
        on_it = shapely.intersection(drawn, shapely.buffer(run, _ON_IT_M))
        share = float(shapely.length(on_it)) / max(float(run.length), 1.0)
        return share >= _STILL_SHARE and not _on_a_street(jump, layers)

    return [
        each.model_copy(
            update={
                "begins_m": _metre(line, each.begins, each.begins_m),
                "ends_m": _metre(line, each.ends, each.ends_m),
                "jumps": [
                    jump.model_copy(update={"at_m": _metre(line, jump.line, jump.at_m)})
                    for jump in each.jumps
                ],
            }
        )
        for each in _with_jumps(loose, there)
    ]


def said_of(loose: Sequence[LooseStretch], line: Route) -> list[str]:
    """What to say of each, by the metres of the line as it now is."""
    out = []
    for each in loose:
        places = sorted((_metre(line, jump.line, jump.at_m), jump.gap_m) for jump in each.jumps)
        found = " and ".join(f"{gap_m:.0f} m at km {at / 1000:.2f}" for at, gap_m in places)
        begins, ends = sorted(
            (_metre(line, each.begins, each.begins_m), _metre(line, each.ends, each.ends_m))
        )
        out.append(
            f"{JUMPS_SAID}{found}: the stretch that was chosen there does not start and end on it. "
            f"Replace {begins:.0f} to {ends:.0f} m with a line that does."
        )
    return out


def at_metres(route: Route, at_m: float) -> LatLon:
    """The place that far along a line, on the way the line is on there."""
    points = route.points
    last = max((i for i, p in enumerate(points) if p.cum_dist_m <= at_m), default=0)
    here, there = points[last], points[min(last + 1, len(points) - 1)]
    gap = there.cum_dist_m - here.cum_dist_m
    share = min(1.0, (at_m - here.cum_dist_m) / gap) if gap > 0 else 0.0
    return LatLon(
        lat=here.lat + (there.lat - here.lat) * share,
        lon=here.lon + (there.lon - here.lon) * share,
    )


def _with_jumps(loose: Sequence[LooseStretch], keep: Any) -> list[LooseStretch]:
    left = [
        each.model_copy(update={"jumps": [jump for jump in each.jumps if keep(jump)]})
        for each in loose
    ]
    return [each for each in left if each.jumps]


def _on_a_street(jump: Jump, layers: LayerStore | None) -> bool:
    if layers is None:
        return False
    a, b = jump.line, jump.stretch
    step = Route(
        id="jump",
        points=[
            RoutePoint(lat=a.lat, lon=a.lon),
            RoutePoint(lat=b.lat, lon=b.lon, cum_dist_m=_apart(a, b)),
        ],
    )
    try:
        return follow_a_way(step, [1], layers.ways_in_corridor(corridor(step)))[0]
    except (LayerNotFound, FileNotFoundError):
        return False


def _metre(line: Route, point: LatLon, was_m: float | None = None) -> float:
    """How far along the line the place on it is that is nearest to `point`.

    Where the line passes it more than once, the pass that is nearest to `was_m` along the line.
    """
    to = transformer_to(local_crs(line)).transform
    xy = _xy(line.points, to)
    steps = shapely.linestrings([[a, b] for a, b in zip(xy[:-1], xy[1:], strict=True)])
    here = shapely.points(_xy((point,), to)[0])
    away = shapely.distance(steps, here)
    if was_m is None:
        return _along(line, steps, int(away.argmin()), here)
    by = np.flatnonzero(away <= away.min() + _SAME_PLACE_M)
    return min((_along(line, steps, int(i), here) for i in by), key=lambda at: abs(at - was_m))


def _along(line: Route, steps: Any, at: int, here: Any) -> float:
    a, b = line.points[at], line.points[at + 1]
    share = float(shapely.line_locate_point(steps[at], here, normalized=True)) if b != a else 0.0
    return a.cum_dist_m + (b.cum_dist_m - a.cum_dist_m) * share


def _xy(points: Sequence[LatLon | RoutePoint], to: Any) -> list[tuple[float, float]]:
    return list(zip(*to([p.lon for p in points], [p.lat for p in points]), strict=True))


def _apart(a: LatLon | RoutePoint, b: LatLon | RoutePoint) -> float:
    return haversine_m(a.lat, a.lon, b.lat, b.lon)


def _place(point: RoutePoint) -> LatLon:
    return LatLon(lat=point.lat, lon=point.lon)


__all__ = [
    "JUMP_M",
    "after_a_cut",
    "at_metres",
    "loose_stretch",
    "moved",
    "now_at",
    "outside",
    "said_of",
    "still_loose",
]
