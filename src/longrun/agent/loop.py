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
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from longrun.core.data.geocode import with_lookups
from longrun.core.geo.dem import sample_elevation
from longrun.core.geo.gpx import haversine_m, off_line_m
from longrun.core.geo.segments import locked_segment_ids
from longrun.core.models.context import BudgetExceeded
from longrun.core.models.geometry import LatLon
from longrun.core.models.measurement import FlagKind, Tier
from longrun.core.models.plan import LooseStretch, Observation, Plan, TradeOff
from longrun.core.models.request import TOUCH_M
from longrun.core.plan.alternatives import line_digest
from longrun.core.plan.arbitrate import (
    ALIKE_M,
    Distance,
    arbitrate,
    best_of,
    gains,
    in_numbers,
    left_for_length,
    rank_flags,
    score_candidate,
)
from longrun.core.plan.attempts import (
    NO_TIME_SAID,
    Aside,
    LeftFor,
    Nothing,
    Scored,
    attempt,
    carried,
    longer,
    stopped_improving,
)
from longrun.core.plan.avoided import (
    OPENED_NEAR_M,
    along_avoided,
    avoided_spans,
    draw_staying_off,
    metres_along,
    policy_for,
    price_avoiding,
    readings,
    said_of_drawing,
    still_there,
    through_areas,
    with_avoided_check,
    with_places,
)
from longrun.core.plan.buildings import through_buildings
from longrun.core.plan.by_point import (
    BY_M,
    Beside,
    Danger,
    beside,
    came,
    dangers,
    drawn_by,
    left_of,
    misses,
    named,
    wanted_within_m,
    with_reasons,
)
from longrun.core.plan.by_water import (
    LEAVES_WITHIN_M,
    Stop,
    Stops,
    drawn_through,
    is_gap,
    water_not_taken,
)
from longrun.core.plan.by_water import said as gone_by
from longrun.core.plan.cues import cues_for, keep_calls_for_turns
from longrun.core.plan.edits import distance_along, has_ends, rejoin, with_points_at
from longrun.core.plan.jumps import moved, now_at, said_of, still_loose
from longrun.core.plan.lengths import (
    NOT_A_DETOURS_BUSINESS,
    goes_round,
    got_longer,
    got_shorter,
    hard_ground,
    metres,
    not_taken,
    pays_m,
    places,
    shut_ground,
    worth_m,
)
from longrun.core.plan.pipeline import (
    build_plan,
    filled_along_roads,
    record_spend,
    score_late,
    score_once,
)
from longrun.core.plan.refresh import standing as stands_on
from longrun.core.plan.refresh import still_failing
from longrun.core.plan.scratchpad import Scratchpad
from longrun.core.plan.warnings import (
    REFUSED_SAID,
    made_offline,
    past_day,
    runner_must_know,
    with_failed_checks,
)
from longrun.core.routing.avoid import closed_streets, loosened
from longrun.core.routing.base import NoRouteError, RoutingError
from longrun.core.routing.detour import (
    DETOUR_MARGIN_M,
    detour_area,
    gate_area,
    index_at_distance,
)
from longrun.core.routing.hills import CheckedHills
from longrun.core.routing.spurs import joiner, without_doubling, without_spurs
from longrun.core.routing.street_block import RUN_M
from longrun.core.scorers.crew_points import with_shown_drives
from longrun.core.scorers.evidence import hiding, silent_sources, unanswered
from longrun.core.scorers.registry import LATE
from longrun.core.verify.checks import MAX_MISS_M, MAX_SNAP_DISTANCE_M, gap_indices

if TYPE_CHECKING:  # pragma: no cover
    from datetime import date, datetime

    from longrun.core.data.base import LayerStore
    from longrun.core.models.context import Budget, ScorerContext
    from longrun.core.models.geometry import Route, Segment
    from longrun.core.models.measurement import Flag, ScorerResult
    from longrun.core.models.plan import Manifest, SnapshotPins, StartChoice
    from longrun.core.models.profile import PreferenceProfile
    from longrun.core.models.request import PlanRequest
    from longrun.core.models.routing import CueSheet
    from longrun.core.models.verification import CheckResult
    from longrun.core.plan.arbitrate import Candidate, RankedFlag
    from longrun.core.plan.pipeline import ScoredRoute
    from longrun.core.preferences.floors import SafetyFloors
    from longrun.core.routing.base import CostingModel, Router
    from longrun.core.routing.custom_model import DrawnWith

#: Scope 8.1 step 6: "iterate up to 5 rounds or until no scorer flags above threshold".
MAX_ROUNDS = 5

#: How many candidates one flagged stretch may put in front of the scorers. Each costs a
#: whole pass, so the cheap tests in `_propose` run first.
CANDIDATES_PER_ROUND = 3

#: Router answers asked for per span. Two: the pins are the only points a detour is drawn
#: through, so GraphHopper's alternatives algorithm applies, and its third is rarely new.
PATHS_PER_SPAN = 2

#: Stretches scored and not improved before the loop stops looking, over the whole plan and
#: per scorer. Scope 8.1 step 6 says "for each" worst segment, and until M34 the loop
#: stopped at the first one it could not fix, so one unfixable flag hid every other.
MAX_MISSES = 6
MAX_MISSES_PER_SCORER = 3

#: The same, counting stretches the router had nothing for. Those cost a call, not a pass.
MAX_TRIES = 20

#: Of those, the ones that shut ground may use before any other. Private pieces with no way round
#: them, one after another, would otherwise leave no try for a dangerous road between them.
MAX_SHUT_TRIES = MAX_TRIES // 2

#: How many starts of a window a plan scores and cannot check before it keeps the one it has. A
#: source that has gone is gone for every one of them, and each takes the time of a round.
MAX_UNREAD_STARTS = 3

#: How far a run of neighbouring segments with one complaint may be rerouted as one.
MAX_RUN_M = 3000.0

#: Pieces of road this short between two stretches nobody can run on do not part them: a ramp's
#: end, or a bridge the map has as another way.
SHUT_BRIDGED_M = 200.0

#: The same between two pieces of dangerous road that no way was found round one by one: as far as
#: the ways round both may reach. Nearer than that, the way round one comes back to the line where
#: the way round the other has to leave it (ADR 0127).
DANGER_BRIDGED_M = 2 * DETOUR_MARGIN_M

#: How much of a run joined like that has to be shut. A private piece in every block is not one
#: road to leave: joined, a kilometre of it took ten of the runner's own line.
SHUT_SHARE = 2 / 3

#: How far a detour's ends may be from the pins they were asked for.
JOIN_M = 50.0

#: Two lines this close all the way along are one line, compared this often - closer than a
#: city block, so a detour round one is seen.
SAME_LINE_M = 10.0
SAME_LINE_EVERY_M = 25.0

#: How near the line one of the runner's own points must be for the line to be through it.
THROUGH_M = MAX_MISS_M

#: Seconds of the plan's clock that no detour may use: the cue sheet, the checks, the files,
#: and the second or two a busy machine takes to start (ADR 0090).
WRITE_UP_S = 15.0

#: How many times as long a way takes that is scored in full as one left for its safety.
CUT_SHARE = 2.0

#: What a metre of hard-flagged road is worth in metres of way round it, once the run is past
#: the length it may be: one. As a priority, half, because a router that is to pay one metre
#: more to stay off a metre of road must count that metre twice (ADR 0097).
DEAR = 0.5

#: Scorers whose hard flags say that nobody can run there. A way round is then as long as it is.
#: `gpx_verify` is a check that failed on the line itself, a gap or a stretch off the network;
#: check 8 is about crossings, and its stretch says so.
IMPASSABLE = frozenset({"closures", "legality", "gpx_verify"})

#: Scorers that read a timetable. All they ever flag is a soft matter of comfort, so what one did
#: not say cannot make a way that leaves a dangerous road the worse of the two.
TIMETABLES = frozenset({"bailouts", "transit"})

#: What a stretch on ground the runner asked to avoid is said to be tried for (ADR 0134).
AVOIDED = ("avoided", "asked_to_avoid")

#: Tries at such a stretch, of `MAX_TRIES`. A street with no way off it in twenty places would
#: otherwise leave no try for a dangerous road.
MAX_AVOIDED_TRIES = MAX_TRIES // 2

#: What a stretch beside a point the runner asked to pass is said to be tried for (ADR 0140), and
#: what became of one the line still misses.
ASKED_BY = ("via", "asked_to_pass")
NO_WAY_BY_SAID = "a way by it was looked for, and none was found"
NO_WAY_NEARER_SAID = "a way nearer to it was looked for, and none was found"
OFF_TARGET_BY_SAID = "every way by it takes the run off the distance asked for"
LOCKED_BESIDE_SAID = "the line beside it is locked, and a lock is kept first"

#: What became of one, where a way round was not taken.
NO_WAY_SAID = "a way round was looked for, and none was found"
NONE_WHOLLY_SAID = "a way round was looked for, and none was found that keeps off all of it"
LOCKED_SAID = "you locked it, and a lock is kept first, so no way round was looked for"
OFF_TARGET_WAY_SAID = "every way round it takes the run off the distance asked for"

#: The check that a line which jumps fails.
GAPS_CHECK = 3

#: The check that a dangerous crossing fails, which is ground and not the line.
CROSSINGS_CHECK = 8

#: The checks that fail on ground nobody may run on: a prohibited way, a closure.
SHUT_CHECKS = (5, 6)

#: Extra rounds a failing verification may ask for (scope 8.1 step 9), each for one place. A
#: supplied line can jump more than one gap; the clock stops them sooner on a long run. As many as
#: there are checks that fail on a place (2, 3, 5, 6 and 8), so that each can have one.
MAX_VERIFY_ROUNDS = 5

#: Said wherever a runner sets the number of rounds. A plan has a router whatever they are, and a
#: repair of 0 rounds has none.
_CHECKS_BESIDES = (
    f"A stretch that fails a check is tried besides, up to {MAX_VERIFY_ROUNDS} of them"
)
CHECKS_TOO = f"{_CHECKS_BESIDES}, with 0 as well."
CHECKS_BUT_WITH_0 = f"{_CHECKS_BESIDES}. With 0 nothing is rerouted."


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


