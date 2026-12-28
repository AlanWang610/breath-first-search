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
from collections.abc import Callable, Collection, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from longrun.core.geo.gpx import normalize
from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.measurement import ScorerResult, Tier
from longrun.core.plan.arbitrate import (
    Candidate,
    deltas,
    gains,
    ground_to_say_m,
    score_candidate,
)
from longrun.core.plan.avoided import open_if_shut, past_a_via
from longrun.core.plan.edits import avoid_areas, carrier, scored_at, splice
from longrun.core.plan.refresh import rescore_plan, unreached
from longrun.core.plan.warnings import STOPPED_SAID
from longrun.core.plan.weighting import weights_said
from longrun.core.routing.avoid import not_honoured
from longrun.core.routing.base import NoRouteError
from longrun.core.routing.detour import DETOUR_MARGIN_M, index_at_distance
from longrun.core.scorers.evidence import unanswered
from longrun.core.scorers.kept import renewed, went_silent
from longrun.core.scorers.registry import SCORERS, closure

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.plan import Plan
    from longrun.core.models.profile import PreferenceProfile
    from longrun.core.routing.base import Router

#: How many lines to ask the router for. Scope 7.1's own default.
DEFAULT_K = 3

#: How far a candidate must leave the stored line before it counts as another way. Under a
#: street's width, so the far pavement is not an alternative and the parallel street is.
DIVERGES_M = 10.0

#: Scorers that measure and never flag. A delta is a difference of flags, so none of these can
#: move one, and the last two are a quarter of the time a 20 km line takes to score.
#: `tests/unit/test_alternatives.py` holds each to never making a flag.
NEVER_FLAG = frozenset(
    {"services_along", "microclimate", "air_quality", "crew_points", "start_time_optimizer"}
)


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
    #: `Alternative.hard_ground_delta_m`: metres that no count of flags says.
    hard_ground_delta_m: float = 0.0
    #: Per scorer, in words: `result_diff`'s own lines for the scorers whose flags moved.
    changes: list[str] = Field(default_factory=list)
    #: Whether something measured is for it, by the tiers of scope 8.4 (`arbitrate.gains`).
    better: bool = False
    #: Scorers and feeds time ran out before, on either line: not in the numbers above, and
    #: while there are any the option is never marked better.
    without: list[str] = Field(default_factory=list)
    #: What taking it would undo of what the runner asked for: a point it no longer goes by. Such
    #: a line is never marked better, since no scorer knows what the runner wanted there.
    against: str | None = None

    @property
    def verdict(self) -> str:
        partly = f"was compared without {', '.join(self.without)}" if self.without else None
        if self.against:
            said = f"goes against what you asked for: {self.against}"
            return f"{said}; {partly}" if partly else said
        if partly:
            return partly
        return "scores better" if self.better else "scores no better"


class StretchAlternatives(BaseModel):
    """What was found for one stretch, or why nothing was."""

    plan_id: str
    #: `line_digest` of the line these were found for; another line makes them stale.
    line: str
    #: The start and the profile they were scored with. Another hour is another set of deltas.
    start_at: datetime | None = None
    profile: str | None = None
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
    #: What putting it in would undo of what the runner asked for (`past_a_via`).
    against: str | None = None


def line_digest(route: Route) -> str:
    """A fingerprint of the line itself, so stored alternatives can tell they are stale."""
    text = ";".join(f"{p.lat:.6f},{p.lon:.6f}" for p in route.points)
    return hashlib.sha256(text.encode("ascii")).hexdigest()[:16]


def profile_digest(profile: PreferenceProfile) -> str:
    return hashlib.sha256(profile.model_dump_json().encode("utf-8")).hexdigest()[:16]


def stale(found: StretchAlternatives, plan: Plan) -> str | None:
    """Why what was found is no longer about `plan` as it stands, or `None` while it is."""
    if found.line != line_digest(plan.route):
        return "the line has changed since these were found"
    if found.start_at != scored_at(plan):
        return "the start has moved since these were scored"
    if found.profile is not None and found.profile != profile_digest(plan.profile):
        return "the preferences the plan is scored with have changed since these were scored"
    return None


def stretch_of(route: Route, start_m: float, end_m: float) -> tuple[Route, float]:
    """The route cut at the detour pins either side of a stretch, and where the cut begins."""
    first = index_at_distance(route, start_m - DETOUR_MARGIN_M)
    last = max(first + 1, index_at_distance(route, end_m + DETOUR_MARGIN_M))
    points = route.points[first : last + 1]
    cut = [(p.lat, p.lon, p.ele_m) for p in points]
    return Route(id=route.id, points=normalize(cut)), points[0].cum_dist_m


