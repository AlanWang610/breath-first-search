"""The accepted-road set as tuning evidence (scope 6.2, 7.1).

Scope 7.1 fits the six parameters against "the user's manual GPX edits ... and the
accepted-road set from history". `preferences.pairs_from_history` turns two candidate lines
into a pair when one uses clearly more of the runner's roads than the other; this module
finds the lines. One is what they ran, a few kilometres at a time. The others are what the
router would have drawn between the same two points.

**Evidence, never an answer.** These pairs exist for the length of one `longrun tune` run.
They are never written to a pair file or the label ledger, they carry the source `history`
and no labeler, and ADR 0051's gates count and hold out only what the runner answered
themselves (ADR 0073). A run says a road was acceptable on that day. It does not say the
runner saw the alternative and turned it down, and only a person can say that.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from longrun.core.geo.gpx import haversine_m
from longrun.core.models.geometry import Pin
from longrun.core.routing.base import NoRouteError
from longrun.core.routing.graphhopper import (
    MATCH_DETAILS,
    path_to_summary,
    path_way_ids,
    route_body,
    where_asked,
)
from longrun.core.routing.preferences import pairs_from_history
from longrun.core.routing.tuning import PreferencePair, RouteSummary

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Sequence

    from longrun.core.pacing.history import MatchedRun

#: Metres of a run per question. Long enough for the router to have a different answer.
SPAN_M = 3000.0

#: A stretch whose ends are closer than this share of it is a lap or an out-and-back. "What
#: else would get you there" has no useful answer when there is here.
MIN_STRAIGHTNESS = 0.5

#: Routing requests one tuning run may make for this.
MAX_SPANS = 60


def history_pairs(
    runs: Sequence[MatchedRun],
    accepted: frozenset[int],
    router: Any,
    *,
    span_m: float = SPAN_M,
    max_spans: int = MAX_SPANS,
) -> tuple[list[PreferencePair], list[str]]:
    """Pairs where the runner ran the more familiar line, and what was asked to find them."""
    pairs: list[PreferencePair] = []
    asked = unrouted = 0
    details = MATCH_DETAILS
    seen: set[tuple[float, ...]] = set()
    for run in runs:
        if run.classes is None:
            continue
        for first, last in _spans(run, span_m):
            points = run.route.points
            a, b = points[first], points[last]
            # A regular route is one piece of evidence and not one per week it was run.
            ends = tuple(round(v, 3) for v in (a.lat, a.lon, b.lat, b.lon))
            if ends in seen:
                continue
            seen.add(ends)
            if asked >= max_spans:
                break
            asked += 1
            waypoints = [Pin(lat=p.lat, lon=p.lon) for p in (a, b)]
            paths, details = _asked(router, waypoints, details)
            if paths is None:
                unrouted += 1
                continue
            name = f"{run.activity.activity_id}@{a.cum_dist_m / 1000:.0f}km"
            ran = (_span_summary(run, first, last, name), _ways(run.way_ids[first:last]))
            for index, path in enumerate(paths):
                other = path_to_summary(path, f"{name}-router{index}")
                pairs.extend(
                    replace(pair, labeler=None)
                    for pair in pairs_from_history(
                        [ran, (other, _ways(path_way_ids(path)))], accepted
                    )
                    if pair.preferred == "a"
                )
    notes = [f"{len(pairs)} pair(s) of evidence from {asked} stretch(es) of your own runs"]
    if unrouted:
        notes.append(f"{unrouted} stretch(es) had no route between their ends")
    return pairs, notes


def _asked(
    router: Any, waypoints: list[Pin], details: tuple[str, ...]
) -> tuple[list[dict[str, Any]] | None, tuple[str, ...]]:
    """The router's lines, or `None`, and the details to ask the next stretch for.

    A graph built without `lts` refuses a request that names it, in the words of a missing
    route. So a refusal is asked again without it, and an answer then is a fact of the graph.
    """
    plain = tuple(detail for detail in details if detail != "lts")
    for wanted in dict.fromkeys((details, plain)):
        try:
            body = route_body(waypoints, alternatives=3, details=wanted)
            return where_asked(router.paths, body, waypoints), wanted
        except NoRouteError:
            continue
    return None, details


def _spans(run: MatchedRun, span_m: float) -> list[tuple[int, int]]:
    points = run.route.points
    found: list[tuple[int, int]] = []
    first = 0
    for index, point in enumerate(points):
        length = point.cum_dist_m - points[first].cum_dist_m
        if length < span_m:
            continue
        crow = haversine_m(points[first].lat, points[first].lon, point.lat, point.lon)
        if crow >= MIN_STRAIGHTNESS * length:
            found.append((first, index))
        first = index
    return found


def _span_summary(run: MatchedRun, first: int, last: int, name: str) -> RouteSummary:
    assert run.classes is not None
    points = run.route.points
    return RouteSummary.from_ways(
        name,
        [
            (run.classes[i], points[i + 1].cum_dist_m - points[i].cum_dist_m)
            for i in range(first, last)
        ],
    )


def _ways(ids: Sequence[int | None]) -> frozenset[int]:
    return frozenset(way for way in ids if way is not None)


__all__ = ["MAX_SPANS", "MIN_STRAIGHTNESS", "SPAN_M", "history_pairs"]
