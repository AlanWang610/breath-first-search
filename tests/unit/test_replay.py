"""What a plan keeps so that it can be made again offline: `core.data.replay` (ADR 0116)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from longrun.adapters.base import describe
from longrun.adapters.http import FeedRefused
from longrun.core.data.cache import CacheMiss, SqliteCache, fetch
from longrun.core.data.loads import Loads, not_the_same, of_files, stands_on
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

    path, today = tmp_path / "c.sqlite", date.today()
    with SqliteCache(path) as cache:
        fetch(cache, "a.feed", {}, today, lambda: {"x": 1})
        cache._conn.execute("UPDATE cache SET stored_at = datetime('now', '-5 hours')")
        cache.tape = Tape()
        fetch(cache, "a.feed", {}, today, down)
        kept, old = cache.tape.to_keep(), cache.calls[-1].as_of
    assert old is not None
    with SqliteCache(path, offline=True) as cache:
        cache.tape = Tape(kept)
        fetch(cache, "a.feed", {}, today, down)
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
    assert str(told).count(at) == 1, "it was said twice on one line"
    assert "answered 2026-12-25 20:14 UTC - the date is that of its live departures" in str(told)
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


# --- what an answer says of its own sending -------------------------------------------


def _again(first: Any, second: Any, tool: str, when: str, later: str) -> bool:
    """Whether the second counts as another answer than the first."""
    live, key = Tape(), (tool, "k", "2026-12-28")
    live.read(key, json.dumps(first), when)
    following = Tape(json.loads(json.dumps(live.to_keep())))
    assert following.read(key, json.dumps(second), later)
    return bool(following.renewed)


@pytest.mark.parametrize(
    ("tool", "name", "issued"),
    [
        ("open_meteo.air_quality", "generationtime_ms", "hourly"),
        ("open_meteo.forecast", "generationtime_ms", "hourly"),
        ("purpleair.sensors", "time_stamp", "data_time_stamp"),
        ("nws.gridpoints", None, "updateTime"),
    ],
)
def test_how_long_a_server_took_is_no_part_of_its_answer(
    tool: str, name: str | None, issued: str
) -> None:
    """Asked again hours later, the air was the same but for 0.1 ms, and the replay was refused."""
    at = ("2026-12-26 08:00:00", "2026-12-26 12:00:00")
    said = {issued: 1} | ({name: 0.21} if name else {})
    assert not _again(said, said | ({name: 0.31} if name else {}), tool, *at)
    assert _again(said, said | {issued: 2}, tool, *at), "what was issued since is another answer"


def _feed(envelope: str, own: str, source: str, *records: str) -> dict[str, Any]:
    said = {"update_date": own, "data_sources": [{"data_source_id": "T", "update_date": source}]}
    return {envelope: said, "features": [{"id": each, "update_date": each} for each in records]}


@pytest.mark.parametrize("envelope", ["feed_info", "road_event_feed_info"])
def test_a_feed_that_is_alive_is_the_same_whenever_it_was_asked(envelope: str) -> None:
    """Arizona's date is of the second of the request, over records that are the same."""
    at = ("2026-12-26 08:00:00", "2026-12-26 12:00:00")
    tool = "adapter.wzdx.azdot"
    first = _feed(envelope, "2026-12-26T07:59:58.7430906+00:00", "2026-12-25T23:14:05Z", "a")
    alive = _feed(envelope, "2026-12-26T11:59:59Z", "2026-12-26T11:59:58", "a")
    assert not _again(first, alive, tool, *at)
    assert _again(first, _feed(envelope, "2026-12-26T11:59:59Z", "2026-12-26", "b"), tool, *at)
    for stopped in ("2026-12-01T00:00:00Z", "2027-01-26T00:00:00Z", "yesterday", ""):
        assert _again(first, _feed(envelope, stopped, "2026-12-26", "a"), tool, *at), stopped
        assert _again(first, _feed(envelope, "2026-12-26", stopped, "a"), tool, *at), stopped
    undated = _feed(envelope, "", "2026-12-26", "a")
    del undated[envelope]["update_date"]
    assert _again(first, undated, tool, *at), "its closures are no longer checked"