#: Step 8's vision spot check: the line, the flagged segments worst first, the results
#: and the context whose budget holds the tile cap. It observes and never scores.
SpotCheck = Callable[
    ["Route", "list[Segment]", "list[ScorerResult]", "ScorerContext"], list[Observation]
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
    never stops to ask (ADR 0067). `error` is then why: a router that is down and a pair of
    points nothing joins need different things done about them.
    """

    scratchpad: Scratchpad
    plan: Plan | None = None
    scored: ScoredRoute | None = None
    error: Exception | None = None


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
    keep_line: bool = False,
    hold_start: bool = False,
    over: Plan | None = None,
    loose: Sequence[LooseStretch] = (),
    report: Callable[[str], None] = lambda line: None,
) -> LoopOutcome:
    """Run scope 8.1 from a structured request to a plan.

    Steps 1 and 2 are the caller's: a `PlanRequest` is the output of step 1, and the profile
    carries step 2's history. With no `route` the line is drawn here, under the same avoid
    areas and costing as every reroute; `route` is repair mode's line.

    `keep_line` is repair mode's other half: the router is asked for detours and never for a
    match, because a match *replaces* the line with the graph's idea of it, and what the
    runner handed in is theirs outside whatever a round reroutes.

    `hold_start` keeps `start_at` where the request has a window to choose another hour from.

    `over` is a stored plan this one replaces. What it found on the ground they share, and
    nobody could check again, is kept (ADR 0092). Each later pass stands on the one before it
    by the same rule, so a feed that went quiet between two rounds does not make a detour, or
    another hour, look clear of what it said.

    `loose` is where `route` jumps to a stretch the runner chose, if it was a stored plan's.

    `report` hears of the first pass and of each try as it begins. They are most of the minutes a
    plan takes (scope 4.4).
    """
    pad = _fresh(
        request,
        profile if profile is not None else ctx.profile,
        snapshot,
        custom_model,
        ctx=ctx,
        drawn_with=drawn_with,
        route=route,
    )
    request = pad.request
    pad.manifest.degradation.extend(ctx.standing.unread)
    keep_calls_for_turns(ctx.budget, router)
    # The scorers and the pacing model read the profile off the context, so an override that
    # stopped at the scratchpad was printed on the sheet and changed no number on it.
    ctx.profile = pad.profile

    if pad.route is None:
        try:
            if route is not None:
                pad.route = filled_along_roads(route, ctx)
                pad.manifest.degradation.extend(pad.policy.notes)
            else:
                pad.route = _route(request, router, pad, ctx)
                _settle_hills(pad, router)
                if pad.route is not None and router is not None:
                    price_avoiding(pad, router, pad.route)
        except (RoutingError, BudgetExceeded) as exc:
            pad.status = "failed"
            pad.manifest.degradation.append(f"no route: {exc}")
            return LoopOutcome(scratchpad=pad, error=exc)
    if pad.route is None:
        pad.status = "failed"
        return LoopOutcome(scratchpad=pad)
    request = pad.request

    manifest = pad.manifest
    if sites.spot_check is None and max_rounds > 0:
        # A line scored once and never improved does not claim steps 6 to 8 at all.
        _note_imagery(manifest)
    matcher = None if keep_line else router
    if router is not None:
        # The crew's drives are asked of the roads, whoever drew the line (ADR 0134).
        ctx.router = router

    report(f"scoring {pad.route.length_m / 1000:.1f} km")
    began, held_s = ctx.budget.elapsed_s, ctx.budget.held_s
    scored = _score(
        pad, request, ctx, start_at=start_at, router=matcher, manifest=manifest, over=over
    )
    first_line, first_locks = scored.route, list(request.locked)
    search = _Search(
        pass_s=_repeat_cost_s(ctx.budget.elapsed_s - began, manifest, ctx.budget.held_s - held_s),
        first_length_m=scored.route.length_m,
        first_hard=hard_ground(scored.results, scored.segments),
        supplied=keep_line,
        stops=(stops := Stops(ctx)),
        report=report,
    )

    def settle_start() -> bool:
        """Step 7: take the window's best hour, and score the line at it.

        One that something had no answer for, and that could look better for it, gives way to the
        next best: there may be a start that keeps every limit and was read in full. Unless it is
        clear of a warning, a limit, a closure or a tide that the standing one is not. That is
        known whoever is silent, so it is taken and the sheet says what is not known of it.
        """
        nonlocal start_at, scored
        if hold_start:
            return False
        passed: list[datetime] = []
        while (choice := _choose_start(pad, request, scored, but=passed)) is not None:
            if choice.start == scored.etas[0]:
                search.start_choice = _after(choice, passed)
                return False
            search.start_choice = None
            better = _safer_in(pad, request, scored, choice.start)
            if better is None and choice.start in search.unread_starts:
                passed.append(choice.start)
                continue
            if better is None and len(search.unread_starts) == MAX_UNREAD_STARTS:
                return False
            late = (
                f"a start at {choice.start:%H:%M} scores better, but there was no time left "
                "to score the line at it"
            )
            if not search.time_for(ctx.budget, 1):
                ctx.budget.note(late)
                return False
            assert pad.route is not None
            moved = _score_in_time(
                pad.route,
                pad,
                request,
                ctx,
                start_at=choice.start,
                router=matcher,
                manifest=manifest,
                standing=scored,
                original=None,
                otherwise=late,
                needed=better is not None,
            )
            if moved is None:
                return False
            hidden = hiding(scored, moved)
            if hidden and better is None:
                who = ", ".join(silent_sources(scored, moved, hidden))
                search.unread_starts[choice.start] = ctx.budget.note(
                    f"a start at {choice.start:%H:%M} was not taken, because it could not be "
                    f"checked: {who} had no answer for it"
                )
                passed.append(choice.start)
                continue
            # Said of the start the plan has, against the one it had before any was taken: one taken
            # on the way here may have lacked the same.
            search.start_left = search.start_left or scored
            stale = (search.start_note, search.unread_starts.pop(choice.start, None))
            # In both: each pass copies the budget's notes to the manifest (`record_spend`).
            for noted in (ctx.budget.degradation, manifest.degradation):
                for line in stale:
                    if line is not None and line in noted:
                        noted.remove(line)
            search.start_note = None
            if unread := unanswered(search.start_left, moved):
                over = f" over one at {scored.etas[0]:%H:%M}, which {better}" if hidden else ""
                who = ", ".join(silent_sources(search.start_left, moved, unread))
                search.start_note = ctx.budget.note(
                    f"a start at {choice.start:%H:%M} was taken{over}, and less is known of it: "
                    f"{who} had no answer for it"
                )
            search.start_choice = _after(choice, passed)
            start_at, scored = choice.start, moved
            _adopt(pad, scored)
            search.tried.clear()
            search.joined.clear()
            search.refused.clear()
            stops.forget()
            return True
        return False

    # Once now, so the rounds fix what is wrong at the hour the run will happen, and once
    # more before the last round, where scope 8.1 step 7 puts it: the line has moved since.
    settle_start()
    if request.start_window is None or hold_start:
        # In a window the sweep is what the start is chosen by, and so a part of every pass.
        took = {call.tool: call.elapsed_s for call in manifest.tool_calls}
        search.put_off(ctx.budget, sum(took.get(name, 0.0) for name in LATE))
    if keep_line and max_rounds > 0:
        # Before any flag: what the runner asked to stay off is a limit, and a flag is a price.
        # Off that ground first, so that the way by a point begins and ends off it. A round is
        # left for each point the line misses, up to half of them.
        off_line = sum(misses(scored.route, point) for point in request.via)
        scored = _off_avoided(
            pad,
            ctx,
            search,
            scored,
            start_at=start_at,
            router=router,
            matcher=matcher,
            rounds=max_rounds - min(off_line, max_rounds // 2),
        )
        scored = _by_points(
            pad,
            ctx,
            search,
            scored,
            start_at=start_at,
            router=router,
            matcher=matcher,
            rounds=max_rounds,
        )
        request = pad.request
    settled = False
    while True:
        last = pad.round == max_rounds - 1
        stretch = None if pad.round >= max_rounds else _next_stretch(pad, search, last=last)
        if not settled and (stretch is None or pad.round == max_rounds - 1):
            settled = True
            if settle_start():
                continue
        if stretch is None or router is None:
            break
        # A window may move the start once more before the end, and that is a pass of its own.
        later = 1 if request.start_window is not None and not (settled or hold_start) else 0
        fits = search.passes_left(ctx.budget) - later
        if fits < 1:
            search.out_of_time = NO_TIME_SAID
            break
        if fits == 1:
            stretch = _owed_a_try(pad, search) or stretch

        search.say(stretch)
        proposals = _propose(pad, router, stretch, search, layers=ctx.layers)[:fits]
        search.tried += (tried := _tries(pad, stretch))
        if stretch.joined:
            search.joined.append(tried[0])
        winner = None
        if proposals:
            winner, scored = _arbitrate(
                pad,
                search,
                request,
                ctx,
                start_at=start_at,
                router=matcher,
                manifest=manifest,
                scored=scored,
                candidates=[p.route for p in proposals],
                stretch=stretch,
                sites=sites,
            )
        elif search.spent is None or search.off_target:
            assert pad.route is not None
            dropped, aside = _off_target_ways(pad, search, stretch, after=0)
            pad.attempts.append(
                attempt(
                    round=pad.round + 1,
                    segment_id=stretch.segment_id,
                    span=stretch.widest,
                    kept=("original", pad.route, pad.results),
                    passed_over=dropped,
                    flag=_flag_of(pad, stretch),
                    past=stretch.past,
                    tier=stretch.tier,
                    aside=aside,
                )
            )
        if winner is None:
            # Scope 8.1 step 6 degrades to flag-but-don't-fix for this stretch (R12: a
            # detour in a dense grid may not exist, which is a property of the city), and
            # moves on to the next worst one.
            search.missed(stretch, scored_any=bool(proposals))
            continue

        pad.round += 1
        _settle(pad, search, proposals[_index_of(winner)], f"round {pad.round}: rerouted")
        request = pad.request

    scored = _verify_rounds(
        pad, ctx, search, scored, start_at=start_at, router=router, matcher=matcher
    )
    # Said once the last stretch has been tried. The checks go on where the rounds left off, so
    # what the rounds counted was one or two short of the sheet's own list.
    if (why := search.spent or search.out_of_time) is not None:
        on_page: str | None = '"Minutes to search" under More'
        if pad.request.mode == "repair":
            on_page = None if has_ends(pad.request) else '"Minutes for the repair"'
        why += longer(ctx.budget, on_page=on_page)
        ctx.budget.note(stopped_improving(pad.attempts, why))
    request = pad.request
    if scored.waiting:
        scored = score_late(scored, ctx, manifest)
        _adopt(pad, scored)
    scored = _checked_against_the_first_line(scored, first_line, first_locks, request.locked)

    if router is not None and max_rounds > 0:
        pad.attempts += stops.none_for(pad, round=pad.round + 1)

    # Only now, because each way taken after one of these moved its kilometres.
    for span, worse in search.less_safe:
        start, end = span.start_m / 1000.0, span.end_m / 1000.0
        ctx.budget.note(
            f"the way at km {start:.1f} to {end:.1f} was taken to keep off ground you asked to "
            f"avoid, and it is less safe: {worse}"
        )
    if search.brought:
        ends = dangers(scored.route, scored.results, scored.segments)
        for span, by, more_m, new in search.brought:
            # A later way may have taken the line off one of them again.
            ctx.budget.note(_brought(span, by, more_m, left_of(new, ends)))
    observations = _spot_check(pad, ctx, sites, manifest)
    pad.status = "complete"
    # Last, because only now is this the line the runner gets.
    cues = cues_for(scored.route, router, ctx.layers, ctx.budget)
    crewed = with_shown_drives(scored.results, scored.route.length_m, ctx, pad.coverage)
    scored = replace(scored, results=crewed)
    record_spend(manifest, ctx.budget)
    if loose and route is not None:
        loose = moved(loose, now_at(route, scored.route))
    plan = _finish(pad, search, request, scored, manifest, cues, ctx, loose)
    plan = plan.model_copy(
        update={"start_choice": search.start_choice, "observations": observations}
    )
    if over is not None:
        plan = with_failed_checks(plan.model_copy(update={"verify": still_failing(over, plan)}))
    return LoopOutcome(scratchpad=pad, plan=plan, scored=scored)


@dataclass(frozen=True)
class _Span:
    start_m: float
    end_m: float


@dataclass(frozen=True)
class _Tried(_Span):
    """Ground the router was asked to leave. `shut` is a whole run of shut ground, which says
    nothing of a dangerous road between two parts of it."""

    shut: bool = False


@dataclass(frozen=True)
class _Stretch:
    """What one round tries to fix: a flagged segment, and the run of its neighbours that
    carry the same complaint. A street that is hostile for 1.5 km is not fixed by leaving it
    for 300 m and coming back."""

    segment_id: str
    scorer: str
    hard: bool
    tier: Tier
    spans: list[_Span]
    #: Whether it is pieces joined over the good ground between them (`_joined`).
    joined: bool = False
    #: What the line is to go by, where the complaint is that it goes too long without.
    stops: tuple[Stop, ...] = ()
    #: The point the runner asked it to go by, where it is for that.
    by: str | None = None

    @property
    def past(self) -> str | None:
        return self.by or gone_by(self.stops)

    @property
    def runnable(self) -> bool:
        """Whether it is bad ground and not shut ground, so that its length can be weighed. A
        closure on the next street is a soft flag, and is not shut ground."""
        return not (self.hard and self.scorer in IMPASSABLE)

    @property
    def widest(self) -> tuple[float, float]:
        return min(s.start_m for s in self.spans), max(s.end_m for s in self.spans)


@dataclass(frozen=True)
class _Proposal:
    """A whole candidate line, and the part of the present one it replaces."""

    route: Route
    start_m: float
    end_m: float
    #: Length of the line it was proposed against, which is what its metres are on.
    before_m: float
    #: For a way by several stops, each piece of that line that goes and the metres it adds, in
    #: the order of the line. What is between them stays, and is not locked.
    parts: tuple[tuple[float, float, float], ...] = ()


@dataclass
class _Search:
    """What the rounds have already spent and learned. Not persisted: it describes a search,
    and the scratchpad describes a plan."""

    #: What scoring one more line costs. An estimate until a round has scored one.
    pass_s: float
    first_length_m: float
    #: Whether the first line is the runner's own, of which only what is wrong is moved (ADR 0070).
    supplied: bool = False
    #: Ground with a hard flag on the line the search began from.
    first_hard: list[tuple[float, float]] = field(default_factory=list)
    #: Ways the last `_propose` left out because they take the run off its target distance.
    off_target: list[Route] = field(default_factory=list)
    #: Ways round that were weighed against the line as it stands and left. A check that fails
    #: on the same ground is offered them again.
    refused: list[Route] = field(default_factory=list)
    timed: bool = False
    #: What the scorers take that are asked of the line that is kept and of no way round, once
    #: they are put off. Nought while every way is asked everything.
    later_s: float = 0.0
    tried: list[_Tried] = field(default_factory=list)
    #: Of those, the pieces that were asked about joined.
    joined: list[_Tried] = field(default_factory=list)
    misses: Counter[str] = field(default_factory=Counter)
    tries: int = 0
    #: Those of them for shut ground.
    shut_tries: int = 0
    #: Ground to avoid that was asked about and is still on the line, and why. `None` until
    #: anybody has looked for a way round any.
    still_avoided: list[tuple[_Span, str]] | None = None
    #: Each way taken to keep off such ground that is less safe than what it left, and by what.
    less_safe: list[tuple[_Span, str]] = field(default_factory=list)
    #: Whether anybody looked for a way by the points the line misses, whether one was taken, and
    #: why not for each it still misses, by its place in the request.
    looked_by: bool = False
    went_by: bool = False
    still_missed: dict[int, str] = field(default_factory=dict)
    #: The points a way was taken for, which goes as near as the router can.
    gone_by: set[int] = field(default_factory=set)
    #: Each way taken to go by a point: which, the metres it added and the hard flags it brought.
    brought: list[tuple[_Span, str, float, list[Danger]]] = field(default_factory=list)
    #: Why the search for a way off such ground ended before the rounds did.
    avoided_spent: str | None = None
    #: Whether a way was taken to keep off ground to avoid.
    kept_off: bool = False
    #: Why the router may not be asked again, once a ceiling has said so (scope 6.4).
    spent: str | None = None
    #: What ended the rounds, where it was the clock.
    out_of_time: str | None = None
    #: Comfort the present line gave up to the runner's remarks (`leaning.given_up`).
    leaned: float = 0.0
    start_choice: StartChoice | None = None
    #: The starts that were scored and not taken for want of an answer. Their hour is no better
    #: known once the line has moved, and to score them again takes the time of a round.
    unread_starts: dict[datetime, str] = field(default_factory=dict)
    #: The line at the start it had before another was taken, and what was said of the last taken.
    start_left: ScoredRoute | None = None
    start_note: str | None = None
    #: The water and toilets off the line, and which of them were asked for.
    stops: Stops | None = None
    #: Who is told of each try.
    report: Callable[[str], None] = lambda line: None
    #: How many it was told of.
    begun: int = 0

    def say(self, stretch: _Stretch) -> None:
        """That a try begins. The sheet has its own numbers: one that came to nothing new is not
        on it."""
        self.begun += 1
        start, end = stretch.widest
        way = f"another way at km {start / 1000:.1f} to {end / 1000:.1f}"
        if stretch.past is not None:
            way = f"a way by {stretch.past}"
        asked = {AVOIDED[0]: ", off ground you asked to avoid", ASKED_BY[0]: ""}
        why = asked.get(stretch.scorer, f", for {stretch.scorer.replace('_', ' ')}")
        self.report(f"try {self.begun}: looking for {way}{why}")

    def saw_pass(self, seconds: float) -> None:
        """Take a candidate's own time over the estimate, then the slowest seen.

        The first pass reads every table and warps every raster, and an estimate from it is
        two or three times what a detour costs: an 88 km loop stopped after one round with
        63 s in hand. The slowest after that, because a machine that has got busier is one
        the next round has to fit on.
        """
        self.pass_s = max(self.pass_s, seconds) if self.timed else seconds
        self.timed = True

    def saw_cut(self, seconds: float) -> None:
        """What a way left for its safety took, until one scored in full says what that takes.

        The estimate from the first pass is the dearest thing there is to go by: three plans of
        80 to 100 km whose first ways were all left stopped with 30 to 40 s in hand. A pass that
        does not fit after all is set aside, and those seconds had no other use.
        """
        if not self.timed:
            self.pass_s = min(self.pass_s, CUT_SHARE * seconds)

    def missed(self, stretch: _Stretch, *, scored_any: bool) -> None:
        self.tries += 1
        self.shut_tries += not stretch.runnable
        if scored_any:
            self.misses[stretch.scorer] += 1

    def has_tried(self, middle_m: float, *, shut: bool) -> bool:
        """Whether ground was asked about, for a flag that says it is shut or for another."""
        return any(t.start_m <= middle_m <= t.end_m and (shut or not t.shut) for t in self.tried)

    def has_asked(self, span: _Span) -> bool:
        """Whether the router was asked for a way round exactly this."""
        return any(
            abs(t.start_m - span.start_m) < 1 and abs(t.end_m - span.end_m) < 1
            for t in (*self.tried, *self.joined)
        )

    @property
    def nearly_exhausted(self) -> bool:
        """Whether one more try that leads nowhere is the last."""
        return self.tries >= MAX_TRIES - 1 or sum(self.misses.values()) >= MAX_MISSES - 1

    @property
    def exhausted(self) -> bool:
        if self.spent is not None:
            return True
        return self.tries >= MAX_TRIES or sum(self.misses.values()) >= MAX_MISSES

    def is_short(self, budget: Budget) -> bool:
        """Whether the clock may end the search before `MAX_TRIES` do. A way that is out for its
        safety is then not scored further (ADR 0129); with time to spare the sheet has it all."""
        return budget.decided("short", self._passes_left(budget) < MAX_TRIES)

    def put_off(self, budget: Budget, seconds: float) -> None:
        """Leave the `LATE` scorers for the end, where that saves what there is too little of."""
        if not self.later_s and self.is_short(budget):
            self.later_s = max(seconds, 0.1)

    def time_for(self, budget: Budget, passes: int) -> bool:
        """Whether that many more passes fit beside the write-up."""
        return self.passes_left(budget) >= passes

    def passes_left(self, budget: Budget) -> int:
        return budget.decided("passes", self._passes_left(budget))

    def _passes_left(self, budget: Budget) -> int:
        if self.pass_s <= 0 or budget.time_left_s == float("inf"):
            return MAX_TRIES
        # A third to spare for a machine that gets busier, once a pass has been timed. The
        # estimate before that errs high by about as much, and a detour that runs out is set
        # aside (`_score_in_time`), so trying the first one loses nothing.
        spare = 1.3 if self.timed else 1.0
        return int(max(0.0, budget.time_left_s - WRITE_UP_S - self.later_s) / (spare * self.pass_s))


# --- the steps ---------------------------------------------------------------


def _repeat_cost_s(first_pass_s: float, manifest: Manifest, held_s: float = 0.0) -> float:
    """What another pass will cost: the first, less what this plan now holds.

    A forecast or a closure feed is fetched once a plan. Counting that against every later
    pass left a 10 km run in Portland with six hard crossings, 108 s in hand and no round
    tried. A router call names a line, and the next line is new, so those stay in. `held_s` is
    the same for the map and the skylines, which belong to the ground and not to the line.
    """
    fetched = sum(
        call.elapsed_s
        for call in manifest.tool_calls
        if not call.cached and "." in call.tool and not call.tool.startswith("graphhopper.")
    )
    return max(first_pass_s - fetched - held_s, first_pass_s / 4)


def _fresh(
    request: PlanRequest,
    profile: PreferenceProfile | None,
    snapshot: SnapshotPins | None,
    custom_model: CostingModel | None = None,
    ctx: ScorerContext | None = None,
    drawn_with: DrawnWith | None = None,
    route: Route | None = None,
) -> Scratchpad:
    """The loop's state before anything is drawn. The policy every routing call in the plan
    carries is resolved here, once (scope 6.4, 7.1): the model comes from the caller, because it
    is built from the profile and the run's own flags."""
    from longrun.core.models.plan import Manifest
    from longrun.core.models.profile import PreferenceProfile as Profile

    plan_id = uuid.uuid4().hex[:12]
    manifest = Manifest(snapshot=snapshot) if snapshot is not None else Manifest()
    # On the manifest, which the scratchpad persists, so an edit in another process reports
    # the vector the plan was drawn with rather than whatever the profile holds now.
    manifest.drawn_with = drawn_with
    request, policy = with_places(request, policy_for(request, custom_model, ctx, route))
    return Scratchpad(
        plan_id=plan_id,
        job_id=uuid.uuid4().hex[:12],
        request=request,
        profile=_overridden(
            profile if profile is not None else Profile(),
            request,
            manifest,
            None if ctx is None else ctx.standing.floors,
        ),
        policy=policy,
        locked=list(request.locked),
        manifest=manifest,
    )


def _overridden(
    profile: PreferenceProfile,
    request: PlanRequest,
    manifest: Manifest,
    floors: SafetyFloors | None = None,
) -> PreferenceProfile:
    """Scope 6.1's per-run overrides, applied to this plan and never to the disk.

    `apply_overrides` has existed since M1 with its "never writes to disk" promise and no
    caller outside its own tests, so `PlanRequest.overrides` was a field a request could
    carry and a plan would ignore. It is applied here rather than at the CLI so every
    entry point gets it, and recorded on the manifest so a sheet cannot report a threshold
    the profile does not hold.

    A floor violation degrades rather than raises: scope 6.3 lets a runner *raise* a floor
    and not lower one, and a refused override is a thing to tell them, not a reason to
    refuse the plan. One past a floor the runner raised themselves is applied and changes
    nothing, and that is said here as it is where a preference is saved.
    """
    from longrun.core.preferences.floors import past_a_floor

    applied, notes = apply_each_override(profile, request.overrides)
    manifest.degradation.extend(notes)
    for axis in sorted({key.partition(".")[0] for key in request.overrides}):
        value = getattr(getattr(applied, axis, None), "value", None)
        if floors is not None and isinstance(value, int | float):
            said = past_a_floor(axis, value, floors)
            manifest.degradation.extend([said] if said else [])
    return applied


def apply_each_override(
    profile: PreferenceProfile, overrides: dict[str, Any]
) -> tuple[PreferenceProfile, list[str]]:
    """`profile` under each override that holds, and a line for each that does not.

    One at a time, so a refused floor does not take the shade weight beside it down too.
    """
    from longrun.core.preferences.floors import FloorViolation
    from longrun.core.preferences.store import apply_overrides

    applied: list[str] = []
    refused: list[str] = []
    for key in sorted(overrides):
        value = overrides[key]
        axis, dot, part = key.partition(".")
        entry = getattr(profile, axis, None)
        if part == "weight" and entry is not None:
            # Of the entry and not of its value: scope 6.3 has every entry carry one.
            value = {"value": entry.value, "weight": value}
        elif dot and entry is not None and not hasattr(entry.value, "model_dump"):
            refused.append(_refused(key, value, f"{axis} has no {part!r}, only weight"))
            continue
        elif dot and entry is not None:
            # `sun.hot` changes one part of an entry; the rest of it is the profile's.
            value = {**entry.value.model_dump(), part: value}
            if part not in type(entry.value).model_fields:
                parts = ", ".join([*type(entry.value).model_fields, "weight"])
                refused.append(_refused(key, value[part], f"{axis} has no {part!r}, only {parts}"))
                continue
        try:
            profile = apply_overrides(profile, {axis if dot else key: value})
        except (ValueError, FloorViolation) as exc:
            # A value of the wrong type is a pydantic report several lines long; its first
            # complaint is the one a sheet has room for.
            errors = getattr(exc, "errors", None)
            refused.append(_refused(key, overrides[key], errors()[0]["msg"] if errors else exc))
        else:
            applied.append(key)
            entry = getattr(profile, axis, None)
            if dot and entry is not None and entry.inferred_from:
                # Named for this run, so remarks about it are silent even where the value is
                # the one the profile holds.
                rest = tuple(each for each in entry.inferred_from if each.part != part)
                entry = entry.model_copy(update={"inferred_from": rest})
                profile = profile.model_copy(update={axis: entry})
    if applied:
        refused.insert(0, "per-run overrides applied to this plan only: " + ", ".join(applied))
    return profile, refused


def _refused(key: str, value: Any, why: object) -> str:
    return (
        f"{REFUSED_SAID}{key} = {value}. {str(why).rstrip('.')}. This plan was made as if you had "
        "not set it"
    )


def _route(
    request: PlanRequest, router: Router | None, pad: Scratchpad, ctx: ScorerContext | None
) -> Route | None:
    """Scope 8.1 step 3, and only in generate mode - repair mode skips to step 4.

    Raises what the router raised, with a no-route narrowed to the pair that failed: the
    caller holds the scratchpad and says so on it.
    """
    if router is None or request.start is None or request.end is None:
        return None
    from longrun.core.routing.noroute import locate_failure

    waypoints = [request.start, *request.via, request.end]
    kept, costing = pad.policy, pad.policy.costing()
    #: What the last line drawn to a length had to say of it.
    note: list[str] = []

    def draw(areas: list[dict[str, Any]] | None) -> Route:
        if request.target_distance_km:
            line, note[:] = _shaped(request, router, pad, waypoints, areas)
            return line
        return router.route(waypoints, avoid_polygons=areas, custom_model=costing)

    try:
        line = draw_staying_off(pad, draw, ctx)
    except NoRouteError as failed:
        raise locate_failure(
            router.route, waypoints, failed, avoid_polygons=kept.areas, custom_model=costing
        ) from failed
    finally:
        # Now, because the names may have been looked up again along the line.
        pad.manifest.degradation.extend(pad.policy.notes)
    pad.manifest.degradation.extend(note)
    return line


def _settle_hills(pad: Scratchpad, router: Router | None) -> None:
    """Record that the opening line had to be drawn without the runner's hills, and draw every
    later one as it was: a line and its detours are one costing (ADR 0072)."""
    drawn = pad.manifest.drawn_with
    if drawn is None or not isinstance(router, CheckedHills) or not router.held:
        return
    from longrun.core.routing.custom_model import costing

    pad.manifest.drawn_with = router.settled(drawn)
    model = costing(pad.manifest.drawn_with, pad.profile)
    pad.policy = pad.policy.model_copy(update={"custom_model": model})


def _shaped(
    request: PlanRequest,
    router: Router,
    pad: Scratchpad,
    waypoints: list[LatLon],
    areas: list[dict[str, Any]] | None,
) -> tuple[Route, list[str]]:
    """The opening line at about the length asked for (scope 6.1, ADR 0068), and what the plan
    should say of that length."""
    from longrun.core.routing.shape import shape_to_distance

    #: Each line that was drawn without the hills it was asked with, and why.
    held: list[tuple[Route, str]] = []

    def draw(points: Any) -> tuple[Route, float]:
        line, summary = router.route_summaries(
            list(points), avoid_polygons=areas, custom_model=pad.policy.costing()
        )[0]
        if isinstance(router, CheckedHills) and router.held:
            held.append((line, router.held))
        fast = sum(m for key, m in summary.metres_by_class.items() if (key[0] or 0) >= 3)
        return line, fast / max(summary.length_m, 1.0)

    assert request.target_distance_km is not None
    target_m = request.target_distance_km * 1000.0
    shaped = shape_to_distance(
        draw,
        waypoints,
        target_m,
        target_m * request.distance_tolerance_pct / 100.0,
        joiner(router, areas, pad.policy.costing()),
    )
    if isinstance(router, CheckedHills):
        # The line kept, which is seldom the last one drawn.
        kept = shaped.drawn or shaped.route
        router.held = next((why for line, why in held if line is kept), None)
    pad.request = pad.request.model_copy(update={"shape_via": shaped.shape_via})
    return shaped.route, [shaped.note] if shaped.note else []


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
    over: Plan | None = None,
) -> ScoredRoute:
    """Steps 4, 5 and 9, which `score_once` already runs as one pass."""
    assert pad.route is not None
    kept: dict[str, Any] = {}
    if over is not None:
        kept = stands_on(over)
        if router is None:
            kept["elevations"] = _heights(_with_heights_of(over.route, pad.route), ctx)
    scored = score_once(
        pad.route,
        _with_locks(request, pad),
        ctx,
        start_at=start_at,
        router=router,
        manifest=manifest,
        **kept,
    )
    _adopt(pad, scored)
    return scored


