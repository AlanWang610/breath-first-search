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

import math
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from longrun.agent import loop
from longrun.agent.loop import NO_MODEL, CallSites, LoopOutcome, plan_route
from longrun.core.data.cache import SqliteCache
from longrun.core.export.sheet_md import render_markdown
from longrun.core.geo.gpx import normalize
from longrun.core.geo.segments import segment_route
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.plan import Attempt, Observation, Plan
from longrun.core.models.request import PlanRequest
from longrun.core.plan.arbitrate import Candidate, TierScore
from longrun.core.plan.attempts import attempt
from longrun.core.plan.lengths import (
    LONGER_SAID,
    OFF_TARGET_SAID,
    SHORTER_SAID,
    TOO_LONG_SAID,
    hard_ground,
    pays_m,
    places,
)
from longrun.core.plan.pipeline import ScoredRoute
from longrun.core.plan.scratchpad import Scratchpad
from longrun.core.preferences.floors import SafetyFloors
from longrun.core.preferences.standing import Standing
from longrun.core.preferences.store import load_defaults

START = datetime(2026, 3, 15, 7, 30)

#: The latitude `_route` runs along, and the longitude it starts at.
STREET, LON0 = 37.7749, -122.4194


def _route(route_id: str = "r", n: int = 251) -> Route:
    return Route(
        id=route_id,
        points=[
            RoutePoint(lat=STREET, lon=-122.4194 + i * 0.001139, cum_dist_m=i * 100.0)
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
    """Joins the two ends it is given by a line a block to the north, as a grid would.

    The loop cuts the line at two pins and asks for a path between them, so a stub that
    handed back a whole route of its own was answering a question nobody asked any more.
    """

    name = "stub"

    def __init__(self, *, same: bool = False, block: float = 0.0005) -> None:
        self.asked = 0
        self.same = same
        self.block = block

    def route(self, waypoints: Any, *a: Any, **k: Any) -> Route:
        return _route()

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kw: Any) -> list[Route]:
        self.asked += 1
        if self.same:
            return [gpx.model_copy(update={"id": f"same-{self.asked}"})]
        ends = {0, len(gpx.points) - 1}
        return [
            Route(
                id=f"alt-{self.asked}",
                points=normalize(
                    [
                        (p.lat if i in ends else p.lat + self.block, p.lon, None)
                        for i, p in enumerate(gpx.points)
                    ]
                ),
            )
        ]

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:  # pragma: no cover
        return track, [None] * len(track.points)


def _on_the_street(route: Route, segment: Any) -> bool:
    """Whether a segment still runs along the line `_route` drew."""
    points = route.points[segment.start_idx : segment.end_idx + 1]
    return all(abs(p.lat - STREET) < 1e-9 for p in points)


def _scored(route: Route, flags: list[Flag], segment_m: float = 1000.0) -> ScoredRoute:
    segments = segment_route(route, max_len_m=segment_m)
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
    """The street is flagged for its whole length, and the next street over is not.

    So every detour is an improvement and there is always another segment to fix, which is
    what makes the five-round cap observable.
    """

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=1000.0)
        return _scored(route, [_flag(s.id) for s in segments if _on_the_street(route, s)])

    monkeypatch.setattr(loop, "score_once", fake)


class RecordingRouter(StubRouter):
    """A stub that keeps the keyword arguments every call was made with."""

    def __init__(self) -> None:
        super().__init__()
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
    from longrun.core.data.cache import SqliteCache
    from longrun.core.data.geocode import USER_AGENT_ENV_VAR

    monkeypatch.setenv(USER_AGENT_ENV_VAR, "longrun test (nobody@example.invalid)")
    request = _request().model_copy(update={"avoid_names": ["El Camino Real"]})
    router = RecordingRouter()
    at = _route().points[0]
    beside = {"display_name": "El Camino Real", "lat": str(at.lat), "lon": str(at.lon + 0.005)}
    monkeypatch.setattr("longrun.core.data.geocode._get", lambda args, contact: [beside])

    with SqliteCache() as cache:
        ctx = _ctx(tmp_path)
        ctx.cache = cache
        plan_route(request, ctx, start_at=START, route=_route(), router=router)

    assert router.detoured, "the loop asked for no detour at all"
    ids = {area.get("id") for call in router.detoured for area in call.get("avoid_polygons") or []}
    assert any(str(i).startswith("avoid-") for i in ids)


def test_a_street_that_is_not_there_is_a_warning_on_the_sheet(
    tmp_path: Path, improving: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #55, item 1. It was a note, which the web page and the terminal never showed."""
    from longrun.core.data.geocode import USER_AGENT_ENV_VAR
    from longrun.core.export.sheet_html import render_html

    monkeypatch.setenv(USER_AGENT_ENV_VAR, "longrun test (nobody@example.invalid)")
    abroad = {"display_name": "Broadway", "lat": "-37.8931", "lon": "144.62"}
    monkeypatch.setattr("longrun.core.data.geocode._get", lambda args, contact: [abroad])
    router = RecordingRouter()
    with SqliteCache() as cache:
        ctx = _ctx(tmp_path)
        ctx.cache = cache
        request = _request().model_copy(update={"avoid_names": ["Broadway"]})
        plan = plan_route(request, ctx, start_at=START, route=_route(), router=router).plan

    assert plan is not None
    said = "no street called Broadway was found near this route, so it was not avoided"
    assert any(said in line for line in plan.warnings)
    assert not any(said in note for note in plan.manifest.degradation), "said once"
    assert said in render_markdown(plan) and said in render_html(plan)
    ids = {area.get("id") for call in router.detoured for area in call.get("avoid_polygons") or []}
    assert not any(str(i).startswith("avoid-") for i in ids)


def test_a_start_on_the_avoided_street_still_gets_a_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A house on Ward Parkway: nothing reaches it without the street, so the street is made
    dear instead of closed, for this line and every later one. A drawn polygon stays closed."""
    from longrun.core.models.geometry import LatLon
    from longrun.core.models.routing import RoutingPolicy
    from longrun.core.routing.base import NoRouteError

    first, last = (LatLon(lat=p.lat, lon=p.lon) for p in (_route().points[0], _route().points[-1]))

    class Enclosed(RecordingRouter):
        def route(self, waypoints: Any, *a: Any, **k: Any) -> Route:
            if any("multiply_by" not in a["properties"] for a in k["avoid_polygons"] or []):
                raise NoRouteError(first, last)
            return super().route(waypoints, *a, **k)

    dot = {"type": "MultiPolygon", "coordinates": [[[[-94.0, 39.0]] * 4]]}
    ward = {"street": "ward parkway", "asked": "Ward Parkway"}
    street = {"type": "Feature", "id": "a", "properties": ward, "geometry": dot}
    drawn = {"type": "Feature", "id": "b", "properties": {}, "geometry": dot}
    request = _request().model_copy(update={"mode": "generate", "start": first, "end": last})
    for areas, planned in (([street], True), ([street, drawn], False), ([drawn], False)):
        policy = RoutingPolicy(avoid_polygons=areas)
        monkeypatch.setattr("longrun.agent.loop.policy_for", lambda *_, p=policy: p)
        outcome = plan_route(
            request, _ctx(tmp_path), start_at=START, router=Enclosed(), max_rounds=0
        )

        assert (outcome.plan is not None) == planned
        said = [w for w in outcome.plan.warnings if "as little of it" in w] if outcome.plan else []
        assert len(said) == planned


def test_no_detour_runs_back_along_a_street_that_could_only_be_made_dear(
    tmp_path: Path, improving: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sent round another flagged stretch, a detour took the shortest way: 298 m of the avoided
    street the opening line had gone round. Closed, the street needs no such look."""
    import geopandas as gpd
    from shapely.geometry import LineString

    from longrun.core.models.routing import RoutingPolicy
    from longrun.core.routing.avoid import loosened

    # The street a block north, which is the way round that the stub's detours take.
    points = [(p.lon, p.lat + 0.0005) for p in _route().points]
    gpd.GeoDataFrame(
        {"name": ["Ward Parkway"], "ref": [None], "highway": ["primary"]},
        geometry=[LineString(points)],
        crs="EPSG:4326",
    ).to_file(tmp_path / "ways.gpkg", driver="GPKG")
    ward = {"street": "ward parkway", "asked": "Ward Parkway"}
    closed = [{"type": "Feature", "id": "avoid-0", "properties": ward}]
    request = _request().model_copy(update={"avoid_names": ["Ward Parkway"]})
    for areas, moved in ((closed, True), (loosened(closed, ["Ward Parkway"]), False)):
        policy = RoutingPolicy(avoid_polygons=areas)
        monkeypatch.setattr("longrun.agent.loop.policy_for", lambda *_, p=policy: p)
        outcome = plan_route(
            request, _ctx(tmp_path), start_at=START, route=_route(), router=StubRouter()
        )

        assert (outcome.scratchpad.round > 0) == moved


def test_a_plan_says_what_avoiding_a_place_cost_and_not_when_it_cost_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2.1 km became 10.9 and the sheet did not say why. The line is drawn once more without
    the name, and both lengths are said when they differ by more than a detour may."""
    from longrun.core.models.geometry import LatLon
    from longrun.core.models.routing import RoutingPolicy
    from longrun.core.plan.avoided import COST_SAID

    class Roundabout(RecordingRouter):
        def route(self, *args: Any, **kwargs: Any) -> Route:
            drawn = _route()
            if not kwargs.get("avoid_polygons") or not closed_costs:
                return drawn
            points = [p.model_copy(update={"cum_dist_m": p.cum_dist_m * 3}) for p in drawn.points]
            return drawn.model_copy(update={"points": points})

    dot = {"type": "MultiPolygon", "coordinates": [[[[-94.0, 39.0]] * 4]]}
    area = {"type": "Feature", "id": "a", "properties": {"asked": "El Camino"}, "geometry": dot}
    monkeypatch.setattr(
        "longrun.agent.loop.policy_for", lambda *_: RoutingPolicy(avoid_polygons=[area])
    )
    for closed_costs in (True, False):
        first, last = _route().points[0], _route().points[-1]
        request = _request().model_copy(
            update={
                "mode": "generate",
                "avoid_names": ["El Camino", "Nowhere Road"],
                "start": LatLon(lat=first.lat, lon=first.lon),
                "end": LatLon(lat=last.lat, lon=last.lon),
            }
        )
        outcome = plan_route(
            request, _ctx(tmp_path), start_at=START, router=Roundabout(), max_rounds=0
        )

        assert outcome.plan is not None
        said = [w for w in outcome.plan.warnings if w.startswith(f"{COST_SAID}El Camino")]
        assert len(said) == closed_costs
        # A name that was not honoured cost nothing, and is not said to have.
        assert not any("Nowhere Road makes" in w for w in outcome.plan.warnings)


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


def test_an_override_past_a_floor_the_runner_raised_says_the_floor_is_stricter(
    tmp_path: Path, improving: None
) -> None:
    """ "Applied to this plan" read as though the plan used it, and the plan used the floor."""
    ctx = _ctx(tmp_path)
    ctx.standing = Standing(floors=SafetyFloors(dry_gap_hard_min=60))
    for asked, said in ((80, True), (50, False)):
        request = _request().model_copy(update={"overrides": {"water_gap_max_min": asked}})
        outcome = plan_route(request, ctx, start_at=START, route=_route(), router=StubRouter())
        notes = outcome.scratchpad.manifest.degradation
        assert any("overrides applied" in note for note in notes)
        assert any("your floor dry_gap_hard_min is 60 min" in note for note in notes) is said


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


def test_a_reroute_records_the_line_it_left(tmp_path: Path, improving: None) -> None:
    """Scope 9: the alternatives, and what was tried beside each flagged segment."""
    outcome = plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=StubRouter(),
        max_rounds=1,
    )

    assert outcome.plan is not None
    (tried,) = outcome.plan.attempts
    # Two were scored: the flagged segment alone, and the run of its flagged neighbours. The
    # longer one leaves less of the street, so it is the one that was kept.
    assert (tried.round, tried.outcome, tried.kept) == (1, "rerouted", "alternative 2")
    assert (tried.scorer, tried.reason_code) == ("segment_hostility", "lts_high")
    assert [(o.option, o.label) for o in tried.options] == [
        ("B", "original"),
        ("C", "alternative 1"),
    ]
    left = tried.options[0]
    assert all(lat == STREET for lat, _ in left.points), "the street it left, not the new one"
    assert len(left.points) < len(outcome.plan.route.points), "the stretch, not the route"
    assert left.score_deltas[0].scorer == "segment_hostility" and left.score_deltas[0].soft > 0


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
        _request(), _ctx(tmp_path), start_at=START, route=_route(), router=StubRouter()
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
    """One flag, at one severity on the street and at another once the line has moved."""

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=1000.0)
        moved = any(abs(p.lat - STREET) > 1e-9 for p in route.points)
        severity = alternative if moved else original
        return _scored(route, [_flag(segments[5].id, severity)])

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


def _likes_the_next_street(ctx: ScorerContext, runs: int) -> ScorerContext:
    """`runs` runs that all asked for a more scenic line."""
    from longrun.core.models.profile import InferredFrom

    said = InferredFrom(
        topic="scenery", runs=runs, leaning=0.44 if runs > 1 else 0.0, counts=runs > 1, text="x"
    )
    entry = ctx.profile.scenery_vs_directness.model_copy(update={"inferred_from": (said,)})
    ctx.profile = ctx.profile.model_copy(update={"scenery_vs_directness": entry})
    return ctx


@pytest.mark.parametrize(
    ("street", "detour", "runs", "chosen"),
    [
        (0.79, 0.80, 2, "alternative 1"),
        (0.80, 0.80, 2, "alternative 1"),
        (0.79, 0.80, 1, "original"),
        (0.80, 0.80, 1, None),
        # Clearly worse, so what was said after earlier runs has no say.
        (0.50, 0.80, 2, None),
    ],
)
def test_what_two_runs_said_settles_a_draw_and_only_a_draw(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    street: float,
    detour: float,
    runs: int,
    chosen: str | None,
) -> None:
    """ADR 0095. The line the loop was comparing anyway, and never one drawn for it."""
    from longrun.core.models.measurement import SegmentMeasurement
    from longrun.core.scorers._common import ROUTE_SUMMARY_ID

    tie = _tie(original=street, alternative=detour)

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        scored: ScoredRoute = tie(route, *args, **kwargs)
        path = any(abs(p.lat - STREET) > 1e-9 for p in route.points)
        measured = SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID, values={"off_street_fraction": 0.5 if path else 0.0}
        )
        scored.results.append(ScorerResult(name="scenery", measurements=[measured]))
        return scored

    monkeypatch.setattr(loop, "score_once", fake)
    ctx = _likes_the_next_street(_ctx(tmp_path), runs)
    outcome = plan_route(
        _request(), ctx, start_at=START, route=_route(), router=StubRouter(), max_rounds=1
    )
    assert outcome.plan is not None
    assert [t.chosen for t in outcome.plan.trade_offs] == ([] if chosen is None else [chosen])
    moved = any(abs(p.lat - STREET) > 1e-9 for p in outcome.plan.route.points)
    assert moved == (chosen == "alternative 1")
    if moved:
        said = outcome.plan.trade_offs[0].comparison
        assert "what you said after earlier runs settled it (scenery)" in said
        [option] = outcome.plan.attempts[0].options
        assert option.difference.startswith("what you said after earlier runs settled it")


class _BothSides(StubRouter):
    """A block to the north, and its mirror to the south."""

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kw: Any) -> list[Route]:
        north = super().alternatives(gpx, around, k, **kw)
        self.block = -self.block
        south = super().alternatives(gpx, around, k, **kw)
        self.block = -self.block
        return [*north, *south]


def test_remarks_cost_one_margin_when_every_round_makes_the_line_safer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 68. Both ways round clear one safety flag, which is why the round takes one, and the
    southern is a little less comfortable and further off the street."""
    from longrun.core.models.measurement import SegmentMeasurement
    from longrun.core.plan.arbitrate import TRADEOFF_MARGIN, score_candidate
    from longrun.core.scorers._common import ROUTE_SUMMARY_ID

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=1000.0)
        moved = [s for s in segments if not _on_the_street(route, s)]
        south = [
            s
            for s in moved
            if any(p.lat < STREET - 1e-9 for p in route.points[s.start_idx : s.end_idx + 1])
        ]
        flags = []
        for lon in (-122.40, -122.33, -122.26, -122.19, -122.15):
            here = next(s for s in segments if route.points[s.end_idx].lon >= lon)
            flags.append(_flag(here.id, 0.56 if here in south else 0.5))
            if here not in moved:
                flags.append(_flag(here.id).model_copy(update={"tier": Tier.SAFETY}))
        off_street = SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={"off_street_fraction": (len(moved) + len(south)) / (2 * len(segments))},
        )
        scored = _scored(route, flags)
        scored.results.append(ScorerResult(name="scenery", measurements=[off_street]))
        return scored

    monkeypatch.setattr(loop, "score_once", fake)

    def key(runs: int) -> tuple[float, ...]:
        ctx = _likes_the_next_street(_ctx(tmp_path), runs)
        plan = plan_route(
            _request(), ctx, start_at=START, route=_route(), router=_BothSides(), max_rounds=5
        ).plan
        assert plan is not None
        return score_candidate("x", plan.results, plan.segments, plan.route.length_m).tier_key()

    without, leaned = key(1), key(2)
    assert leaned[:-1] == pytest.approx(without[:-1]), "as safe as it would have been"
    assert 0 < leaned[-1] - without[-1] < TRADEOFF_MARGIN


