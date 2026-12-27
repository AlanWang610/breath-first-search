"""The turns of the line a plan holds (scope 7.2, 9).

Asked for once, about the *final* line, by matching it to the graph - rather than kept from
the request that drew it. A plan's line is drawn, matched, rerouted up to five times and
sometimes edited, and turns taken from any earlier version of it describe a street the runner
is not on. Until M34 nothing asked at all, so every sheet said the turns "were not requested"
and named a flag that did not exist.
"""

from __future__ import annotations

import math
from bisect import bisect_left
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from longrun.core.data.cache import CacheMiss
from longrun.core.models.context import BudgetExceeded
from longrun.core.models.geometry import Route
from longrun.core.models.routing import NO_ROUTER, Cue, CueSheet, flag_ambiguity
from longrun.core.plan.diff import SAME_LINE_M
from longrun.core.plan.unnamed import describe_ways
from longrun.core.routing.base import NoRouteError, RouterUnavailable
from longrun.core.scorers._common import RouteFrame

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.base import LayerStore
    from longrun.core.models.context import Budget


@runtime_checkable
class CueSource(Protocol):
    """A router that can say what turns a given line makes. Not every router can."""

    def match_cues(self, track: Route) -> CueSheet: ...


#: What asking for the turns costs. Kept back from everything a plan does before it asks.
TURN_CALLS = 1


def keep_calls_for_turns(budget: Budget, router: object | None) -> None:
    """Nothing but the turns may spend a plan's last call (ADR 0114). `cues_for` is what spends it,
    and an answer that is held already costs none. The one call there is left, if it is only one,
    is for a line to have turns. It is kept in the pool this router is charged to (ADR 0154)."""
    here = getattr(router, "here", False)
    left = budget.router_calls_left if here else budget.api_calls_left
    kept = TURN_CALLS if isinstance(router, CueSource) and left > TURN_CALLS else 0
    budget.reserve_calls, budget.reserve_router_calls = (0, kept) if here else (kept, 0)


def cues_for(
    route: Route,
    router: object | None,
    layers: LayerStore | None = None,
    budget: Budget | None = None,
) -> CueSheet:
    """The turns along `route`, or why there are none. Never raises for a missing answer.

    A cue sheet is the last thing a finished plan needs and never a reason to lose the plan,
    so a router that is down, a spent budget and a replay with no recording each become the
    sheet's reason. `layers` is where a turn onto a way with no name learns what the way is, and
    `budget` is the one `keep_calls_for_turns` was told to keep a call in.
    """
    if budget is not None:
        budget.reserve_calls = budget.reserve_router_calls = 0
    if router is None:
        return CueSheet(reason=NO_ROUTER)
    if not isinstance(router, CueSource):
        return CueSheet(reason="the configured router gives no turn instructions")
    try:
        sheet = router.match_cues(route)
    except CacheMiss:
        return CueSheet(reason="offline, and no turn instructions are recorded for this line")
    except (RouterUnavailable, NoRouteError, BudgetExceeded) as exc:
        return CueSheet(reason=f"the router could not be asked for turns: {exc}")
    if not sheet.checked:
        return sheet
    kept = _along(route, sheet.cues)
    matched_m = max((cue.cum_dist_m for cue in sheet.cues), default=0.0)
    sheet = sheet.model_copy(
        update={
            "cues": flag_ambiguity(kept),
            "left_out": len(sheet.cues) - len(kept),
            "frame_shift_m": abs(route.length_m - matched_m),
        }
    )
    return describe_ways(route, sheet, layers)


def _along(route: Route, cues: list[Cue]) -> list[Cue]:
    """The cues that are turns of this line, each at its distance along it.

    A cue is a place, so it is looked up on the line rather than scaled onto it. A match does
    not give back the line it was asked about: over 88 km it went 550 m up one street and back,
    and with every cue scaled by the difference in length the runner's sheet was a kilometre
    out from there to the finish (ADR 0090). So each cue is looked for a leg on from the last
    one kept, and one the line does not pass is not one of its turns. Neither is a turn beside
    it at a place where the line runs straight on: that is where the match left or came back.
    """
    line = RouteFrame(route)
    placed: list[tuple[Cue, bool]] = []  # each kept cue, and whether the match strayed beside it
    at = raw = 0.0
    lost = True  # nothing to measure a leg from: at the start, and after a cue was left out
    for cue in cues:
        ahead = [
            mark
            for mark, _ in line.passes(cue.lon, cue.lat, SAME_LINE_M)
            if mark >= at - SAME_LINE_M
        ]
        expected = at + cue.cum_dist_m - raw
        found = min(ahead, key=lambda m: m if lost else abs(m - expected), default=None)
        if found is None or (not lost and abs(found - expected) > _SEARCH_M):
            if placed:
                placed[-1] = (placed[-1][0], True)
            lost = True
            continue
        at, raw = max(found, at), cue.cum_dist_m
        placed.append((cue.model_copy(update={"cum_dist_m": at}), lost and bool(placed)))
        lost = False
    kept = [
        cue
        for cue, strayed in placed
        if not (strayed and cue.sign in _BENDS and _bend_deg(route, cue.cum_dist_m) < _STRAIGHT_DEG)
    ]
    ends = [cue.cum_dist_m for cue in kept[1:]] + [route.length_m]
    return [
        cue.model_copy(update={"distance_m": max(end - cue.cum_dist_m, 0.0)})
        for cue, end in zip(kept, ends, strict=True)
    ]


def _bend_deg(route: Route, at_m: float) -> float:
    """How far the line turns at a distance along it, in degrees."""
    marks = [p.cum_dist_m for p in route.points]
    before, here, after = (
        route.points[min(bisect_left(marks, m), len(marks) - 1)]
        for m in (max(at_m - _BEND_M, 0.0), at_m, at_m + _BEND_M)
    )
    into, out = (
        math.degrees(math.atan2((b.lon - a.lon) * math.cos(math.radians(a.lat)), b.lat - a.lat))
        for a, b in ((before, here), (here, after))
    )
    return abs((out - into + 180.0) % 360.0 - 180.0)


#: Further than this from where it is expected, the same place is another lap of the line.
_SEARCH_M = 250.0

#: How far either side of a place its bend is read over, and how little of one is none.
_BEND_M = 20.0
_STRAIGHT_DEG = 25.0

#: GraphHopper's signs that say the runner changes direction: turns and U-turns, and not a
#: roundabout, a "keep" or an arrival.
_BENDS = frozenset({-98, -8, -3, -2, -1, 1, 2, 3, 8})


__all__ = ["CueSource", "cues_for", "keep_calls_for_turns"]