def test_a_feed_date_is_news_when_the_closures_are_no_longer_checked_for_it() -> None:
    from longrun.adapters.wzdx import client
    from longrun.core.data import replay

    assert client.SOURCE_LAPSES_AFTER == replay.ALIVE_WITHIN
    assert client.AHEAD_AT_MOST == replay.AHEAD_AT_MOST


# --- which load of the map ------------------------------------------------------------


class _Read:
    """A plan's context as `loads` sees it: three stores, of which one holds the layers."""

    def __init__(self, here: dict[str, dict[str, str]], *read: str, lost: str | None = None):
        self.layers = SimpleNamespace(loads=Loads(lambda layer: here.get(layer, {})))
        self.layers.source = SimpleNamespace(lost=lost)
        self.rasters = self.timetable = object()  # of a store that keeps no loads
        for layer in read:
            self.layers.loads.reading(layer)


THEN = {"parks": {"padus": "a"}, "transit_stops": {"gtfs_bus": "a", "gtfs_ferry": "a"}}


@pytest.mark.parametrize(
    ("now", "said"),
    [
        (THEN, []),
        (THEN | {"boundaries": {"tiger": "b"}}, []),
        (THEN | {"parks": {"padus": "b"}}, ["parks was loaded again since"]),
        (
            THEN | {"transit_stops": {"gtfs_bus": "a", "gtfs_ferry": "b"}},
            ["transit_stops (gtfs_ferry) was loaded again since"],
        ),
        (
            {"parks": {}, "transit_stops": {"gtfs_bus": "a"}, "places": {"overture": "a"}},
            [
                "parks is not here now",
                "places was not here then",
                "transit_stops (gtfs_ferry) was loaded again since",
            ],
        ),
    ],
)
def test_a_layer_is_the_load_the_plan_read_or_is_named(
    now: dict[str, dict[str, str]], said: list[str]
) -> None:
    kept = json.loads(json.dumps(stands_on(_Read(THEN, "parks", "transit_stops", "places"))))
    assert not_the_same(kept, _Read(now)) == said


def test_a_file_is_the_same_one_whatever_folder_the_program_was_started_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat client's plan, made from `/`, was refused in the checkout: "dem was loaded again"."""
    dem = tmp_path / "data/terrain/boston/dem.tif"
    dem.parent.mkdir(parents=True)
    dem.write_bytes(b"ground")
    monkeypatch.chdir(tmp_path)
    here = {"dem": of_files([Path("data/terrain/boston/dem.tif")])}
    kept = stands_on(_Read(here, "dem"))
    assert not_the_same(kept, _Read({"dem": of_files([dem])})) == []
    # A record from when it was kept by its path.
    [(_, load)] = here["dem"].items()
    kept["layers"] = {"dem": {"data/terrain/boston/dem.tif": load}}
    assert not_the_same(kept, _Read({"dem": of_files([dem])})) == []

    dem.write_bytes(b"other ground")
    assert not_the_same(kept, _Read({"dem": of_files([dem])})) == ["dem was loaded again since"]


def test_a_layer_the_plan_never_read_is_named_when_it_is_read_now() -> None:
    kept = stands_on(_Read(THEN, "parks"))
    assert not_the_same(kept, _Read(THEN, "parks", "nowhere")) == []
    assert not_the_same(kept, _Read(THEN, "transit_stops")) == ["transit_stops was not read then"]


def test_a_database_that_went_away_is_the_reason_and_not_every_layer_it_held() -> None:
    gone = "the region database for kcmetro stopped answering"
    whole, cut = _Read(THEN, "parks"), _Read(THEN, "parks", lost=gone)
    assert not_the_same(stands_on(cut), cut) == []
    assert not_the_same(stands_on(whole), _Read({}, lost=gone)) == [f"{gone} now"]
    assert not_the_same(stands_on(cut), whole) == [f"{gone} then"]
