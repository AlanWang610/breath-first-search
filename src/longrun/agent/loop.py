"""The scope 8.1 planning loop, as explicit code (scope 4.2).

Ten steps, a five-round cap, and no graph-workflow framework - scope 4.2 rejects one on
the grounds that the control flow is known in advance. `Scratchpad` has existed since M1,
complete and round-trip tested, with **no caller anywhere in the tree** until this module.

**The loop runs without a model** (ADR 0015). Every one of the fixed call sites scope 4.1
names is optional, and every one has a deterministic path when it is absent:

* intent parsing - the request arrives structured, which is what both CLI entry points
  already build. A sentence needs a model; a `PlanRequest` does not.
* the close-call one-liner - `compare` already falls back to a terse deterministic string.
* a preference proposal - proposes nothing, and the profile is unchanged.

So a golden route runs the whole of scope 8.1 with no model in it, which is what
`tests/golden/harness.py` promises in its first sentence, and the model is an enrichment
at three points rather than a dependency of the control flow. `None` marks an absent call
site rather than a Null object, for the reason `ScorerContext.features` gives: "no model
configured" and "a model that had nothing to say" are different claims and both have to
reach the sheet.

**The planner never stops to ask** (ADR 0067). Scope 8.1 step 6 surfaced a close same-tier
choice to the runner, and scope 6.3 let the loop ask a preference question in context; the
runner this tool plans for decided they would rather it never asked. A close call is
settled by the tier key, like any other, and recorded on the sheet with the route it passed
over and the model's one-line comparison - so it is never settled silently. The model still
never chooses (ADR 0019): it writes the sentence, and the arithmetic picks.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from longrun.core.geo.segments import locked_segment_ids
from longrun.core.models.plan import Plan
from longrun.core.models.routing import RoutingPolicy
from longrun.core.plan.arbitrate import arbitrate, rank_flags, score_candidate
from longrun.core.plan.attempts import attempt, carried
from longrun.core.plan.cues import cues_for
from longrun.core.plan.pipeline import build_plan, record_spend, score_once
from longrun.core.plan.scratchpad import Scratchpad

if TYPE_CHECKING:  # pragma: no cover
    from datetime import date, datetime

    from longrun.core.models.context import Budget, ScorerContext
    from longrun.core.models.geometry import Route, Segment
    from longrun.core.models.measurement import Flag, ScorerResult
    from longrun.core.models.plan import Manifest, Observation, SnapshotPins
    from longrun.core.models.profile import PreferenceProfile
    from longrun.core.models.request import PlanRequest
    from longrun.core.models.routing import CueSheet
    from longrun.core.plan.arbitrate import Candidate
    from longrun.core.plan.pipeline import ScoredRoute
    from longrun.core.routing.base import CostingModel, Router
    from longrun.core.routing.custom_model import DrawnWith

#: Scope 8.1 step 6: "iterate up to 5 rounds or until no scorer flags above threshold".
MAX_ROUNDS = 5

#: How many candidates to ask the router for per flagged span. A detour request answers
#: once - GraphHopper will not combine its alternatives algorithm with via points - so
#: this only bites on the whole-route fallback.
CANDIDATES_PER_ROUND = 3


class IntentUnavailable(RuntimeError):
    """A natural-language request arrived and nothing can read it.

    Named rather than generic, because the fix is specific and belongs in the message: a
    structured request works, or install the `agent` extra and set a key.
    """


@runtime_checkable
class IntentParser(Protocol):
    """Scope 8.1 step 1: a sentence becomes constraints."""

    def parse(self, text: str, *, today: date) -> PlanRequest: ...


@runtime_checkable
class Describer(Protocol):
    """Scope 8.4's one-liner: what differs between two same-tier candidates."""

    def __call__(self, a: Candidate, b: Candidate) -> str: ...


@runtime_checkable
class UpdateProposer(Protocol):
    """Scope 6.3: a conversational statement becomes a proposed profile entry."""

    def propose(self, statement: str, profile: PreferenceProfile) -> dict[str, Any] | None: ...


#: Step 8's vision spot check: the line, the flagged segments worst first, the results and the
#: context whose budget holds the tile cap. It observes and never scores.
SpotCheck = Callable[
    ["Route", "list[Segment]", "list[ScorerResult]", "ScorerContext"], "list[Observation]"
]


