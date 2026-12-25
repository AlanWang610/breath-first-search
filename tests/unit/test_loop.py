"""The scope 8.1 loop: the cap, the lock, and a close call settled rather than asked.

`score_once` is stubbed here and the router is a stub, for the reason `arbitrate.py` gives
about itself - the control flow is what is being tested, and hand-built `ScorerResult`s are
the cheapest way to know the answer by construction. The real pass has its own tests in
`test_pipeline.py` and the real router has `tests/contract/test_graphhopper.py`.

The four properties that matter, and what each prevents:

* **the cap holds** - otherwise a route that cannot be improved is rerouted forever;
* **a rerouted span locks** - otherwise the loop reopens a choice it already made;
* **a locked span is excluded from the next round** - otherwise the lock is decorative;
* **a close call is settled and recorded, never asked** - the runner decided the planner
  never stops to ask (ADR 0067), and a choice nobody sees is one settled silently.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from longrun.agent import loop
from longrun.agent.loop import NO_MODEL, CallSites, plan_route
from longrun.core.data.cache import SqliteCache
from longrun.core.geo.segments import segment_route
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, Tier
from longrun.core.models.plan import Observation, Plan
from longrun.core.models.request import PlanRequest
from longrun.core.plan.pipeline import ScoredRoute
from longrun.core.plan.scratchpad import Scratchpad
from longrun.core.preferences.store import load_defaults

START = datetime(2026, 3, 15, 7, 30)


def _route(route_id: str = "r", n: int = 101) -> Route:
    return Route(
        id=route_id,
        points=[
            RoutePoint(lat=37.7749, lon=-122.4194 + i * 0.001139, cum_dist_m=i * 100.0)
            for i in range(n)
        ],
    )


def _ctx(tmp_path: Path) -> ScorerContext:
    from longrun.core.data.file_store import FileLayerStore, FileRasterStore

    return ScorerContext(
        layers=FileLayerStore(tmp_path),
        rasters=FileRasterStore(tmp_path),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(START),
        coverage=CoverageManifest(),
        profile=load_defaults(),
        budget=Budget(),
    )


def _request() -> PlanRequest:
    return PlanRequest(mode="repair", date=START.date(), start_time=START.time())


class StubRouter:
    """Offers one detour per request, and counts how many it was asked for."""

    name = "stub"

    def __init__(self, *, offers: int = 1, same: bool = False) -> None:
        self.asked = 0
        self.offers = offers
        self.same = same

    def route(self, waypoints: Any, *a: Any, **k: Any) -> Route:  # pragma: no cover
        return _route()

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kw: Any) -> list[Route]:
        self.asked += 1
        if self.same:
            return [gpx.model_copy(update={"id": f"same-{self.asked}"})]
        return [_route(f"alt-{self.asked}-{i}") for i in range(self.offers)]

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:  # pragma: no cover
        return track, [None] * len(track.points)


def _scored(route: Route, flags: list[Flag]) -> ScoredRoute:
    segments = segment_route(route, max_len_m=1000.0)
    return ScoredRoute(
        route=route,
        segments=segments,
        results=[ScorerResult(name="segment_hostility", flags=flags)],
        etas=[START] * len(route.points),
        coverage=CoverageManifest(),
    )


def _flag(segment_id: str, severity: float = 0.8) -> Flag:
    return Flag(
        scorer="segment_hostility",
        segment_id=segment_id,
        kind=FlagKind.SOFT,
        tier=Tier.COMFORT,
        severity=severity,
        reason_code="lts_high",
    )


@pytest.fixture
def improving(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every round offers a route with one fewer flag than the one before it.

    Three earlier versions of this fixture were wrong in instructive ways, and each
    correction was the loop being right rather than the loop being broken. Flagging one
    segment stopped after a single round, because locking that span left nothing to fix.
    Flagging every segment *identically* stopped immediately, because a candidate that
    scores the same as the original is not an improvement and the loop refuses to adopt
    it. Only a genuinely improving sequence makes the five-round cap observable, which is
    the point: a loop that iterates on no improvement is the bug, not the fixture.
    """

    def improvements(route: Route) -> int:
        # `StubRouter` names its answers `alt-<ask>-<index>`, and the ask count rises with
        # the round - so this is "one better than last time".
        return int(route.id.split("-")[1]) if route.id.startswith("alt-") else 0

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=1000.0)
        keep = max(1, len(segments) - improvements(route))
        return _scored(route, [_flag(segment.id) for segment in segments[:keep]])

    monkeypatch.setattr(loop, "score_once", fake)


