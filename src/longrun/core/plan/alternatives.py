"""Other ways past one stretch of a stored plan, scored (scope 8.4, 10.3).

Scope 10.3 draws "alternatives as dashed lines with score deltas" and lets a runner "click a
flagged segment -> choose an alternative". The loop proposes and settles alternatives while
it plans; this is the same question asked afterwards, about a stretch the runner points at.

**Only the stretch is sent to the router.** The loop hands `Router.alternatives` the whole
route, which pins the ends of the detour with via points - and GraphHopper will not combine
its alternatives algorithm with via points, so it answers once. A route cut at the pins has
two points and gets up to `k` answers, and everything outside the cut is the stored line to
the metre: its vias, its locks and its elevations are not re-asked.

**A delta is this line's scoring against the stored line's, both measured now.** The stored
results are not the baseline: they may be days old and were matched to the graph by the
router, so subtracting them would report the weather and the matching as the alternative's
doing. The candidates are scored exactly as `edits.splice` plus `rescore_plan` will score the
one that is chosen.

Nothing here chooses. The better line by the tier key is marked, and the runner picks.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from longrun.core.geo.gpx import normalize
from longrun.core.models.geometry import Route
from longrun.core.models.measurement import Tier
from longrun.core.plan.arbitrate import Candidate, score_candidate
from longrun.core.plan.edits import avoid_areas, carrier, scored_at, splice
from longrun.core.plan.refresh import rescore_plan
from longrun.core.routing.detour import DETOUR_MARGIN_M, index_at_distance
from longrun.core.scorers.registry import SCORERS

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.plan import Plan
    from longrun.core.routing.base import Router

#: How many lines to ask the router for. Scope 7.1's own default.
DEFAULT_K = 3

#: How far a candidate must leave the stored line before it counts as another way. Under a
#: street's width, so the far pavement is not an alternative and the parallel street is.
DIVERGES_M = 10.0


class TierDelta(BaseModel):
    """One tier's change: the alternative minus the line as it stands. Negative is better."""

    tier: int
    hard: int = 0
    severity: float = 0.0


class ScoredAlternative(BaseModel):
    """One other way past the stretch, and what taking it would change."""

    #: "B", "C", ... - "A" is always the line as it stands.
    option: str
    #: The stretch of the *stored* line this replaces: what `edits.splice` takes.
    start_m: float
    end_m: float
    #: The replacement only, as (lat, lon).
    points: list[tuple[float, float]]
    length_delta_m: float
    tiers: list[TierDelta] = Field(default_factory=list)
    #: Per scorer, in words: `result_diff`'s own lines for the scorers whose flags moved.
    changes: list[str] = Field(default_factory=list)
    #: Whether the tier key (scope 8.4) puts it ahead of the line as it stands.
    better: bool = False


class StretchAlternatives(BaseModel):
    """What was found for one stretch, or why nothing was."""

    plan_id: str
    #: `line_digest` of the line these were found for; another line makes them stale.
    line: str
    start_m: float
    end_m: float
    options: list[ScoredAlternative] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class StretchLine:
    """A candidate cut down to where it differs."""

    start_m: float
    end_m: float
    points: list[tuple[float, float]]


def line_digest(route: Route) -> str:
    """A fingerprint of the line itself, so stored alternatives can tell they are stale."""
    text = ";".join(f"{p.lat:.6f},{p.lon:.6f}" for p in route.points)
    return hashlib.sha256(text.encode("ascii")).hexdigest()[:16]


def stretch_of(route: Route, start_m: float, end_m: float) -> tuple[Route, float]:
    """The route cut at the detour pins either side of a stretch, and where the cut begins."""
    first = index_at_distance(route, start_m - DETOUR_MARGIN_M)
    last = max(first + 1, index_at_distance(route, end_m + DETOUR_MARGIN_M))
    points = route.points[first : last + 1]
    cut = [(p.lat, p.lon, p.ele_m) for p in points]
    return Route(id=route.id, points=normalize(cut)), points[0].cum_dist_m


def propose(
    stored: Plan, start_m: float, end_m: float, router: Router, *, k: int = DEFAULT_K
) -> list[StretchLine]:
    """Up to `k` other lines past `start_m`-`end_m`, drawn with the plan's own vector.

    The avoid areas are the ones a redraw would use, so an area the runner drew still holds.
    """
    if end_m <= start_m:
        raise ValueError("a stretch must have positive length")
    if start_m >= stored.route.length_m:
        raise ValueError(
            f"the stretch starts at {start_m:.0f} m of a {stored.route.length_m:.0f} m route"
        )
    pad = carrier(stored)
    cut, offset_m = stretch_of(stored.route, start_m, end_m)
    found = router.alternatives(
        cut,
        (start_m - offset_m, min(end_m - offset_m, cut.length_m)),
        k=k,
        avoid_polygons=avoid_areas(pad) or None,
        custom_model=pad.policy.custom_model,
    )
    out: list[StretchLine] = []
    for candidate in found:
        line = _where_it_differs(cut, candidate, offset_m, stored.route.length_m)
        if line is not None and all(line.points != other.points for other in out):
            out.append(line)
    return out


