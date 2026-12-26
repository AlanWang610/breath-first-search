"""What a plan keeps so that it can be made again offline: `core.data.replay` (ADR 0116)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from longrun.adapters.base import describe
from longrun.adapters.http import FeedRefused
from longrun.core.data.cache import CacheMiss, SqliteCache, fetch
from longrun.core.data.offline import dated, given_when
from longrun.core.data.outage import OutOfReach, ServiceDown, describe_failure, went_silent
from longrun.core.data.replay import Tape
from longrun.core.models.context import Budget, BudgetExceeded, DeadlineExceeded
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.geometry import LatLon
from longrun.core.routing.base import NoRouteError, RouterTooSlow
from longrun.core.routing.cached import _Unmatched

DAY = date(2026, 12, 28)


def _answered(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://example.org/feed?api_key=secret")
    return httpx.HTTPStatusError(
        f"{status} for url '{request.url}'",
        request=request,
        response=httpx.Response(status, request=request),
    )


REFUSALS = [
    BudgetExceeded("external API budget exhausted (200 calls)"),
    DeadlineExceeded("plan latency budget exhausted (180 s); 184 s elapsed"),
    ServiceDown("ReadTimeout: timed out"),
    OutOfReach("Open-Meteo does not reach 2027-01-10 yet", later=True),
    RouterTooSlow("no answer in 30 s"),
    NoRouteError(LatLon(lat=1, lon=2), LatLon(lat=3, lon=4), detail="no way", point=1),
    FeedRefused(503, "example.org/feed"),
    _answered(503),
    _answered(404),
    httpx.ReadTimeout("timed out"),
    _Unmatched(),
    json.JSONDecodeError("Expecting value", "x", 0),
]


@pytest.mark.parametrize("refusal", REFUSALS, ids=lambda each: type(each).__name__)
def test_what_a_service_did_is_done_again(tmp_path: Path, refusal: Exception) -> None:
    """By every reader of it: the handlers go by class, the sheet by the words."""

    def refuse() -> Any:
        raise refusal

    path = tmp_path / "c.sqlite"
    with SqliteCache(path) as cache:
        cache.tape = Tape()
        with pytest.raises(type(refusal)):
            fetch(cache, "a.feed", {"at": 1}, DAY, refuse)
        fetch(cache, "a.feed", {"at": 1}, DAY, lambda: {"said": "at last"})
        fetch(cache, "a.feed", {"at": 2}, DAY, lambda: {"said": "at once"})
        kept = json.loads(json.dumps(cache.tape.to_keep(made_at="2026-12-25T20:00:00+00:00")))
    assert "secret" not in json.dumps(kept)

    with SqliteCache(path, offline=True) as cache:
        cache.tape = Tape(kept)
        with pytest.raises(Exception) as raised:  # noqa: PT011 - which one is what is asked
            fetch(cache, "a.feed", {"at": 1}, DAY, refuse)
        again = raised.value
        # One of a library's own that nobody asks for by class comes back by its name alone.
        ours = not isinstance(refusal, json.JSONDecodeError)
        assert (
            isinstance(again, type(refusal)) if ours else type(again).__name__ == "JSONDecodeError"
        )
        assert describe_failure(again) == describe_failure(refusal)
        assert went_silent(again) == went_silent(refusal)
        assert getattr(again, "later", None) == getattr(refusal, "later", None)
        assert getattr(again, "point", None) == getattr(refusal, "point", None)
        if not isinstance(refusal, httpx.HTTPStatusError):
            assert describe(again) == describe(refusal)
        assert fetch(cache, "a.feed", {"at": 1}, DAY, refuse) == {"said": "at last"}
        assert fetch(cache, "a.feed", {"at": 2}, DAY, refuse) == {"said": "at once"}
        assert cache.tape.missing is None
        with pytest.raises(CacheMiss):
            fetch(cache, "a.feed", {"at": 3}, DAY, refuse)
        assert cache.tape.missing is not None and cache.tape.missing.tool == "a.feed"


def test_a_service_that_was_down_to_the_end_stays_down() -> None:
    tape = Tape({"decided": {}, "met": {"t|k|d": [{"class": "x:Gone", "says": "gone", "has": {}}]}})
    for _ in range(3):
        with pytest.raises(RuntimeError, match="gone") as raised:
            tape.then(("t", "k", "d"))
        assert type(raised.value).__name__ == "Gone"


def test_a_decision_is_the_one_that_was_made() -> None:
    live = Budget(latency_budget_s=100.0, tape=Tape())
    assert [live.decided("passes", n) for n in (3, 1)] == [3, 1]
    live.started_at -= 101.0
    with pytest.raises(DeadlineExceeded) as cut:
        live.check_deadline("scoring")
    assert live.tape is not None

    again = Budget(latency_budget_s=100.0, tape=Tape(live.tape.to_keep()))
    assert [again.decided("passes", 20) for _ in range(2)] == [3, 1]
    with pytest.raises(DeadlineExceeded) as recut:
        again.check_deadline("scoring")
    assert str(recut.value) == str(cut.value)
    assert again.tape is not None and again.tape.strayed is None
    assert again.decided("passes", 20) == 20 and again.tape.strayed == "passes"


def test_an_answer_past_its_age_is_said_to_be_again(tmp_path: Path) -> None:
    def down() -> Any:
        raise RuntimeError("down")

    path = tmp_path / "c.sqlite"
    with SqliteCache(path) as cache:
        fetch(cache, "a.feed", {}, date.today(), lambda: {"x": 1})
        cache._conn.execute("UPDATE cache SET stored_at = datetime('now', '-5 hours')")
        cache.tape = Tape()
        fetch(cache, "a.feed", {}, date.today(), down)
        kept, old = cache.tape.to_keep(), cache.calls[-1].as_of
    assert old is not None
    with SqliteCache(path, offline=True) as cache:
        cache.tape = Tape(kept)
        fetch(cache, "a.feed", {}, date.today(), down)
        assert cache.calls[-1].as_of == old


@pytest.mark.parametrize("own", [True, False])
def test_what_is_missing_is_said_in_the_words_of_whoever_reads_it(own: bool) -> None:
    """A runner has a cache, and not a cassette."""
    with SqliteCache(offline=True) as cache:
        cache.own = own
        with pytest.raises(CacheMiss) as missed:
            fetch(cache, "adapter.x", {}, DAY, lambda: None)
    for said in (describe(missed.value), describe_failure(missed.value)):
        if own:
            assert "offline" in said and "cassette" not in said
        else:
            assert said == "not in the cassette"


def test_a_coverage_line_made_offline_carries_its_date(tmp_path: Path) -> None:
    from types import SimpleNamespace

    path = tmp_path / "c.sqlite"
    asked = ("adapter.state511.caltrans", "nws.gridpoints", "graphhopper.route")
    with SqliteCache(path) as cache:
        for tool in asked:
            fetch(cache, tool, {}, "static" if "graph" in tool else DAY, lambda: {"x": 1})
        cache._conn.execute("UPDATE cache SET stored_at = '2026-12-25 20:14:09'")
        cache._conn.commit()
        assert all(call.given is None for call in cache.calls)
    with SqliteCache(path, offline=True) as cache:
        for tool in asked:
            fetch(cache, tool, {}, "static" if "graph" in tool else DAY, lambda: None)
        ctx: Any = SimpleNamespace(from_own_cache=True, cache=cache)
        given = given_when(ctx)
        ctx.from_own_cache = False
        assert given_when(ctx) == {}, "the replay of a recording has no today to be old by"
    assert set(given) == set(asked[:2])
    closures = CoverageEntry(
        source="closures", kind="closures", checked=True, tier=1, answered=("state511.caltrans",)
    )
    weather = CoverageEntry(source="nws", kind="forecast", checked=True, reason="6 of 6 sites")
    assert "checked (tier 1), answered 2026-12-25 20:14 UTC" in str(dated(closures, given))
    assert str(dated(weather, given)).endswith("answered 2026-12-25 20:14 UTC - 6 of 6 sites")
    ways = CoverageEntry(source="ways", kind="osm_tags", checked=True)
    assert dated(ways, given) == ways


def test_a_line_brought_from_an_earlier_plan_keeps_its_own_date() -> None:
    had = CoverageEntry(
        source="nws", kind="forecast", checked=True, given="2026-12-24 08:00:00 UTC"
    )
    given = {"nws.gridpoints": ("2026-12-25 20:14:09", "2026-12-25 20:14:09")}
    assert dated(had, given) == had


def test_the_live_half_of_a_timetable_has_its_date_and_the_other_half_has_none() -> None:
    entry = CoverageEntry(source="transit_timetable", kind="departures", checked=True)
    at = "2026-12-25 20:14"
    told = dated(entry, {"gtfs_rt.alerts": (at, at)})
    assert f"live departures and service alerts as of {at} UTC" in str(told)
    assert dated(entry, {"nws.gridpoints": (at, at)}) == entry


def test_an_answer_the_first_plan_never_had_is_not_used_and_a_renewed_one_is_named(
    tmp_path: Path,
) -> None:
    path = tmp_path / "c.sqlite"
    with SqliteCache(path) as cache:
        cache.tape = Tape()
        for at in (1, 2):
            fetch(cache, "a.feed", {"at": at}, DAY, lambda: {"warm": 20})
        kept = json.loads(json.dumps(cache.tape.to_keep()))
        cache.tape = None
        key = cache._conn.execute("SELECT args_hash FROM cache ORDER BY rowid").fetchone()[0]
        cache.put("a.feed", key, DAY.isoformat(), {"warm": 28})
        fetch(cache, "a.feed", {"at": 3}, DAY, lambda: {"warm": 20})
    with SqliteCache(path, offline=True) as cache:
        cache.tape = Tape(kept)
        fetch(cache, "a.feed", {"at": 2}, DAY, lambda: None)
        assert not cache.tape.renewed
        fetch(cache, "a.feed", {"at": 1}, DAY, lambda: None)
        assert [tool for tool, _, _ in cache.tape.renewed] == ["a.feed"]
        with pytest.raises(CacheMiss):
            fetch(cache, "a.feed", {"at": 3}, DAY, lambda: None)
