"""A second pass that can see less than the first never makes a plan look safer (ADR 0092)."""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.export.sheet_html import render_html
from longrun.core.export.sheet_md import render_markdown
from longrun.core.geo.segments import map_segments, segment_route
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.plan import Plan
from longrun.core.models.waypoint import PlanWaypoint
from longrun.core.plan.refresh import Refreshed, rescore_plan
from longrun.core.scorers import registry
from longrun.core.scorers.base import unavailable
from longrun.core.scorers.registry import SCORERS, carry
from longrun.core.verify.runner import gpx_verify

GOLDEN = Path(__file__).parents[1] / "golden" / "routes" / "synthetic-hazards"
LATER = datetime(2026, 12, 27, 7, 0)


@pytest.fixture(scope="module")
def stored(tmp_path_factory: pytest.TempPathFactory) -> Plan:
    """The hazard golden, scored with everything it has."""
    out = tmp_path_factory.mktemp("full")
    args = ["repair", str(GOLDEN / "route.gpx"), "--date", "2026-09-12", "--offline"]
    args += ["--fixtures", str(GOLDEN / "fixtures"), "--cache", str(GOLDEN / "cache.sqlite")]
    args += ["--profile", str(GOLDEN / "profile.yaml")]
    ran = CliRunner().invoke(app, [*args, "--out", str(out)])
    assert ran.exit_code == 0, ran.output
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    codes = {f.reason_code for r in plan.results for f in r.flags}
    assert {"motorway", "rail_at_grade"} <= codes
    assert sum(len(r.flags) for r in plan.results) == 18
    return plan


def _blind(root: Path, profile: Any) -> ScorerContext:
    """A machine with no map, no terrain, no network and no recorded answers."""
    return ScorerContext(
        layers=FileLayerStore(root),
        rasters=FileRasterStore(root),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(LATER),
        coverage=CoverageManifest(),
        profile=profile,
        budget=Budget(),
    )


def _again(plan: Plan, root: Path, **asked: Any) -> Refreshed:
    return rescore_plan(plan, _blind(root, plan.profile), **{"start_at": LATER, **asked})


def _found(plan: Plan) -> Counter[tuple[str, str, FlagKind]]:
    return Counter((f.segment_id, f.reason_code, f.kind) for r in plan.results for f in r.flags)


def _failed(plan: Plan) -> set[int]:
    assert plan.verify is not None
    return {c.number for c in plan.verify.results if c.status == "failed"}


# --- a refresh that can see nothing ----------------------------------------------------------


@pytest.mark.parametrize("only", [None, set(SCORERS)], ids=["default", "--all"])
def test_a_refresh_with_no_map_loses_no_flag_no_place_and_no_failure(
    stored: Plan, tmp_path: Path, only: set[str] | None
) -> None:
    """18 flags became 15, or none with `--all`, and three failed checks became none."""
    out = _again(stored, tmp_path, only=only)
    assert _found(out.plan) == _found(stored)
    assert len(out.plan.residual_flags) == len(stored.residual_flags)
    assert _failed(out.plan) == _failed(stored) == {2, 5, 8}
    assert {(w.kind, w.label) for w in out.plan.waypoints} == {
        (w.kind, w.label) for w in stored.waypoints
    }
    # And a third pass, which can see no more, still knows what the first one saw.
    third = _again(out.plan, tmp_path, only=only, start_at=LATER + timedelta(days=1))
    assert _found(third.plan) == _found(stored)
    assert _failed(third.plan) == {2, 5, 8}
    closures = third.plan.result("closures")
    assert closures is not None and closures.carried_from == stored.etas[0]


def test_a_refresh_of_the_same_line_does_not_unlearn_that_its_locks_held(
    stored: Plan, tmp_path: Path
) -> None:
    assert stored.verify is not None
    held = [
        c.model_copy(update={"status": "passed", "detail": None}) if c.name == "locks_intact" else c
        for c in stored.verify.results
    ]
    plan = stored.model_copy(update={"verify": stored.verify.model_copy(update={"results": held})})
    again = _again(plan, tmp_path).plan
    assert again.verify is not None
    assert [c.status for c in again.verify.results if c.name == "locks_intact"] == ["passed"]


