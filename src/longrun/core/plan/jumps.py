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

#: One that an edit began or ended on is the same jump while about all of it is there.
_WHOLE_SHARE = 0.9

#: Passes of the line that come this near a place are all by it, and which is meant is told by how
#: far along the line it was.
_SAME_PLACE_M = 2.0


def after_edit(
    loose: Sequence[LooseStretch],
    before: Route,
    line: Route,
    start_m: float,
    end_m: float,
    replacement: Route,
) -> list[LooseStretch]:
    """Where `line` jumps, which is `before` with `start_m` to `end_m` of it replaced.

    An edit can begin or end on a straight run that an earlier one left. The line is not there: it
    goes on from where that run starts, or to where it ends, and the new stretch is measured
    against that place. Measured against the run, a 90 m jump went unsaid (review #145).
    """
    delta_m = line.length_m - before.length_m
    # The last point left before the edit and the first after it: between them the line is new.
    from_m = max(p.cum_dist_m for p in before.points if p.cum_dist_m < start_m)
    to_m = min(p.cum_dist_m for p in before.points if p.cum_dist_m > end_m)
    kept, runs = [], []
    for each in loose:
        jumps = []
        for jump in each.jumps:
            a, b = _to_its_points(before, *_run(before, jump))
            if start_m < b and a < end_m:
                runs.append((a, b))
                if _share_of(line, jump) < _WHOLE_SHARE:
                    continue
                jump = _placed(line, jump, min(a, from_m), max(b, to_m) + delta_m)
            elif a >= end_m and jump.at_m is not None:
                jump = jump.model_copy(update={"at_m": jump.at_m + delta_m})
            jumps.append(jump)
        if jumps:
            each = each.model_copy(update={"jumps": jumps})
            kept.append(_after_a_cut(each, line, (from_m, to_m), start_m, end_m, delta_m))
    new = _loose_stretch(before, line, start_m, end_m, replacement, runs)
    if new is None:
        return kept
    said = [jump for each in kept for jump in each.jumps]
    jumps = [jump for jump in new.jumps if not any(_is_on(line, jump, each) for each in said)]
    return [*kept, new.model_copy(update={"jumps": jumps})] if jumps else kept


def _loose_stretch(
    before: Route,
    line: Route,
    start_m: float,
    end_m: float,
    replacement: Route,
    runs: Sequence[tuple[float, float]],
) -> LooseStretch | None:
    """Where `replacement` does not start or end on `before`, once it is in `line`. `runs` are the
    straight runs of `before` that are no line of its own.

    The jump is kept as the straight run the line makes there, from the metre the lock on the
    stretch begins.
    """
    delta_m = line.length_m - before.length_m
    from_m = min((a for a, b in runs if a < start_m <= b), default=start_m)
    to_m = max((b for a, b in runs if a <= end_m < b), default=end_m)
    first, last = replacement.points[0], replacement.points[-1]
    jumps = []
    for asked_m, was_m, at_m, end in (
        (start_m, from_m, from_m, first),
        (end_m, to_m, to_m + delta_m, last),
    ):
        gap_m = _apart(at_metres(before, was_m), end)
        # Where a run starts is known to the point before it, and that point may be 50 m back.
        if gap_m > (JUMP_M if was_m == asked_m else JUMP_M + 1):
            here = at_metres(line, at_m)
            jumps.append(Jump(line=here, stretch=_place(end), gap_m=round(gap_m, 1), at_m=at_m))
    if not jumps:
        return None
    ends_at_m = end_m + delta_m
    begins, ends = at_metres(line, start_m), at_metres(line, ends_at_m)
    return LooseStretch(begins=begins, ends=ends, jumps=jumps, begins_m=start_m, ends_m=ends_at_m)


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


def _after_a_cut(
    each: LooseStretch,
    line: Route,
    new: tuple[float, float],
    start_m: float,
    end_m: float,
    delta_m: float,
) -> LooseStretch:
    """`each` on `line`, in which `start_m` to `end_m` was replaced by what is `delta_m` longer.

    A stretch that lost one end to it stops where the new ground does. Its old end is on the line no
    more, and the place nearest to that could be on the other way past. `new` is where the line is
    another, up to the points beside the edit.
    """

    def there(place: LatLon, was_m: float | None, now_m: float) -> tuple[LatLon, float | None]:
        if was_m is not None and new[0] < was_m < new[1]:
            return at_metres(line, now_m), now_m
        return place, was_m + delta_m if was_m is not None and was_m >= end_m else was_m

    begins, begins_m = there(each.begins, each.begins_m, end_m + delta_m)
    ends, ends_m = there(each.ends, each.ends_m, start_m)
    return each.model_copy(
        update={"begins": begins, "begins_m": begins_m, "ends": ends, "ends_m": ends_m}
    )