def test_remarks_cost_one_margin_however_many_rounds_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0095. Each detour is a little less comfortable and further off the street, and each is
    a draw with the line it replaces. The first line is what the search has without remarks."""
    from longrun.core.models.measurement import SegmentMeasurement
    from longrun.core.plan.arbitrate import TRADEOFF_MARGIN, score_candidate
    from longrun.core.scorers._common import ROUTE_SUMMARY_ID

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=1000.0)
        moved = [s for s in segments if not _on_the_street(route, s)]
        flags = []
        for lon in (-122.40, -122.33, -122.26, -122.19, -122.15):
            here = next(s for s in segments if route.points[s.end_idx].lon >= lon)
            flags.append(_flag(here.id, 0.56 if here in moved else 0.5))
        off_street = SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={"off_street_fraction": len(moved) / len(segments)},
        )
        scored = _scored(route, flags)
        scored.results.append(ScorerResult(name="scenery", measurements=[off_street]))
        return scored

    monkeypatch.setattr(loop, "score_once", fake)

    def comfort(runs: int) -> tuple[float, int]:
        ctx = _likes_the_next_street(_ctx(tmp_path), runs)
        outcome = plan_route(
            _request(), ctx, start_at=START, route=_route(), router=StubRouter(), max_rounds=5
        )
        plan = outcome.plan
        assert plan is not None
        made = score_candidate("x", plan.results, plan.segments, plan.route.length_m)
        return made.tier_key()[-1], sum("earlier runs" in t.comparison for t in plan.trade_offs)

    without, none = comfort(1)
    leaned, settled = comfort(2)
    assert none == 0 and settled >= 1
    assert 0 < leaned - without < TRADEOFF_MARGIN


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
    said = outcome.plan.trade_offs[0].comparison
    assert re.fullmatch(r"original is [+-]\d+ m against alternative 1; \S+ .*\d.*", said), said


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


# --- what a round may not touch, and where it goes next ------------------------


@pytest.mark.parametrize(("weight", "rounds"), [(None, 0), (1.0, 1)])
def test_a_round_takes_the_way_the_runners_weights_are_for(
    tmp_path: Path, weight: float | None, rounds: int
) -> None:
    """A weight was accepted, saved and read by nothing but surface (ADR 0132)."""
    from longrun.core.scorers.rests_on import judged_by

    def one(name: str, reason: str, severity: float, segment_id: str, ctx: Any) -> ScorerResult:
        flag = _flag(segment_id, severity).model_copy(
            update={"scorer": name, "reason_code": reason}
        )
        held = judged_by(name, ctx.profile, ctx.standing)
        ran = [SegmentMeasurement(segment_id=segment_id, values={"x": 1})]
        flags = [flag] if severity else []
        return ScorerResult(name=name, flags=flags, measurements=ran, judged_by=held)

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=1000.0)
        moved = any(abs(p.lat - STREET) > 1e-9 for p in route.points)
        stops, dark = (0.0, 0.7) if moved else (0.5, 0.0)
        at = segments[5].id
        results = [
            one("stop_density", "stops_per_km_above_tolerance", stops, at, ctx),
            one("lighting", "unlit_in_darkness", dark, segments[2].id, ctx),
        ]
        return replace(_scored(route, []), results=results)

    request = _request()
    if weight is not None:
        given = {"stops_tolerance": {"value": 3.0, "weight": weight}}
        request = request.model_copy(update={"overrides": given})
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(loop, "score_once", fake)
        outcome = plan_route(
            request, _ctx(tmp_path), start_at=START, route=_route(), router=StubRouter()
        )
    assert outcome.scratchpad.round == rounds


def test_a_flag_that_counts_for_nothing_gets_no_round(tmp_path: Path, improving: None) -> None:
    """At -1 a stretch is listed and not worked on: no way round it could be better for it."""
    from longrun.core.plan import weighting

    router = StubRouter()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(weighting, "profile_weight", lambda *_: 0.0)
        outcome = plan_route(
            _request(), _ctx(tmp_path), start_at=START, route=_route(), router=router
        )
    assert router.asked == 0
    assert outcome.plan is not None and outcome.plan.residual_flags


def test_no_round_is_for_a_shoulder(tmp_path: Path) -> None:
    """It is said and not weighed (ADR 0141)."""
    said = {"scorer": "surface_profile", "reason_code": "sustained_shoulder_running"}

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=1000.0)
        flags = [_flag(s.id).model_copy(update=said) for s in segments if _on_the_street(route, s)]
        return _scored(route, flags)

    router = StubRouter()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(loop, "score_once", fake)
        outcome = plan_route(
            _request(), _ctx(tmp_path), start_at=START, route=_route(), router=router
        )
    assert router.asked == 0
    assert outcome.plan is not None and outcome.plan.residual_flags


def test_the_loop_moves_on_from_a_segment_it_cannot_fix(tmp_path: Path) -> None:
    """Scope 8.1 step 6 says "for each". The loop stopped at the first stretch with no
    better line, so one unfixable flag hid every fixable one behind it."""

    class Stuck(StubRouter):
        def alternatives(self, gpx: Route, *a: Any, **kw: Any) -> list[Route]:
            """Nothing for the far end of the street; a block north everywhere else."""
            if gpx.points[-1].lon > _route().points[-20].lon:
                self.asked += 1
                return []
            return super().alternatives(gpx, *a, **kw)

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=1000.0)
        # Position weighting puts the last kilometre first (scope 8.3).
        flags = [_flag(segments[i].id) for i in (5, -1) if _on_the_street(route, segments[i])]
        return _scored(route, flags)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(loop, "score_once", fake)
        outcome = plan_route(
            _request(), _ctx(tmp_path), start_at=START, route=_route(), router=Stuck()
        )

    assert outcome.scratchpad.round == 1
    assert [a.outcome for a in outcome.scratchpad.attempts] == ["no_alternative", "rerouted"]


def test_a_detour_keeps_the_points_the_runner_asked_to_pass(
    tmp_path: Path, improving: None
) -> None:
    """The detour was asked for as start, pin, pin, finish - so a request's via points, and
    every reroute before this one, were simply not in the question."""
    from longrun.core.models.geometry import LatLon

    street = _route()
    via = [LatLon(lat=street.points[i].lat, lon=street.points[i].lon) for i in (42, 133)]
    request = _request().model_copy(update={"via": via})

    outcome = plan_route(request, _ctx(tmp_path), start_at=START, route=street, router=StubRouter())

    assert outcome.scratchpad.round >= 2
    line = outcome.scratchpad.route
    assert line is not None
    passed = {(p.lat, p.lon) for p in line.points}
    assert all((v.lat, v.lon) in passed for v in via)


def test_a_lock_follows_the_ground_it_was_set_on(tmp_path: Path, improving: None) -> None:
    """A lock is metres along the line, and a detour before it moves every metre after it."""
    from longrun.core.models.request import LockedRange

    street = _route()
    request = _request().model_copy(
        update={"locked": [LockedRange(start_m=12_000.0, end_m=13_000.0, reason="mine")]}
    )
    held = {(p.lat, p.lon) for p in street.points if 12_000.0 <= p.cum_dist_m <= 13_000.0}

    # Two blocks over, so a detour adds enough length to tell the frames apart.
    outcome = plan_route(
        request, _ctx(tmp_path), start_at=START, route=street, router=StubRouter(block=0.0006)
    )

    assert outcome.plan is not None and outcome.scratchpad.round >= 3
    line = outcome.plan.route
    (mine,) = outcome.plan.request.locked
    assert mine.start_m > 12_030.0, "detours before the lock moved it"
    inside = {(p.lat, p.lon) for p in line.points if mine.start_m - 1 <= p.cum_dist_m <= mine.end_m}
    # The stub's line is on `normalize`'s distances and `_route`'s are nominal, so the two
    # frames differ by a few metres over 12 km; the ground is what has to match.
    assert len(held & inside) >= len(held) - 1


def test_an_override_changes_what_the_scorers_read(tmp_path: Path) -> None:
    """It reached the scratchpad, and the scorers read the context: the sheet said the
    override applied while every number on it came from the stored profile."""
    seen: list[int] = []

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        seen.append(ctx.profile.traffic_tolerance.value)
        return _scored(route, [])

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(loop, "score_once", fake)
        plan_route(
            _request().model_copy(update={"overrides": {"traffic_tolerance": 1}}),
            _ctx(tmp_path),
            start_at=START,
            route=_route(),
        )
    assert seen == [1]


def test_one_refused_override_does_not_take_the_others_with_it(
    tmp_path: Path, improving: None
) -> None:
    request = _request().model_copy(
        update={"overrides": {"traffic_tolerance": 4, "darkness_tolerance": True}}
    )
    pad = plan_route(request, _ctx(tmp_path), start_at=START, route=_route()).scratchpad

    assert pad.profile.traffic_tolerance.value == 2
    assert pad.profile.darkness_tolerance.value is True


def test_a_soft_flag_is_not_worth_a_detour_past_the_runners_tolerance(
    tmp_path: Path, improving: None
) -> None:
    """`detour_tolerance_pct` was read when tuning a vector and never when planning."""
    far = StubRouter(block=0.02)
    outcome = plan_route(_request(), _ctx(tmp_path), start_at=START, route=_route(), router=far)

    assert far.asked > 0
    assert outcome.scratchpad.round == 0, "4 km further to leave a street that is only disliked"


def test_a_round_that_would_outrun_the_clock_is_not_started(
    tmp_path: Path, improving: None
) -> None:
    """Scope 6.4: degrade before the budget is exceeded, not after."""
    ctx = _ctx(tmp_path)
    ctx.budget = Budget(latency_budget_s=0.000001)
    router = StubRouter()

    outcome = plan_route(_request(), ctx, start_at=START, route=_route(), router=router)

    assert outcome.plan is not None and router.asked == 0
    [note] = [n for n in outcome.plan.manifest.degradation if n.startswith("stopped improving")]
    # The page's form does not make the runner's own line; its Repair has a box of its own.
    box = 'or "Minutes for the repair" on the page'
    assert note.endswith(f"another candidate (`--minutes 2` gives it longer, {box})")


def test_the_note_counts_what_the_sheet_and_the_terminal_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It was written when the rounds ended, and the checks then tried one more: "after 0
    stretch(es) tried" beside a sheet that listed Try 1 and a terminal that said 1."""
    _checked(monkeypatch, 8, 10_000, 11_000)
    left = iter([0])
    monkeypatch.setattr(loop._Search, "passes_left", lambda self, budget: next(left, 5))
    plan = _repaired(tmp_path, _TwoWays(far=26_000, near=None)).plan
    assert plan is not None and len(plan.attempts) == 1
    [note] = [n for n in plan.manifest.degradation if n.startswith("stopped improving")]
    assert note.startswith("stopped improving after 1 stretch(es) tried, 0 rerouted: ")
    assert "1 stretch(es) tried, 0 rerouted." in render_markdown(plan)


# --- step 7: the hour ------------------------------------------------------------


def test_a_window_is_settled_on_its_best_hour(tmp_path: Path) -> None:
    """Scope 8.1 step 7. The sweep printed a table, and the plan was scored at the window's
    first hour whatever the table said."""
    from datetime import time, timedelta

    from longrun.core.models.measurement import SegmentMeasurement
    from longrun.core.models.request import TimeWindow

    hours = {"05:00": (90.0, 20.0), "06:00": (30.0, 21.0), "07:00": (0.0, 22.0), "10:00": (0.0, 31)}

    def fake(route: Route, request: Any, ctx: Any, *, start_at: datetime, **kw: Any) -> ScoredRoute:
        scored = _scored(route, [])
        sweep = ScorerResult(
            name="start_time_optimizer",
            measurements=[
                SegmentMeasurement(
                    segment_id=f"start@{at}",
                    values={"start": at, "dark_minutes": dark, "peak_wbgt_c": wbgt},
                )
                for at, (dark, wbgt) in hours.items()
            ],
        )
        etas = [start_at + timedelta(minutes=i) for i in range(len(route.points))]
        return ScoredRoute(route, scored.segments, [sweep], etas)

    request = PlanRequest(
        mode="repair",
        date=START.date(),
        start_window=TimeWindow(earliest=time(5), latest=time(10)),
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(loop, "score_once", fake)
        plan = plan_route(
            request, _ctx(tmp_path), start_at=datetime(2026, 3, 15, 5), route=_route()
        ).plan

    assert plan is not None and plan.start_choice is not None
    assert plan.start_choice.start == plan.etas[0] == datetime(2026, 3, 15, 7)
    assert plan.start_choice.considered == 4
    assert "0 min in the dark" in plan.start_choice.reason


# --- step 9: a failed check ------------------------------------------------------


def test_a_failed_check_with_a_place_goes_back_to_rerouting(tmp_path: Path) -> None:
    """Scope 8.1 step 9: "failure returns to step 6 with the failing segment"."""
    from dataclasses import replace

    from longrun.core.models.verification import CheckResult, VerifyReport

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        scored = _scored(route, [])
        broken = _on_the_street(route, scored.segments[8])
        check = CheckResult(
            number=3,
            name="no_gaps",
            status="failed" if broken else "passed",
            segment_ids=[scored.segments[8].id] if broken else [],
        )
        return replace(scored, verify=VerifyReport(results=[check]))

    router = RecordingRouter()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(loop, "score_once", fake)
        outcome = plan_route(
            _request(), _ctx(tmp_path), start_at=START, route=_route(), router=router
        )

    assert outcome.plan is not None and outcome.plan.verify is not None
    assert outcome.plan.verify.results[0].status == "passed"
    assert outcome.scratchpad.round == 1
    assert "check 3 failed here" in (outcome.scratchpad.locked[0].reason or "")
    assert router.detoured[0]["avoid_polygons"] == [], "a gap is joined, not closed off"


def _gaps_at(monkeypatch: pytest.MonkeyPatch, *places: int) -> None:
    """A line that jumps a gap in each of these segments until it leaves the street there."""
    from longrun.core.models.verification import CheckResult, VerifyReport

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        gaps = [
            s.id
            for s in made.segments
            if _on_the_street(route, s)
            and any(i * 1000.0 <= s.cum_start_m + s.length_m / 2 < (i + 1) * 1000.0 for i in places)
        ]
        check = CheckResult(
            number=3, name="no_gaps", status="failed" if gaps else "passed", segment_ids=gaps
        )
        return replace(made, verify=VerifyReport(results=[check]))

    monkeypatch.setattr(loop, "score_once", fake)


def test_a_line_with_two_gaps_has_both_mended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A way that closed one of two was refused because the check still failed, so neither was."""
    _gaps_at(monkeypatch, 4, 15)
    outcome = _verified(tmp_path, StubRouter())
    assert outcome.plan is not None and outcome.plan.verify is not None
    assert outcome.plan.verify.results[0].status == "passed"
    assert outcome.scratchpad.round == 2
    assert [a.outcome for a in outcome.plan.attempts] == ["rerouted", "rerouted"]


def test_a_gap_that_cannot_be_closed_does_not_keep_the_next_from_being(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class NoWayRoundTheFirst(StubRouter):
        def alternatives(self, gpx: Route, *args: Any, **kw: Any) -> list[Route]:
            if gpx.points[0].lon < _route().points[80].lon:
                self.asked += 1
                return []
            return super().alternatives(gpx, *args, **kw)

    _gaps_at(monkeypatch, 4, 15)
    outcome = _verified(tmp_path, NoWayRoundTheFirst())
    assert outcome.plan is not None and outcome.plan.verify is not None
    [check] = outcome.plan.verify.results
    left = [s for s in outcome.plan.segments if s.id in check.segment_ids]
    assert left and all(3_000 < s.cum_start_m < 6_000 for s in left)
    assert outcome.scratchpad.round == 1, "the second is mended, and the first tried once"
    assert [a.outcome for a in outcome.plan.attempts] == ["no_alternative", "rerouted"]


def test_a_way_that_swaps_one_gap_for_another_is_not_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.core.models.verification import CheckResult, VerifyReport

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        moved = not all(_on_the_street(route, s) for s in made.segments)
        gap = CheckResult(
            number=3,
            name="no_gaps",
            status="failed",
            segment_ids=[made.segments[15 if moved else 4].id],
        )
        return replace(made, verify=VerifyReport(results=[gap]))

    monkeypatch.setattr(loop, "score_once", fake)
    outcome = _verified(tmp_path, StubRouter())
    assert outcome.scratchpad.round == 0


def test_a_gap_on_a_straight_road_is_joined_along_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The way between the two sides was dropped as the line there was already, and the record
    said that the router had no other."""
    from longrun.core.models.verification import VerifyReport
    from longrun.core.verify.checks import check_3_no_gaps, gap_indices

    class AlongTheRoad(StubRouter):
        def alternatives(self, gpx: Route, *args: Any, **kw: Any) -> list[Route]:
            a, b = gpx.points[0], gpx.points[-1]
            steps = max(2, int(gpx.length_m / 50))
            lons = [a.lon + (b.lon - a.lon) * i / steps for i in range(steps + 1)]
            return [Route(id="road", points=normalize([(a.lat, lon, None) for lon in lons]))]

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        at = gap_indices(route)
        ids = [s.id for s in made.segments if any(s.start_idx <= i <= s.end_idx for i in at)]
        check = check_3_no_gaps(route).model_copy(update={"segment_ids": ids})
        return replace(made, verify=VerifyReport(results=[check]))

    monkeypatch.setattr(loop, "score_once", fake)
    lons = [-122.4194 + i * 0.0005 for i in range(400) if i not in range(200, 206)]
    line = Route(id="r", points=normalize([(STREET, lon, None) for lon in lons]))
    assert len(gap_indices(line)) == 1
    outcome = plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=line,
        router=AlongTheRoad(),
        max_rounds=0,
    )
    assert outcome.plan is not None and outcome.plan.verify is not None
    assert outcome.plan.verify.results[0].status == "passed"
    assert abs(outcome.plan.route.length_m - line.length_m) < 1.0


def test_the_spot_check_sees_the_worst_segments_of_the_finished_line(
    tmp_path: Path, improving: None
) -> None:
    from longrun.agent.loop import CallSites
    from longrun.core.models.plan import Observation

    seen: list[str] = []

    def look(route: Any, segments: Any, results: Any, ctx: Any) -> list[Observation]:
        seen.extend(s.id for s in segments)
        return [
            Observation(
                segment_id=segments[0].id,
                question="Is there a sidewalk?",
                answer="yes",
                confidence=0.4,
                provider="stub",
                reason="flagged",
            )
        ]

    plan = plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        sites=CallSites(spot_check=look),
    ).plan

    # Every flagged one, worst first: the looker knows which are worth a tile, and holds the cap.
    assert plan is not None
    assert len(seen) == len(set(seen)) == len({f.segment_id for f in plan.residual_flags})
    assert plan.observations[0].answer == "yes"
    assert not any("step 8 skipped" in note for note in plan.manifest.degradation)


