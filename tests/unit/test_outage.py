"""One service that has gone must not take a plan with it (ADR 0075).

Every live source is on, and the transport hangs for as long as each caller says it will wait,
on the plan's own clock rather than the test's.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock

import httpx
import pytest
import respx

from longrun.adapters.base import AdapterContext, describe
from longrun.adapters.http import FeedRefused, get_json, get_public_bytes
from longrun.core.data.cache import AHEAD_AT_ONCE, SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.data.outage import (
    ENOUGH_S,
    MAX_SILENCES,
    SHORT_S,
    ServiceDown,
    guarded,
    went_silent,
    within,
)
from longrun.core.geo.gpx import normalize
from longrun.core.geo.segments import segment_route
from longrun.core.models.context import DEADLINE_REASON, Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route
from longrun.core.models.measurement import ScorerResult
from longrun.core.models.plan import SnapshotPins
from longrun.core.preferences.store import load_defaults
from longrun.core.scorers.registry import PRIOR_DEPENDENCIES, SAFETY_FIRST, SCORERS, run_scorers
from longrun.runtime import DSN_ENV_VAR, NO_DATABASE, PLAN_LATENCY_BUDGET_S, open_context

EVERYTHING = "every service"

#: Who a San Francisco plan asks with no keys set and no region database, so no agency's feed:
#: those are `test_a_feeds_host_is_given_up_on`'s. `test_every_service_a_plan_asks_is_here`
#: fails when one is missing.
HOSTS = (
    "api.weather.gov",
    "api.open-meteo.com",
    "archive-api.open-meteo.com",
    "air-quality-api.open-meteo.com",
    "files.airnowtech.org",
    "tiles.arcgis.com",
)


#: One lot of requests side by side, beside the two that NWS's warnings, which nothing stands
#: behind, are asked for.
GIVEN_UP_AFTER = AHEAD_AT_ONCE + MAX_SILENCES


def _score(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, hung: str
) -> tuple[dict[str, ScorerResult], Counter[str], Budget]:
    """Every scorer over 22 km of San Francisco while `hung` never answers."""
    budget = Budget(latency_budget_s=PLAN_LATENCY_BUDGET_S)
    asked: Counter[str] = Counter()
    one_at_a_time = Lock()

    def answer(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        with one_at_a_time:
            asked[host] += 1
        if hung in (host, EVERYTHING):
            # Those asked side by side hang side by side, and cost the plan one wait.
            given_up_s = budget.elapsed_s + request.extensions["timeout"]["read"]
            time.sleep(0.05)
            with one_at_a_time:
                budget.started_at -= max(0.0, given_up_s - budget.elapsed_s)
            raise httpx.ReadTimeout("hung", request=request)
        return httpx.Response(404, request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", answer)
    monkeypatch.setenv(DSN_ENV_VAR, NO_DATABASE)
    route = Route(
        id="r", points=normalize([(37.77, -122.45 + i * 0.001, None) for i in range(250)])
    )
    at = datetime(2026, 9, 15, 7)
    with open_context(
        route=route,
        root=tmp_path,
        snapshot=SnapshotPins(),
        start_at=at,
        profile=load_defaults(),
        cache_path=tmp_path / "cache.sqlite",
        budget=budget,
    ) as ctx:
        ctx.made_on = at.date()  # a run that every service can still speak for
        etas = [at + timedelta(seconds=30 * i) for i in range(len(route.points))]
        results = run_scorers(route, segment_route(route), ctx, etas)
    assert [result.name for result in results] == list(SCORERS), "listed as they always were"
    return {result.name: result for result in results}, asked, budget


def _out_of_time(result: ScorerResult) -> bool:
    return any(DEADLINE_REASON in (entry.reason or "") for entry in result.coverage)


def test_every_service_a_plan_asks_is_here(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, asked, _ = _score(monkeypatch, tmp_path, "nobody")
    assert set(asked) == set(HOSTS)


@pytest.mark.parametrize("hung", HOSTS)
def test_a_service_that_hangs_costs_a_plan_no_scorer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, hung: str
) -> None:
    results, asked, budget = _score(monkeypatch, tmp_path, hung)
    assert 1 <= asked[hung] <= GIVEN_UP_AFTER
    assert budget.elapsed_s < PLAN_LATENCY_BUDGET_S / 2
    assert not [name for name, result in results.items() if _out_of_time(result)]


def test_when_everything_hangs_what_is_safe_is_still_scored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    results, asked, budget = _score(monkeypatch, tmp_path, EVERYTHING)
    assert max(asked.values()) <= GIVEN_UP_AFTER
    assert not [name for name in SAFETY_FIRST if _out_of_time(results[name])]
    assert "hung" in str(results["microclimate"].coverage), "and the rest say why"
    assert budget.elapsed_s < PLAN_LATENCY_BUDGET_S / 2
    assert not [name for name, result in results.items() if _out_of_time(result)]


def test_the_scorers_run_first_read_no_other() -> None:
    assert set(SAFETY_FIRST) <= set(SCORERS)
    assert not set(SAFETY_FIRST) & set(PRIOR_DEPENDENCIES)


def test_a_host_is_given_up_on_and_a_refusal_is_not_a_silence() -> None:
    budget = Budget()

    def fail(status: int) -> None:
        raise FeedRefused(status, "feeds.example.gov/a")

    for _ in range(MAX_SILENCES + 1):  # each answered: that question, and not the next one
        with pytest.raises(FeedRefused):
            guarded(budget, "feeds.example.gov", lambda: fail(404), patience=MAX_SILENCES)
    for _ in range(MAX_SILENCES):
        with pytest.raises(FeedRefused):
            guarded(budget, "feeds.example.gov", lambda: fail(503), patience=MAX_SILENCES)
    with pytest.raises(ServiceDown) as down:
        guarded(budget, "feeds.example.gov", lambda: fail(503), patience=MAX_SILENCES)
    assert describe(down.value).startswith("not asked again, after") and "503" in str(down.value)
    assert not went_silent(ValueError("a payload we could not read"))


@respx.mock
def test_a_feeds_host_is_given_up_on(tmp_path: Path) -> None:
    """One portal serves many agencies, and each feed would wait out twenty seconds."""
    portal = respx.get(url__startswith="https://portal.example.gov/").mock(
        side_effect=httpx.ReadTimeout("hung")
    )
    other = respx.get("https://other.example.gov/a").respond(json={"features": []})
    with SqliteCache() as cache:
        ctx = AdapterContext(cache=cache, budget=Budget())
        for agency in range(MAX_SILENCES):
            with pytest.raises(httpx.ReadTimeout):
                get_json(f"https://portal.example.gov/{agency}", ctx)
        with pytest.raises(ServiceDown):
            get_json("https://portal.example.gov/another", ctx)
        assert get_json("https://other.example.gov/a", ctx) == {"features": []}
    assert (portal.call_count, other.call_count) == (MAX_SILENCES, 1)


def _hang(budget: Budget, service: str, usual_s: float = 20.0) -> float:
    """Ask a service that never answers, and say how long it was given."""
    given: list[float] = []

    def call() -> None:
        given.append(within(usual_s))
        budget.started_at -= given[0]
        raise httpx.ReadTimeout("hung")

    with pytest.raises(httpx.ReadTimeout):
        guarded(budget, service, call, patience=MAX_SILENCES)
    return given[0]


def test_a_plan_that_has_lost_enough_asks_the_rest_once_and_briefly() -> None:
    """Several hosts silent is the network, and not worth each one's own timeout to learn."""
    budget = Budget()
    assert [_hang(budget, host) for host in ("a", "b")] == [20.0, 20.0]
    assert budget.hung_s >= ENOUGH_S
    assert _hang(budget, "c") == SHORT_S
    for host in ("a", "b", "c"):
        with pytest.raises(ServiceDown):
            guarded(budget, host, lambda: None, patience=MAX_SILENCES)
    assert guarded(budget, "d", lambda: "an answer", patience=MAX_SILENCES) == "an answer"