def _heights(route: Route, ctx: ScorerContext) -> list[float | None]:
    """The terrain model's heights, and an earlier pass's where this machine has none."""
    read = sample_elevation(route, ctx.rasters)
    return [new if new is not None else p.ele_m for new, p in zip(read, route.points, strict=True)]


def _with_heights_of(known: Route, route: Route) -> Route:
    """`route` with no height but the ones `known` has at the same points.

    A supplied file has heights of its own, and scope 7.1 has none of them used.
    """
    at = {(p.lat, p.lon): p.ele_m for p in known.points}
    points = [p.model_copy(update={"ele_m": at.get((p.lat, p.lon))}) for p in route.points]
    return route.model_copy(update={"points": points})


def _next_stretch(pad: Scratchpad, search: _Search, *, last: bool = False) -> _Stretch | None:
    """Step 6's "collect worst segments, excluding locked ranges", one at a time.

    Ranked lexicographically by tier, then hard before soft - `rank_flags` already does
    that, and doing it any other way here would let a comfort flag outrank a safety one
    at the only point where the loop decides what to fix.

    Of the hard ones, ground nobody may run on comes first. Every hard flag has the same
    severity, so the later one was tried first: in Phoenix the rounds went to slivers of a
    wide road, and the plan kept 3.4 km of motorway. After `MAX_SHUT_TRIES` that led nowhere
    it comes after everything else. Shut pieces that no way round was found for one by one are
    asked about once more, joined: an estate may only have a way round all of it. So are pieces of
    dangerous road, before anything that matters less.

    A flag whose segment id no segment owns is a route-wide finding, which is a real
    thing several scorers emit; there is nothing to reroute around, so the loop looks
    past it rather than stopping.

    A gap in water or toilets takes its turn like the rest, once for each stop that could break
    it. The `last` try there is, or the last before too many led nowhere, is a hard dry gap's
    where it has had none.
    """
    if (last or search.nearly_exhausted) and (owed := _owed_a_try(pad, search)) is not None:
        return owed
    if search.exhausted:
        return None
    excluded = locked_segment_ids(pad.segments, pad.locked)
    index_of = {segment.id: i for i, segment in enumerate(pad.segments)}
    # A gap is over kilometres. A lock on the ground it begins on does not hold it. One that has
    # severity and no weight counts for nothing, and is no neighbour to widen a try by either.
    ranked = [
        each
        for each in rank_flags(pad.results, pad.segments, _total(pad))
        if (each.flag.segment_id not in excluded or is_gap(each.flag))
        and not each.weighted == 0.0 < each.flag.severity
    ]

    def turn(item: RankedFlag) -> int:
        if _is_shut(item.flag):
            return 0 if search.shut_tries < MAX_SHUT_TRIES else 2
        return 1

    # A stable sort: within each part the order is still `rank_flags`'s.
    ranked.sort(key=turn)
    pieces: list[RankedFlag] = []
    dangers: list[RankedFlag] = []

    for item in ranked:
        flag = item.flag
        if turn(item) != 0 and (wide := _joined(pad, search, pieces, ranked)) is not None:
            return wide
        if turn(item) != 0 and not (flag.kind is FlagKind.HARD and flag.tier is Tier.SAFETY):
            if (wide := _joined(pad, search, dangers, ranked)) is not None:
                return wide
        at = index_of.get(flag.segment_id)
        if is_gap(flag) and (past := _past_a_stop(pad, search, flag)) is not None:
            return past
        if at is None or flag.scorer in NOT_A_DETOURS_BUSINESS:
            continue
        segment = pad.segments[at]
        middle = segment.cum_start_m + segment.length_m / 2
        if search.has_tried(middle, shut=_is_shut(flag)):
            if _is_shut(flag):
                pieces.append(item)
            elif _is_dangerous_road(flag):  # past the scorer's misses too: its pieces used them
                dangers.append(item)
            continue
        if search.misses[flag.scorer] >= MAX_MISSES_PER_SCORER:
            continue
        return _Stretch(
            segment_id=segment.id,
            scorer=flag.scorer,
            hard=flag.kind is FlagKind.HARD,
            tier=flag.tier,
            spans=_spans(
                pad.segments,
                at,
                _alike(item, ranked),
                shut=_is_shut(flag),
            ),
        )
    return _joined(pad, search, pieces, ranked) or _joined(pad, search, dangers, ranked)


def _past_a_stop(pad: Scratchpad, search: _Search, flag: Flag) -> _Stretch | None:
    """A gap to be broken at the best place nobody has asked for yet, or `None` with none left."""
    if search.stops is None or search.misses[flag.scorer] >= MAX_MISSES_PER_SCORER:
        return None
    stops = search.stops.next_for(flag, pad)
    if not stops:
        return None
    hard, spans = flag.kind is FlagKind.HARD, [_Span(*flag.ground_m[0])]
    return _Stretch(flag.segment_id, flag.scorer, hard, flag.tier, spans, stops=stops)


def _owed_a_try(pad: Scratchpad, search: _Search) -> _Stretch | None:
    """A hard dry gap nothing was tried on, for the last try a plan has (ADR 0137).

    It ranks after everything that is a matter of safety, and a long line has more of those than a
    plan has tries. A gap in the line gets its round the same way (ADR 0123).
    """
    if search.spent or search.stops is None or search.stops.has_asked("water"):
        return None
    for item in rank_flags(pad.results, pad.segments, _total(pad)):
        if is_gap(item.flag) and item.flag.kind is FlagKind.HARD:
            if (found := _past_a_stop(pad, search, item.flag)) is not None:
                return found
    return None


def _joined(
    pad: Scratchpad, search: _Search, pieces: list[RankedFlag], ranked: list[RankedFlag]
) -> _Stretch | None:
    """The pieces around one of `pieces` as one stretch, however little of it is shut or dangerous,
    where that is more than was asked about, has not been itself, and can be."""
    index_of = {segment.id: i for i, segment in enumerate(pad.segments)}
    for item in pieces:
        at = index_of[item.flag.segment_id]
        segment = pad.segments[at]
        middle = segment.cum_start_m + segment.length_m / 2
        if any(t.start_m <= middle <= t.end_m for t in search.joined):
            continue
        alike, shut = _alike(item, ranked), _is_shut(item.flag)
        bridged = SHUT_BRIDGED_M if shut else DANGER_BRIDGED_M
        narrow, wide = (
            max(spans, key=lambda span: span.end_m - span.start_m)
            for spans in (
                _spans(pad.segments, at, alike, shut=shut),
                _spans(pad.segments, at, alike, shut=shut, share=0.0, between=bridged),
            )
        )
        if wide != narrow and not search.has_asked(wide) and _pins(pad, wide) is not None:
            flag = item.flag
            return _Stretch(segment.id, flag.scorer, True, flag.tier, [wide], joined=True)
    return None


def _is_shut(flag: Flag) -> bool:
    return flag.kind is FlagKind.HARD and flag.scorer in IMPASSABLE


def _is_dangerous_road(flag: Flag) -> bool:
    """A crossing is as dangerous and is no road: another one near it is not left with it."""
    return flag.kind is FlagKind.HARD and flag.scorer == "segment_hostility"


def _tries(pad: Scratchpad, stretch: _Stretch) -> list[_Tried]:
    """What asking about a stretch settles: all of it, or of shut ground only the shut parts."""
    if stretch.stops:
        return []  # Twenty kilometres with no tap: nobody asked about the roads on them.
    if stretch.runnable:
        return [_Tried(s.start_m, s.end_m) for s in stretch.spans]
    start_m, end_m = stretch.widest
    shut = {f.segment_id for r in pad.results for f in r.flags if _is_shut(f)}
    parts = [
        _Tried(s.cum_start_m, s.cum_end_m)
        for s in pad.segments
        if s.id in shut and s.cum_start_m >= start_m and s.cum_end_m <= end_m
    ]
    return [_Tried(start_m, end_m, shut=True), *parts]