def test_one_detour_cut_from_two_pins_is_one_choice() -> None:
    """A live 15 km loop was offered the same detour twice, its points a few metres apart."""
    from longrun.agent.loop import _same_line

    line = _route()
    shifted = line.model_copy(
        update={
            "points": [
                line.points[0],
                *(
                    p.model_copy(
                        update={
                            "lat": (p.lat + q.lat) / 2,
                            "lon": (p.lon + q.lon) / 2,
                            "cum_dist_m": (p.cum_dist_m + q.cum_dist_m) / 2,
                        }
                    )
                    for p, q in zip(line.points[:-1], line.points[1:], strict=True)
                ),
                line.points[-1],
            ]
        }
    )
    assert _same_line(line, shifted)

    middle = len(line.points) // 2
    bent = [
        p.model_copy(update={"lat": p.lat + 0.0005}) if abs(i - middle) < 4 else p
        for i, p in enumerate(line.points)
    ]
    assert not _same_line(line, line.model_copy(update={"points": bent}))


def test_what_the_cache_now_holds_is_not_counted_against_the_next_round() -> None:
    from longrun.agent.loop import _repeat_cost_s
    from longrun.core.models.plan import Manifest, ToolCall

    manifest = Manifest()
    manifest.record(ToolCall(tool="nws.points", elapsed_s=20.0))
    manifest.record(ToolCall(tool="microclimate", elapsed_s=21.0))
    manifest.record(ToolCall(tool="graphhopper.map_match", elapsed_s=3.0))
    manifest.record(ToolCall(tool="nws.gridpoints", elapsed_s=9.0, cached=True))
    assert _repeat_cost_s(40.0, manifest) == 20.0
    assert _repeat_cost_s(40.0, manifest, held_s=5.0) == 15.0
    assert _repeat_cost_s(40.0, manifest, held_s=19.0) == 10.0  # never nothing


def test_a_round_is_priced_by_what_a_candidate_took_and_not_by_the_first_pass() -> None:
    """88 km in Kansas City: 60 s for the first pass, 24 for a detour, and the loop stopped
    after one round with 63 s of its 180 left (ADR 0090)."""
    from longrun.agent.loop import _Search

    search = _Search(pass_s=60.0, first_length_m=88_000.0)
    search.saw_pass(24.0)
    assert search.pass_s == 24.0
    # From there on it is the slowest: a machine that got busier stays busy.
    search.saw_pass(31.0)
    search.saw_pass(20.0)
    assert search.pass_s == 31.0


def test_the_write_up_is_kept_out_of_what_a_round_may_spend() -> None:
    from longrun.agent.loop import WRITE_UP_S, _Search
    from longrun.core.models.context import Budget

    search = _Search(pass_s=10.0, first_length_m=20_000.0)
    budget = Budget(latency_budget_s=WRITE_UP_S + 20.0)
    assert search.passes_left(budget) == 1
    budget.latency_budget_s = WRITE_UP_S + 5.0
    assert search.passes_left(budget) == 0


def test_the_first_round_is_tried_when_its_estimate_just_fits() -> None:
    """82 km in the Bay Area: 46 s by the first pass, 32 in fact, and no round in the 55 s left.

    What it says of a round is high before one was timed, and close after, so only then is a
    third kept to spare.
    """
    from longrun.agent.loop import WRITE_UP_S, _Search
    from longrun.core.models.context import Budget

    search = _Search(pass_s=46.0, first_length_m=82_000.0)
    budget = Budget(latency_budget_s=WRITE_UP_S + 55.0)
    assert search.time_for(budget, 1)
    search.saw_pass(46.0)
    assert not search.time_for(budget, 1)