def test_requests_that_hang_side_by_side_are_lost_time_once() -> None:
    budget = Budget()

    def outer() -> None:
        _hang(budget, "inner", usual_s=10.0)
        budget.started_at -= 2.0
        raise httpx.ReadTimeout("hung")

    with pytest.raises(httpx.ReadTimeout):
        guarded(budget, "outer", outer)
    assert budget.hung_s == pytest.approx(12.0, abs=0.5), "and not twenty-two"


def test_a_refused_connection_is_a_silence_and_no_time_lost() -> None:
    budget = Budget()

    def refuse() -> None:
        budget.started_at -= 1.0
        raise httpx.ConnectError("refused")

    with pytest.raises(httpx.ConnectError):
        guarded(budget, "a", refuse)
    assert "a" in budget.silences and budget.hung_s == 0.0


def test_no_request_waits_longer_than_the_plan_has_left() -> None:
    budget = Budget(latency_budget_s=180.0)
    budget.started_at -= 172.0
    assert 1.0 <= guarded(budget, "a", lambda: within(20.0)) <= 8.0
    assert within(20.0) == 20.0, "with no plan asking, the usual"


def test_a_page_from_the_open_web_is_given_up_on_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[float] = []

    def hang(here: httpx.URL, address: str, ctx: AdapterContext, timeout_s: float, *_: int) -> None:
        asked.append(timeout_s)
        raise httpx.ReadTimeout("hung")

    monkeypatch.setattr("longrun.adapters.http.public_addresses", lambda here: ["203.0.113.7"])
    monkeypatch.setattr("longrun.adapters.http._public_hop", hang)
    with SqliteCache() as cache:
        ctx = AdapterContext(cache=cache, budget=Budget())
        for page in range(MAX_SILENCES):
            with pytest.raises(httpx.ReadTimeout):
                get_public_bytes(f"https://pages.example.gov/{page}", ctx)
        with pytest.raises(ServiceDown):
            get_public_bytes("https://pages.example.gov/another", ctx)
    assert len(asked) == MAX_SILENCES


