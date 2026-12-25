"""Today is the day it is where the run is, on every surface that is not told one.

The clock here stands at 02:00 UTC on 2 March, which is still the evening of 1 March in Kansas
City. A server on UTC that read its own day would refresh "for tomorrow" for the 3rd.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from longrun import runtime
from longrun.cli.main import app as cli
from longrun.core.geo.gpx import normalize
from longrun.core.geo.solar import local_day
from longrun.core.models.geometry import LatLon, Route, Segment
from longrun.core.models.plan import Plan
from longrun.core.models.request import PlanRequest
from longrun.core.models.routing import Cue, CueSheet
from longrun.core.plan.versions import store_plan
from longrun.core.preferences.remarks import load_remarks
from longrun.core.preferences.standing import load_notes
from longrun.runtime import today_at

EVENING = datetime(2026, 3, 2, 2, 0, tzinfo=UTC)
THERE = date(2026, 3, 1)
KANSAS_CITY = LatLon(lat=39.0, lon=-94.6)


@pytest.fixture(autouse=True)
def _the_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime, "_now", lambda: EVENING)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    """A plan for 2 March, which has not come yet where it is run."""
    points = normalize([(39.0, -94.6 + i * 0.001, None) for i in range(4)])
    segments = [
        Segment(
            id=f"s{i:05d}",
            index=i,
            start_idx=i,
            end_idx=i + 1,
            cum_start_m=points[i].cum_dist_m,
            length_m=points[i + 1].cum_dist_m - points[i].cum_dist_m,
        )
        for i in range(len(points) - 1)
    ]
    plan = Plan(
        id="p1",
        request=PlanRequest(mode="repair", date=date(2026, 3, 2)),
        route=Route(id="r", points=points),
        segments=segments,
        cues=CueSheet(checked=True, cues=[Cue(cum_dist_m=50.0, manoeuvre="left")]),
    )
    target = tmp_path / "plans" / "p1" / "plan.json"
    store_plan(plan, target)
    return target


@pytest.fixture
def tools() -> dict[str, Any]:
    pytest.importorskip("mcp", reason="the `tools` extra is not installed")
    from longrun.tools.server import build_server

    return {tool.name: tool.fn for tool in build_server()._tool_manager.list_tools()}


@pytest.fixture
def web(path: Path) -> Iterator[Any]:
    pytest.importorskip("fastapi", reason="the `api` extra is not installed")
    from fastapi.testclient import TestClient

    from longrun.api.app import create_app
    from longrun.jobs.runner import JobRunner, JobStore

    runner = JobRunner(JobStore(path.parents[1] / "jobs"))
    with TestClient(create_app(runner, plans_dir=path.parents[1])) as made:
        yield made
    runner.shutdown()


@pytest.mark.parametrize(
    ("moment", "lat", "lon", "day"),
    [
        (EVENING, 39.0, -94.6, date(2026, 3, 1)),
        (EVENING, 51.5, -0.1, date(2026, 3, 2)),
        (datetime(2026, 3, 1, 21, 0, tzinfo=UTC), 35.7, 139.7, date(2026, 3, 2)),
        # 23:30 the night before the clocks go on, and half past midnight in summer time.
        (datetime(2026, 3, 8, 5, 30, tzinfo=UTC), 39.0, -94.6, date(2026, 3, 7)),
        (datetime(2026, 7, 2, 5, 30, tzinfo=UTC), 39.0, -94.6, date(2026, 7, 2)),
    ],
)
def test_the_day_at_a_place(moment: datetime, lat: float, lon: float, day: date) -> None:
    assert local_day(moment, lat, lon) == day


def test_with_no_place_it_is_this_machines_day() -> None:
    assert today_at() == EVENING.astimezone().date()
    assert today_at(KANSAS_CITY) == THERE


def test_tomorrow_in_the_chat_is_the_runners(path: Path, tools: dict[str, Any], web: Any) -> None:
    words = "refresh for tomorrow"
    (proposal,) = tools["read_reply"](str(path), words)["proposals"]
    assert proposal["date"] == "2026-03-02"
    (proposal,) = web.post("/api/plans/p1/messages", json={"text": words}).json()["proposals"]
    assert proposal["date"] == "2026-03-02"
    assert "2026-03-02" in CliRunner().invoke(cli, ["chat", str(path), words]).output


def test_a_run_that_has_not_come_yet_is_not_said_to_have_been_run(
    path: Path, tools: dict[str, Any], web: Any
) -> None:
    refused = CliRunner().invoke(cli, ["feedback", str(path), "--hills", "fewer"])
    assert refused.exit_code != 0 and "that run is on 2026-03-02" in refused.output
    said = tools["feedback"](plan_path=str(path), said={"hills": "fewer"}, confirmed=True)
    assert said["checked"] is False and "that run is on 2026-03-02" in said["reason"]

    url = "/api/plans/p1/feedback"
    assert web.get(url).json()["ran_on"] is None
    told = web.post(url, json={"said": [{"topic": "hills", "way": "fewer"}]})
    assert told.status_code == 422 and "that run is on 2026-03-02" in told.text

    CliRunner().invoke(cli, ["feedback", str(path), "--hills", "fewer", "--ran-on", "2026-03-01"])
    assert [r.said_on for r in load_remarks().remarks] == [THERE]


def test_a_place_note_is_dated_where_the_place_is(path: Path, tools: dict[str, Any]) -> None:
    run = CliRunner().invoke
    for where in (
        ["--at", "39,-94.6", "--radius", "20"],
        ["--area", "39,-94.6 39,-94.5 39.1,-94.5"],
        ["--plan", str(path), "--km", "0.1"],
    ):
        assert run(cli, ["notes", "add", "loose dog", *where]).exit_code == 0
    assert tools["place_notes"](note="gate", area=[[39.0, -94.6]], radius_m=25)["added"]
    assert [note.created for note in load_notes()] == [THERE] * 4


@pytest.mark.parametrize("tool", ["services_along", "cue_sheet", "alternatives"])
def test_a_line_with_no_day_is_read_for_today_where_it_is(
    path: Path, tools: dict[str, Any], tool: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from longrun.tools import base, resupply, routing, runnability

    asked: list[datetime] = []

    class Seen(Exception):
        pass

    @contextmanager
    def noted(settings: Any, route: Any, start_at: datetime, **_: Any) -> Iterator[Any]:
        asked.append(start_at)
        raise Seen
        yield SimpleNamespace()

    for module in (base, resupply, runnability):
        monkeypatch.setattr(module, "scoring_context", noted)
    line = Plan.model_validate_json(path.read_text(encoding="utf-8")).route
    gpx = tmp_path / "line.gpx"
    points = "".join(f'<trkpt lat="{p.lat}" lon="{p.lon}"/>' for p in line.points)
    head = '<gpx version="1.1" creator="t" xmlns="http://www.topografix.com/GPX/1/1">'
    gpx.write_text(f"{head}<trk><trkseg>{points}</trkseg></trk></gpx>", encoding="utf-8")
    with pytest.raises(Seen):
        if tool == "services_along":
            tools[tool](str(gpx))
        elif tool == "cue_sheet":
            tools[tool](path=str(path))
        else:
            routing._staying_off(base.ToolSettings.from_env(), str(gpx), ["Main Street"])
    assert [each.date() for each in asked] == [THERE]