def test_a_detour_the_clock_cut_short_is_set_aside_and_not_said_of_the_kept_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sheet of a 24 km plan said "stopped scoring after 0 of 21" about a detour it had
    thrown away, under a line every scorer had finished (ADR 0090)."""
    from types import SimpleNamespace

    from longrun.agent import loop
    from longrun.core.models.context import Budget
    from longrun.core.models.plan import Manifest

    # A scorer that ran and found nothing, and the same one not run.
    measured = SimpleNamespace(
        name="closures",
        measurements=[],
        flags=[],
        coverage=[SimpleNamespace(checked=True)],
        kept=False,
    )
    empty = SimpleNamespace(
        name="closures",
        kept=False,
        measurements=[],
        flags=[],
        coverage=[SimpleNamespace(checked=False)],
    )
    line = SimpleNamespace(points=[])
    standing = SimpleNamespace(
        results=[measured], etas=[datetime(2026, 9, 12, 7)], route=line, segments=[]
    )
    budget = Budget(latency_budget_s=loop.WRITE_UP_S - 1.0)
    manifest = Manifest(degradation=["kept from before"])
    seen: list[float] = []

    def score_once(*args: Any, **kwargs: Any) -> Any:
        seen.append(budget.time_left_s)
        kwargs["manifest"].degradation.append("stopped scoring after 0 of 21")
        return SimpleNamespace(results=[empty], segments=[], route=line)

    monkeypatch.setattr(loop, "_heights", lambda route, ctx: None)
    monkeypatch.setattr(loop, "score_once", score_once)
    monkeypatch.setattr(loop, "_with_locks", lambda request, pad: request)
    got = loop._score_in_time(
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(route=None),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(budget=budget),  # type: ignore[arg-type]
        start_at=datetime(2026, 9, 12, 7),
        router=None,
        manifest=manifest,
        standing=standing,  # type: ignore[arg-type]
        original=None,
    )

    assert got is None and seen == [0.0]
    assert manifest.degradation == ["kept from before"]
    assert budget.degradation == [
        "the last detour tried was set aside: the plan ran out before it was scored"
    ]
    # The plan's own clock is whole again for the write-up.
    assert budget.reserve_s == 0.0 and budget.time_left_s > 0.0


# --- review #10 -------------------------------------------------------------------


def test_a_detour_that_goes_back_first_is_joined_where_it_leaves_the_line(
    tmp_path: Path, improving: None
) -> None:
    """The street behind the pin was run twice: out along the line and back along the detour."""

    class GoesBack(StubRouter):
        def alternatives(
            self, gpx: Route, around: Any = None, k: int = 3, **kw: Any
        ) -> list[Route]:
            (path,) = super().alternatives(gpx, around, k, **kw)
            first, *rest = path.points
            back = [(STREET, first.lon - i * 0.001139 / 4, None) for i in range(9)]
            north = (STREET + self.block, back[-1][1], None)
            points = [*back, north, *((p.lat, p.lon, None) for p in rest)]
            return [Route(id=path.id, points=normalize(points))]

    outcome = plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=GoesBack(),
        max_rounds=1,
    )
    line = outcome.scratchpad.route
    assert outcome.scratchpad.round == 1 and line is not None
    # A due-east street and its detours never go west.
    assert all(b.lon >= a.lon - 1e-9 for a, b in zip(line.points, line.points[1:], strict=False))
    (lock,) = outcome.scratchpad.locked
    moved = [p.cum_dist_m for p in line.points if p.lat > STREET + 1e-6]
    assert lock.start_m <= moved[0] and moved[-1] <= lock.end_m


def test_a_detour_that_runs_up_a_dead_end_half_way_is_taken_without_it(
    tmp_path: Path, improving: None
) -> None:
    """GraphHopper's alternatives go by way of some junction, wherever it is: an 80 km line ran
    1.2 km up a service road and back (ADR 0090)."""

    class Wanders(StubRouter):
        def alternatives(
            self, gpx: Route, around: Any = None, k: int = 3, **kw: Any
        ) -> list[Route]:
            (path,) = super().alternatives(gpx, around, k, **kw)
            at = len(path.points) // 2
            tip = path.points[at]
            up = [(tip.lat + i * 0.0003, tip.lon, None) for i in range(1, 12)]
            line = [(p.lat, p.lon, None) for p in path.points]
            points = [*line[: at + 1], *up, *up[-2::-1], *line[at:]]
            return [Route(id=path.id, points=normalize(points))]

    outcome = plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=Wanders(),
        max_rounds=1,
    )
    line = outcome.scratchpad.route
    assert outcome.scratchpad.round == 1 and line is not None
    assert max(p.lat for p in line.points) <= STREET + StubRouter().block + 1e-6


def test_a_router_nobody_may_ask_again_ends_the_rounds_and_not_the_plan(
    tmp_path: Path, improving: None
) -> None:
    from longrun.core.models.context import BudgetExceeded

    class Capped(StubRouter):
        def alternatives(
            self, gpx: Route, around: Any = None, k: int = 3, **kw: Any
        ) -> list[Route]:
            if self.asked >= 2:
                raise BudgetExceeded("external API budget exhausted (26 calls)")
            return super().alternatives(gpx, around, k, **kw)

    router = Capped()
    outcome = plan_route(_request(), _ctx(tmp_path), start_at=START, route=_route(), router=router)
    assert outcome.plan is not None and outcome.scratchpad.round >= 1
    said = outcome.plan.manifest.degradation
    assert any("external API budget exhausted (26 calls)" in line for line in said)
    # Not "the router had nothing for this stretch": nobody asked it.
    assert "no_alternative" not in [a.outcome for a in outcome.scratchpad.attempts]


def test_no_more_ways_are_scored_once_the_outside_calls_have_run_out(tmp_path: Path) -> None:
    """The router on this machine has calls left when the weather's are gone, and used to be what
    was refused and ended the rounds. Each way after that was scored for nothing (ADR 0154)."""

    def fake(route: Route, request: Any, ctx: Any, **kw: Any) -> ScoredRoute:
        scored = _scored(route, [])
        flags = [_flag(s.id) for s in scored.segments if _on_the_street(route, s)]
        if len(flags) == len(scored.segments):
            return _scored(route, flags)  # The line as it came.
        scored_for_nothing.append(route)
        ctx.budget.api_calls_used = ctx.budget.api_calls_max
        return ScoredRoute(route, scored.segments, [], [START] * len(route.points))

    scored_for_nothing: list[Route] = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(loop, "score_once", fake)
        plan = plan_route(
            _request(), _ctx(tmp_path), start_at=START, route=_route(), router=StubRouter()
        ).plan
    assert plan is not None and len(scored_for_nothing) == 1
    # There was a way, so not "the router had no other".
    assert [each.outcome for each in plan.attempts] == ["not_scored"]
    said = "kept the line; there was a way round, and the plan ran out before it was scored"
    assert said in render_markdown(plan)
    assert any(
        line.startswith("stopped improving") and "external API budget exhausted (200 calls)" in line
        for line in plan.manifest.degradation
    )


def test_ways_that_all_fail_a_check_are_not_said_to_be_missing(tmp_path: Path) -> None:
    from dataclasses import replace

    from longrun.core.models.verification import CheckResult, VerifyReport

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        line = _scored(route, [])
        on = [_on_the_street(route, segment) for segment in line.segments]
        check = CheckResult(
            number=3, name="no_gaps", status="passed" if all(on) else "failed", segment_ids=[]
        )
        made = _scored(route, [_flag("s00002")] if all(on) else [])
        return replace(made, verify=VerifyReport(results=[check]))

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(loop, "score_once", fake)
        plan = plan_route(
            _request(), _ctx(tmp_path), start_at=START, route=_route(), router=StubRouter()
        ).plan
    assert plan is not None and [a.outcome for a in plan.attempts] == ["fails_check"]
    assert "each way round that was looked at fails a check that this line passes" in (
        render_markdown(plan)
    )


def test_a_better_hour_the_scoring_did_not_finish_at_is_not_taken(tmp_path: Path) -> None:
    """The line was scored at 05:00 and the plan ran out at 07:00: what is kept is the line
    somebody checked, and the sheet says why it is not the better hour (review #14)."""
    from datetime import time

    from longrun.core.models.measurement import SegmentMeasurement
    from longrun.core.models.request import TimeWindow

    def fake(route: Route, request: Any, ctx: Any, *, start_at: datetime, **kw: Any) -> ScoredRoute:
        scored = _scored(route, [_flag("s00002")])
        if start_at.hour == 7:
            ctx.budget.api_calls_used = ctx.budget.api_calls_max
            return ScoredRoute(route, scored.segments, [], [start_at] * len(route.points))
        sweep = ScorerResult(
            name="start_time_optimizer",
            measurements=[
                SegmentMeasurement(
                    segment_id=f"start@{at}",
                    values={"start": at, "dark_minutes": dark, "peak_wbgt_c": 20.0},
                )
                for at, dark in (("05:00", 90.0), ("07:00", 0.0))
            ],
        )
        etas = [start_at] * len(route.points)
        return ScoredRoute(route, scored.segments, [*scored.results, sweep], etas)

    request = PlanRequest(
        mode="repair",
        date=START.date(),
        start_window=TimeWindow(earliest=time(5), latest=time(10)),
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(loop, "score_once", fake)
        plan = plan_route(
            request, _ctx(tmp_path), start_at=datetime(2026, 3, 15, 5), route=_route()
        ).plan

    assert plan is not None and plan.etas[0].hour == 5 and plan.start_choice is None
    assert [r.name for r in plan.results] == ["segment_hostility", "start_time_optimizer"]
    assert any("A start at 07:00 scores better" in line for line in plan.warnings)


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


def test_a_detour_may_run_back_over_the_loops_own_lock_and_not_the_runners() -> None:
    """The next detour ended by running straight back along the last one, 1.2 km each way in an
    80 km line, and the lock the last round had left kept both (ADR 0090)."""
    from longrun.core.models.request import LockedRange
    from longrun.core.plan.scratchpad import Scratchpad

    def reach(source: Any) -> tuple[float, float, float]:
        lock = LockedRange(start_m=12_000.0, end_m=14_000.0, source=source)
        pad = Scratchpad(plan_id="p", request=_request(), route=_route())
        pad.locked = [lock]
        pins = loop._pins(pad, loop._Span(10_000.0, 11_900.0))
        assert pins is not None and pad.route is not None
        return pad.route.points[pins[1]].cum_dist_m, pins[2], pins[3]

    assert reach("user") == (12_000.0, 0.0, 12_000.0)
    # The pin still stops at it: only what a detour retraces is given up.
    assert reach("loop") == (12_000.0, 0.0, 25_000.0)


def test_a_lock_a_detour_ran_back_over_ends_with_the_new_line() -> None:
    from longrun.core.models.request import LockedRange
    from longrun.core.plan.scratchpad import Scratchpad

    pad = Scratchpad(plan_id="p", request=_request(), route=_route())
    pad.locked = [
        LockedRange(start_m=12_000.0, end_m=14_000.0, source="loop"),
        LockedRange(start_m=20_000.0, end_m=21_000.0),
    ]
    taken = loop._Proposal(_route(), 10_000.0, 13_000.0, before_m=25_500.0)
    loop._settle(pad, loop._Search(pass_s=1.0, first_length_m=25_500.0), taken, "why")
    assert [(k.start_m, k.end_m) for k in pad.locked] == [
        (10_000.0, 13_500.0),
        (19_500.0, 20_500.0),
        (10_000.0, 12_500.0),
    ]


# --- the length of a run (ADR 0097) -----------------------------------------------


class _TwoWays(StubRouter):
    """A way round a closed stretch that is `far` longer, and one `near` longer where the
    stretch is only dear. `None` is no such way."""

    def __init__(self, *, far: float | None, near: float | None) -> None:
        super().__init__()
        self.ways = {"closed": far, "dear": near}
        self.areas: list[dict[str, Any]] = []

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kw: Any) -> list[Route]:
        self.asked += 1
        area = (kw["avoid_polygons"] or [{"properties": {}}])[-1]
        self.areas.append(area)
        extra = self.ways["dear" if area["properties"].get("multiply_by") else "closed"]
        if extra is None:
            return []
        # Out from the first point and back in at the last: `extra` is what it adds.
        up = extra / 2 / 111_195
        ends = [(p.lat, p.lon, None) for p in (gpx.points[0], gpx.points[-1])]
        between = [(p.lat + up, p.lon, None) for p in gpx.points]
        return [Route(id=f"alt-{self.asked}", points=normalize([ends[0], *between, ends[1]]))]


#: What each stand-in scorer has read of every segment.
_READ = {"lts": 1, "unsignalized": 0, "prohibited": False}


def _hard_ground(
    monkeypatch: pytest.MonkeyPatch, start_m: float, end_m: float, scorer: str = "segment_hostility"
) -> None:
    """The street is hard-flagged from `start_m` to `end_m`, and nowhere else."""
    lon = [_route().points[int(m / 100)].lon for m in (start_m, end_m)]

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        flags = [
            Flag(
                scorer=scorer,
                segment_id=s.id,
                kind=FlagKind.HARD,
                tier=Tier.SAFETY,
                severity=1.0,
                reason_code="lts_4",
            )
            for s in segment_route(route, max_len_m=1000.0)
            if _on_the_street(route, s)
            and lon[0] - 1e-9 <= route.points[s.start_idx].lon
            and route.points[s.end_idx].lon <= lon[1] + 1e-9
        ]
        made = _scored(route, flags)
        read = [SegmentMeasurement(segment_id=s.id, values=_READ) for s in made.segments]
        return replace(made, results=[ScorerResult(name=scorer, flags=flags, measurements=read)])

    monkeypatch.setattr(loop, "score_once", fake)


def _hard_ground_on_the_street(
    monkeypatch: pytest.MonkeyPatch, start_m: float, end_m: float
) -> None:
    """The same, on whichever pass runs the street."""
    lon = [_route().points[int(m / 100)].lon for m in (start_m, end_m)]

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        flags = []
        for s in made.segments:
            ends = sorted((route.points[s.start_idx].lon, route.points[s.end_idx].lon))
            if _on_the_street(route, s) and lon[0] - 1e-9 <= ends[0] and ends[1] <= lon[1] + 1e-9:
                flags.append(
                    _flag(s.id, 1.0).model_copy(update={"kind": FlagKind.HARD, "tier": Tier.SAFETY})
                )
        read = [SegmentMeasurement(segment_id=s.id, values=_READ) for s in made.segments]
        result = ScorerResult(name="segment_hostility", flags=flags, measurements=read)
        return replace(made, results=[result])

    monkeypatch.setattr(loop, "score_once", fake)


def _repaired(tmp_path: Path, router: Any, **asked: Any) -> LoopOutcome:
    request = _request().model_copy(update=asked)
    return plan_route(request, _ctx(tmp_path), start_at=START, route=_route(), router=router)


def test_a_repair_does_not_double_a_run_for_a_little_less_bad_road(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """9.9 km on Highway 19 at Eminence came back as 21.0 km, with 3.8 km of the highway left,
    and nothing on the sheet said that the run had doubled."""
    _hard_ground(monkeypatch, 10_000, 12_000)
    outcome = _repaired(tmp_path, _TwoWays(far=26_000, near=None))

    plan = outcome.plan
    assert plan is not None and outcome.scratchpad.round == 0
    assert plan.route.length_m == _route().length_m
    assert {a.outcome for a in plan.attempts} == {"too_long"}
    assert plan.attempts[0].options[0].length_delta_m > 25_000, "the way is there to be chosen"
    [said] = [w for w in plan.warnings if w.startswith(TOO_LONG_SAID)]
    assert "adds 26." in said and "still on this line" in said
    assert "adds more than it is worth" in render_markdown(plan)


def test_the_runners_own_tolerance_lets_the_long_way_be_taken_and_the_sheet_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hard_ground(monkeypatch, 10_000, 12_000)
    outcome = _repaired(tmp_path, _TwoWays(far=26_000, near=None), distance_tolerance_pct=150.0)
    assert outcome.plan is not None and outcome.scratchpad.round == 1
    assert not [w for w in outcome.plan.warnings if w.startswith(TOO_LONG_SAID)]


def test_a_dangerous_road_is_left_for_as_many_metres_as_it_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past the tolerance (2.5 km of 25), 2.9 km more for 3 km less is taken, and said."""
    _hard_ground(monkeypatch, 10_000, 13_000)
    outcome = _repaired(tmp_path, _TwoWays(far=2_900, near=None))

    assert outcome.plan is not None and outcome.scratchpad.round == 1
    [said] = [w for w in outcome.plan.warnings if w.startswith(LONGER_SAID)]
    assert "27.9 km, from a first line of 25.0 km (+12%)" in said and "3.0 km less" in said


def test_a_road_with_no_short_way_round_it_closed_is_asked_about_dear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The quiet road beside a highway is reached along a little of the highway."""
    _hard_ground(monkeypatch, 10_000, 12_000)
    for far in (26_000, None):
        router = _TwoWays(far=far, near=600)
        outcome = _repaired(tmp_path, router)

        assert outcome.plan is not None and outcome.scratchpad.round == 1
        assert 500 < outcome.plan.route.length_m - _route().length_m < 700
        assert router.areas[-1]["properties"] == {"multiply_by": loop.DEAR}
        assert not [w for w in outcome.plan.warnings if w.startswith((LONGER_SAID, TOO_LONG_SAID))]


def test_a_short_way_round_is_not_asked_about_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hard_ground(monkeypatch, 10_000, 12_000)
    router = _TwoWays(far=600, near=600)
    _repaired(tmp_path, router)
    assert not [area for area in router.areas if area["properties"]]


def test_a_closed_road_is_gone_round_however_far_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody can run through a closure, so there is no weighing its length."""
    _hard_ground(monkeypatch, 10_000, 12_000, scorer="closures")
    router = _TwoWays(far=26_000, near=600)
    outcome = _repaired(tmp_path, router)

    assert outcome.plan is not None and outcome.scratchpad.round == 1
    assert not [area for area in router.areas if area["properties"]], "dear is still through it"
    assert [w for w in outcome.plan.warnings if w.startswith(LONGER_SAID)]


def test_a_target_distance_still_holds_a_repair_to_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hard_ground(monkeypatch, 10_000, 13_000)
    outcome = _repaired(tmp_path, _TwoWays(far=2_900, near=None), target_distance_km=25.0)
    assert outcome.scratchpad.round == 0


def _checked(
    monkeypatch: pytest.MonkeyPatch,
    number: int,
    start_m: float,
    end_m: float,
    scorer: str | None = "crossings",
) -> None:
    """Check `number` fails where the line still runs along the street between the two, and
    `scorer` has a hard flag there."""
    from longrun.core.models.verification import CheckResult, VerifyReport

    if scorer is not None:
        _hard_ground(monkeypatch, start_m, end_m, scorer=scorer)
    flagged = loop.score_once if scorer is not None else None
    lon = [_route().points[int(m / 100)].lon for m in (start_m, end_m)]

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, []) if flagged is None else flagged(route, *args, **kwargs)
        broken = [
            s.id
            for s in made.segments
            if _on_the_street(route, s)
            and lon[0] - 1e-9 <= route.points[s.start_idx].lon
            and route.points[s.end_idx].lon <= lon[1] + 1e-9
        ]
        check = CheckResult(
            number=number,
            name=f"check_{number}",
            status="failed" if broken else "passed",
            segment_ids=broken,
        )
        return replace(made, verify=VerifyReport(results=[check]))

    monkeypatch.setattr(loop, "score_once", fake)


def _verified(tmp_path: Path, router: Any, **asked: Any) -> LoopOutcome:
    """The verification rounds alone."""
    return plan_route(
        _request().model_copy(update=asked),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=router,
        max_rounds=0,
    )


def test_a_failed_crossing_check_does_not_double_a_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """9.5 km in the Ozarks came back as 16.5 km from `check 8 failed here`, after the rounds
    had refused the same way for its length."""
    _checked(monkeypatch, 8, 10_000, 11_000)
    for run, rounds in ((_verified, "verification"), (_repaired, "both")):
        outcome = run(tmp_path, _TwoWays(far=26_000, near=None))
        plan = outcome.plan
        assert plan is not None and plan.verify is not None
        assert outcome.scratchpad.round == 0, rounds
        assert plan.verify.results[0].status == "failed"
        [attempt] = plan.attempts
        assert (attempt.outcome, attempt.scorer) == ("too_long", "crossings")
        [said] = [w for w in plan.warnings if w.startswith(TOO_LONG_SAID)]
        assert "adds 26." in said


def test_a_crossing_worth_its_way_round_is_still_mended_by_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _checked(monkeypatch, 8, 10_000, 11_000)
    outcome = _verified(tmp_path, _TwoWays(far=900, near=None), distance_tolerance_pct=0.0)
    assert outcome.plan is not None and outcome.plan.verify is not None
    assert outcome.scratchpad.round == 1
    assert outcome.plan.verify.results[0].status == "passed"
    [attempt] = outcome.plan.attempts
    assert attempt.outcome == "rerouted" and attempt.options[0].label == "original"


@pytest.mark.parametrize(
    ("number", "scorer"), [(3, None), (2, "segment_hostility"), (8, "closures")]
)
def test_a_line_that_cannot_be_followed_is_mended_at_any_length(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, number: int, scorer: str | None
) -> None:
    _checked(monkeypatch, number, 10_000, 11_000, scorer)
    outcome = _verified(tmp_path, _TwoWays(far=26_000, near=None))
    assert outcome.plan is not None and outcome.scratchpad.round == 1
    [attempt] = outcome.plan.attempts
    assert attempt.outcome == "rerouted" and attempt.reason_code
    assert [w for w in outcome.plan.warnings if w.startswith(LONGER_SAID)]


def _crossings_at(monkeypatch: pytest.MonkeyPatch, *at_m: float) -> None:
    """Crossings of 20 m, each flagged, on the street."""

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        flags = []
        for at in at_m:
            here = _route().points[0].lon + at / 100 * 0.001139
            for a, b in pairwise(route.points):
                if a.lat == b.lat == STREET and a.lon <= here < b.lon:
                    cum = a.cum_dist_m + (here - a.lon) / (b.lon - a.lon) * (
                        b.cum_dist_m - a.cum_dist_m
                    )
                    segment = next(s for s in made.segments if s.cum_end_m > cum)
                    flags.append(
                        Flag(
                            scorer="crossings",
                            segment_id=segment.id,
                            kind=FlagKind.HARD,
                            tier=Tier.SAFETY,
                            severity=1.0,
                            reason_code="unsignalized_primary_crossing",
                            ground_m=((cum - 10, cum + 10),),
                        )
                    )
        read = [SegmentMeasurement(segment_id=s.id, values=_READ) for s in made.segments]
        crossings = ScorerResult(name="crossings", flags=flags, measurements=read)
        return replace(made, results=[crossings])

    monkeypatch.setattr(loop, "score_once", fake)


@pytest.mark.parametrize(
    ("at_m", "adds_m", "taken"),
    [
        ((10_510,), 150, True),  # one crossing, 20 m of it, is worth 200
        ((10_510,), 250, False),
        ((10_510, 10_540), 250, False),  # both halves of one road
        ((10_510, 10_810), 350, True),  # two places
        ((10_510, 10_810), 450, False),
    ],
)
def test_a_dangerous_place_is_worth_two_hundred_metres_of_way_round(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    at_m: tuple[float, ...],
    adds_m: float,
    taken: bool,
) -> None:
    """Ways of 136 and 289 m past three places in San Jose were called too much longer."""
    _crossings_at(monkeypatch, *at_m)
    router = _TwoWays(far=adds_m, near=None)
    outcome = _repaired(tmp_path, router, distance_tolerance_pct=0.0)
    assert outcome.plan is not None
    assert outcome.scratchpad.round == int(taken)
    said = [w for w in outcome.plan.warnings if w.startswith(TOO_LONG_SAID)]
    assert len(said) == int(not taken)


class _HalfOrAll(StubRouter):
    """Two ways: `all_m` longer past every flagged metre, `half_m` longer past the first half."""

    def __init__(self, *, half_m: float, all_m: float) -> None:
        super().__init__()
        self.half_m, self.all_m = half_m, all_m

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kw: Any) -> list[Route]:
        self.asked += 1
        points, out = gpx.points, []
        for number, (extra, upto) in enumerate(
            ((self.half_m, len(points) // 2), (self.all_m, len(points)))
        ):
            up = extra / 2 / 111_195
            ends = [(p.lat, p.lon, None) for p in points]
            line = [ends[0], *((lat + up, lon, None) for lat, lon, _ in ends[:upto])]
            line += [*ends[upto:], *([ends[-1]] if upto == len(points) else [])]
            out.append(Route(id=f"alt-{self.asked}-{number}", points=normalize(line)))
        return out


def test_what_half_a_way_round_leaves_is_said_when_the_whole_one_was_too_long(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The half was taken and the attempt read as mended, with the rest still flagged."""
    _hard_ground(monkeypatch, 10_000, 13_000)
    outcome = plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=_HalfOrAll(half_m=300, all_m=25_700),
        max_rounds=1,
    )
    plan = outcome.plan
    assert plan is not None and outcome.scratchpad.round == 1
    assert plan.attempts[0].outcome == "rerouted"
    assert any(option.aside == "length" for option in plan.attempts[0].options)
    left = hard_ground(plan.results, plan.segments)
    assert left, "the stand-in leaves some of it"
    [said] = [w for w in plan.warnings if w.startswith(TOO_LONG_SAID)]
    assert "still on this line" in said


def test_a_road_left_for_its_length_is_said_after_an_edit_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`edit choose` at km 2 took the sentence about km 6 off, and left both flags."""
    from longrun.core.plan import refresh
    from longrun.core.plan.edits import splice

    _hard_ground(monkeypatch, 10_000, 12_000)
    monkeypatch.setattr(refresh, "score_once", loop.score_once)
    plan = _repaired(tmp_path, _TwoWays(far=26_000, near=None)).plan
    assert plan is not None

    def said_after(start_m: float, end_m: float) -> list[str]:
        assert plan is not None
        old = [p for p in plan.route.points if start_m <= p.cum_dist_m <= end_m]
        beside = [(p.lat + 0.002, p.lon, None) for p in old]
        other = splice(plan.route, start_m, end_m, Route(id="x", points=normalize(beside)))
        made = refresh.rescore_plan(plan, _ctx(tmp_path), start_at=START, route=other).plan
        return [w for w in made.warnings if w.startswith(TOO_LONG_SAID)]

    [before] = [w for w in plan.warnings if w.startswith(TOO_LONG_SAID)]
    [after] = said_after(2_000, 3_000)
    assert "km 10.0 to 12.0" in before and "km 10.9 to 11.8" in after
    assert said_after(9_500, 12_500) == [], "and not once the road is off the line"


def test_a_way_dropped_for_the_target_distance_is_a_way_there_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record said that the router had no other, of ways 8 and 38 m over the limit."""
    _hard_ground(monkeypatch, 10_000, 13_000)
    outcome = _repaired(tmp_path, _TwoWays(far=2_900, near=None), target_distance_km=25.0)
    plan = outcome.plan
    assert plan is not None and outcome.scratchpad.round == 0
    assert plan.attempts and {a.outcome for a in plan.attempts} == {"off_target"}
    for option in plan.attempts[0].options:
        assert option.aside == "target" and option.score_deltas == []
        assert 2_800 < option.length_delta_m < 3_000
    [said] = [w for w in plan.warnings if w.startswith(OFF_TARGET_SAID)]
    assert "adds 2.9 km" in said
    sheet = render_markdown(plan)
    assert "off the distance asked for" in sheet and "the router had no other" not in sheet
    assert "not scored" in sheet


def _there_and_back() -> Route:
    out = [(p.lat, p.lon, None) for p in _route(n=126).points]
    return Route(id="r", points=normalize([*out, *out[-2::-1]]))


@pytest.mark.parametrize("asked", [{"distance_tolerance_pct": 0.0}, {"target_distance_km": 25.0}])
def test_a_road_run_twice_and_left_for_its_length_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: dict[str, float]
) -> None:
    """The other pass of an out-and-back hid it: a refused way still ran that ground, so it was
    read as going round nothing, and the highway at Eminence was left without a word."""
    _hard_ground_on_the_street(monkeypatch, 4_900, 7_100)
    outcome = plan_route(
        _request().model_copy(update=asked),
        _ctx(tmp_path),
        start_at=START,
        route=_there_and_back(),
        router=_TwoWays(far=9_000, near=None),
    )
    plan = outcome.plan
    assert plan is not None and outcome.scratchpad.round == 0
    said = [w for w in plan.warnings if w.startswith((TOO_LONG_SAID, OFF_TARGET_SAID))]
    assert said and "still on this line" in said[0]
    assert "km 18.0 to 19.8 it adds 9.0 km" in said[0]
    assert "The run is on it again at km 5.4 to 6.3." in said[0]


