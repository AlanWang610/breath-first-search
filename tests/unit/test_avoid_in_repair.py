"""A supplied line is taken off what the runner asked to avoid (scope 6.4, ADR 0134).

`longrun repair line.gpx --avoid-name "Beacon Street"` closed Beacon Street to the detours of
other flags, never asked for a way off it, and left 3 km of the run there under a warning.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_loop import (
    LON0,
    START,
    STREET,
    StubRouter,
    _ctx,
    _flag,
    _on_the_street,
    _request,
    _route,
    _scored,
)

from longrun.agent import loop
from longrun.agent.loop import LoopOutcome, plan_route
from longrun.core.models.geometry import Route
from longrun.core.models.measurement import Flag, FlagKind, Tier
from longrun.core.models.request import LockedRange
from longrun.core.models.verification import CheckResult, VerifyReport
from longrun.core.plan.avoided import avoided_spans, with_avoided_check
from longrun.core.plan.pipeline import ScoredRoute
from longrun.core.plan.refresh import checked_for_request

STEP = 0.001139  # a hundred metres of `_route`


def _area(from_km: float, to_km: float) -> dict[str, Any]:
    """Ground 22 m either side of the street, which `StubRouter`'s way passes 55 m north of."""
    west, east = LON0 + from_km * 10 * STEP, LON0 + to_km * 10 * STEP
    low, high = STREET - 0.0002, STREET + 0.0002
    ring = [[west, low], [east, low], [east, high], [west, high], [west, low]]
    return {
        "type": "Feature",
        "id": "avoid-0",
        "properties": {},
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }


AREA = _area(10.02, 10.62)


