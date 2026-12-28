"""The forecast client, without a network (scope 7.4, 4.4).

Two halves are tested differently. The parsers are pure functions over literal payloads,
so they are pinned exactly — including the awkward parts, which is where the bugs are: NWS
publishes values over ISO-8601 *intervals* rather than at instants, and reports wind in
km/h from some offices and m/s from others.

The fetching half is tested through the cache in offline mode, which is the same mechanism
a golden route uses. That is deliberate: if a cassette can drive these tests, a cassette
can drive a golden, and there is no second recording system to keep in step.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import pytest
import tzfpy

from longrun.core.data.air import RouteAirQuality, route_air_quality
from longrun.core.data.cache import (
    AHEAD_AT_ONCE,
    COORD_PRECISION,
    STATIC_DAY,
    SqliteCache,
    args_hash,
)
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.data.forecast import (
    DEFAULT_USER_AGENT,
    MAX_SILENCES,
    OPEN_METEO_ROOT,
    SAME_PLACE_M,
    USER_AGENT_ENV_VAR,
    ForecastSite,
    HourlyPoint,
    RouteForecast,
    SiteForecast,
    expand_intervals,
    nws_grid_args,
    nws_points_args,
    open_meteo_args,
    parse_nws_gridpoint,
    parse_open_meteo,
    route_forecast,
    sample_points,
    sites_for,
    to_utc,
    user_agent,
    utc_days,
    window_gap_entry,
)
from longrun.core.data.reach import AIR, ARCHIVE, FORECAST
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.profile import PreferenceProfile

DAY = date(2026, 9, 12)
NOON = datetime(2026, 9, 12, 12, 0)


def _route(points: int = 40, step_m: float = 500.0) -> Route:
    return Route(
        id="fc",
        points=[
            RoutePoint(lat=37.7955, lon=-122.4 + i * 0.0057, cum_dist_m=i * step_m)
            for i in range(points)
        ],
    )


def _ctx(tmp_path: Any, cache: SqliteCache, api_calls_max: int = 200) -> ScorerContext:
    return ScorerContext(
        layers=FileLayerStore(tmp_path),
        rasters=FileRasterStore(tmp_path),
        cache=cache,
        clock=FrozenClock(NOON),
        coverage=CoverageManifest(),
        profile=PreferenceProfile(),
        budget=Budget(api_calls_max=api_calls_max),
    )


# --- sampling ---------------------------------------------------------------


def test_sites_are_spaced_and_always_include_both_ends() -> None:
    """A start and a finish are where a runner decides whether to go at all."""
    route = _route(points=40, step_m=500.0)  # 19.5 km
    sites = sample_points(route, spacing_m=5000.0)

    assert sites[0].route_index == 0
    assert sites[-1].route_index == len(route.points) - 1
    gaps = [b.cum_dist_m - a.cum_dist_m for a, b in zip(sites[:-1], sites[1:], strict=True)]
    assert all(gap >= 4000.0 for gap in gaps[:-1]), gaps


def test_a_long_route_is_capped_at_the_budgeted_number_of_sites() -> None:
    """Scope 6.4 caps external calls; two per site means the site count is the real cap."""
    sites = sample_points(_route(points=400, step_m=500.0), spacing_m=1000.0, max_points=8)
    assert len(sites) <= 9  # the cap, plus the finish which is always kept
    assert sites[-1].route_index == 399


def test_coordinates_are_rounded_before_they_reach_a_cache_key() -> None:
    """An unrounded float makes the args hash depend on the last bit of a haversine sum.

    A cassette recorded on one machine would then miss on another, and the failure would
    look like a flaky test rather than a key derived from noise.
    """
    route = Route(
        id="r",
        points=[
            RoutePoint(lat=37.795512345678, lon=-122.400087654321, cum_dist_m=0.0),
            RoutePoint(lat=37.795512345678, lon=-122.399087654321, cum_dist_m=88.0),
        ],
    )
    site = sample_points(route)[0]
    assert site.lat == round(37.795512345678, COORD_PRECISION)
    assert site.lon == round(-122.400087654321, COORD_PRECISION)


def test_cache_key_inputs_are_stable() -> None:
    """The cassette is worthless if these drift, so the hashes are pinned."""
    assert args_hash(nws_points_args(37.7955, -122.4)) == args_hash(
        nws_points_args(37.79550001, -122.40000001)
    )
    assert args_hash(nws_grid_args("MTR", 85, 105)) == args_hash(nws_grid_args("MTR", 85, 105))
    assert args_hash(open_meteo_args(37.7955, -122.4, DAY)) != args_hash(
        open_meteo_args(37.7955, -122.4, date(2026, 9, 13))
    )


# --- parsing ----------------------------------------------------------------


def test_a_three_hour_interval_becomes_three_hours() -> None:
    """NWS publishes over intervals, not instants. Forgetting that loses two thirds."""
    field = {
        "uom": "wmoUnit:degC",
        "values": [{"validTime": "2026-09-12T12:00:00+00:00/PT3H", "value": 18.0}],
    }
    hours = expand_intervals(field)
    assert len(hours) == 3
    assert all(value == 18.0 for value in hours.values())


def test_wind_in_kilometres_per_hour_is_converted() -> None:
    """Some offices report km/h and some m/s, and the difference is a factor of 3.6."""
    field = {
        "uom": "wmoUnit:km_h-1",
        "values": [{"validTime": "2026-09-12T12:00:00+00:00/PT1H", "value": 36.0}],
    }
    assert next(iter(expand_intervals(field).values())) == pytest.approx(10.0)


def test_a_null_value_is_skipped_rather_than_zeroed() -> None:
    field = {
        "uom": "wmoUnit:degC",
        "values": [
            {"validTime": "2026-09-12T12:00:00+00:00/PT1H", "value": None},
            {"validTime": "2026-09-12T13:00:00+00:00/PT1H", "value": 20.0},
        ],
    }
    hours = expand_intervals(field)
    assert len(hours) == 1
    assert next(iter(hours.values())) == 20.0


def _nws_payload() -> dict[str, Any]:
    def field(uom: str, value: float) -> dict[str, Any]:
        return {
            "uom": uom,
            "values": [{"validTime": "2026-09-12T12:00:00+00:00/PT2H", "value": value}],
        }

    return {
        "properties": {
            "temperature": field("wmoUnit:degC", 24.0),
            "dewpoint": field("wmoUnit:degC", 12.0),
            "relativeHumidity": field("wmoUnit:percent", 47.0),
            "windSpeed": field("wmoUnit:km_h-1", 18.0),
            "skyCover": field("wmoUnit:percent", 20.0),
            "probabilityOfPrecipitation": field("wmoUnit:percent", 5.0),
        }
    }


def test_an_nws_gridpoint_becomes_normalized_hours() -> None:
    hours = parse_nws_gridpoint(_nws_payload())
    assert len(hours) == 2
    first = hours[0]
    assert first.temp_c == 24.0
    assert first.relative_humidity_pct == 47.0
    assert first.cloud_cover_pct == 20.0
    assert first.wind_speed_ms == pytest.approx(5.0)


def test_cloud_cover_is_why_the_raw_gridpoint_endpoint_is_used() -> None:
    """`/forecast/hourly` carries no skyCover, and `sun_exposure` needs it to scale."""
    assert all(h.cloud_cover_pct is not None for h in parse_nws_gridpoint(_nws_payload()))


def test_open_meteo_parses_to_the_same_shape() -> None:
    payload = {
        "hourly": {
            "time": ["2026-09-12T12:00", "2026-09-12T13:00"],
            "temperature_2m": [24.0, 25.0],
            "relative_humidity_2m": [47.0, 44.0],
            "dew_point_2m": [12.0, 12.0],
            "wind_speed_10m": [5.0, 6.0],
            "cloud_cover": [20.0, 30.0],
            "precipitation_probability": [5.0, 5.0],
        }
    }
    hours = parse_open_meteo(payload)
    assert [h.temp_c for h in hours] == [24.0, 25.0]
    assert hours[0].cloud_cover_pct == 20.0


@pytest.mark.parametrize(
    ("unit", "expected"), [("km/h", 5.0), ("m/s", 18.0), (None, 5.0), ("knots", None)]
)
def test_open_meteo_wind_is_read_in_the_unit_the_response_states(
    unit: str | None, expected: float | None
) -> None:
    """km/h unless asked, and stored as m/s it was 3.6 times the wind on every plan."""
    payload: dict[str, Any] = {
        "hourly": {"time": ["2026-09-12T14:00"], "wind_speed_10m": [18.0]},
    }
    if unit is not None:
        payload["hourly_units"] = {"wind_speed_10m": unit}
    assert parse_open_meteo(payload)[0].wind_speed_ms == expected


def test_a_missing_open_meteo_column_is_none_not_zero() -> None:
    """Scope 12: unknown is not absent, and 0% cloud is a very different claim."""
    hours = parse_open_meteo({"hourly": {"time": ["2026-09-12T12:00"], "temperature_2m": [24.0]}})
    assert hours[0].temp_c == 24.0
    assert hours[0].cloud_cover_pct is None


# --- reading a forecast back ------------------------------------------------


def _site_forecast(cum_dist_m: float = 0.0, base_temp: float = 20.0) -> SiteForecast:
    return SiteForecast(
        site=ForecastSite(index=0, route_index=0, lat=37.8, lon=-122.4, cum_dist_m=cum_dist_m),
        provider="nws",
        hours=[
            HourlyPoint(
                time=NOON + timedelta(hours=i),
                temp_c=base_temp + i,
                cloud_cover_pct=10.0 * i,
                precip_probability_pct=100.0 if i else 0.0,
            )
            for i in range(4)
        ],
    )


def test_the_hour_between_two_hours_is_interpolated() -> None:
    half_past = _site_forecast().at(NOON + timedelta(minutes=30))
    assert half_past is not None
    assert half_past.temp_c == pytest.approx(20.5)
    assert half_past.cloud_cover_pct == pytest.approx(5.0)


def test_a_probability_is_taken_from_the_nearer_hour_not_blended() -> None:
    """A probability *for* the 13:00 hour is a statement about that hour, not an instant."""
    early = _site_forecast().at(NOON + timedelta(minutes=10))
    late = _site_forecast().at(NOON + timedelta(minutes=50))
    assert early is not None and late is not None
    assert early.precip_probability_pct == 0.0
    assert late.precip_probability_pct == 100.0


def test_a_time_beyond_the_horizon_returns_nothing_rather_than_the_last_hour() -> None:
    """A run planned three weeks out is outside any hourly forecast, and must say so."""
    assert _site_forecast().at(NOON + timedelta(days=20)) is None


def test_the_nearest_site_is_measured_along_the_route() -> None:
    """On an out-and-back a site 300 m away across the turnaround is 8 km away in fact.

    `utc_offset_hours=0.0` because this test is about *distance* and wants the clock out of
    the way — and stating it is now the only way to get that, which is the point of the
    field having no default (ADR 0045).
    """
    forecast = RouteForecast(
        sites=[_site_forecast(cum_dist_m=0.0, base_temp=10.0), _site_forecast(cum_dist_m=8000.0)],
        utc_offset_hours=0.0,
    )
    near = forecast.at_distance(500.0, NOON)
    far = forecast.at_distance(7800.0, NOON)
    assert near is not None and far is not None
    assert near.temp_c == 10.0
    assert far.temp_c == 20.0


def test_asking_for_a_whole_route_at_once_gives_what_asking_point_by_point_does() -> None:
    """Exactly, not approximately: the start-time sweep and `heat_stress` print one number."""
    patchy = _site_forecast(cum_dist_m=8000.0)
    hours = [*patchy.hours[:1], patchy.hours[1].model_copy(update={"cloud_cover_pct": None})]
    patchy = patchy.model_copy(update={"hours": [*reversed(patchy.hours[2:]), *hours]})
    forecast = RouteForecast(
        sites=[
            _site_forecast(cum_dist_m=0.0, base_temp=10.3),
            SiteForecast(site=_site_forecast(cum_dist_m=4000.0).site, reason="down"),
            patchy,
        ],
        utc_offset_hours=-5.0,
    )
    # From an hour before the first forecast to an hour after the last, through both ends.
    local = NOON - timedelta(hours=6)
    etas = [local + timedelta(minutes=7.3 * i) for i in range(41)] + [
        local + timedelta(hours=h) for h in range(6)
    ]
    marks = [i * 190.0 for i in range(len(etas))]
    for field in ("cloud_cover_pct", "temp_c", "wind_speed_ms"):
        one_by_one = [
            None if (hour := forecast.at_distance(m, eta)) is None else getattr(hour, field)
            for m, eta in zip(marks, etas, strict=True)
        ]
        together = [None if v != v else v for v in forecast.along(field, marks, etas).tolist()]
        assert together == one_by_one
    nowhen = forecast.model_copy(update={"utc_offset_hours": None})
    assert all(v != v for v in nowhen.along("temp_c", marks, etas))


# --- the two clocks (ADR 0045) ----------------------------------------------


class TestTheTwoClocks:
    """The bug ADR 0045 fixed: a naive local ETA read against naive UTC hours.

    Nothing in this suite fed NWS-parsed points into `at()` before — `_site_forecast` above
    labels itself `provider="nws"` but builds its `HourlyPoint`s by hand, so the stamps NWS
    actually produces never reached the comparison. That is the gap these close, and it is
    why the primary provider Scope §7.4 names had never run end to end: all seven golden
    cassettes record Open-Meteo only.
    """

    #: A Pacific NWS office writes its `validTime` with the offset attached. `fromisoformat`
    #: therefore returns a tz-**aware** datetime, where Open-Meteo's bare `2026-09-12T19:00`
    #: returns a naive one. Both name the same instant.
    PACIFIC = "2026-09-12T12:00:00-07:00/PT3H"

    def _nws_hours(self) -> list[HourlyPoint]:
        field = {"uom": "wmoUnit:degC", "values": [{"validTime": self.PACIFIC, "value": 24.0}]}
        return parse_nws_gridpoint({"properties": {"temperature": field}})

    def test_both_providers_produce_the_same_kind_of_stamp(self) -> None:
        """Naive UTC from both, or the comparison downstream is a coin toss."""
        nws = self._nws_hours()
        meteo = parse_open_meteo(
            {"hourly": {"time": ["2026-09-12T19:00"], "temperature_2m": [24.0]}}
        )
        assert nws[0].time.tzinfo is None
        assert meteo[0].time.tzinfo is None
        assert nws[0].time == meteo[0].time == datetime(2026, 9, 12, 19, 0)

    def test_an_nws_hour_fed_to_at_with_a_naive_eta_does_not_raise(self) -> None:
        """This raised `TypeError`, and `run_scorers` reported it as `scorer failed`.

        The regression that matters is not the exception: it is that a caught exception
        three layers from its cause is indistinguishable from a provider being down, so the
        primary path could stay broken for thirteen milestones without anybody seeing it.
        """
        site = SiteForecast(
            site=ForecastSite(index=0, route_index=0, lat=37.8, lon=-122.4, cum_dist_m=0.0),
            provider="nws",
            hours=self._nws_hours(),
        )
        assert site.at(datetime(2026, 9, 12, 19, 30)) is not None

    def test_a_known_local_time_selects_the_hour_a_human_would_name(self) -> None:
        """The round trip, stated in wall clocks rather than in arithmetic.

        Noon in San Francisco on 12 September 2026 is 19:00 UTC. A runner told "24 C at
        noon" must get the row NWS published for 12:00 Pacific — not the row numbered 12:00.
        """
        forecast = RouteForecast(
            sites=[
                SiteForecast(
                    site=ForecastSite(index=0, route_index=0, lat=37.8, lon=-122.4, cum_dist_m=0.0),
                    provider="nws",
                    hours=self._nws_hours(),
                )
            ],
            utc_offset_hours=-7.0,
        )
        at_noon_local = forecast.at_distance(0.0, datetime(2026, 9, 12, 12, 0))
        assert at_noon_local is not None
        assert at_noon_local.temp_c == 24.0

        # And the row numbered 12:00 is the one it used to return: 05:00 Pacific, before
        # the NWS block starts, which is outside the series entirely.
        assert forecast.sites[0].at(datetime(2026, 9, 12, 12, 0)) is None

    def test_an_eta_outside_the_fetched_window_is_absent_rather_than_clamped(self) -> None:
        """One UTC day of hours ends at local 17:00 at UTC-7, and nothing past it is guessed.

        `route_forecast` asks for the next UTC day too when it is given the arrivals
        (ADR 0075); this is what is left when that day could not be had.
        """
        hours = parse_open_meteo(
            {
                "hourly": {
                    "time": [f"2026-09-12T{h:02d}:00" for h in range(24)],
                    "temperature_2m": [17.0] * 24,
                }
            }
        )
        forecast = RouteForecast(
            sites=[
                SiteForecast(
                    site=ForecastSite(index=0, route_index=0, lat=37.8, lon=-122.4, cum_dist_m=0.0),
                    provider="open-meteo",
                    hours=hours,
                )
            ],
            utc_offset_hours=-7.0,
        )
        assert forecast.at_distance(0.0, datetime(2026, 9, 12, 16, 0)) is not None
        assert forecast.at_distance(0.0, datetime(2026, 9, 12, 17, 30)) is None

        entry = window_gap_entry(forecast, [None])
        assert entry is not None and not entry.checked
        assert "1 of 1 segments" in (entry.reason or "")
        assert window_gap_entry(forecast, [HourlyPoint(time=NOON)]) is None

    def test_no_resolved_offset_reads_as_absent_rather_than_as_utc(self) -> None:
        """A defaulted zero would look well-formed and be seven hours wrong.

        Absence is not zero (scope §12). `route_forecast` always fills the field, because
        `utc_offset_for` always answers and says how (ADR 0008); this is what happens when
        something else does not.
        """
        forecast = RouteForecast(sites=[_site_forecast()], utc_offset_hours=None)
        assert forecast.at_distance(0.0, NOON) is None

    def test_the_offset_is_subtracted_not_added(self) -> None:
        """The sign, pinned on its own, because getting it backwards is a 14-hour error."""
        assert to_utc(NOON, -7.0) == datetime(2026, 9, 12, 19, 0)
        assert to_utc(NOON, 1.0) == datetime(2026, 9, 12, 11, 0)


# --- fetching, offline ------------------------------------------------------


def test_offline_with_an_empty_cassette_reports_rather_than_raises(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One missing key must not take the whole scorer down, and must not pass silently."""
    monkeypatch.setenv(USER_AGENT_ENV_VAR, "longrun (test@example.com)")
    with SqliteCache(offline=True) as cache:
        forecast = route_forecast(_route(points=6), _ctx(tmp_path, cache), DAY)

    assert not forecast.answered
    assert forecast.providers == {"none": len(forecast.sites)}
    entries = forecast.coverage()
    assert entries and not entries[-1].checked
    assert "not in the cassette" in (entries[-1].reason or "")