def _tides(ctx: ScorerContext, n: int) -> str:
    from longrun.core.data.tides import station_tides

    return str(station_tides(ctx, 37.7 + n, -122.5, DAY).reason)


def _parks(ctx: ScorerContext, n: int) -> str:
    from longrun.adapters.portals import nps

    asked = AdapterContext(cache=ctx.cache, budget=ctx.budget)
    found = nps.per_park("portal.nps", nps.URL, [f"pk{n}"], DAY, asked)
    assert not isinstance(found, list)
    return str(found.reason)


def _departures(ctx: ScorerContext, n: int) -> str:
    """One agency's feeds, which share a host."""
    from longrun.core.data.realtime import LiveTransit

    live = LiveTransit(ctx.cache, ctx.budget, now=lambda: datetime(2026, 9, 15, 7))
    return str(live.trips(f"https://realtime.example.gov/{n}", ["s1"]).reason)


def _imagery(ctx: ScorerContext, n: int) -> str:
    from longrun.core.data.tiles import fetch_tile, provider_from_env

    provider = provider_from_env({})
    assert provider is not None
    with pytest.raises((httpx.ReadTimeout, ServiceDown)) as raised:
        fetch_tile(provider, 37.7 + n, -122.5, 16, cache=ctx.cache, budget=ctx.budget)
    return describe(raised.value)


def _names(ctx: ScorerContext, n: int) -> str:
    from longrun.core.data.geocode import geocode

    return str(geocode(f"Main Street {n}", ctx).reason)


def _canopy(ctx: ScorerContext, n: int) -> str:
    from longrun.core.data.rasters import canopy_tile_for

    with pytest.raises((httpx.ReadTimeout, ServiceDown)) as raised:
        canopy_tile_for(37.7 + n, -122.5, ctx)
    return describe(raised.value)


def _sensors(ctx: ScorerContext, n: int) -> str:
    from longrun.core.data.purpleair import route_purpleair

    line = normalize([(37.7 + n, -122.5, None), (37.7 + n, -122.4, None)])
    return str(route_purpleair(Route(id="r", points=line), ctx, DAY).reason)


