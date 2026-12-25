"""Answers fetched several at a time, before the loop that asks for them (ADR 0090)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from longrun.core.data.cache import (
    AHEAD_AT_ONCE,
    Ahead,
    CacheMiss,
    SqliteCache,
    answer,
    fetch_ahead,
)

DAY = "2026-09-12"


def _never() -> Any:
    raise AssertionError("asked again")


def test_requests_are_in_flight_together() -> None:
    """Sites asked one after another were a sixth of a 110 km plan."""
    together = threading.Barrier(AHEAD_AT_ONCE, timeout=20)

    def call() -> Any:
        together.wait()  # returns only once this many requests are open at the same moment
        return {"ok": True}

    with SqliteCache() as cache:
        wanted = [Ahead("tool", {"site": n}, DAY, call) for n in range(AHEAD_AT_ONCE)]
        assert fetch_ahead(cache, wanted, lambda: None) == {}
        for n in range(AHEAD_AT_ONCE):
            assert answer(cache, {}, "tool", {"site": n}, DAY, _never) == {"ok": True}


def test_a_failure_is_raised_where_it_is_asked_for_and_not_tried_twice() -> None:
    def refuse() -> Any:
        raise TimeoutError("slow")

    with SqliteCache() as cache:
        wanted = [
            Ahead("tool", {"site": 0}, DAY, refuse),
            Ahead("tool", {"site": 1}, DAY, lambda: {"ok": True}),
        ]
        failed = fetch_ahead(cache, wanted, lambda: None)
        with pytest.raises(TimeoutError, match="slow"):
            answer(cache, failed, "tool", {"site": 0}, DAY, _never)
        assert answer(cache, failed, "tool", {"site": 1}, DAY, _never) == {"ok": True}


def test_what_is_held_or_asked_for_twice_is_requested_once() -> None:
    spent: list[int] = []
    with SqliteCache() as cache:
        one = Ahead("tool", {"site": 0}, DAY, lambda: {"ok": True})
        fetch_ahead(cache, [one, one], lambda: spent.append(1))
        fetch_ahead(cache, [one], lambda: spent.append(1))
    assert len(spent) == 1


def test_a_spent_budget_stops_the_asking() -> None:
    asked: list[int] = []
    left = [2]

    def spend() -> None:
        if not left[0]:
            raise RuntimeError("the call budget is spent")
        left[0] -= 1

    def call(n: int) -> Any:
        asked.append(n)
        return {}

    with SqliteCache() as cache:
        wanted = [Ahead("tool", {"n": n}, DAY, lambda n=n: call(n)) for n in range(5)]
        assert fetch_ahead(cache, wanted, spend) == {}
    assert sorted(asked) == [0, 1]


def test_a_replay_asks_nobody_and_the_miss_is_still_loud(tmp_path: Path) -> None:
    path = tmp_path / "cassette.sqlite"
    SqliteCache(path).close()
    with SqliteCache(path, offline=True) as cache:
        failed = fetch_ahead(cache, [Ahead("tool", {"n": 0}, DAY, _never)], _never)
        assert failed == {}
        with pytest.raises(CacheMiss):
            answer(cache, failed, "tool", {"n": 0}, DAY, _never)


def test_the_logged_times_add_up_to_the_wait() -> None:
    """Six requests of a fifth of a second together took a fifth of a second, not 1.2 s."""

    def call() -> Any:
        time.sleep(0.2)
        return {"ok": True}

    with SqliteCache() as cache:
        began = time.perf_counter()
        fetch_ahead(cache, [Ahead("tool", {"n": n}, DAY, call) for n in range(6)], lambda: None)
        waited = time.perf_counter() - began
        logged = sum(each.elapsed_s for each in cache.calls)
    assert logged <= waited * 1.05
