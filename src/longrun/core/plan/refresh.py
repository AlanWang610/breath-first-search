"""Re-score a stored plan: against a new date, or across an edit to its line (scope 7.8).

`longrun refresh plan.json` has been advertised in `cli/__init__.py` since the first commit
and did not exist. What did exist was the `refresh_plan` MCP tool, which re-ran all
twenty-one scorers, returned a dict, and wrote nothing anywhere.

A refresh answers *"is this still true today"*. It does not re-route: re-drawing the line
would answer a different question, and the user would get a route they were never shown. So
the geometry is identical by construction, which is why what changed is reported over flags
(`result_diff`) rather than over geometry.

**An edit is the other question, and M11.7 is where it arrives.** Scope 10.3's direct
manipulation changes the line and then "re-runs only the affected scorers", which is the same
partial pass with one thing different: the segmentation moved underneath the results being
carried. Nothing here routes even then - the edited line is *supplied*, by
`core.plan.edits` or by the caller - so the rule that this module never draws a route still
holds. What changes is that a geometry diff of an edit is no longer vacuous, so the delta
carries one, and that carried results are re-keyed onto the new ground (ADR 0032).

Pure of environment and filesystem - the context is passed in - so the CLI command and the
MCP tool are two callers of one function rather than two implementations of one idea.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, time
from typing import Any

from longrun.core.data.base import LayerStore
from longrun.core.data.geocode import lookups_in, with_lookups
from longrun.core.geo.dem import sample_elevation
from longrun.core.geo.unmoved import UNMOVED_M, Piece, unmoved_pieces, within
from longrun.core.models.context import DEADLINE_REASON, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route
from longrun.core.models.plan import Manifest, Plan
from longrun.core.models.routing import REROUTED, CueSheet, RoutingPolicy
from longrun.core.models.verification import CheckResult, VerifyReport
from longrun.core.plan.attempts import carried
from longrun.core.plan.avoided import (
    AVOID_SAID,
    COST_SAID,
    GAVE_WAY_SAID,
    LOST_LOCK_SAID,
    OPENED_SAID,
    STILL_THERE_SAID,
    THROUGH_SAID,
    along_avoided,
    marked_against,
    names_noted,
    on_the_line,
    readings,
    said_of_drawing,
    through_areas,
    with_avoided_check,
)
from longrun.core.plan.buildings import through_buildings
from longrun.core.plan.by_water import water_not_taken
from longrun.core.plan.cues import cues_for, keep_calls_for_turns
from longrun.core.plan.diff import SAME_LINE_M, ResultDiff, RouteDiff, result_diff, route_diff
from longrun.core.plan.edits import distance_along, point_said
from longrun.core.plan.jumps import said_of, still_loose
from longrun.core.plan.lengths import LONGER_SAID, SHORTER_SAID, not_taken
from longrun.core.plan.metrics import PLAN_DETOUR_REASON
from longrun.core.plan.pipeline import ScoredRoute, build_plan, filled_along_roads, score_once
from longrun.core.plan.unverified import sentences, unverified_in
from longrun.core.plan.warnings import (
    closed_first,
    kept_line,
    less_checked,
    made_offline,
    past_day,
    runner_must_know,
    said_of_the_start,
    still_told,
    told_apart,
    with_failed_checks,
)
from longrun.core.plan.ways import on_its_ways, ways_for, with_way_ids
from longrun.core.routing.avoid import READ_AS_SAID, not_near
from longrun.core.scorers.crew_points import with_shown_drives
from longrun.core.scorers.evidence import unanswered
from longrun.core.scorers.freshness import rescore_set
from longrun.core.scorers.registry import SCORERS, closure
from longrun.core.scorers.rests_on import judged_by, out_of_date
from longrun.core.verify.runner import again_for_request


@dataclass(frozen=True)
class RefreshDelta:
    """What a refresh found, in the terms a refresh can actually speak about.

    Deliberately not a route diff. A refresh passes no router, so the line cannot have moved
    and a geometry comparison says "same line" every time - which reads as "nothing changed"
    next to a plan whose trail has just closed.
    """

    rescored: tuple[str, ...] = ()
    carried: tuple[str, ...] = ()
    results: ResultDiff = field(default_factory=ResultDiff)
    residual_before: int = 0
    residual_after: int = 0
    verify_before: str | None = None
    verify_after: str | None = None
    finish_before: datetime | None = None
    finish_after: datetime | None = None
    #: Sources that answered before and did not now, and the other way round.
    stopped_answering: tuple[str, ...] = ()
    started_answering: tuple[str, ...] = ()
    #: Snapshot pins that differ between the stored plan and this pass. The honest place to
    #: report that a *carried* scorer may be stale for a reason the date cannot express: a
    #: rebuilt OSM extract moves `legality` even though legality is time-independent.
    pins_changed: tuple[str, ...] = ()
    #: Where the line moved, when this pass was given an edited one. `None` on a refresh,
    #: and that is the point: ADR 0030 argues a route diff of a refresh is provably vacuous
    #: and worse than useless, because "same line" next to a plan whose trail has just
    #: closed reads as "nothing changed". Across an edit it is the first thing a reader
    #: wants, so it is present exactly when it means something.
    geometry: RouteDiff | None = None
    #: Carried scorers that lost measurements to the edit, as `(scorer, what it lost)`.
    #:
    #: Empty is a real answer and so is absent-from-the-list: a scorer that carried across a
    #: moved segmentation and kept everything is not the same as one nobody carried.
    regrounded: tuple[tuple[str, str], ...] = ()
    #: Scorers that could not be renewed, or not all of them: `(scorer, what was kept and why)`.
    kept: tuple[tuple[str, str], ...] = ()
    #: Scorers a changed floor, preference or note made due, and what changed or that it could
    #: not be applied. Whatever their freshness: none of these is a question of the date.
    judged_again: tuple[tuple[str, str], ...] = ()
    #: What the plan could not settle about its line, as it stands after this pass.
    unverified: tuple[str, ...] = ()
    #: Scorers that had more of an answer before this pass than after it, and kept nothing.
    less_checked: tuple[str, ...] = ()

    @property
    def new_hard_flags(self) -> tuple[str, ...]:
        """Reason codes that hard-flag now and did not before - the reason to run this."""
        return tuple(
            code
            for delta in self.results.scorers
            for code in delta.appeared
            if delta.hard_after > delta.hard_before
        )

    def lines(self) -> list[str]:
        out = [
            f"re-scored {len(self.rescored)}, carried {len(self.carried)}",
            # The kept ones have a line of their own below, with the reason.
            ResultDiff(tuple(d for d in self.results.scorers if d.kept_from is None)).summary(),
        ]
        if self.residual_after != self.residual_before:
            out.append(f"residual flags: {self.residual_before} -> {self.residual_after}")
        if self.verify_after != self.verify_before:
            out.append(f"verification: {self.verify_before} -> {self.verify_after}")
        if self.finish_before and self.finish_after:
            out.append(
                f"finish: {self.finish_before:%Y-%m-%d %H:%M} -> {self.finish_after:%Y-%m-%d %H:%M}"
            )
        out += [f"{scorer}: {why}" for scorer, why in self.judged_again]
        if self.stopped_answering:
            out.append(f"stopped answering: {', '.join(self.stopped_answering)}")
        if self.started_answering:
            out.append(f"started answering: {', '.join(self.started_answering)}")
        if self.pins_changed:
            out.append(
                f"snapshot moved ({', '.join(self.pins_changed)}), so a carried scorer may "
                f"be stale for a reason the date does not express"
            )
        if self.geometry is not None:
            out.append(f"line: {self.geometry.summary()}")
        for scorer, lost in self.regrounded:
            out.append(f"{scorer}: {lost}")
        for scorer, why in self.kept:
            out.append(f"{scorer}: {why}")
        out.extend(self.unverified)
        if self.less_checked:
            out.append(less_checked(self.less_checked, edited=self.geometry is not None))
        return out


@dataclass(frozen=True)
class Refreshed:
    plan: Plan
    delta: RefreshDelta
    #: Scorers and feeds the stored plan has an answer from and this pass had no time to ask.
    cut_short: tuple[str, ...] = ()


def unreached(plan: Plan) -> set[str]:
    """The scorers and feeds a plan has no answer from because its time ran out."""
    return {
        entry.source
        for entry in plan.coverage.entries
        if not entry.checked and DEADLINE_REASON in (entry.reason or "")
    }


def _answered(coverage: CoverageManifest) -> set[str]:
    return {f"{e.source}/{e.kind}" for e in coverage.checked()}


def _measured_at(stored: Plan | ScoredRoute) -> datetime:
    """The planned start the stored results were measured against.

    The ETA vector first, because that is what the scorers were actually handed. The request
    is the fallback, and its `start_time` is optional - `PlanRequest` allows a window
    instead - so midnight stands in rather than the whole refresh failing over a field that
    only matters for saying how stale a carried result is.
    """
    if stored.etas:
        return stored.etas[0]
    if not isinstance(stored, Plan):
        raise ValueError("a pass with no arrivals was measured for no start")
    return datetime.combine(stored.request.date, stored.request.start_time or time.min)


def line_moved(before: Route, after: Route) -> bool:
    """Whether `after` runs over different ground from `before`.

    Compared as lines rather than point by point, because a redraw of an unchanged request
    comes back with a different point count: the stored geometry was matched to the graph and
    the fresh one was not. The quarter points are compared as well, so a loop drawn the other
    way round - every point on the same line, every arrival time different - has moved.
    """
    import numpy as np
    import shapely
    from pyproj import CRS

    from longrun.core.geo.projections import transformer_to, utm_epsg

    if before.points == after.points:
        return False
    if abs(before.length_m - after.length_m) > max(UNMOVED_M, before.length_m * 0.001):
        return True
    origin = before.points[0]
    project = transformer_to(CRS.from_epsg(utm_epsg(origin.lat, origin.lon)))

    def local(route: Route) -> Any:
        xs, ys = project.transform([p.lon for p in route.points], [p.lat for p in route.points])
        return np.column_stack([xs, ys])

    a, b = local(before), local(after)
    line_a, line_b = shapely.linestrings(a), shapely.linestrings(b)
    apart = max(
        float(shapely.distance(shapely.points(a), line_b).max()),
        float(shapely.distance(shapely.points(b), line_a).max()),
    )
    if apart > UNMOVED_M:
        return True
    quarters = np.array([0.0, 0.25, 0.75, 1.0])
    drift = shapely.distance(
        shapely.line_interpolate_point(line_a, quarters, normalized=True),
        shapely.line_interpolate_point(line_b, quarters, normalized=True),
    )
    return bool(drift.max() > SAME_LINE_M)


def affected_scorers(stored: Plan, *, start_at: datetime, route: Route | None = None) -> set[str]:
    """Scope 10.3: "each action re-runs only the affected scorers". Which ones those are.

    * **The line moved**: every scorer. All of them measure the line, and a scorer carried
      across a reroute would report the old street.
    * **Only the hour or the date moved** - the start-time slider: the time-dependent ones,
      which is `freshness.rescore_set()`. Traffic stress and surface did not change.
    * **Neither moved** - a redraw that came back with the same line: none.

    A lock or an unlock never gets this far: it edits the request and measures nothing.
    """
    if route is not None and line_moved(stored.route, route):
        return set(SCORERS)
    return set(rescore_set()) if start_at != _measured_at(stored) else set()


def _judged_again(
    due: dict[str, str], plan: Plan, ctx: ScorerContext
) -> tuple[tuple[str, str], ...]:
    """Each scorer a changed setting made due, and whether the setting reached its answer."""
    after = {result.name: result.judged_by for result in plan.results}
    return tuple(
        (
            name,
            f"re-scored, {why}"
            if after.get(name) == judged_by(name, ctx.profile, ctx.standing)
            else f"{why}, and that is NOT applied here: it could not be scored again",
        )
        for name, why in due.items()
    )


def _cues(stored: Plan, line: Route, router: object | None, ctx: ScorerContext) -> CueSheet:
    """The stored turns while they are still about this line, and new ones when they are not."""
    if route_diff(stored.route, line).same_line:
        return stored.cues
    if router is None:
        return CueSheet(reason=REROUTED)
    return cues_for(line, router, ctx.layers, ctx.budget)


def _metrics(stored: Plan, built: Plan) -> dict[str, Any]:
    """This pass's metrics, with the detour ratio `longrun metrics --router` measured.

    A scoring pass never measures it, so without this a refresh turned a measured ratio into
    "not measured" for a line that had not moved.
    """
    if stored.metrics.get("detour_ratio") is None:
        return built.metrics
    return {
        **built.metrics,
        "shortest_legal_m": stored.metrics.get("shortest_legal_m"),
        "detour_ratio": stored.metrics["detour_ratio"],
        "reasons": [r for r in built.metrics.get("reasons", []) if r != PLAN_DETOUR_REASON],
    }


#: Checks that fail on a scorer's hard flags. The flags are kept, and the check has read them, so
#: it is failed for as long as there is a flag to say why and not a pass longer.
_BY_FLAG = frozenset(
    {"no_illegal_ways", "no_active_closures", "no_dangerous_crossings", "no_weather_warning"}
)


def still_failing(stored: Plan, built: Plan) -> VerifyReport | None:
    """This pass's report, with the failures it could not look at again (ADR 0092).

    A check that failed and now has nothing to read has not been passed, for as long as the
    ground it failed on is on the line. One that passed and has nothing to read is a skip:
    nobody checked it today. The locks are not a question of the day: on the same line, what
    was found of them stands.
    """
    if stored.verify is None or built.verify is None:
        return built.verify
    failed = {check.number: check for check in stored.verify.results if check.status == "failed"}
    moved = stored.route.points != built.route.points
    pieces = unmoved_pieces(stored.route, built.route) if moved else ()
    when = f"{_measured_at(stored):%Y-%m-%d %H:%M}"
    locks = next((c for c in stored.verify.results if c.name == "locks_intact"), None)

    def settled(check: CheckResult) -> CheckResult:
        if check.name == "locks_intact" and locks and not moved and check.status == "skipped":
            return locks
        was = failed.get(check.number)
        if was is None or check.status != "skipped" or was.name in _BY_FLAG:
            return check
        left = _where_it_was(was, stored.route, built.route, pieces) if moved else was
        if left is None:
            return check
        said = left.detail or ""
        if "not checked again" not in said:
            why = f"failed for {when} and not checked again: {check.detail or 'no answer'}"
            said = f"{said}; {why}" if said else why
        return left.model_copy(update={"detail": said})

    return VerifyReport(results=[settled(check) for check in built.verify.results])


def _where_it_was(
    was: CheckResult, before: Route, after: Route, pieces: Sequence[Piece]
) -> CheckResult | None:
    """A failure over points of `before`, as the points of `after` it is still about.

    `None` when the line has left all of them.
    """
    if was.name not in ("on_network", "elevation_sane"):
        return None
    if not was.points:
        # Stored before a failure said which points. It holds while any of the old line does.
        return was if pieces else None
    cum = [point.cum_dist_m for point in after.points]
    points, offenders = [], []
    for old, offender in zip(was.points, was.offenders, strict=False):
        at = before.points[old].cum_dist_m
        if left := within(pieces, (at, at)):
            new = min(bisect_left(cum, left[0][0] - 0.5), len(cum) - 1)
            points.append(new)
            offenders.append(offender.replace(f"point {old}", f"point {new}", 1))
    return was.model_copy(update={"points": points, "offenders": offenders}) if points else None


def standing(stored: Plan | ScoredRoute) -> dict[str, Any]:
    """What `score_once` needs to keep of `stored` whatever it cannot measure again."""
    return {
        "carried": stored.results,
        "carried_as_of": _measured_at(stored),
        "carried_route": stored.route,
        "carried_segments": stored.segments,
    }


def rescore_plan(
    stored: Plan,
    ctx: ScorerContext,
    *,
    start_at: datetime,
    route: Route | None = None,
    only: Collection[str] | None = None,
    manifest: Manifest | None = None,
    resample_elevation: bool = False,
    router: object | None = None,
    policy: RoutingPolicy | None = None,
) -> Refreshed:
    """Re-score the scorers that need it; carry the rest, and say which was which.

    `only=None` means the default set **for the question being asked**, and the two questions
    have different defaults. A refresh asks "is this still true today", so its default is
    `freshness.rescore_set()` - the fourteen time-dependent scorers, and carrying `legality`
    is right because legality did not change overnight. An edit asks "what is this line now",
    and *every* scorer is about the line, so its default is all of them when the line moved
    and fewer when it did not (`affected_scorers`): carrying `segment_hostility` across a
    reroute would report the old street's traffic stress, and re-measuring it for a redraw
    that came back identical would report nothing new.
    A caller wanting fewer says so, and gets a partial pass across the edit (M11.7).

    **What cannot be measured again is kept** (ADR 0092). On ground that has not moved, a scorer
    with no data, no answer or no time leaves its stored result standing, marked with the start
    it was measured for and why it was not renewed, and a check that failed stays failed. On
    ground that has moved there is nothing to keep, and it is not checked. Which is which is
    asked of the ground itself (`geo.unmoved`), so an edit to the middle of a route leaves both
    its ends as they were.

    A caller wanting to report the widening should call `closure()` itself first -
    `run_scorers` refuses an unclosed set rather than expanding one quietly.

    **`route` makes this an edit rather than a refresh.** It is the line as some scope 10.3
    gesture left it, supplied by `core.plan.edits` or by whoever drew it; nothing here
    routes, in either mode. The stored line and its stored segmentation go to `score_once`
    as the grounding for everything carried, so a carried measurement lands on the same
    ground it was taken on or is dropped and reported (ADR 0032).

    **The runner's settings are today's.** `ctx` brings the floors, the place notes and a
    profile, and a scorer whose stored answer rests on one that has changed since is re-run
    whatever `only` says (`scorers.rests_on`): a floor holds on every plan or it is no floor.
    A caller that means to keep the plan's own preferences puts them on the context.

    `router` is only ever asked about an edited line: which ways it is on, and its turns, and
    the crew's drives where the plan had a router. Nothing is routed, and the line stays the
    one it was handed.

    `policy` is what a redrawn line was drawn under, for what the sheet says of the streets it
    was to stay off. Without it the line is the stored one, or that with a stretch replaced, and
    what the stored plan said still holds - except what avoiding them cost, which was of one
    line.

    What `stored.loose` says of a chosen stretch holds until the line no longer jumps there.
    """
    if router is not None and ctx.router is None and stored.had_router:
        ctx.router = router
    given, stored = stored.route, with_way_ids(stored)
    if route is not None and route.points == given.points:
        # The same line, which knows its ways now. Taken for an edited one it was matched again,
        # and cut a segment differently: Portland's flags there were "not checked again".
        route = stored.route
    ctx.drawn = bool(stored.drawn_on_ways) or stored.manifest.drawn_with is not None
    due = out_of_date(stored, ctx.profile, ctx.standing)
    if route is not None and only is None and not line_moved(stored.route, route):
        # The stored line, not the redrawn copy of it: the stored one carries the elevations
        # and is what every measurement about to be carried was taken on.
        only = affected_scorers(stored, start_at=start_at) | set(due)
        route = None
        if not only:
            again = stored if policy is None else with_names(stored, policy, ctx.layers)
            again = checked_for_request(again)
            return Refreshed(plan=again, delta=_unmoved(stored, again))
    edited = route is not None
    # A line somebody drew by its corners has nothing between them, as a supplied one has (repair).
    line = filled_along_roads(route, ctx) if route is not None else stored.route
    if only is None:
        only = set(SCORERS) if edited else rescore_set()
    wanted = closure({*only, *due})
    as_of = _measured_at(stored)
    window = stored.request.start_window
    day = start_at.date() if window is None else window.day_of(start_at)
    request = stored.request.model_copy(
        update={
            "date": day,
            # "Home by nine" is of the day of the run. Left on the old one, a plan refreshed to
            # the next day finished 24 hours late, and one to the day before never could be.
            "time_constraints": stored.request.time_constraints.moved(day - stored.request.date),
            # Never beside a window: `PlanRequest` holds one or the other, `model_copy` does
            # not check, and a stored plan with both could not be opened again. The hour this
            # pass was scored at is `etas[0]`, which is where `edits.scored_at` reads it.
            "start_time": None if window else start_at.time(),
        }
    )

    # A *fresh* manifest, seeded with the stored plan's pins rather than the stored manifest
    # itself. `Manifest.record` is a bare append and `total_elapsed_s` sums, so reusing the
    # stored one accumulates forever and makes scope 6.4's latency budget unmeasurable after
    # the first refresh. The carried scorers' original timings are deliberately left out:
    # `total_elapsed_s` should answer "what did this run cost", and that seven scorers did
    # not run is already reported by `carried_from` on their own results.
    #
    # `drawn_with` is carried for the same reason the pins are: it is what the line *is*, not
    # what this pass cost. Nothing here routes - a refresh keeps the line and an edit is handed
    # one drawn under the plan's own policy - so a fresh manifest without it said "nobody
    # routed this" about a plan drawn with the runner's own fit (ADR 0051).
    manifest = manifest or Manifest(
        snapshot=stored.manifest.snapshot.model_copy(deep=True),
        drawn_with=stored.manifest.drawn_with,
    )
    told = still_told(stored.warnings, stored.manifest.degradation, edited=edited)
    read = stored.avoid_read if policy is None else readings(policy)
    if policy is not None:
        said, notes = said_of_drawing(policy), policy.notes
        unread = [note for note in notes if runner_must_know(note)]
        told = [text for text in told if not _of_a_name(text)]
    else:
        of_the_line = () if edited else _OF_THE_LINE
        still = (OPENED_SAID, READ_AS_SAID, *of_the_line)
        said = [w for w in stored.warnings if w.startswith(still)]
        notes = [n for n in stored.manifest.degradation if n.startswith(AVOID_SAID)]
        notes = [n for n in notes if not runner_must_know(n)]
        if edited:
            # "No street near this run is called that", of one the new stretch runs along.
            on = on_the_line(line, request.avoid_names, ctx.layers)
            told = [text for text in told if not any(not_near(name) in text for name in on)]
        unread = [text for text in told if _of_a_name(text)]
    manifest.degradation.extend([*notes, *ctx.standing.unread])

    ways = ways_for(stored, line, ctx, router, carrying=not wanted >= set(SCORERS))
    if edited:
        line = on_its_ways(stored, line, ways)
        keep_calls_for_turns(ctx.budget, router)
    scored = score_once(
        line,
        request,
        ctx,
        start_at=start_at,
        manifest=manifest,
        only=wanted,
        # The stored plan's own line and its own cut of it. A refresh keeps both, so
        # `map_segments` finds them unchanged and every carried result keeps every
        # measurement it had, whether or not the ways answer today. An edit moves them, and
        # that is the case the map exists for.
        **standing(stored),
        # Terrain does not change between Tuesday and Friday, and reading a DEM this machine
        # may not have would overwrite the stored profile with nulls. See M10.4.
        #
        # Read off `line` rather than `stored.route`, which matters only in edit mode and
        # matters a lot there: the two have different point counts, and `edits.splice` keeps
        # the elevations of the ground it did not touch and leaves the new stretch `None`.
        # So an edit preserves the profile of the untouched two-thirds of a route, and the
        # stretch it replaced is read from the terrain model here (`_heights`).
        elevations=None if resample_elevation else _heights(line, ctx, fill=edited),
        ways=ways,
    )

    loose = still_loose(stored.loose, scored.route, ctx.layers)
    cues = _cues(stored, scored.route, router, ctx)
    if "crew_points" in wanted:
        crewed = with_shown_drives(scored.results, scored.route.length_m, ctx, scored.coverage)
        scored = replace(scored, results=crewed)
    checked = with_avoided_check(scored.verify, scored.route, request, ctx.layers, read, unread)
    scored = replace(scored, verify=checked)
    built = build_plan(
        scored,
        request,
        profile=ctx.profile,
        # The line is still between the places the stored plan looked up.
        coverage=with_lookups(
            scored.coverage, [*lookups_in(stored.coverage), *ctx.budget.looked_up]
        ),
        manifest=manifest,
        # A refresh restates the same plan as of a new date; it does not mint a new one.
        plan_id=stored.id,
        avoid_read=read,
        cues=cues,
        warnings=[
            *past_day(request.date, ctx.made_at, scored.route.points[0], ctx.again_at),
            *made_offline(ctx, scored.results),
            *along_avoided(scored.route, request.avoid_names, ctx.layers, read),
            *through_areas(scored.route, request.avoid_polygons),
            *said_of(loose, scored.route),
            *through_buildings(scored.route, ctx.layers),
            *said,
            *told,
        ],
    )
    plan = built.model_copy(
        # `build_plan` writes what a scoring pass knows and the loop patches the rest
        # back. Nothing patched them here, so a refresh discarded the close calls the loop had
        # recorded and rewrote the stored status.
        update={
            "loose": loose,
            "trade_offs": list(stored.trade_offs),
            # What was tried is history: it is still true, at wherever that ground is now.
            "attempts": marked_against(
                carried(stored.attempts, stored.route, scored.route) if edited else stored.attempts,
                scored.route,
                request,
                ctx.layers,
                read,
            ),
            # A photo is of the ground, and its segment ids are of this line.
            "observations": [] if edited else list(stored.observations),
            "metrics": built.metrics if edited else _metrics(stored, built),
            "status": stored.status,
            "verify": still_failing(stored, built),
        }
    )

    # Of this line and these flags, whatever moved: an edit at km 2 says nothing about a road at
    # km 6 that was left for its length.
    plan.warnings.extend(not_taken(plan.route, plan.results, plan.segments, plan.attempts))
    plan.warnings.extend(water_not_taken(plan.results, plan.attempts))

    if start_at == as_of:
        plan.warnings[:] = closed_first([*said_of_the_start(stored.warnings), *plan.warnings])
        if not edited:  # its reason compares the hours along the line it was picked for
            plan = plan.model_copy(update={"start_choice": stored.start_choice})

    # Nothing is refused here: the runner asked for this line or this day. What they are not told
    # is that it has fewer flags because less of it was looked at. What was kept says so itself.
    kept = {result.name for result in plan.results if result.not_renewed is not None}
    less = tuple(name for name in unanswered(stored, plan) if name not in kept)
    if less:
        plan.warnings.append(less_checked(less, edited=edited))
    # `still_failing` may have put back a failure this pass could not look at again.
    plan = with_failed_checks(plan)

    was, now = _answered(stored.coverage), _answered(plan.coverage)
    pins_before = stored.manifest.snapshot.model_dump()
    pins_after = plan.manifest.snapshot.model_dump()
    delta = RefreshDelta(
        rescored=tuple(r.name for r in plan.results if r.name in wanted and not r.kept),
        carried=tuple(r.name for r in plan.results if r.carried and not r.kept),
        results=result_diff(stored.results, plan.results),
        residual_before=len(stored.residual_flags),
        residual_after=len(plan.residual_flags),
        verify_before=stored.verify.summary() if stored.verify else None,
        verify_after=plan.verify.summary() if plan.verify else None,
        finish_before=stored.finish_time,
        finish_after=plan.finish_time,
        stopped_answering=tuple(sorted(was - now)),
        started_answering=tuple(sorted(now - was)),
        pins_changed=tuple(
            sorted(key for key in pins_before if pins_before[key] != pins_after.get(key))
        ),
        # Only across an edit. ADR 0030: a refresh passes no router, so a route diff of one
        # returns "same line; +0 m" every time - and a reader who sees "same line" beside a
        # plan whose trail has just closed may conclude nothing changed.
        geometry=route_diff(stored.route, plan.route) if edited else None,
        regrounded=tuple(
            (result.name, result.regrounded.describe())
            for result in plan.results
            if result.regrounded is not None and result.regrounded.lost_anything
        ),
        kept=tuple((r.name, why) for r in plan.results if (why := kept_line(r)) is not None),
        judged_again=_judged_again(due, plan, ctx),
        unverified=tuple(sentences(unverified_in(plan))),
        less_checked=less,
    )
    return Refreshed(
        plan=plan, delta=delta, cut_short=tuple(sorted(unreached(plan) - unreached(stored)))
    )


#: What a drawing says of its locks, which the next drawing says again or has no need to.
_HELD_SAID = (GAVE_WAY_SAID, LOST_LOCK_SAID)

#: What holds of a line for as long as it is that line.
_OF_THE_LINE = (COST_SAID, LONGER_SAID, SHORTER_SAID, STILL_THERE_SAID, *_HELD_SAID)


def checked_for_request(plan: Plan) -> Plan:
    """`plan` with the checks that read its request made again, on the line and the hours it has.

    For a change to what is asked that moved nothing: a point added, a lock taken off, a redraw
    that came back with the same line. Such a plan was handed back as it was stored, so a point
    the line passes 646 m from was a point nothing had looked for, and the redraw a success
    (ADR 0118). Nothing is read for these, so there is no surface that has to wait for them.
    """
    said = [t for t in plan.warnings if not t.startswith(GAVE_WAY_SAID) or _gives_way(t, plan)]
    said = [t for t in said if THROUGH_SAID not in t]
    said += through_areas(plan.route, plan.request.avoid_polygons)
    tried = marked_against(plan.attempts, plan.route, plan.request)
    plan = plan.model_copy(update={"warnings": closed_first(said), "attempts": tried})
    if plan.verify is None:
        return plan
    again = again_for_request(plan.verify, plan.route, plan.request, plan.etas)
    noted = names_noted(plan.request.avoid_names, [*plan.manifest.degradation, *plan.warnings])
    checked = with_avoided_check(again, plan.route, plan.request, None, looked_for=noted)
    if checked is None or all(c.number != 13 for c in checked.failures):
        plan.warnings[:] = [t for t in plan.warnings if not t.startswith(STILL_THERE_SAID)]
    return with_failed_checks(plan.model_copy(update={"verify": checked}))


#: How far off the end of a lock the line may pass a point that the lock keeps it from.
_BY_THE_LOCK_M = 50.0


def _gives_way(text: str, plan: Plan) -> bool:
    """Whether the point a warning says gave way to a lock is still asked for, and still held off
    by one: there is a lock where the line passes it."""
    for via in plan.request.via:
        if point_said(via) in text:
            at_m = distance_along(plan.route, via) or 0.0
            return any(
                lock.start_m - _BY_THE_LOCK_M <= at_m <= lock.end_m + _BY_THE_LOCK_M
                for lock in plan.request.locked
            )
    return False


def _of_a_name(text: str) -> bool:
    return text.lower().startswith(AVOID_SAID) or "avoid-by-name" in text


def with_names(
    stored: Plan, policy: RoutingPolicy, layers: LayerStore, *, drawn: bool = True
) -> Plan:
    """`stored`, whose line came back the same, with what that drawing says of avoided streets.

    A street named since the plan was made may not be in the line's way, or may have had to be
    opened, and nothing else on the plan would say which.

    Not `drawn` is a line nobody asked the router about, only the map about the names: what its
    own drawing said of it holds.
    """
    of_a_drawing = (OPENED_SAID, COST_SAID, *_HELD_SAID) if drawn else ()
    names, read = stored.request.avoid_names, readings(policy)
    was = along_avoided(stored.route, names, layers, stored.avoid_read)
    before = along_avoided(stored.route, names, layers, read)
    kept = [
        line
        for line in stored.warnings
        if not line.startswith((READ_AS_SAID, *of_a_drawing))
        and not _of_a_name(line)
        and line not in (*was, *before)
    ]
    told, noted = told_apart(policy.notes)
    notes = [n for n in stored.manifest.degradation if not n.startswith(AVOID_SAID)]
    manifest = stored.manifest.model_copy(update={"degradation": [*notes, *noted]})
    said = closed_first([*before, *said_of_drawing(policy), *told, *kept])
    tried = marked_against(stored.attempts, stored.route, stored.request, layers, read)
    unread = [note for note in policy.notes if runner_must_know(note)]
    verify = with_avoided_check(stored.verify, stored.route, stored.request, layers, read, unread)
    changed = {
        "warnings": said,
        "manifest": manifest,
        "avoid_read": read,
        "attempts": tried,
        "verify": verify,
    }
    return stored.model_copy(update=changed)


def _heights(line: Route, ctx: ScorerContext, *, fill: bool) -> list[float | None]:
    """The line's own heights, with an edit's new ground read from the terrain model.

    Only the points nobody measured, so a machine with no DEM still leaves every height it
    was given alone (M10.4) and the new stretch unknown. Nothing is smoothed along the line -
    `sample_elevation` reads each point by itself - so a filled point is what a fresh plan
    would have had there. Without this a re-route, which has no old ground at all, came back
    with no profile, and every climb on it was paced as flat.
    """
    known = [point.ele_m for point in line.points]
    if not fill or None not in known:
        return known
    read = sample_elevation(line, ctx.rasters)
    return [new if old is None else old for old, new in zip(known, read, strict=True)]


def _unmoved(stored: Plan, again: Plan) -> RefreshDelta:
    """The delta of a redraw that drew the same line at the same hour: nothing to re-run."""
    return RefreshDelta(
        carried=tuple(r.name for r in stored.results),
        residual_before=len(stored.residual_flags),
        residual_after=len(stored.residual_flags),
        verify_before=stored.verify.summary() if stored.verify else None,
        verify_after=again.verify.summary() if again.verify else None,
        finish_before=stored.finish_time,
        finish_after=stored.finish_time,
        geometry=RouteDiff(length_delta_m=0.0),
        unverified=tuple(sentences(unverified_in(stored))),
    )


__all__ = [
    "Refreshed",
    "RefreshDelta",
    "affected_scorers",
    "checked_for_request",
    "with_names",
    "line_moved",
    "rescore_plan",
    "standing",
    "still_failing",
    "unreached",
]