def _record(path: Any, route: Route, times: list[str], temps: list[float]) -> int:
    """A cassette of Open-Meteo hours for every site on a route. Times are UTC, as fetched."""
    sites = sample_points(route)
    with SqliteCache(path) as recording:
        for site in sites:
            recording.put(
                "open_meteo.forecast",
                args_hash(open_meteo_args(site.lat, site.lon, DAY)),
                DAY.isoformat(),
                {
                    "hourly": {
                        "time": times,
                        "temperature_2m": temps,
                        "cloud_cover": [20.0 + 5.0 * i for i in range(len(times))],
                    }
                },
            )
    return len(sites)


def test_a_recorded_cassette_serves_the_forecast_offline(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mechanism a golden route runs on, exercised the same way.

    The ETA is **local**, the cassette is **UTC**, and the route is in California, so the
    row this selects is seven hours along from the one whose wall-clock number matches. It
    read 12:00 UTC for a 12:00 local ETA until ADR 0045.
    """
    monkeypatch.delenv(USER_AGENT_ENV_VAR, raising=False)
    route = _route(points=6, step_m=500.0)
    path = tmp_path / "cassette.sqlite"
    count = _record(
        path,
        route,
        ["2026-09-12T18:00", "2026-09-12T19:00", "2026-09-12T20:00"],
        [24.0, 25.0, 26.0],
    )

    with SqliteCache(path, offline=True) as cache:
        forecast = route_forecast(route, _ctx(tmp_path, cache), DAY)

    assert forecast.answered
    assert forecast.providers.get("open-meteo") == count
    assert forecast.utc_offset_hours == -7.0
    assert forecast.utc_offset_source == "zone America/Los_Angeles"

    # 12:00 in San Francisco on 12 September is 19:00 UTC, which is the middle row.
    reading = forecast.at_distance(0.0, NOON)
    assert reading is not None and reading.temp_c == 25.0


def test_nws_is_asked_with_the_projects_address_unless_it_is_set_to_blank(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scope 7.4 makes NWS primary, so an install nobody configured has to reach it."""
    monkeypatch.delenv(USER_AGENT_ENV_VAR, raising=False)
    assert user_agent() == DEFAULT_USER_AGENT
    assert "http" in DEFAULT_USER_AGENT and "@" not in DEFAULT_USER_AGENT
    monkeypatch.setenv(USER_AGENT_ENV_VAR, "  ")
    assert user_agent() is None


def _hours(day: date, temp: float) -> dict[str, Any]:
    return {
        "hourly": {
            "time": [f"{day.isoformat()}T{h:02d}:00" for h in range(24)],
            "temperature_2m": [temp] * 24,
        }
    }


class TestTheHoursAPlanNeeds:
    """ADR 0075: every UTC day the arrivals touch, from a provider that reaches them all."""

    def test_an_evening_plan_reads_the_next_utc_day(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(USER_AGENT_ENV_VAR, "")
        route = _route(points=6)
        start = datetime(2026, 9, 12, 16, 0)
        etas = [start + timedelta(minutes=30 * i) for i in range(6)]
        with SqliteCache() as cache:
            for site in sample_points(route):
                for day, temp in ((DAY, 20.0), (DAY + timedelta(days=1), 15.0)):
                    key = args_hash(open_meteo_args(site.lat, site.lon, day))
                    cache.put("open_meteo.forecast", key, day.isoformat(), _hours(day, temp))
            forecast = route_forecast(route, _ctx(tmp_path, cache), DAY, etas=etas)

        assert [forecast.at_distance(0.0, when) is not None for when in etas] == [True] * 6
        last = forecast.at_distance(0.0, etas[-1])
        assert last is not None and last.temp_c == 15.0

    def test_utc_days_are_the_plans_own_and_what_the_hours_touch(self) -> None:
        evening = datetime(2026, 9, 12, 17, 30)
        assert utc_days(DAY, -7.0) == [DAY]
        assert utc_days(DAY, -7.0, NOON) == [DAY]
        assert utc_days(DAY, -7.0, NOON, evening) == [DAY, DAY + timedelta(days=1)]
        assert utc_days(DAY, None, evening) == [DAY]

    @pytest.mark.parametrize(("nws_hours", "winner"), [(48, "nws"), (3, "open-meteo")])
    def test_nws_answers_only_when_it_reaches_the_last_arrival(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, nws_hours: int, winner: str
    ) -> None:
        """NWS stops seven days out. A plan it covers half of goes to Open-Meteo whole."""
        monkeypatch.setenv(USER_AGENT_ENV_VAR, "test")
        route = _route(points=2)
        etas = [NOON, NOON + timedelta(hours=2)]
        grid = {"properties": {"gridId": "MTR", "gridX": 1, "gridY": 2}}
        series = {
            "uom": "wmoUnit:degC",
            "values": [{"validTime": f"2026-09-12T17:00:00+00:00/PT{nws_hours}H", "value": 30}],
        }
        with SqliteCache() as cache:
            for site in sample_points(route):
                points_key = args_hash(nws_points_args(site.lat, site.lon))
                cache.put("nws.points", points_key, STATIC_DAY, grid)
                key = args_hash(open_meteo_args(site.lat, site.lon, DAY))
                cache.put("open_meteo.forecast", key, DAY.isoformat(), _hours(DAY, 20.0))
            cache.put(
                "nws.gridpoints",
                args_hash(nws_grid_args("MTR", 1, 2)),
                DAY.isoformat(),
                {"properties": {"temperature": series}},
            )
            forecast = route_forecast(route, _ctx(tmp_path, cache), DAY, etas=etas)
        assert set(forecast.providers) == {winner}


#: A place in each region there is a graph for, and so in each zone.
PLACES = {
    "bayarea": (37.7749, -122.4194),
    "boston": (42.3601, -71.0589),
    "kcmetro": (39.0997, -94.5786),
    "ozarks": (36.3729, -94.2088),
    "pdxvan": (45.5152, -122.6784),
    "phoenix": (33.4484, -112.0740),
}
EPOCH = datetime(2026, 1, 1)


def _since(utc: datetime) -> float:
    """A temperature that says which hour it is, and is a straight line between two."""
    return (utc - EPOCH) / timedelta(hours=1)


def _serve(monkeypatch: pytest.MonkeyPatch, today: date) -> None:
    """Both providers as they are: a week from today, and a UTC day of 24 hours."""

    def get(url: str, params: dict[str, Any] | None, headers: dict[str, str]) -> Any:
        if "/points/" in url:
            return {"properties": {"gridId": "X", "gridX": 1, "gridY": 1}}
        if "/gridpoints/" in url:
            begin = datetime.combine(today, datetime.min.time())
            hours = [begin + timedelta(hours=n) for n in range(7 * 24)]
            values = [
                {"validTime": f"{t.isoformat()}+00:00/PT1H", "value": _since(t)} for t in hours
            ]
            return {"properties": {"temperature": {"uom": "wmoUnit:degC", "values": values}}}
        assert params is not None
        begin = datetime.fromisoformat(params["start_date"])
        hours = [begin + timedelta(hours=n) for n in range(24)]
        return {
            "hourly": {
                "time": [t.isoformat() for t in hours],
                "temperature_2m": [_since(t) for t in hours],
            }
        }

    monkeypatch.setenv(USER_AGENT_ENV_VAR, "test")
    monkeypatch.setattr("longrun.core.data.forecast._get_json", get)


@pytest.mark.parametrize("region", PLACES)
@pytest.mark.parametrize(
    "day",
    [date(2026, 7, 15), date(2026, 11, 1), date(2026, 12, 31), date(2027, 3, 14)],
    ids=["summer", "clocks back", "new year", "clocks forward"],
)
@pytest.mark.parametrize("ahead", [1, 5, 11], ids=["in the week", "week ends in it", "past it"])
def test_every_hour_of_a_run_has_the_weather_of_that_hour(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, region: str, day: date, ahead: int
) -> None:
    """Whatever hour it starts and ends in, here and in UTC. A run that ended in the last hour
    of a UTC day had none: 708 hard heat flags in Phoenix at 12:00, and 0 at 12:15."""
    _serve(monkeypatch, day - timedelta(days=ahead))
    lat, lon = PLACES[region]
    ends = [RoutePoint(lat=lat, lon=lon + n / 1000, cum_dist_m=n * 80.0) for n in (0, 1)]
    line = Route(id="r", points=ends)
    zone = ZoneInfo(str(tzfpy.get_tz(lon, lat)))
    midnight = datetime.combine(day, datetime.min.time())
    lengths = (40, 227, 14 * 60, 50 * 60)
    # Every quarter of an hour of the day between the cases, each with the next length.
    quarters = range((ahead + day.month) % 6, 96, 6)
    runs = [(midnight + timedelta(minutes=15 * n + 3), lengths[n // 6 % 4]) for n in quarters]
    with SqliteCache() as cache:
        for start, minutes in runs:
            begun = start.replace(tzinfo=zone).astimezone(UTC).replace(tzinfo=None)
            run = [timedelta(minutes=minutes * n / 20) for n in range(21)]
            ctx = replace(_ctx(tmp_path, cache, 100_000), clock=FrozenClock(start))
            etas = [start + each for each in run]
            forecast = route_forecast(line, ctx, day, etas=etas)
            read = [forecast.at_distance(0.0, eta) for eta in etas]
            assert None not in read, (start, minutes)
            assert [r.temp_c for r in read if r] == pytest.approx(
                [_since(begun + each) for each in run]
            ), (start, minutes)


def test_hours_that_miss_the_run_are_never_taken_over_hours_that_reach_some_of_it(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The day after would not come. This week's hours were kept, and none of the run was read."""
    _serve(monkeypatch, date(2026, 9, 1))
    from longrun.core.data import forecast as module

    whole = module._get_json

    def without_tomorrow(url: str, params: Any, headers: Any) -> Any:
        if params and params["start_date"] != DAY.isoformat():
            raise RuntimeError("no such day")
        return whole(url, params, headers)

    monkeypatch.setattr(module, "_get_json", without_tomorrow)
    etas = [NOON + timedelta(minutes=30 * n) for n in range(12)]  # to 17:30, 00:30 UTC
    with SqliteCache() as cache:
        read = route_forecast(_route(points=6), _ctx(tmp_path, cache), DAY, etas=etas)
    assert set(read.providers) == {"open-meteo"}
    assert [read.at_distance(0.0, eta) is not None for eta in etas] == [True] * 9 + [False] * 3


def test_nothing_is_read_across_a_day_that_did_not_come() -> None:
    hours = [HourlyPoint(time=NOON + timedelta(hours=n), temp_c=20.0) for n in (0, 1, 25, 26)]
    site = SiteForecast(
        site=ForecastSite(index=0, route_index=0, lat=0, lon=0, cum_dist_m=0), hours=hours
    )
    ends = (NOON, NOON + timedelta(hours=26))
    assert (
        site.at(NOON + timedelta(hours=1)) is not None
        and site.at(NOON + timedelta(hours=9)) is None
    )
    assert not site.covers(ends) and 0 < site.reach(ends) < 0.3
    along = RouteForecast(sites=[site], utc_offset_hours=0.0).along(
        "temp_c", [0.0] * 4, [NOON + timedelta(hours=n) for n in (1, 9, 25, 26)]
    )
    assert np.isnan(along).tolist() == [False, True, False, False]


def test_an_hour_without_a_temperature_is_not_given_the_one_beyond_a_gap() -> None:
    """The start-time sweep reads the whole line at once, and took 20 degrees from seven hours on
    where a reading at a time had none (results/126)."""
    hours = [
        HourlyPoint(time=NOON + timedelta(hours=n), temp_c=temp)
        for n, temp in ((0, None), (7, 20.0), (8, None), (10, 22.0))
    ]
    site = SiteForecast(
        site=ForecastSite(index=0, route_index=0, lat=0, lon=0, cum_dist_m=0), hours=hours
    )
    forecast = RouteForecast(sites=[site], utc_offset_hours=0.0)
    etas = [NOON + timedelta(hours=n) for n in (0, 3, 7, 8, 9, 10)]
    alone = [None if (h := forecast.at_distance(0.0, eta)) is None else h.temp_c for eta in etas]
    together = [None if v != v else v for v in forecast.along("temp_c", [0.0] * 6, etas).tolist()]
    assert together == alone == [None, None, 20.0, 22.0, 22.0, 22.0]


def test_the_budget_stops_the_sweep_and_says_so(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resource decision, reported — not a scorer that dies partway along a route."""
    monkeypatch.delenv(USER_AGENT_ENV_VAR, raising=False)
    with SqliteCache(offline=False) as cache:
        ctx = _ctx(tmp_path, cache, api_calls_max=0)
        forecast = route_forecast(_route(points=6), ctx, DAY)

    assert not forecast.answered
    reasons = {site.reason for site in forecast.sites}
    assert any("budget exhausted" in (reason or "") for reason in reasons)


def test_the_points_lookup_is_keyed_without_a_date() -> None:
    """A coordinate's forecast grid has no vintage; keying it by day multiplies cassettes."""
    assert STATIC_DAY == "static"


class TestADayAServiceDoesNotHave:
    """A forecast ends two weeks out and starts three months back (ADR 0114).

    Every site was asked for every line and refused, and each refusal was charged: a loop dated
    in March spent 156 of its 200 calls so, and had none left for its turns.
    """

    FAR = date(2027, 3, 6)
    TODAY = date(2026, 12, 25)

    def _serve(self, monkeypatch: pytest.MonkeyPatch, says: str | None = None) -> list[str]:
        """Open-Meteo as it answered on 2026-12-25: a 400 that names the days it has."""
        asked: list[str] = []
        held = {
            FORECAST.url: ("2026-09-23", "2027-01-09"),
            ARCHIVE.url: ("1940-01-01", "2026-12-25"),
            AIR.url: ("2013-01-01", "2026-12-31"),
        }

        def handle(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
            root = str(request.url.copy_with(query=None))
            asked.append(root)
            if root not in held:
                return httpx.Response(404, request=request)
            first, last = held[root]
            day = request.url.params["start_date"]
            if not first <= day <= last:
                why = says or (
                    f"Parameter 'start_date' is out of allowed range from {first} to {last}"
                )
                return httpx.Response(400, json={"error": True, "reason": why}, request=request)
            hours = [f"{day}T{hour:02d}:00" for hour in range(24)]
            hourly = {"time": hours, "temperature_2m": [12.0] * 24, "us_aqi": [30.0] * 24}
            return httpx.Response(200, json={"hourly": hourly}, request=request)

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
        return asked

    def _ask(self, ctx: ScorerContext, day: date) -> tuple[RouteForecast, RouteAirQuality]:
        """What scoring one more line asks: every site, of the weather and of the air."""
        etas = [datetime.combine(day, time(9)), datetime.combine(day, time(12))]
        found = route_forecast(_route(), ctx, day, etas=etas)
        return found, route_air_quality(_route(), ctx, day, etas=etas)

    def test_a_day_past_them_all_is_asked_of_nobody(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        asked = self._serve(monkeypatch)
        ctx = _ctx(tmp_path, SqliteCache())
        ctx.made_on = self.TODAY
        weather, air = self._ask(ctx, self.FAR)
        assert asked == [] and ctx.budget.api_calls_used == 0
        assert not weather.answered and not air.answered
        [entry] = weather.coverage()
        assert "the National Weather Service does not reach 2027-03-06 yet" in str(entry.reason)
        assert "so refresh this plan on or after 2027-02-19" in str(entry.reason)
        assert "does not reach 2027-03-06 yet (it goes 6 days ahead)" in str(air.coverage())

    def test_a_run_into_a_day_past_them_all_says_when_to_ask_again(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """To 23:00 on the last day there is, and its last hours are on the next one in UTC."""
        self._serve(monkeypatch)
        ctx = _ctx(tmp_path, SqliteCache())
        ctx.made_on, last = self.TODAY, date(2027, 1, 9)
        etas = [datetime.combine(last, time(12)), datetime.combine(last, time(23))]
        forecast = route_forecast(_route(), ctx, last, etas=etas)
        assert forecast.answered
        entry = window_gap_entry(forecast, [forecast.at_distance(0.0, eta) for eta in etas])
        assert entry is not None and "do not cover 1 of 2" in str(entry.reason)
        assert "Open-Meteo does not reach 2027-01-10 yet" in str(entry.reason)
        assert "refresh this plan on or after 2026-12-26" in str(entry.reason)

    @pytest.mark.parametrize("says", [None, "no such day"])
    def test_a_refusal_is_remembered_for_the_plan(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, says: str | None
    ) -> None:
        """With no day to reckon from, each is asked by the requests in flight and by no other,
        whether or not it says which days it has."""
        monkeypatch.setenv(USER_AGENT_ENV_VAR, "")
        asked = self._serve(monkeypatch, says)
        ctx = _ctx(tmp_path, SqliteCache())
        self._ask(ctx, self.FAR)
        first = Counter(asked)
        assert max(first.values()) <= AHEAD_AT_ONCE
        for _ in range(3):
            weather, _ = self._ask(ctx, self.FAR)
        assert Counter(asked) == first
        assert "2027-03-06" in str(weather.coverage()[0].reason)

    def test_one_place_refused_for_itself_says_nothing_of_the_day(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        def refuse(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, request=request)

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
        ctx = _ctx(tmp_path, SqliteCache())
        ctx.made_on = self.TODAY
        self._ask(ctx, self.TODAY)
        assert not ctx.budget.days_held and not ctx.budget.days_refused

    def test_a_day_that_is_over_is_read_from_the_archive(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """A cassette's date slides out of the forecast's window, and the archive holds the same
        hours. Without the day of asking, one refusal a request in flight finds that out."""
        for made_on, most in ((self.TODAY, 0), (None, AHEAD_AT_ONCE)):
            asked = self._serve(monkeypatch)
            ctx = _ctx(tmp_path, SqliteCache())
            ctx.made_on = made_on
            monkeypatch.setenv(USER_AGENT_ENV_VAR, "")
            weather, _ = self._ask(ctx, date(2026, 1, 15))
            assert weather.answered and Counter(asked)[FORECAST.url] <= most

    def test_offline_a_day_nobody_had_is_not_called_unrecorded(self, tmp_path: Any) -> None:
        ctx = _ctx(tmp_path, SqliteCache(offline=True))
        ctx.made_on = self.TODAY
        weather, air = self._ask(ctx, self.FAR)
        assert "not in the cassette" not in str([*weather.coverage(), *air.coverage()])
        near, _ = self._ask(ctx, self.TODAY)
        assert "not in the cassette" in str(near.coverage())


# --- a second line over the same ground (ADR 0090) ---------------------------


def test_a_line_moved_by_a_street_asks_about_the_places_already_asked(tmp_path: Any) -> None:
    """A detour shifts every later site a little. Each used to be two new calls."""
    route = _route(points=40)
    moved = route.model_copy(
        update={
            "points": [p.model_copy(update={"lat": p.lat + 0.004}) for p in route.points]
        }  # about 440 m north
    )
    far = route.model_copy(
        update={"points": [p.model_copy(update={"lat": p.lat + 0.02}) for p in route.points]}
    )
    with SqliteCache() as cache:
        ctx = _ctx(tmp_path, cache)
        first = sites_for(route, ctx, "forecast", spacing_m=5000.0, max_points=24)
        second = sites_for(moved, ctx, "forecast", spacing_m=5000.0, max_points=24)
        third = sites_for(far, ctx, "forecast", spacing_m=5000.0, max_points=24)
        elsewhere = sites_for(moved, ctx, "air", spacing_m=5000.0, max_points=24)

    assert SAME_PLACE_M >= 440.0
    assert first == sample_points(route, spacing_m=5000.0)
    assert [(s.lat, s.lon) for s in second] == [(s.lat, s.lon) for s in first]
    assert [s.cum_dist_m for s in second] == [s.cum_dist_m for s in first]
    assert third == sample_points(far, spacing_m=5000.0)
    # Another provider was never asked there, so it is asked where the line now goes.
    assert elsewhere == sample_points(moved, spacing_m=5000.0)


def test_a_provider_that_stops_answering_is_not_waited_for_at_every_site(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NWS timing out cost ten seconds a site, in each of five scorers, in every pass."""
    import httpx

    asked: list[str] = []

    def get(url: str, params: Any, headers: Any) -> Any:
        asked.append(url)
        if "weather.gov" in url:
            raise httpx.ReadTimeout("slow")
        return {"hourly": {"time": ["2026-09-12T19:00"], "temperature_2m": [20.0]}}

    monkeypatch.setattr("longrun.core.data.forecast._get_json", get)
    monkeypatch.setenv(USER_AGENT_ENV_VAR, "test agent")
    route = _route(points=60)
    with SqliteCache() as cache:
        ctx = _ctx(tmp_path, cache)
        forecast = route_forecast(route, ctx, DAY)
        first = sum("weather.gov" in url for url in asked)
        route_forecast(route, ctx, DAY)

    # Asked about several sites at once, so waited for once; and then not again in this plan.
    assert len(forecast.sites) > AHEAD_AT_ONCE
    assert 1 <= first <= AHEAD_AT_ONCE
    assert sum("weather.gov" in url for url in asked) == first
    # The second source still answered for every site.
    assert forecast.providers == {"open-meteo": len(forecast.sites)}


def test_the_source_with_nothing_behind_it_is_given_a_second_chance(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One slow answer is not an outage, and there is nobody else to ask. Two are."""
    import httpx

    asked: list[str] = []

    def get(url: str, params: Any, headers: Any) -> Any:
        asked.append(url)
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr("longrun.core.data.forecast._get_json", get)
    route = _route(points=60)
    with SqliteCache() as cache:
        ctx = _ctx(tmp_path, cache)
        forecast = route_forecast(route, ctx, DAY)
        route_forecast(route, ctx, DAY)

    assert len(forecast.sites) > MAX_SILENCES
    assert sum(url == OPEN_METEO_ROOT for url in asked) == MAX_SILENCES
    assert forecast.providers == {"none": len(forecast.sites)}
    assert all("slow" in (site.reason or "") for site in forecast.sites)


def test_a_provider_with_nothing_for_one_place_is_still_asked_about_the_next(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 404 is an answer: this point is outside its area. The next may not be."""
    import httpx

    asked: list[str] = []

    def get(url: str, params: Any, headers: Any) -> Any:
        asked.append(url)
        request = httpx.Request("GET", url)
        raise httpx.HTTPStatusError(
            "no", request=request, response=httpx.Response(404, request=request)
        )

    monkeypatch.setattr("longrun.core.data.forecast._get_json", get)
    monkeypatch.setenv(USER_AGENT_ENV_VAR, "test agent")
    with SqliteCache() as cache:
        forecast = route_forecast(_route(points=60), _ctx(tmp_path, cache), DAY)

    assert sum("weather.gov" in url for url in asked) == len(forecast.sites)


def _open_meteo_answer() -> dict[str, Any]:
    return {
        "hourly_units": {"wind_speed_10m": "km/h"},
        "hourly": {
            "time": [f"{DAY.isoformat()}T{h:02d}:00" for h in range(24)],
            "temperature_2m": [20.0] * 24,
        },
    }


@pytest.mark.parametrize("at_once", [1, AHEAD_AT_ONCE])
@pytest.mark.parametrize("failure", ["timeout", 503])
def test_an_nws_that_hangs_or_breaks_is_asked_once_a_plan(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, failure: str | int, at_once: int
) -> None:
    """Ten seconds a question, over every site and five scorers, was the plan's whole clock.

    Several sites are asked at once, and those in flight when the first fails fail with it: one
    wait. How many got off before that is the machine's to say, so here it is one or all of them.
    """
    from threading import Barrier

    import httpx

    from longrun.core.data.alerts import route_alerts

    monkeypatch.setattr("longrun.core.data.cache.AHEAD_AT_ONCE", at_once)
    in_flight = Barrier(at_once, timeout=30.0)
    asked: list[str] = []

    def get(url: str, **_: Any) -> httpx.Response:
        request = httpx.Request("GET", url)
        if request.url.host != "api.weather.gov":
            return httpx.Response(200, json=_open_meteo_answer(), request=request)
        asked.append(url)
        if "/points/" in url:
            in_flight.wait()
        if failure == "timeout":
            raise httpx.ReadTimeout("The read operation timed out", request=request)
        return httpx.Response(int(failure), request=request)

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.delenv(USER_AGENT_ENV_VAR, raising=False)
    route = _route(points=30, step_m=1000.0)
    with SqliteCache() as cache:
        ctx = _ctx(tmp_path, cache)
        forecasts = [route_forecast(route, ctx, DAY) for _ in range(3)]
        alerts = route_alerts(route, ctx, DAY)

        # Once for the forecast and once for the alerts, which are a service of their own.
        assert len(asked) == at_once + 1 and asked[-1].endswith("/alerts/active")
        assert len(forecasts[0].sites) > at_once
        for forecast in forecasts:
            assert forecast.providers == {"open-meteo": len(forecast.sites)}
        assert not alerts.answered and len(alerts.reasons) == 1

        # The next plan has a budget of its own and asks for itself.
        route_forecast(route, _ctx(tmp_path, cache), DAY)
        assert len(asked) == 2 * at_once + 1


def test_a_broken_gridpoint_does_not_silence_the_alerts(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from longrun.core.data.alerts import route_alerts

    def get(url: str, **_: Any) -> httpx.Response:
        request = httpx.Request("GET", url)
        if request.url.host != "api.weather.gov":
            return httpx.Response(200, json=_open_meteo_answer(), request=request)
        if url.endswith(("/alerts/active", "/zones")):
            return httpx.Response(200, json={"features": []}, request=request)
        return httpx.Response(500, request=request)

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.delenv(USER_AGENT_ENV_VAR, raising=False)
    route = _route(points=30, step_m=1000.0)
    with SqliteCache() as cache:
        ctx = _ctx(tmp_path, cache)
        ctx.made_on = DAY
        route_forecast(route, ctx, DAY)
        assert route_alerts(route, ctx, DAY).answered


def test_an_nws_that_refuses_one_point_is_still_asked_about_the_next(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    asked: list[str] = []

    def get(url: str, **_: Any) -> httpx.Response:
        request = httpx.Request("GET", url)
        if request.url.host != "api.weather.gov":
            return httpx.Response(200, json=_open_meteo_answer(), request=request)
        asked.append(url)
        return httpx.Response(404, request=request)

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.delenv(USER_AGENT_ENV_VAR, raising=False)
    with SqliteCache() as cache:
        forecast = route_forecast(_route(points=30, step_m=1000.0), _ctx(tmp_path, cache), DAY)
    assert len(asked) == len(forecast.sites) > 2


def test_a_provider_that_goes_does_not_take_back_what_it_said(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two new places Open-Meteo would not answer for took the weather off the whole line, and
    693 hard heat flags with it. NWS had hours, for this week and not for July (ADR 0090)."""
    import httpx

    up = True

    def get(url: str, params: Any, headers: Any) -> Any:
        if "/points/" in url:
            return {"properties": {"gridId": "PSR", "gridX": 1, "gridY": len(url)}}
        if "weather.gov" in url:
            hours = [{"validTime": "2026-12-25T00:00:00+00:00/PT24H", "value": 10.0}]
            return {"properties": {"temperature": {"uom": "wmoUnit:degC", "values": hours}}}
        if not up:
            raise httpx.ConnectError("gone")
        times = [f"2026-09-12T{hour:02d}:00" for hour in range(24)]
        return {"hourly": {"time": times, "temperature_2m": [41.0] * 24}}

    monkeypatch.setattr("longrun.core.data.forecast._get_json", get)
    monkeypatch.setenv(USER_AGENT_ENV_VAR, "test agent")
    line = _route(points=60)
    # The same line with its second half two kilometres north: some places held, some new.
    half = len(line.points) // 2
    detour = line.model_copy(
        update={
            "points": [
                p if i < half else p.model_copy(update={"lat": p.lat + 0.02})
                for i, p in enumerate(line.points)
            ]
        }
    )
    with SqliteCache() as cache:
        ctx = _ctx(tmp_path, cache)
        ctx.utc_offset_hours = -7.0
        etas = [NOON - timedelta(hours=2), NOON]
        assert route_forecast(line, ctx, DAY, etas=etas).providers.keys() == {"open-meteo"}
        up = False
        forecast = route_forecast(detour, ctx, DAY, etas=etas)

    held = [s for s in forecast.sites if s.provider == "open-meteo"]
    assert len(held) >= 3 and len(forecast.sites) - len(held) >= MAX_SILENCES
    # This week's hours at the new places do not stand between them and the plan's own.
    for point in detour.points:
        reading = forecast.at_distance(point.cum_dist_m, NOON)
        assert reading is not None and reading.temp_c == 41.0
    said = " ".join(str(entry) for entry in forecast.coverage())
    assert "ConnectError" in said and f"{len(held)} of {len(forecast.sites)} sites" in said
