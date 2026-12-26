"""What the loop tried on a flagged segment, kept for the sheet (scope 8.1 step 6, 9).

The loop scores up to three alternatives per round, adopts at most one, and until M34 dropped
the rest: a sheet could say a flag survived, but not whether anything had been tried on it,
and scope 9 asks for the alternatives as dashed lines. `attempt` records a round while both
scorings are in hand, and `carried` keeps the earlier records on the line as later rounds
move it, so every stretch in the stored plan is measured along the line that plan holds.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Literal, NamedTuple

from longrun.core.models.context import (
    DEADLINE_REASON,
    PLAN_MINUTES_MAX,
    PLAN_MINUTES_MIN,
    Budget,
)
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.measurement import Flag, ScorerResult, Tier
from longrun.core.models.plan import Alternative, Attempt
from longrun.core.plan.arbitrate import Candidate, ground_to_say_m
from longrun.core.plan.diff import not_compared, place_along, route_diff, runs, score_deltas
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
    return Alternative(
        option=option,
        label=label,
        points=points,
        length_delta_m=route.length_m - line.length_m,
        score_deltas=score_deltas(results, theirs) if scored else [],
        hard_ground_delta_m=more_m,
        left_for=left_for if scored else None,
        not_compared=not_compared(results, theirs) if scored and not cut else [],
        safety_only=cut,
        aside=None if aside is None else aside.why,
        goes_round=[] if aside is None else aside.goes_round,
    )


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
) -> Attempt:
    """One round's record, measured along the line that was kept.

    `span` is the flagged stretch on the line as it was. When an alternative was adopted the
    stretch is the one that replaced it, since the flagged ground may be off the line now.
    `why` is the scorer and code where no flag says. `aside` is which of `passed_over`, by
    label, were left for their length or for the distance asked for, `weighed` what arbitration
    compared, and `left_for` why a line was left where the scorers do not say it.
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
    outcome: Literal["rerouted", "kept", "too_long", "off_target", "no_alternative"]
    if not options:
        outcome = "no_alternative"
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
        kept=kept[0],
        options=options,
    )


def tries(attempts: Sequence[Attempt]) -> str:
    """How many stretches a plan tried and how many it rerouted. The one count of them, for the
    terminal, the sheet, the page and the notes: each had its own, taken at another moment."""
    done = sum(each.outcome == "rerouted" for each in attempts)
    return f"{len(attempts)} stretch(es) tried, {done} rerouted"


#: Why the rounds ended when the clock ended them, whichever rounds those were.
NO_TIME_SAID = "the time left would not score another candidate"


#: How that is said of a hard flag that still stands.
CUT_SHORT_SAID = "the search for a way round was cut short by the clock"


def stopped_improving(attempts: Sequence[Attempt], why: str) -> str:
    """The note a plan leaves when it stops with stretches still to try."""
    return f"stopped improving after {tries(attempts)}: {why}"


def longer(budget: Budget, *, by_page: bool) -> str:
    """How a runner who would wait gives the search longer, for the end of the note above.

    More time brings more outside calls with it, so it is the same answer where those ran out.
    `by_page` for a plan the page's form could have asked for: a line of the runner's own cannot be
    given there.
    """
    given_min = (budget.latency_budget_s or 0.0) / 60.0
    if not 0 < given_min < PLAN_MINUTES_MAX:
        return ""
    ask = min(PLAN_MINUTES_MAX, max(2.0 * PLAN_MINUTES_MIN, math.ceil(2.0 * given_min)))
    page = ', or "Minutes to search" under More on the page' if by_page else ""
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
    drift = after.length_m - before.length_m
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
        ground = [p for p in before.points if each.start_m <= p.cum_dist_m <= each.end_m]
        start = _first_place(ground, after, drift)
        end = _first_place(ground[::-1], after, drift)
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
    leaves = place_along(before, *option.points[0], tried.start_m)
    joins = place_along(before, *option.points[-1], tried.end_m)
    if leaves is None or joins is None or joins <= leaves:
        return None
    ground = [(p.lat, p.lon) for p in before.points if leaves <= p.cum_dist_m <= joins]
    return None if len(ground) < 2 or runs(after, ground) else "earlier"


def _first_place(ground: Sequence[RoutePoint], after: Route, drift_m: float) -> float | None:
    """Where `after` passes the first of these points it passes at all."""
    for point in ground:
        # A reroute is on one side of this point or the other, so the point is expected
        # either where it was or shifted by everything the reroute added.
        expected = (point.cum_dist_m, point.cum_dist_m + drift_m)
        places = [place_along(after, point.lat, point.lon, near) for near in expected]
        known = [place for place in places if place is not None]
        if known:
            return min(known, key=lambda at: min(abs(at - near) for near in expected))
    return None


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
    return points if apart.spans or len(points) > 1 else []


__all__ = [
    "Aside",
    "alternative",
    "attempt",
    "carried",
    "cut_short",
    "longer",
    "stopped_improving",
    "tries",
    "why_stopped",
]