@dataclass(frozen=True)
class CallSites:
    """The fixed points at which a model may be called (scope 4.1).

    Never the whole tool bag: the loop decides what to ask and when, and a call site that
    is absent has a deterministic answer rather than a missing one.
    """

    intent: IntentParser | None = None
    describe: Describer | None = None
    propose_update: UpdateProposer | None = None
    #: Scope 8.1 step 8. `None` is "nothing looks at imagery", which the manifest says.
    spot_check: SpotCheck | None = None


#: What every golden route and every test runs with.
NO_MODEL = CallSites()


def call_sites_from_env(budget: Budget | None = None) -> CallSites:
    """Whatever the environment can support, which is often nothing.

    Returns `NO_MODEL` when no key is configured, rather than raising: ADR 0015 makes an
    absent model a degradation and not an error, and a CLI that refused to plan without one
    would contradict every golden route in the suite.
    """
    from longrun.agent.model import settings_from_env

    if not settings_from_env().available:
        return NO_MODEL

    from longrun.agent.spot_check import spot_checker
    from longrun.agent.tradeoffs import describer

    return CallSites(describe=describer(budget), spot_check=spot_checker())


@dataclass(frozen=True)
class LoopOutcome:
    """What one run of the loop produced.

    The scratchpad is always present. `plan` is what a *finished* scratchpad renders into,
    so it is `None` exactly when the loop failed - there is no third state, because the loop
    never stops to ask (ADR 0067).
    """

    scratchpad: Scratchpad
    plan: Plan | None = None
    scored: ScoredRoute | None = None


def plan_route(
    request: PlanRequest,
    ctx: ScorerContext,
    *,
    start_at: datetime,
    route: Route | None = None,
    router: Router | None = None,
    sites: CallSites = NO_MODEL,
    profile: PreferenceProfile | None = None,
    snapshot: SnapshotPins | None = None,
    max_rounds: int = MAX_ROUNDS,
    custom_model: CostingModel | None = None,
    drawn_with: DrawnWith | None = None,
) -> LoopOutcome:
    """Run scope 8.1 from a structured request to a plan.

    Steps 1 and 2 are the caller's: a `PlanRequest` is the output of step 1, and step 2's
    history ingest lands in M5.10 - until then the pacing model reports the population
    curve and says so, which is the honest degradation and already implemented.
    """
    pad = _fresh(request, profile, snapshot, custom_model, ctx=ctx, drawn_with=drawn_with)

    if pad.route is None:
        pad.route = route if route is not None else _route(request, router, pad)
    if pad.route is None:
        pad.status = "failed"
        return LoopOutcome(scratchpad=pad)

    manifest = pad.manifest
    if sites.spot_check is None:
        _note_imagery(manifest)

    scored = _score(pad, request, ctx, start_at=start_at, router=router, manifest=manifest)

    while pad.round < max_rounds:
        flagged = _worst_segment(pad)
        if flagged is None:
            break
        span = (flagged.cum_start_m, flagged.cum_start_m + flagged.length_m)

        candidates = _propose(pad, router, span)
        if not candidates:
            # Scope 8.1 step 6 degrades to flag-but-don't-fix rather than looping on an
            # answer that will not change. R12: a detour around one segment in a dense
            # grid may be identical to the original or may not exist, and that is a
            # property of the city rather than of this code.
            if router is not None and pad.route is not None:
                pad.attempts.append(
                    attempt(
                        round=pad.round + 1,
                        segment_id=flagged.id,
                        span=span,
                        kept=("original", pad.route, pad.results),
                        flag=_worst_flag(pad, flagged.id),
                    )
                )
            break

        winner, scored = _arbitrate(
            pad,
            request,
            ctx,
            start_at=start_at,
            router=router,
            manifest=manifest,
            scored=scored,
            candidates=candidates,
            segment_id=flagged.id,
            span=span,
            sites=sites,
        )
        if winner is None:
            break

        pad.round += 1
        # The one lock in this tree that is the loop's own rather than the runner's:
        # nobody asked for it, and "unlock what I locked" must not take it back.
        pad.lock(*span, reason=f"round {pad.round}: rerouted", source="loop")

    pad.status = "complete"
    # Last, because only now is this the line the runner gets.
    cues = cues_for(scored.route, router)
    observations = _spot_check(pad, ctx, sites, manifest)
    record_spend(manifest, ctx.budget)
    plan = _finish(pad, request, scored, manifest, cues)
    plan = plan.model_copy(update={"observations": observations})
    return LoopOutcome(scratchpad=pad, plan=plan, scored=scored)


