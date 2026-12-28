"""A flood or red-flag warning in force during the run fails the plan (ADR 0011, scope 8.3).

Nothing else about a hazard does. The warning has to be NWS's word now and about the hours
the runner is out, so most of what is here is about which message counts, and when.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from longrun.core.data import alerts
from longrun.core.data.alerts import RouteAlerts, covers_day, parse_alerts
from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.geo.segments import segment_route
from longrun.core.geo.solar import local_day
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
        made_at=more.pop("made_at", None),
        again_at=more.pop("again_at", None),
    )


class Weather:
    """NWS about the line: what it says is in force, or `None` when it does not answer."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp, self.said, self.start = tmp, None, START
        self.result: ScorerResult | None = None
        monkeypatch.setattr(alerts, "route_alerts", self._route_alerts)

    def _route_alerts(self, *_: Any) -> RouteAlerts:
        if self.said is None:
            return RouteAlerts(unknown="HTTP 500")
        return RouteAlerts(alerts=parse_alerts(_payload(*self.said)))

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
    assert flag.detail is not None
    assert flag.detail.endswith("; pick another hour, another day or another place")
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
    river = _said(ends=None, **_vtec("/O.CON.KMTR.FL.W.0029.000000T0000Z-000000T0000Z/"))
    assert weather.ask(river, start=START + timedelta(days=2))[0].kind is FlagKind.HARD
    # With no end given anywhere there is only the other to go by.
    old = _said()
    del old["ends"]
    assert weather.ask(old)[0].kind is FlagKind.SOFT
    assert weather.ask(_said(ends=None))[0].kind is FlagKind.SOFT


def test_a_warning_with_no_hours_at_all_is_not_placed(weather: Weather) -> None:
    assert not weather.ask(_said(onset=None, ends=None, expires=None))


