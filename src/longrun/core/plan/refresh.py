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

from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Any

from longrun.core.models.context import ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route
from longrun.core.models.plan import Manifest, Plan
from longrun.core.models.routing import REROUTED, CueSheet
from longrun.core.plan.attempts import carried
from longrun.core.plan.cues import cues_for
from longrun.core.plan.diff import ResultDiff, RouteDiff, result_diff, route_diff
from longrun.core.plan.metrics import PLAN_DETOUR_REASON
from longrun.core.plan.pipeline import build_plan, score_once
from longrun.core.scorers.freshness import rescore_set
from longrun.core.scorers.registry import SCORERS, closure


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
            self.results.summary(),
        ]
        if self.residual_after != self.residual_before:
            out.append(f"residual flags: {self.residual_before} -> {self.residual_after}")
        if self.verify_after != self.verify_before:
            out.append(f"verification: {self.verify_before} -> {self.verify_after}")
        if self.finish_before and self.finish_after:
            out.append(
                f"finish: {self.finish_before:%Y-%m-%d %H:%M} -> {self.finish_after:%Y-%m-%d %H:%M}"
            )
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
        return out


@dataclass(frozen=True)
class Refreshed:
    plan: Plan
    delta: RefreshDelta


def _answered(coverage: CoverageManifest) -> set[str]:
    return {f"{e.source}/{e.kind}" for e in coverage.checked()}


def _measured_at(stored: Plan) -> datetime:
    """The planned start the stored results were measured against.

    The ETA vector first, because that is what the scorers were actually handed. The request
    is the fallback, and its `start_time` is optional - `PlanRequest` allows a window
    instead - so midnight stands in rather than the whole refresh failing over a field that
    only matters for saying how stale a carried result is.
    """
    if stored.etas:
        return stored.etas[0]
    return datetime.combine(stored.request.date, stored.request.start_time or time.min)


def _cues(stored: Plan, line: Route, router: object | None) -> CueSheet:
    """The stored turns while they are still about this line, and new ones when they are not."""
    moved = route_diff(stored.route, line)
    if not moved.spans and not moved.added:
        return stored.cues
    if router is None:
        return CueSheet(reason=REROUTED)
    return cues_for(line, router)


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
) -> Refreshed:
    """Re-score the scorers that need it; carry the rest, and say which was which.

    `only=None` means the default set **for the question being asked**, and the two questions
    have different defaults. A refresh asks "is this still true today", so its default is
    `freshness.rescore_set()` - the fourteen time-dependent scorers, and carrying `legality`
    is right because legality did not change overnight. An edit asks "what is this line now",
    and *every* scorer is about the line, so its default is all of them: carrying
    `segment_hostility` across a reroute would report the old street's traffic stress.
    A caller wanting fewer says so, and gets a partial pass across the edit (M11.7).

    A caller wanting to report the widening should call `closure()` itself first -
    `run_scorers` refuses an unclosed set rather than expanding one quietly.

    **`route` makes this an edit rather than a refresh.** It is the line as some scope 10.3
    gesture left it, supplied by `core.plan.edits` or by whoever drew it; nothing here
    routes, in either mode. The stored line and its stored segmentation go to `score_once`
    as the grounding for everything carried, so a carried measurement lands on the same
    ground it was taken on or is dropped and reported (ADR 0032).

    `router` is only ever asked for the turns of an edited line. Nothing is routed.
    """
    edited = route is not None
    line = route if route is not None else stored.route
    if only is None:
        only = set(SCORERS) if edited else rescore_set()
    wanted = closure(only)
    as_of = _measured_at(stored)
    request = stored.request.model_copy(
        # The caller has named a start, and a request holds a start or a window, never both.
        update={"date": start_at.date(), "start_time": start_at.time(), "start_window": None}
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

    scored = score_once(
        line,
        request,
        ctx,
        start_at=start_at,
        manifest=manifest,
        only=wanted,
        carried=stored.results,
        carried_as_of=as_of,
        # The stored plan's own line and its own cut of it. A refresh re-derives both from
        # the same route, so `map_segments` finds them unchanged and every carried result
        # keeps every measurement it had - which is what keeps a refresh what it was before
        # M11.3. An edit moves them, and that is the case the map exists for.
        carried_route=stored.route,
        carried_segments=stored.segments,
        # Terrain does not change between Tuesday and Friday, and reading a DEM this machine
        # may not have would overwrite the stored profile with nulls. See M10.4.
        #
        # Read off `line` rather than `stored.route`, which matters only in edit mode and
        # matters a lot there: the two have different point counts, and `edits.splice` keeps
        # the elevations of the ground it did not touch and leaves the new stretch `None`.
        # So an edit preserves the profile of the untouched two-thirds of a route and reports
        # the spliced stretch as unmeasured, which is what it is until something samples it.
        elevations=None if resample_elevation else [point.ele_m for point in line.points],
    )

    built = build_plan(
        scored,
        request,
        profile=stored.profile,
        coverage=scored.coverage,
        manifest=manifest,
        # A refresh restates the same plan as of a new date; it does not mint a new one.
        plan_id=stored.id,
        cues=_cues(stored, scored.route, router),
    )
    plan = built.model_copy(
        # `build_plan` writes what a scoring pass knows and the loop patches the rest
        # back. Nothing patched them here, so a refresh discarded the close calls the loop had
        # recorded and rewrote the stored status.
        update={
            "trade_offs": list(stored.trade_offs),
            # What was tried is history: it is still true, at wherever that ground is now.
            "attempts": carried(stored.attempts, stored.route, scored.route)
            if edited
            else list(stored.attempts),
            # A photo is of the ground, and its segment ids are of this line.
            "observations": [] if edited else list(stored.observations),
            "metrics": built.metrics if edited else _metrics(stored, built),
            "status": stored.status,
        }
    )

    was, now = _answered(stored.coverage), _answered(plan.coverage)
    pins_before = stored.manifest.snapshot.model_dump()
    pins_after = plan.manifest.snapshot.model_dump()
    delta = RefreshDelta(
        rescored=tuple(name for name in (r.name for r in plan.results) if name in wanted),
        carried=tuple(r.name for r in plan.results if r.carried),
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
    )
    return Refreshed(plan=plan, delta=delta)


__all__ = ["Refreshed", "RefreshDelta", "rescore_plan"]
