"""A supplied line is taken by a point the runner asked it to pass (scope 6.4, 7.8, ADR 0140).

`edit via` on a repaired plan and a repair of it kept the line 368 m from the point and failed
check 11, and `edit reroute` refused: nothing the runner could do made a line of their own go by it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_avoid_in_repair import STEP, _area
from tests.unit.test_loop import LON0, START, STREET, StubRouter, _ctx, _request, _route, _scored
from tests.unit.test_planning import DAY, Engine, _gpx, engine, runner

from longrun.agent import loop
from longrun.agent.loop import LoopOutcome, plan_route
from longrun.cli.main import app
from longrun.core.geo.gpx import normalize, off_line_m
from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.measurement import Flag, FlagKind, Tier
from longrun.core.models.plan import Plan
from longrun.core.models.request import LockedRange
from longrun.core.models.verification import CheckResult, VerifyReport
from longrun.core.plan.by_point import Danger, beside, came, dangers, left_of
from longrun.core.routing.base import NoRouteError
from longrun.core.verify.checks import check_11_passes_through

__all__ = ["engine"]

#: 333 m north of the street.
NORTH = STREET + 0.003


def _at(km: float, lat: float = NORTH) -> LatLon:
    return LatLon(lat=lat, lon=LON0 + km * 10 * STEP)


class ByRouter(StubRouter):
    """Straight up to a point and straight back to the line, or nothing with `shut`."""

    def __init__(self, *, shut: bool = False, short_m: float = 0.0) -> None:
        super().__init__(same=True)
        self.shut, self.short_m = shut, short_m
        self.through: list[list[LatLon]] = []

    def route(self, waypoints: Sequence[LatLon], *a: Any, **k: Any) -> Route:
        self.through.append(list(waypoints))
        a_, by, b_ = waypoints
        if self.shut:
            raise NoRouteError(a_, b_)
        top = by.lat - self.short_m / 111_195.0
        line = [
            (a_.lat, a_.lon, None),
            (a_.lat, by.lon - 0.0005, None),
            (top, by.lon - 0.0005, None),
        ]
        line += [(top, by.lon, None), (b_.lat, by.lon, None), (b_.lat, b_.lon, None)]
        return Route(id="by", points=normalize(line))


@pytest.fixture
def scored(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Every pass has check 11, the real one. `hard` puts a dangerous road, and `fails` a failed
    check, on a line that has left the street."""
    also: dict[str, Any] = {"hard": False, "fails": False}

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> Any:
        made = _scored(route, [])
        off = next((p.cum_dist_m for p in route.points if p.lat > STREET + 0.0005), None)
        if off is not None and also["hard"]:
            made.results[0].flags.append(
                Flag(
                    scorer="segment_hostility",
                    segment_id=next(s.id for s in made.segments if s.cum_end_m > off),
                    kind=FlagKind.HARD,
                    tier=Tier.SAFETY,
                    severity=1.0,
                    reason_code="lts_4",
                )
            )
        checks = [check_11_passes_through(route, request)]
        if off is not None and also["fails"]:
            checks.append(CheckResult(number=5, name="no_illegal_ways", status="failed"))
        return replace(made, verify=VerifyReport(results=[c for c in checks if c is not None]))

    monkeypatch.setattr(loop, "score_once", fake)
    return also


def _repair(
    tmp_path: Path, router: Any, via: list[LatLon], *, max_rounds: int = 5, **asked: Any
) -> LoopOutcome:
    return plan_route(
        _request().model_copy(update={"via": via, **asked}),
        _ctx(tmp_path),
        start_at=START,
        route=_route(),
        router=router,
        max_rounds=max_rounds,
        keep_line=True,
    )


def _plan_of(outcome: LoopOutcome) -> Plan:
    assert outcome.plan is not None
    return outcome.plan


def _check(outcome: LoopOutcome, number: int = 11) -> CheckResult:
    verify = _plan_of(outcome).verify
    assert verify is not None
    [check] = [c for c in verify.results if c.number == number]
    return check


def _miss_m(outcome: LoopOutcome, point: LatLon) -> float:
    return off_line_m(_plan_of(outcome).route.points, point.lat, point.lon)


