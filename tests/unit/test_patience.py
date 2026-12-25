"""A host that hangs may not cost a plan its other answers (scope 6.4, ADR 0090)."""

from __future__ import annotations

import httpx
import pytest

from longrun.core.data import patience
from longrun.core.data.patience import ENOUGH_S, SHORT_S, HostSilent, waiting
from longrun.core.models.context import Budget


class _Clock:
    """Time that passes only when a request hangs."""

    now = 0.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(patience, "time", clock)
    return clock


def _hang(budget: Budget, url: str, clock: _Clock, usual_s: float = 20.0) -> float:
    asked: list[float] = []
    with (
        pytest.raises(httpx.ReadTimeout),
        waiting(budget, url, usual_s) as given,
    ):
        asked.append(given)
        clock.now += given
        raise httpx.ReadTimeout("hung")
    return asked[0]


def test_a_host_that_hangs_twice_is_not_asked_again(clock: _Clock) -> None:
    budget = Budget()
    for tile in ("1", "2"):
        _hang(budget, f"https://maps.example/{tile}", clock, usual_s=10.0)
    with (
        pytest.raises(HostSilent, match=r"maps\.example stopped answering"),
        waiting(budget, "https://maps.example/3", 10.0),
    ):
        pass
    with waiting(budget, "https://other.example/1", 10.0) as given:
        assert given == 10.0, "another host is another host"


def test_a_plan_that_has_lost_enough_waits_briefly_and_once(clock: _Clock) -> None:
    budget = Budget()
    _hang(budget, "https://a.example/", clock)
    _hang(budget, "https://b.example/", clock)
    assert budget.hung_s >= ENOUGH_S
    assert _hang(budget, "https://c.example/", clock) == SHORT_S
    for host in ("a", "b", "c"):
        with pytest.raises(HostSilent), waiting(budget, f"https://{host}.example/", 20.0):
            pass


def test_an_answer_and_a_refusal_cost_a_host_nothing(clock: _Clock) -> None:
    budget = Budget()
    for _ in range(5):
        with waiting(budget, "https://a.example/", 20.0):
            pass
        with pytest.raises(httpx.ConnectError), waiting(budget, "https://a.example/", 20.0):
            raise httpx.ConnectError("refused")
    assert not budget.hangs and budget.hung_s == 0.0


def test_no_request_is_given_longer_than_the_plan_has_left() -> None:
    budget = Budget(latency_budget_s=180.0)
    budget.started_at -= 172.0
    with waiting(budget, "https://a.example/", 20.0) as given:
        assert 1.0 <= given <= 8.0