def test_what_was_kept_says_from_when_and_why(stored: Plan, tmp_path: Path) -> None:
    plan = _again(stored, tmp_path).plan
    closures, hazards = plan.result("closures"), plan.result("hazards")
    assert closures is not None and closures.kept and "boundaries" in (closures.not_renewed or "")
    # The snow half of `hazards` did run, so the result is new and only these two are old.
    assert hazards is not None and not hazards.carried
    assert {f.reason_code: f.measured_for for f in hazards.old_flags} == {
        "rail_at_grade": stored.etas[0],
        "possible_water_crossing": stored.etas[0],
    }
    # The manifest is about this pass: nobody answered for closures today.
    asked = [e for e in plan.coverage.entries if e.source == "closures"]
    assert asked and not any(e.checked for e in asked)


@pytest.mark.parametrize("render", [render_markdown, render_html])
def test_the_sheet_names_what_was_not_checked_again(
    stored: Plan, tmp_path: Path, render: Any
) -> None:
    before, after = render(stored), render(_again(stored, tmp_path).plan)
    assert "Not checked again" not in before and "not checked again" not in before
    assert "Not checked again" in after
    assert "measured for 2026-09-12 07:00, not checked again" in after
    assert "1 rail_at_grade from 2026-09-12 07:00" in after
    assert after.count("(from 2026-09-12 07:00, not checked again)") == 2
    assert "with 2 flag(s) that may or may not still hold" in after
    # Sections whose figures are for the old morning say so where the figures are.
    assert "not checked again:</strong> microclimate" in after or (
        "not checked again:** microclimate" in after
    )


