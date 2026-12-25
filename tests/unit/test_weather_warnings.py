"""A flood or red-flag warning in force during the run fails the plan (ADR 0011, scope 8.3).

Nothing else about a hazard does. The warning has to be NWS's word now and about the hours
the runner is out, so most of what is here is about which message counts, and when.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from longrun.core.data import alerts
from longrun.core.data.alerts import RouteAlerts, SiteAlerts, covers_day, parse_alerts
from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.data.forecast import ForecastSite
from longrun.core.geo.segments import segment_route
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, Tier
from longrun.core.models.verification import CheckResult
from longrun.core.preferences.store import load_defaults
from longrun.core.scorers.registry import run_scorers
from longrun.core.verify.runner import gpx_verify

#: San Francisco, seven hours behind UTC in September.
ROUTE = Route(
    id="r",
    points=[
        RoutePoint(lat=37.7749, lon=-122.4194 + i * 0.00057, cum_dist_m=i * 50.0) for i in range(41)
    ],
)
DAY = date(2026, 9, 12)
START = datetime(2026, 9, 12, 7, 0)
SEGMENTS = segment_route(ROUTE)


def _said(event: str = "Flood Warning", **more: Any) -> dict[str, Any]:
    """One message as NWS words it: in force from Friday night to Saturday evening."""
    return {
        "id": "urn:1",
        "event": event,
        "severity": "Severe",
        "headline": f"{event} for the creek",
        "status": "Actual",
        "messageType": "Alert",
        "onset": "2026-09-11T20:00:00-07:00",
        "expires": "2026-09-12T04:00:00-07:00",
        "ends": "2026-09-12T18:00:00-07:00",
        **more,
    }


def _payload(*said: dict[str, Any]) -> dict[str, Any]:
    return {"type": "FeatureCollection", "features": [{"properties": each} for each in said]}


def _ctx(tmp: Path, **more: Any) -> ScorerContext:
    return ScorerContext(
        layers=FileLayerStore(tmp),
        rasters=FileRasterStore(tmp),
        cache=more.pop("cache", None) or SqliteCache(offline=True),
        clock=FrozenClock(more.pop("now", START - timedelta(days=1))),
        coverage=CoverageManifest(),
        profile=load_defaults(),
        budget=Budget(),
        made_on=more.pop("made_on", None),
    )


class Weather:
    """NWS at one point of the line: what it says, or `None` when it does not answer."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp, self.said, self.start = tmp, None, START
        self.result: ScorerResult | None = None
        monkeypatch.setattr(alerts, "route_alerts", self._route_alerts)

    def _route_alerts(self, *_: Any) -> RouteAlerts:
        site = ForecastSite(index=0, route_index=0, lat=37.0, lon=-122.0, cum_dist_m=0.0)
        if self.said is None:
            return RouteAlerts(sites=[SiteAlerts(site=site, reason="HTTP 500")])
        return RouteAlerts(sites=[SiteAlerts(site=site, alerts=parse_alerts(_payload(*self.said)))])

    def ask(self, *said: dict[str, Any] | None, start: datetime = START) -> list[Flag]:
        """The warnings and watches on a run of twenty minutes that starts then."""
        self.said = None if said == (None,) else said
        more: dict[str, Any] = {}
        if self.result is not None:
            more = {"carried": [self.result], "carried_as_of": self.start}
            more |= {"carried_route": ROUTE, "carried_segments": SEGMENTS}
        self.start, self.etas = start, [start + timedelta(seconds=30 * i) for i in range(41)]
        ctx = _ctx(self.tmp)
        found = run_scorers(ROUTE, SEGMENTS, ctx, self.etas, only={"hazards"}, **more)
        self.result = next(r for r in found if r.name == "hazards")
        return [
            f for f in self.result.flags if "warning" in f.reason_code or "watch" in f.reason_code
        ]

    def check(self) -> CheckResult:
        from longrun.core.models.plan import PlanRequest

        assert self.result is not None
        report = gpx_verify(
            ROUTE,
            PlanRequest(mode="repair", date=self.start.date()),
            segments=SEGMENTS,
            results=[self.result],
            etas=self.etas,
        )
        return next(c for c in report.results if c.number == 12)


@pytest.fixture
def weather(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Weather:
    return Weather(tmp_path, monkeypatch)


# --- what fails a plan -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "event", ["Flood Warning", "Flash Flood Warning", "Coastal Flood Warning", "Red Flag Warning"]
)
def test_a_warning_in_force_during_the_run_fails_the_plan(weather: Weather, event: str) -> None:
    (flag,) = weather.ask(_said(event))
    assert (flag.kind, flag.tier) == (FlagKind.HARD, Tier.SAFETY)
    assert flag.detail is not None and flag.detail.endswith("pick another day or another place")
    check = weather.check()
    assert check.status == "failed" and event in check.offenders[0]