def test_a_road_nobody_may_run_on_is_left_before_one_that_is_only_dangerous(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every hard flag is as severe, so the later in the run went first, and the rounds ran out
    on slivers of a wide road with 3.4 km of motorway still in the plan."""

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        by = {"legality": [2], "segment_hostility": [8, 14, 20]}
        results = []
        for name, at in by.items():
            flags = [
                _flag(s.id, 1.0).model_copy(
                    update={"scorer": name, "kind": FlagKind.HARD, "tier": Tier.SAFETY}
                )
                for s in made.segments
                if _on_the_street(route, s)
                and any(i * 1000.0 <= s.cum_start_m + s.length_m / 2 < (i + 1) * 1000.0 for i in at)
            ]
            read = [SegmentMeasurement(segment_id=s.id, values=_READ) for s in made.segments]
            results.append(ScorerResult(name=name, flags=flags, measurements=read))
        return replace(made, results=results)

    monkeypatch.setattr(loop, "score_once", fake)
    outcome = _run_rounds(tmp_path, 1)
    assert outcome.plan is not None
    assert outcome.plan.attempts[0].scorer == "legality"


@pytest.mark.parametrize("rounds", [0, 5], ids=["verification", "rounds"])
def test_a_motorway_is_left_whole_and_without_closing_the_streets_beside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rounds: int
) -> None:
    """Closing it left no way in Phoenix, a cut at 3 km asked for one from the middle of it, and
    then the way was refused for the one road it crossed."""
    from longrun.core.models.verification import CheckResult, VerifyReport

    class NoWayWithItClosed(StubRouter):
        def alternatives(self, gpx: Route, *args: Any, **kw: Any) -> list[Route]:
            ends = [gpx.points[0].lon, gpx.points[-1].lon]
            on_it = [lon for lon in ends if low + 1e-9 < lon < high - 1e-9]
            if kw["avoid_polygons"] or on_it:
                return []
            return super().alternatives(gpx, *args, **kw)

    low, high = (_route().points[i].lon for i in (59, 131))

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        shut = [
            s.id
            for s in made.segments
            if _on_the_street(route, s)
            and low <= route.points[s.start_idx].lon
            and route.points[s.end_idx].lon <= high
            # A short piece in the middle that the map has as something else.
            and not 9_000 < s.cum_start_m < 9_100
        ]
        flags = [
            _flag(sid, 1.0).model_copy(
                update={"scorer": "legality", "kind": FlagKind.HARD, "tier": Tier.SAFETY}
            )
            for sid in shut
        ]
        read = [SegmentMeasurement(segment_id=s.id, values=_READ) for s in made.segments]
        check = CheckResult(
            number=5,
            name="no_illegal_ways",
            status="failed" if shut else "passed",
            segment_ids=shut,
        )
        # The way off it crosses a main road.
        crossing = CheckResult(
            number=8, name="no_dangerous_crossings", status="passed" if shut else "failed"
        )
        return replace(
            made,
            results=[ScorerResult(name="legality", flags=flags, measurements=read)],
            verify=VerifyReport(results=[check, crossing]),
        )

    monkeypatch.setattr(loop, "score_once", fake)
    outcome = plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=NoWayWithItClosed(),
        max_rounds=rounds,
    )
    assert outcome.plan is not None and outcome.plan.verify is not None
    assert outcome.scratchpad.round == 1
    assert outcome.plan.verify.results[0].status == "passed"


def test_a_way_off_a_motorway_without_a_dangerous_crossing_is_preferred(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.core.models.verification import CheckResult, VerifyReport

    class TwoWaysOff(StubRouter):
        def alternatives(self, gpx: Route, *args: Any, **kw: Any) -> list[Route]:
            [near] = super().alternatives(gpx)
            self.block, block = 0.002, self.block
            [far] = super().alternatives(gpx)
            self.block = block
            return [near, far]

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        shut = [made.segments[8].id] if _on_the_street(route, made.segments[8]) else []
        crosses = 0.0 < max(p.lat for p in route.points) - STREET < 0.001
        checks = [
            CheckResult(
                number=5,
                name="no_illegal_ways",
                status="failed" if shut else "passed",
                segment_ids=shut,
            ),
            CheckResult(
                number=8, name="no_dangerous_crossings", status="failed" if crosses else "passed"
            ),
        ]
        return replace(made, verify=VerifyReport(results=checks))

    monkeypatch.setattr(loop, "score_once", fake)
    outcome = _verified(tmp_path, TwoWaysOff())
    assert outcome.plan is not None and outcome.plan.verify is not None
    assert [c.status for c in outcome.plan.verify.results] == ["passed", "passed"]


def test_a_way_round_a_closure_into_a_place_nobody_covers_is_taken_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A road known to be closed is worse than one nobody publishes about (ADR 0090)."""
    from longrun.core.export.sheet_html import render_html
    from longrun.core.models.coverage import CoverageEntry
    from longrun.core.verify.runner import gpx_verify

    def read(place: str, **said: Any) -> CoverageEntry:
        return CoverageEntry(source="closures", kind="closures", jurisdiction=place, **said)

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        shut = _on_the_street(route, made.segments[8])
        flag = _flag(made.segments[8].id, 1.0).model_copy(
            update={
                "scorer": "closures",
                "kind": FlagKind.HARD,
                "tier": Tier.SAFETY,
                "reason_code": "closed_to_pedestrians",
            }
        )
        entries = [read("Springfield (tiger:place:1)", checked=True, answered=("wzdx.state",))]
        if not shut:
            why = "no adapter covers it"
            entries.append(read("Fairway (tiger:place:2)", checked=False, reason=why))
        closures = ScorerResult(
            name="closures",
            flags=[flag] if shut else [],
            measurements=[
                SegmentMeasurement(segment_id=s.id, values={"closures": 0}) for s in made.segments
            ],
            coverage=entries,
        )
        coverage = CoverageManifest(entries=entries)
        report = gpx_verify(route, _request(), segments=made.segments, results=[closures])
        return replace(made, results=[closures], coverage=coverage, verify=report)

    monkeypatch.setattr(loop, "score_once", fake)
    outcome = _run_rounds(tmp_path, 1)
    plan = outcome.plan
    assert plan is not None and plan.verify is not None
    assert outcome.scratchpad.round == 1
    assert not any(result.flags for result in plan.results)
    check = next(c for c in plan.verify.results if c.name == "no_active_closures")
    assert check.status == "skipped" and "Fairway" in (check.detail or "")
    for sheet in (render_markdown(plan), render_html(plan)):
        assert "Nobody checked road and path closures in Fairway" in sheet


def _run_rounds(tmp_path: Path, rounds: int) -> LoopOutcome:
    return plan_route(
        _request(),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=StubRouter(),
        max_rounds=rounds,
    )


def test_one_hazard_after_another_does_not_double_a_run() -> None:
    """Forty-one flagged stretches of 20 m, each worth 200 m, let 9.0 km become 16.9."""
    ground = [(at, at + 20.0) for at in range(1_000, 1_000 + 41 * 72, 72)]
    assert pays_m(ground, []) == 820.0
    assert pays_m([(0.0, 20.0), (300.0, 320.0)], []) == 400.0, "and two places are two"
    assert pays_m([(0.0, 20.0), (300.0, 320.0)], [(0.0, 150.0)]) == 90.0, "less what was added"


def test_a_crossing_is_not_mended_with_more_of_a_hostile_road(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In Phoenix the rounds left a way with one crossing less and five hostile stretches more,
    and the round after the failed check took it."""
    _checked(monkeypatch, 8, 10_000, 11_000)
    crossing_only = loop.score_once

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = crossing_only(route, *args, **kwargs)
        hostile = [hard(_flag(s.id, 1.0)) for s in made.segments if not _on_the_street(route, s)]
        read = [SegmentMeasurement(segment_id=s.id, values=_READ) for s in made.segments]
        other = ScorerResult(name="segment_hostility", flags=hostile, measurements=read)
        return replace(made, results=[*made.results, other])

    def hard(flag: Flag) -> Flag:
        return flag.model_copy(update={"kind": FlagKind.HARD, "tier": Tier.SAFETY})

    monkeypatch.setattr(loop, "score_once", fake)
    for run in (_verified, _repaired):
        outcome = run(tmp_path, _TwoWays(far=300, near=None))
        assert outcome.plan is not None and outcome.scratchpad.round == 0
        assert outcome.plan.verify is not None
        assert outcome.plan.verify.results[0].status == "failed"
        assert [a.outcome for a in outcome.plan.attempts] == ["kept"], "and tried once"


def test_a_way_that_leaves_the_gap_is_not_said_to_score_no_better(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One had seventeen hard flags fewer, and the line was still off the network elsewhere."""
    from longrun.core.models.verification import CheckResult, VerifyReport

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        gap = CheckResult(
            number=3, name="no_gaps", status="failed", segment_ids=[made.segments[8].id]
        )
        return replace(made, verify=VerifyReport(results=[gap]))

    monkeypatch.setattr(loop, "score_once", fake)
    plan = _verified(tmp_path, StubRouter()).plan
    assert plan is not None
    [attempt] = plan.attempts
    assert (attempt.outcome, attempt.scorer, attempt.reason_code) == (
        "kept",
        "gpx_verify",
        "no_gaps",
    )
    sheet = render_markdown(plan)
    assert "no alternative passed every check" in sheet and "scored better" not in sheet


# --- ground nobody may run on ------------------------------------------------


def _mid_lon(route: Route, segment: Any) -> float:
    return (route.points[segment.start_idx].lon + route.points[segment.end_idx].lon) / 2


def _shut_and_bad(
    monkeypatch: pytest.MonkeyPatch,
    *,
    shut: list[tuple[float, float]],
    bad: list[tuple[float, float]],
    timetable: str | None = None,
    until: float = float("inf"),
    segment_m: float = 100.0,
) -> None:
    """The street is prohibited in some parts and dangerous in others. The scorer `timetable`
    has read the street and nothing of a way round it that adds less than `until`."""

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=segment_m)
        lon0, step = _route().points[0].lon, 0.001139 / 100
        results = []
        for scorer, spans in (("legality", shut), ("segment_hostility", bad)):
            flags = [
                Flag(
                    scorer=scorer,
                    segment_id=s.id,
                    kind=FlagKind.HARD,
                    tier=Tier.SAFETY,
                    severity=1.0,
                    reason_code="motorway" if scorer == "legality" else "lts_4",
                )
                for s in segments
                if _on_the_street(route, s)
                and any(start < (_mid_lon(route, s) - lon0) / step < end for start, end in spans)
            ]
            read = [SegmentMeasurement(segment_id=s.id, values=_READ) for s in segments]
            results.append(ScorerResult(name=scorer, flags=flags, measurements=read))
        if timetable:
            more = route.length_m - _route().length_m
            values = {"exit_m": 100, "wbgt_c": 20.0}
            read = [SegmentMeasurement(segment_id=s.id, values=values) for s in segments]
            known = more < 1 or more > until
            results.append(ScorerResult(name=timetable, measurements=read if known else []))
        return ScoredRoute(
            route=route,
            segments=segments,
            results=results,
            etas=[START] * len(route.points),
            coverage=CoverageManifest(),
        )

    monkeypatch.setattr(loop, "score_once", fake)


class _OnlyFor(_TwoWays):
    """A way round where the stretch asked about is one of some, and none anywhere else."""

    def __init__(self, far: float, wanted: Any) -> None:
        super().__init__(far=far, near=None)
        self.wanted = wanted
        self.spans: list[tuple[float, float]] = []

    def alternatives(self, gpx: Route, *args: Any, **kw: Any) -> list[Route]:
        start = (gpx.points[0].lon - _route().points[0].lon) / 0.001139 * 100
        self.spans.append((start, start + gpx.length_m))
        return super().alternatives(gpx, *args, **kw) if self.wanted(*self.spans[-1]) else []


def _shut_left(outcome: LoopOutcome) -> int:
    assert outcome.plan is not None
    return sum(r.name == "legality" and len(r.flags) for r in outcome.plan.results)


def test_a_way_off_closed_ground_is_taken_whichever_flag_found_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1.7 km of a road closed to walkers was left in San Mateo "because of its length": the way
    off it was asked for under the same road's traffic."""
    _shut_and_bad(monkeypatch, shut=[(10_000, 11_000)], bad=[(9_000, 12_000)])
    router = _OnlyFor(26_000, lambda start, end: end - start > 2_500)
    outcome = _repaired(tmp_path, router)
    assert outcome.scratchpad.round == 1 and _shut_left(outcome) == 0
    assert outcome.plan is not None
    assert not [w for w in outcome.plan.warnings if w.startswith(TOO_LONG_SAID)]


@pytest.mark.parametrize("run", [_repaired, _verified])
def test_a_timetable_gap_keeps_nobody_on_closed_ground(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run: Any
) -> None:
    from longrun.core.models.verification import CheckResult, VerifyReport

    _shut_and_bad(monkeypatch, shut=[(10_000, 11_000)], bad=[], timetable="bailouts")
    unchecked = loop.score_once

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = unchecked(route, *args, **kwargs)
        ids = [f.segment_id for f in made.results[0].flags]
        five = CheckResult(
            number=5,
            name="no_illegal_ways",
            status="failed" if ids else "passed",
            segment_ids=ids,
        )
        return replace(made, verify=VerifyReport(results=[five]))

    monkeypatch.setattr(loop, "score_once", fake)
    outcome = run(tmp_path, _TwoWays(far=900, near=None))
    assert outcome.scratchpad.round == 1 and _shut_left(outcome) == 0
    assert outcome.plan is not None
    [note] = [n for n in outcome.plan.warnings if "less is known" in n]
    assert "bailouts had an answer for the line before and none for this one" in note


@pytest.mark.parametrize(
    ("scorer", "rounds", "said"),
    [
        ("bailouts", 1, "less is known of it: bailouts"),
        ("transit", 1, "less is known of it: transit"),
        ("heat_stress", 0, "could not be checked: heat_stress"),
    ],
)
def test_a_timetable_keeps_nobody_on_a_dangerous_road_and_a_forecast_may(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scorer: str, rounds: int, said: str
) -> None:
    """Kansas City's bus calendar began a week after the run, and 3 km of LTS 4 road was kept."""
    _shut_and_bad(monkeypatch, shut=[], bad=[(10_000, 11_000)], timetable=scorer)
    outcome = _repaired(tmp_path, _TwoWays(far=900, near=None))
    assert outcome.plan is not None and outcome.scratchpad.round == rounds
    # Of the line there is, the runner is told; of one that was not taken there is a note.
    plan = outcome.plan
    assert [n for n in (plan.warnings if rounds else plan.manifest.degradation) if said in n]


def test_a_way_with_every_answer_comes_before_one_that_less_is_known_of(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shut_and_bad(monkeypatch, shut=[], bad=[(10_000, 11_000)], timetable="bailouts", until=1_500)

    class Both(_TwoWays):
        def alternatives(self, gpx: Route, *args: Any, **kw: Any) -> list[Route]:
            out: list[Route] = []
            for extra in (900, 2_000) if gpx.length_m > 1_000 else ():
                self.ways["closed"] = extra
                out += super().alternatives(gpx, *args, **kw)
            return out

    outcome = _repaired(tmp_path, Both(far=0, near=None))
    assert outcome.plan is not None and outcome.scratchpad.round == 1
    assert outcome.plan.route.length_m - _route().length_m > 1_500
    assert not [n for n in outcome.plan.warnings if "less is known" in n]


@pytest.mark.parametrize("every_m", [200, 300, 500, 18_100])
def test_a_dangerous_road_between_private_pieces_is_still_tried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, every_m: int
) -> None:
    """The private pieces were joined into 18 km, and nothing inside that was asked about."""
    shut = [(at, at + 100.0) for at in range(2_000, 20_000, every_m)]
    bad = [(10_100.0, 10_200.0)]
    _shut_and_bad(monkeypatch, shut=[s for s in shut if s[0] != 10_100], bad=bad)
    router = _OnlyFor(200, lambda start, end: end - start < 1_500 and start < 10_150 < end)
    plan = _repaired(tmp_path, router).plan
    assert plan is not None
    assert not [f for r in plan.results for f in r.flags if f.scorer == "segment_hostility"]


def test_a_private_piece_in_every_block_is_not_one_road_to_leave() -> None:
    """1 km of closed ground in 10.5 km of line became a run of 10.3 km."""
    segments = segment_route(_route(), max_len_m=100.0)
    longest = 0.0
    for every in (2, 3):
        alike = frozenset(s.id for i, s in enumerate(segments) if i % every == 0)
        [run, *_] = loop._spans(segments, 100 // every * every, alike, shut=True)
        longest = max(longest, run.end_m - run.start_m)
    assert longest <= 1_000

    # A motorway with a ramp's end in it still is, however it begins.
    alike = frozenset(s.id for i, s in enumerate(segments) if i in {20, *range(22, 60)})
    for at in (20, 40, 59):
        run = loop._spans(segments, at, alike, shut=True)[0]
        assert (round(run.start_m), round(run.end_m)) == (2_000, 6_000)


def test_a_run_cut_short_is_said_as_one_made_longer_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """12.8 km in Portland, 7.7 of it motorway, came back as 6.8 without a word."""

    class Straight(StubRouter):
        def alternatives(self, gpx: Route, *args: Any, **kw: Any) -> list[Route]:
            a, b = gpx.points[0], gpx.points[-1]
            return [Route(id="cut", points=normalize([(a.lat, a.lon, None), (b.lat, b.lon, None)]))]

    out_and_back = _route().model_copy(
        update={
            "points": normalize(
                [
                    (STREET + (min(i, 160 - i) - 40) * 0.0009 * (40 < i < 120), p.lon, None)
                    for i, p in enumerate(_route().points)
                ]
            )
        }
    )

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        off = [s for s in made.segments if not _on_the_street(route, s)]
        flags = [
            _flag(s.id).model_copy(update={"kind": FlagKind.HARD, "scorer": "legality"})
            for s in off
        ]
        read = [SegmentMeasurement(segment_id=s.id, values=_READ) for s in made.segments]
        return replace(
            made, results=[ScorerResult(name="legality", flags=flags, measurements=read)]
        )

    monkeypatch.setattr(loop, "score_once", fake)
    ctx = _ctx(tmp_path)
    plan = plan_route(_request(), ctx, start_at=START, route=out_and_back, router=Straight()).plan
    assert plan is not None and plan.route.length_m < 0.9 * out_and_back.length_m
    [said] = [w for w in plan.warnings if w.startswith(SHORTER_SAID)]
    assert "from a first line of" in said and "(-" in said and "km less with a hard flag" in said


def test_a_closure_on_the_next_street_is_asked_about_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A soft closure flag was taken for closed ground, whose tries do not count for a soft one:
    the router was asked for the same way twenty times, and nothing after it was fixed."""

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        street = [s.id for s in made.segments if _on_the_street(route, s)]
        near = [
            _flag(sid, 1.0).model_copy(update={"scorer": "closures"})
            for sid in street
            if sid == made.segments[2].id
        ]
        bad = [_flag(sid, 0.3) for sid in street if sid == made.segments[-8].id]
        read = [SegmentMeasurement(segment_id=s.id, values=_READ) for s in made.segments]
        return replace(
            made,
            results=[
                ScorerResult(name="closures", flags=near, measurements=read),
                ScorerResult(name="segment_hostility", flags=bad, measurements=read),
            ],
        )

    monkeypatch.setattr(loop, "score_once", fake)
    router = _OnlyFor(100, lambda start, end: start > 5_000)
    plan = _repaired(tmp_path, router).plan
    assert plan is not None
    assert len([span for span in router.spans if span[0] < 5_000]) <= 2
    assert [r.name for r in plan.results if r.flags] == ["closures"]


def test_a_hard_flag_does_not_come_before_a_safer_soft_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        street = {i: s.id for i, s in enumerate(made.segments) if _on_the_street(route, s)}
        hot = {"scorer": "heat_stress", "kind": FlagKind.HARD, "tier": Tier.PHYSIOLOGICAL}
        heat = [_flag(street[3], 1.0).model_copy(update=hot)] if 3 in street else []
        bad = [_flag(street[20]).model_copy(update={"tier": Tier.SAFETY})] if 20 in street else []
        return replace(
            made,
            results=[
                ScorerResult(name="heat_stress", flags=heat),
                ScorerResult(name="segment_hostility", flags=bad),
            ],
        )

    monkeypatch.setattr(loop, "score_once", fake)
    router = _OnlyFor(100, lambda start, end: False)
    _repaired(tmp_path, router)
    assert router.spans[0][0] > 15_000, "safety first, soft as it is"


def _two_ways_round(monkeypatch: pytest.MonkeyPatch, *, shut: bool, kept_m: float) -> Any:
    """A bad 3 km. North of it is a way with every answer that is dangerous for `kept_m`; south of
    it a clean one no timetable is known for. Returns the router that has both."""

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=100.0)
        lon0, step = _route().points[0].lon, 0.001139 / 100
        at = {s.id: (_mid_lon(route, s) - lon0) / step for s in segments}
        north = {s.id for s in segments if route.points[s.start_idx].lat > STREET + 1e-4}
        street = [s.id for s in segments if _on_the_street(route, s) and 10_000 < at[s.id] < 13_000]

        def hard(scorer: str, ids: list[str]) -> ScorerResult:
            flags = [
                _flag(sid, 1.0).model_copy(
                    update={"scorer": scorer, "kind": FlagKind.HARD, "tier": Tier.SAFETY}
                )
                for sid in ids
            ]
            read = [SegmentMeasurement(segment_id=s.id, values=_READ) for s in segments]
            return ScorerResult(name=scorer, flags=flags, measurements=read)

        kept = [sid for sid in north if 10_000 < at[sid] < 10_000 + kept_m]
        south = any(p.lat < STREET - 1e-4 for p in route.points)
        exits = [SegmentMeasurement(segment_id=s.id, values={"exit_m": 100}) for s in segments]
        return ScoredRoute(
            route=route,
            segments=segments,
            results=[
                hard("legality", street if shut else []),
                hard("segment_hostility", [*([] if shut else street), *kept]),
                ScorerResult(name="bailouts", measurements=[] if south else exits),
            ],
            etas=[START] * len(route.points),
            coverage=CoverageManifest(),
        )

    monkeypatch.setattr(loop, "score_once", fake)

    class Both(StubRouter):
        def alternatives(self, gpx: Route, *args: Any, **kw: Any) -> list[Route]:
            if gpx.length_m < 2_500:
                return []  # A way round a part of it is another matter.
            [north] = super().alternatives(gpx, *args, **kw)
            self.block = -self.block
            [south] = super().alternatives(gpx, *args, **kw)
            self.block = -self.block
            return [north, south]

    return Both()


@pytest.mark.parametrize("shut", [True, False])
def test_a_way_less_is_known_of_is_not_dropped_for_one_on_worse_ground(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shut: bool
) -> None:
    """1 km of motorway was kept, and 28 of 30 dangerous segments, with the clean way found and
    named nowhere."""
    router = _two_ways_round(monkeypatch, shut=shut, kept_m=2_900)
    outcome = _repaired(tmp_path, router)
    assert outcome.plan is not None and outcome.scratchpad.round >= 1
    assert not [f for r in outcome.plan.results for f in r.flags]
    assert [n for n in outcome.plan.warnings if "less is known" in n]


def test_the_way_left_for_one_with_every_answer_is_on_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    router = _two_ways_round(monkeypatch, shut=True, kept_m=0)
    outcome = _repaired(tmp_path, router)
    assert outcome.plan is not None and _shut_left(outcome) == 0
    assert not [n for n in outcome.plan.warnings if "less is known" in n]
    [attempt] = outcome.plan.attempts
    assert len(attempt.options) == 2, "the line there was, and the other way"


def _checked_too(monkeypatch: pytest.MonkeyPatch, *, private_under_m: float = 0.0) -> None:
    """Check 5 fails where the street is prohibited, and all along a way round that adds less
    than `private_under_m`."""
    from longrun.core.models.verification import CheckResult, VerifyReport

    unchecked = loop.score_once

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = unchecked(route, *args, **kwargs)
        legality, *others = made.results
        flags = list(legality.flags)
        if 1 < route.length_m - _route().length_m < private_under_m:
            flags += [
                Flag(
                    scorer="legality",
                    segment_id=s.id,
                    kind=FlagKind.HARD,
                    tier=Tier.SAFETY,
                    severity=1.0,
                    reason_code="access_private",
                )
                for s in made.segments
                if not _on_the_street(route, s)
            ]
        ids = [f.segment_id for f in flags]
        status = "failed" if ids else "passed"
        five = CheckResult(number=5, name="no_illegal_ways", status=status, segment_ids=ids)
        results = [legality.model_copy(update={"flags": flags}), *others]
        return replace(made, results=results, verify=VerifyReport(results=[five]))

    monkeypatch.setattr(loop, "score_once", fake)


ESTATE = [(at, at + 100.0) for at in range(10_000, 11_000, 200)]


@pytest.mark.parametrize("run", [_repaired, _verified])
def test_pieces_with_one_way_round_them_all_are_asked_about_joined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run: Any
) -> None:
    """An estate: a private 100 m, a public 100 m, five times over."""
    _shut_and_bad(monkeypatch, shut=ESTATE, bad=[])
    _checked_too(monkeypatch)
    router = _OnlyFor(900, lambda start, end: start <= 10_000 and end >= 10_900)
    outcome = run(tmp_path, router)
    assert outcome.scratchpad.round == 1 and _shut_left(outcome) == 0


@pytest.mark.parametrize(("second_m", "left"), [(10_500.0, 0), (10_800.0, 2)])
def test_pieces_of_dangerous_road_with_one_way_round_them_are_asked_about_joined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second_m: float, left: int
) -> None:
    """Three pieces of a wide road in Kansas City had no way round one by one, and one round them
    all. It was only found when the stops there were too many (ADR 0127). Pieces so far apart that
    the way round one is back before the other's begins are two roads."""
    pieces = [(10_000.0, 10_100.0), (second_m, second_m + 100.0)]
    _shut_and_bad(monkeypatch, shut=[], bad=pieces)
    router = _OnlyFor(300, lambda start, end: start <= 10_000 and end >= second_m + 100)
    outcome = _repaired(tmp_path, router)
    assert outcome.plan is not None
    assert len(places(hard_ground(outcome.plan.results, outcome.plan.segments))) == left
    wide = [end - start > 1_000 for start, end in router.spans]
    assert any(wide) == (left == 0) and not any(wide[:2]), "after each was asked about alone"


def test_pieces_of_dangerous_road_are_joined_where_each_had_a_useless_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As in Kansas City: each piece had a way round that was no better, which is a miss where no
    way at all is none, and the three of them used up the scorer's."""
    missed = loop._Search.missed
    monkeypatch.setattr(
        loop._Search,
        "missed",
        lambda self, stretch, scored_any: missed(self, stretch, scored_any=True),
    )
    pieces = [(10_000.0, 10_100.0), (10_300.0, 10_400.0), (10_700.0, 10_800.0)]
    assert len(pieces) == loop.MAX_MISSES_PER_SCORER
    _shut_and_bad(monkeypatch, shut=[], bad=pieces)
    outcome = _repaired(tmp_path, _OnlyFor(300, lambda a, b: a <= 10_000 and b >= 10_800))
    assert outcome.plan is not None
    assert not places(hard_ground(outcome.plan.results, outcome.plan.segments))


def test_joined_pieces_of_dangerous_road_are_asked_about_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shut_and_bad(monkeypatch, shut=[], bad=[(10_000, 10_100), (10_300, 10_400), (10_700, 10_800)])
    outcome = _repaired(tmp_path, _OnlyFor(300, lambda start, end: False))
    assert outcome.plan is not None
    spans = [round(a.end_m - a.start_m, -2) for a in outcome.plan.attempts]
    assert spans == [100, 100, 100, 800]


def test_joined_pieces_are_asked_about_once_and_hide_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shut_and_bad(monkeypatch, shut=ESTATE, bad=[(10_500, 10_600)])
    router = _OnlyFor(900, lambda start, end: False)
    _repaired(tmp_path, router)
    asked = [(round(a, -2), round(b, -2)) for a, b in router.spans]
    assert len([1 for a, b in asked if b - a > 1_200]) <= 2, "with nothing closed, and closed"
    assert (10_200, 10_900) in asked or (10_200, 10_800) in asked, "the road between two of them"


def test_an_estate_is_asked_about_joined_where_each_piece_had_a_useless_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three ways that led through as much private ground used up the scorer's misses."""
    _shut_and_bad(monkeypatch, shut=ESTATE, bad=[])
    _checked_too(monkeypatch, private_under_m=600)

    class Router(_OnlyFor):
        def alternatives(self, gpx: Route, *args: Any, **kw: Any) -> list[Route]:
            self.ways["closed"] = 900 if gpx.length_m > 1_000 else 300
            return super().alternatives(gpx, *args, **kw)

    outcome = _repaired(tmp_path, Router(900, lambda start, end: True))
    assert outcome.scratchpad.round == 1 and _shut_left(outcome) == 0


def test_a_closed_piece_is_asked_about_alone_when_joined_led_nowhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No way round the first of two, nor round both: the second was then never asked about."""
    _shut_and_bad(monkeypatch, shut=[(10_000, 10_100), (10_300, 10_400)], bad=[])
    _checked_too(monkeypatch)
    # The second is left from 10.0 km on, which takes the first with it.
    router = _OnlyFor(300, lambda start, end: start > 9_900)
    outcome = _verified(tmp_path, router)
    assert outcome.scratchpad.round == 1 and _shut_left(outcome) == 0


def test_nothing_is_asked_about_joined_that_was_asked_about(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two short pieces and a long one: from the long one they are one run already."""
    pieces = [(10_000, 10_100), (10_300, 10_400), (10_600, 11_600)]
    _shut_and_bad(monkeypatch, shut=[(float(a), float(b)) for a, b in pieces], bad=[])
    router = _OnlyFor(300, lambda start, end: False)
    outcome = _repaired(tmp_path, router)
    assert outcome.plan is not None
    spans = [(round(a.start_m), round(a.end_m)) for a in outcome.plan.attempts]
    assert spans and len(spans) == len(set(spans))


@pytest.mark.parametrize("run", [_repaired, _verified])
def test_a_lock_between_two_pieces_is_not_a_way_looked_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run: Any
) -> None:
    from longrun.core.models.request import LockedRange

    _shut_and_bad(monkeypatch, shut=[(10_000, 10_100), (10_300, 10_400)], bad=[])
    _checked_too(monkeypatch)
    router = _OnlyFor(300, lambda start, end: False)
    lock = LockedRange(start_m=10_120.0, end_m=10_180.0, reason="mine")
    outcome = run(tmp_path, router, locked=[lock])
    assert outcome.plan is not None and router.spans
    assert all(a.end_m - a.start_m < 200 for a in outcome.plan.attempts)


def test_a_check_is_not_mended_by_more_closed_ground_in_one_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Five private pieces for one way that is private all along is fewer places, and worse."""
    _shut_and_bad(monkeypatch, shut=ESTATE, bad=[])
    _checked_too(monkeypatch, private_under_m=2_000)
    outcome = _verified(tmp_path, _OnlyFor(1_500, lambda start, end: end - start > 1_000))
    assert outcome.scratchpad.round == 0 and _shut_left(outcome) == 5


# --- what a lock holds, and whose turn it is (ADR 0123) ---------------------------


class _RoundOrAcross(StubRouter):
    """A block to the north round what is closed. Along the road where nothing is, or `off` it."""

    def __init__(self, *, off: float = 0.0) -> None:
        super().__init__()
        self.off = off

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kw: Any) -> list[Route]:
        if kw.get("avoid_polygons"):
            return super().alternatives(gpx, around, k, **kw)
        self.asked += 1
        a, b = gpx.points[0], gpx.points[-1]
        steps = max(2, int(gpx.length_m / 50))
        lons = [a.lon + (b.lon - a.lon) * i / steps for i in range(steps + 1)]
        return [
            Route(
                id="road",
                points=normalize(
                    [
                        (a.lat if lon in (a.lon, b.lon) else a.lat + self.off, lon, None)
                        for lon in lons
                    ]
                ),
            )
        ]


def _line_with_gaps(wave: float, *cut: range) -> Route:
    """A street of points 44 m apart, give or take a `wave`, with some of them missing."""
    left = [i for i in range(400) if not any(i in each for each in cut)]
    return Route(
        id="r",
        points=normalize(
            [(STREET, LON0 + i * 0.0005 + 1e-5 * math.sin(i * wave), None) for i in left]
        ),
    )


def _really_checked(
    monkeypatch: pytest.MonkeyPatch, *, bad: tuple[float, float] = (1.0, 1.0), silent: str = ""
) -> None:
    """The checks as they are, and a street flagged between two longitudes. `silent` is a scorer
    with an answer for the street alone."""
    from longrun.core.verify.runner import gpx_verify

    def fake(route: Route, request: Any, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        on_it = [s for s in made.segments if _on_the_street(route, s)]
        flags = [
            _flag(s.id) for s in on_it if bad[0] <= route.points[s.start_idx].lon - LON0 <= bad[1]
        ]
        rows = [SegmentMeasurement(segment_id=s.id, values={"m": 1.0}) for s in made.segments]
        results = [ScorerResult(name="segment_hostility", flags=flags, measurements=rows)]
        if silent and len(route.points) == silent_at:
            results.append(ScorerResult(name=silent, measurements=rows))
        report = gpx_verify(route, request, made.segments)
        report = report.model_copy(update={"results": [c for c in report.results if c.number == 3]})
        return replace(made, results=results, verify=report)

    silent_at = len(_line_with_gaps(0.0, range(200, 206)).points)
    monkeypatch.setattr(loop, "score_once", fake)


def test_a_lock_that_ends_where_a_gap_begins_does_not_hold_the_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The way round the road before a gap was locked to 5e-12 m past where the gap begins, so
    the gap was locked too: the round asked about the road after it, and the sheet said that the
    router had no other. In Kansas City, on a line with two of them."""
    from longrun.core.verify.checks import gap_indices

    _really_checked(monkeypatch, bad=(0.070, 0.0975))
    past: list[float] = []
    for wave in (17, 20, 22, 24, 29, 36):
        line = _line_with_gaps(1 + wave / 7, range(200, 206), range(300, 306))
        assert len(gap_indices(line)) == 2
        seen: list[Any] = []
        real = loop._failing_stretch

        def watch(pad: Any, *args: Any, seen: Any = seen, real: Any = real) -> Any:
            seen.append((pad.route, list(pad.locked)))
            return real(pad, *args)

        with monkeypatch.context() as patched:
            patched.setattr(loop, "_failing_stretch", watch)
            outcome = plan_route(
                _request(), _ctx(tmp_path), start_at=START, route=line, router=_RoundOrAcross()
            )
        route, locks = seen[0]
        begins = route.points[gap_indices(route)[0] - 1].cum_dist_m
        [beside] = [lock.end_m for lock in locks if abs(lock.end_m - begins) < 1.0]
        past.append(beside - begins)
        assert outcome.plan is not None and gap_indices(outcome.plan.route) == [], wave
    assert 0 < max(past) < 1e-6, "no lock here ends a rounding past the gap, so nothing was tried"


@pytest.mark.parametrize("back", [True, False], ids=["out and back", "two laps"])
def test_a_gap_run_over_twice_is_closed_both_times(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, back: bool
) -> None:
    """The second has the very points of the first, and was taken for one asked about: an
    out-and-back in the Ozarks kept the gap at 11.6 km that it had at 0.0 km."""
    from longrun.core.verify.checks import gap_indices

    _really_checked(monkeypatch)
    once = [(p.lat, p.lon, None) for p in _line_with_gaps(0.0, range(100, 106)).points[:200]]
    east, up = once[-1][1], [STREET + i * 0.0004 for i in range(1, 6)]
    whole = [(up[-1], LON0 + (east - LON0) * i / 220, None) for i in range(220, -1, -1)]
    round_it = [(lat, east, None) for lat in up] + whole + [(lat, LON0, None) for lat in up[::-1]]
    raw = [*once, *once[-2::-1]] if back else [*once, *round_it, *once]
    line = Route(id="r", points=normalize(raw))
    outcome = plan_route(
        _request(), _ctx(tmp_path), start_at=START, route=line, router=_RoundOrAcross()
    )
    assert len(gap_indices(line)) == 2 and outcome.plan is not None
    assert gap_indices(outcome.plan.route) == []


def test_two_gaps_in_one_locked_stretch_are_each_asked_about_once() -> None:
    from longrun.core.models.request import LockedRange
    from longrun.core.verify.checks import gap_indices
    from longrun.core.verify.runner import gpx_verify

    line = _line_with_gaps(0.0, range(200, 206), range(207, 213))
    scored = _scored(line, [])
    ends = [line.points[i].cum_dist_m for i in gap_indices(line)]
    pad = Scratchpad(plan_id="p", request=_request(), route=line, segments=scored.segments)
    pad.locked = [LockedRange(start_m=0.0, end_m=ends[0] - 320.0, source="loop")]
    scored = replace(scored, verify=gpx_verify(line, _request(), scored.segments))
    asked: set[Any] = set()
    spans = []
    while (found := loop._failing_stretch(pad, scored, asked, {3}, 1)) is not None:
        check, stretch = found
        assert check.number == 3 and len(spans) < 2
        spans.append(stretch.widest)
        asked |= loop._places_in(pad, check, stretch)
    assert [round(end) for _, end in spans] == [round(end) for end in ends]


@pytest.mark.parametrize(
    ("cuts", "on_it", "left"),
    [
        ((range(200, 204), range(206, 210)), False, 0),
        ((range(200, 202), range(203, 205)), True, 1),
    ],
    ids=["a lock between them", "a lock on the first"],
)
def test_one_of_two_gaps_in_a_locked_stretch_is_worth_closing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cuts: tuple[range, range],
    on_it: bool,
    left: int,
) -> None:
    """The way across was refused, because the stretch still failed for the other gap, and the
    sheet said that the router had no other."""
    from longrun.core.models.request import LockedRange
    from longrun.core.verify.checks import gap_indices

    _really_checked(monkeypatch)
    line = _line_with_gaps(0.0, *cuts)
    first, second = [
        (line.points[i - 1].cum_dist_m, line.points[i].cum_dist_m) for i in gap_indices(line)
    ]
    low, high = first if on_it else (first[1], second[0])
    lock = LockedRange(start_m=low + 5.0, end_m=high - 5.0)
    outcome = plan_route(
        _request().model_copy(update={"locked": [lock]}),
        _ctx(tmp_path),
        start_at=START,
        route=line,
        router=_RoundOrAcross(),
    )
    assert outcome.plan is not None
    assert len(gap_indices(outcome.plan.route)) == left
    assert [a.outcome for a in outcome.plan.attempts] == ["rerouted"] * (2 - left)


