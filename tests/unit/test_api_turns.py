"""Changes to one plan take turns, whoever sends them (scope 4.4, 10.3).

`POST /start` then `POST /lock` ran side by side on one plan: the lock was there for three
seconds, the start job wrote back the plan it had read before it, and both said complete. The
page sends one change at a time; a second tab and a script do not.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi", reason="the `api` extra is not installed")
pytest.importorskip("mcp", reason="the `tools` extra is not installed")

from fastapi.testclient import TestClient
from tests.unit.test_library import _finished
from tests.unit.test_refresh_settings import _read, path

from longrun.api.app import create_app
from longrun.core.models.geometry import Route
from longrun.core.plan import refresh as refreshing
from longrun.core.plan.versions import store_plan
from longrun.jobs.runner import JobRunner, JobStore

__all__ = ["path"]


@pytest.fixture
def runner(path: Path) -> Iterator[JobRunner]:
    with JobRunner(JobStore(path.parents[1] / "jobs"), max_workers=4) as started:
        yield started


@pytest.fixture
def client(runner: JobRunner, path: Path) -> Iterator[Any]:
    with TestClient(create_app(runner, plans_dir=path.parents[1])) as made:
        yield made


@pytest.fixture
def second_sent(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Every re-score has read its plan, and stands there until the second change is in."""
    sent = threading.Event()
    rescore = refreshing.rescore_plan

    def slow(*args: Any, **kwargs: Any) -> Any:
        sent.wait(5)
        return rescore(*args, **kwargs)

    monkeypatch.setattr(refreshing, "rescore_plan", slow)
    return sent


def _both(client: Any, sent: threading.Event, *asked: tuple[str, dict[str, Any]]) -> list[str]:
    replies = [client.post(f"/api/plans/p1/{tail}", json=body) for tail, body in asked]
    # Long enough for a change that does not wait its turn to have been written and lost.
    timer = threading.Timer(1.0, sent.set)
    timer.start()
    return [_finished(client, reply)["status"] for reply in replies]


LOCK = ("lock", {"start_m": 100, "end_m": 600})


def test_a_lock_sent_while_the_start_moves_is_kept(
    client: Any, path: Path, second_sent: threading.Event
) -> None:
    done = _both(client, second_sent, ("start", {"at": "09:00"}), LOCK)
    assert done == ["complete", "complete"]
    plan = _read(path)
    assert [(lock.start_m, lock.end_m) for lock in plan.request.locked] == [(100, 600)]
    assert f"{plan.etas[0]:%H:%M}" == "09:00"


@pytest.mark.parametrize("start_first", [True, False])
def test_a_start_and_a_refresh_both_happen(
    client: Any, path: Path, second_sent: threading.Event, start_first: bool
) -> None:
    asked = [("start", {"at": "09:00"}), ("refresh", {"date": "2026-09-05"})]
    done = _both(client, second_sent, *(asked if start_first else asked[::-1]))
    assert done == ["complete", "complete"]
    assert f"{_read(path).etas[0]:%Y-%m-%d %H:%M}" == "2026-09-05 09:00"


def test_no_edit_of_several_is_lost(client: Any, path: Path) -> None:
    replies = [
        client.post("/api/plans/p1/lock", json={"start_m": 100 * i, "end_m": 100 * i + 50})
        for i in range(1, 9)
    ]
    assert {_finished(client, reply)["status"] for reply in replies} == {"complete"}
    assert len(_read(path).request.locked) == 8


@pytest.mark.parametrize("edit", ["lock", "unlock", "choose"])
def test_a_stretch_of_a_line_redrawn_meanwhile_is_refused_and_not_misplaced(
    client: Any, runner: JobRunner, path: Path, edit: str
) -> None:
    """Its turn comes after the redraw, and the metres it names are other ground by then."""
    drawn = threading.Event()

    def redraw(report: Any) -> Any:
        drawn.wait(10)
        plan = _read(path)
        points = [p.model_copy(update={"lon": p.lon + 0.01}) for p in plan.route.points]
        store_plan(plan.model_copy(update={"route": Route(id="r", points=points)}), path)
        from longrun.api.app import _receipt

        return _receipt("p1", plan)

    runner.submit(redraw, changes=str(path))
    body: dict[str, Any] = {"start_m": 100, "end_m": 600}
    if edit == "choose":
        body["alternative"] = ["37.77,-122.41", "37.78,-122.41"]
    reply = client.post(f"/api/plans/p1/{edit}", json=body)
    drawn.set()
    view = _finished(client, reply)
    assert view["status"] == "failed"
    assert "redrawn while this waited" in view["events"][-1]["message"]
    assert _read(path).request.locked == []