@pytest.mark.parametrize(
    "event", ["Flood Watch", "Flood Advisory", "Flood Statement", "Fire Weather Watch"]
)
def test_what_only_may_happen_is_a_note(weather: Weather, event: str) -> None:
    (flag,) = weather.ask(_said(event))
    assert (flag.kind, flag.tier) == (FlagKind.SOFT, Tier.COMFORT)
    assert "pick another" not in str(flag.detail)
    assert weather.check().status == "passed"


def test_only_the_hours_of_the_run_count(weather: Weather) -> None:
    """Out by 07:20 and warned from 09:00: worth knowing, and not a reason to stay at home."""
    later = _said(onset="2026-09-12T09:00:00-07:00")
    (flag,) = weather.ask(later)
    assert flag.kind is FlagKind.SOFT and weather.check().status == "passed"
    (flag,) = weather.ask(later, start=START.replace(hour=8, minute=50))
    assert flag.kind is FlagKind.HARD and weather.check().status == "failed"
    assert not weather.ask(later, start=START + timedelta(days=1))


def test_a_flood_is_over_when_it_ends_and_not_when_the_bulletin_expires(weather: Weather) -> None:
    """The one above expires at four in the morning and floods until six in the evening."""
    (flag,) = weather.ask(_said())
    assert flag.kind is FlagKind.HARD
    # Until further notice, which NWS says with an `ends` of null.
    assert weather.ask(_said(ends=None), start=START + timedelta(days=2))[0].kind is FlagKind.HARD
    # An answer recorded without the field has only the other to go by.
    old = _said()
    del old["ends"]
    assert weather.ask(old)[0].kind is FlagKind.SOFT


def test_a_warning_with_no_hours_at_all_is_not_placed(weather: Weather) -> None:
    assert not weather.ask(_said(onset=None, ends=None, expires=None))


# --- the last word on it ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "taken_back",
    [
        {"messageType": "Cancel"},
        {"status": "Test"},
        {"replacedBy": "urn:2"},
    ],
)
def test_a_message_that_is_not_in_force_is_not_a_warning(
    weather: Weather, taken_back: dict[str, Any]
) -> None:
    assert not weather.ask(_said(**taken_back))


def test_an_update_stands_in_for_what_it_updates(weather: Weather) -> None:
    """The first issue runs to the evening, and the second has it over before the start."""
    update = _said(
        id="urn:2",
        messageType="Update",
        ends="2026-09-12T05:00:00-07:00",
        references=[{"identifier": "urn:1"}],
    )
    (flag,) = weather.ask(_said(), update)
    assert flag.about == "urn:2" and flag.kind is FlagKind.SOFT
    # A cancellation takes the earlier message with it.
    over = _said(id="urn:3", messageType="Cancel", references=[{"identifier": "urn:1"}])
    assert not weather.ask(_said(), over)


# --- when nobody answers ---------------------------------------------------------------------


def test_a_warning_outlasts_the_service_that_gave_it(weather: Weather) -> None:
    weather.ask(_said())
    (flag,) = weather.ask(None)
    assert flag.kind is FlagKind.HARD and weather.check().status == "failed"
    # And goes when NWS answers and has nothing to say.
    assert not weather.ask() and weather.check().status == "passed"


def test_a_kept_warning_is_read_against_the_new_hours(weather: Weather) -> None:
    """It ends at six in the evening, and the service is down for both of the later passes."""
    weather.ask(_said(onset="2026-09-12T09:00:00-07:00"))
    (flag,) = weather.ask(None, start=START.replace(hour=12))
    assert flag.kind is FlagKind.HARD
    (flag,) = weather.ask(None, start=START.replace(hour=19))
    assert flag.kind is FlagKind.SOFT and "pick another" not in str(flag.detail)
    assert not weather.ask(None, start=START + timedelta(days=1))
    # Nobody has looked at that day, so it is not a day with no warning.
    assert weather.check().status == "skipped"


def test_nobody_answering_is_not_a_clear_day(weather: Weather) -> None:
    assert not weather.ask(None)
    check = weather.check()
    assert check.status == "skipped" and "HTTP 500" in str(check.detail)


def test_a_plan_nobody_scored_hazards_for_has_no_such_check() -> None:
    from longrun.core.models.plan import PlanRequest

    report = gpx_verify(ROUTE, PlanRequest(mode="repair", date=DAY), segments=SEGMENTS, results=[])
    assert 12 not in {c.number for c in report.results}


# --- the question ----------------------------------------------------------------------------


def _asked(monkeypatch: pytest.MonkeyPatch, answer: Any) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    def get(url: str, params: dict[str, Any], headers: dict[str, str]) -> Any:
        seen.append(params)
        return answer

    monkeypatch.setenv(alerts.USER_AGENT_ENV_VAR, "longrun tests")
    monkeypatch.setattr(alerts, "_get_json", get)
    return seen


def _events(found: RouteAlerts) -> Sequence[str]:
    return [alert.event for alert in found.all_alerts]