def test_a_wall_a_hair_off_its_point_is_at_its_point() -> None:
    from longrun.core.models.geometry import LatLon
    from longrun.core.models.request import LockedRange

    hair = 5e-12 * 1e3
    pad = Scratchpad(plan_id="p", request=_request(), route=_route())
    assert pad.route is not None
    for off in (-hair, 0.0, hair):
        pad.locked = [
            LockedRange(start_m=8_000.0, end_m=10_000.0 + off),
            LockedRange(start_m=11_000.0 + off, end_m=12_000.0),
        ]
        pins = loop._pins(pad, loop._Span(10_000.0, 11_000.0))
        assert pins is not None and pins[:2] == (100, 110), off
        # A point to pass at either end of the stretch is no more inside it.
        pad.locked = []
        ends = [LatLon(lat=STREET, lon=pad.route.points[i].lon) for i in (100, 110)]
        pad.request = _request().model_copy(update={"via": ends})
        pins = loop._pins(pad, loop._Span(10_000.0 - off, 11_000.0 + off))
        assert pins is not None and pins[:2] == (100, 110), off
        pad.request = _request()
    # Inside it, one still is.
    pad.locked = [LockedRange(start_m=10_400.0, end_m=10_600.0)]
    assert loop._pins(pad, loop._Span(10_000.0, 11_000.0)) is None


