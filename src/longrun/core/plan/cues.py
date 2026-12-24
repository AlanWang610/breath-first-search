"""The turns of the line a plan holds (scope 7.2, 9).

Asked for once, about the *final* line, by matching it to the graph - rather than kept from
the request that drew it. A plan's line is drawn, matched, rerouted up to five times and
sometimes edited, and turns taken from any earlier version of it describe a street the runner
is not on. Until M34 nothing asked at all, so every sheet said the turns "were not requested"
and named a flag that did not exist.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from longrun.core.data.cache import CacheMiss
from longrun.core.models.context import BudgetExceeded
from longrun.core.models.geometry import Route
from longrun.core.models.routing import NO_ROUTER, Cue, CueSheet
from longrun.core.plan.diff import place_along
from longrun.core.routing.base import NoRouteError, RouterUnavailable


@runtime_checkable
class CueSource(Protocol):
    """A router that can say what turns a given line makes. Not every router can."""

    def match_cues(self, track: Route) -> CueSheet: ...


def cues_for(route: Route, router: object | None) -> CueSheet:
    """The turns along `route`, or why there are none. Never raises for a missing answer.

    A cue sheet is the last thing a finished plan needs and never a reason to lose the plan,
    so a router that is down, a spent budget and a replay with no recording each become the
    sheet's reason.
    """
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
    matched_m = max((cue.cum_dist_m for cue in sheet.cues), default=0.0)
    return sheet.model_copy(
        update={
            "cues": _along(route, sheet.cues, matched_m),
            "frame_shift_m": abs(route.length_m - matched_m),
        }
    )


def _along(route: Route, cues: list[Cue], matched_m: float) -> list[Cue]:
    """Each cue at its distance along the plan's own line.

    The router measured them along the line it matched, which differs by metres that add up
    over 100 km. Every cue is a place, so it is looked up; one the line does not pass keeps
    its share of the way along.
    """
    scale = route.length_m / matched_m if matched_m else 1.0
    out: list[Cue] = []
    for cue in cues:
        near = cue.cum_dist_m * scale
        found = place_along(route, cue.lat, cue.lon, near)
        at = near if found is None or abs(found - near) > _SEARCH_M else found
        out.append(
            cue.model_copy(update={"cum_dist_m": max(at, out[-1].cum_dist_m if out else 0.0)})
        )
    return out


#: Further than this from where it is expected, the same place is another lap of the line.
_SEARCH_M = 250.0


__all__ = ["CueSource", "cues_for"]