def _alike(item: RankedFlag, ranked: list[RankedFlag]) -> frozenset[str]:
    return frozenset(
        r.flag.segment_id
        for r in ranked
        if r.flag.scorer == item.flag.scorer and r.flag.kind is item.flag.kind
    )


def _spans(
    segments: list[Segment],
    at: int,
    alike: frozenset[str],
    *,
    shut: bool = False,
    share: float = SHUT_SHARE,
    between: float | None = None,
) -> list[_Span]:
    """The segment alone, then the run of like neighbours when there is one.

    Ground nobody can run on is `shut`, and is left all at once: a cut inside it asks for a way
    from the middle of a motorway. So the run comes first there, however long it is, and over
    the short pieces between two parts of it while that `share` of it is shut. `between` says how
    short, where it is not what is usual.
    """
    most, usual = (float("inf"), SHUT_BRIDGED_M) if shut else (MAX_RUN_M, 0.0)
    between = usual if between is None else between

    def reach(step: int) -> int:
        """The last segment of the run, that way."""
        last = near = nxt = at
        while 0 <= nxt + step < len(segments):
            nxt += step
            low, high = min(nxt, first), max(nxt, at)
            if segments[high].cum_end_m - segments[low].cum_start_m > most:
                break
            if segments[nxt].id in alike:
                near = nxt
                run = segments[low : high + 1]
                like = sum(s.length_m for s in run if s.id in alike)
                if like >= share * sum(s.length_m for s in run):
                    last = nxt
                continue
            a, b = sorted((near, nxt))
            beside = sum(s.length_m for s in segments[a : b + 1]) - segments[near].length_m
            if beside > between:
                break
        return last

    first = at
    first = reach(-1)
    last = reach(1)
    alone = _Span(segments[at].cum_start_m, segments[at].cum_end_m)
    run = _Span(segments[first].cum_start_m, segments[last].cum_end_m)
    if run == alone:
        return [alone]
    return [run, alone] if shut else [alone, run]


def _flag_of(pad: Scratchpad, stretch: _Stretch) -> Flag | None:
    """The flag a stretch was picked for."""
    if stretch.stops:
        return stretch.stops[0].flag
    return _worst_flag(pad, stretch.segment_id, stretch.scorer)


def _worst_flag(pad: Scratchpad, segment_id: str, scorer: str) -> Flag | None:
    """The flag that made `_next_stretch` pick this segment, for the record of the attempt.

    Of the scorer it was picked for: a worse one of another, a gap in the water, was written down
    as what the planner had tried to go round, and it never goes round one.
    """
    ranked = rank_flags(pad.results, pad.segments, _total(pad))
    of_it = (r.flag for r in ranked if r.flag.segment_id == segment_id)
    return next((flag for flag in of_it if flag.scorer == scorer), None)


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


def _propose(
    pad: Scratchpad,
    router: Router,
    stretch: _Stretch,
    search: _Search,
    *,
    avoid: bool = True,
    prohibited: bool = False,
    layers: LayerStore | None = None,
) -> list[_Proposal]:
    """Whole candidate lines for one stretch, each costed exactly as the present one was.

    The line is cut at a pin either side, the router joins the pins around the stretch, and
    everything outside them is the present line, point for point. That is what keeps the
    runner's via points, the rounds already made and - in repair mode - the runner's own
    line. Asking the router for the whole route through two pins, as this did until M34,
    kept none of the three.

    What fails a cheap test is never scored: a detour that does not reach its pins, one that
    is longer than the runner tolerates for a complaint that is only a preference, and one
    that takes the route off its asked-for length, which `search.off_target` keeps so that the
    record says there was one. So does one that runs further along a street the runner asked to
    avoid, where that street could only be made dear.

    Closing a dangerous road closes the short pieces of it that lead to the quiet one beside
    it. Where that leaves nothing, or only ways past the length the run may be, the router is
    asked once more with the road dear and open.

    A prohibited way is first asked round with nothing closed. The graph has no walking on it, and
    closing a motorway closes the streets beside it and every way across: in Phoenix that left
    none. Where the map and the graph differ, the closed area is asked for after.

    A shut gate is asked round with the gate closed and nothing else, because the router goes
    through one where ways meet, and the public way past it is a few metres off (ADR 0150).

    A gap in water or toilets closes nothing: the pins either side of where the line comes nearest
    the stop are joined by way of it, near by and from further off, and the shorter comes first. By
    several stops it is one line with the shorter piece for each, and the ground between them stays.
    """
    assert pad.route is not None
    route = pad.route
    out: list[_Proposal] = []
    search.off_target = []
    more_of_it = _runs_further_along(pad, layers)

    def ask(span: _Span, *closed: dict[str, Any]) -> None:
        pins = _pins(pad, span)
        if pins is None:
            return
        a, b, *_ = pins
        between = route.model_copy(update={"points": _rebased(route.points[a : b + 1])})
        areas = [*pad.policy.avoid_polygons, *closed]
        paths = router.alternatives(
            between,
            None,
            k=PATHS_PER_SPAN,
            avoid_polygons=areas,
            custom_model=pad.policy.costing(),
        )
        join = joiner(router, areas, pad.policy.costing())
        offer(pins, between, (without_doubling(without_spurs(path), join) for path in paths), span)

    def ask_by(stops: tuple[Stop, ...], within: Sequence[float], ctx: ScorerContext) -> None:
        line = route
        parts: list[tuple[float, float, float]] = []
        areas, costing = list(pad.policy.avoid_polygons), pad.policy.costing()
        # From the last back, so that what is still to come is where it was.
        wall = route.length_m
        for stop in reversed(stops):
            pieces: list[tuple[Route, float, float]] = []
            for within_m in within:
                pins = _pins(pad, _Span(stop.at_m - within_m, stop.at_m + within_m))
                if pins is None or route.points[pins[1]].cum_dist_m > wall + TOUCH_M:
                    continue
                a, b, low, high = pins
                between = route.model_copy(update={"points": _rebased(route.points[a : b + 1])})
                for path in drawn_through(router, between, stop, areas, costing, ctx):
                    if _meets(between, path):
                        high = min(high, wall)
                        pieces.append(rejoin(line, a, b, path, low_m=low, high_m=high))
            if not pieces:
                return
            before_m = line.length_m
            line, start_m, end_m = min(pieces, key=lambda piece: piece[0].length_m)
            parts.insert(0, (start_m, end_m, line.length_m - before_m))
            wall = start_m
        made = _Proposal(line, parts[0][0], parts[-1][1], route.length_m, tuple(parts))
        consider(made, _Span(stops[0].at_m, stops[-1].at_m))

    def offer(
        pins: tuple[int, int, float, float], between: Route, paths: Iterable[Route], span: _Span
    ) -> None:
        a, b, low, high = pins
        for path in paths:
            if not _meets(between, path):
                continue
            line, start_m, end_m = rejoin(route, a, b, path, low_m=low, high_m=high)
            consider(_Proposal(line, start_m, end_m, route.length_m), span)

    def consider(made: _Proposal, span: _Span) -> None:
        line = made.route
        if _unwanted(pad, line, stretch, search) or any(
            _same_line(line, other.route) for other in out
        ):
            return
        if more_of_it(line):
            return
        if _off_target(pad, line):
            if not any(_same_line(line, other) for other in search.off_target):
                search.off_target.append(line)
            return
        out.append(made)
        if isinstance(router, CheckedHills) and router.held:
            note = (
                f"a way round km {span.start_m / 1000:.1f} was drawn without your hills "
                f"preference: {router.held}"
            )
            if note not in pad.manifest.degradation:
                pad.manifest.degradation.append(note)

    try:
        if stretch.stops and search.stops is not None:
            search.stops.ask(stretch.stops)
            alone = len(stretch.stops) == 1
            for within in [(each,) for each in LEAVES_WITHIN_M] if alone else [LEAVES_WITHIN_M]:
                ask_by(stretch.stops, within, search.stops.ctx)
            out.sort(key=lambda each: each.route.length_m)
        if prohibited or stretch.scorer == "legality":
            for span in stretch.spans:
                ask(span)
                if gates := _shut_gates(pad, span):
                    ask(span, *gates)
        for span in () if stretch.stops else stretch.spans:
            ask(span, *([detour_area(route, span.start_m, span.end_m)] if avoid else []))
        roomy = any(not _too_long(pad, search, each.route.length_m) for each in out)
        if avoid and stretch.hard and stretch.runnable and stretch.tier is Tier.SAFETY:
            if not roomy:
                span = stretch.spans[-1]
                area = detour_area(route, span.start_m, span.end_m, area_id="detour_dear")
                ask(span, {**area, "properties": {"multiply_by": DEAR}})
    except BudgetExceeded as exc:
        # The line in hand is scored and is a plan. What is over is the looking.
        search.spent = str(exc)
    # Where there is no time to score them all, it is the longest that go.
    out.sort(
        key=lambda each: each.route.length_m if _too_long(pad, search, each.route.length_m) else 0.0
    )
    search.off_target = sorted(search.off_target, key=lambda way: _miss_m(pad, way))
    del search.off_target[CANDIDATES_PER_ROUND:]
    return out[:CANDIDATES_PER_ROUND]


def _shut_gates(pad: Scratchpad, span: _Span) -> list[dict[str, Any]]:
    """An area for each shut gate the line goes through in a span."""
    gates = [
        place.position
        for result in pad.results
        if result.name == "legality"
        for place in result.waypoints
        if place.kind == "gate" and span.start_m <= place.cum_dist_m <= span.end_m
    ]
    return [gate_area(at, f"gate_{number}") for number, at in enumerate(gates)]


def _too_long(pad: Scratchpad, search: _Search, length_m: float) -> bool:
    """Whether a line is past the length this run may be, and longer than the one that stands.

    The length is the one the search began from, give or take the request's own tolerance: a
    runner who hands in 10 km has said how far they mean to run. A target distance is a
    constraint that `_off_target` keeps.
    """
    return length_m > max(_most_m(pad.request, search), _total(pad))


def _most_m(request: PlanRequest, search: _Search) -> float:
    if request.target_distance_km:
        return float("inf")
    return search.first_length_m * (1.0 + request.distance_tolerance_pct / 100.0)


def _opens(pad: Scratchpad, made: ScoredRoute) -> bool:
    """Whether a way leaves less of the run on ground nobody may be on: a place fewer, or most
    of it. Such a way is not weighed by its length, whichever flag it was asked for: 1.7 km of
    a road closed to walkers was kept in San Mateo because the way off it had been found
    under the same road's traffic (ADR 0097)."""
    before = shut_ground(pad.results, pad.segments)
    after = shut_ground(made.results, made.segments)
    gone = metres(before) - metres(after)
    return gone > 0 and (len(places(after)) < len(places(before)) or gone > metres(before) / 2)


def _silent(scored: ScoredRoute, made: ScoredRoute, *, opens: bool) -> tuple[list[str], list[str]]:
    """The scorers with no answer for a way that rule it out, and those that do not.

    A timetable does not, off closed ground, across a gap or with fewer hard flags. Kansas
    City's began a week after the run, and 3 km of dangerous road was kept because the way round
    it passed a stop (ADR 0090). Heat, traffic and closures nobody read always do.
    """
    # A crew's drives and the air flag nothing, so a way they are not known for looks no better
    # for it, and is weighed like any other.
    silent = hiding(scored, made)
    if TIMETABLES.issuperset(silent) and (opens or _on_better_ground(made, scored)):
        return [], silent
    return silent, []


def _on_better_ground(one: ScoredRoute, other: ScoredRoute) -> bool:
    """Whether one line has less shut ground than another, or as much and less with a hard flag,
    by the first tier that differs. In what the ground is worth, so that a crossing counts."""

    def bad(line: ScoredRoute) -> list[float]:
        spans = [shut_ground(line.results, line.segments)]
        spans += [hard_ground(line.results, line.segments, tier) for tier in sorted(Tier)]
        return [worth_m(each) for each in spans]

    differs = (a - b for a, b in zip(bad(one), bad(other), strict=True) if abs(a - b) > ALIKE_M)
    return next(differs, 0.0) < 0


def _costs_too_much(pad: Scratchpad, search: _Search, stretch: _Stretch, made: ScoredRoute) -> bool:
    """Whether a way is past the length this run may be and adds more than it takes off is
    worth: a metre a metre, and no dangerous place under `HARD_PLACE_M` (ADR 0097)."""
    if not (stretch.hard and stretch.runnable) or _opens(pad, made):
        return False
    if not _too_long(pad, search, made.route.length_m):
        return False
    before = hard_ground(pad.results, pad.segments, stretch.tier)
    after = hard_ground(made.results, made.segments, stretch.tier)
    return made.route.length_m - _total(pad) > pays_m(before, after)


def _distance(pad: Scratchpad, search: _Search) -> Distance:
    """What was asked of the run's length. The first line says how long where no distance does."""
    share = pad.request.distance_tolerance_pct / 100.0
    target_m = (pad.request.target_distance_km or 0.0) * 1000.0
    return Distance(
        target_m=target_m,
        allowed_m=target_m * share,
        least_m=search.first_length_m * (1.0 - share),
        own=search.supplied,
    )


def _left_for(
    weighed: Mapping[str, Candidate], kept: str, distance: Distance, said: Mapping[str, LeftFor]
) -> dict[str, LeftFor]:
    """Why each line was left for a way that was taken, where its scores do not say it."""
    if kept == "original":
        return dict(said)
    found: dict[str, LeftFor] = {}
    for label, each in weighed.items():
        if label != kept and (why := left_for_length(each, weighed[kept], distance)):
            found[label] = why
    return found | dict(said)


def _left_out(
    pad: Scratchpad, search: _Search, stretch: _Stretch, way: Route, made: ScoredRoute | None = None
) -> Aside:
    """The record of a way left for its length, or unscored for the distance asked for."""
    assert pad.route is not None
    search.refused.append(way)
    # A way past water, or by a point, leaves no ground that it was drawn to leave.
    ground = [] if stretch.past else hard_ground(pad.results, pad.segments, stretch.tier)
    still = None if made is None else hard_ground(made.results, made.segments, stretch.tier)
    return Aside("target" if made is None else "length", goes_round(pad.route, ground, way, still))


def _off_target_ways(
    pad: Scratchpad, search: _Search, stretch: _Stretch, *, after: int
) -> tuple[list[Scored], dict[str, Aside]]:
    """What `_propose` left out for the target distance, as lines passed over. `after` is how
    many alternatives have a number already."""
    ways: list[Scored] = [
        (f"alternative {after + number}", way, [])
        for number, way in enumerate(search.off_target, start=1)
    ]
    return ways, {label: _left_out(pad, search, stretch, way) for label, way, _ in ways}


def _runs_further_along(pad: Scratchpad, layers: LayerStore | None) -> Callable[[Route], bool]:
    """Whether a line has more of an avoided street than the present one. Asked only when the
    street is dear and not closed: a detour with 20 to 1 against it still ran back along Ward
    Parkway, because what it was sent round was closed."""
    from longrun.core.routing.avoid import LOOSENED

    names = pad.request.avoid_names
    if not any((a.get("properties") or {}).get(LOOSENED) for a in pad.policy.avoid_polygons):
        return lambda _: False
    assert pad.route is not None
    read = readings(pad.policy)
    standing = metres_along(pad.route, names, layers, read)
    return lambda line: metres_along(line, names, layers, read) > standing + 1.0


def _pins(pad: Scratchpad, span: _Span) -> tuple[int, int, float, float] | None:
    """Point indices to leave the line at and rejoin it, clear of what may not move, and the
    metres either side that a detour may reach back to.

    A locked range and a point the runner asked to pass are both walls: the pin stops at
    them. `None` when one is *inside* the span, where closing the span would break it.

    A detour may reach back into the loop's own lock, on a stretch an earlier round moved. It
    is there so that no round undoes another, not because anybody wants that ground: treated
    as the runner's, it kept 1.2 km of an 80 km line that the next detour ran straight back.
    """
    assert pad.route is not None
    walls = _walls(pad, span)
    if walls is None:
        return None
    pin_low, pin_high, low, high = walls
    points = pad.route.points
    # `index_at_distance` rounds down. Of a wall a hair before its own point that is the point
    # before it, which at a gap is the far side of the gap.
    a = index_at_distance(pad.route, max(pin_low, span.start_m - DETOUR_MARGIN_M) + TOUCH_M)
    b = index_at_distance(pad.route, min(pin_high, span.end_m + DETOUR_MARGIN_M) + TOUCH_M)
    # And at the near pin it could step inside a lock.
    if points[a].cum_dist_m < pin_low - TOUCH_M and a + 1 < b:
        a += 1
    return (a, b, low, high) if b - a >= 1 else None