def test_the_shell_writes_a_plan_that_kept_everything(stored: Plan, tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    path.write_text(stored.model_dump_json(), encoding="utf-8")
    (tmp_path / "empty").mkdir()
    args = ["refresh", str(path), "--date", "2026-12-27", "--offline", "--all"]
    args += ["--fixtures", str(tmp_path / "empty"), "--cache", str(tmp_path / "c.sqlite")]
    ran = CliRunner().invoke(app, args)
    assert ran.exit_code == 0, ran.output
    assert "legality: measured for 2026-09-12 07:00 with 2 flag(s), not checked again" in ran.output
    assert "residual flags" not in ran.output, "the count did not move"
    written = Plan.model_validate(json.loads(path.read_text(encoding="utf-8")))
    assert _found(written) == _found(stored)


def test_a_source_that_answers_again_takes_the_old_flag_away(
    stored: Plan, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kept until something answers, and no longer: the feed is back and the road is open."""
    kept = _again(stored, tmp_path).plan

    def open_road(route: Any, segments: Any, *_: Any, **__: Any) -> ScorerResult:
        return ScorerResult(
            name="closures",
            measurements=[SegmentMeasurement(segment_id=s.id) for s in segments],
            coverage=[
                e.model_copy(update={"reason": None})
                for e in stored.result("closures").coverage  # type: ignore[union-attr]
            ],
        )

    real = registry.load_scorer
    monkeypatch.setattr(
        registry, "load_scorer", lambda path: open_road if path.endswith("closures") else real(path)
    )
    closures = _again(kept, tmp_path).plan.result("closures")
    assert closures is not None and closures.flags == [] and closures.not_renewed is None


# --- ground that did move --------------------------------------------------------------------


def test_new_ground_nobody_scored_is_not_checked_and_not_clear(
    stored: Plan, tmp_path: Path
) -> None:
    """The first kilometre is untouched and keeps its flags. The rest is another street, a
    hundred metres over, and takes none with it."""
    points = [
        p if p.cum_dist_m < 1000 else p.model_copy(update={"lat": p.lat + 0.001})
        for p in stored.route.points
    ]
    moved = stored.route.model_copy(update={"points": points})
    out = _again(stored, tmp_path, route=moved)
    ends = {s.id: s.cum_end_m for s in out.plan.segments}
    crossings = out.plan.result("crossings")
    assert crossings is not None
    assert all(ends[m.segment_id] <= 1100 for m in crossings.measurements)
    was = [f for r in stored.results for f in r.flags]
    now = [f for r in out.plan.results for f in r.flags if f.reason_code != "no_bailout_in_reach"]
    assert 0 < len(now) < len(was)
    # The segment one of them is on now runs past the kilometre. The place it is about does not.
    assert {f.reason_code for f in now} == {
        "rail_at_grade",
        "unsignalized_primary_crossing",
        "no_signal_gap",
    }
    assert all(f.ground_m and f.ground_m[-1][1] <= 1000 for f in now)
    # The old failure was about ground that is gone, and nobody has looked at the new.
    assert out.plan.verify is not None
    status = {c.number: c.status for c in out.plan.verify.results}
    assert status[5] == "skipped", "no motorway was found there, because nobody looked"
    assert "have not looked at the new" in render_markdown(out.plan)


# --- the pieces ------------------------------------------------------------------------------


def _route(points: int = 41) -> Route:
    return Route(
        id="r",
        points=[
            RoutePoint(lat=37.7749, lon=-122.4194 + i * 0.00057, cum_dist_m=i * 50.0)
            for i in range(points)
        ],
    )


AS_OF = datetime(2026, 3, 1, 6, 0)


def _etas(route: Route, start: datetime) -> list[datetime]:
    return [start + timedelta(seconds=15 * i) for i in range(len(route.points))]


def _flag(scorer: str, code: str, segment: str = "s00001", **more: Any) -> Flag:
    base = {"kind": FlagKind.SOFT, "tier": Tier.COMFORT, "severity": 0.5}
    return Flag(scorer=scorer, segment_id=segment, reason_code=code, **{**base, **more})


def _pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    was: list[ScorerResult],
    now: dict[str, Any],
    start: datetime = AS_OF,
) -> dict[str, ScorerResult]:
    """`run_scorers` over one line, with `was` stored and `now` what the new pass measures."""
    route = _route()
    segments = segment_route(route)
    stub = {SCORERS[name]: answer for name, answer in now.items()}

    def load(path: str) -> Any:
        answer = stub.get(path)
        if callable(answer):
            return answer
        return lambda *_: answer or unavailable("x", "nothing here")

    monkeypatch.setattr(registry, "load_scorer", load)
    from longrun.core.preferences.store import load_defaults

    results = registry.run_scorers(
        route,
        segments,
        _blind(tmp_path, load_defaults()),
        _etas(route, start),
        carried=was,
        carried_as_of=AS_OF,
        carried_route=route,
        carried_segments=segments,
    )
    return {result.name: result for result in results}


def _said(kind: str, checked: bool, where: str | None = None) -> CoverageEntry:
    return CoverageEntry(source=kind, kind=kind, checked=checked, jurisdiction=where, reason="r")


def test_one_agency_going_quiet_does_not_take_its_closure_with_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two closures on one block, from two agencies. One answered again; the other did not."""
    first = _flag("closures", "closure_nearby", detail="Main St, city")
    second = _flag("closures", "closure_nearby", detail="Main St, county")
    here = [SegmentMeasurement(segment_id="s00001")]
    both = [_said("closures", True, "city"), _said("closures", True, "county")]
    half = [_said("closures", True, "city"), _said("closures", False, "county")]
    was = ScorerResult(name="closures", flags=[first, second], measurements=here, coverage=both)
    now = ScorerResult(name="closures", flags=[first], measurements=here, coverage=half)
    result = _pass(tmp_path, monkeypatch, [was], {"closures": now})["closures"]
    assert [f.detail for f in result.flags] == ["Main St, city", "Main St, county"]
    assert [f.detail for f in result.old_flags] == ["Main St, county"]
    assert result.not_renewed == "no answer this time from county"


@pytest.mark.parametrize("dark,kept", [(0.0, 0), (1.0, 1)], ids=["noon", "before dawn"])
def test_an_unlit_street_is_kept_only_while_it_is_dark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dark: float, kept: int
) -> None:
    """The sun was worked out again and the street lights were not."""
    was = ScorerResult(
        name="lighting",
        flags=[_flag("lighting", "unlit_in_darkness")],
        measurements=[
            SegmentMeasurement(segment_id="s00001", values={"dark_fraction": 1.0, "lit": False})
        ],
        coverage=[_said("lit_tags", True), _said("solar_geometry", True)],
    )
    now = ScorerResult(
        name="lighting",
        measurements=[
            SegmentMeasurement(segment_id="s00001", values={"dark_fraction": dark, "lit": None})
        ],
        coverage=[_said("lit_tags", False), _said("solar_geometry", True)],
    )
    result = _pass(tmp_path, monkeypatch, [was], {"lighting": now})["lighting"]
    assert len(result.flags) == kept
    assert result.measurements[0].values == {"dark_fraction": dark, "lit": False}


@pytest.mark.parametrize("over_m,kept", [(2e-13, 0), (30.0, 1)], ids=["rounding", "30 m"])
def test_a_flag_that_only_touches_unread_ground_is_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, over_m: float, kept: int
) -> None:
    """Review #145: a first plan said "1 flag(s) from an earlier one", on 2e-13 m of ground."""
    lit = [
        SegmentMeasurement(segment_id="s00000", values={"dark_fraction": 1.0, "lit": None}),
        SegmentMeasurement(segment_id="s00001", values={"dark_fraction": 1.0, "lit": False}),
    ]
    said = [_said("lit_tags", True), _said("solar_geometry", True)]
    begins = segment_route(_route())[1].cum_start_m
    flag = _flag("lighting", "unlit_in_darkness", ground_m=((begins - over_m, begins + 40.0),))
    was = ScorerResult(name="lighting", flags=[flag], measurements=lit, coverage=said)
    now = ScorerResult(name="lighting", measurements=lit, coverage=said)
    result = _pass(tmp_path, monkeypatch, [was], {"lighting": now})["lighting"]
    assert len(result.flags) == kept