# --- the steps ---------------------------------------------------------------


def _fresh(
    request: PlanRequest,
    profile: PreferenceProfile | None,
    snapshot: SnapshotPins | None,
    custom_model: CostingModel | None = None,
    ctx: ScorerContext | None = None,
    drawn_with: DrawnWith | None = None,
) -> Scratchpad:
    from longrun.core.models.plan import Manifest
    from longrun.core.models.profile import PreferenceProfile as Profile

    plan_id = uuid.uuid4().hex[:12]
    manifest = Manifest(snapshot=snapshot) if snapshot is not None else Manifest()
    # On the manifest, which the scratchpad persists, so an edit in another process reports
    # the vector the plan was drawn with rather than whatever the profile holds now.
    manifest.drawn_with = drawn_with
    return Scratchpad(
        plan_id=plan_id,
        job_id=uuid.uuid4().hex[:12],
        request=request,
        profile=_overridden(profile if profile is not None else Profile(), request, manifest),
        policy=_policy(request, custom_model, ctx, manifest),
        locked=list(request.locked),
        manifest=manifest,
    )


def _overridden(
    profile: PreferenceProfile, request: PlanRequest, manifest: Manifest
) -> PreferenceProfile:
    """Scope 6.1's per-run overrides, applied to this plan and never to the disk.

    `apply_overrides` has existed since M1 with its "never writes to disk" promise and no
    caller outside its own tests, so `PlanRequest.overrides` was a field a request could
    carry and a plan would ignore. It is applied here rather than at the CLI so every
    entry point gets it, and recorded on the manifest so a sheet cannot report a threshold
    the profile does not hold.

    A floor violation degrades rather than raises: scope 6.3 lets a runner *raise* a floor
    and not lower one, and a refused override is a thing to tell them, not a reason to
    refuse the plan.
    """
    if not request.overrides:
        return profile
    from longrun.core.preferences.floors import FloorViolation
    from longrun.core.preferences.store import ProfileError, apply_overrides

    try:
        applied = apply_overrides(profile, request.overrides)
    except (ProfileError, FloorViolation) as exc:
        manifest.degradation.append(f"per-run override refused: {exc}")
        return profile
    manifest.degradation.append(
        "per-run overrides applied to this plan only: " + ", ".join(sorted(request.overrides))
    )
    return applied


def _policy(
    request: PlanRequest,
    custom_model: CostingModel | None,
    ctx: ScorerContext | None,
    manifest: Manifest,
) -> RoutingPolicy:
    """Resolve once what every routing call in this plan must carry (scope 6.4, 7.1).

    The model comes from the caller because it is built from the profile and the run's own
    flags, which are a `cli/` and `api/` concern; the areas come from the request, which has
    carried them since M1 with nothing reading them; and a name becomes an area here,
    because that needs a geocoder and therefore a context.
    """
    areas = list(request.avoid_polygons)
    notes: list[str] = []
    if request.avoid_names and ctx is not None:
        from longrun.core.routing.avoid import polygons_for_names

        near = [p for p in (request.start, *request.via, request.end) if p is not None]
        geocoded, notes = polygons_for_names(request.avoid_names, ctx, near=near)
        areas.extend(geocoded)
    for note in notes:
        manifest.degradation.append(note)
    return RoutingPolicy(
        custom_model=dict(custom_model) if custom_model else None,
        avoid_polygons=areas,
        notes=notes,
    )


def _route(request: PlanRequest, router: Router | None, pad: Scratchpad) -> Route | None:
    """Scope 8.1 step 3, and only in generate mode - repair mode skips to step 4."""
    if router is None or request.start is None or request.end is None:
        return None
    from longrun.core.routing.base import NoRouteError, RouterUnavailable

    waypoints = [request.start, *request.via, request.end]
    try:
        return router.route(
            waypoints,
            avoid_polygons=pad.policy.areas,
            custom_model=pad.policy.costing(),
        )
    except (RouterUnavailable, NoRouteError) as exc:
        pad.manifest.degradation.append(f"no route: {exc}")
        return None