def _walls(pad: Scratchpad, span: _Span) -> tuple[float, float, float, float] | None:
    """How far either side of a span the pins may be, and how far a detour may reach back past
    them, in metres along the line. `None` where what may not move is inside the span."""
    assert pad.route is not None
    low, high = 0.0, pad.route.length_m
    loops = [lock for lock in pad.locked if lock.source == "loop"]
    pin_low, pin_high = low, high
    for lock in pad.locked:
        own = lock in loops
        if lock.end_m <= span.start_m + TOUCH_M:
            pin_low = max(pin_low, lock.end_m)
            low = low if own else max(low, lock.end_m)
        elif lock.start_m >= span.end_m - TOUCH_M:
            pin_high = min(pin_high, lock.start_m)
            high = high if own else min(high, lock.start_m)
        else:
            return None
    for via in pad.request.via:
        at = distance_along(pad.route, via)
        if at is None or _off_line_m(pad.route, via) > THROUGH_M:
            continue
        if at <= span.start_m + TOUCH_M:
            low = max(low, at)
        elif at >= span.end_m - TOUCH_M:
            high = min(high, at)
        else:
            return None
    return max(pin_low, low), min(pin_high, high), low, high


def _off_line_m(route: Route, point: LatLon) -> float:
    return off_line_m(route.points, point.lat, point.lon)


def _rebased(points: list[Any]) -> list[Any]:
    origin = points[0].cum_dist_m
    return [p.model_copy(update={"cum_dist_m": p.cum_dist_m - origin}) for p in points]


def _meets(asked: Route, path: Route, within_m: float = JOIN_M) -> bool:
    ends = ((asked.points[0], path.points[0]), (asked.points[-1], path.points[-1]))
    return all(haversine_m(a.lat, a.lon, b.lat, b.lon) <= within_m for a, b in ends)


def _same_line(a: Route, b: Route) -> bool:
    """Whether two lines run along the same streets, by ground and not by points.

    The same detour cut from two different pins is the same choice, and its points fall a
    few metres apart along it.
    """
    if abs(a.length_m - b.length_m) > SAME_LINE_M:
        return False
    steps = max(2, int(a.length_m / SAME_LINE_EVERY_M))
    return all(
        haversine_m(*p, *q) <= SAME_LINE_M
        for p, q in zip(_along(a, steps), _along(b, steps), strict=True)
    )


def _along(route: Route, steps: int) -> list[tuple[float, float]]:
    """That many positions, evenly spread from the start of the line to its end."""
    import numpy as np

    cum = [p.cum_dist_m for p in route.points]
    at = np.linspace(0.0, route.length_m, steps)
    lat = np.interp(at, cum, [p.lat for p in route.points])
    lon = np.interp(at, cum, [p.lon for p in route.points])
    return list(zip(lat.tolist(), lon.tolist(), strict=True))


def _unwanted(pad: Scratchpad, line: Route, stretch: _Stretch, search: _Search) -> bool:
    """Whether a candidate is out before anything scores it."""
    assert pad.route is not None
    if _same_line(line, pad.route):
        # A gap on a straight road is joined by the line that was meant.
        return len(gap_indices(line)) >= len(gap_indices(pad.route))
    if stretch.hard or pad.request.target_distance_km:
        return False
    tolerance = float(pad.profile.detour_tolerance_pct.value) / 100.0
    return line.length_m > max(search.first_length_m * (1.0 + tolerance), pad.route.length_m)


def _off_target(pad: Scratchpad, line: Route, *, more_than_now: bool = True) -> bool:
    """The asked-for length is a constraint, so a detour may not break it - or break it
    further, on a line that never met it."""
    target_km = pad.request.target_distance_km
    if not target_km:
        return False
    assert pad.route is not None
    allowed = target_km * 1000.0 * pad.request.distance_tolerance_pct / 100.0
    if more_than_now:
        allowed = max(allowed, _miss_m(pad, pad.route))
    return _miss_m(pad, line) > allowed


def _miss_m(pad: Scratchpad, line: Route) -> float:
    return abs(line.length_m - (pad.request.target_distance_km or 0.0) * 1000.0)


def _index_of(label: str) -> int:
    return int(label.rsplit(" ", 1)[1]) - 1


def _settle(pad: Scratchpad, search: _Search, taken: _Proposal, reason: str) -> None:
    """Move everything measured in metres onto the line just adopted, and lock what is new.

    A detour changes the line's length, so every lock after it named different ground from
    then on: a range the runner locked at 12 km was protecting whatever had slid there. And
    the lock a round adds is on the *new* stretch; it used to be on the metres of the span
    that is no longer in the route.
    """
    assert pad.route is not None
    whole = (taken.start_m, taken.end_m, pad.route.length_m - taken.before_m)
    # From the last back: a piece moves what is after it and nothing before.
    for piece in reversed(taken.parts or (whole,)):
        _shift(pad, search, *piece, reason)
    search.refused.clear()

    # A shaping point the line no longer passes would drag a redraw back to where it was.
    shape = [
        point if _off_line_m(pad.route, point) <= THROUGH_M else _nearest(pad.route, point)
        for point in pad.request.shape_via
    ]
    pad.request = pad.request.model_copy(update={"shape_via": shape})


def _shift(pad: Scratchpad, search: _Search, a: float, b: float, delta: float, reason: str) -> None:
    """One piece of the line went, from `a` to `b`, and what came is `delta` metres longer."""

    def moved(start: float, end: float) -> tuple[float, float]:
        return (
            start + delta if start > b - TOUCH_M else min(start, a),
            end + delta if end > a + TOUCH_M else min(end, a),
        )

    def moved_lock(lock: Any) -> Any:
        start, end = moved(lock.start_m, lock.end_m)
        if a + TOUCH_M < lock.end_m < b - TOUCH_M:
            # Only the loop's own can end inside what was replaced, where a detour ran back
            # along it (`_pins`). What is left of it is what the new lock covers.
            end = max(b + delta, start + 1.0)
        return lock.model_copy(update={"start_m": start, "end_m": end})

    pad.locked = [moved_lock(lock) for lock in pad.locked]
    search.tried = [_Tried(*moved(t.start_m, t.end_m), shut=t.shut) for t in search.tried]
    search.joined = [_Tried(*moved(t.start_m, t.end_m), shut=True) for t in search.joined]
    if search.still_avoided is not None:
        search.still_avoided = [
            (_Span(*moved(span.start_m, span.end_m)), why) for span, why in search.still_avoided
        ]
    search.less_safe = [
        (_Span(*moved(span.start_m, span.end_m)), worse) for span, worse in search.less_safe
    ]
    search.brought = [
        (_Span(*moved(span.start_m, span.end_m)), by, more_m, new)
        for span, by, more_m, new in search.brought
    ]
    pad.request = pad.request.model_copy(
        update={"locked": [moved_lock(lock) for lock in pad.request.locked]}
    )
    # The one lock in this tree that is the loop's own rather than the runner's: nobody
    # asked for it, and "unlock what I locked" must not take it back.
    pad.lock(a, max(b + delta, a + 1.0), reason=reason, source="loop")


def _nearest(route: Route, point: LatLon) -> LatLon:
    near = min(route.points, key=lambda p: haversine_m(point.lat, point.lon, p.lat, p.lon))
    return LatLon(lat=near.lat, lon=near.lon)


def _arbitrate(
    pad: Scratchpad,
    search: _Search,
    request: PlanRequest,
    ctx: ScorerContext,
    *,
    start_at: datetime,
    router: Router | None,
    manifest: Manifest,
    scored: ScoredRoute,
    candidates: list[Route],
    stretch: _Stretch,
    sites: CallSites,
) -> tuple[str | None, ScoredRoute]:
    """Score the field and choose - and when the choice was close, say so on the sheet.

    Returns the adopted candidate's label and its scoring, or `None` and the route as it
    stands when the original holds. A close call is settled the same way and recorded in
    `pad.trade_offs` with what was kept (ADR 0067).

    One that is better and past the length this run may be has to pay for it: what it takes
    off is worth the metres it adds (`_costs_too_much`), or it is recorded and not taken.

    One with nothing measured for it (`gains`) is recorded and not taken, however it comes out.
    """
    from longrun.core.plan import leaning

    segment_id, span = stretch.segment_id, stretch.widest
    total = _total(pad)

    def lined_up(
        label: str,
        results: list[ScorerResult],
        segments: list[Segment],
        route: Route | None,
        against: Candidate | None = None,
    ) -> Candidate:
        length_m = total if route is None else route.length_m
        leans = leaning.costs(pad.profile, results, segments, length_m, total)
        made = score_candidate(label, results, segments, length_m, route, against)
        return made.model_copy(update={"leans": leans})

    distance = _distance(pad, search)
    field: list[Candidate] = [lined_up("original", pad.results, pad.segments, pad.route)]
    scoredby: dict[str, ScoredRoute] = {}
    unchecked: dict[str, None] = {}
    #: Ways that less is known of. They are for when there is no other as good for the ground.
    doubtful: list[tuple[Candidate, ScoredRoute]] = []
    #: Those with something to be said for them.
    gaining: set[str] = set()
    overlong: list[Scored] = []
    #: Why ways there were are not among those to show.
    unseen: set[Nothing] = set()
    #: Every way that was scored and could be taken, for what is said of it.
    weighed = {"original": field[0]}
    aside: dict[str, Aside] = {}
    before = _failed_checks(scored)
    #: What each way scored in full took. One left for its safety says nothing of the next.
    took: list[float] = []
    enough = (
        _out_for_safety(pad, field[0], before, runnable=stretch.runnable)
        if search.is_short(ctx.budget)
        else None
    )
    for index, candidate in enumerate(candidates):
        label = f"alternative {index + 1}"
        began = ctx.budget.elapsed_s
        pass_result = _score_in_time(
            candidate,
            pad,
            request,
            ctx,
            start_at=start_at,
            router=router,
            manifest=manifest,
            standing=scored,
            original=pad.route,
            enough=enough,
            later_s=search.later_s,
            search=search,
        )
        if pass_result is None or not pass_result.cut:
            took.append(ctx.budget.elapsed_s - began)
        else:
            search.saw_cut(ctx.budget.elapsed_s - began)
        # Scope 7.9: a line that fails a check this one passes is not an improvement.
        if pass_result is None:
            unseen.add("not_scored")
            if search.spent is not None:
                break  # The next way would want the same answers.
            continue
        opens = _opens(pad, pass_result)
        if _newly_failed(pass_result, before, weighed=stretch.runnable and not opens):
            unseen.add("fails_check")
            continue
        entry = lined_up(
            label, pass_result.results, pass_result.segments, pass_result.route, field[0]
        ).model_copy(update={"drawn": line_digest(pass_result.route)})
        weighed[label] = entry
        if pass_result.cut:
            scoredby[label] = pass_result
            field.append(entry)
            continue
        better = gains(entry, field[0], distance)
        # And one that a scorer got no answer for only *looks* clean.
        silent, doubts = _silent(scored, pass_result, opens=opens)
        if silent:
            unseen.add("less_known")
            if better:
                unchecked.update(dict.fromkeys(silent))
            continue
        if better:
            gaining.add(label)
        if better and _costs_too_much(pad, search, stretch, pass_result):
            overlong.append((label, pass_result.route, pass_result.results))
            aside[label] = _left_out(pad, search, stretch, pass_result.route, pass_result)
            continue
        if doubts:
            doubtful.append((entry, pass_result))
            continue
        scoredby[label] = pass_result
        field.append(entry)

    if took:
        search.saw_pass(sum(took) / len(took))

    known = [scoredby[e.label] for e in field[1:] if e.label in gaining]
    for entry, pass_result in doubtful:
        if any(not _on_better_ground(pass_result, each) for each in known):
            overlong.append((entry.label, pass_result.route, pass_result.results))
            continue
        scoredby[entry.label] = pass_result
        field.append(entry)

    # A way no better than the line is no answer to why the better one was not taken.
    if unchecked and not any(e.label in gaining for e in field):
        ctx.budget.note(_unchecked(span, unchecked))
    dropped, for_target = _off_target_ways(pad, search, stretch, after=len(candidates))
    aside |= for_target

    if len(field) == 1:
        assert pad.route is not None
        pad.attempts.append(
            attempt(
                round=pad.round + 1,
                segment_id=segment_id,
                span=span,
                kept=("original", pad.route, pad.results),
                passed_over=[*overlong, *dropped],
                flag=_flag_of(pad, stretch),
                past=stretch.past,
                tier=stretch.tier,
                aside=aside,
                weighed=weighed,
                nothing=_first_of(unseen),
            )
        )
        return None, scored

    # `describe=None` is the deterministic path, and `compare` already owns the fallback
    # string - so an absent call site needs no Null object reproducing it (ADR 0015).
    # A way ahead only because its metres moved every flag along the run is no choice at all.
    line = field[0]
    choice = [
        each
        for each in field
        if each is line or each.label in gaining or each.tier_key() >= line.tier_key()
    ]
    better_ways = [each for each in field[1:] if each.label in gaining]
    best = nearer = best_of(better_ways, distance) if better_ways else line
    decision = arbitrate(choice, segment_id=segment_id, describe=sites.describe, taken=best.label)

    adopted = None if best is line else best.label
    trade_off = decision.trade_off
    remarks: dict[str, LeftFor] = {}
    settled = leaning.settle(field, best.label, search.leaned)
    if settled:
        nearer, topics = settled
        trade_off = TradeOff(
            segment_id=segment_id,
            option_a=best.label,
            option_b=nearer.label,
            comparison=f"{in_numbers(best, nearer)}; as good as each other otherwise, so what you "
            f"said after earlier runs settled it ({topics})",
        )
        adopted = None if nearer.label == "original" else nearer.label
        remarks = {"original": "remarks", best.label: "remarks"}
    search.leaned = leaning.given_up(nearer, best, field[0], search.leaned)
    if trade_off is not None:
        pad.trade_offs.append(trade_off.model_copy(update={"chosen": adopted or "original"}))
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
        passed_over=[
            *overlong,
            *((label, *each) for label, each in lines.items() if label != kept),
            *dropped,
        ],
        flag=_flag_of(pad, stretch),
        past=stretch.past,
        tier=stretch.tier,
        aside=aside,
        weighed=weighed,
        left_for=_left_for(weighed, kept, distance, remarks),
    )
    if adopted is None:
        search.refused += [each.route for each in scoredby.values()]
        pad.attempts.append(record)
        return None, scored

    chosen = scoredby[adopted]
    if unanswered(scored, chosen):
        ctx.budget.note(_less_known(span, scored, chosen))
    pad.attempts = [*carried(pad.attempts, pad.route, chosen.route), record]
    _adopt(pad, chosen)
    return adopted, chosen


def _adopt(pad: Scratchpad, scored: ScoredRoute) -> None:
    pad.route = scored.route
    pad.segments = scored.segments
    pad.etas = scored.etas
    pad.coverage = scored.coverage
    for result in scored.results:
        pad.put_result(result)