DAY = datetime(2026, 9, 15).date()


@pytest.mark.parametrize(
    "ask",
    [_tides, _parks, _departures, _imagery, _names, _canopy, _sensors],
    ids=["tides", "parks", "departures", "imagery", "names", "canopy", "sensors"],
)
def test_a_service_a_plan_only_sometimes_asks_is_given_up_on_too(
    monkeypatch: pytest.MonkeyPatch, ask: Callable[[ScorerContext, int], str]
) -> None:
    """The ones that wait for a key, a database, a tide or a look at the imagery.

    A different question each time, so nothing is answered by the failure before it.
    """
    given: list[float] = []

    def hang(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        given.append(request.extensions["timeout"]["read"])
        raise httpx.ReadTimeout("hung", request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", hang)
    monkeypatch.setattr("longrun.core.data.geocode._wait_a_turn", lambda: None)
    for key in ("LONGRUN_NPS_API_KEY", "LONGRUN_PURPLEAIR_API_KEY"):
        monkeypatch.setenv(key, "a key")
    monkeypatch.setenv("LONGRUN_NOMINATIM_USER_AGENT", "a test")
    with SqliteCache() as cache:
        ctx = ScorerContext(
            layers=FileLayerStore(Path("nowhere")),
            rasters=FileRasterStore(Path("nowhere")),
            cache=cache,
            clock=FrozenClock(datetime(2026, 9, 15, 7)),
            coverage=CoverageManifest(),
            profile=load_defaults(),
        )
        reasons = [ask(ctx, n) for n in range(MAX_SILENCES + 2)]
        assert 1 <= len(given) <= MAX_SILENCES
        assert all(0 < each <= 60.0 for each in given), "and none waits for ever"
    assert all("ReadTimeout" in each or "ServiceDown" in each for each in reasons), reasons


def test_a_budget_that_starts_again_remembers_who_is_silent() -> None:
    """One context scores several lines: each has the whole clock, and a silence is met once."""
    budget = Budget(latency_budget_s=60.0, api_calls_max=5)
    notes = budget.degradation
    budget.spend_api_call(5)
    budget.note("stopped scoring")
    budget.silences["a"] = (2, "hung")
    budget.hung_s, budget.hung_until_s, budget.reserve_s = 31.0, 50.0, 15.0
    budget.started_at -= 100

    budget.restart()

    assert budget.time_left_s > 59 and budget.latency_budget_s == 60.0
    assert budget.api_calls_used == 0 and budget.api_calls_max == 5
    assert budget.hung_until_s == 0.0 and budget.reserve_s == 0.0
    assert budget.degradation is notes and not notes, "the database still writes to this list"
    assert budget.silences == {"a": (2, "hung")} and budget.hung_s == 31.0


def test_an_answer_without_its_list_is_not_nothing_closed() -> None:
    """An envelope with no list in it read as a state with no work zones, checked."""
    from longrun.adapters.wzdx.client import _result

    envelope = {"feed_info": {"version": "4.2", "publisher": "A DOT"}, "type": "FeatureCollection"}
    broken = _result(envelope, "https://example.invalid", "closures")
    assert broken.features == [] and "no list of work zones" in str(broken.reason)
    quiet = _result({**envelope, "features": []}, "https://example.invalid", "closures")
    assert quiet.features == [] and quiet.reason is None


def test_a_park_whose_answer_has_no_list_is_not_a_park_with_no_alerts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from longrun.adapters.portals import nps

    def answers(url: str, **_: object) -> httpx.Response:
        return httpx.Response(200, json={"error": "down"}, request=httpx.Request("GET", url))

    monkeypatch.setenv("LONGRUN_NPS_API_KEY", "k")
    monkeypatch.setattr(httpx, "get", answers)
    with SqliteCache() as cache:
        ctx = AdapterContext(cache=cache, budget=Budget())
        found = nps.per_park("portal.nps", nps.URL, ["yose"], DAY, ctx)
    assert not isinstance(found, list) and "without a list of records" in str(found.reason)