def _note_imagery(manifest: Manifest) -> None:
    """Scope 8.1 step 8, reported rather than silently skipped.

    A step that is not run and not mentioned is indistinguishable from a step that found
    nothing, which is scope 3.6's whole subject.

    The note names the blocker that is actually binding. It used to say "no imagery provider
    is configured", which stopped being true when ADR 0023 configured one, and then that no
    call site looked at a tile, which stopped being true in M34 (ADR 0083). What is missing
    now is the model: this is only reached when nothing in this process can look at one.
    """
    note = "step 8 skipped: no model is available to look at imagery"
    if note not in manifest.degradation:
        manifest.degradation.append(note)


def _score(
    pad: Scratchpad,
    request: PlanRequest,
    ctx: ScorerContext,
    *,
    start_at: datetime,
    router: Router | None,
    manifest: Manifest,
) -> ScoredRoute:
    """Steps 4, 5 and 9, which `score_once` already runs as one pass."""
    assert pad.route is not None
    scored = score_once(
        pad.route,
        _with_locks(request, pad),
        ctx,
        start_at=start_at,
        router=router,
        manifest=manifest,
    )
    pad.route = scored.route
    pad.segments = scored.segments
    pad.etas = scored.etas
    pad.coverage = scored.coverage
    for result in scored.results:
        pad.put_result(result)
    return scored


def _worst_segment(pad: Scratchpad) -> Segment | None:
    """Step 6's "collect worst segments, excluding locked ranges".

    Ranked lexicographically by tier, then hard before soft - `rank_flags` already does
    that, and doing it any other way here would let a comfort flag outrank a safety one
    at the only point where the loop decides what to fix.

    A flag whose segment id no segment owns is a route-wide finding, which is a real
    thing several scorers emit; there is nothing to reroute around, so the loop looks
    past it rather than stopping.
    """
    excluded = locked_segment_ids(pad.segments, pad.locked)
    by_id = {segment.id: segment for segment in pad.segments}

    for ranked in rank_flags(pad.results, pad.segments, _total(pad), exclude=excluded):
        segment = by_id.get(ranked.flag.segment_id)
        if segment is not None:
            return segment
    return None


def _worst_flag(pad: Scratchpad, segment_id: str) -> Flag | None:
    """The flag that made `_worst_segment` pick this segment, for the record of the attempt."""
    ranked = rank_flags(pad.results, pad.segments, _total(pad))
    return next((r.flag for r in ranked if r.flag.segment_id == segment_id), None)


def _with_locks(request: PlanRequest, pad: Scratchpad) -> PlanRequest:
    """The request as the *plan* now stands, not as it arrived.

    A lock set during the loop - which is what a rerouted round does, on the stretch it
    moved - lives on the scratchpad, and `check_10_locks_intact` reads `request.locked`. So
    verification checked the locks the runner started with and never the ones the plan
    added since, which is the half of the locks that matter most.
    """
    if list(pad.locked) == list(request.locked):
        return request
    return request.model_copy(update={"locked": list(pad.locked)})


def _propose(pad: Scratchpad, router: Router | None, span: tuple[float, float]) -> list[Route]:
    """Candidates for one span, costed exactly as the route they will be compared against.

    `CachedRouter.alternatives` unions these areas with the detour area it builds, so an
    avoid the user asked for still holds inside a detour.
    """
    if router is None or pad.route is None:
        return []
    return router.alternatives(
        pad.route,
        span,
        k=CANDIDATES_PER_ROUND,
        avoid_polygons=pad.policy.areas,
        custom_model=pad.policy.costing(),
    )