def _score_in_time(
    candidate: Route,
    pad: Scratchpad,
    request: PlanRequest,
    ctx: ScorerContext,
    *,
    start_at: datetime,
    router: Router | None,
    manifest: Manifest,
    standing: ScoredRoute,
    original: Route | None,
    otherwise: str = "the last detour tried was set aside: the plan ran out before it was scored",
    enough: Callable[[ScoredRoute], bool] | None = None,
    later_s: float = 0.0,
    search: _Search | None = None,
    needed: bool = False,
) -> ScoredRoute | None:
    """One more scoring - a detour's, or this line's at another hour - or `None` when time or
    calls ran out before it was finished. `otherwise` is then what the sheet says.

    Under a deadline `WRITE_UP_S` short of the plan's own, because half a scoring is worth
    nothing and the plan it would have improved still has to be written. What the cut says
    is about the attempt, so the sheet does not claim the kept line went unscored.

    `original` is what lets check 10 mean anything for a detour: a candidate is a proposal to
    move the line, and a lock says which parts of it may not move. `enough` is `score_once`'s.
    With `later_s` the `LATE` scorers wait for the line that is kept, and that is kept for them.
    `search` is over where the calls are what ran out. `needed` is a start out of what the standing
    one is in, and is not set aside for an answer there was no call left to ask for.
    """
    noted = len(manifest.degradation)
    ctx.budget.reserve_s = WRITE_UP_S + later_s
    try:
        scored = score_once(
            candidate,
            _with_locks(request, pad),
            ctx,
            start_at=start_at,
            router=router,
            manifest=manifest,
            original=original,
            **stands_on(standing),
            # The untouched stretches keep the heights the last pass gave them.
            elevations=None if router is not None else _heights(candidate, ctx),
            enough=enough,
            stand_ins={r.name: r for r in standing.results if later_s and r.name in LATE},
        )
        if enough is not None and scored.cut:
            return scored
        # `True` for the clock, or which calls there are none left of.
        spent = ctx.budget.decided("spent", ctx.budget.time_left_s <= 0 or ctx.budget.calls_spent)
        if not (spent and hiding(standing, scored)) or (needed and isinstance(spent, str)):
            return scored
        if isinstance(spent, str) and search is not None:
            search.spent = spent
    finally:
        ctx.budget.reserve_s = 0.0
    del manifest.degradation[noted:]
    ctx.budget.note(otherwise)
    return None


def _first_of(unseen: Collection[Nothing]) -> Nothing:
    """The one to say where ways were left for more than one: what more time could change first."""
    order: tuple[Nothing, ...] = ("not_scored", "less_known", "fails_check")
    return next((why for why in order if why in unseen), "no_alternative")


def _failed_checks(scored: ScoredRoute) -> frozenset[int]:
    if scored.verify is None:
        return frozenset()
    return frozenset(c.number for c in scored.verify.results if c.status == "failed")


def _newly_failed(made: ScoredRoute, before: frozenset[int], *, weighed: bool) -> frozenset[int]:
    """The checks a way fails that the line it is for did not, and that rule it out.

    A dangerous crossing on the way off ground nobody can run on is not one. It is flagged, and
    can be crossed with care: a plan for Phoenix kept 3.4 km of motorway because the way off it
    crossed a main road.
    """
    new = _failed_checks(made) - before
    return new if weighed else new - {CROSSINGS_CHECK}


def _out_for_safety(
    pad: Scratchpad,
    standing: Candidate,
    before: frozenset[int],
    *,
    runnable: bool,
    by_flags: bool = True,
) -> Callable[[ScoredRoute], bool]:
    """Whether a way is refused whatever the scorers that have not looked at it yet would say
    (ADR 0129). Asked of `score_once` when the safety scorers and the checks have been.

    It fails a check that rules it out; or it has a hard safety flag more than the whole of the
    standing line. The scorers to come can only add to those, and they are the first thing
    compared (scope 8.4), so nothing else has a say. `by_flags` is whether flags decide here: a
    line nobody can follow is mended whatever its flags. A way off shut ground is always scored
    in full, because for some of those they do not.
    """

    def enough(made: ScoredRoute) -> bool:
        if _opens(pad, made):
            return False
        if _newly_failed(made, before, weighed=runnable):
            return True
        entry = score_candidate("", made.results, made.segments, made.route.length_m)
        safety = int(Tier.SAFETY)
        return by_flags and entry.tiers[safety].hard_count > standing.tiers[safety].hard_count

    return enough


def _less_known(span: tuple[float, float], standing: ScoredRoute, made: ScoredRoute) -> str:
    start, end = (m / 1000.0 for m in span)
    silent = silent_sources(standing, made, unanswered(standing, made))
    return (
        f"the way round km {start:.1f} to {end:.1f} was taken for the ground it leaves, and less "
        f"is known of it: {', '.join(silent)} had an answer for the line before and none for this "
        "one"
    )


def _unchecked(span: tuple[float, float], silent: Iterable[str]) -> str:
    start, end = (m / 1000.0 for m in span)
    return (
        f"a way round km {start:.1f} to {end:.1f} was found and not taken, because it could not "
        f"be checked: {', '.join(silent)} had an answer for this line and none for that one"
    )


def _choose_start(
    pad: Scratchpad, request: PlanRequest, scored: ScoredRoute, but: Collection[datetime] = ()
) -> StartChoice | None:
    """Scope 8.1 step 7, when the runner gave a window and there is a sweep to choose from. `but`
    is the starts that could not be checked."""
    if request.start_window is None:
        return None
    from longrun.core.plan.constraints import start_of
    from longrun.core.plan.start_time import candidate_rows, choose_start, heat_floor, moment_of

    rows = [
        row
        for row in candidate_rows(pad.result("start_time_optimizer"))
        if moment_of(row, scored.etas[0], request.start_window) not in but
    ]
    return choose_start(
        rows,
        etas=scored.etas,
        profile=pad.profile,
        constraints=request.time_constraints,
        window=request.start_window,
        place=start_of(scored.route),
        warned=_warned(pad),
        floor_c=heat_floor(pad.results),
    )


def _warned(pad: Scratchpad) -> list[tuple[datetime | None, datetime | None]]:
    """When each weather warning on the line is in force."""
    from longrun.core.scorers.hazards import WARNING_CODES

    hazards = pad.result("hazards")
    flags = [] if hazards is None else hazards.flags
    return [f.holds for f in flags if f.holds and f.reason_code in WARNING_CODES]


def _safer_in(
    pad: Scratchpad, request: PlanRequest, scored: ScoredRoute, start: datetime
) -> str | None:
    """What the standing start is in that another is not, by the first of the safety tier's
    questions to tell them apart (ADR 0152). `None` where it is no safer."""
    from longrun.core.plan.constraints import start_of
    from longrun.core.plan.start_time import candidate_rows, safety_of

    asked = partial(
        safety_of,
        rows=candidate_rows(pad.result("start_time_optimizer")),
        etas=scored.etas,
        constraints=request.time_constraints,
        window=request.start_window,
        place=start_of(scored.route),
        warned=_warned(pad),
    )
    pairs = zip(asked(start), asked(scored.etas[0]), _WORSE_BY, strict=True)
    ours, theirs, why = next((each for each in pairs if each[0] != each[1]), (0, 0, None))
    if why is None or ours > theirs:
        return None
    return f"{why} more than it does" if ours else why


#: What the start left is said to be in, for each of `safety_of`'s numbers.
_WORSE_BY = (
    "is out in a weather warning",
    "breaks a time limit",
    "runs along a closed road",
    "runs along tidal ground near high water",
)


def _after(choice: StartChoice, passed: Sequence[datetime]) -> StartChoice:
    """The choice, with the starts it was made without: what it says of every start in the window
    is of those that were left."""
    if not passed:
        return choice
    but = ", ".join(f"{at:%H:%M}" for at in passed)
    # Not of a weather warning: that is known of every start, and the one taken is in it too.
    reason = choice.reason.replace(
        "every start in the window meets", "every other start that could be checked meets"
    )
    reason = reason.replace("Every start that is clear", "Every other start that is clear")
    return choice.model_copy(
        update={
            "reason": f"the best but for {but}, which could not be checked: {reason}",
            "considered": choice.considered + len(passed),
        }
    )


def _avoided(pad: Scratchpad, layers: LayerStore | None, line: Route | None = None) -> list[_Span]:
    """Where a line, or the one that stands, is on ground the runner asked to stay off."""
    route = line if line is not None else pad.route
    assert route is not None
    spans = avoided_spans(route, pad.request, layers, readings(pad.policy))
    return [_Span(start, end) for start, end in spans]


def _metres_of(spans: Iterable[_Span]) -> float:
    return sum(span.end_m - span.start_m for span in spans)


def _free_of_walls(pad: Scratchpad, span: _Span) -> list[_Span]:
    """The parts of a stretch that may move: not what the runner locked, and either side of a point
    they asked to pass."""
    assert pad.route is not None
    held = [(lock.start_m, lock.end_m) for lock in pad.locked if lock.source != "loop"]
    for via in pad.request.via:
        at = distance_along(pad.route, via)
        if at is not None and _off_line_m(pad.route, via) <= THROUGH_M:
            held.append((at, at))
    parts, begins = [], span.start_m
    for start, end in sorted(held):
        if end < begins or start > span.end_m:
            continue
        parts.append(_Span(begins, min(start, span.end_m)))
        begins = max(begins, end)
    parts.append(_Span(begins, span.end_m))
    # What is left of a street between two walls may be too short to be a stretch of it.
    return [p for p in parts if p == span or p.end_m - p.start_m >= RUN_M]


def _next_avoided(pad: Scratchpad, search: _Search, layers: LayerStore | None) -> _Stretch | None:
    """The longest stretch on avoided ground that may move and has not been asked about."""
    asked = [span for span, _ in search.still_avoided or ()]
    left = [
        part
        for span in _avoided(pad, layers)
        for part in _free_of_walls(pad, span)
        if not any(a.start_m <= (part.start_m + part.end_m) / 2 <= a.end_m for a in asked)
    ]
    if not left:
        return None
    worst = max(left, key=lambda part: part.end_m - part.start_m)
    middle = (worst.start_m + worst.end_m) / 2
    at = next((s for s in pad.segments if s.cum_end_m >= middle), pad.segments[-1])
    # The tier is of no flag. It is what the ground of a way is weighed by (`_left_out`).
    return _Stretch(at.id, AVOIDED[0], True, Tier.SAFETY, [worst])


def _clear_of(pad: Scratchpad, part: _Span, others: Sequence[_Span]) -> list[tuple[float, float]]:
    """Where to leave the line and join it again round one stretch, nearest first: on the good
    ground beside it, and then as far off as any detour may be, past whatever is avoided there."""
    assert pad.route is not None
    walls = _walls(pad, part)
    if walls is None:
        return []
    low, high = walls[0], walls[1]
    before = max((o.end_m for o in others if o.end_m <= part.start_m + TOUCH_M), default=0.0)
    after = min(
        (o.start_m for o in others if o.start_m >= part.end_m - TOUCH_M),
        default=pad.route.length_m,
    )
    near = (
        max(low, part.start_m - min(DETOUR_MARGIN_M, (part.start_m - before) / 2)),
        min(high, part.end_m + min(DETOUR_MARGIN_M, (after - part.end_m) / 2)),
    )
    start, end = part.start_m - DETOUR_MARGIN_M, part.end_m + DETOUR_MARGIN_M
    for other in reversed(others):
        if other.start_m <= start < other.end_m + JOIN_M:
            start = other.start_m - JOIN_M
    for other in others:
        if other.start_m - JOIN_M < end <= other.end_m:
            end = other.end_m + JOIN_M
    wide = max(low, start), min(high, end)
    return [near] if wide == near else [near, wide]


def _ways_off(
    pad: Scratchpad,
    router: Router,
    stretch: _Stretch,
    search: _Search,
    layers: LayerStore | None,
) -> list[tuple[_Proposal, float]]:
    """Whole lines that are on less of what the runner asked to avoid, and the metres each still
    has, the least first.

    Nothing is closed but what they asked for, so the way round is the nearest there is. Where
    there is none and an end of it is on a street they named, that street is opened near there and
    kept dear, as it is for a line drawn from such a place (`avoided.open_if_shut`). A way that
    takes the run off its asked-for distance is left out, and kept in `search.off_target`.
    """
    assert pad.route is not None
    [part] = stretch.spans
    others = _avoided(pad, layers)
    has_m = _metres_of(others)
    worth_m_ = min(RUN_M, (part.end_m - part.start_m) / 2)
    search.off_target = []
    out: list[tuple[_Proposal, float]] = []

    def ask(start_m: float, end_m: float, areas: list[dict[str, Any]]) -> None:
        walls = _walls(pad, part)
        assert pad.route is not None and walls is not None
        route, (a, b) = with_points_at(pad.route, start_m, end_m)
        if a >= b:
            return
        between = route.model_copy(update={"points": _rebased(route.points[a : b + 1])})
        costing = pad.policy.costing()
        paths = router.alternatives(
            between, None, k=PATHS_PER_SPAN, avoid_polygons=areas, custom_model=costing
        )
        join = joiner(router, areas, costing)
        for path in (without_doubling(without_spurs(path), join) for path in paths):
            # Nearer than a detour's: with the street closed the router begins on the next one.
            if not _meets(between, path, MAX_SNAP_DISTANCE_M):
                continue
            line, first_m, last_m = rejoin(route, a, b, path, low_m=walls[2], high_m=walls[3])
            left_m = _metres_of(_avoided(pad, layers, line))
            if has_m - left_m < worth_m_:
                continue
            if _off_target(pad, line):
                if not any(_same_line(line, other) for other in search.off_target):
                    search.off_target.append(line)
                continue
            if not any(_same_line(line, other.route) for other, _ in out):
                out.append((_Proposal(line, first_m, last_m, route.length_m), left_m))

    closed = list(pad.policy.avoid_polygons)
    pins = _clear_of(pad, part, others)
    try:
        for start_m, end_m in pins:
            ask(start_m, end_m, closed)
        names = closed_streets(closed)
        if pins and names and not out:
            ends = [_place_at(pad.route, at) for at in pins[-1]]
            opened = loosened(closed, names, near=ends, within_m=OPENED_NEAR_M)
            ask(*pins[-1], opened)
    except BudgetExceeded as exc:
        search.spent = str(exc)
    out.sort(key=lambda each: (each[1], each[0].route.length_m))
    return out[:CANDIDATES_PER_ROUND]


def _place_at(route: Route, at_m: float) -> LatLon:
    line, [at] = with_points_at(route, at_m)
    return LatLon(lat=line.points[at].lat, lon=line.points[at].lon)


def _off_avoided(
    pad: Scratchpad,
    ctx: ScorerContext,
    search: _Search,
    scored: ScoredRoute,
    *,
    start_at: datetime,
    router: Router | None,
    matcher: Router | None,
    rounds: int,
) -> ScoredRoute:
    """Take a supplied line off what the runner asked to avoid, before the rounds take its flags
    (ADR 0134). A line drawn here was drawn off it.

    Each stretch is one of the plan's rounds and its tries. A way is taken for having less of that
    ground, whatever it does to the comfort of the run and however long it is, as a drawn line is
    as long as the closed street makes it. Of several, one with the least of it, then the best by
    its flags. One that fails a check the line passes is not taken, nor one that a scorer had no
    answer for. One with more under a hard safety flag is, and the plan says how much more.
    """
    if router is None or not (pad.request.avoid_names or pad.request.avoid_polygons):
        return scored
    search.still_avoided = []
    tries, half_s = 0, ctx.budget.time_left_s / 2
    while search.spent is None:
        stretch = _next_avoided(pad, search, ctx.layers)
        if stretch is None or pad.round >= rounds:
            break
        halved = ctx.budget.decided("avoided halved", int(ctx.budget.time_left_s < half_s))
        if tries >= MAX_AVOIDED_TRIES or (tries and halved):
            search.avoided_spent = (
                "half of the time is kept for what is dangerous"
                if halved
                else "half of the tries are kept for what is dangerous"
            )
            break
        if not search.time_for(ctx.budget, 1):
            search.out_of_time = NO_TIME_SAID
            break
        tries += 1
        search.tries += 1
        [part] = stretch.spans
        search.say(stretch)
        ways = _ways_off(pad, router, stretch, search, ctx.layers)
        scored, taken, why = _taken(
            pad,
            ctx,
            search,
            scored,
            stretch,
            ways,
            start_at=start_at,
            matcher=matcher,
            asked=AVOIDED,
            why=OFF_TARGET_WAY_SAID if search.off_target and not ways else NO_WAY_SAID,
            way="way round",
            reason="off ground you asked to avoid",
        )
        if taken is None:
            search.still_avoided.append((part, why))
            continue
        search.kept_off = True
        # What the way itself still has of it was looked past already.
        search.still_avoided.append((taken.came, NONE_WHOLLY_SAID))
        if (worse := _less_safe(taken.way, taken.line)) is not None:
            search.less_safe.append((taken.came, worse))
    return scored


