"""One scoring pass, and the property M5.1 exists to provide: a context that survives it.

Scope 8.1 step 6 scores several candidate routes per round for up to five rounds. Until
M5.1 the only way to score a route was `cli/repair.py::score_route`, which built its own
`SqliteCache`, its own `Budget` and its own `CoverageManifest` - so `longrun plan
--alternatives 3` already ran four independent 200-call budgets against a scope 6.4 cap of
200, and the loop would have made that sixteen.

These tests are the ones that would have caught that, and they are deliberately about the
*second* pass. A seam that is only ever exercised once is not a seam.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.export.sheet_md import render_markdown
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.plan import Manifest, Plan
from longrun.core.models.request import PlanRequest
from longrun.core.plan.pipeline import build_plan, score_once
from longrun.core.preferences.store import load_defaults
from longrun.core.scorers.registry import SCORERS

START = datetime(2026, 3, 15, 7, 30)


def _route(points: int = 21, spacing_m: float = 100.0) -> Route:
    """A straight run east from a point in San Francisco, at 100 m spacing."""
    return Route(
        id="pass",
        points=[
            RoutePoint(
                lat=37.7749,
                lon=-122.4194 + index * 0.00114,
                cum_dist_m=index * spacing_m,
            )
            for index in range(points)
        ],
    )


def _ctx(root: Path, budget: Budget) -> ScorerContext:
    return ScorerContext(
        layers=FileLayerStore(root),
        rasters=FileRasterStore(root),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(START),
        coverage=CoverageManifest(),
        profile=load_defaults(),
        budget=budget,
    )


def _request() -> PlanRequest:
    return PlanRequest(mode="repair", date=START.date(), start_time=START.time())


def test_a_second_pass_does_not_inherit_the_first_passs_coverage(tmp_path: Path) -> None:
    """`CoverageManifest.record` is a bare append, so a shared manifest doubles.

    The failure this prevents is not a crash. It is a sheet that reports every source twice
    because the loop looked at two candidates, in the block `expectation.digest` compares
    verbatim - which would read as a coverage regression in a golden diff and be a lifecycle
    bug in the loop.
    """
    ctx = _ctx(tmp_path, Budget())
    route, request = _route(), _request()

    first = score_once(route, request, ctx, start_at=START)
    # Read before the second pass runs. Comparing the two manifests afterwards is what the
    # first version of this test did, and a shared manifest makes them the *same object* -
    # so control and treatment agreed and the test passed against the bug it was written
    # for. Deliberate sabotage is what found that, as it did in M3 and M4.
    sources = [entry.source for entry in first.coverage.entries]
    assert sources, "a run against no layers still reports what it could not check"

    second = score_once(route, request, ctx, start_at=START)

    assert [entry.source for entry in second.coverage.entries] == sources
    assert [entry.source for entry in first.coverage.entries] == sources, (
        "the second pass appended to the first pass's record"
    )


def test_the_context_keeps_its_own_coverage_across_a_pass(tmp_path: Path) -> None:
    """A pass borrows `ctx.coverage`; it does not keep it.

    Otherwise the second pass would start from wherever the first one left off, which is
    the same bug wearing the other hat.
    """
    ctx = _ctx(tmp_path, Budget())
    before = ctx.coverage

    score_once(_route(), _request(), ctx, start_at=START)

    assert ctx.coverage is before
    assert ctx.coverage.entries == []


def test_the_budget_is_the_plans_and_not_the_passs(tmp_path: Path) -> None:
    """Scope 6.4 caps external calls per *plan*, and a plan is several passes.

    Spending between passes and finding the spend still counted is the whole difference
    between one 200-call budget and sixteen.
    """
    budget = Budget()
    ctx = _ctx(tmp_path, budget)

    score_once(_route(), _request(), ctx, start_at=START)
    budget.spend_api_call(3)
    score_once(_route(), _request(), ctx, start_at=START)

    assert ctx.budget is budget
    assert budget.api_calls_used == 3


def test_a_plans_manifest_records_what_it_spent_on_a_model(tmp_path: Path) -> None:
    """M22.2: `Manifest.model_calls_used` was printed on the HTML sheet and written by
    nothing, so every plan said it called no model. Tier-4 readings happen inside scoring,
    which is where the manifest learns its budget; both pools are counted."""
    budget = Budget()
    budget.spend_model_call(tokens=40)
    budget.spend_extraction_call(tokens=2)
    manifest = Manifest()

    score_once(_route(), _request(), _ctx(tmp_path, budget), start_at=START, manifest=manifest)

    assert (manifest.model_calls_used, manifest.model_tokens_used) == (2, 42)


def test_a_pass_becomes_a_plan_carrying_that_passs_coverage(tmp_path: Path) -> None:
    """`build_plan` is the other half of the split, and the seam the loop assembles through."""
    ctx = _ctx(tmp_path, Budget())
    request = _request()
    manifest = Manifest()

    scored = score_once(_route(), request, ctx, start_at=START, manifest=manifest)
    plan = build_plan(
        scored,
        request,
        profile=load_defaults(),
        coverage=scored.coverage,
        manifest=manifest,
    )

    assert plan.route is scored.route
    assert plan.coverage is scored.coverage
    assert plan.etas == scored.etas
    # Every scorer is timed into the manifest (scope 6.4), including the ones that report
    # unavailable - "which scorer is slow" must not become unanswerable on a bare fixture.
    assert manifest.tool_calls, "a pass records what it ran"


# --- the manifest, which until M5.2 reported numbers nobody wrote -----------------------


def test_the_manifest_reports_what_the_budget_spent(tmp_path: Path) -> None:
    """Scope 6.4: "budgets are recorded in the manifest".

    `Manifest.api_calls_used` has existed since M1, was written by nothing and read by
    nothing, and the sheet renders it - so every plan ever produced reported zero external
    calls whether or not it made any.
    """
    budget = Budget()
    ctx = _ctx(tmp_path, budget)
    manifest = Manifest()

    budget.spend_api_call(2)
    score_once(_route(), _request(), ctx, start_at=START, manifest=manifest)

    assert manifest.api_calls_used == 2


def test_a_plan_that_outruns_its_latency_budget_names_the_scorers_that_did_not_run(
    tmp_path: Path,
) -> None:
    """Scope 6.4's ladder, at its simplest rung: stop, and say so.

    The failure this prevents is a sheet that is quietly shorter. A scorer dropped for want
    of time and a scorer that found nothing look identical on a sheet that does not say
    which happened, which is scope 3.6's whole subject.
    """
    ctx = _ctx(tmp_path, Budget(latency_budget_s=0.0))
    manifest = Manifest()

    scored = score_once(_route(), _request(), ctx, start_at=START, manifest=manifest)

    assert len(scored.results) == len(SCORERS), "every scorer is accounted for, run or not"
    assert manifest.degradation, "the manifest names the degradation it chose"
    assert "latency budget" in manifest.degradation[0]
    reasons = [entry.reason or "" for entry in scored.coverage.entries]
    assert all(not entry.checked for entry in scored.coverage.entries)
    assert any("not scored" in reason for reason in reasons)


def test_a_stored_plan_still_carries_its_pacing_caveats(tmp_path: Path) -> None:
    """The scope 6.2 warning has to survive `plan.json`, not just the first render.

    `repair` passed the caveats straight to the renderer, so `longrun export` re-rendered a
    stored plan without them - and `tools/` and `api/` return this schema, so every later
    consumer would have inherited the same blindness the moment history-derived curves made
    the warning mean something.
    """
    ctx = _ctx(tmp_path, Budget())
    request = _request()
    manifest = Manifest()

    scored = score_once(_route(), request, ctx, start_at=START, manifest=manifest)
    plan = build_plan(
        scored, request, profile=load_defaults(), coverage=scored.coverage, manifest=manifest
    )

    assert plan.pacing_caveats == scored.caveats
    assert plan.pacing_caveats, "a plan with no run history says so"

    reloaded = Plan.model_validate_json(plan.model_dump_json())
    sheet = render_markdown(reloaded)
    for caveat in plan.pacing_caveats:
        assert caveat in sheet


def test_a_partial_pass_produces_the_same_coverage_block_as_a_full_one(
    tmp_path: Path,
) -> None:
    """The strongest single check on the merge: nothing lost, nothing duplicated, in order.

    Coverage reaches the manifest from two places - scorers, drained from their results, and
    `_score_pass` itself, which records `way_matching` directly into `ctx.coverage` and
    attaches it to no result. A merge that rebuilt the block from the result list alone would
    drop that entry; one that drained carried results separately would duplicate every other.
    Order is asserted too, because `expectation.digest` compares this block line by line.
    """
    ctx = _ctx(tmp_path, Budget())
    request = _request()
    full = score_once(_route(), request, ctx, start_at=START)

    time_independent = {
        "legality",
        "segment_hostility",
        "crossings",
        "stop_density",
        "surface_profile",
        "services_along",
        "cell_coverage",
    }
    partial = score_once(
        _route(),
        request,
        ctx,
        start_at=START,
        only={name for name in SCORERS if name not in time_independent},
        carried=[r for r in full.results if r.name in time_independent],
        carried_as_of=START,
        # The full pass's own line and its own cut of it - the same route, so nothing moved
        # and the partial pass carries every measurement the full one made (ADR 0032).
        carried_route=full.route,
        carried_segments=full.segments,
    )

    assert [(e.source, e.kind, e.checked) for e in partial.coverage.entries] == [
        (e.source, e.kind, e.checked) for e in full.coverage.entries
    ]


def test_a_refresh_does_not_erase_a_stored_elevation_profile(tmp_path: Path) -> None:
    """Bug #5, and the sabotage half is the point of the test.

    `_score_pass` writes whatever `sample_elevation` returns onto the route, and that is
    all-`None` where the DEM has no coverage. Harmless while `refresh_plan` wrote nothing;
    the moment a refresh writes back it is silent destruction of the profile it refreshed.
    So the test asserts both that the override saves it *and* that its absence loses it -
    otherwise the fix outlives the reason for it.
    """
    ctx = _ctx(tmp_path, Budget())
    request = _request()
    route = _route()
    stored = [100.0 + index for index in range(len(route.points))]

    kept = score_once(route, request, ctx, start_at=START, elevations=list(stored))
    assert [p.ele_m for p in kept.route.points] == stored

    # Sabotage: the same call without the override, against a root with no DEM at all.
    lost = score_once(route, request, ctx, start_at=START)
    assert all(p.ele_m is None for p in lost.route.points), (
        "this root has no DEM, so a pass that reads one must wipe the elevations - if this "
        "assertion fails the hazard has moved and the override above may no longer be needed"
    )


def test_a_supplied_elevation_vector_must_match_the_route(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, Budget())
    with pytest.raises(ValueError, match="elevations"):
        score_once(_route(), _request(), ctx, start_at=START, elevations=[1.0, 2.0])