def _placed(line: Route, jump: Jump, from_m: float, to_m: float) -> Jump:
    """`jump` between two places that are on the line, which are looked for in one part of it."""
    inside = [p for p in line.points if from_m - 1 <= p.cum_dist_m <= to_m + 1]
    if len(inside) < 2:
        return jump
    part = line.model_copy(update={"points": inside})
    (at_m, here), (_, there) = (
        (at, at_metres(line, at))
        for at in (_metre(part, place) for place in (jump.line, jump.stretch))
    )
    return jump.model_copy(update={"line": here, "stretch": there, "at_m": at_m})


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

    def there(jump: Jump) -> bool:
        return _share_of(line, jump) >= _STILL_SHARE and not _on_a_street(jump, layers)

    return [_on(line, each) for each in _with_jumps(loose, there)]


def said_of(loose: Sequence[LooseStretch], line: Route) -> list[str]:
    """What to say of each, by the metres of the line as it now is."""
    out = []
    for each in loose:
        now = _on(line, each)
        places = sorted((jump.at_m or 0.0, jump.gap_m) for jump in now.jumps)
        found = " and ".join(f"{gap_m:.0f} m at km {at / 1000:.2f}" for at, gap_m in places)
        out.append(
            f"{JUMPS_SAID}{found}: the stretch that was chosen there does not start and end on it. "
            f"Replace {now.begins_m:.0f} to {now.ends_m:.0f} m with a line that does."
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


def _on(line: Route, each: LooseStretch) -> LooseStretch:
    """`each` by the metres of `line`, from the first of its ends and its jumps to the last."""
    jumps = [
        jump.model_copy(update={"at_m": _metre(line, jump.line, jump.at_m)}) for jump in each.jumps
    ]
    ends = [
        (_metre(line, each.begins, each.begins_m), each.begins),
        (_metre(line, each.ends, each.ends_m), each.ends),
        *((at, at_metres(line, at)) for jump in jumps for at in _run(line, jump)),
    ]
    (begins_m, begins), (ends_m, last) = (pick(ends, key=lambda end: end[0]) for pick in (min, max))
    return each.model_copy(
        update={
            "begins": begins,
            "begins_m": begins_m,
            "ends": last,
            "ends_m": ends_m,
            "jumps": jumps,
        }
    )


def _run(line: Route, jump: Jump) -> tuple[float, float]:
    """From where to where a jump is on the line."""
    at_m = _metre(line, jump.line, jump.at_m)
    first, last = sorted((at_m, _metre(line, jump.stretch, at_m)))
    return first, last


def _to_its_points(line: Route, first_m: float, last_m: float) -> tuple[float, float]:
    """A straight run as far as the points it is drawn between, or `JUMP_M` past what is known."""
    metres = [p.cum_dist_m for p in line.points]
    before = max((m for m in metres if m <= first_m), default=first_m)
    after = min((m for m in metres if m >= last_m), default=last_m)
    return max(before, first_m - JUMP_M), min(after, last_m + JUMP_M)


def _share_of(line: Route, jump: Jump) -> float:
    """How much of the straight run of a jump the line is drawn along."""
    to = transformer_to(local_crs(line)).transform
    run = shapely.linestrings(_xy((jump.line, jump.stretch), to))
    drawn = shapely.linestrings(_xy(line.points, to))
    on_it = shapely.intersection(drawn, shapely.buffer(run, _ON_IT_M))
    return float(shapely.length(on_it)) / max(float(run.length), 1.0)


def _is_on(line: Route, jump: Jump, other: Jump) -> bool:
    """Whether a jump is another one again, for the most of its run."""
    (first, last), (begins, ends) = _run(line, jump), _run(line, other)
    return min(last, ends) - max(first, begins) > (last - first) / 2.0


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
    "after_edit",
    "at_metres",
    "moved",
    "now_at",
    "said_of",
    "still_loose",
]