def test_a_lock_beside_what_was_replaced_does_not_grow_over_it() -> None:
    """A lock of the runner's that ended a rounding past the pin was carried to the far end of
    the detour, and one that began a rounding before the other pin to its beginning."""
    from longrun.core.models.request import LockedRange

    for off in (-5e-9, 0.0, 5e-9):
        pad = Scratchpad(plan_id="p", request=_request(), route=_route())
        pad.locked = [
            LockedRange(start_m=8_000.0, end_m=10_000.0 + off),
            LockedRange(start_m=13_000.0 + off, end_m=14_000.0),
        ]
        taken = loop._Proposal(_route(), 10_000.0, 13_000.0, before_m=24_500.0)
        loop._settle(pad, loop._Search(pass_s=1.0, first_length_m=24_500.0), taken, "why")
        ends = [(round(k.start_m, 3), round(k.end_m, 3)) for k in pad.locked]
        assert ends == [(8_000, 10_000), (13_500, 14_500), (10_000, 13_500)], off


def test_a_gap_the_runner_locked_spends_no_round_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.core.models.request import LockedRange

    _really_checked(monkeypatch)
    # Over a part of the gap, which is at 8.8 to 9.1 km.
    lock = LockedRange(start_m=8_900.0, end_m=9_000.0)
    router = _RoundOrAcross()
    outcome = plan_route(
        _request().model_copy(update={"locked": [lock]}),
        _ctx(tmp_path),
        start_at=START,
        route=_line_with_gaps(0.0, range(200, 206)),
        router=router,
    )
    assert outcome.plan is not None and router.asked == 0 and outcome.plan.attempts == []
    sheet = render_markdown(outcome.plan)
    assert "at km 8.7: left open, because you locked 8900-9000 m" in sheet
    assert "Unlock it to have the gap closed" in sheet


def test_a_lock_on_a_gap_is_named_where_the_rounds_have_moved_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each round is checked before the locks are moved onto its line, so what is said at the end
    is of the line the runner gets."""
    from longrun.core.models.request import LockedRange

    _really_checked(monkeypatch, bad=(0.020, 0.030))
    line = _line_with_gaps(0.0, range(200, 206))
    lock = LockedRange(start_m=8_900.0, end_m=9_000.0)
    outcome = plan_route(
        _request().model_copy(update={"locked": [lock]}),
        _ctx(tmp_path),
        start_at=START,
        route=line,
        router=_RoundOrAcross(),
    )
    assert outcome.plan is not None and outcome.scratchpad.round >= 1
    grew = outcome.plan.route.length_m - line.length_m
    assert grew > 50
    [held] = [k for k in outcome.plan.request.locked if k.source == "user"]
    [three] = [c for c in outcome.plan.verify.results if c.number == 3]  # type: ignore[union-attr]
    assert f"you locked {held.start_m:.0f}-{held.end_m:.0f} m" in three.offenders[0]
    assert held.start_m == pytest.approx(8_900 + grew, abs=0.1)


def test_a_timetable_gap_leaves_no_gap_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0090's rule for closed ground, for a line nobody can follow: Kansas City's bus calendar
    began a week after the run, and a gap of 281 m was left for it."""
    from longrun.core.verify.checks import gap_indices

    for scorer, left in (("transit", 0), ("heat_stress", 1)):
        _really_checked(monkeypatch, silent=scorer)
        outcome = plan_route(
            _request(),
            _ctx(tmp_path),
            start_at=START,
            route=_line_with_gaps(0.0, range(200, 206)),
            router=_RoundOrAcross(off=0.0005),
        )
        assert outcome.plan is not None
        assert len(gap_indices(outcome.plan.route)) == left, scorer
        # A way that was found and could not be checked is not "the router had no other".
        [tried] = outcome.plan.attempts
        assert tried.outcome == ("kept" if left else "rerouted")


@pytest.mark.parametrize(("number", "rounds"), [(3, 1), (2, 0)])
def test_only_a_gap_is_worth_a_way_no_timetable_is_known_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, number: int, rounds: int
) -> None:
    """A line off the network can be followed, and one with a gap cannot (ADR 0090)."""
    from longrun.core.models.verification import VerifyReport

    _gaps_at(monkeypatch, 10)
    gaps = loop.score_once

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = gaps(route, *args, **kwargs)
        assert made.verify is not None
        checks = [c.model_copy(update={"number": number}) for c in made.verify.results]
        rows = [SegmentMeasurement(segment_id=s.id, values={"m": 1.0}) for s in made.segments]
        known = rows if all(_on_the_street(route, s) for s in made.segments) else []
        results = [*made.results, ScorerResult(name="transit", measurements=known)]
        return replace(made, results=results, verify=VerifyReport(results=checks))

    monkeypatch.setattr(loop, "score_once", fake)
    outcome = _verified(tmp_path, StubRouter())
    assert outcome.scratchpad.round == rounds


def _fails_at(monkeypatch: pytest.MonkeyPatch, **places: tuple[int, ...]) -> None:
    """Lines that fail check N in these kilometres, whatever is done about it."""
    from longrun.core.models.verification import CheckResult, VerifyReport

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        checks = [
            CheckResult(
                number=int(number.removeprefix("c")),
                name=number,
                status="failed",
                segment_ids=[made.segments[i].id for i in at],
            )
            for number, at in places.items()
        ]
        return replace(made, verify=VerifyReport(results=checks))

    monkeypatch.setattr(loop, "score_once", fake)


class _NoWay(StubRouter):
    def alternatives(self, gpx: Route, *args: Any, **kw: Any) -> list[Route]:
        return []


@pytest.mark.parametrize(
    ("places", "turns"),
    [
        # Four places with no way off them, and a gap that was never asked about.
        ({"c3": (20,), "c5": (2, 5, 8, 11, 14)}, ["c5", "c5", "c5", "c5", "c3"]),
        (
            {"c2": (18,), "c3": (20,), "c5": (2, 5, 8), "c6": (11, 14), "c8": (23,)},
            ["c5", "c6", "c2", "c3", "c8"],
        ),
        ({"c5": (2, 5, 8, 11, 14)}, ["c5"] * 5),
        ({"c2": (2, 5, 8, 11, 14), "c3": (20,)}, ["c2"] * 4 + ["c3"]),
    ],
)
def test_every_kind_of_failure_has_a_round(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    places: dict[str, tuple[int, ...]],
    turns: list[str],
) -> None:
    _fails_at(monkeypatch, **places)
    outcome = _verified(tmp_path, _NoWay())
    assert outcome.plan is not None
    assert [a.reason_code for a in outcome.plan.attempts] == turns


def test_a_gap_nobody_had_time_for_is_on_the_sheet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _really_checked(monkeypatch)
    monkeypatch.setattr(loop._Search, "time_for", lambda *a: False)
    monkeypatch.setattr(loop, "MAX_MISSES", 0)
    line = _line_with_gaps(0.0, range(200, 206))
    outcome = plan_route(
        _request(), _ctx(tmp_path), start_at=START, route=line, router=_RoundOrAcross()
    )
    assert outcome.plan is not None
    # Something else was tried, or the sheet says that nothing was and stops there.
    other = Attempt(round=1, segment_id="s00001", outcome="no_alternative")
    sheet = render_markdown(outcome.plan.model_copy(update={"attempts": [other]}))
    assert (
        "**Gaps in the line with no way across looked for**, at km 8.7: the time left would not "
        "score another candidate."
    ) in sheet


# --- a way round that nobody prefers (ADR 0128) ---


def _same_flags_on_every_way(
    monkeypatch: pytest.MonkeyPatch,
    *at_m: float,
    street_m: tuple[float, float] | None = None,
    check: int | None = None,
    ground_m: Callable[[Route], float] | None = None,
    also: Callable[[Route], bool] = lambda _: False,
    segment_m: float = 1000.0,
) -> None:
    """One hard flag beside each of these metres of `_route`, whichever street the line is on.

    `street_m` is hard-flagged only where the line runs along the street. `check` fails where the
    flags are, and `ground_m` is how much of the run each flag is about. `also` says which lines
    have a soft flag more, at the start.
    """
    from longrun.core.models.verification import CheckResult, VerifyReport

    lons = [_route().points[int(m / 100)].lon for m in at_m]
    bad = [_route().points[int(m / 100)].lon for m in street_m or ()]

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [], segment_m)
        flagged = []
        for lon in lons:
            flagged.append(
                next(
                    s
                    for s in made.segments
                    if route.points[s.start_idx].lon <= lon <= route.points[s.end_idx].lon
                )
            )
        for s in made.segments:
            ends = route.points[s.start_idx].lon, route.points[s.end_idx].lon
            if bad and _on_the_street(route, s) and bad[0] <= ends[0] and ends[1] <= bad[1]:
                flagged.append(s)
        flags = [
            _flag(s.id, 1.0).model_copy(
                update={
                    "kind": FlagKind.HARD,
                    "tier": Tier.SAFETY,
                    "ground_m": (
                        []
                        if ground_m is None
                        else [(s.cum_start_m, s.cum_start_m + ground_m(route))]
                    ),
                }
            )
            for s in flagged
        ]
        if also(route):
            flags.append(_flag(made.segments[0].id))
        read = [SegmentMeasurement(segment_id=s.id, values=_READ) for s in made.segments]
        results = [ScorerResult(name="segment_hostility", flags=flags, measurements=read)]
        report = VerifyReport(
            results=[
                CheckResult(
                    number=check or 1,
                    name="check",
                    status="failed" if check else "passed",
                    segment_ids=[s.id for s in flagged] if check else [],
                )
            ]
        )
        return replace(made, results=results, verify=report)

    monkeypatch.setattr(loop, "score_once", fake)


def _measured(aside: float = 0.0) -> Route:
    """`_route` with the metres a detour of it is measured in. `aside` sends it round by the next
    street from 20.3 to 20.7 km, for 189 m more."""
    return Route(
        id="r",
        points=normalize(
            [
                (p.lat + (aside if 203 <= i <= 207 else 0.0), p.lon, None)
                for i, p in enumerate(_route().points)
            ]
        ),
    )


class _AlongTheStreet(StubRouter):
    """Joins the two ends by the street `_route` is on."""

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kw: Any) -> list[Route]:
        self.asked += 1
        points = normalize([(STREET, p.lon, None) for p in gpx.points])
        return [Route(id=f"alt-{self.asked}", points=points)]


def _rounds(
    tmp_path: Path,
    router: Any,
    *,
    route: Route | None = None,
    max_rounds: int = loop.MAX_ROUNDS,
    keep_line: bool = False,
    **asked: Any,
) -> LoopOutcome:
    return plan_route(
        _request().model_copy(update=asked),
        _ctx(tmp_path),
        start_at=START,
        route=route or _measured(),
        router=router,
        max_rounds=max_rounds,
        keep_line=keep_line,
    )


def test_a_longer_way_that_no_scorer_prefers_is_not_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A flag weighs by its share of the run, so 261 m more near the end of an 82 km loop in Kansas
    City made every flag before them weigh less, and the longer way was taken for that alone."""
    _same_flags_on_every_way(monkeypatch, 14_500, 23_500)
    outcome = _rounds(tmp_path, _TwoWays(far=300, near=None))

    plan = outcome.plan
    assert plan is not None and outcome.scratchpad.round == 0
    assert plan.route.length_m == _measured().length_m
    assert {a.outcome for a in plan.attempts} == {"kept"}
    [option] = plan.attempts[0].options
    assert option.length_delta_m > 250 and option.difference == "no scorer differs"
    assert "kept the line; no alternative scored better" in render_markdown(plan)


def test_the_round_it_would_have_used_goes_to_the_next_stretch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _same_flags_on_every_way(monkeypatch, 23_500, street_m=(13_500, 16_500))
    outcome = _rounds(tmp_path, _TwoWays(far=300, near=None), max_rounds=1)
    assert outcome.plan is not None and outcome.scratchpad.round == 1
    first, second = outcome.plan.attempts
    assert (first.outcome, second.outcome) == ("kept", "rerouted")
    assert second.start_m is not None and second.start_m < 16_500


def test_a_way_with_less_dangerous_ground_under_the_same_flags_is_still_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A flag is one, be it about 900 m of road or 100."""
    _same_flags_on_every_way(
        monkeypatch,
        14_500,
        23_500,
        ground_m=lambda route: 900.0 if route.length_m < 25_200 else 100.0,
    )
    outcome = _rounds(tmp_path, _TwoWays(far=300, near=None))
    assert outcome.plan is not None and outcome.scratchpad.round >= 1
    taken = next(a for a in outcome.plan.attempts if a.outcome == "rerouted")
    assert taken.options[0].difference == "+1600 m of hard-flagged ground", "and the sheet says why"


@pytest.mark.parametrize(
    ("supplied", "tolerance_pct", "worse", "taken"),
    [
        (False, 10.0, False, True),
        (True, 10.0, False, False),
        (False, 0.5, False, False),
        (False, 10.0, True, False),
    ],
    ids=["a drawn line", "the runner's own", "shorter than asked for", "a soft flag more"],
)
def test_a_shorter_way_that_no_scorer_tells_apart_is_taken_while_the_length_holds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    supplied: bool,
    tolerance_pct: float,
    worse: bool,
    taken: bool,
) -> None:
    whole_m = _measured(0.0015).length_m
    _same_flags_on_every_way(
        monkeypatch,
        20_350,
        ground_m=lambda _: 100.0,
        also=lambda route: worse and route.length_m < whole_m - 1,
    )
    outcome = _rounds(
        tmp_path,
        _AlongTheStreet(),
        route=_measured(0.0015),
        keep_line=supplied,
        distance_tolerance_pct=tolerance_pct,
    )
    assert outcome.plan is not None
    [attempt] = outcome.plan.attempts
    assert (attempt.outcome == "rerouted") is taken
    said = "the same flags, and longer" if taken else "no scorer differs"
    assert (attempt.options[0].difference == said) is not worse
    assert (outcome.plan.route.length_m < whole_m - 150) is taken


def test_the_shortest_of_the_ways_nobody_tells_apart_is_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Both(_AlongTheStreet):
        def alternatives(self, gpx: Route, *args: Any, **kw: Any) -> list[Route]:
            half = [(STREET + (p.lat - STREET) / 2, p.lon, None) for p in gpx.points]
            return [Route(id="half", points=normalize(half)), *super().alternatives(gpx)]

    _same_flags_on_every_way(monkeypatch, 20_350, ground_m=lambda _: 100.0)
    outcome = _rounds(tmp_path, Both(), route=_measured(0.0015), max_rounds=1)
    assert outcome.plan is not None
    [attempt] = outcome.plan.attempts
    lengths = [option.length_delta_m for option in attempt.options]
    assert attempt.outcome == "rerouted" and len(lengths) == 2, "the line, and the way between"
    assert min(lengths) > 0


def test_a_way_shorter_by_a_trifle_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _same_flags_on_every_way(monkeypatch, 20_350, ground_m=lambda _: 100.0)
    monkeypatch.setattr("longrun.core.plan.arbitrate.ALIKE_M", 500.0)
    outcome = _rounds(tmp_path, _AlongTheStreet(), route=_measured(0.0015))
    assert outcome.plan is not None and outcome.scratchpad.round == 0


@pytest.mark.parametrize(
    ("at_m", "worse"),
    [((14_500, 23_500), False), ((5_500,), False), ((14_500, 23_500), True)],
    ids=["ahead", "level", "ahead, and a soft flag more"],
)
def test_a_longer_way_that_brings_a_run_to_its_distance_is_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at_m: tuple[float, ...], worse: bool
) -> None:
    """The distance asked for is a constraint, so metres towards it are something gained, where
    nothing is against them. That the longer way weighs its flags a little less is no reason."""
    _same_flags_on_every_way(
        monkeypatch, *at_m, also=lambda route: worse and route.length_m > 25_200
    )
    outcome = _rounds(
        tmp_path,
        _TwoWays(far=300, near=None),
        target_distance_km=25.5,
        distance_tolerance_pct=1.0,
    )
    assert outcome.plan is not None and outcome.scratchpad.round == (0 if worse else 1)
    [option] = outcome.plan.attempts[0].options
    if not worse:
        assert 25_250 < outcome.plan.route.length_m < 25_400
        assert option.difference == "the same flags, and further from the distance asked for"