def test_the_stretch_nearest_it_goes_by_it_and_the_rest_is_the_runners(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    point = _at(10)
    outcome = _repair(tmp_path, ByRouter(), [point])
    plan = _plan_of(outcome)
    assert _miss_m(outcome, point) < 1 and _check(outcome).status == "passed"
    [first] = plan.attempts
    assert (first.scorer, first.outcome) == ("via", "rerouted")
    assert first.past == f"via point 1 ({point.lat:.5f}, {point.lon:.5f})"
    kept = [p for p in _route().points if not 8_400 < p.cum_dist_m < 11_600]
    points = {(p.lat, p.lon) for p in plan.route.points}
    assert all((p.lat, p.lon) in points for p in kept)
    said = " ".join(plan.manifest.degradation)
    assert "as asked, the line goes by via point 1" in said and "no new hard flag" in said
    more_m = plan.route.length_m - _route().length_m
    assert f": {more_m:+.0f} m" in said and more_m == pytest.approx(667, abs=40)
    assert not any("via point" in w for w in plan.warnings)


def test_a_line_dragged_to_the_next_street_goes_there(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    """112 m is within check 11's 150, so the line stayed and nothing said that it had."""
    point = _at(10, STREET + 0.001)
    outcome = _repair(tmp_path, ByRouter(), [point])
    assert _miss_m(outcome, point) < 1
    assert "as asked, the line goes by via point 1" in " ".join(_said(outcome))
    assert not any("was not moved" in w for w in _plan_of(outcome).warnings)


def test_a_short_drag_moves_the_line_where_it_was_and_nowhere_else(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    """In Boston a point 74 m off took 1.7 km of 3.65 with it: the way from a kilometre either side
    was shorter, and the shortest was taken."""
    router = ByRouter()
    plan = _plan_of(_repair(tmp_path, router, [_at(10, STREET + 0.001)]))
    assert len(router.through) == 1
    kept = [p for p in _route().points if not 9_600 < p.cum_dist_m < 10_400]
    points = {(p.lat, p.lon) for p in plan.route.points}
    assert all((p.lat, p.lon) in points for p in kept)


def test_a_point_the_others_leave_no_place_for_is_gone_by_where_the_line_passes_it(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    """Said to be locked on a plan with no lock: its place was after that of the point after it."""
    via = [_at(10, STREET + 0.001), _at(4, STREET)]
    outcome = _repair(tmp_path, ByRouter(), via)
    assert all(_miss_m(outcome, point) < 1 for point in via)
    assert not any("via point" in w for w in _plan_of(outcome).warnings)


def test_a_short_drag_in_a_lock_is_not_gone_by_from_beyond_it(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    lock = LockedRange(start_m=9_000, end_m=11_000, reason="mine", source="user")
    router = ByRouter()
    outcome = _repair(tmp_path, router, [_at(10, STREET + 0.001)], locked=[lock])
    assert not router.through
    [said] = [w for w in _plan_of(outcome).warnings if "was not moved to it" in w]
    assert said.endswith(f"{loop.LOCKED_BESIDE_SAID}.")


@pytest.mark.parametrize("why", ["shut", "no nearer", "locked", "rounds"])
def test_a_line_that_cannot_be_moved_to_a_point_near_it_says_so(
    tmp_path: Path, scored: dict[str, Any], why: str
) -> None:
    lock = LockedRange(start_m=0, end_m=26_000, reason="mine", source="user")
    asked = {"locked": [lock]} if why == "locked" else {}
    router = ByRouter(shut=why == "shut", short_m=105 if why == "no nearer" else 0)
    first = [_at(4)] if why == "rounds" else []
    via = [*first, _at(10, STREET + 0.001)]
    outcome = _repair(tmp_path, router, via, max_rounds=1, **asked)
    assert _check(outcome).status == "passed"
    [said] = [w for w in _plan_of(outcome).warnings if "was not moved to it" in w]
    assert said.startswith(f"Your line passes 111 m from via point {len(via)} (")
    because = {
        "locked": loop.LOCKED_BESIDE_SAID,
        "rounds": "no way nearer to it was looked for, because the rounds were used up",
    }.get(why, loop.NO_WAY_NEARER_SAID)
    assert said.endswith(f"{because}.")


def test_a_point_beside_the_line_moves_nothing(tmp_path: Path, scored: dict[str, Any]) -> None:
    router = ByRouter()
    outcome = _repair(tmp_path, router, [_at(10, STREET + 0.0002)])
    assert not router.through and "via point" not in " ".join(_plan_of(outcome).warnings)


def _said(outcome: LoopOutcome) -> list[str]:
    return _plan_of(outcome).manifest.degradation


def test_what_it_brought_is_a_warning_where_that_is_a_danger(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    scored["hard"] = True
    outcome = _repair(tmp_path, ByRouter(), [_at(10)], max_rounds=1)
    assert _check(outcome).status == "passed", "a point asked for is not weighed against flags"
    [said] = [w for w in _plan_of(outcome).warnings if "taken to go by via point 1" in w]
    assert said.endswith(" m, and 1 new hard flag (1 lts 4).")


def test_a_danger_that_came_is_not_hidden_by_one_that_went(
    tmp_path: Path, scored: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both were an `lts_4`, so the count was the same and the note said "no new hard flag"."""
    scored["hard"] = True
    fake = loop.score_once

    def one_on_the_street(route: Route, *a: Any, **k: Any) -> Any:
        made = fake(route, *a, **k)
        if all(p.lat <= STREET + 0.0005 for p in route.points):
            on = next(s for s in made.segments if s.cum_end_m > 10_000)
            danger = {"scorer": "segment_hostility", "segment_id": on.id, "severity": 1.0}
            danger |= {"kind": FlagKind.HARD, "tier": Tier.SAFETY, "reason_code": "lts_4"}
            made.results[0].flags.append(Flag.model_validate(danger))
        return made

    monkeypatch.setattr(loop, "score_once", one_on_the_street)
    outcome = _repair(tmp_path, ByRouter(), [_at(10)], max_rounds=1)
    [said] = [w for w in _plan_of(outcome).warnings if "taken to go by via point 1" in w]
    assert said.endswith(" m, and 1 new hard flag (1 lts 4).")


def test_a_danger_is_known_by_its_place_and_its_length() -> None:
    line = _route()
    made = _scored(line, [])

    def of(*spans: tuple[float, float], code: str = "lts_4") -> list[Danger]:
        made.results[0].flags[:] = [
            Flag(
                scorer="segment_hostility",
                segment_id="route",
                kind=FlagKind.HARD,
                tier=Tier.SAFETY,
                severity=1.0,
                reason_code=code,
                ground_m=(span,) if span[1] else (),
            )
            for span in spans
        ]
        return dangers(line, made.results, made.segments)

    old = of((1_000, 1_200))
    assert came(of((1_000, 1_100), (1_100, 1_230)), old) == [], "the same road cut elsewhere"
    road = of((1_000, 1_240), (1_240, 1_400))
    assert came(of((1_000, 1_150), (1_150, 1_400)), road) == [], "and in other pieces"
    assert came(of((5_000, 5_000)), of((5_010, 5_010))) == [], "the same crossing"
    assert came(of((1_000, 9_300)), of((1_000, 9_000))) == [], "a dry gap, with a detour in it"
    assert len(came(of((1_000, 9_300)), of((1_000, 8_000)))) == 1
    assert len(came(of((1_000, 1_900)), old)) == 1, "the same road, and far more of it"
    assert len(came(of((5_000, 5_200)), old)) == 1
    assert len(came(of((1_000, 1_200), code="closed"), old)) == 1
    whole = of((0, 0))
    assert came(whole, whole) == [] and len(came(whole, old)) == 1


def test_a_danger_a_later_way_took_a_part_of_is_still_named() -> None:
    """235 m came with the first point's way and 160 m of it stayed after the second's. Neither
    note named it: it was shorter than what the first brought, and not new to the second."""
    line = _route()

    def of(*spans: tuple[float, float]) -> list[Danger]:
        road = {"scorer": "segment_hostility", "segment_id": "s", "kind": FlagKind.HARD}
        road |= {"tier": Tier.SAFETY, "severity": 1.0, "reason_code": "lts_4", "ground_m": spans}
        made = _scored(line, [])
        made.results[0].flags[:] = [Flag.model_validate(road)]
        return dangers(line, made.results, made.segments)

    brought = of((1_000, 1_235))
    assert left_of(brought, of((1_075, 1_235))) == {"lts_4": 1}
    assert left_of(brought, of((1_000, 1_030))) == {"lts_4": 1}, "its middle is gone, and it is not"
    assert left_of(brought, of((3_000, 3_235))) == {}
    assert left_of(of((1_000, 1_200), (5_000, 5_200)), of((1_000, 1_200))) == {"lts_4": 1}
    both_ways = of((1_000, 1_200), (5_000, 5_200))
    assert left_of(both_ways, both_ways) == {"lts_4": 1}, "one flag, as the sheet lists it"


def test_a_line_made_longer_by_it_says_that_is_why(tmp_path: Path, scored: dict[str, Any]) -> None:
    far = _at(10, STREET + 0.03)
    outcome = _repair(tmp_path, ByRouter(), [far])
    assert _check(outcome).status == "passed", "no distance was asked for"
    [said] = [w for w in _plan_of(outcome).warnings if w.startswith("This run got longer")]
    assert "It goes by a point you asked for" in said


def test_several_are_gone_by_in_their_order_and_the_first_is_not_lost(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    via = [_at(10), _at(10.4), _at(18)]
    outcome = _repair(tmp_path, ByRouter(), via)
    assert [_miss_m(outcome, point) < 1 for point in via] == [True] * 3
    line = _plan_of(outcome).route.points
    at = [next(p.cum_dist_m for p in line if abs(p.lon - v.lon) < 1e-9) for v in via]
    assert at == sorted(at) and outcome.scratchpad.round == 3


def test_on_an_out_and_back_it_is_on_the_way_its_place_in_the_order_says() -> None:
    out = [(STREET, LON0 + i * STEP, None) for i in range(101)]
    line = Route(id="oab", points=normalize([*out, *out[-2::-1]]))
    turn = _at(10, STREET)
    [before] = beside(line, [_at(4), turn], 0, [])
    [after] = beside(line, [turn, _at(4)], 1, [])
    assert before.at_m == pytest.approx(4_000, abs=20) and before.high_m <= 10_020
    assert after.at_m == pytest.approx(16_000, abs=30) and after.low_m >= 9_980


def test_a_lock_is_kept_and_the_line_left_beside_it(tmp_path: Path, scored: dict[str, Any]) -> None:
    lock = LockedRange(start_m=9_500, end_m=10_200, reason="mine", source="user")
    router = ByRouter()
    outcome = _repair(tmp_path, router, [_at(10)], locked=[lock])
    assert _check(outcome).status == "passed"
    assert router.through[0][0].lon == pytest.approx(_at(10.2).lon, abs=1e-5), "from its end"
    [held] = _plan_of(outcome).request.locked
    line = _plan_of(outcome).route.points
    inside = [p for p in line if held.start_m + 1 < p.cum_dist_m < held.end_m - 1]
    assert held.end_m - held.start_m == pytest.approx(700, abs=2)
    assert inside and all(p.lat == STREET for p in inside)


def test_a_line_that_is_all_locked_says_that_is_why(tmp_path: Path, scored: dict[str, Any]) -> None:
    lock = LockedRange(start_m=0, end_m=26_000, reason="mine", source="user")
    router = ByRouter()
    check = _check(_repair(tmp_path, router, [_at(10)], locked=[lock]))
    assert check.status == "failed" and check.detail == loop.LOCKED_BESIDE_SAID
    assert not router.through


@pytest.mark.parametrize("why", ["shut", "short", "avoided", "distance", "check", "rounds", "time"])
def test_a_point_it_cannot_go_by_fails_check_11_and_says_why(
    tmp_path: Path, scored: dict[str, Any], monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    router, asked, says = ByRouter(), {}, loop.NO_WAY_BY_SAID
    rounds = 5
    if why in ("shut", "avoided"):
        router = ByRouter(shut=True)
    if why == "short":
        router = ByRouter(short_m=200)
    if why == "avoided":
        asked = {"avoid_polygons": [_area(20.02, 20.62)]}
        says += " that keeps off what you asked to avoid"
    if why == "distance":
        asked = {"target_distance_km": 25.0, "distance_tolerance_pct": 1.0}
        says = loop.OFF_TARGET_BY_SAID
    if why == "check":
        scored["fails"] = True
        says = "the way by it fails check 5, no illegal ways, which this line does not"
    via = [_at(10)]
    if why == "rounds":
        via, rounds = [_at(4), _at(10)], 1
        says = "no way by it was looked for, because the rounds were used up"
    if why == "time":
        monkeypatch.setattr(loop._Search, "time_for", lambda *_: False)
        says = f"no way by it was looked for, because {loop.NO_TIME_SAID}"
    outcome = _repair(tmp_path, router, via, max_rounds=rounds, **asked)
    check = _check(outcome)
    assert check.status == "failed" and check.detail == says
    [said] = [w for w in _plan_of(outcome).warnings if "misses via point" in w]
    assert says in said


def test_an_area_to_avoid_leaves_a_round_for_a_point(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    class Both(ByRouter):
        def alternatives(self, gpx: Route, *a: Any, **k: Any) -> list[Route]:
            return StubRouter().alternatives(gpx)

    areas = [_area(3.02, 3.62), _area(16.02, 16.62), _area(20.02, 20.62)]
    outcome = _repair(tmp_path, Both(), [_at(10)], max_rounds=2, avoid_polygons=areas)
    assert [a.scorer for a in _plan_of(outcome).attempts] == ["avoided", "via"]
    assert _check(outcome).status == "passed"


def test_a_line_only_scored_names_what_will_take_it_there(
    tmp_path: Path, scored: dict[str, Any]
) -> None:
    router = ByRouter()
    check = _check(_repair(tmp_path, router, [_at(10)], max_rounds=0))
    assert not router.through and check.status == "failed"
    assert "`longrun repair` of this plan takes the line by it" in (check.detail or "")


# --- every way to add one ----------------------------------------------------------------

#: 330 m north of `_gpx`'s line, in the middle of it.
ASKED = LatLon(lat=37.7779, lon=-122.3894)
SAID = f"{ASKED.lat},{ASKED.lon}"


def _read(path: Path) -> Plan:
    return Plan.model_validate_json(path.read_text(encoding="utf-8"))


def _passes(plan: Plan) -> bool:
    assert plan.request.via == [ASKED] and plan.verify is not None
    [check] = [c for c in plan.verify.results if c.number == 11]
    near = off_line_m(plan.route.points, ASKED.lat, ASKED.lon) < 5
    assert near is (check.status == "passed")
    return near


def _tools() -> dict[str, Any]:
    from longrun.tools.server import build_server

    return {t.name: t.fn for t in build_server()._tool_manager.list_tools()}


def _shell(*args: str) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


@pytest.mark.parametrize("door", ["shell", "tool"])
def test_repair_takes_a_point(engine: type[Engine], tmp_path: Path, door: str) -> None:
    gpx, out = str(_gpx(tmp_path)), tmp_path / "out"
    if door == "shell":
        fixed = ["--date", DAY, "--fixtures", str(tmp_path / "empty"), "--out", str(out)]
        _shell("repair", gpx, *fixed, "--via", SAID)
    else:
        made = _tools()["repair"](gpx_path=gpx, date=DAY, out_dir=str(out), via=[SAID])
        assert made["checked"], made
    assert _passes(_read(out / "plan.json"))


@pytest.mark.parametrize("door", ["edit via", "pin_waypoint", "edit_plan", "chat", "page"])
def test_a_point_added_to_a_repaired_plan_is_gone_by_at_the_next_repair_and_that_is_said(
    engine: type[Engine], tmp_path: Path, door: str
) -> None:
    fixed = ["--date", DAY, "--fixtures", str(tmp_path / "empty")]
    path = tmp_path / "plans" / "mine" / "plan.json"
    _shell("repair", str(_gpx(tmp_path)), *fixed, "--score-only", "--out", str(path.parent))
    if door == "edit via":
        said = _shell("edit", "via", str(path), "--at", SAID)
    elif door == "pin_waypoint":
        said = str(_tools()["pin_waypoint"](str(path), ASKED.lat, ASKED.lon))
    elif door == "edit_plan":
        said = str(_tools()["edit_plan"](plan_path=str(path), operation="via", place=SAID))
    elif door == "chat":
        said = _shell("chat", str(path), f"add a via at {SAID}", "--yes")
    else:
        said = _by_page(path)
    assert not _passes(_read(path)), "the edit moves nothing"
    # JSON, and a tool's answer printed, double each backslash of a Windows path.
    assert f"longrun repair {path} --out DIR" in said.replace("\\\\", "\\")

    again = tmp_path / "again"
    _shell("repair", str(path), *fixed[2:], "--out", str(again))
    assert _passes(_read(again / "plan.json"))


def _by_page(path: Path) -> str:
    from fastapi.testclient import TestClient

    from longrun.api.app import create_app
    from longrun.jobs.runner import JobRunner, JobStore

    plans = path.parent.parent
    jobs = JobRunner(JobStore(plans / "jobs"))
    try:
        client = TestClient(create_app(jobs, plans_dir=plans))
        job = client.post(f"/api/plans/{path.parent.name}/via", json={"at": SAID, "at_m": 2700})
        assert job.status_code == 202, job.text
        jobs.wait(job.json()["job_id"], timeout=30)
        return str(client.get(f"/api/jobs/{job.json()['job_id']}").json())
    finally:
        jobs.shutdown()