class RecordingRouter(StubRouter):
    """A stub that keeps the keyword arguments every call was made with."""

    def __init__(self, *, offers: int = 1) -> None:
        super().__init__(offers=offers)
        self.routed: list[dict[str, Any]] = []
        self.detoured: list[dict[str, Any]] = []

    def route(self, waypoints: Any, *a: Any, **k: Any) -> Route:
        self.routed.append(dict(k))
        return _route()

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kw: Any) -> list[Route]:
        self.detoured.append(dict(kw))
        return super().alternatives(gpx, around, k, **kw)


# --- the request reaches the router --------------------------------------------


def test_a_reroute_carries_the_model_the_route_was_drawn_with(
    tmp_path: Path, improving: None
) -> None:
    """The costing model reached the first route and no reroute after it.

    `cli/plan.py` built the model and passed it to its own `router.route` call, and the
    loop then called `alternatives` bare - so `--avoid-high-stress` shaped the opening line
    and every detour the loop drew afterwards ignored it. A plan that arbitrates between a
    costed route and uncosted candidates is comparing two different questions, which is
    scope 7.1's whole subject.
    """
    from longrun.core.routing.custom_model import AVOID_HIGH_STRESS, to_custom_model

    model = to_custom_model(AVOID_HIGH_STRESS)
    router = RecordingRouter()

    plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=router,
        custom_model=model,
    )

    assert router.detoured, "the loop asked for no detour at all"
    assert all(call.get("custom_model") == model for call in router.detoured)


def test_a_plan_says_which_vector_drew_it_on_both_sheets(tmp_path: Path, improving: None) -> None:
    """ADR 0021 promised the sheet would name the vector that drew the route, and until M24
    no sheet did. The record rides on the manifest, which the scratchpad persists, so an
    edit in another process reports what the plan was drawn with."""
    from longrun.core.export.sheet_html import render_html
    from longrun.core.export.sheet_md import render_markdown
    from longrun.core.routing.custom_model import CustomModelParams, DrawnWith, to_custom_model

    drawn = DrawnWith(
        params=CustomModelParams(lts3=0.25),
        source="fitted",
        text="fitted for runner-1 from 50 pairs: lts3=0.25",
    )

    outcome = plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=StubRouter(),
        custom_model=to_custom_model(drawn.params),
        drawn_with=drawn,
    )

    assert outcome.plan is not None
    assert outcome.scratchpad.manifest.drawn_with == drawn
    assert outcome.plan.manifest.drawn_with == drawn
    assert "- Drawn with: fitted for runner-1 from 50 pairs: lts3=0.25" in render_markdown(
        outcome.plan
    )
    assert "Drawn with: fitted for runner-1 from 50 pairs: lts3=0.25" in render_html(outcome.plan)


def test_a_plan_nobody_said_was_drawn_says_nothing_about_a_vector(
    tmp_path: Path, improving: None
) -> None:
    """`None` is "not recorded", and the sheet does not fill it in with a guess."""
    from longrun.core.export.sheet_md import render_markdown

    outcome = plan_route(
        _request(), _ctx(tmp_path), start_at=START, route=_route(), router=StubRouter()
    )

    assert outcome.plan is not None
    assert outcome.plan.manifest.drawn_with is None
    assert "Drawn with" not in render_markdown(outcome.plan)