@dataclass(frozen=True)
class _Taken:
    """A way taken for what the runner asked of the line: where it is on the new line, and the two
    as they were compared."""

    came: _Span
    way: Candidate
    line: Candidate


def _taken(
    pad: Scratchpad,
    ctx: ScorerContext,
    search: _Search,
    scored: ScoredRoute,
    stretch: _Stretch,
    ways: Sequence[tuple[_Proposal, float]],
    *,
    start_at: datetime,
    matcher: Router | None,
    asked: tuple[str, str],
    why: str,
    way: str,
    reason: str,
) -> tuple[ScoredRoute, _Taken | None, str]:
    """Score ways that do what the runner asked and take the best of those that may be taken, or
    say `why` none was. Each comes with how much of what was asked it leaves undone, in metres,
    the least first; `way` is what the sheet calls one.

    What was asked for is a limit, so nothing is weighed against comfort: only which of them it is.
    """
    assert pad.route is not None
    line = ("original", pad.route, list(pad.results))
    dropped, aside = _off_target_ways(pad, search, stretch, after=len(ways))
    distance = _distance(pad, search)
    standing = score_candidate("original", pad.results, pad.segments, _total(pad))
    compared = {"original": standing}
    before = _failed_checks(scored)
    enough = None
    if short := search.is_short(ctx.budget):
        enough = _out_for_safety(pad, standing, before, runnable=False, by_flags=False)
    passed: list[Scored] = []
    fit: list[tuple[float, _Proposal, ScoredRoute, Candidate]] = []
    for index, (proposal, left_m) in enumerate(ways):
        if fit and (short or left_m - fit[0][0] > ALIKE_M):
            break  # It leaves more undone than one that may be taken, or as much and no time.
        label = f"alternative {index + 1}"
        made = _score_in_time(
            proposal.route,
            pad,
            pad.request,
            ctx,
            start_at=start_at,
            router=matcher,
            manifest=pad.manifest,
            standing=scored,
            original=pad.route,
            enough=enough,
            later_s=search.later_s,
            search=search,
        )
        if made is None:
            why = f"a {way} was found, and " + (
                "there was no time left to score it"
                if search.spent is None
                else f"it could not be scored: {search.spent}"
            )
            if search.spent is not None:
                break
            continue
        entry = score_candidate(label, made.results, made.segments, made.route.length_m).model_copy(
            update={"drawn": line_digest(made.route)}
        )
        compared[label] = entry
        silent, _ = _silent(scored, made, opens=False)
        if failed := _newly_failed(made, before, weighed=False):
            why = f"the {way} fails {_checks_said(made, failed)}, which this line does not"
        elif made.cut or silent:
            why = f"the {way} could not be checked: {', '.join(silent)} had no answer"
        else:
            fit.append((left_m, proposal, made, entry))
            continue
        passed.append((label, made.route, made.results))
    record = partial(
        attempt,
        round=pad.round + 1,
        segment_id=stretch.segment_id,
        span=stretch.widest,
        why=asked,
        past=stretch.past,
        aside=aside,
        weighed=compared,
    )
    if not fit:
        pad.attempts.append(record(kept=line, passed_over=[*passed, *dropped]))
        return scored, None, why
    best = best_of([entry for *_, entry in fit], distance).label
    [(_, proposal, made, entry)] = [f for f in fit if f[3].label == best]
    passed += [(e.label, m.route, m.results) for _, _, m, e in fit if e.label != best]
    if unanswered(scored, made):
        ctx.budget.note(_less_known(stretch.widest, scored, made))
    pad.attempts = [
        *carried(pad.attempts, pad.route, made.route),
        record(
            kept=(best, made.route, made.results),
            passed_over=[line, *passed, *dropped],
            left_for=_left_for(compared, best, distance, {"original": "check"}),
        ),
    ]
    _adopt(pad, made)
    pad.round += 1
    _settle(pad, search, proposal, f"round {pad.round}: {reason}")
    ends_m = proposal.end_m + made.route.length_m - proposal.before_m
    return made, _Taken(_Span(proposal.start_m, ends_m), entry, standing), ""


def _ways_by(
    pad: Scratchpad,
    router: Router,
    point: LatLon,
    places: Sequence[Beside],
    search: _Search,
    ctx: ScorerContext,
    within_m: float,
) -> list[tuple[_Proposal, float]]:
    """Whole lines that go within `within_m` of a point, the shortest first: from where the line
    comes nearest it, and from further off, which finds a street that goes by it where the first
    is out and back. Not from further off for a point the line goes by already: a drag to the next
    street took 1.7 of 3.65 km with it, and the runner had moved the one spot.

    From the next place where the nearest has none. A way that takes the run off its asked-for
    distance is left out, and kept in `search.off_target`.
    """
    assert pad.route is not None
    areas, costing = list(pad.policy.avoid_polygons), pad.policy.costing()
    search.off_target = []
    out: list[tuple[_Proposal, float]] = []
    try:
        for place in places:
            further = [max(LEAVES_WITHIN_M[-1], place.off_m)] if place.off_m > MAX_MISS_M else []
            for leaves_m in (0.0, *further):
                start_m = max(place.low_m, place.at_m - leaves_m - DETOUR_MARGIN_M)
                end_m = min(place.high_m, place.at_m + leaves_m + DETOUR_MARGIN_M)
                route, (a, b) = with_points_at(pad.route, start_m, end_m)
                if a >= b:
                    continue
                between = route.model_copy(update={"points": _rebased(route.points[a : b + 1])})
                for path in drawn_by(router, between, point, areas, costing, ctx, within_m):
                    if not _meets(between, path):
                        continue
                    line, first_m, last_m = rejoin(
                        route, a, b, path, low_m=place.low_m, high_m=place.high_m
                    )
                    if _off_line_m(line, point) > within_m:
                        continue
                    if _off_target(pad, line):
                        if not any(_same_line(line, other) for other in search.off_target):
                            search.off_target.append(line)
                    elif not any(_same_line(line, other.route) for other, _ in out):
                        out.append((_Proposal(line, first_m, last_m, route.length_m), 0.0))
            if out:
                break
    except BudgetExceeded as exc:
        search.spent = str(exc)
    return sorted(out, key=lambda each: each[0].route.length_m)


def _by_points(
    pad: Scratchpad,
    ctx: ScorerContext,
    search: _Search,
    scored: ScoredRoute,
    *,
    start_at: datetime,
    router: Router | None,
    matcher: Router | None,
    rounds: int,
) -> ScoredRoute:
    """Take a supplied line by each point the runner asked it to pass and it does not, before the
    rounds take its flags (ADR 0140). A line drawn here was drawn through them.

    The stretch nearest the point is replaced and the rest is theirs. One round each, in the order
    of the points, and a way is taken as it is off avoided ground (`_taken`).
    """
    if router is None:
        return scored
    search.looked_by = True
    for number, point in enumerate(pad.request.via):
        assert pad.route is not None
        within_m = wanted_within_m(pad.route, point)
        if within_m is None:
            continue
        if search.spent is not None or pad.round >= rounds:
            break
        if not search.time_for(ctx.budget, 1):
            search.out_of_time = NO_TIME_SAID
            break
        places = beside(pad.route, pad.request.via, number, pad.locked)
        if not misses(pad.route, point):
            # Where the line goes by it, and not from the far side of a lock that is there. The
            # points before and after it can leave out that place, on a way out and back. Then it
            # is gone by out of their order, and only a lock leaves none.
            alone = beside(pad.route, [point], 0, pad.locked)
            places = [place for place in places if place.off_m <= MAX_MISS_M] or [
                place for place in alone if place.off_m <= MAX_MISS_M
            ]
        if not places:
            search.still_missed[number] = LOCKED_BESIDE_SAID
            continue
        search.tries += 1
        at_m = places[0].at_m
        near = _Span(
            max(places[0].low_m, at_m - DETOUR_MARGIN_M),
            min(places[0].high_m, at_m + DETOUR_MARGIN_M),
        )
        at = next((s for s in pad.segments if s.cum_end_m >= at_m), pad.segments[-1])
        by = named(pad.request.via, number)
        stretch = _Stretch(at.id, ASKED_BY[0], True, Tier.SAFETY, [near], by=by)
        search.say(stretch)
        ways = _ways_by(pad, router, point, places, search, ctx, within_m)
        why = NO_WAY_BY_SAID if misses(pad.route, point) else NO_WAY_NEARER_SAID
        if search.off_target and not ways:
            why = OFF_TARGET_BY_SAID
        elif search.spent is not None and not ways:
            why = f"no way by it was found, because {search.spent}"
        elif pad.policy.avoid_polygons:
            why += " that keeps off what you asked to avoid"
        had = dangers(pad.route, pad.results, pad.segments)
        before_m = _total(pad)
        scored, taken, why = _taken(
            pad,
            ctx,
            search,
            scored,
            stretch,
            ways,
            start_at=start_at,
            matcher=matcher,
            asked=ASKED_BY,
            why=why,
            way="way by it",
            reason=f"by {by}",
        )
        if taken is None:
            search.still_missed[number] = why
            continue
        search.went_by = True
        search.gone_by.add(number)
        assert pad.route is not None
        new = came(dangers(pad.route, pad.results, pad.segments), had)
        search.brought.append((taken.came, by, _total(pad) - before_m, new))
    return scored


def _brought(span: _Span, by: str, more_m: float, new: Counter[str]) -> str:
    """What going by a point did to the run. Only with a hard flag more is it a warning
    (`warnings.runner_must_know`): the runner asked for the metres."""
    where = f"at km {span.start_m / 1000:.1f} to {span.end_m / 1000:.1f}"
    if not new:
        return f"as asked, the line goes by {by} {where}: {more_m:+.0f} m, and no new hard flag"
    codes = ", ".join(f"{n} {code.replace('_', ' ')}" for code, n in sorted(new.items()))
    flags = f"{new.total()} new hard flag{'s' if new.total() > 1 else ''}"
    return f"the way {where} was taken to go by {by}: {more_m:+.0f} m, and {flags} ({codes})"


def _why_missed(pad: Scratchpad, search: _Search) -> dict[int, str]:
    """Why the final line still misses each via, by its place in the request. Nothing where nobody
    looked for a way."""
    if not search.looked_by:
        return {}
    unasked = search.spent or search.out_of_time or "the rounds were used up"
    assert pad.route is not None
    return {
        number: search.still_missed.get(number, f"no way by it was looked for, because {unasked}")
        for number, point in enumerate(pad.request.via)
        if misses(pad.route, point)
    }


def _not_nearer(pad: Scratchpad, search: _Search) -> list[str]:
    """Each point the line goes by at a distance and was not moved to, and why. Check 11 passes
    there, so nothing else would tell somebody who dragged their line to the next street."""
    if not search.looked_by:
        return []
    unasked = search.spent or search.out_of_time or "the rounds were used up"
    assert pad.route is not None
    said = []
    for number, point in enumerate(pad.request.via):
        off_m = _off_line_m(pad.route, point)
        if number in search.gone_by or not BY_M < off_m <= MAX_MISS_M:
            continue
        why = search.still_missed.get(
            number, f"no way nearer to it was looked for, because {unasked}"
        )
        by = named(pad.request.via, number)
        said.append(f"Your line passes {off_m:.0f} m from {by} and was not moved to it: {why}.")
    return said


def _checks_said(made: ScoredRoute, numbers: Iterable[int]) -> str:
    names = {c.number: c.name for c in made.verify.results} if made.verify else {}
    return " and ".join(f"check {n}, {names[n].replace('_', ' ')}" for n in sorted(numbers))


def _less_safe(way: Candidate, line: Candidate) -> str | None:
    """What a way taken to keep off avoided ground costs in safety, where it costs any."""
    safety = int(Tier.SAFETY)
    more = way.tiers[safety].hard_count - line.tiers[safety].hard_count
    more_m = way.hard_m(Tier.SAFETY) - line.hard_m(Tier.SAFETY)
    if more <= 0 and more_m <= ALIKE_M:
        return None
    worse = [f"{more} more hard safety flag{'s' if more > 1 else ''}"] if more > 0 else []
    worse += [f"{more_m:.0f} m more of dangerous ground"] if more_m > ALIKE_M else []
    return " and ".join(worse)


def _why_still_there(
    pad: Scratchpad, search: _Search, layers: LayerStore | None
) -> list[tuple[tuple[float, float], str]]:
    """Each stretch the final line has on avoided ground, and why. Nothing where nobody looked."""
    if search.still_avoided is None:
        return []
    unasked = (
        search.avoided_spent or search.spent or search.out_of_time or "the rounds were used up"
    )
    out: list[tuple[tuple[float, float], str]] = []
    for span in _avoided(pad, layers):
        free = _free_of_walls(pad, span)
        for part in free:
            middle = (part.start_m + part.end_m) / 2
            asked = [why for a, why in search.still_avoided if a.start_m <= middle <= a.end_m]
            why = asked[0] if asked else f"no way round was looked for, because {unasked}"
            out.append(((part.start_m, part.end_m), why))
        for lock in pad.locked:
            start, end = max(lock.start_m, span.start_m), min(lock.end_m, span.end_m)
            if lock.source != "loop" and end - start > TOUCH_M:
                out.append(((start, end), LOCKED_SAID))
    return sorted(out)


@dataclass(frozen=True)
class _Fit:
    """A way that may be taken after a failed check."""

    label: str
    proposal: _Proposal
    made: ScoredRoute
    unknown: list[str]
    lesser: bool
    #: Whether its flags had to be better, or it only had to mend what failed.
    weighed: bool


