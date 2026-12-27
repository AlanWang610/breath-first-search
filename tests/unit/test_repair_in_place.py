"""A repaired plan is repaired again where it is stored (scope 6.1, 10.3, ADR 0144).

On the page a point dragged on a line the runner brought was stored and nothing went by it: the
API had `/reroute`, which refuses such a plan, and the way on was a shell.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_planning import DAY, Engine, _gpx, engine
from tests.unit.test_via_in_repair import ASKED, SAID, _passes, _read, _shell, _tools

from longrun.core.geo.gpx import gpx_read, off_line_m
from longrun.core.plan.avoided import THROUGH_SAID
from longrun.core.plan.versions import list_versions

pytest.importorskip("fastapi", reason="the api extra is not installed")
from fastapi.testclient import TestClient  # noqa: E402

from longrun.api.app import create_app  # noqa: E402
from longrun.jobs.runner import JobRunner, JobStore  # noqa: E402

__all__ = ["engine"]


class Page:
    """The API over one plan, `mine`, and what its last job said."""

    def __init__(self, plans: Path) -> None:
        self.jobs = JobRunner(JobStore(plans / "jobs"))
        self.client = TestClient(create_app(self.jobs, plans_dir=plans))
        self.path = plans / "mine" / "plan.json"
        self.said: list[str] = []

    def send(self, gesture: str, **body: Any) -> str:
        """Post one gesture, wait for its job, and answer how it ended."""
        started = self.client.post(f"/api/plans/mine/{gesture}", json=body)
        assert started.status_code == 202, started.text
        job_id = started.json()["job_id"]
        self.jobs._job(job_id).future.exception(timeout=60)
        view = self.client.get(f"/api/jobs/{job_id}").json()
        self.said = [event["message"] for event in view["events"]]
        assert view["status"] == "failed" or view["plan_id"] == "mine"
        return str(view["status"])

    def refused(self, gesture: str, **body: Any) -> str:
        answer = self.client.post(f"/api/plans/mine/{gesture}", json=body)
        assert answer.status_code == 422, answer.text
        return str(answer.json()["detail"])


@pytest.fixture
def page(engine: type[Engine], tmp_path: Path) -> Iterator[Page]:
    made = Page(tmp_path / "plans")
    yield made
    made.jobs.shutdown()


def _brought(page: Page, tmp_path: Path, *more: str) -> None:
    fixed = ["--date", DAY, "--fixtures", str(tmp_path / "empty"), "--score-only"]
    _shell("repair", str(_gpx(tmp_path)), *fixed, "--out", str(page.path.parent), *more)


def _area(lat: float, lon: float, half: float) -> dict[str, Any]:
    ring = [(-1, -1), (1, -1), (1, 1), (-1, 1), (-1, -1)]
    corners = [[lon + x * half, lat + y * half] for x, y in ring]
    return {"type": "Polygon", "coordinates": [corners]}


def test_a_dragged_point_is_gone_by_and_the_plan_is_the_same_plan(
    page: Page, tmp_path: Path
) -> None:
    _brought(page, tmp_path, "--set", "sun.hot=-1", "--target-km", "4-8")
    was = _read(page.path)
    assert page.send("via", at=SAID) == "complete"
    assert "Repair on the page" in page.said[-2] and not _passes(_read(page.path))

    assert page.send("repair") == "complete"
    now = _read(page.path)
    assert _passes(now) and now.id == was.id
    assert now.request == was.request.model_copy(update={"via": [ASKED]})
    assert now.etas[0] == was.etas[0]
    assert any(line.startswith("line: ") for line in page.said), page.said
    # The point and the repair each left the plan before it, and every file is of the new line.
    assert [v.current for v in list_versions(page.path)] == [False, False, True]
    served = tmp_path / "served.gpx"
    served.write_bytes(page.client.get("/api/plans/mine/export/gpx").content)
    for course in (served, page.path.with_name("course.gpx")):
        assert off_line_m(gpx_read(course).points, ASKED.lat, ASKED.lon) < 5
    # What it brought is told where the page tells such things.
    assert any("the line goes by via point 1" in note for note in now.manifest.degradation)


def test_a_drawn_area_is_left(page: Page, tmp_path: Path) -> None:
    _brought(page, tmp_path)
    middle = _read(page.path).route.points
    at = middle[len(middle) // 2]
    # The router of these tests goes 60 m wide of any area.
    page.send("avoid", polygon=_area(at.lat, at.lon, 0.0002))
    assert "takes it off the area" in page.said[-2]
    assert any(THROUGH_SAID in w for w in _read(page.path).warnings), _read(page.path).warnings
    assert page.send("repair") == "complete"
    now = _read(page.path)
    assert off_line_m(now.route.points, at.lat, at.lon) > 25
    assert not any(THROUGH_SAID in w for w in now.warnings), now.warnings


def test_a_locked_stretch_stays_and_the_point_beside_it_says_why(
    page: Page, tmp_path: Path
) -> None:
    _brought(page, tmp_path)
    was = _read(page.path)
    page.send("lock", start_m=0, end_m=was.route.length_m)
    page.send("via", at=SAID)
    assert page.send("repair") == "complete"
    now = _read(page.path)
    assert [(p.lat, p.lon) for p in now.route.points] == [(p.lat, p.lon) for p in was.route.points]
    assert [lock.source for lock in now.request.locked] == ["user"]
    [said] = [w for w in now.warnings if "misses via point 1" in w]
    assert "locked" in said


def test_the_hour_the_runner_moved_the_start_to_is_kept(page: Page, tmp_path: Path) -> None:
    """A repair from a shell chooses in the window again. Here the page shows an hour, and nothing
    that was pressed was about it."""
    _brought(page, tmp_path, "--start-window", "06:00-10:00")
    chosen = _read(page.path).etas[0]
    other = "09:30" if chosen.hour < 9 else "06:30"
    page.send("start", at=other)
    page.send("via", at=SAID)
    assert page.send("repair") == "complete"
    now = _read(page.path)
    assert _passes(now) and now.etas[0].strftime("%H:%M") == other
    assert now.request.start_window is not None and now.request.start_time is None


def test_each_step_refuses_the_others_plan_and_names_the_other(page: Page, tmp_path: Path) -> None:
    _brought(page, tmp_path)
    assert "/repair" in page.refused("reroute")
    assert "1 to 10 minutes, not 20" in str(
        page.client.post("/api/plans/mine/repair", json={"minutes": 20}).json()
    )

    drawn = json.loads(page.path.read_text(encoding="utf-8"))
    for end, point in (("start", 0), ("end", -1)):
        at = drawn["route"]["points"][point]
        drawn["request"][end] = {"lat": at["lat"], "lon": at["lon"]}
    page.path.write_text(json.dumps(drawn), encoding="utf-8")
    assert "/reroute" in page.refused("repair")
    assert page.client.post("/api/plans/nope/repair", json={}).status_code == 404


def test_a_router_that_is_down_leaves_the_plan_as_it_was(
    page: Page, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _brought(page, tmp_path)
    page.send("via", at=SAID)
    before = page.path.read_bytes()
    monkeypatch.setattr("longrun.planning._answers", lambda url: False)
    assert page.send("repair") == "failed"
    assert "no router answers at " in page.said[-1]
    assert page.path.read_bytes() == before


def test_a_repair_that_ran_out_of_time_is_not_written_over_the_plan(
    page: Page, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.core.plan import refresh

    _brought(page, tmp_path)
    before = page.path.read_bytes()
    stored = _read(page.path)
    monkeypatch.setattr(
        refresh, "unreached", lambda plan: set() if plan == stored else {"closures"}
    )
    assert page.send("repair") == "failed"
    assert "ran out of time before closures" in page.said[-1]
    assert page.path.read_bytes() == before


def test_a_redraw_of_a_line_of_ones_own_names_the_repair(page: Page, tmp_path: Path) -> None:
    from tests.unit.test_planning import runner

    from longrun.cli.main import app

    _brought(page, tmp_path)
    shell = runner.invoke(app, ["edit", "reroute", str(page.path)])
    tool = _tools()["edit_plan"](plan_path=str(page.path), operation="reroute")
    assert shell.exit_code == 2 and not tool["checked"]
    assert f"longrun repair {page.path} --out DIR" in shell.output
    assert "longrun repair" in tool["reason"]