@pytest.fixture
def scored(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Every pass has checks, and one soft flag at km 20. `hard` puts a dangerous road, and
    `fails` a failed check, on a line that has left the street in the area."""
    also: dict[str, Any] = {"hard": False, "fails": None}

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        made = _scored(route, [])
        off = any(p.lat != STREET for p in route.points if 9_900 < p.cum_dist_m < 10_800)
        at = [s.id for s in made.segments if s.cum_start_m <= 20_500 < s.cum_end_m]
        flags = [_flag(s.id) for s in made.segments if s.id in at and _on_the_street(route, s)]
        if off and also["hard"]:
            near = next(s for s in made.segments if s.cum_end_m > 10_300)
            flags.append(
                Flag(
                    scorer="segment_hostility",
                    segment_id=near.id,
                    kind=FlagKind.HARD,
                    tier=Tier.SAFETY,
                    severity=1.0,
                    reason_code="lts_4",
                )
            )
        made.results[0].flags[:] = flags
        checks = [CheckResult(number=1, name="valid_gpx", status="passed")]
        if off and also["fails"]:
            checks.append(CheckResult(number=5, name="no_illegal_ways", status="failed"))
        return replace(made, verify=VerifyReport(results=checks))

    monkeypatch.setattr(loop, "score_once", fake)
    return also


def _repair(
    tmp_path: Path,
    router: Any,
    *,
    area: dict[str, Any] = AREA,
    keep_line: bool = True,
    max_rounds: int = loop.MAX_ROUNDS,
    **asked: Any,
) -> LoopOutcome:
    return plan_route(
        _request().model_copy(update={"avoid_polygons": [area], **asked}),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=router,
        max_rounds=max_rounds,
        keep_line=keep_line,
    )


def _check(outcome: LoopOutcome) -> CheckResult:
    assert outcome.plan is not None and outcome.plan.verify is not None
    [check] = [c for c in outcome.plan.verify.results if c.number == 13]
    return check


def _still(outcome: LoopOutcome) -> list[str]:
    assert outcome.plan is not None
    return [w for w in outcome.plan.warnings if w.startswith("Still on ground")]


def test_it_is_taken_off_before_any_flag_and_out_of_the_same_rounds(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    outcome = _repair(tmp_path, StubRouter(), max_rounds=1)
    plan = outcome.plan
    assert plan is not None and outcome.scratchpad.round == 1
    [first] = plan.attempts
    assert (first.scorer, first.outcome) == ("avoided", "rerouted")
    assert not avoided_spans(plan.route, plan.request, None)
    assert _check(outcome).status == "passed" and not _still(outcome)
    kept = [p for p in _route().points if not 9_000 < p.cum_dist_m < 11_700]
    points = {(p.lat, p.lon) for p in plan.route.points}
    assert all((p.lat, p.lon) in points for p in kept), "what lies outside it is the runner's"

    two = _repair(tmp_path, StubRouter(), max_rounds=2).plan
    assert two is not None
    assert [a.scorer for a in two.attempts] == ["avoided", "segment_hostility"]


def test_a_lock_is_kept_first_and_said(tmp_path: Path, scored: dict[str, Any]) -> None:
    lock = LockedRange(start_m=9_000, end_m=12_000, reason="mine", source="user")
    outcome = _repair(tmp_path, StubRouter(), locked=[lock])
    assert outcome.plan is not None
    assert not [a for a in outcome.plan.attempts if a.scorer == "avoided"]
    [said] = _still(outcome)
    assert "km 10.0 to 10.6 (600 m): you locked it" in said
    assert _check(outcome).status == "failed"


def test_what_is_beside_a_lock_is_taken_off_and_the_lock_is_not(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    lock = LockedRange(start_m=11_000, end_m=12_000, reason="mine", source="user")
    outcome = _repair(tmp_path, StubRouter(), area=_area(10.02, 11.52), locked=[lock])
    assert outcome.plan is not None
    left = avoided_spans(outcome.plan.route, outcome.plan.request, None)
    assert sum(b - a for a, b in left) == pytest.approx(600, abs=80), "550 m of it are locked"
    assert any("you locked it" in said for said in _still(outcome))


def test_no_way_round_keeps_the_line_and_says_where_and_how_much(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    outcome = _repair(tmp_path, StubRouter(same=True))
    assert outcome.plan is not None
    first = outcome.plan.attempts[0]
    assert (first.scorer, first.outcome) == ("avoided", "no_alternative")
    [said] = _still(outcome)
    assert said == (
        "Still on ground you asked to avoid: km 10.0 to 10.6 (600 m): a way round was looked for, "
        "and none was found."
    )
    check = _check(outcome)
    assert check.status == "failed" and check.offenders == ["600 m in an area to avoid"]


def test_time_that_ran_out_is_said_to_be_why(
    tmp_path: Path, scored: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loop._Search, "time_for", lambda *_: False)
    [said] = _still(_repair(tmp_path, StubRouter()))
    assert "no way round was looked for, because" in said and loop.NO_TIME_SAID in said


def test_rounds_that_ran_out_are_said_to_be_why(tmp_path: Path, scored: dict[str, Any]) -> None:
    areas = [AREA, _area(14.02, 14.52)]
    outcome = _repair(tmp_path, StubRouter(), max_rounds=1, avoid_polygons=areas)
    [said] = _still(outcome)
    assert "km 14." in said and "km 10." not in said, "the longest first"
    assert "because the rounds were used up" in said


@pytest.mark.parametrize("spent", ["time", "tries"])
def test_half_of_the_search_is_left_for_what_is_dangerous(
    tmp_path: Path, scored: dict[str, Any], monkeypatch: pytest.MonkeyPatch, spent: str
) -> None:
    """One way off a street took all of the three minutes of a 48 km line, and nobody looked for a
    way round its worst road (results/206, 1)."""
    if spent == "tries":
        monkeypatch.setattr(loop, "MAX_AVOIDED_TRIES", 1)
    ctx = _ctx(tmp_path)
    if spent == "time":
        real = ctx.budget.decided

        def decided(what: str, now: Any) -> Any:
            return 1 if what == "avoided halved" else real(what, now)

        monkeypatch.setattr(ctx.budget, "decided", decided)
    asked = _request().model_copy(update={"avoid_polygons": [AREA, _area(5.02, 5.42)]})
    outcome = plan_route(
        asked, ctx, start_at=START, route=_route(), router=StubRouter(), keep_line=True
    )
    assert outcome.plan is not None
    assert [a.scorer == "avoided" for a in outcome.plan.attempts][:2] == [True, False]
    [said] = _still(outcome)
    assert f"because half of the {spent}" in said and "km 5.0 to 5.4" in said


def test_a_way_that_fails_a_check_the_line_passes_is_not_taken(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    scored["fails"] = True
    outcome = _repair(tmp_path, StubRouter())
    assert outcome.plan is not None and outcome.plan.attempts[0].outcome == "kept"
    [said] = _still(outcome)
    assert "the way round fails check 5, no illegal ways, which this line does not" in said


def test_a_less_safe_way_is_taken_and_said_to_be(tmp_path: Path, scored: dict[str, Any]) -> None:
    scored["hard"] = True
    outcome = _repair(tmp_path, StubRouter(), max_rounds=1)
    plan = outcome.plan
    assert plan is not None and _check(outcome).status == "passed"
    said = " ".join([*plan.warnings, *plan.manifest.degradation])
    # Where the way is on the line it made, as the flags it brought are.
    [lock] = [k for k in outcome.scratchpad.locked if "asked to avoid" in (k.reason or "")]
    assert f"at km {lock.start_m / 1000:.1f} to {lock.end_m / 1000:.1f} was taken" in said
    assert (
        "to keep off ground you asked to avoid, and it is less safe: 1 more hard safety flag"
        in said
    )


def test_a_way_that_takes_the_run_off_its_distance_is_not_taken(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    far = StubRouter(block=0.01)
    outcome = _repair(tmp_path, far, target_distance_km=25.0, distance_tolerance_pct=2.0)
    [said] = _still(outcome)
    assert "every way round it takes the run off the distance asked for" in said
    assert _repair(tmp_path, StubRouter(block=0.01)).plan.verify.passed  # type: ignore[union-attr]


def test_score_only_asks_for_nothing_and_still_checks(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    router = StubRouter()
    outcome = _repair(tmp_path, router, max_rounds=0)
    assert router.asked == 0 and not _still(outcome), "nobody looked, so nobody says they did"
    assert _check(outcome).status == "failed"


def test_a_drawn_line_is_held_to_the_same_check(tmp_path: Path, scored: dict[str, Any]) -> None:
    outcome = _repair(tmp_path, StubRouter(), keep_line=False, max_rounds=0)
    assert _check(outcome).status == "failed"
    clear = _repair(tmp_path, StubRouter(), area=_area(40, 41), keep_line=False, max_rounds=0)
    assert _check(clear).status == "passed"


def test_a_name_nobody_could_look_for_is_a_check_not_made(tmp_path: Path) -> None:
    from longrun.core.data.file_store import FileLayerStore

    report = VerifyReport(results=[])
    asked = _request().model_copy(update={"avoid_names": ["Beacon Street"]})
    made = with_avoided_check(report, _route(), asked, FileLayerStore(tmp_path))
    assert made is not None and [c.status for c in made.results] == ["skipped"]
    assert "no map here" in (made.results[0].detail or "")
    # Nothing to avoid, nothing to check; and one that was made goes with what it was for.
    assert with_avoided_check(made, _route(), _request(), None).results == []  # type: ignore[union-attr]


def test_what_was_asked_since_is_checked_on_a_plan_nothing_moved(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    plan = _repair(tmp_path, StubRouter(same=True)).plan
    assert plan is not None
    assert any(w.startswith("Still on ground") for w in checked_for_request(plan).warnings)
    request = plan.request.model_copy(update={"avoid_polygons": []})
    lifted = checked_for_request(plan.model_copy(update={"request": request}))
    assert not any("avoid" in w for w in lifted.warnings)
    assert lifted.verify is not None and all(c.number != 13 for c in lifted.verify.results)
