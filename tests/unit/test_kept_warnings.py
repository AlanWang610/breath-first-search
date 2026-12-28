"""Warnings are for zones, and a zone nobody could ask about keeps its own (ADR 0092)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from longrun.core.data import alerts
from longrun.core.data.alerts import Alert, RouteAlerts, Unread
from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.geo.segments import segment_route
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.measurement import ScorerResult
from longrun.core.preferences.store import load_defaults
from longrun.core.scorers.registry import run_scorers

START = datetime(2026, 9, 12, 7, 0)
ROUTE = Route(
    id="r",
    points=[
        RoutePoint(lat=37.7749, lon=-122.4194 + i * 0.00057, cum_dist_m=i * 50.0) for i in range(41)
    ],
)


def _alert(zone: str, event: str = "Flood Warning") -> Alert:
    return Alert(
        event=event,
        severity="Severe",
        headline=f"{event} for {zone}",
        onset="2026-09-12T00:00:00",
        expires="2026-09-12T23:00:00",
        zones=(f"forecast/{zone}",),
    )


class Weather:
    """What is in force in each of the line's two zones, or `None` where nobody could say
    whose ground it is."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp, self.result = tmp, None
        self.said: tuple[list[Alert] | None, ...] = ()
        monkeypatch.setattr(alerts, "route_alerts", self._route_alerts)

    def _route_alerts(self, *_: Any) -> RouteAlerts:
        if all(said is None for said in self.said):
            return RouteAlerts(unknown="HTTP 500")
        zones = ("forecast/A", "forecast/B")
        found: dict[str, Alert] = {}
        for zone, said in zip(zones, self.said, strict=True):
            for alert in said or []:
                before = found.get(alert.identity)
                here = (*(before.zones if before else ()), zone)
                found[alert.identity] = replace(alert, zones=here)
        return RouteAlerts(
            alerts=list(found.values()),
            zones=tuple(z for z, said in zip(zones, self.said, strict=True) if said is not None),
            unread=[
                Unread((i * 1000.0, i * 1000.0 + 1000.0), 37.0 + i, -122.0, "HTTP 500")
                for i, said in enumerate(self.said)
                if said is None
            ],
        )

    def ask(self, *said: list[Alert] | None) -> list[str]:
        self.said = said
        segments = segment_route(ROUTE)
        ctx = ScorerContext(
            layers=FileLayerStore(self.tmp),
            rasters=FileRasterStore(self.tmp),
            cache=SqliteCache(offline=True),
            clock=FrozenClock(START),
            coverage=CoverageManifest(),
            profile=load_defaults(),
            budget=Budget(),
        )
        more: dict[str, Any] = {}
        if self.result is not None:
            more = {"carried": [self.result], "carried_as_of": START}
            more |= {"carried_route": ROUTE, "carried_segments": segments}
        etas = [START] * len(ROUTE.points)
        found = run_scorers(ROUTE, segments, ctx, etas, only={"hazards"}, **more)
        self.result: ScorerResult | None = next(r for r in found if r.name == "hazards")
        return sorted(
            f.detail.partition(": ")[2].partition(";")[0]
            for f in self.result.flags
            if "warning" in f.reason_code  # type: ignore[union-attr]
        )


A, B = _alert("A"), _alert("B")
BOTH = ["Flood Warning for A", "Flood Warning for B"]


@pytest.fixture
def weather(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Weather:
    out = Weather(tmp_path, monkeypatch)
    assert out.ask([A], [B]) == BOTH
    return out


def test_a_warning_for_a_zone_that_did_not_answer_is_not_the_other_zones(weather: Weather) -> None:
    assert weather.ask([A], None) == BOTH
    assert weather.ask(None, None) == BOTH
    assert weather.ask([A], []) == BOTH[:1]


def test_a_zone_that_answered_clears_its_own_warning(weather: Weather) -> None:
    assert weather.ask([], None) == BOTH[1:]
    assert weather.ask(None, []) == []


def test_a_warning_for_both_zones_waits_for_both(weather: Weather) -> None:
    assert weather.ask([A], [A]) == BOTH[:1]
    assert weather.ask(None, [A]) == BOTH[:1]
    assert weather.ask(None, []) == BOTH[:1]
    assert weather.ask([], None) == []
