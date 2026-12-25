"""What the loop tried on a flagged segment, kept for the sheet (scope 8.1 step 6, 9).

The loop scores up to three alternatives per round, adopts at most one, and until M34 dropped
the rest: a sheet could say a flag survived, but not whether anything had been tried on it,
and scope 9 asks for the alternatives as dashed lines. `attempt` records a round while both
scorings are in hand, and `carried` keeps the earlier records on the line as later rounds
move it, so every stretch in the stored plan is measured along the line that plan holds.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.measurement import Flag, ScorerResult
from longrun.core.models.plan import Alternative, Attempt
from longrun.core.plan.diff import not_compared, place_along, route_diff, score_deltas

#: `A` is always the line that was kept.
_LETTERS = "BCDEFGHIJKLMNOPQRSTUVWXYZ"

#: A scored line: the loop's label for it, the line, and its results.
Scored = tuple[str, Route, Sequence[ScorerResult]]


def alternative(option: str, kept: Scored, other: Scored) -> Alternative | None:
    """`other` as an option beside `kept`, or `None` when it is the same line."""
    _, line, results = kept
    label, route, theirs = other
    points = _stretch(route, line)
    if not points:
        return None
    return Alternative(
        option=option,
        label=label,
        points=points,
        length_delta_m=route.length_m - line.length_m,
        score_deltas=score_deltas(results, theirs),
        not_compared=not_compared(results, theirs),
    )


def attempt(
    *,
    round: int,
    segment_id: str,
    span: tuple[float, float],
    kept: Scored,
    passed_over: Sequence[Scored] = (),
    flag: Flag | None = None,
    too_long: bool = False,
) -> Attempt:
    """One round's record, measured along the line that was kept.

    `span` is the flagged stretch on the line as it was. When an alternative was adopted the
    stretch is the one that replaced it, since the flagged ground may be off the line now.
    `too_long`: the first of `passed_over` was better, and set aside for its length.
    """
    options: list[Alternative] = []
    for each in passed_over:
        option = alternative(_LETTERS[len(options)], kept, each)
        if option is not None:
            options.append(option)
    # A router that hands back the line it was asked to improve on has offered nothing.
    outcome: Literal["rerouted", "kept", "too_long", "no_alternative"]
    outcome = "no_alternative" if not options else "too_long" if too_long else "kept"
    start, end = span
    if kept[0] != "original":
        outcome = "rerouted"
        original = next((line for label, line, _ in passed_over if label == "original"), None)
        moved = route_diff(kept[1], original).spans if original is not None else []
        if moved:
            start, end = moved[0].start_m, moved[-1].end_m
    return Attempt(
        round=round,
        segment_id=segment_id,
        start_m=start,
        end_m=end,
        scorer=flag.scorer if flag else None,
        reason_code=flag.reason_code if flag else None,
        outcome=outcome,
        kept=kept[0],
        options=options,
    )


def carried(attempts: Sequence[Attempt], before: Route, after: Route) -> list[Attempt]:
    """`attempts` measured along `before`, measured along `after` instead.

    A stretch runs from the first of its points the new line still passes to the last. When
    it passes none of them the ground is gone, and the attempt says so with `None` rather
    than pointing somewhere else.
    """
    drift = after.length_m - before.length_m
    out = []
    for each in attempts:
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
    """The part of `route` that leaves `kept`, from the first parting to the last joining."""
    spans = route_diff(route, kept).spans
    if not spans:
        return []
    start, end = spans[0].start_m, spans[-1].end_m
    return [(p.lat, p.lon) for p in route.points if start <= p.cum_dist_m <= end]


__all__ = ["alternative", "attempt", "carried"]