def test_heat_is_not_worked_out_with_the_shade_of_another_month(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dry-gap limits do see kept heat, because all it can do to them is shorten them."""
    seen: dict[str, set[str]] = {}

    def reads(name: str) -> Any:
        def scorer(*_: Any, prior: list[ScorerResult]) -> ScorerResult:
            seen[name] = {r.name for r in prior if r.measurements}
            return unavailable(name, "no forecast")

        return scorer

    was = [
        ScorerResult(name=name, measurements=[SegmentMeasurement(segment_id="s00001")])
        for name in ("sun_exposure", "heat_stress", "legality")
    ]
    now = {name: reads(name) for name in ("heat_stress", "resupply_schedule")}
    results = _pass(tmp_path, monkeypatch, was, now)
    assert results["sun_exposure"].kept
    assert "sun_exposure" not in seen["heat_stress"]
    assert "heat_stress" in seen["resupply_schedule"]


def test_a_crew_is_sent_at_the_new_hour(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The car park is where it was. The runner starts four hours later."""
    lot = PlanWaypoint(
        position=LatLon(lat=37.775, lon=-122.41),
        kind="crew",
        label="Lot",
        cum_dist_m=1000.0,
        scorer="crew_points",
        eta=AS_OF + timedelta(minutes=5),
        detail="open now",
    )
    values = {"cum_dist_m": 1000.0, "runner_eta": "06:05", "name": "Lot"}
    was = ScorerResult(
        name="crew_points",
        measurements=[SegmentMeasurement(segment_id="meet#00", values=values)],
        waypoints=[lot],
    )
    result = _pass(tmp_path, monkeypatch, [was], {}, AS_OF + timedelta(hours=4))["crew_points"]
    assert result.measurements[0].values["runner_eta"] == "10:05"
    assert result.waypoints[0].eta == AS_OF + timedelta(hours=4, minutes=5)
    assert result.waypoints[0].detail == "open now (as of 2026-03-01 06:00)"


@pytest.mark.parametrize("hard,status", [(True, "failed"), (False, "skipped")])
def test_an_old_answer_can_fail_a_check_and_cannot_pass_one(hard: bool, status: str) -> None:
    """Clear last month is not clear today, and shut last month has not been seen open."""
    flags = [_flag("closures", "closed_to_pedestrians", kind=FlagKind.HARD, tier=Tier.SAFETY)]
    result = ScorerResult(
        name="closures",
        flags=flags if hard else [],
        measurements=[SegmentMeasurement(segment_id="s00001")],
        coverage=[_said("closures", True, "city")],
        carried_from=AS_OF,
        not_renewed="no network",
    )
    from longrun.core.models.request import PlanRequest

    request = PlanRequest(mode="repair", date=AS_OF.date(), start_time=AS_OF.time())
    report = gpx_verify(_route(), request, results=[result])
    assert next(c for c in report.results if c.number == 6).status == status


def test_one_line_cut_in_other_places_loses_nothing() -> None:
    """Another ways layer splits the same line elsewhere, and it is the same ground."""
    route = _route()
    old = segment_route(route, way_ids=[1] * 7 + [2] * 34)
    new = segment_route(route)
    assert [s.cum_end_m for s in old] != [s.cum_end_m for s in new]
    was = ScorerResult(
        name="legality",
        flags=[_flag("legality", "motorway", s.id) for s in old],
        measurements=[SegmentMeasurement(segment_id=s.id) for s in old]
        + [SegmentMeasurement(segment_id="route")],
    )
    kept = carry(was, AS_OF, map_segments(route, old, route, new))
    assert len(kept.flags) == len(old)
    assert kept.measurements[-1].segment_id == "route"
    ids = [m.segment_id for m in kept.measurements]
    assert len(ids) == len(set(ids)) and set(ids[:-1]) <= {s.id for s in new}
    assert kept.regrounded is not None and not kept.regrounded.lost_anything