def propose(
    stored: Plan,
    start_m: float,
    end_m: float,
    router: Router,
    *,
    k: int = DEFAULT_K,
    ctx: ScorerContext | None = None,
    report: Callable[[str], object] = lambda _message: None,
) -> list[StretchLine]:
    """Up to `k` other lines past `start_m`-`end_m`, drawn with the plan's own vector.

    The avoid areas are the ones a redraw would use, so an area the runner drew still holds, and
    a street they named is looked up in `ctx` and stayed off. One that shuts in a point of the
    run is opened near it, as it is for the line itself (`open_if_shut`), and never further: the
    line there is stands when nothing else stays off the street. `report` is told of a name that
    could not be kept off, and of a street that was opened.
    """
    if end_m <= start_m:
        raise ValueError("a stretch must have positive length")
    if start_m >= stored.route.length_m:
        raise ValueError(
            f"the stretch starts at {start_m:.0f} m of a {stored.route.length_m:.0f} m route"
        )
    pad = carrier(stored, ctx)
    cut, offset_m = stretch_of(stored.route, start_m, end_m)
    ends = [LatLon(lat=p.lat, lon=p.lon) for p in (cut.points[0], cut.points[-1])]
    for name in stored.request.avoid_names:
        if text := not_honoured(name, pad.policy):
            report(text)

    def others(areas: list[dict[str, Any]] | None) -> list[Route]:
        drawn = router.alternatives(
            cut,
            (start_m - offset_m, min(end_m - offset_m, cut.length_m)),
            k=k,
            avoid_polygons=areas,
            custom_model=pad.policy.costing(),
        )
        if not drawn:
            raise NoRouteError(ends[0], ends[1])
        return drawn

    request = stored.request
    points = [p for p in (request.start, *request.via, request.end) if p is not None]
    kept = pad.policy.model_copy(update={"avoid_polygons": avoid_areas(pad)})
    try:
        found, policy = open_if_shut(kept, points or ends, others, all_along=False)
    except NoRouteError:
        return []
    if policy.opened:
        report(policy.opened)
    out: list[StretchLine] = []
    for candidate in found:
        line = _where_it_differs(cut, candidate, offset_m, stored.route.length_m)
        if line is None or any(line.points == other.points for other in out):
            continue
        # The cut has two ends and no via, so nothing keeps the router to one inside it.
        way = Route(id="way", points=normalize([(*p, None) for p in line.points]))
        against = past_a_via(stored.route, line.start_m, line.end_m, way, request.via)
        out.append(replace(line, against=against))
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

    `context` gives the scoring context for one line, with the whole latency budget ahead of it:
    the third candidate must not report fewer flags for having run out of the first one's time.
    A scorer that ran out of time on either line is left out of that comparison and named, since
    one that never ran would read as one with nothing to flag; and a comparison with any left out
    marks no line as the better one.

    `report` is told of each line as it is scored: a long one is half a minute's work.

    `router` says which ways each line is on. The stored line knows its own; a line scored
    without them would have no traffic stress to compare.
    """
    found = StretchAlternatives(
        plan_id=stored.id,
        line=line_digest(stored.route),
        start_at=scored_at(stored),
        profile=profile_digest(stored.profile),
        start_m=start_m,
        end_m=end_m,
    )
    if not lines:
        found.notes.append("the router has no other way past this stretch")
        return found

    report("scoring the line as it stands")
    as_is = _pass(stored, stored.route, context, router)
    compared = closure(set(SCORERS) - NEVER_FLAG)
    late = unreached(as_is) - NEVER_FLAG
    if compared <= late:
        found.notes.append(f"nothing to compare against: {_ran_out(as_is)}")
        return found
    # Scored now with less than the plan was scored with, two lines come out equal because
    # neither was looked at, and "scores the same" would be the wrong half of the truth.
    if lost := _sources(stored) - _sources(as_is) - late:
        found.notes.append(
            f"compared without {', '.join(sorted(lost))}, which the plan was scored with: "
            "a difference only they would show is not in these numbers"
        )

    seen: list[Sequence[ScorerResult]] = []
    for index, line in enumerate(lines):
        option = chr(ord("B") + index)
        report(f"scoring alternative {option}")
        replacement = Route(
            id="alternative", points=normalize([(lat, lon, None) for lat, lon in line.points])
        )
        spliced = splice(stored.route, line.start_m, line.end_m, replacement)
        plan = _pass(stored, spliced, context, router)
        old = _one_sided(as_is, plan)
        without = late | ((unreached(plan) | old) - NEVER_FLAG)
        if compared <= without:
            found.notes.append(f"{option} was not compared: {_ran_out(plan)}")
            continue
        if without:
            found.notes.append(
                f"{option} was compared without {', '.join(sorted(without))}: "
                + (
                    "they could not be scored again here"
                    if old - late - unreached(plan) - NEVER_FLAG
                    else "time ran out before them"
                )
                + ", so what they would flag is not in its numbers"
            )
        baseline = _candidate(as_is, without)
        candidate = _candidate(plan, without, baseline)
        seen += [baseline.results, candidate.results]
        found.options.append(
            ScoredAlternative(
                option=option,
                start_m=line.start_m,
                end_m=line.end_m,
                points=line.points,
                length_delta_m=round(plan.route.length_m - as_is.route.length_m, 1),
                tiers=_tier_deltas(baseline, candidate),
                hard_ground_delta_m=round(ground_to_say_m(candidate, baseline), 1),
                changes=[
                    *_changes(as_is, plan, without),
                    *(each.line() for each in deltas(candidate, baseline) if each.turns),
                ],
                better=not (without or line.against) and gains(candidate, baseline),
                without=sorted(without),
                against=line.against,
            )
        )
        made = found.options[-1]
        report(f"{option} is {made.length_delta_m / 1000:+.2f} km and {made.verdict}")
    if weighed := weights_said(*seen):
        found.notes.append(weighed)
    return found


def _pass(
    stored: Plan,
    route: Route,
    context: Callable[[Route], AbstractContextManager[ScorerContext]],
    router: object | None,
) -> Plan:
    """`route` as this plan's line, scored by everything that can flag it."""
    with context(route) as ctx:
        return rescore_plan(
            stored,
            ctx,
            start_at=scored_at(stored),
            route=route,
            only=closure(set(SCORERS) - NEVER_FLAG),
            router=router,
        ).plan


