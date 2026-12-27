"""What the loop tried on a flagged segment, kept for the sheet (scope 8.1 step 6, 9).

The loop scores up to three alternatives per round, adopts at most one, and until M34 dropped
the rest: a sheet could say a flag survived, but not whether anything had been tried on it,
and scope 9 asks for the alternatives as dashed lines. `attempt` records a round while both
scorings are in hand, and `carried` keeps the earlier records on the line as later rounds
move it, so every stretch in the stored plan is measured along the line that plan holds.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator, Mapping, Sequence
from itertools import pairwise
from typing import Literal, NamedTuple

import numpy as np

from longrun.core.geo.gpx import haversine_m
from longrun.core.models.context import (
    DEADLINE_REASON,
    PLAN_MINUTES_MAX,
    PLAN_MINUTES_MIN,
    Budget,
)
from longrun.core.models.geometry import Route
from longrun.core.models.measurement import Flag, ScorerResult, Tier
from longrun.core.models.plan import Alternative, Attempt
from longrun.core.plan.arbitrate import Candidate, deltas, ground_to_say_m
from longrun.core.plan.diff import (
    _M_PER_DEGREE,
    SAME_LINE_M,
    not_compared,
    places_along,
    places_on,
    route_diff,
    runs,
    score_deltas,
)
from longrun.core.scorers.base import left_early

#: `A` is always the line that was kept.
_LETTERS = "BCDEFGHIJKLMNOPQRSTUVWXYZ"

#: A scored line: the loop's label for it, the line, and its results.
Scored = tuple[str, Route, Sequence[ScorerResult]]

#: `Alternative.left_for`.
LeftFor = Literal["check", "remarks", "distance", "longer"]


class Aside(NamedTuple):
    """Why a line was left although it may be the safer one, and the flagged ground it leaves."""

    why: Literal["length", "target"]
    goes_round: list[tuple[float, float]]


def alternative(
    option: str,
    kept: Scored,
    other: Scored,
    aside: Aside | None = None,
    weighed: Mapping[str, Candidate] | None = None,
    left_for: LeftFor | None = None,
) -> Alternative | None:
    """`other` as an option beside `kept`, or `None` when it is the same line.

    `weighed` is what arbitration compared, by label, for the metres under hard flags."""
    known, line, results = kept
    label, route, theirs = other
    points = _stretch(route, line)
    if not points:
        return None
    scored = aside is None or aside.why != "target"
    ours, theirs_too = ((weighed or {}).get(each) for each in (known, label))
    cut = scored and left_early(theirs)
    more_m = 0.0 if ours is None or theirs_too is None else ground_to_say_m(theirs_too, ours)
    apart = score_deltas(results, theirs) if scored else []
    if scored and not cut and ours is not None and theirs_too is not None:
        apart = deltas(theirs_too, ours)
    return Alternative(
        option=option,
        label=label,
        points=points,
        length_delta_m=route.length_m - line.length_m,
        score_deltas=apart,
        hard_ground_delta_m=more_m,
        left_for=left_for if scored else None,
        not_compared=not_compared(results, theirs) if scored and not cut else [],
        safety_only=cut,
        aside=None if aside is None else aside.why,
        goes_round=[] if aside is None else aside.goes_round,
    )


#: Why a try has no other line to show.
type Nothing = Literal["no_alternative", "not_scored", "fails_check", "less_known"]

NOTHING_SAID: dict[str, str] = {
    "no_alternative": "the router had no other",
    "not_scored": "there was a way round, and the plan ran out before it was scored",
    "fails_check": "each way round that was looked at fails a check that this line passes",
    "less_known": "less is known of the way round: what answered for this line did not for it",
}


def attempt(
    *,
    round: int,
    segment_id: str,
    span: tuple[float, float],
    kept: Scored,
    passed_over: Sequence[Scored] = (),
    flag: Flag | None = None,
    why: tuple[str, str] | None = None,
    tier: Tier | None = None,
    aside: Mapping[str, Aside] | None = None,
    weighed: Mapping[str, Candidate] | None = None,
    left_for: Mapping[str, LeftFor] | None = None,
    past: str | None = None,
    nothing: Nothing = "no_alternative",
) -> Attempt:
    """One round's record, measured along the line that was kept.

    `span` is the flagged stretch on the line as it was. When an alternative was adopted the
    stretch is the one that replaced it, since the flagged ground may be off the line now.
    `why` is the scorer and code where no flag says. `aside` is which of `passed_over`, by
    label, were left for their length or for the distance asked for, `weighed` what arbitration
    compared, and `left_for` why a line was left where the scorers do not say it. `past` is the
    stop the ways go by, where they were for a gap in water or toilets. `nothing` is why there is
    no option to show, where that is not for want of a way.
    """
    aside = aside or {}
    options: list[Alternative] = []
    for each in passed_over:
        why_left = (left_for or {}).get(each[0])
        letter = _LETTERS[len(options)]
        option = alternative(letter, kept, each, aside.get(each[0]), weighed, why_left)
        if option is not None:
            options.append(option)
    # A router that hands back the line it was asked to improve on has offered nothing.
    outcome: Literal["rerouted", "kept", "too_long", "off_target"] | Nothing
    if not options:
        outcome = nothing
    elif any(option.aside == "length" for option in options):
        outcome = "too_long"
    else:
        outcome = "off_target" if all(o.aside == "target" for o in options) else "kept"
    start, end = span
    if kept[0] != "original":
        outcome = "rerouted"
        original = next((line for label, line, _ in passed_over if label == "original"), None)
        moved = route_diff(kept[1], original).spans if original is not None else []
        if moved:
            start, end = moved[0].start_m, moved[-1].end_m
    scorer, reason_code = why or (None, None)
    if flag is not None:
        scorer, reason_code = flag.scorer, flag.reason_code
    return Attempt(
        round=round,
        segment_id=segment_id,
        start_m=start,
        end_m=end,
        scorer=scorer,
        reason_code=reason_code,
        tier=tier,
        outcome=outcome,
        past=past,
        kept=kept[0],
        options=options,
    )


def tries(attempts: Sequence[Attempt]) -> str:
    """How many stretches a plan tried and how many it rerouted. The one count of them, for the
    terminal, the sheet, the page and the notes: each had its own, taken at another moment."""
    done = sum(each.outcome == "rerouted" for each in attempts)
    # A gap with no stop near it was looked at, and nothing was tried on it.
    unhelped = sum(each.outcome == "no_stop" for each in attempts)
    more = f"; {unhelped} more had no stop worth a try" if unhelped else ""
    return f"{len(attempts) - unhelped} stretch(es) tried, {done} rerouted{more}"


#: Why the rounds ended when the clock ended them, whichever rounds those were.
NO_TIME_SAID = "the time left would not score another candidate"


#: How that is said of a hard flag that still stands.
CUT_SHORT_SAID = "the search for a way round was cut short by the clock"


def stopped_improving(attempts: Sequence[Attempt], why: str) -> str:
    """The note a plan leaves when it stops with stretches still to try."""
    return f"stopped improving after {tries(attempts)}: {why}"


def longer(budget: Budget, *, on_page: str | None) -> str:
    """How a runner who would wait gives the search longer, for the end of the note above.

    More time brings more calls with it, outside and to this machine's router, so it is the same
    answer where either ran out.
    `on_page` is where the page asks for it, as it names it. It does not for a line drawn between
    two ends and then repaired: that is done from a shell or a chat client alone.
    """
    given_min = (budget.latency_budget_s or 0.0) / 60.0
    if not 0 < given_min < PLAN_MINUTES_MAX:
        return ""
    ask = min(PLAN_MINUTES_MAX, max(2.0 * PLAN_MINUTES_MIN, math.ceil(2.0 * given_min)))
    page = f", or {on_page} on the page" if on_page else ""
    return f" (`--minutes {ask:g}` gives it longer{page})"


def why_stopped(notes: Iterable[str]) -> str | None:
    """What ended the tries, from the note above, or `None` when nothing was left to try."""
    begins = "stopped improving after "
    return next((n.partition(": ")[2] for n in notes if n.startswith(begins)), None)


def cut_short(notes: Iterable[str]) -> bool:
    """Whether the clock ended the tries. What is wrong with the line may then have a way round
    that nobody looked for, which is not to be read as that there is none."""
    return (why_stopped(notes) or "").startswith((NO_TIME_SAID, DEADLINE_REASON))


def carried(attempts: Sequence[Attempt], before: Route, after: Route) -> list[Attempt]:
    """`attempts` measured along `before`, measured along `after` instead.

    A stretch runs from the first of its points the new line still passes to the last. When
    it passes none of them the ground is gone, and the attempt says so with `None` rather
    than pointing somewhere else. An option says what became of it (`Alternative.since`): one the
    runner had put in was still offered, with what it had scored against the line it replaced.
    """
    at = _places_kept(before, after)
    out = []
    for each in attempts:
        options = [
            option.model_copy(update={"since": _since(option, each, before, after)})
            for option in each.options
        ]
        each = each.model_copy(update={"options": options})
        if each.start_m is None or each.end_m is None:
            out.append(each)
            continue
        ground = [
            i for i, p in enumerate(before.points) if each.start_m <= p.cum_dist_m <= each.end_m
        ]
        known = [place for i in ground if (place := at[i]) is not None]
        start, end = (known[0], known[-1]) if known else (None, None)
        gone = start is None or end is None or start >= end
        out.append(
            each.model_copy(
                update={"start_m": None if gone else start, "end_m": None if gone else end}
            )
        )
    return out


def _since(
    option: Alternative, tried: Attempt, before: Route, after: Route
) -> Literal["taken", "earlier"] | None:
    """What a change of the line from `before` to `after` makes of a way passed over."""
    if runs(after, option.points):
        return "taken"
    if option.since is not None:
        return "earlier"
    if tried.start_m is None or tried.end_m is None or len(option.points) < 2:
        return None
    found = way_on(before, option, tried.start_m, tried.end_m)
    if found is None:
        return None
    leaves, joins, _ = found
    ground = [(p.lat, p.lon) for p in before.points if leaves <= p.cum_dist_m <= joins]
    return None if len(ground) < 2 or runs(after, ground) else "earlier"


#: How far the metres a way would add may be from what was recorded of it: a street's width at
#: each end, there and back.
FITS_M = 4 * SAME_LINE_M


def _adds_as_recorded(more_m: float, way_m: float, recorded_m: float) -> bool:
    return abs(more_m - recorded_m) <= max(FITS_M, way_m / 50)


def way_on(
    route: Route, option: Alternative, start_m: float, end_m: float
) -> tuple[float, float, float] | None:
    """Where a way leaves `route` and joins it again, and the metres it adds there, or `None`.

    `start_m`-`end_m` is the stretch it was tried for. Where the line comes by an end more than
    once, the pair meant is the one that adds what was recorded. With no such pair the way is not
    one for this line: 300 m that joined it on a later lap took 34 km out of the run.

    Of ground that has changed since, the record says only how much of it there was. The pair is
    then the nearest to the stretch, and never one with much more of the run between: an
    out-and-back lost 7.5 of its 11.7 km to the way home.

    `spliceEnds` in `ui/src/lib/alternatives.ts` is this on the page.
    """
    points = option.points
    if len(points) < 2 or len(route.points) < 2:
        return None
    way_m = _metres(points)
    along = [p.cum_dist_m for p in route.points]
    replaced_m = way_m - option.length_delta_m
    found: list[tuple[tuple[bool, float], tuple[float, float, float]]] = []
    for leaves, joins in _pairs(route, points):
        if option.since == "earlier" and joins - leaves > replaced_m + max(
            2 * FITS_M, replaced_m / 10
        ):
            continue
        # As `splice` builds it: the last point kept before, the way, the first kept after.
        begins = min(max(0.5, leaves), route.length_m - 1.5)
        ends = max(begins + 1.0, min(route.length_m - 0.5, joins))
        before = route.points[bisect_left(along, begins) - 1]
        after = route.points[bisect_right(along, ends)]
        steps_m = haversine_m(before.lat, before.lon, *points[0])
        steps_m += haversine_m(*points[-1], after.lat, after.lon)
        more_m = steps_m + way_m - (after.cum_dist_m - before.cum_dist_m)
        if option.since == "earlier":
            off_m = abs(leaves - start_m) + abs(joins - end_m)
        elif _adds_as_recorded(more_m, way_m, option.length_delta_m):
            off_m = abs(more_m - option.length_delta_m)
        else:
            continue
        beside = not (leaves < end_m and joins > start_m)
        found.append(((beside, off_m), (begins, ends, more_m)))
    return min(found)[1] if found else None


def _metres(points: Sequence[tuple[float, float]]) -> float:
    return sum(haversine_m(*a, *b) for a, b in pairwise(points))


def _pairs(route: Route, points: Sequence[tuple[float, float]]) -> Iterator[tuple[float, float]]:
    """Every place where a way could leave `route` with one where it could join it again.

    A spur does both at one place, and is put in there over a metre of the line.
    """
    spur = haversine_m(*points[0], *points[-1]) <= SAME_LINE_M
    ends = places_along(route, *points[-1])
    for leaves in places_along(route, *points[0]):
        for joins in ends:
            if joins > leaves:
                yield leaves, joins
            elif spur and leaves - joins <= SAME_LINE_M:
                yield (leaves + joins - 1.0) / 2, (leaves + joins + 1.0) / 2


def _places_kept(before: Route, after: Route) -> list[float | None]:
    """Where `after` runs each point of `before`, for as many as it runs in their order.

    Looked for one at a time, a point the way out had left was found on the way home, and a try at
    0.8-1.8 km was said to be at 0.8-9.9 km (results/185). Most changes leave a start and a finish
    that both lines run point by point; between those it is the most points that can be had.
    """
    first = _shared(before, after)
    last = [after.length_m - place for place in _shared(before, after, backwards=True)]
    last = last[: len(before.points) - len(first)]
    between = before.points[len(first) : len(before.points) - len(last)]
    least = first[-1] if first else 0.0
    most = last[-1] if last else after.length_m
    places = places_on(after)
    could = [[place for place in places(p.lat, p.lon) if least <= place <= most] for p in between]
    return [*first, *_most_in_order(could), *reversed(last)]


def _most_in_order(could: Sequence[Sequence[float]]) -> list[float | None]:
    """One of the places each could have, or none, so that they never go back and are the most."""
    ends: list[float] = []  # The least place a run of each length can end at,
    at: list[int] = []  # the entry of `runs` that does so,
    runs: list[tuple[int, float, int]] = []  # and which, where, and the entry before it.
    for i, places in enumerate(could):
        # The furthest first, and each once, so that no two of one point follow each other.
        for place in sorted(set(places), reverse=True):
            length = bisect_right(ends, place)
            runs.append((i, place, at[length - 1] if length else -1))
            if length == len(ends):
                ends.append(place)
                at.append(len(runs) - 1)
            else:
                ends[length], at[length] = place, len(runs) - 1
    out: list[float | None] = [None] * len(could)
    entry = at[-1] if at else -1
    while entry >= 0:
        i, place, entry = runs[entry]
        out[i] = place
    return out


def _stretch(route: Route, kept: Route) -> list[tuple[float, float]]:
    """The part of `route` that leaves `kept`, from the first parting to the last joining.

    On an out-and-back moved one way only, `kept` still passes all of `route`, so nothing leaves
    it. The part is then what `kept` runs its own ground instead of, where that is a stretch.
    """
    apart = route_diff(route, kept)
    spans = apart.spans or apart.added
    if not spans:
        return []
    start, end = spans[0].start_m, spans[-1].end_m
    points = [(p.lat, p.lon) for p in route.points if start <= p.cum_dist_m <= end]
    if not apart.spans and len(points) < 2:
        return []
    if len(points) > 1 and not _makes(route, kept, points):
        return _in_order(route, kept) or points
    return points


def _makes(route: Route, kept: Route, points: Sequence[tuple[float, float]]) -> bool:
    """Whether these points of `route`, put into `kept`, add what `route` has over it."""
    way_m = _metres(points)
    more_m = route.length_m - kept.length_m
    return any(
        _adds_as_recorded(way_m - (joins - leaves), way_m, more_m)
        for leaves, joins in _pairs(kept, points)
    )


def _in_order(route: Route, kept: Route) -> list[tuple[float, float]]:
    """What is left of `route` without the start and the finish it shares with `kept`.

    Where a line runs a street twice, a part of it that `kept` left is still beside `kept`'s other
    time there, and looks joined again before it is.
    """
    first = max(0, len(_shared(route, kept)) - 1)
    last = len(route.points) - max(1, len(_shared(route, kept, backwards=True)))
    return [(p.lat, p.lon) for p in route.points[first : last + 1]] if first < last else []


def _shared(route: Route, other: Route, *, backwards: bool = False) -> list[float]:
    """Where `other` runs each of `route`'s points in turn, up to the first it does not.

    From the start, or `backwards` from the finish, with the metres counted from there. Each is
    looked for only near where the one before it puts it, so the other time a line comes by the
    place is never meant.
    """
    lat = np.cos(np.radians(route.points[0].lat)) * _M_PER_DEGREE
    turn = -1 if backwards else 1
    here, there = (
        np.array([(p.lon * lat, p.lat * _M_PER_DEGREE) for p in line.points])[::turn]
        for line in (route, other)
    )
    own, along = (
        np.abs(np.array([p.cum_dist_m for p in line.points])[::turn] - (backwards * line.length_m))
        for line in (route, other)
    )
    slack_m = 2 * SAME_LINE_M
    # A little nearer than `places_along` asks, so that it finds every point that is found here.
    beside_m = SAME_LINE_M - 0.5
    if len(there) < 2 or np.hypot(*(here[0] - there[0])) > beside_m:
        return []
    begins, edges, lengths = there[:-1], np.diff(there, axis=0), np.diff(along)
    square = np.maximum((edges**2).sum(axis=1), 1e-9)
    # Most often a stretch was replaced, and what is before it is the same points.
    both = min(len(here), len(there))
    same = (here[:both] == there[:both]).all(axis=1) & (np.abs(own[:both] - along[:both]) < 0.01)
    places = [float(at) for at in along[: both if same.all() else int(same.argmin())]] or [0.0]
    for i in range(len(places), len(here)):
        near = places[-1] + own[i] - own[i - 1]
        low = max(0, int(np.searchsorted(along, near - slack_m)) - 1)
        high = int(np.searchsorted(along, near + slack_m)) + 1
        a, e, m = begins[low:high], edges[low:high], np.maximum(lengths[low:high], 1e-9)
        if not len(a):
            break
        # No further along each edge than is near.
        least, most = ((near + s - along[low : low + len(a)]) / m for s in (-slack_m, slack_m))
        part = np.clip(
            np.clip(((here[i] - a) * e).sum(axis=1) / square[low:high], least, most), 0.0, 1.0
        )
        away = np.hypot(*(a + part[:, None] * e - here[i]).T)
        if away.min() > beside_m:
            break
        at = (along[low : low + len(a)] + part * m)[away <= away.min() + 1.0]
        places.append(float(at[np.abs(at - near).argmin()]))
    return places


__all__ = [
    "Aside",
    "alternative",
    "attempt",
    "carried",
    "cut_short",
    "longer",
    "stopped_improving",
    "tries",
    "way_on",
    "why_stopped",
]