# --- the last word on it ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "taken_back",
    [
        {"messageType": "Cancel"},
        {"status": "Test"},
        {"replacedBy": "urn:2"},
        # As NWS sent it for a river in Louisiana: an `Alert`, headed "The Flood Warning has been
        # cancelled.", with only this line to say so to a machine.
        {"parameters": {"VTEC": ["/O.CAN.KLIX.FL.W.0096.261225T0600Z-261225T0548Z/"]}},
        {"parameters": {"VTEC": ["/O.UPG.KCRP.FW.A.0002.261223T1200Z-261224T0000Z/"]}},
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


def test_the_skip_gives_the_reason_the_warnings_have_and_no_other_of_the_scorers() -> None:
    from longrun.core.models.coverage import CoverageEntry
    from longrun.core.verify.runner import _weather

    silent = CoverageEntry(
        source="hazards", kind="warnings", checked=False, reason="NWS did not answer again"
    )
    result = ScorerResult(
        name="hazards",
        coverage=[silent],
        carried_from=START,
        not_renewed="no ways layer; NWS is down",
    )
    assert _weather([result]) == (
        [],
        "flood and red-flag warnings were not looked up: NWS did not answer again",
    )
    alone = result.model_copy(update={"coverage": []})
    assert "no ways layer; NWS is down" in str(_weather([alone]))


def test_a_plan_nobody_scored_hazards_for_has_no_such_check() -> None:
    from longrun.core.models.plan import PlanRequest

    report = gpx_verify(ROUTE, PlanRequest(mode="repair", date=DAY), segments=SEGMENTS, results=[])
    assert 12 not in {c.number for c in report.results}


# --- which hours, by the message -------------------------------------------------------------


def _vtec(line: str) -> dict[str, Any]:
    return {"parameters": {"VTEC": [line]}}


def test_a_warning_about_to_expire_stands_until_it_does(weather: Weather) -> None:
    """NWS says so up to an hour ahead, in an `Update` that names the end."""
    said = _said(
        messageType="Update",
        ends="2026-09-12T07:10:00-07:00",
        **_vtec("/O.EXP.KMTR.FA.W.0043.000000T0000Z-260912T1410Z/"),
    )
    assert weather.ask(said)[0].kind is FlagKind.HARD
    assert weather.ask(said, start=START.replace(hour=8))[0].kind is FlagKind.SOFT


def test_a_run_over_midnight_meets_a_warning_that_starts_after_it(weather: Weather) -> None:
    """Out at 23:50 and home at 00:10, under one from midnight, sent in another time zone."""
    after = _said(onset="2026-09-13T02:05:00-05:00", ends="2026-09-13T08:00:00-05:00")
    late = START.replace(hour=23, minute=50)
    (flag,) = weather.ask(after, start=late)
    assert flag.kind is FlagKind.HARD and weather.check().status == "failed"
    assert not weather.ask(after, start=START)


@pytest.mark.parametrize(
    ("onset", "ends", "advice"),
    [
        ("11T00:00", "13T23:00", "pick another day or another place"),
        ("12T06:00", "13T23:00", "pick another hour, another day or another place"),
        ("11T00:00", "12T10:00", "pick another hour, another day or another place"),
        # Fifteen minutes of the day are clear, and the run takes twenty.
        ("12T00:15", "13T23:00", "pick another day or another place"),
    ],
)
def test_another_hour_is_advised_where_the_day_has_one(
    weather: Weather, onset: str, ends: str, advice: str
) -> None:
    said = _said(onset=f"2026-09-{onset}:00-07:00", ends=f"2026-09-{ends}:00-07:00")
    (flag,) = weather.ask(said)
    assert str(flag.detail).endswith(f"; {advice}")
    # Read again on a later pass it says it once, and still the right one.
    (flag,) = weather.ask(None)
    assert str(flag.detail).count("pick another") == 1 and str(flag.detail).endswith(advice)


# --- the question ----------------------------------------------------------------------------

#: NWS's land and water by longitude, for a line that runs east along one latitude: the kinds of
#: zone it has there, and where each begins and ends.
Zones = dict[str, tuple[float, float]]
WEST, EAST = ROUTE.points[0].lon, ROUTE.points[-1].lon
MIDDLE = (WEST + EAST) / 2
ONE_ZONE: Zones = {"forecast/CAZ006": (WEST - 1, EAST + 1), "county/CAC075": (WEST - 1, EAST + 1)}


def _box(west: float, east: float, south: float = 37.0, north: float = 38.0) -> dict[str, Any]:
    ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
    return {"type": "Polygon", "coordinates": [ring]}


class Nws:
    """api.weather.gov, by its documented shapes: what is in force, whose ground, what outline."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.alerts: list[dict[str, Any]] = []
        self.zones: Zones = ONE_ZONE
        self.down: tuple[str, ...] = ()
        self.asked: list[tuple[str, dict[str, Any]]] = []
        monkeypatch.setenv(alerts.USER_AGENT_ENV_VAR, "longrun tests")
        monkeypatch.setattr(alerts, "_get_json", self._get)

    def say(self, *said: dict[str, Any], shape: dict[str, Any] | None = None) -> None:
        """In force: drawn on the map when there is a shape, or else for the zones it names."""
        self.alerts = [{"geometry": shape, "properties": each} for each in said]

    def of(self, end: str) -> list[dict[str, Any]]:
        return [params for url, params in self.asked if url.endswith(end)]

    def _get(self, url: str, params: dict[str, Any], headers: dict[str, str]) -> Any:
        self.asked.append((url, params))
        if any(each in url for each in self.down):
            raise RuntimeError("HTTP 500")
        if url.endswith("/alerts/active"):
            return {"type": "FeatureCollection", "features": self.alerts}
        if url.endswith("/zones"):
            lon = float(params["point"].split(",")[1])
            here = [name for name, (west, east) in self.zones.items() if west <= lon <= east]
            address = "https://api.weather.gov/zones/"
            return {"features": [{"properties": {"@id": address + name}} for name in here]}
        return {"geometry": _box(*self.zones["/".join(url.split("/")[-2:])])}


@pytest.fixture
def nws(monkeypatch: pytest.MonkeyPatch) -> Nws:
    return Nws(monkeypatch)


def _in(*zones: str, **more: Any) -> dict[str, Any]:
    return _said(affectedZones=[f"https://api.weather.gov/zones/{z}" for z in zones], **more)


def _find(tmp: Path, route: Route = ROUTE, day: date = DAY, **more: Any) -> RouteAlerts:
    more.setdefault("made_on", day)
    more.setdefault("cache", SqliteCache())
    return alerts.route_alerts(route, _ctx(tmp, **more), day)


def _events(found: RouteAlerts) -> Sequence[str]:
    return [alert.event for alert in found.alerts]


def _east(km: float) -> Route:
    """A line that far due east, a point every hundred metres."""
    points = [
        RoutePoint(lat=37.7749, lon=WEST + i * 0.00114, cum_dist_m=i * 100.0)
        for i in range(int(km * 10) + 1)
    ]
    return Route(id="r", points=points)


def test_nws_is_asked_what_is_in_force_and_not_when_it_was_sent(tmp_path: Path, nws: Nws) -> None:
    """Its `start` and `end` are when a warning was *sent*. Asked for tomorrow it gave nothing,
    under a flood warning in force until the day after."""
    nws.say(_said(sent="2026-09-09T08:00:00-07:00"), shape=_box(WEST - 1, EAST + 1))
    found = _find(tmp_path)
    assert _events(found) == ["Flood Warning"] and covers_day(found.alerts[0], DAY)
    ((url, params), *_) = nws.asked
    assert url == "https://api.weather.gov/alerts/active" and set(params) == {"status", "event"}
    assert {"Flood Warning", "Flash Flood Warning", "Red Flag Warning"} <= set(
        params["event"].split(",")
    )


def test_a_warning_drawn_round_any_part_of_the_line_is_found(tmp_path: Path, nws: Nws) -> None:
    """Sixty metres of a two-kilometre line, and neither its ends nor its middle."""
    at = WEST + 0.3 * (EAST - WEST)
    nws.say(_said(), shape=_box(at, at + 0.0007))
    assert _events(_find(tmp_path)) == ["Flood Warning"]
    nws.say(_said(), shape=_box(at, at + 0.0007, south=37.78))
    assert not _events(_find(tmp_path)), "five hundred metres north of it"


def test_a_warning_for_a_zone_the_line_enters_is_found(tmp_path: Path, nws: Nws) -> None:
    """A red-flag warning has no outline. The zone here is the last tenth of the line."""
    edge = EAST - 0.1 * (EAST - WEST)
    nws.zones = {
        "forecast/CAZ006": (WEST - 1, EAST + 1),
        "fire/CAZ006": (WEST - 1, edge),
        "fire/CAZ508": (edge, EAST + 1),
    }
    nws.say(_in("fire/CAZ508", event="Red Flag Warning"))
    found = _find(tmp_path)
    assert _events(found) == ["Red Flag Warning"] and found.alerts[0].zones == ("fire/CAZ508",)
    # The same code is another outline as another kind of zone.
    nws.say(_in("forecast/CAZ508", event="Red Flag Warning"))
    assert not _events(_find(tmp_path))
    nws.say(_in("county/CAC001"))
    assert not _events(_find(tmp_path)) and not _find(tmp_path).unread


def test_how_many_questions_a_long_line_takes(tmp_path: Path, nws: Nws) -> None:
    """Eighty kilometres over four counties: what is in force, whose ground, and the outlines."""
    route = _east(80.0)
    step = (route.points[-1].lon - WEST) / 4
    nws.zones = {
        f"{kind}/CAZ{i:03}": (WEST + i * step, WEST + (i + 1) * step)
        for i in range(4)
        for kind in ("forecast", "county")
    }
    nws.say(_in("county/CAZ003"))
    cache = SqliteCache()
    found = _find(tmp_path, route, cache=cache)
    assert _events(found) == ["Flood Warning"] and not found.unread and len(found.zones) == 8
    assert len(nws.of("/alerts/active")) == 1
    assert len(nws.of("/zones")) <= 6 and len(nws.asked) <= 15
    # Another line of the same plan, and the same line tomorrow, ask for no zone again.
    before = len(nws.of("/zones"))
    assert _events(_find(tmp_path, route, cache=cache)) == ["Flood Warning"]
    assert len(nws.of("/zones")) == before


def test_ground_nobody_could_name_is_said_and_is_no_all_clear(tmp_path: Path, nws: Nws) -> None:
    """The rest of the line is over the border, where NWS warns of nothing."""
    nws.zones = {"forecast/CAZ006": (WEST - 1, WEST + 0.6 * (EAST - WEST))}
    found = _find(tmp_path)
    assert found.answered and found.zones == ("forecast/CAZ006",)
    (reason,) = found.reasons
    assert reason == "km 1.2-2.0: NWS has no zone there, so it warns of nothing"

    result, check = _scored(tmp_path, SqliteCache())
    assert check.status == "skipped" and "km 1.2-2.0" in str(check.detail)
    said = [str(entry) for entry in result.coverage if entry.source == "nws_alerts"]
    assert said[0] == "nws_alerts: checked"
    assert said[1].startswith("nws_alerts: NOT CHECKED - for part of the line, km 1.2-2.0")


@pytest.mark.parametrize("down", ["/zones", "/zones/"])
def test_a_drawn_warning_is_found_with_no_word_of_zones(
    tmp_path: Path, nws: Nws, down: str
) -> None:
    nws.down = (down,)
    nws.say(_said(), shape=_box(WEST - 1, EAST + 1))
    found = _find(tmp_path)
    # A zone NWS named for a place on the line is one of the line's, with or without its outline.
    assert found.zones == (() if down == "/zones" else ("forecast/CAZ006",))
    assert _events(found) == ["Flood Warning"]
    assert [each.span for each in found.unread] == [(0.0, 2000.0)]


_EMPTY = {"type": "GeometryCollection", "geometries": []}
_CUT_SHORT = {"type": "Polygon", "coordinates": [[[WEST, 37.0], [EAST, 38.0]]]}


@pytest.mark.parametrize("outline", [None, _EMPTY, _CUT_SHORT, _box(EAST + 1, EAST + 2)])
def test_a_zone_named_on_the_line_is_not_lost_with_its_outline(
    tmp_path: Path, nws: Nws, monkeypatch: pytest.MonkeyPatch, outline: dict[str, Any] | None
) -> None:
    """Null, empty, cut short, or beside the line: NWS had named the zone for a place on it, and
    a red-flag warning there was dropped with every check passed."""
    nws.zones = {**ONE_ZONE, "fire/CAZ508": (WEST - 1, EAST + 1)}
    asked = nws._get

    def get(url: str, params: dict[str, Any], headers: dict[str, str]) -> Any:
        return {"geometry": outline} if url.endswith("fire/CAZ508") else asked(url, params, headers)

    monkeypatch.setattr(alerts, "_get_json", get)
    nws.say(_in("fire/CAZ508", event="Red Flag Warning"))
    found = _find(tmp_path)
    assert _events(found) == ["Red Flag Warning"]
    none_to_read = outline in (None, _EMPTY, _CUT_SHORT)
    assert (alerts.NO_OUTLINE in str(found.reasons)) == none_to_read
    # With an outline elsewhere every stretch was asked about, and is in the zone it was named.
    nws.say(_in("fire/CAZ999", event="Red Flag Warning"))
    found = _find(tmp_path)
    assert not found.alerts and bool(found.unread) == none_to_read


def test_one_drawing_that_cannot_be_read_does_not_lose_the_others(tmp_path: Path, nws: Nws) -> None:
    """It is placed by the zones it names; with none, nobody can say it is not here."""
    here, bad = _box(WEST - 1, EAST + 1), "Flash Flood Warning"
    good = {"geometry": here, "properties": _said()}
    nws.alerts = [{"geometry": _CUT_SHORT, "properties": _in("county/CAC075", event=bad)}, good]
    assert sorted(_events(_find(tmp_path))) == [bad, "Flood Warning"]
    nws.alerts = [{"geometry": _CUT_SHORT, "properties": _in("county/CAC001", event=bad)}, good]
    found = _find(tmp_path)
    assert _events(found) == ["Flood Warning"] and found.answered
    nws.alerts = [{"geometry": _CUT_SHORT, "properties": _said(bad)}, good]
    found = _find(tmp_path)
    assert _events(found) == ["Flood Warning"] and not found.answered and bad in str(found.unknown)


def test_a_bridge_over_the_bay_is_nobodys_gap(tmp_path: Path, nws: Nws) -> None:
    """The water is in a marine zone and in none on land, and NWS has answered for it."""
    nws.zones = {"forecast/CAZ006": (WEST - 1, MIDDLE), "forecast/PZZ530": (MIDDLE, EAST + 1)}
    assert not _find(tmp_path).reasons


def _scored(tmp: Path, cache: SqliteCache, day: date = DAY, **more: Any) -> tuple[Any, CheckResult]:
    """The scorer's word on a run at nine that day, and check 12's."""
    from longrun.core.models.plan import PlanRequest

    start = datetime.combine(day, datetime.min.time().replace(hour=9))
    etas = [start + timedelta(seconds=30 * i) for i in range(41)]
    ctx = _ctx(tmp, cache=cache, now=start, **{"made_on": day, **more})
    found = run_scorers(ROUTE, SEGMENTS, ctx, etas, only={"hazards"})
    result = next(r for r in found if r.name == "hazards")
    request = PlanRequest(mode="repair", date=day)
    report = gpx_verify(ROUTE, request, segments=SEGMENTS, results=[result], etas=etas)
    return result, next(c for c in report.results if c.number == 12)


# --- how old, and how far ahead --------------------------------------------------------------


@pytest.mark.parametrize(("ahead", "status"), [(0, "passed"), (3, "passed"), (4, "skipped")])
def test_silence_is_an_all_clear_no_further_ahead_than_nws_warns(
    tmp_path: Path, nws: Nws, ahead: int, status: str
) -> None:
    """The plan's clock is its start, so how far ahead is counted from the day it is made."""
    result, check = _scored(tmp_path, SqliteCache(), made_on=DAY - timedelta(days=ahead))
    assert check.status == status and nws.asked
    if status == "skipped":
        assert "look again from 2026-09-09" in str(check.detail)


def test_a_warning_already_in_force_counts_further_ahead_than_silence(
    tmp_path: Path, nws: Nws
) -> None:
    """A river in flood until Saturday is one on Saturday, said on the Sunday before."""
    nws.say(_said(), shape=_box(WEST - 1, EAST + 1))
    _, check = _scored(tmp_path, SqliteCache(), made_on=DAY - timedelta(days=6))
    assert check.status == "failed"


@pytest.mark.parametrize(("ahead", "why"), [(21, "more than 7 days out"), (-1, "the run is over")])
def test_a_run_nws_cannot_speak_of_is_not_asked_about(
    tmp_path: Path, nws: Nws, ahead: int, why: str
) -> None:
    _, check = _scored(tmp_path, SqliteCache(), made_on=DAY - timedelta(days=ahead))
    assert check.status == "skipped" and why in str(check.detail)
    assert not nws.asked


@pytest.mark.parametrize(
    ("asked_at", "status"),
    [
        # 17:00 that day in San Francisco, and already the next one on a server's UTC clock.
        (datetime(2026, 9, 13, 0, 0, tzinfo=UTC), "failed"),
        (datetime(2026, 9, 13, 6, 59, tzinfo=UTC), "failed"),
        # Midnight there: now it is over.
        (datetime(2026, 9, 13, 7, 0, tzinfo=UTC), "skipped"),
    ],
)
def test_the_day_is_the_routes_and_not_the_servers(
    tmp_path: Path, nws: Nws, asked_at: datetime, status: str
) -> None:
    """A flood warning in force on an evening's run was never asked for: "the run is over"."""
    nws.say(_about(DAY), shape=_box(WEST - 1, EAST + 1))
    server = asked_at.date()
    assert server == DAY + timedelta(days=1)
    _, check = _scored(tmp_path, SqliteCache(), made_on=server, made_at=asked_at)
    assert check.status == status
    assert bool(nws.asked) == (status == "failed")


def test_a_run_tomorrow_is_not_over_where_the_server_is_a_day_behind(
    tmp_path: Path, nws: Nws
) -> None:
    """The other way round: a machine in California, and a day counted from the route's."""
    asked_at = datetime(2026, 9, 9, 7, 30, tzinfo=UTC)
    behind = DAY - timedelta(days=4)
    assert _scored(tmp_path, SqliteCache(), made_on=behind, made_at=asked_at)[1].status == "passed"


def test_a_replay_is_read_as_of_the_day_it_was_recorded(tmp_path: Path, nws: Nws) -> None:
    """Whatever day it is replayed on. One recorded after the run never knew."""
    path = tmp_path / "c.sqlite"
    with SqliteCache(path) as cache:
        _find(tmp_path, cache=cache)
    for recorded, status in (("2026-09-11", "passed"), ("2026-09-01", "skipped")):
        _stored(path, f"{recorded} 20:00:00")
        with SqliteCache(path, offline=True) as cache:
            assert _scored(tmp_path, cache, made_on=None)[1].status == status
    _stored(path, "2026-09-20 20:00:00")
    with SqliteCache(path, offline=True) as cache:
        assert "the run is over" in str(_scored(tmp_path, cache, made_on=None)[1].detail)


def test_offline_with_ones_own_cache_an_old_answer_is_an_old_answer(
    tmp_path: Path, nws: Nws
) -> None:
    path, now = tmp_path / "c.sqlite", datetime.now(UTC)
    today = _day_there(now)
    with SqliteCache(path) as cache:
        _find(tmp_path, day=today, cache=cache)
    with SqliteCache(path, offline=True) as cache:
        assert _scored(tmp_path, cache, today, made_at=now)[1].status == "passed"
    _stored(path, f"{now - timedelta(hours=2):%Y-%m-%d %H:%M:%S}")
    with SqliteCache(path, offline=True) as cache:
        _, check = _scored(tmp_path, cache, today, made_at=now)
    # Nobody asked it, and it was said not to have answered.
    assert check.status == "skipped" and "did not answer" not in str(check.detail)
    told = f"nobody was asked again: the answer from {now - timedelta(hours=2):%Y-%m-%d %H:%M} UTC"
    assert f"{told} is too old to be an all-clear" in str(check.detail)


def test_a_plan_made_again_is_cleared_by_no_older_an_answer(tmp_path: Path, nws: Nws) -> None:
    """When it was first made the answer was a minute old. Now it is two hours old (ADR 0110)."""
    path, now = tmp_path / "c.sqlite", datetime.now(UTC)
    today = _day_there(now)
    with SqliteCache(path) as cache:
        _find(tmp_path, day=today, cache=cache)
    _stored(path, f"{now - timedelta(hours=2):%Y-%m-%d %H:%M:%S}")
    for again_at, status in ((None, "passed"), (now, "skipped")):
        with SqliteCache(path, offline=True) as cache:
            made = {"made_at": now - timedelta(hours=2), "again_at": again_at}
            assert _scored(tmp_path, cache, today, **made)[1].status == status


def _stored(path: Path, when: str) -> None:
    with SqliteCache(path) as cache:
        cache._conn.execute("UPDATE cache SET stored_at = ?", (when,))
        cache._conn.commit()


def _day_there(moment: datetime) -> date:
    """The day it is on the line, which is not the machine's. Asked once for a test: one that
    read the day here and the time again later was a day out at midnight."""
    return local_day(moment, ROUTE.points[0].lat, ROUTE.points[0].lon)


class _LastMinute(datetime):
    """The last minute of a year on a machine in San Francisco, and it stays that."""

    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        moment = datetime(2027, 1, 1, 7, 59, 30, tzinfo=UTC)
        return moment.astimezone(tz) if tz else datetime(2026, 12, 31, 23, 59, 30)


def _about(day: date, event: str = "Flood Warning") -> dict[str, Any]:
    """In force all of that day."""
    return _said(event, onset=f"{day}T00:00:00-07:00", ends=f"{day}T23:59:00-07:00")


def _aged(cache: SqliteCache, minutes: int) -> None:
    cache._conn.execute("UPDATE cache SET stored_at = datetime('now', ?)", (f"-{minutes} minutes",))


@pytest.mark.parametrize("ahead", [0, 1])
def test_no_warning_is_believed_for_half_an_hour(tmp_path: Path, nws: Nws, ahead: int) -> None:
    """NWS can issue one at any minute, and what it said this morning is not this evening's."""
    today = datetime.now(UTC).date()
    day = today + timedelta(days=ahead)
    cache = SqliteCache(tmp_path / "c.sqlite")
    assert not _events(_find(tmp_path, day=day, cache=cache, made_on=today))

    nws.say(_about(day), shape=_box(WEST - 1, EAST + 1))
    _aged(cache, 20)
    assert not _events(_find(tmp_path, day=day, cache=cache, made_on=today))
    _aged(cache, 31)
    found = _find(tmp_path, day=day, cache=cache, made_on=today)
    assert _events(found) == ["Flood Warning"] and found.answered
    assert len(nws.of("/alerts/active")) == 2


@pytest.mark.parametrize("warned", [False, True])
def test_an_old_answer_nobody_will_renew_is_no_all_clear(
    tmp_path: Path, nws: Nws, warned: bool
) -> None:
    """What it warned of still stands. That there was nothing to warn of does not."""
    cache, today = SqliteCache(tmp_path / "c.sqlite"), datetime.now(UTC).date()
    if warned:
        nws.say(_about(today), shape=_box(WEST - 1, EAST + 1))
    _find(tmp_path, day=today, cache=cache)
    _aged(cache, 31)
    nws.down = ("/alerts",)
    result, check = _scored(tmp_path, cache, today)
    [entry] = [e for e in result.coverage if e.source == "nws_alerts"]
    assert not entry.checked
    assert "NWS did not answer again; its last word is from" in str(entry.reason)
    if warned:
        assert check.status == "failed" and "Flood Warning" in check.offenders[0]
    else:
        assert check.status == "skipped" and "did not answer again" in str(check.detail)


def test_only_a_recording_does_not_know_what_day_it_is_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.core.models.plan import SnapshotPins
    from longrun.runtime import open_context

    monkeypatch.setattr("longrun.runtime.datetime", _LastMinute)
    for offline, frozen in ((False, False), (True, False), (True, True)):
        if frozen:
            (tmp_path / "ways.gpkg").touch()
        with open_context(
            route=ROUTE,
            root=tmp_path,
            snapshot=SnapshotPins(),
            start_at=START,
            profile=load_defaults(),
            offline=offline,
            cache_path=tmp_path / "c.sqlite",
        ) as ctx:
            assert ctx.made_on == (None if frozen else date(2026, 12, 31))
            assert ctx.made_at == (None if frozen else _LastMinute.now(UTC))


@pytest.mark.parametrize("named", [False, True])
def test_a_plan_made_offline_from_ones_own_cache_is_made_today(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    """Also when `--cache` names that cache, by another way to it."""
    from longrun.core.models.plan import SnapshotPins
    from longrun.runtime import open_context

    monkeypatch.setattr("longrun.runtime.datetime", _LastMinute)
    monkeypatch.setenv("LONGRUN_CACHE_DIR", str(tmp_path))
    (tmp_path / "x").mkdir()
    # The same file, named by hand and spelled another way, is the same file.
    for named in (None, tmp_path / "x" / ".." / "cache.sqlite"):
        with open_context(
            route=ROUTE,
            root=tmp_path,
            snapshot=SnapshotPins(),
            start_at=START,
            profile=load_defaults(),
            offline=True,
            cache_path=named,
        ) as ctx:
            assert ctx.made_on == date(2026, 12, 31) and ctx.made_at == _LastMinute.now(UTC)


def test_a_warning_at_another_hour_of_the_window_is_told_of(tmp_path: Path, nws: Nws) -> None:
    """Out at 22:00, in a window that runs to 02:00 and a warning from 01:00 the next day: the
    hour is chosen from what is flagged, so it has to be there to be kept clear of."""
    from datetime import time

    from longrun.core.models.request import TimeWindow

    nws.say(
        _said(onset="2026-09-13T01:00:00-07:00", ends="2026-09-13T05:00:00-07:00"),
        shape=_box(WEST - 1, EAST + 1),
    )
    start = START.replace(hour=22)
    etas = [start + timedelta(seconds=30 * i) for i in range(41)]
    for window, kinds in (
        (None, []),
        (TimeWindow(earliest=time(22), latest=time(2)), [FlagKind.SOFT]),
        (TimeWindow(earliest=time(21), latest=time(23)), []),
    ):
        ctx = _ctx(tmp_path, cache=SqliteCache(), now=start, made_on=DAY)
        ctx.start_window = window
        found = run_scorers(ROUTE, SEGMENTS, ctx, etas, only={"hazards"})
        flags = [f for r in found for f in r.flags if f.reason_code == "flood_warning"]
        assert [f.kind for f in flags] == kinds
