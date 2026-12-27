"""A refresh applies the runner's floors, preferences and notes as they stand (scope 6.3, 7.8).

Traffic stress and crossings do not change with the date, so a refresh carries them, and it
carried them past a floor raised since: `profile floor lts_hard 1` answered "now 1 on every
plan" and the refreshed plan had no such flag and did not say so. Each setting is tried through
each of the three doors a refresh has.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi", reason="the `api` extra is not installed")
pytest.importorskip("mcp", reason="the `tools` extra is not installed")

from fastapi.testclient import TestClient
from shapely.geometry import Point
from tests.unit.test_library import _finished
from tests.unit.test_scorers import _crossing_way, _ctx, _route, _write_points, _write_ways
from typer.testing import CliRunner

from longrun.api.app import create_app
from longrun.cli.main import app as cli
from longrun.core.data.cache import SqliteCache
from longrun.core.models.geometry import LatLon
from longrun.core.models.measurement import FlagKind
from longrun.core.models.plan import Manifest, Plan
from longrun.core.models.request import PlanRequest
from longrun.core.plan.pipeline import build_plan, score_once
from longrun.core.plan.versions import store_plan
from longrun.core.preferences.standing import add_note, raise_floor, remove_note
from longrun.core.preferences.store import load_profile, save_entry, state_entry
from longrun.core.scorers.freshness import TIME_INDEPENDENT
from longrun.jobs.runner import JobRunner, JobStore

START = datetime(2026, 9, 4, 7, 0)
Refresh = Callable[[], str]


@pytest.fixture
def path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A plan along a quiet street that crosses a 35 km/h road with no signal."""
    root = tmp_path / "layers"
    root.mkdir()
    route = _route(12)
    ids = [1] * 12
    across = (2, {"highway": "primary", "maxspeed": "35"}, _crossing_way(route, 6))
    street = {1: {"highway": "residential", "maxspeed": "25 mph", "surface": "asphalt"}}
    _write_ways(root, route, ids, street, [across])
    _write_points(root, [{"kind": "stop"}], [Point(0.0, 0.0)])
    monkeypatch.setenv("LONGRUN_FIXTURES", str(root))
    monkeypatch.setenv("LONGRUN_OFFLINE", "1")

    request = PlanRequest(mode="repair", date=START.date(), start_time=START.time())
    manifest = Manifest()
    scored = score_once(route, request, _ctx(root), start_at=START, manifest=manifest)
    plan = build_plan(
        scored, request, profile=load_profile(), coverage=scored.coverage, manifest=manifest
    )
    target = tmp_path / "plans" / "p1" / "plan.json"
    store_plan(plan.model_copy(update={"id": "p1"}), target)
    return target


@pytest.fixture(params=["cli", "api", "mcp"])
def refresh(request: pytest.FixtureRequest, path: Path) -> Refresh:
    def by_shell() -> str:
        said = CliRunner().invoke(
            cli,
            [
                "refresh",
                str(path),
                "--date",
                "2026-09-05",
                "--fixtures",
                str(path.parents[2] / "layers"),
            ],
        )
        assert said.exit_code == 0, said.output
        return said.output

    def by_api() -> str:
        runner = JobRunner(JobStore(path.parents[1] / "jobs"))
        with TestClient(create_app(runner, plans_dir=path.parents[1])) as client:
            asked = {"date": "2026-09-05", "start": "07:00"}
            view = _finished(client, client.post("/api/plans/p1/refresh", json=asked))
        runner.shutdown()
        assert view["status"] == "complete", view
        return "\n".join(event["message"] for event in view["events"])

    def by_mcp() -> str:
        from longrun.tools.server import build_server

        tools = {tool.name: tool.fn for tool in build_server()._tool_manager.list_tools()}
        out: dict[str, Any] = tools["refresh_plan"](str(path), "2026-09-05", write=True)
        return "\n".join(out["changed"])

    return {"cli": by_shell, "api": by_api, "mcp": by_mcp}[request.param]


def _read(path: Path) -> Plan:
    return Plan.model_validate_json(path.read_text(encoding="utf-8"))


def _flags(path: Path, scorer: str, kind: FlagKind = FlagKind.HARD) -> list[str]:
    result = next(r for r in _read(path).results if r.name == scorer)
    return [flag.reason_code for flag in result.flags if flag.kind == kind]


def _carried(path: Path) -> set[str]:
    return {result.name for result in _read(path).results if result.carried_from is not None}