def _verify_rounds(
    pad: Scratchpad,
    ctx: ScorerContext,
    search: _Search,
    scored: ScoredRoute,
    *,
    start_at: datetime,
    router: Router | None,
    matcher: Router | None,
) -> ScoredRoute:
    """Scope 8.1 step 9: "failure returns to step 6 with the failing segment".

    The rounds above rank flags, and a failed check is not a flag: a line that leaves the
    network or jumps a gap was reported and never repaired. Each place that fails gets one
    try, over what the rounds may already have used, up to `MAX_VERIFY_ROUNDS` more. A way
    that mends one gap of two is taken: the check still fails, for less.

    A line that cannot be followed is mended at any length. A way round a dangerous crossing
    has to score better here as it had to there, and be worth its length, or the check stays
    failed (ADR 0097): one took five stretches of hostile road for a crossing.
    """
    if router is None:
        return scored
    asked: set[_Place] = set()
    had: set[int] = set()
    for spent in range(MAX_VERIFY_ROUNDS):
        found = _failing_stretch(pad, scored, asked, had, MAX_VERIFY_ROUNDS - spent)
        if found is None or search.spent is not None:
            break
        if not search.time_for(ctx.budget, 1):
            search.out_of_time = NO_TIME_SAID
            break
        check, stretch = found
        number = check.number
        had.add(number)
        asked |= _places_in(pad, check, stretch)
        middle = sum(stretch.widest) / 2
        looked = search.has_tried(middle, shut=not stretch.runnable)
        search.say(stretch)
        # Off the network or across a gap, the ground is not what is wrong - the line is -
        # so nothing is closed and the router simply joins the two sides.
        ways_round = _propose(
            pad,
            router,
            stretch,
            search,
            avoid=number not in (2, 3),
            prohibited=number == 5,
            layers=ctx.layers,
        )
        if not ways_round and number != CROSSINGS_CHECK:
            wide = _joined_failing(pad, search, check, stretch)
            if wide is not None:
                # Not `asked` yet: without a way round them all, each is still to be asked alone.
                stretch = wide
                search.joined.append(_Tried(*stretch.widest, shut=True))
                ways_round = _propose(
                    pad,
                    router,
                    stretch,
                    search,
                    avoid=number not in (2, 3),
                    prohibited=number == 5,
                    layers=ctx.layers,
                )
        # What the rounds weighed and left weighs the same now, and is on record.
        known = list(search.refused)
        search.off_target = [w for w in search.off_target if not _among(w, known)]
        if stretch.runnable:
            ways_round = [each for each in ways_round if not _among(each.route, known)]
        assert pad.route is not None
        line = ("original", pad.route, list(pad.results))
        passed: list[Scored] = []
        dropped, aside = _off_target_ways(pad, search, stretch, after=len(ways_round))
        distance = _distance(pad, search)
        standing = score_candidate("original", pad.results, pad.segments, _total(pad), pad.route)
        compared = {"original": standing}
        flag = _worst_flag(pad, stretch.segment_id, stretch.scorer) if stretch.runnable else None
        record = partial(
            attempt,
            round=pad.round + 1,
            segment_id=stretch.segment_id,
            span=stretch.widest,
            flag=flag,
            why=(stretch.scorer, check.name),
            tier=stretch.tier,
            aside=aside,
            weighed=compared,
        )
        enough = None
        if search.is_short(ctx.budget):
            enough = _out_for_safety(
                pad,
                standing,
                _failed_checks(scored),
                runnable=stretch.runnable,
                by_flags=stretch.runnable,
            )
        fit: list[_Fit] = []
        taken: tuple[str, _Proposal, ScoredRoute] | None = None
        taken_is_lesser = False
        mending: dict[str, LeftFor] = {}
        unscored = False
        for index, proposal in enumerate(ways_round):
            label = f"alternative {index + 1}"
            tried = _score_in_time(
                proposal.route,
                pad,
                pad.request,
                ctx,
                start_at=start_at,
                router=matcher,
                manifest=pad.manifest,
                standing=scored,
                original=pad.route,
                enough=enough,
                later_s=search.later_s,
                search=search,
            )
            if tried is None:
                unscored = True
                if search.spent is not None:
                    break
                continue
            entry = score_candidate(
                label,
                tried.results,
                tried.segments,
                tried.route.length_m,
                tried.route,
                standing,
            ).model_copy(update={"drawn": line_digest(tried.route)})
            compared[label] = entry
            failed = _failed_checks(scored)
            # A crossing is weighed by its flags, so one of two is worth leaving. Of a line that
            # cannot be followed, something has to have been mended.
            opens = _opens(pad, tried)
            weighed = stretch.runnable and not opens
            mended = stretch.runnable or opens or _mends(check, stretch, scored, tried)
            if not mended:
                mending[label] = "check"
            if tried.cut or not mended or _newly_failed(tried, failed, weighed=weighed):
                passed.append((label, tried.route, tried.results))
                continue
            # Nobody can follow a line across a gap, so it is closed whatever a timetable has to
            # say of the way, as one off closed ground is taken: a gap was left open for one
            # stop's calendar.
            silent, unknown = _silent(scored, tried, opens=opens or number == GAPS_CHECK)
            if silent:
                passed.append((label, tried.route, tried.results))
                ctx.budget.note(_unchecked(stretch.widest, silent))
                continue
            if weighed and not gains(entry, standing, distance):
                passed.append((label, tried.route, tried.results))
                continue
            if _costs_too_much(pad, search, stretch, tried):
                passed.append((label, tried.route, tried.results))
                aside[label] = _left_out(pad, search, stretch, tried.route, tried)
                continue
            # A way less is known of, or off ground nobody can run on one with a dangerous
            # crossing, is better than none, and than one on worse ground.
            lesser = bool(unknown) or CROSSINGS_CHECK in _failed_checks(tried) - failed
            fit.append(_Fit(label, proposal, tried, unknown, lesser, weighed))
            # What is weighed by its flags is chosen of all there is, as in the rounds above. A
            # line that could not be followed is mended by the first that mends it.
            if not (weighed or lesser or (opens and shut_ground(tried.results, tried.segments))):
                break
        if firm := {each.label for each in fit if each.weighed and not each.lesser}:
            first = best_of([compared[label] for label in firm], distance).label
            fit.sort(key=lambda each: each.label != first)
        for each in fit:
            if each.label in firm and each is not fit[0]:
                passed.append((each.label, each.made.route, each.made.results))
                continue
            if taken is not None and not _on_better_ground(each.made, taken[2]):
                if each.lesser or not taken_is_lesser or _on_better_ground(taken[2], each.made):
                    passed.append((each.label, each.made.route, each.made.results))
                    continue
            if taken is not None:
                passed.append((taken[0], taken[2].route, taken[2].results))
            taken = (each.label, each.proposal, each.made)
            taken_is_lesser = each.lesser
        if taken is not None:
            label, proposal, tried = taken
            by_weight = any(each.label == label and each.weighed for each in fit)
            if not by_weight:
                mending["original"] = "check"
            if unanswered(scored, tried):
                ctx.budget.note(_less_known(stretch.widest, scored, tried))
            pad.attempts = [
                *carried(pad.attempts, pad.route, tried.route),
                record(
                    kept=(label, tried.route, tried.results),
                    passed_over=[line, *passed, *dropped],
                    left_for=_left_for(compared, label, distance, mending),
                ),
            ]
            if number == GAPS_CHECK:
                # Closed, and the same one further on, on another lap, is still to be.
                asked -= _places_in(pad, check, stretch)
            else:
                asked |= _places_in(pad, check, stretch)
            _adopt(pad, tried)
            scored = tried
            pad.round += 1
            _settle(pad, search, proposal, f"round {pad.round}: check {number} failed here")
        else:
            # Nothing new about ground the rounds have an attempt for is not a second one.
            made = record(
                kept=line,
                passed_over=[*passed, *dropped],
                nothing="not_scored" if unscored else "no_alternative",
            )
            if made.options or not (looked or search.spent):
                pad.attempts.append(made)
    return scored


def _among(way: Route, known: Iterable[Route]) -> bool:
    return any(_same_line(way, each) for each in known)


#: A check, and a point of the line in a segment that fails it. Not the segment: a round before it
#: on the route cuts the rest of the line at other points, and numbers it again.
type _Place = tuple[float, ...]


def _places(route: Route, check: CheckResult, segment: Segment) -> set[_Place]:
    """Its points, or its gaps where the check is of those. A gap is a step one way: an
    out-and-back has the same two points at another gap, going home."""
    gaps = _gaps_of(route, segment) if check.number == GAPS_CHECK else []
    if gaps:
        return {_gap_place(route, at) for at in gaps}
    points = route.points[segment.start_idx : segment.end_idx + 1]
    return {(check.number, round(p.lat, 6), round(p.lon, 6)) for p in points}


def _gaps_of(route: Route, segment: Segment) -> list[int]:
    return [at for at in gap_indices(route) if segment.start_idx < at <= segment.end_idx]


def _gap_place(route: Route, at: int) -> _Place:
    a, b = route.points[at - 1], route.points[at]
    return (GAPS_CHECK, *(round(each, 6) for each in (a.lat, a.lon, b.lat, b.lon)))


def _places_in(pad: Scratchpad, check: CheckResult, stretch: _Stretch) -> set[_Place]:
    """What one try was for: all of the check that fails within the stretch."""
    assert pad.route is not None
    ids, (start, end) = set(check.segment_ids), stretch.widest
    found: set[_Place] = set()
    for segment in pad.segments:
        first, last = segment.cum_start_m, segment.cum_end_m
        if segment.id in ids and first < end - TOUCH_M and last > start + TOUCH_M:
            found |= _places(pad.route, check, segment)
    if check.number == GAPS_CHECK:
        # Of two in one segment, only what was within the stretch was asked about.
        points = pad.route.points
        found -= {
            _gap_place(pad.route, at)
            for at in gap_indices(pad.route)
            if points[at - 1].cum_dist_m >= end - TOUCH_M
            or points[at].cum_dist_m <= start + TOUCH_M
        }
    return found


def _been_asked(route: Route, check: CheckResult, segment: Segment, asked: set[_Place]) -> bool:
    """More than half of it, since a segment shares its end with the next."""
    places = _places(route, check, segment)
    return len(places & asked) > len(places) / 2


def _mends(check: CheckResult, stretch: _Stretch, scored: ScoredRoute, tried: ScoredRoute) -> bool:
    """Whether the way leaves less of the line failing than there was.

    One place fewer, or most of the stretch: a long one off the network is mended in parts. A
    way that closes one gap and opens another does neither. Nor does one that has five short
    closed pieces run together into a longer one.
    """
    places, metres = _failing(scored, check.number)
    left, left_m = _failing(tried, check.number)
    start, end = stretch.widest
    fewer = left < places and (left_m <= metres or check.number not in SHUT_CHECKS)
    return fewer or metres - left_m > (end - start) / 2


def _failing(scored: ScoredRoute, number: int) -> tuple[int, float]:
    """How many separate places fail a check, and how many metres of the line they are."""
    if scored.verify is None:
        return 0, 0.0
    failed = [c for c in scored.verify.results if c.number == number and c.status == "failed"]
    ids = {sid for check in failed for sid in check.segment_ids}
    if number == GAPS_CHECK and any(check.offenders for check in failed):
        # Two in one segment are two: closing one leaves the segment failing for the other.
        points, gaps = scored.route.points, gap_indices(scored.route)
        return len(gaps), sum(points[i].cum_dist_m - points[i - 1].cum_dist_m for i in gaps)
    bad = [segment.id in ids for segment in scored.segments]
    places = sum(now and not before for before, now in zip([False, *bad], bad, strict=False))
    return places, sum(s.length_m for s, is_bad in zip(scored.segments, bad, strict=True) if is_bad)


def _failing_stretch(
    pad: Scratchpad, scored: ScoredRoute, asked: set[_Place], had: set[int], rounds_left: int
) -> tuple[CheckResult, _Stretch] | None:
    """The next place that fails a check, less what is locked and what has been asked about.

    Prohibited and closed ground first, as the rounds before have it, for as long as there is a
    round left for every other kind of failure that has had none (ADR 0123): four places with no
    way off them took all four rounds, and a gap was never asked about. `had` is the checks that
    have had one.
    """
    if scored.verify is None or pad.route is None:
        return None
    shut = {
        flag.segment_id: flag.scorer
        for result in pad.results
        if result.name in IMPASSABLE
        for flag in result.flags
        if flag.kind is FlagKind.HARD
    }
    locked = locked_segment_ids(pad.segments, pad.locked)
    gaps = _open_gaps(pad, asked)
    index_of = {segment.id: i for i, segment in enumerate(pad.segments)}
    waiting: list[tuple[CheckResult, int]] = []
    for check in sorted(scored.verify.results, key=lambda c: c.number not in SHUT_CHECKS):
        at = [i for sid in check.segment_ids if (i := index_of.get(sid)) is not None]
        if check.status != "failed" or not at:
            continue
        if check.number == CROSSINGS_CHECK:
            # The rounds before have been over these by their flags. One more look, at the first.
            at = [] if CROSSINGS_CHECK in had else at[:1]
        open_to = [
            i
            for i in at
            if (
                check.number == GAPS_CHECK and i in gaps
                if pad.segments[i].id in locked
                else not _been_asked(pad.route, check, pad.segments[i], asked)
            )
        ]
        if open_to:
            waiting.append((check, open_to[0]))
    if not waiting:
        return None
    owed = [each for each in waiting if each[0].number not in had]
    check, first = owed[0] if owed and rounds_left <= len(owed) else waiting[0]
    line_is_wrong = check.number != CROSSINGS_CHECK
    alike = frozenset(check.segment_ids) - locked
    spans = _spans(pad.segments, first, alike, shut=line_is_wrong)
    worst = pad.segments[first].id
    scorer = "gpx_verify"
    if check.number == CROSSINGS_CHECK:
        scorer = shut.get(worst, "crossings")
    if not line_is_wrong:
        spans = spans[::-1]
    if worst in locked:
        # A lock on the ground beside a gap is no lock on the gap.
        spans = [gaps[first]]
    return check, _Stretch(worst, scorer, True, Tier.SAFETY, spans)


def _open_gaps(pad: Scratchpad, asked: set[_Place]) -> dict[int, _Span]:
    """The first gap of each segment that no lock is on and nobody has asked about. A gap and not
    its segment, which can begin on ground that an earlier round locked."""
    assert pad.route is not None
    points = pad.route.points
    out: dict[int, _Span] = {}
    for at in gap_indices(pad.route):
        if _gap_place(pad.route, at) in asked:
            continue
        gap = _Span(points[at - 1].cum_dist_m, points[at].cum_dist_m)
        if not any(lock.holds(gap.start_m, gap.end_m) for lock in pad.locked):
            within = (i for i, s in enumerate(pad.segments) if s.start_idx < at <= s.end_idx)
            out.setdefault(next(within, -1), gap)
    return out


def _joined_failing(
    pad: Scratchpad, search: _Search, check: CheckResult, stretch: _Stretch
) -> _Stretch | None:
    """A failing stretch with the others near it, where no way round it alone was found, unless
    that was asked already or cannot be."""
    at = next(i for i, s in enumerate(pad.segments) if s.id == stretch.segment_id)
    alike = frozenset(check.segment_ids) - locked_segment_ids(pad.segments, pad.locked)
    [wide, *_] = _spans(pad.segments, at, alike, shut=True, share=0.0)
    if wide in stretch.spans or search.has_asked(wide) or _pins(pad, wide) is None:
        return None
    return replace(stretch, spans=[wide], joined=True)


def _checked_against_the_first_line(
    scored: ScoredRoute, first: Route, locked: list[Any], now: list[Any]
) -> ScoredRoute:
    """Checks 10 and 3 for the whole plan: the runner's locks, against the line they were set on,
    and the gaps they hold, by where they are `now`.

    Each round's own check compares one line with the last, so a plan that ended without a
    round reported the check as skipped with the runner's locks sitting right there. And it is
    made before the locks are moved onto the line it is of.
    """
    if scored.verify is None or not locked:
        return scored
    from longrun.core.models.verification import VerifyReport
    from longrun.core.verify.checks import check_3_no_gaps, check_10_locks_intact

    ten = check_10_locks_intact(scored.route, locked, first)
    said = check_3_no_gaps(scored.route, now).offenders
    results = [ten if c.number == ten.number else c for c in scored.verify.results]
    results = [c.model_copy(update={"offenders": said}) if c.number == 3 else c for c in results]
    return replace(scored, verify=VerifyReport(results=results))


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
    search: _Search,
    request: PlanRequest,
    scored: ScoredRoute,
    manifest: Manifest,
    cues: CueSheet,
    ctx: ScorerContext,
    loose: Sequence[LooseStretch],
) -> Plan:
    loose = still_loose(loose, scored.route, ctx.layers)
    now_m, first_m = scored.route.length_m, search.first_length_m
    asked = ["goes round ground you asked to avoid"] if search.kept_off else []
    asked += ["goes by a point you asked for"] if search.went_by else []
    lengths = not_taken(scored.route, scored.results, scored.segments, pad.attempts)
    lengths += water_not_taken(scored.results, pad.attempts)
    if now_m > _most_m(request, search):
        now = hard_ground(scored.results, scored.segments)
        lengths.insert(0, got_longer(now_m, first_m, search.first_hard, now, asked=asked))
    elif not request.target_distance_km and now_m < 2 * first_m - _most_m(request, search):
        now = hard_ground(scored.results, scored.segments)
        lengths.insert(0, got_shorter(now_m, first_m, search.first_hard, now, asked=asked))
    read = readings(pad.policy)
    unread = [note for note in pad.policy.notes if runner_must_know(note)]
    checked = with_avoided_check(scored.verify, scored.route, request, ctx.layers, read, unread)
    checked = with_reasons(checked, _why_missed(pad, search))
    scored = replace(scored, verify=checked)
    plan = build_plan(
        scored,
        request,
        profile=pad.profile,
        coverage=with_lookups(pad.coverage, ctx.budget.looked_up),
        manifest=manifest,
        plan_id=pad.plan_id,
        cues=cues,
        avoid_read=read,
        warnings=[
            *past_day(request.date, ctx.made_at, scored.route.points[0], ctx.again_at),
            *made_offline(ctx, scored.results),
            *along_avoided(scored.route, request.avoid_names, ctx.layers, read),
            *through_areas(scored.route, request.avoid_polygons),
            *still_there(_why_still_there(pad, search, ctx.layers)),
            *said_of_drawing(pad.policy),
            *said_of(loose, scored.route),
            *through_buildings(scored.route, ctx.layers),
            *_not_nearer(pad, search),
            *lengths,
        ],
    )
    return plan.model_copy(
        update={
            "loose": loose,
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
    "Describer",
    "SpotCheck",
    "IntentParser",
    "IntentUnavailable",
    "LoopOutcome",
    "UpdateProposer",
    "apply_each_override",
    "plan_route",
]