def test_an_avoid_polygon_reaches_every_call_the_loop_makes(
    tmp_path: Path, improving: None
) -> None:
    """Scope 6.4 files must-avoid areas as a *constraint*, so a detour may not re-enter one.

    `PlanRequest.avoid_polygons` has been declared since M1 and read by nothing on the plan
    path: the router layer carries it end to end and the loop never passed it.
    """
    area = {
        "type": "Polygon",
        "coordinates": [[[-122.42, 37.77], [-122.41, 37.77], [-122.41, 37.78], [-122.42, 37.77]]],
    }
    request = _request().model_copy(update={"avoid_polygons": [area]})
    router = RecordingRouter()

    plan_route(request, _ctx(tmp_path), start_at=START, route=_route(), router=router)

    assert router.detoured, "the loop asked for no detour at all"
    assert all(area in (call.get("avoid_polygons") or []) for call in router.detoured)


def test_an_avoided_name_reaches_the_router_as_an_area(
    tmp_path: Path, improving: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scope 6.4 admits a must-avoid by *name*, and `avoid_names` was written by
    `agent/intent.py` and read by nothing - so "avoid El Camino" was stored and ignored."""
    from longrun.core.data.cache import STATIC_DAY, SqliteCache, args_hash
    from longrun.core.data.geocode import USER_AGENT_ENV_VAR, geocode_args

    monkeypatch.setenv(USER_AGENT_ENV_VAR, "longrun test (nobody@example.invalid)")
    request = _request().model_copy(update={"avoid_names": ["El Camino Real"]})
    router = RecordingRouter()

    with SqliteCache() as cache:
        cache.put(
            "nominatim.search",
            args_hash(geocode_args("El Camino Real")),
            # A place name is not date-dependent (M5.8), so the day column is static.
            STATIC_DAY,
            [
                {
                    "display_name": "El Camino Real",
                    "lat": "37.4200",
                    "lon": "-122.1400",
                    "type": "primary",
                    "boundingbox": ["37.4190", "37.4260", "-122.1450", "-122.1380"],
                }
            ],
        )
        ctx = _ctx(tmp_path)
        ctx.cache = cache
        plan_route(request, ctx, start_at=START, route=_route(), router=router)

    assert router.detoured, "the loop asked for no detour at all"
    ids = {area.get("id") for call in router.detoured for area in call.get("avoid_polygons") or []}
    assert any(str(i).startswith("avoid-") for i in ids)


def test_a_per_run_override_reaches_the_plan_and_not_the_disk(
    tmp_path: Path, improving: None
) -> None:
    """Scope 6.1: overrides apply to this run and do not persist unless confirmed.

    `apply_overrides` has carried that promise since M1 and had no caller outside its own
    tests, so `PlanRequest.overrides` was a field a request could set and a plan ignored.
    """
    request = _request().model_copy(update={"overrides": {"traffic_tolerance": 1}})

    outcome = plan_route(
        request, _ctx(tmp_path), start_at=START, route=_route(), router=StubRouter()
    )

    pad = outcome.scratchpad
    assert pad.profile.traffic_tolerance.value == 1
    assert load_defaults().traffic_tolerance.value == 2, "the stored default was mutated"
    assert any("override" in note for note in pad.manifest.degradation)


def test_an_override_that_lowers_a_safety_floor_is_refused_and_said_to_be(
    tmp_path: Path, improving: None
) -> None:
    """Scope 6.3: a floor may be raised, never lowered - and a refusal is reported, not
    raised, because it is something to tell the runner rather than a reason to refuse them
    a plan."""
    request = _request().model_copy(update={"overrides": {"traffic_tolerance": 4}})

    outcome = plan_route(
        request, _ctx(tmp_path), start_at=START, route=_route(), router=StubRouter()
    )

    pad = outcome.scratchpad
    assert pad.profile.traffic_tolerance.value == 2, "the floor was lowered"
    assert any("refused" in note for note in pad.manifest.degradation)


# --- the cap ------------------------------------------------------------------


def test_the_loop_stops_at_five_rounds(tmp_path: Path, improving: None) -> None:
    """Scope 8.1 step 6: "iterate up to 5 rounds"."""
    router = StubRouter()

    outcome = plan_route(_request(), _ctx(tmp_path), start_at=START, route=_route(), router=router)

    assert outcome.scratchpad.round == 5
    assert outcome.scratchpad.status == "complete"
    assert outcome.plan is not None


def test_a_lower_cap_is_honoured(tmp_path: Path, improving: None) -> None:
    outcome = plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=StubRouter(),
        max_rounds=2,
    )
    assert outcome.scratchpad.round == 2


def test_an_alternative_that_is_no_better_ends_the_loop(tmp_path: Path) -> None:
    """The sabotage M3 and M4 both paid for, as a test.

    A proposer that returns the same route must stop the loop, not run five rounds and
    report five rounds of improvement it did not make.
    """
    router = StubRouter(same=True)

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=1000.0)
        return _scored(route, [_flag(segment.id) for segment in segments])

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(loop, "score_once", fake)
        outcome = plan_route(
            _request(), _ctx(tmp_path), start_at=START, route=_route(), router=router
        )

    assert outcome.scratchpad.round == 0
    assert outcome.scratchpad.status == "complete"


def test_no_router_is_flag_but_do_not_fix(tmp_path: Path, improving: None) -> None:
    """`NullRouter`'s degradation, at the level of the loop: repair mode has no router by
    design (scope 6.1), and a plan is still a plan."""
    outcome = plan_route(_request(), _ctx(tmp_path), start_at=START, route=_route(), router=None)

    assert outcome.scratchpad.round == 0
    assert outcome.plan is not None
    assert outcome.plan.residual_flags, "the flags are still reported"


# --- what was tried ------------------------------------------------------------


class BendingRouter(StubRouter):
    """Leaves the line 200 m either side of the flagged span, ~110 m to the north."""

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kw: Any) -> list[Route]:
        self.asked += 1
        start, end = around
        points = [
            p.model_copy(update={"lat": 37.7759}) if start - 200 < p.cum_dist_m < end + 200 else p
            for p in gpx.points
        ]
        return [Route(id=f"alt-{self.asked}-0", points=points)]


def test_a_reroute_records_the_line_it_left(tmp_path: Path, improving: None) -> None:
    """Scope 9: the alternatives, and what was tried beside each flagged segment."""
    outcome = plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=BendingRouter(),
        max_rounds=1,
    )

    assert outcome.plan is not None
    (tried,) = outcome.plan.attempts
    assert (tried.round, tried.outcome, tried.kept) == (1, "rerouted", "alternative 1")
    assert (tried.scorer, tried.reason_code) == ("segment_hostility", "lts_high")
    (left,) = tried.options
    assert (left.option, left.label) == ("B", "original")
    assert all(lat == 37.7749 for lat, _ in left.points), "the street it left, not the new one"
    assert len(left.points) < len(outcome.plan.route.points), "the stretch, not the route"
    assert [(d.scorer, d.soft) for d in left.score_deltas] == [("segment_hostility", 1)]


def test_a_line_nobody_scored_is_not_compared_with_one_somebody_did() -> None:
    """A kept line with no scores made the one passed over read "+8 hard", as if it were worse."""
    from longrun.core.plan.attempts import alternative

    kept = ("alternative 1", _route(), [ScorerResult(name="segment_hostility")])
    bent = _route().model_copy(
        update={"points": [p.model_copy(update={"lat": p.lat + 0.001}) for p in _route().points]}
    )
    other = ("original", bent, [ScorerResult(name="segment_hostility", flags=[_flag("s00000")])])
    option = alternative("B", kept, other)
    assert option is not None and option.score_deltas == []
    assert option.difference == "not scored on both lines: segment_hostility"


def test_an_attempt_says_where_it_is_on_the_final_line(tmp_path: Path, improving: None) -> None:
    outcome = plan_route(
        _request(), _ctx(tmp_path), start_at=START, route=_route(), router=BendingRouter()
    )
    assert outcome.plan is not None
    assert [a.round for a in outcome.plan.attempts] == [1, 2, 3, 4, 5]
    for each in outcome.plan.attempts:
        assert each.start_m is not None and each.end_m is not None
        assert 0 <= each.start_m < each.end_m <= outcome.plan.route.length_m


def test_a_router_that_offers_the_same_line_is_recorded_as_no_alternative(tmp_path: Path) -> None:
    """A flag nobody could fix and one nobody tried to fix are different things to read."""

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        return _scored(route, [_flag("s00000")])

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(loop, "score_once", fake)
        same = plan_route(
            _request(),
            _ctx(tmp_path),
            start_at=START,
            route=_route(),
            router=StubRouter(same=True),
        )
        none = plan_route(_request(), _ctx(tmp_path), start_at=START, route=_route(), router=None)

    assert same.plan is not None and none.plan is not None
    assert [(a.outcome, a.options) for a in same.plan.attempts] == [("no_alternative", [])]
    assert none.plan.attempts == [], "with no router nothing was tried"


# --- a close call -------------------------------------------------------------


def _tie(original: float, alternative: float) -> Any:
    """Every flag on the original route at one severity and on any other at another."""

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=1000.0)
        severity = original if route.id == "r" else alternative
        return _scored(route, [_flag(segment.id, severity) for segment in segments])

    return fake


@pytest.fixture
def tied(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two candidates inside one tier, the detour ahead by less than the margin."""
    monkeypatch.setattr(loop, "score_once", _tie(original=0.80, alternative=0.79))


@pytest.fixture
def tied_original_ahead(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same, with the route as drawn ahead by less than the margin."""
    monkeypatch.setattr(loop, "score_once", _tie(original=0.79, alternative=0.80))


def test_a_close_call_is_settled_and_recorded_rather_than_asked(tmp_path: Path, tied: None) -> None:
    """ADR 0067: the runner decided the planner never asks. The detour is ahead by less than
    the margin, so the loop takes it - the better by the tier key - and says on the sheet
    that the call was close and what it passed over."""
    from longrun.core.export.sheet_md import render_markdown

    outcome = plan_route(
        _request(), _ctx(tmp_path), start_at=START, route=_route(), router=StubRouter()
    )

    pad = outcome.scratchpad
    assert pad.status == "complete"
    assert outcome.plan is not None, "a close call finishes the plan; it does not park it"
    assert outcome.plan.status == "complete"
    assert len(pad.trade_offs) == 1
    close = pad.trade_offs[0]
    assert (close.chosen, close.passed_over) == ("alternative 1", "original")
    assert outcome.plan.trade_offs == pad.trade_offs
    assert pad.round == 1 and pad.locked, "the detour it took is locked like any reroute"

    sheet = render_markdown(outcome.plan)
    assert "## Close calls the planner settled" in sheet
    assert "kept alternative 1 over original" in sheet


def test_a_close_call_keeps_the_route_when_the_route_is_ahead(
    tmp_path: Path, tied_original_ahead: None
) -> None:
    """The other side of the same rule: the route as drawn stays, and the record says so."""
    outcome = plan_route(
        _request(), _ctx(tmp_path), start_at=START, route=_route(), router=StubRouter()
    )

    pad = outcome.scratchpad
    assert outcome.plan is not None and pad.status == "complete"
    assert pad.route is not None and pad.route.id == "r", "the line did not move"
    assert pad.round == 0 and not pad.locked
    assert [(t.chosen, t.passed_over) for t in pad.trade_offs] == [("original", "alternative 1")]


def test_a_stored_scratchpad_holds_no_question(tmp_path: Path, tied: None) -> None:
    """Nothing is waiting on the runner, so nothing about a question is persisted."""
    outcome = plan_route(
        _request(), _ctx(tmp_path), start_at=START, route=_route(), router=StubRouter()
    )
    path = outcome.scratchpad.save(tmp_path / "scratchpad.json")

    stored = path.read_text(encoding="utf-8")
    for gone in ('"question"', '"answers"', '"questions_asked"', "needs_input"):
        assert gone not in stored
    assert Scratchpad.load(path).trade_offs == outcome.scratchpad.trade_offs


def test_a_locked_span_is_not_offered_again(tmp_path: Path, improving: None) -> None:
    """Otherwise the lock is decorative and the loop reroutes the same segment five times."""
    router = StubRouter()
    outcome = plan_route(_request(), _ctx(tmp_path), start_at=START, route=_route(), router=router)

    pad = outcome.scratchpad
    assert len(pad.locked) == 5
    spans = {(round(lock.start_m), round(lock.end_m)) for lock in pad.locked}
    assert len(spans) == 5, f"the same span was rerouted twice: {spans}"


# --- no model -----------------------------------------------------------------


def test_the_whole_loop_runs_with_no_call_sites_configured(tmp_path: Path, tied: None) -> None:
    """ADR 0015. `NO_MODEL` is what every golden and every test runs with, and a close call
    is still settled and recorded with words - just terser ones."""
    outcome = plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=StubRouter(),
        sites=NO_MODEL,
    )

    assert outcome.plan is not None
    assert outcome.plan.trade_offs
    assert outcome.plan.trade_offs[0].comparison == "alternative 1 and original score within 0.15"


def test_the_model_writes_the_comparison_and_not_the_choice(tmp_path: Path, tied: None) -> None:
    """ADR 0019: the describer is handed both candidates and its answer is *prose*. The tier
    key chose before it was asked, and what it wrote goes on the sheet beside the choice."""
    from longrun.agent.loop import CallSites

    seen: list[tuple[str, str]] = []

    def describe(a: Any, b: Any) -> str:
        seen.append((a.label, b.label))
        return "B is 0.8 km longer; A has 600 m without a sidewalk at mile 4"

    outcome = plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=StubRouter(),
        sites=CallSites(describe=describe),
    )

    assert seen, "the describer was called"
    assert outcome.plan is not None
    pad = outcome.scratchpad
    assert pad.trade_offs, "the comparison it wrote is recorded on the close call"
    assert "sidewalk" in pad.trade_offs[0].comparison
    assert pad.trade_offs[0].chosen == "alternative 1", "the arithmetic chose, not the prose"


# --- step 8 --------------------------------------------------------------------


def test_the_imagery_step_is_reported_rather_than_skipped(tmp_path: Path, improving: None) -> None:
    """With no model there is no vision call site, whatever tile provider is configured. A
    step that is not run and not mentioned is indistinguishable from one that found nothing."""
    outcome = plan_route(_request(), _ctx(tmp_path), start_at=START, route=_route())

    # The blocker is the model: the call site exists (ADR 0083).
    notes = [n for n in outcome.scratchpad.manifest.degradation if "step 8" in n]
    assert notes == ["step 8 skipped: no model is available to look at imagery"]


def test_the_spot_check_sees_the_flagged_segments_of_the_finished_line(
    tmp_path: Path, improving: None
) -> None:
    """ADR 0083: it looks after the rounds are done, and what it says is stored and moves
    nothing."""
    seen: list[str] = []

    def look(route: Any, segments: Any, results: Any, ctx: Any) -> list[Observation]:
        seen.extend(s.id for s in segments)
        return [
            Observation(
                segment_id=segments[0].id,
                question="Is there a sidewalk?",
                answer="Yes.",
                confidence=0.4,
                provider="stub",
                reason="sidewalk not tagged",
            )
        ]

    def run(sites: CallSites) -> Plan:
        plan = plan_route(
            _request(), _ctx(tmp_path), start_at=START, route=_route(), sites=sites
        ).plan
        assert plan is not None
        return plan

    looked, blind = run(CallSites(spot_check=look)), run(CallSites())
    assert seen and looked.observations[0].segment_id == seen[0]
    assert set(seen) == {f.segment_id for f in looked.residual_flags}
    assert looked.residual_flags == blind.residual_flags
    assert not any("step 8 skipped" in note for note in looked.manifest.degradation)


def test_a_spot_check_that_breaks_costs_the_look_and_not_the_plan(
    tmp_path: Path, improving: None
) -> None:
    def broken(*_: Any) -> list[Observation]:
        raise RuntimeError("no eyes")

    plan = plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        sites=CallSites(spot_check=broken),
    ).plan
    assert plan is not None and plan.observations == []
    assert "step 8 stopped: no eyes" in plan.manifest.degradation