def test_nws_is_asked_about_the_place_and_not_about_when_it_was_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its `start` and `end` are when a warning was *sent*. Asked for tomorrow it gave nothing,
    under a flood warning in force until the day after."""
    seen = _asked(monkeypatch, _payload(_said()))
    ctx = _ctx(tmp_path, cache=SqliteCache(tmp_path / "c.sqlite"))
    found = alerts.route_alerts(ROUTE, ctx, DAY)
    assert _events(found) == ["Flood Warning"] and covers_day(found.all_alerts[0], DAY)
    assert seen and all(set(params) == {"point"} for params in seen)


TODAY = datetime.now().date()


def _about(day: date, *said: dict[str, Any]) -> dict[str, Any]:
    """In force all of that day."""
    hours = {"onset": f"{day}T00:00:00-07:00", "ends": f"{day}T23:59:00-07:00"}
    return _payload(*({**each, **hours} for each in said))


def _aged(cache: SqliteCache, minutes: int) -> None:
    cache._conn.execute("UPDATE cache SET stored_at = datetime('now', ?)", (f"-{minutes} minutes",))


@pytest.mark.parametrize("ahead", [0, 1])
def test_no_warning_is_believed_for_half_an_hour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ahead: int
) -> None:
    """NWS can issue one at any minute, and what it said this morning is not this evening's."""
    day = TODAY + timedelta(days=ahead)
    cache = SqliteCache(tmp_path / "c.sqlite")
    _asked(monkeypatch, _payload())
    assert not _events(alerts.route_alerts(ROUTE, _ctx(tmp_path, cache=cache, made_on=TODAY), day))

    _aged(cache, 20)
    seen = _asked(monkeypatch, _about(day, _said()))
    assert (
        not _events(alerts.route_alerts(ROUTE, _ctx(tmp_path, cache=cache, made_on=TODAY), day))
        and not seen
    )

    _aged(cache, 31)
    found = alerts.route_alerts(ROUTE, _ctx(tmp_path, cache=cache, made_on=TODAY), day)
    assert seen and _events(found) == ["Flood Warning"] and found.answered


@pytest.mark.parametrize("said", [(), ("Flood Warning",)])
def test_an_old_answer_nobody_will_renew_is_no_all_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, said: tuple[str, ...]
) -> None:
    """What it warned of still stands. That there was nothing to warn of does not."""
    from longrun.core.models.plan import PlanRequest

    cache = SqliteCache(tmp_path / "c.sqlite")
    _asked(monkeypatch, _about(TODAY, *(_said(event) for event in said)))
    alerts.route_alerts(ROUTE, _ctx(tmp_path, cache=cache, made_on=TODAY), TODAY)
    _aged(cache, 31)

    def down(*_: Any) -> Any:
        raise TimeoutError("no answer")

    monkeypatch.setattr(alerts, "_get_json", down)
    start = datetime.combine(TODAY, datetime.min.time().replace(hour=9))
    etas = [start + timedelta(seconds=30 * i) for i in range(41)]
    ctx = _ctx(tmp_path, cache=cache, made_on=TODAY, now=start)
    [result] = [
        r for r in run_scorers(ROUTE, SEGMENTS, ctx, etas, only={"hazards"}) if r.name == "hazards"
    ]
    report = gpx_verify(
        ROUTE,
        PlanRequest(mode="repair", date=TODAY),
        segments=SEGMENTS,
        results=[result],
        etas=etas,
    )
    check = next(c for c in report.results if c.number == 12)
    [entry] = [e for e in result.coverage if e.source == "nws_alerts"]
    assert not entry.checked
    assert "NWS did not answer again; its last word is from" in str(entry.reason)
    if said:
        assert check.status == "failed" and "Flood Warning" in check.offenders[0]
    else:
        assert check.status == "skipped" and "did not answer again" in str(check.detail)


def test_how_far_ahead_is_counted_from_the_day_the_plan_is_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plan's clock is its start, so a run three weeks out was looked at as today's was."""
    seen = _asked(monkeypatch, _payload())
    cache = SqliteCache(tmp_path / "c.sqlite")

    def asked(days_before: int) -> RouteAlerts:
        made_on = DAY - timedelta(days=days_before)
        ctx = _ctx(tmp_path, cache=cache, now=START, made_on=made_on)
        return alerts.route_alerts(ROUTE, ctx, DAY)

    far = asked(21)
    assert far.beyond_horizon and not far.answered and not seen
    near = asked(3)
    assert near.answered and seen


def test_a_plan_made_online_knows_what_day_it_is_made(tmp_path: Path) -> None:
    from longrun.core.models.plan import SnapshotPins
    from longrun.runtime import open_context

    for offline, made_on in ((False, TODAY), (True, None)):
        with open_context(
            route=ROUTE,
            root=tmp_path,
            snapshot=SnapshotPins(),
            start_at=START,
            profile=load_defaults(),
            offline=offline,
            cache_path=tmp_path / "c.sqlite",
        ) as ctx:
            assert ctx.made_on == made_on