def test_nothing_changed_and_all_that_was_carried_still_is(path: Path, refresh: Refresh) -> None:
    said = refresh()
    assert _carried(path) == TIME_INDEPENDENT
    assert "your floor" not in said and "preference changed" not in said


def test_what_has_news_is_asked_for_again(
    path: Path, refresh: Refresh, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[bool] = []
    monkeypatch.setattr(SqliteCache, "ask_again", lambda self: asked.append(True))
    refresh()
    assert asked == [True]


def test_a_raised_stress_floor_is_applied_and_said(path: Path, refresh: Refresh) -> None:
    assert _flags(path, "segment_hostility") == []
    raise_floor("lts_hard", 1)
    said = refresh()
    assert _flags(path, "segment_hostility"), "the floor was not applied"
    assert "segment_hostility: re-scored, your floor lts_hard is 1 now, not 4" in said
    assert _carried(path) == TIME_INDEPENDENT - {"segment_hostility"}

    # Judged by today's floor now, so there is nothing to apply the next time.
    assert "your floor" not in refresh()
    assert _carried(path) == TIME_INDEPENDENT
    assert _flags(path, "segment_hostility")


def test_a_raised_crossing_floor_is_applied_and_said(path: Path, refresh: Refresh) -> None:
    assert _flags(path, "crossings") == []
    raise_floor("crossing_hard_speed_kph", 30.0)
    said = refresh()
    assert _flags(path, "crossings"), "the floor was not applied"
    assert "crossings: re-scored, your floor crossing_hard_speed_kph is 30 now, not 40" in said


def test_a_note_is_applied_when_written_and_when_taken_back(path: Path, refresh: Refresh) -> None:
    at = _read(path).route.points[6]
    middle = LatLon(lat=at.lat, lon=at.lon)
    note = add_note("loose dog", area=[middle], radius_m=80.0)
    said = refresh()
    assert "place_note" in _flags(path, "segment_hostility", FlagKind.SOFT)
    assert "your place notes changed" in said

    remove_note(note.id)
    refresh()
    assert "place_note" not in _flags(path, "segment_hostility", FlagKind.SOFT)


def test_a_stated_preference_is_applied_and_said(path: Path, refresh: Refresh) -> None:
    assert _flags(path, "surface_profile", FlagKind.SOFT) == []
    profile = state_entry(load_profile(), "surface", "dirt", weight=1.0, on=START.date())
    save_entry("surface", profile.surface)
    said = refresh()
    assert _flags(path, "surface_profile", FlagKind.SOFT)
    assert "surface_profile: re-scored, your surface preference changed" in said
    assert _read(path).profile.surface.value == "dirt"


def test_what_a_plan_asked_for_itself_outlives_a_refresh(path: Path, refresh: Refresh) -> None:
    stored = _read(path)
    asked = stored.request.model_copy(update={"overrides": {"traffic_tolerance": 1}})
    store_plan(stored.model_copy(update={"request": asked}), path)
    save_entry("surface", state_entry(load_profile(), "surface", "dirt", on=START.date()).surface)
    refresh()
    assert _read(path).profile.traffic_tolerance.value == 1
    assert _read(path).profile.surface.value == "dirt"


def test_a_plan_with_no_saved_profile_behind_it_keeps_its_own(path: Path, refresh: Refresh) -> None:
    stored = _read(path)
    own = state_entry(stored.profile, "traffic_tolerance", 1, on=START.date())
    store_plan(stored.model_copy(update={"profile": own}), path)
    refresh()
    assert _read(path).profile.traffic_tolerance.value == 1


def test_a_floor_that_could_not_be_applied_is_said_and_is_due_again(
    path: Path, refresh: Refresh, monkeypatch: pytest.MonkeyPatch
) -> None:
    layers = path.parents[2] / "layers"
    (layers / "ways.gpkg").rename(layers / "ways.away")
    raise_floor("lts_hard", 1)
    said = refresh()
    assert "NOT applied here" in said
    (layers / "ways.away").rename(layers / "ways.gpkg")
    refresh()
    assert _flags(path, "segment_hostility")


def test_a_plan_stored_before_results_said_gets_a_raised_floor(
    path: Path, refresh: Refresh
) -> None:
    stored = _read(path)
    old = [result.model_copy(update={"judged_by": {}}) for result in stored.results]
    store_plan(stored.model_copy(update={"results": old}), path)
    refresh()
    assert _carried(path) == TIME_INDEPENDENT
    raise_floor("lts_hard", 1)
    refresh()
    assert _flags(path, "segment_hostility")