def _arbitrate(
    pad: Scratchpad,
    request: PlanRequest,
    ctx: ScorerContext,
    *,
    start_at: datetime,
    router: Router | None,
    manifest: Manifest,
    scored: ScoredRoute,
    candidates: list[Route],
    segment_id: str,
    span: tuple[float, float],
    sites: CallSites,
) -> tuple[str | None, ScoredRoute]:
    """Score the field and choose - and when the choice was close, say so on the sheet.

    Returns the adopted candidate's label and its scoring, or `None` and the route as it
    stands when the original holds. A close call is settled the same way and recorded in
    `pad.trade_offs` with what was kept (ADR 0067).
    """
    total = _total(pad)
    field: list[Candidate] = [
        score_candidate("original", pad.results, pad.segments, total),
    ]
    scoredby: dict[str, ScoredRoute] = {}
    for index, candidate in enumerate(candidates):
        label = f"alternative {index + 1}"
        # `original=pad.route` is what lets check 10 mean anything: a candidate is a
        # proposal to move the line, and a lock says which parts of it may not move.
        pass_result = score_once(
            candidate,
            _with_locks(request, pad),
            ctx,
            start_at=start_at,
            router=router,
            manifest=manifest,
            original=pad.route,
        )
        scoredby[label] = pass_result
        field.append(
            score_candidate(
                label, pass_result.results, pass_result.segments, pass_result.route.length_m
            )
        )

    # `describe=None` is the deterministic path, and `compare` already owns the fallback
    # string - so an absent call site needs no Null object reproducing it (ADR 0015).
    decision = arbitrate(field, segment_id=segment_id, describe=sites.describe)

    adopted = _adopted(decision.winner, field)
    if decision.trade_off is not None:
        pad.trade_offs.append(
            decision.trade_off.model_copy(update={"chosen": adopted or "original"})
        )
    assert pad.route is not None
    lines = {"original": (pad.route, list(pad.results))} | {
        label: (each.route, each.results) for label, each in scoredby.items()
    }
    kept = adopted or "original"
    record = attempt(
        round=pad.round + 1,
        segment_id=segment_id,
        span=span,
        kept=(kept, *lines[kept]),
        passed_over=[(label, *each) for label, each in lines.items() if label != kept],
        flag=_worst_flag(pad, segment_id),
    )
    if adopted is None:
        pad.attempts.append(record)
        return None, scored

    chosen = scoredby[adopted]
    pad.attempts = [*carried(pad.attempts, pad.route, chosen.route), record]
    pad.route = chosen.route
    pad.segments = chosen.segments
    pad.etas = chosen.etas
    pad.coverage = chosen.coverage
    for result in chosen.results:
        pad.put_result(result)
    return adopted, chosen


def _adopted(winner: str | None, field: list[Candidate]) -> str | None:
    """The candidate the loop takes, or `None` when the original route holds.

    Strictly better, or not at all. `arbitrate` ranks by `tier_key` and breaks ties on the
    label, and "alternative 1" sorts before "original" - so a candidate that scores
    *identically* would win, be adopted, and let the loop report a round of improvement it
    did not make. That is the failure M3 and M4 both paid for, and a router that hands back
    the original route is not a hypothetical: `alternatives` between the same two endpoints
    returns the primary path first, which is exactly that.
    """
    if winner is None or winner == "original":
        return None
    original, candidate = field[0], next(c for c in field if c.label == winner)
    if candidate.tier_key() >= original.tier_key():
        return None
    return winner


def _spot_check(
    pad: Scratchpad, ctx: ScorerContext, sites: CallSites, manifest: Manifest
) -> list[Observation]:
    """Scope 8.1 step 8, on the line the rounds ended with. It may fail and never stop a plan."""
    if sites.spot_check is None or pad.route is None:
        return []
    by_id = {segment.id: segment for segment in pad.segments}
    worst: dict[str, Segment] = {}
    for item in rank_flags(pad.results, pad.segments, _total(pad)):
        if (segment := by_id.get(item.flag.segment_id)) is not None:
            worst.setdefault(segment.id, segment)
    try:
        # Every one of them: which are worth a photo, and how many, is the checker's to say.
        return list(sites.spot_check(pad.route, list(worst.values()), pad.results, ctx))
    except Exception as exc:  # noqa: BLE001 - an optional look; the plan is not optional
        manifest.degradation.append(f"step 8 stopped: {exc}")
        return []


def _finish(
    pad: Scratchpad,
    request: PlanRequest,
    scored: ScoredRoute,
    manifest: Manifest,
    cues: CueSheet,
) -> Plan:
    plan = build_plan(
        scored,
        request,
        profile=pad.profile,
        coverage=pad.coverage,
        manifest=manifest,
        plan_id=pad.plan_id,
        cues=cues,
    )
    return plan.model_copy(
        update={
            "trade_offs": list(pad.trade_offs),
            "attempts": list(pad.attempts),
            "status": "complete",
        }
    )


# --- small things ------------------------------------------------------------


def _total(pad: Scratchpad) -> float:
    return pad.route.length_m if pad.route is not None else 0.0


__all__ = [
    "CANDIDATES_PER_ROUND",
    "MAX_ROUNDS",
    "NO_MODEL",
    "CallSites",
    "SpotCheck",
    "Describer",
    "IntentParser",
    "IntentUnavailable",
    "LoopOutcome",
    "UpdateProposer",
    "plan_route",
]