def _stopped(text: str) -> bool:
    return text.lower().startswith(STOPPED_SAID)


def _ran_out(plan: Plan) -> str:
    # On the warnings, and a note on a plan stored before it was one.
    said = (*plan.warnings, *plan.manifest.degradation)
    return next(
        (f"{text[:1].lower()}{text[1:].rstrip('.')}" for text in said if _stopped(text)),
        "time ran out" if unreached(plan) else "nothing here could score it again",
    )


def _sources(plan: Plan) -> set[str]:
    return {entry.source for entry in plan.coverage.checked()}


def _one_sided(as_is: Plan, option: Plan) -> set[str]:
    """The scorers that did not look at both lines, whose silence on one would read as clear.

    A result kept from the stored plan covers the old line and not the way past it (ADR 0092),
    and one with nothing to read on the way past found nothing there either. One that read less
    of the way past than of the line there is (`evidence.unanswered`) is no comparison to mark a
    line as better by.
    """
    here = {r.name: r for r in as_is.results}
    there = {r.name: r for r in option.results}
    return set(unanswered(as_is, option)) | {
        name
        for name in here.keys() | there.keys()
        if any(r is not None and r.not_renewed for r in (here.get(name), there.get(name)))
        or renewed(here.get(name)) != renewed(there.get(name))
        or (
            name in here
            and name in there
            # Either way round: a feed that answered for one line alone is half a comparison.
            and (went_silent(here[name], there[name]) or went_silent(there[name], here[name]))
        )
    }


def _candidate(plan: Plan, without: Collection[str], against: Candidate | None = None) -> Candidate:
    results = [result for result in plan.results if result.name not in without]
    return score_candidate("line", results, plan.segments, plan.route.length_m, plan.route, against)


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


def _changes(before: Plan, after: Plan, without: Collection[str]) -> list[str]:
    from longrun.core.plan.diff import result_diff
    from longrun.core.plan.warnings import by_ferry, closed_to_runners

    def reached(plan: Plan) -> list[ScorerResult]:
        return [result for result in plan.results if result.name not in without]

    moved = [delta.line() for delta in result_diff(reached(before), reached(after)).moved]
    shut = closed_to_runners(reached(after), after.segments)
    return [*shut, *by_ferry(after.cues), *moved]


__all__ = [
    "DEFAULT_K",
    "DIVERGES_M",
    "NEVER_FLAG",
    "ScoredAlternative",
    "StretchAlternatives",
    "StretchLine",
    "TierDelta",
    "line_digest",
    "profile_digest",
    "propose",
    "score_alternatives",
    "stale",
    "stretch_of",
]
