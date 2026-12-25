"""Plans as jobs: progress, failure, and coming back to a job in another process.

Scope 4.2's bet, tested where it is actually risky: the part that crosses a boundary - a
scratchpad written by one worker and read by another. A job ends complete or failed; the
pause scope 4.2 also designed went with ADR 0067, so nothing here waits on a person.

The runner is always shut down. `conftest._block_network` patches `socket.connect` and
restores it at teardown, so a worker that outlives its test runs with the network
unblocked - which would make a later failure look like a flake in whatever ran next.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest

from longrun.core.models.request import PlanRequest
from longrun.core.plan.scratchpad import Scratchpad
from longrun.jobs.runner import JobRunner, JobStore, Reporter


def _pad(job_id: str | None = None, status: str = "complete") -> Scratchpad:
    return Scratchpad(
        plan_id="p1",
        job_id=job_id,
        request=PlanRequest(mode="repair", date=date(2026, 3, 15)),
        status=status,  # type: ignore[arg-type]
    )


@pytest.fixture
def runner(tmp_path: Path):  # type: ignore[no-untyped-def]
    with JobRunner(JobStore(tmp_path / "jobs")) as started:
        yield started


def test_a_job_runs_and_is_waited_on(runner: JobRunner) -> None:
    job_id = runner.submit(lambda report: _pad())

    pad = runner.wait(job_id, timeout=10)

    assert pad.status == "complete"
    assert runner.status(job_id) == "complete"


def test_progress_is_reported_in_order(runner: JobRunner) -> None:
    """Scope 4.4: "async jobs with progress events". A job that only says whether it is
    finished is a job nobody can watch."""

    def work(report: Reporter) -> Scratchpad:
        report("scoring round 1")
        report("scoring round 2")
        return _pad()

    job_id = runner.submit(work)
    runner.wait(job_id, timeout=10)

    kinds = [event.kind for event in runner.events(job_id)]
    messages = [event.message for event in runner.events(job_id)]
    assert kinds == ["started", "progress", "progress", "complete"]
    assert messages[1:3] == ["scoring round 1", "scoring round 2"]


def test_a_job_that_raises_is_a_state_and_not_a_crash(runner: JobRunner) -> None:
    """And the event names the exception type, because "failed" alone is not actionable -
    the rule `unavailable` applies to a missing data source, applied to a worker."""

    def work(report: Reporter) -> Scratchpad:
        raise RuntimeError("the router went away")

    job_id = runner.submit(work)
    with pytest.raises(RuntimeError):
        runner.wait(job_id, timeout=10)

    assert runner.status(job_id) == "failed"
    assert runner.events(job_id)[-1].kind == "failed"
    assert "RuntimeError: the router went away" in runner.events(job_id)[-1].message


def test_a_finished_job_is_stored_where_another_process_can_find_it(
    runner: JobRunner, tmp_path: Path
) -> None:
    """Scope 4.2: a job's state is a persisted scratchpad, and "persisted" has to mean on
    disk or the claim is empty - a server restarted mid-plan still answers for it."""
    job_id = runner.submit(lambda report: _pad())
    runner.wait(job_id, timeout=10)

    assert runner.status(job_id) == "complete"
    assert runner.events(job_id)[-1].kind == "complete"

    # Read back through a *different* store object, which is the closest a test gets to a
    # different process without being one.
    reread = JobStore(tmp_path / "jobs").load(job_id)
    assert reread.status == "complete"
    assert reread.job_id == job_id


def test_a_job_id_is_stamped_onto_what_is_stored(runner: JobRunner, tmp_path: Path) -> None:
    """Otherwise the file on disk cannot say which job wrote it, and `JobStore.ids()`
    returns names nothing can be matched back to."""
    job_id = runner.submit(lambda report: _pad())
    runner.wait(job_id, timeout=10)

    assert JobStore(tmp_path / "jobs").ids() == [job_id]


def test_a_scratchpad_with_no_job_id_is_refused_rather_than_filed_under_none(
    tmp_path: Path,
) -> None:
    store = JobStore(tmp_path / "jobs")
    with pytest.raises(ValueError, match="job_id"):
        store.save(_pad())


def test_asking_about_a_job_that_does_not_exist_says_so(runner: JobRunner) -> None:
    with pytest.raises(KeyError, match="no such job"):
        runner.status("nope")


def test_two_jobs_run_without_sharing_anything(runner: JobRunner) -> None:
    """Concurrency belongs *between* jobs. Within one, candidates are sequential, because
    `Budget.spend_api_call` is load-add-store and `SqliteCache` shares one connection."""
    first = runner.submit(lambda report: _pad())
    second = runner.submit(lambda report: _pad())

    assert runner.wait(first, timeout=10).status == "complete"
    assert runner.wait(second, timeout=10).status == "complete"
    assert first != second
    assert sorted(runner.ids()) == sorted([first, second])


def test_jobs_that_change_one_thing_take_turns_in_the_order_they_came(runner: JobRunner) -> None:
    """Three edits read one plan, worked on it at once and wrote it back whole: the last to
    finish was the only one anybody could see."""
    held = ["as it was"]
    let_go = threading.Event()

    def change(what: str, first: bool = False) -> Callable[[Reporter], Scratchpad]:
        def work(report: Reporter) -> Scratchpad:
            read = held[-1]
            if first:
                assert let_go.wait(10)
            held.append(f"{read}, {what}")
            return _pad()

        return work

    one = runner.submit(change("one", first=True), changes="plan")
    two = runner.submit(change("two"), changes="plan")
    three = runner.submit(change("three"), changes="plan")
    # The one that waits holds no worker: with two of them, another plan's edit still runs.
    other = runner.submit(lambda report: _pad(), changes="another plan")
    assert runner.wait(other, timeout=10).status == "complete"
    assert runner.status(two) == runner.status(three) == "running"
    let_go.set()
    runner.wait(three, timeout=10)
    assert held[-1] == "as it was, one, two, three"
    assert runner.status(one) == "complete"
    assert "waiting" in runner.events(two)[0].message


def test_a_change_that_fails_lets_the_next_one_run(runner: JobRunner) -> None:
    def fails(report: Reporter) -> Scratchpad:
        raise RuntimeError("the router went away")

    first = runner.submit(fails, changes="plan")
    second = runner.submit(lambda report: _pad(), changes="plan")
    assert runner.wait(second, timeout=10).status == "complete"
    assert runner.status(first) == "failed"


def test_a_change_still_waiting_is_done_before_the_runner_stops(tmp_path: Path) -> None:
    started = JobRunner(JobStore(tmp_path / "jobs"))
    jobs = [started.submit(lambda report: _pad(), changes="plan") for _ in range(5)]
    started.shutdown()
    assert [started.status(job) for job in jobs] == ["complete"] * 5
