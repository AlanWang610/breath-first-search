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

#: A piece of a straight run shorter than this is where the line crosses it, or a point beside it.
_PIECE_M = 6.0

#: A step that is along a run for this share of it is all on it, so a piece ends at a point of the
#: line. Ended a few metres on, a later edit took the run for one that went on past the bend.
_WHOLE_STEP = 0.9

#: The cosine of the angle under which a step of the line goes along a run: 14 degrees.
_SAME_WAY = 0.97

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

    An edit can begin or end on a straight run that an earlier one left. The line has no ground
    there: the new stretch is measured against the last point left of it, and what the line still
    makes of the run stays a jump. Pieces that follow each other are one way without ground, which
    is a jump by its whole length (reviews #145 and #148).
    """
    delta_m = line.length_m - before.length_m
    # The last point left before the edit and the first after it: between them the line is new.
    from_m = max(p.cum_dist_m for p in before.points if p.cum_dist_m < start_m)
    to_m = min(p.cum_dist_m for p in before.points if p.cum_dist_m > end_m)
    drawn = (
        from_m + _apart(at_metres(before, from_m), replacement.points[0]),
        to_m + delta_m - _apart(at_metres(before, to_m), replacement.points[-1]),
    )
    runs = []
    left: list[Jump] = []
    kept: list[tuple[LooseStretch, list[Jump]]] = []
    for each in loose:
        jumps: list[Jump] = []
        for jump in each.jumps:
            a, b = _to_its_points(before, *_run(before, jump))
            if start_m <= b and a <= end_m:  # The points at either end go with the edit.
                runs.append((a, b))
                between = [_place(p) for p in before.points if a < p.cum_dist_m < b]
                run = [at_metres(before, a), *between, at_metres(before, b)]
                part = (min(a, from_m), max(b, to_m) + delta_m)
                pieces = _left_of(line, jump, run, part, drawn)
                left += pieces
                jumps += pieces
            elif a > end_m and jump.at_m is not None:
                jumps.append(jump.model_copy(update={"at_m": jump.at_m + delta_m}))
            else:
                jumps.append(jump)
        cut = _after_a_cut(each, line, (from_m, to_m), start_m, end_m, delta_m)
        kept.append((cut, jumps))

    ends_at_m = end_m + delta_m
    new = LooseStretch(
        begins=at_metres(line, start_m),
        ends=at_metres(line, ends_at_m),
        jumps=[],
        begins_m=start_m,
        ends_m=ends_at_m,
    )
    # A join and what is left of a run can be the same ground, and then the longer says it.
    joins = []
    for join in _joins(before, line, (start_m, end_m), (from_m, to_m), replacement, runs):
        same = [j for j in left if _is_on(line, join, j) or _is_on(line, j, join)]
        if any(_long(line, jump) >= _long(line, join) - 1 for jump in same):
            continue
        rest = {id(jump): _without(line, jump, join) for jump in same}
        left = [j for jump in left for j in rest.get(id(jump), [jump])]
        kept = [(each, [j for i in js for j in rest.get(id(i), [i])]) for each, js in kept]
        joins.append(join)
    kept.append((new, joins))

    far = _far_enough(line, [jump for _, jumps in kept for jump in jumps])
    return _with_jumps(
        [each.model_copy(update={"jumps": jumps}) for each, jumps in kept],
        lambda jump: _among(jump, far),
    )


def _joins(
    before: Route,
    line: Route,
    edit: tuple[float, float],
    left: tuple[float, float],
    replacement: Route,
    runs: Sequence[tuple[float, float]],
) -> list[Jump]:
    """How the line gets to `replacement` and back from it, once it is in `line`.

    `left` is the last point of `before` ahead of the edit and the first one after it, and `runs`
    are the straight runs of `before` that are no line of its own. Each join is kept as the
    straight run the line makes there, from the metre the lock on the stretch begins. One that is
    no jump by itself is given where it goes on from such a run.
    """
    (start_m, end_m), (from_m, to_m) = edit, left
    delta_m = line.length_m - before.length_m
    on_start = [a for a, b in runs if a < start_m <= b]
    on_end = [b for a, b in runs if a <= end_m < b]
    was_start_m = max(from_m, min(on_start)) if on_start else start_m
    was_end_m = min(to_m, max(on_end)) if on_end else end_m
    out = []
    for was_m, at_m, end, on_a_run in (
        (was_start_m, was_start_m, replacement.points[0], bool(on_start)),
        (was_end_m, was_end_m + delta_m, replacement.points[-1], bool(on_end)),
    ):
        gap_m = _apart(at_metres(before, was_m), end)
        if gap_m > (_PIECE_M if on_a_run else JUMP_M):
            here = at_metres(line, at_m)
            out.append(Jump(line=here, stretch=_place(end), gap_m=round(gap_m, 1), at_m=at_m))
    return out


def _left_of(
    line: Route,
    jump: Jump,
    run: Sequence[LatLon],
    part: tuple[float, float],
    drawn: tuple[float, float],
) -> list[Jump]:
    """What the line still makes of the straight run of a jump, from its first place to its last,
    which is looked for in one `part` of the line.

    `drawn` is the new stretch. It has the jump again when it goes all of that way as the run did.
    Where it only comes by, it is the runner's own line.
    """
    from_m, to_m = part
    to = transformer_to(local_crs(line)).transform
    ran = np.array(_xy(run, to))
    long_m = float(np.hypot(*(ran[-1] - ran[0])))
    if long_m <= 0:
        return []
    way = (ran[-1] - ran[0]) / long_m
    near = shapely.buffer(shapely.linestrings(ran), _ON_IT_M)
    xy = np.array(_xy(line.points, to))
    #: From where to where on the line, and whether it goes the way the run did.
    pieces: list[tuple[float, float, bool]] = []
    for i, (p, q) in enumerate(zip(line.points[:-1], line.points[1:], strict=True)):
        step_m = q.cum_dist_m - p.cum_dist_m
        if step_m <= 0 or q.cum_dist_m <= from_m + 1 or p.cum_dist_m >= to_m - 1:
            continue
        along = float(np.dot(xy[i + 1] - xy[i], way)) / step_m
        if abs(along) < _SAME_WAY:
            continue  # It crosses the run, or turns off it.
        step = shapely.linestrings(xy[i : i + 2])
        corners = shapely.get_coordinates(shapely.intersection(step, near))
        if len(corners) < 2:
            continue
        at = shapely.line_locate_point(step, shapely.points(corners), normalized=True)
        share_from, share_to = float(at.min()), float(at.max())
        if share_to - share_from > _WHOLE_STEP:
            share_from, share_to = 0.0, 1.0
        elif (share_to - share_from) * step_m < JUMP_M / 2:
            continue  # The next step, which turns off so little that it begins beside the run.
        first, last = (p.cum_dist_m + step_m * share for share in (share_from, share_to))
        if pieces and first - pieces[-1][1] <= 1.0 and pieces[-1][2] == (along > 0):
            pieces[-1] = (pieces[-1][0], last, along > 0)
        else:
            pieces.append((first, last, along > 0))
    out = []
    at_its_end = _apart(jump.line, run[0]) > _apart(jump.line, run[-1])
    for first, last, onward in pieces:
        # All of it, but for its two corners, is the jump as it was said.
        whole = last - first > long_m - 2 * _ON_IT_M - 1
        in_drawn = first >= drawn[0] - 1 and last <= drawn[1] + 1
        if last - first < _PIECE_M or (in_drawn and not (whole and onward)):
            continue
        here, there, at_m = at_metres(line, first), at_metres(line, last), first
        if at_its_end == onward:
            here, there, at_m = there, here, last
        gap_m = jump.gap_m if whole else round(last - first, 1)
        out.append(Jump(line=here, stretch=there, gap_m=gap_m, at_m=at_m))
    return out


def _far_enough(line: Route, jumps: Sequence[Jump]) -> list[Jump]:
    """Those that make a jump, by themselves or with the ones the line goes on to from them."""
    by_place = sorted(((_run(line, jump), jump) for jump in jumps), key=lambda each: each[0])
    chains: list[list[Jump]] = []
    lengths: list[float] = []
    ends_m = -np.inf
    for (first, last), jump in by_place:
        # A metre for each end of a piece, and what a run is wide.
        if chains and first <= ends_m + _ON_IT_M + 1:
            chains[-1].append(jump)
            lengths[-1] += max(0.0, last - max(first, ends_m))
        else:
            chains.append([jump])
            lengths.append(last - first)
        ends_m = max(ends_m, last)
    out = []
    for chain, long_m in zip(chains, lengths, strict=True):
        if any(jump.gap_m > JUMP_M for jump in chain):  # What is little beside it says nothing.
            out += [jump for jump in chain if jump.gap_m > JUMP_M / 2]
        elif long_m > JUMP_M + 1:
            out += chain
    return out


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
    before = max((m for m in metres if m <= first_m + 1), default=first_m)
    after = min((m for m in metres if m >= last_m - 1), default=last_m)
    return max(before, first_m - JUMP_M), min(after, last_m + JUMP_M)


def _share_of(line: Route, jump: Jump) -> float:
    """How much of the straight run of a jump the line is drawn along."""
    to = transformer_to(local_crs(line)).transform
    run = shapely.linestrings(_xy((jump.line, jump.stretch), to))
    drawn = shapely.linestrings(_xy(line.points, to))
    on_it = shapely.intersection(drawn, shapely.buffer(run, _ON_IT_M))
    return float(shapely.length(on_it)) / max(float(run.length), 1.0)


def _long(line: Route, jump: Jump) -> float:
    first, last = _run(line, jump)
    return last - first


def _without(line: Route, jump: Jump, join: Jump) -> list[Jump]:
    """What of a jump goes on past the join that has the rest of it."""
    (first, last), (begins, ends) = _run(line, jump), _run(line, join)
    turned = _metre(line, jump.line, jump.at_m) > (first + last) / 2.0
    out = []
    for a, b in ((first, min(last, begins)), (max(first, ends), last)):
        if b - a < _PIECE_M:
            continue
        at_m, to_m = (b, a) if turned else (a, b)
        here, there = at_metres(line, at_m), at_metres(line, to_m)
        out.append(Jump(line=here, stretch=there, gap_m=round(b - a, 1), at_m=at_m))
    return out


def _among(jump: Jump, jumps: Sequence[Jump]) -> bool:
    """Whether it is one of them, and not one that only says the same."""
    return any(jump is each for each in jumps)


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
