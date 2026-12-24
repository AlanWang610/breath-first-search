"""A golden's result does not depend on how fast the machine is.

No route is run here: the clock is moved by backdating a budget's start.
"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from tests.golden import harness

from longrun.core.models.context import Budget, DeadlineExceeded
from longrun.runtime import PLAN_LATENCY_BUDGET_S


def _running_for(seconds: float) -> Budget:
    return Budget(latency_budget_s=PLAN_LATENCY_BUDGET_S, started_at=time.perf_counter() - seconds)


def test_a_slow_machine_does_not_cut_a_golden_short_and_a_real_plan_still_stops() -> None:
    with harness.patient_deadline():
        _running_for(PLAN_LATENCY_BUDGET_S + 2).check_deadline()
        with pytest.raises(DeadlineExceeded):
            _running_for(harness.GOLDEN_LATENCY_BUDGET_S + 1).check_deadline()

    with pytest.raises(DeadlineExceeded):
        _running_for(PLAN_LATENCY_BUDGET_S + 2).check_deadline()


def test_every_golden_is_run_under_the_longer_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[bool] = []

    class _Runner:
        def invoke(self, *args: Any, **kwargs: Any) -> Any:
            _running_for(PLAN_LATENCY_BUDGET_S + 2).check_deadline()
            checked.append(True)
            return SimpleNamespace(exit_code=1, output="", exception=None)

    monkeypatch.setattr(harness, "CliRunner", _Runner)
    name = harness.route_names()[0]
    with pytest.raises(harness.GoldenError):
        harness.run(harness.ROUTES_DIR / name, tmp_path / "out")
    assert checked == [True]
