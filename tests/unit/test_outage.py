"""One service that has gone must not take a plan with it (ADR 0075).

Every live source is on, and the transport hangs for as long as each caller says it will wait,
on the plan's own clock rather than the test's.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx

from longrun.adapters.base import AdapterContext, describe
from longrun.adapters.http import FeedRefused, get_json
from longrun.core.data.cache import SqliteCache
from longrun.core.data.outage import MAX_SILENCES, ServiceDown, guarded, went_silent
from longrun.core.geo.gpx import normalize
from longrun.core.geo.segments import segment_route
from longrun.core.models.context import DEADLINE_REASON, Budget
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


def _score(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, hung: str
) -> tuple[dict[str, ScorerResult], Counter[str], Budget]:
    """Every scorer over 22 km of San Francisco while `hung` never answers."""
    budget = Budget(latency_budget_s=PLAN_LATENCY_BUDGET_S)
    asked: Counter[str] = Counter()

    def answer(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        asked[host] += 1
        if hung in (host, EVERYTHING):
            budget.started_at -= request.extensions["timeout"]["read"]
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
    assert 1 <= asked[hung] <= MAX_SILENCES
    assert budget.elapsed_s < PLAN_LATENCY_BUDGET_S / 2
    assert not [name for name, result in results.items() if _out_of_time(result)]


def test_when_everything_hangs_what_is_safe_is_still_scored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    results, asked, _ = _score(monkeypatch, tmp_path, EVERYTHING)
    assert max(asked.values()) <= MAX_SILENCES
    assert not [name for name in SAFETY_FIRST if _out_of_time(results[name])]
    assert "hung" in str(results["microclimate"].coverage), "and the rest say why"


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