def test_a_failed_check_takes_no_longer_way_for_nothing_either(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _same_flags_on_every_way(monkeypatch, 14_500, 23_500, check=8)
    outcome = _rounds(tmp_path, _TwoWays(far=300, near=None), max_rounds=0)
    assert outcome.plan is not None and outcome.scratchpad.round == 0
    assert {a.outcome for a in outcome.plan.attempts} == {"kept"}


def test_a_failed_check_says_the_metres_it_took_off_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _same_flags_on_every_way(
        monkeypatch,
        14_500,
        23_500,
        check=8,
        ground_m=lambda route: 900.0 if route.length_m < 25_200 else 100.0,
    )
    outcome = _rounds(tmp_path, _TwoWays(far=300, near=None), max_rounds=0)
    assert outcome.plan is not None
    taken = next(a for a in outcome.plan.attempts if a.outcome == "rerouted")
    assert taken.options[0].difference == "+1600 m of hard-flagged ground"


def test_a_shorter_way_along_more_of_a_dangerous_road_is_not_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The count of flags is the same, and that is not all there is to it. The way is 189 m
    shorter: more than the 160 m it adds of such road, and that buys nothing."""
    whole_m = _measured(0.0015).length_m
    _same_flags_on_every_way(
        monkeypatch,
        20_350,
        ground_m=lambda route: 100.0 if route.length_m > whole_m - 1 else 260.0,
    )
    outcome = _rounds(tmp_path, _AlongTheStreet(), route=_measured(0.0015))
    assert outcome.plan is not None and outcome.scratchpad.round == 0
    assert outcome.plan.attempts[0].options[0].difference == "+160 m of hard-flagged ground"


@pytest.mark.parametrize(
    ("spared_m", "worse", "taken"),
    [(400.0, False, True), (100.0, False, False), (400.0, True, True)],
    ids=["for 400 m", "for 100 m", "for 400 m, and a soft flag of comfort more"],
)
def test_less_dangerous_road_is_worth_its_metres_wherever_on_the_run_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spared_m: float, worse: bool, taken: bool
) -> None:
    """Near the start a longer way makes every flag after it weigh more, and in the Ozarks 219 m of
    highway were kept for that, where the way round added 99."""
    _same_flags_on_every_way(
        monkeypatch,
        5_500,
        23_500,
        ground_m=lambda route: 900.0 if route.length_m < 25_200 else 900.0 - spared_m / 2,
        also=lambda route: worse and route.length_m > 25_200,
    )
    router = _TwoWays(far=300, near=None)
    monkeypatch.setattr("longrun.core.plan.arbitrate.scores_better", lambda *_: False)
    outcome = _rounds(tmp_path, router, max_rounds=1)
    assert outcome.plan is not None
    assert (outcome.scratchpad.round == 1) is taken
    said = outcome.plan.attempts[0].options[0].difference
    metres = f"{spared_m if taken else -spared_m:+.0f} m of hard-flagged ground"
    assert said.startswith(metres) and ("soft" in said) is worse


@pytest.mark.parametrize(
    ("at_m", "ground_m", "taken", "said"),
    [
        ((23_050, 23_350), (200.0, 200.0), False, "no scorer differs"),
        ((5_050, 5_350), (250.0, 200.0), False, "-100 m of hard-flagged ground"),
        ((5_050, 5_350), (250.0, 50.0), True, "+400 m of hard-flagged ground"),
    ],
    ids=["for nothing", "for 100 m", "for 400 m"],
)
def test_a_way_round_joined_pieces_has_to_gain_something_too(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    at_m: tuple[float, float],
    ground_m: tuple[float, float],
    taken: bool,
    said: str,
) -> None:
    """Two pieces of a dangerous road with no way round either (ADR 0127), and one round both that
    is 300 m longer and has as many hard flags. It is judged and told of as any other is."""
    now_m, then_m = ground_m
    _same_flags_on_every_way(
        monkeypatch,
        *at_m,
        ground_m=lambda route: now_m if route.length_m < 25_200 else then_m,
        segment_m=100.0,
    )
    router = _OnlyFor(300, lambda start, end: end - start > 800)
    outcome = _rounds(tmp_path, router, max_rounds=1)

    plan = outcome.plan
    assert plan is not None
    *alone, both = plan.attempts
    assert [each.outcome for each in alone[:2]] == ["no_alternative"] * 2
    assert both.outcome == ("rerouted" if taken else "kept")
    assert (plan.route.length_m > 25_200) is taken
    assert [option.difference for option in both.options] == [said]
    sheet = render_markdown(plan)
    assert said in sheet and ("no alternative scored better" in sheet) is not taken


def _hot_or_hostile(hostile_m: float, hot_m: float = 0.0) -> Candidate:
    tiers = {
        int(tier): TierScore(tier=tier, hard_count=1, hard_m=metres)
        for tier, metres in (
            (Tier.SAFETY, hostile_m),
            (Tier.PHYSIOLOGICAL, hot_m),
            (Tier.COMFORT, 0),
        )
    }
    return Candidate(label="x", tiers=tiers)


def test_an_out_and_back_moved_one_way_says_what_it_left() -> None:
    """The way out still runs the street the way home left, so no point of the old line is off the
    new one, and the sheet said "rerouted" with nothing beside it."""
    lons = [-96.0 + i * 0.001 for i in range(31)]
    out = [(STREET, lon, None) for lon in lons]
    home = [(STREET + (0.002 if 10 <= i <= 20 else 0.0), lon, None) for i, lon in enumerate(lons)]
    old = Route(id="old", points=normalize([*out, *out[-2::-1]]))
    new = Route(id="new", points=normalize([*out, *home[-2::-1]]))

    record = attempt(
        round=1,
        segment_id="s",
        span=(0.0, 1.0),
        kept=("alternative 1", new, []),
        passed_over=[("original", old, [])],
        weighed={"original": _hot_or_hostile(900.0), "alternative 1": _hot_or_hostile(400.0)},
    )
    [option] = record.options
    assert option.label == "original" and option.length_delta_m < 0
    assert option.difference == "+500 m of hard-flagged ground"
    along = [lon for _, lon in option.points]
    assert along == sorted(along, reverse=True) and len(along) > 9, "the way home, not the way out"
    same = attempt(
        round=1,
        segment_id="s",
        span=(0.0, 1.0),
        kept=("original", old, []),
        passed_over=[("alternative 1", old, [])],
    )
    assert same.options == [] and same.outcome == "no_alternative"


# --- of several ways, and in what words (ADR 0128, results/142) ---


class _Ways(StubRouter):
    """A way round for each of these metres more, in this order."""

    def __init__(self, *extra_m: float) -> None:
        super().__init__()
        self.extra_m = extra_m

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kw: Any) -> list[Route]:
        self.asked += 1
        ends = [(p.lat, p.lon, None) for p in (gpx.points[0], gpx.points[-1])]
        return [
            Route(
                id=f"way-{n}",
                points=normalize(
                    [
                        ends[0],
                        *((p.lat + m / 2 / 111_195, p.lon, None) for p in gpx.points),
                        ends[1],
                    ]
                ),
            )
            for n, m in enumerate(self.extra_m)
        ]


def _spots(
    monkeypatch: pytest.MonkeyPatch,
    *spots: tuple[float, Tier, FlagKind, Callable[[float], float | None]],
    check: int | None = None,
) -> None:
    """A flag at each of these metres of `_route`. The last of a spot says how much of the run it is
    about, or `None` for no flag, on a line so many metres longer than the first one. Heat is what
    flags in the tier below safety, and stops in the one below that."""
    from longrun.core.models.verification import CheckResult, VerifyReport

    names = {
        Tier.SAFETY: "segment_hostility",
        Tier.PHYSIOLOGICAL: "heat_stress",
        Tier.COMFORT: "stop_density",
    }
    first: list[float] = []

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        first.append(route.length_m)
        flags: dict[Tier, list[Flag]] = {tier: [] for tier in names}
        for at_m, tier, kind, ground in spots:
            lon = _route().points[int(at_m / 100)].lon
            here = next(s for s in made.segments if route.points[s.end_idx].lon >= lon)
            if (metres := ground(route.length_m - first[0])) is None:
                continue
            flags[tier].append(
                Flag(
                    scorer=names[tier],
                    segment_id=here.id,
                    kind=kind,
                    tier=tier,
                    severity=0.8,
                    reason_code="x",
                    ground_m=[(here.cum_start_m, here.cum_start_m + metres)],
                )
            )
        read = [SegmentMeasurement(segment_id=s.id, values=_READ) for s in made.segments]
        results = [
            ScorerResult(name=names[tier], flags=own, measurements=read)
            for tier, own in flags.items()
        ]
        failing = [f.segment_id for f in flags[Tier.SAFETY] if f.kind is FlagKind.HARD]
        result = CheckResult(
            number=check or 1,
            name="check",
            status="failed" if check and failing else "passed",
            segment_ids=failing if check else [],
        )
        return replace(made, results=results, verify=VerifyReport(results=[result]))

    monkeypatch.setattr(loop, "score_once", fake)


def _more(outcome: LoopOutcome) -> int:
    assert outcome.plan is not None
    return round(outcome.plan.route.length_m - _measured().length_m, -1)


@pytest.mark.parametrize("ways", [(150.0, 900.0), (900.0, 150.0)])
@pytest.mark.parametrize("late", [True, False], ids=["a flag after it", "no other flag"])
@pytest.mark.parametrize("check", [None, 8], ids=["in a round", "after check 8"])
def test_of_two_ways_with_the_same_to_say_for_them_the_shorter_is_taken(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ways: tuple[float, float],
    late: bool,
    check: int | None,
) -> None:
    """The longer weighed the flag they share a little less, or the router had named it first."""
    _spots(
        monkeypatch,
        (14_500, Tier.SAFETY, FlagKind.HARD, lambda more: 200.0 if more < 50 else None),
        (23_500, Tier.SAFETY, FlagKind.SOFT, lambda _: 100.0 if late else None),
        check=check,
    )
    outcome = _rounds(tmp_path, _Ways(*ways), max_rounds=0 if check else 1)
    assert outcome.plan is not None and _more(outcome) == 150
    options = {option.label: option for option in outcome.plan.attempts[0].options}
    assert options["original"].difference == "segment_hostility +1 hard"
    other = f"alternative {1 + ways.index(900.0)}"
    assert options[other].difference == "the same flags, and longer"


@pytest.mark.parametrize("ways", [(400.0, 850.0), (850.0, 400.0)])
def test_of_two_ways_towards_the_distance_asked_for_the_nearer_is_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ways: tuple[float, float]
) -> None:
    """The one that changed the length most went 377 m past it, where the other was 73 m short."""
    _spots(monkeypatch, (5_500, Tier.SAFETY, FlagKind.HARD, lambda _: 200.0))
    outcome = _rounds(
        tmp_path, _Ways(*ways), max_rounds=1, target_distance_km=25.5, distance_tolerance_pct=1.7
    )
    assert _more(outcome) == 400
    assert outcome.plan is not None
    said = {o.difference for o in outcome.plan.attempts[0].options}
    assert said == {"the same flags, and further from the distance asked for"}


@pytest.mark.parametrize(
    ("target_km", "taken"), [(None, True), (25.0, True), (25.2, False)], ids=["none", "25", "25.2"]
)
def test_a_run_at_its_distance_is_not_moved_away_from_it_for_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_km: float | None, taken: bool
) -> None:
    """The way is 189 m shorter, and as good. The line has 25.22 km: all the tolerance allows is not
    what was asked for."""
    _same_flags_on_every_way(monkeypatch, 20_350, ground_m=lambda _: 100.0)
    asked = {} if target_km is None else {"target_distance_km": target_km}
    outcome = _rounds(tmp_path, _AlongTheStreet(), route=_measured(0.0015), max_rounds=1, **asked)
    assert outcome.scratchpad.round == int(taken)


@pytest.mark.parametrize("ways", [(110.0, 400.0), (400.0, 110.0)])
@pytest.mark.parametrize("check", [None, 8], ids=["in a round", "after check 8"])
def test_a_metre_more_of_dangerous_road_spared_is_not_worth_three_hundred(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ways: tuple[float, float], check: int | None
) -> None:
    """Both spare half a kilometre of it, near the start, where the drift is against them."""
    _spots(
        monkeypatch,
        (5_500, Tier.SAFETY, FlagKind.HARD, lambda m: 900.0 if m < 50 else 401.0 - (m > 250)),
        (23_500, Tier.SAFETY, FlagKind.HARD, lambda _: 100.0),
        check=check,
    )
    outcome = _rounds(tmp_path, _Ways(*ways), max_rounds=0 if check else 1)
    assert _more(outcome) == 110
    assert outcome.plan is not None
    options = {option.label: option.difference for option in outcome.plan.attempts[0].options}
    assert options["original"] == "+499 m of hard-flagged ground"


@pytest.mark.parametrize("hot", ["another flag", "more of it"])
def test_what_a_way_was_taken_for_is_said_whatever_moved_below_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hot: str
) -> None:
    """300 m of highway went. A hard heat flag more was all the sheet said of it, or, where 280 m
    more of the road were hot, that no scorer differed: the tiers had been added together."""

    def heat(more: float) -> float | None:
        if hot == "another flag":
            return None if more < 50 else 380.0
        return 100.0 if more < 50 else 380.0

    _spots(
        monkeypatch,
        (14_500, Tier.SAFETY, FlagKind.HARD, lambda more: 600.0 if more < 50 else 300.0),
        (5_500, Tier.PHYSIOLOGICAL, FlagKind.HARD, heat),
    )
    outcome = _rounds(tmp_path, _Ways(200.0), max_rounds=1)
    assert outcome.plan is not None and _more(outcome) == 200
    [option] = outcome.plan.attempts[0].options
    below = ["heat_stress -1 hard"] if hot == "another flag" else []
    assert option.difference == "; ".join(["+300 m of hard-flagged ground", *below])
    assert f"-200 m; {option.difference}" in render_markdown(outcome.plan)
    for close in outcome.plan.trade_offs:
        assert "+300 m of hard-flagged ground" in close.comparison


@pytest.mark.parametrize("fewer", [False, True], ids=["the same flags", "a stop fewer"])
def test_a_shorter_way_is_taken_with_a_flag_fewer_as_it_is_with_as_many(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fewer: bool
) -> None:
    """The shorter run weighed its hard flag a little more, and the better of the two was left."""
    _spots(
        monkeypatch,
        (20_350, Tier.SAFETY, FlagKind.HARD, lambda _: 100.0),
        (3_500, Tier.COMFORT, FlagKind.SOFT, lambda m: None if fewer and m < -50 else 100.0),
    )
    outcome = _rounds(tmp_path, _AlongTheStreet(), route=_measured(0.0015), max_rounds=1)
    assert outcome.plan is not None and outcome.scratchpad.round == 1
    [option] = outcome.plan.attempts[0].options
    assert option.difference == ("stop_density +1 soft" if fewer else "the same flags, and longer")


@pytest.mark.parametrize("m", [600.0, 300.0], ids=["worth it", "not worth it"])
def test_after_a_failed_check_dangerous_road_is_worth_its_metres_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, m: float
) -> None:
    """Where nothing else speaks for the way, as when the drift is against it."""
    monkeypatch.setattr("longrun.core.plan.arbitrate.scores_better", lambda *_: False)
    _spots(
        monkeypatch,
        (5_500, Tier.SAFETY, FlagKind.HARD, lambda more: 900.0 if more < 50 else 900.0 - m),
        (23_500, Tier.SAFETY, FlagKind.SOFT, lambda _: 100.0),
        check=8,
    )
    outcome = _rounds(tmp_path, _Ways(400.0), max_rounds=0)
    assert outcome.scratchpad.round == int(m == 600.0)


def test_a_line_left_because_it_fails_a_check_is_said_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _gaps_at(monkeypatch, 4)
    plan = _verified(tmp_path, StubRouter()).plan
    assert plan is not None
    [option] = plan.attempts[0].options
    assert option.difference.startswith("it fails the check this was for")


def test_so_is_a_way_that_did_not_mend_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review #144, A1: "-600 m; no scorer differs" of a way that jumps the same gap."""
    from longrun.core.models.verification import CheckResult, VerifyReport

    shut = _route().length_m + 600

    def fake(route: Route, *args: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        gaps = [] if route.length_m > shut else [made.segments[4].id]
        status = "failed" if gaps else "passed"
        check = CheckResult(number=3, name="no_gaps", status=status, segment_ids=gaps)
        return replace(made, verify=VerifyReport(results=[check]))

    monkeypatch.setattr(loop, "score_once", fake)
    plan = _verified(tmp_path, _Ways(300.0, 900.0)).plan
    assert plan is not None and plan.route.length_m > shut
    options = plan.attempts[0].options
    assert {each.label for each in options} == {"original", "alternative 1"}
    assert all(each.difference.startswith("it fails the check") for each in options), options


# --- turns count in comfort (ADR 0136) -----------------------------------------


class _Zigzag(StubRouter):
    """A detour that goes a block north and comes back at every other point, each leg a street."""

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kw: Any) -> list[Route]:
        self.asked += 1
        last = len(gpx.points) - 1
        points = normalize(
            [
                (p.lat + (0.0015 if 0 < i < last and i % 4 in (1, 2) else 0.0), p.lon, None)
                for i, p in enumerate(gpx.points)
            ]
        )
        ids = [2 + i for i in range(len(points))]
        return [
            Route(
                id="zigzag",
                points=[
                    p.model_copy(update={"way_id": w}) for p, w in zip(points, ids, strict=True)
                ],
            )
        ]


@pytest.mark.parametrize(
    ("scorer", "tier", "severity", "taken"),
    [
        ("scenery", Tier.COMFORT, 0.1, False),
        ("segment_hostility", Tier.SAFETY, 0.1, True),
    ],
)
def test_a_way_round_with_many_more_turns_is_worse_in_comfort_and_not_before_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scorer: str,
    tier: Tier,
    severity: float,
    taken: bool,
) -> None:
    """Nothing weighed them, so a way that spared a little scenery through a dozen corners was
    the better one."""

    def fake(route: Route, *_: Any, **__: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=1000.0)
        way = any(p.way_id != 1 for p in route.points[:-1])
        flag = _flag(segments[5].id, severity).model_copy(update={"scorer": scorer, "tier": tier})
        read = [SegmentMeasurement(segment_id=s.id, values={"seen": 1}) for s in segments]
        result = ScorerResult(name=scorer, flags=[] if way else [flag], measurements=read)
        return replace(_scored(route, []), segments=segments, results=[result])

    monkeypatch.setattr(loop, "score_once", fake)
    street = _route()
    street = street.model_copy(
        update={"points": [p.model_copy(update={"way_id": 1}) for p in street.points]}
    )
    outcome = plan_route(
        _request(), _ctx(tmp_path), start_at=START, route=street, router=_Zigzag(), max_rounds=1
    )
    assert outcome.plan is not None
    assert outcome.scratchpad.round == int(taken)
    [option] = outcome.plan.attempts[0].options
    turns = re.search(r"([+-]\d+) turns", option.difference)
    assert turns is not None and (int(turns[1]) < 0) is taken, "against the line that was kept"
    assert turns[0] in render_markdown(outcome.plan)