def _where_it_differs(
    cut: Route, candidate: Route, offset_m: float, total_m: float
) -> StretchLine | None:
    """The part of `candidate` that is not the stored line, or `None` when all of it is.

    Trimmed because choosing one locks what it replaces and leaves it unmeasured until
    something samples it, and 250 m of unchanged street at each end deserves neither.
    """
    import shapely
    from pyproj import CRS

    from longrun.core.geo.projections import transformer_to, utm_epsg

    origin = cut.points[0]
    project = transformer_to(CRS.from_epsg(utm_epsg(origin.lat, origin.lon)))
    xs, ys = project.transform([p.lon for p in cut.points], [p.lat for p in cut.points])
    stored = shapely.linestrings(xs, ys)
    xs, ys = project.transform([p.lon for p in candidate.points], [p.lat for p in candidate.points])
    points = shapely.points(xs, ys)
    away = [i for i, d in enumerate(shapely.distance(points, stored)) if d > DIVERGES_M]
    if not away:
        return None
    first, last = max(0, away[0] - 1), min(len(candidate.points) - 1, away[-1] + 1)
    scale = cut.length_m / stored.length
    leaves = offset_m + shapely.line_locate_point(stored, points[first]) * scale
    joins = offset_m + shapely.line_locate_point(stored, points[last]) * scale
    if joins <= leaves:
        # An out-and-back passes one place twice and the nearest-point answer can name the
        # wrong pass. The whole cut is still a true statement of what the candidate replaces.
        first, last = 0, len(candidate.points) - 1
        leaves, joins = offset_m, offset_m + cut.length_m
    # A splice keeps the route's own first and last points, so a stretch that reaches an end
    # stops a step short of it.
    return StretchLine(
        start_m=max(0.5, float(leaves)),
        end_m=min(total_m - 0.5, float(joins)),
        points=[(p.lat, p.lon) for p in candidate.points[first : last + 1]],
    )


def score_alternatives(
    stored: Plan,
    start_m: float,
    end_m: float,
    lines: Sequence[StretchLine],
    context: Callable[[Route], AbstractContextManager[ScorerContext]],
    *,
    router: object | None = None,
    report: Callable[[str], None] = lambda _message: None,
) -> StretchAlternatives:
    """Score each line in place of the stretch, against the stored line scored the same way.

    `context` opens a scoring context for one line. One each rather than one for all, because
    the latency budget lives on the context: the third candidate must not report fewer flags
    for having run out of the first one's time. A pass that does run out is dropped and
    named, since a scorer that never ran would read as a scorer with nothing to flag.

    `router` says which ways each line is on. The stored line knows its own; a line scored
    without them would have no traffic stress to compare.
    """
    found = StretchAlternatives(
        plan_id=stored.id, line=line_digest(stored.route), start_m=start_m, end_m=end_m
    )
    if not lines:
        found.notes.append("the router has no other way past this stretch")
        return found

    report("scoring the line as it stands")
    as_is, cut_short = _pass(stored, stored.route, context, router)
    if cut_short:
        found.notes.append(f"nothing to compare against: {cut_short}")
        return found
    baseline = _candidate(as_is)
    # Scored now with less than the plan was scored with, two lines come out equal because
    # neither was looked at, and "scores the same" would be the wrong half of the truth.
    if lost := _sources(stored) - _sources(as_is):
        found.notes.append(
            f"compared without {', '.join(sorted(lost))}, which the plan was scored with: "
            "a difference only they would show is not in these numbers"
        )

    for index, line in enumerate(lines):
        option = chr(ord("B") + index)
        report(f"scoring alternative {option}")
        replacement = Route(
            id="alternative", points=normalize([(lat, lon, None) for lat, lon in line.points])
        )
        spliced = splice(stored.route, line.start_m, line.end_m, replacement)
        plan, cut_short = _pass(stored, spliced, context, router)
        if cut_short:
            found.notes.append(f"{option} was not compared: {cut_short}")
            continue
        candidate = _candidate(plan)
        found.options.append(
            ScoredAlternative(
                option=option,
                start_m=line.start_m,
                end_m=line.end_m,
                points=line.points,
                length_delta_m=round(plan.route.length_m - as_is.route.length_m, 1),
                tiers=_tier_deltas(baseline, candidate),
                changes=_changes(as_is, plan),
                better=candidate.tier_key() < baseline.tier_key(),
            )
        )
    return found


def _pass(
    stored: Plan,
    route: Route,
    context: Callable[[Route], AbstractContextManager[ScorerContext]],
    router: object | None,
) -> tuple[Plan, str | None]:
    """One full scoring of `route` as this plan's line, and why it stopped if it did."""
    with context(route) as ctx:
        scored = rescore_plan(
            stored,
            ctx,
            start_at=scored_at(stored),
            route=route,
            only=set(SCORERS),
            router=router,
        ).plan
    stopped = [n for n in scored.manifest.degradation if n.startswith("stopped scoring")]
    return scored, stopped[0] if stopped else None


def _sources(plan: Plan) -> set[str]:
    return {entry.source for entry in plan.coverage.checked()}


def _candidate(plan: Plan) -> Candidate:
    return score_candidate("line", plan.results, plan.segments, plan.route.length_m)


def _tier_deltas(before: Candidate, after: Candidate) -> list[TierDelta]:
    return [
        TierDelta(
            tier=int(tier),
            hard=after.tiers[int(tier)].hard_count - before.tiers[int(tier)].hard_count,
            severity=round(
                after.tiers[int(tier)].weighted_sum - before.tiers[int(tier)].weighted_sum, 3
            ),
        )
        for tier in Tier
    ]


def _changes(before: Plan, after: Plan) -> list[str]:
    from longrun.core.plan.diff import result_diff

    return [delta.line() for delta in result_diff(before.results, after.results).moved]


__all__ = [
    "DEFAULT_K",
    "DIVERGES_M",
    "ScoredAlternative",
    "StretchAlternatives",
    "StretchLine",
    "TierDelta",
    "line_digest",
    "propose",
    "score_alternatives",
    "stretch_of",
]
