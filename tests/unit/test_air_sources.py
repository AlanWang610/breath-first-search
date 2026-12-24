"""AirNow, PurpleAir and the model behind them, without a network (scope 7.4; ADR 0075).

The AirNow rows are real: cut from EPA's files as downloaded on 2026-12-24, columns intact.
PurpleAir's payload has the shape its API documents, since nobody here holds a key.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import pytest

from longrun.core.data import airnow, purpleair
from longrun.core.data.air import AirHour, AirSite, air_args, route_air_quality
from longrun.core.data.cache import SqliteCache, args_hash
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.data.forecast import ForecastSite, sample_points
from longrun.core.geo.segments import segment_route
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.profile import PreferenceProfile
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.scorers.air_quality import AIRNOW, MODEL, air_quality

DAY = date(2026, 12, 24)
START = datetime(2026, 12, 24, 15, 0)
CELL = {"lat": 45, "lon": -123}

REPORTING_AREAS = "\n".join(
    [
        "12/24/26|12/23/26||PST|-1|Y|Y|Portland|OR|45.5380|-122.6560|PM2.5|49|Good|No||Oregon DEQ",
        "12/24/26|12/24/26|13:00|PST|0|O|Y|Portland|OR|45.5380|-122.6560|PM2.5|23|Good|No||"
        "Oregon DEQ",
        "12/24/26|12/24/26||PST|0|F|Y|Portland|OR|45.5380|-122.6560|PM2.5|50|Good|No||Oregon DEQ",
        "12/24/26|12/24/26||PST|0|F|N|Portland|OR|45.5380|-122.6560|OZONE|37|Good|No||Oregon DEQ",
        "12/24/26|12/25/26||PST|1|F|Y|Portland|OR|45.5380|-122.6560|PM2.5||Moderate|No||Oregon DEQ",
        "12/24/26|12/24/26||CST|0|F|Y|Kansas City|MO|39.1220|-94.5520|PM2.5||Good|No||MARC",
        "a line that is not a record",
    ]
)

HOURLY = "\n".join(
    [
        '"AQSID","SiteName","Latitude","Longitude","ValidDate","ValidTime","PM25","PM25_Unit"',
        '"1","SE Lafayette","45.4965","-122.6034","12/24/2026","19:00","4.2","UG/M3"',
        '"2","No reading","45.5000","-122.6500","12/24/2026","19:00","",""',
        '"3","Troost","39.10465","-94.57055","12/24/2026","19:00","2.3","UG/M3"',
    ]
)


def _route() -> Route:
    return Route(
        id="r",
        points=[
            RoutePoint(lat=45.52, lon=-122.68 + i * 0.0005, cum_dist_m=i * 39.0, ele_m=20.0)
            for i in range(21)
        ],
    )


def _ctx(tmp_path: Any, cache: SqliteCache) -> ScorerContext:
    return ScorerContext(
        layers=FileLayerStore(tmp_path),
        rasters=FileRasterStore(tmp_path),
        cache=cache,
        clock=FrozenClock(START),
        coverage=CoverageManifest(),
        profile=PreferenceProfile(),
        budget=Budget(),
        utc_offset_hours=-8.0,
    )


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """AirNow's files, by the URL they are asked for. The newest hour is not out yet."""
    asked: list[str] = []

    def get(url: str, ctx: Any) -> str | None:
        asked.append(url)
        if url.endswith("20261224/reportingarea.dat"):
            return REPORTING_AREAS
        return HOURLY if url.endswith("HourlyAQObs_2026122419.dat") else None

    monkeypatch.setattr(airnow, "_get_text", get)
    return asked


# --- AirNow -----------------------------------------------------------------


def test_only_the_forecast_and_observed_rows_near_the_route_are_kept() -> None:
    rows = airnow.parse_reporting_areas(REPORTING_AREAS, CELL)
    assert {row["area"] for row in rows} == {"Portland, OR"}
    assert sorted(row["type"] for row in rows) == ["F", "F", "F", "O"]


def test_a_days_aqi_is_its_worst_pollutant_and_a_bare_category_stays_one() -> None:
    rows = airnow.parse_reporting_areas(REPORTING_AREAS, CELL)
    today = airnow.area_forecasts(rows, DAY)[0]
    assert (today.aqi, today.pollutant, today.category) == (50.0, "PM2.5", "Good")
    tomorrow = airnow.area_forecasts(rows, DAY + timedelta(days=1))[0]
    assert tomorrow.aqi is None and tomorrow.category == "Moderate"
    assert airnow.area_forecasts(rows, DAY + timedelta(days=9)) == []


def test_monitors_without_a_reading_are_left_out() -> None:
    assert [r["name"] for r in airnow.parse_monitors(HOURLY, CELL)] == ["SE Lafayette"]


def test_the_newest_hour_is_read_off_the_file_and_stepped_back_from(
    tmp_path: Any, served: list[str]
) -> None:
    """A row's 13:00 PST is the end of its hour: 20:00 UTC began it, and that file is late."""
    with SqliteCache() as cache:
        found = airnow.route_airnow(_route(), _ctx(tmp_path, cache), DAY, -8.0)
        hours = [url[-14:-4] for url in served if "Hourly" in url]
        assert hours == ["2026122420", "2026122419"]
        assert found.observed_at == datetime(2026, 12, 24, 19, 0)
        monitor = found.monitor_near(45.52, -122.68)
        assert monitor is not None and monitor.pm2_5 == 4.2

        served.clear()
        assert airnow.route_airnow(_route(), _ctx(tmp_path, cache), DAY, -8.0) == found
        assert served == [], "a second plan reads the cache"


def test_a_day_not_begun_is_read_from_todays_file(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ahead = DAY + timedelta(days=1)
    files = {"today/reportingarea.dat": REPORTING_AREAS}
    monkeypatch.setattr(
        airnow, "_get_text", lambda url, ctx: files.get(url.partition("airnow/")[2])
    )
    with SqliteCache() as cache:
        found = airnow.route_airnow(_route(), _ctx(tmp_path, cache), ahead, -8.0)
    area = found.area_near(45.52, -122.68)
    assert area is not None and area.category == "Moderate"
    assert "no hourly file" in (found.observed_reason or "")


# --- the scorer -------------------------------------------------------------


def _modelled(cache: SqliteCache, aqi: float = 29.0) -> None:
    for day in (DAY, DAY + timedelta(days=1)):
        hours = [f"{day.isoformat()}T{h:02d}:00" for h in range(24)]
        hourly = {"time": hours, "us_aqi": [aqi] * 24, "pm2_5": [6.6] * 24, "pm10": [8.0] * 24}
        for site in sample_points(_route(), spacing_m=10_000.0):
            key = args_hash(air_args(site.lat, site.lon, day))
            cache.put("open_meteo.air_quality", key, day.isoformat(), {"hourly": hourly})


def _score(ctx: ScorerContext) -> Any:
    route = _route()
    etas = [START + timedelta(seconds=15 * i) for i in range(len(route.points))]
    return air_quality(route, segment_route(route, way_ids=[1] * 21), ctx, etas)


def test_the_agencys_forecast_leads_and_the_model_stands_beside_it(
    tmp_path: Any, served: list[str]
) -> None:
    with SqliteCache() as cache:
        _modelled(cache)
        result = _score(_ctx(tmp_path, cache))
    first = result.measurements[0].values
    assert (first["us_aqi"], first["aqi_source"], first["modelled_us_aqi"]) == (50.0, AIRNOW, 29.0)
    assert first["observed_pm2_5_ug_m3"] == 4.2 and first["pm2_5_ug_m3"] == 6.6
    lines = {(c.source, c.kind): c for c in result.coverage}
    assert "Oregon DEQ" in (lines["airnow", "aqi_forecast"].reason or "")
    assert "preliminary" in (lines["airnow", "pm2_5_observed"].reason or "")
    assert not lines["purpleair", "pm2_5_observed"].checked
    assert purpleair.KEY_ENV_VAR in (lines["purpleair", "pm2_5_observed"].reason or "")


def test_without_airnow_the_model_answers_and_the_plan_says_so(tmp_path: Any) -> None:
    with SqliteCache(offline=False) as recording:
        _modelled(recording)
        recording._offline = True  # the network is off; what was recorded still answers
        result = _score(_ctx(tmp_path, recording))
    assert result.measurements[0].values["aqi_source"] == MODEL
    summary = next(m for m in result.measurements if m.segment_id == ROUTE_SUMMARY_ID).values
    assert summary["max_us_aqi"] == 29.0 and summary["max_observed_pm2_5_ug_m3"] is None
    airnow_lines = [c for c in result.coverage if c.source == "airnow"]
    assert len(airnow_lines) == 2 and not any(c.checked for c in airnow_lines)


def test_an_evening_reads_the_next_utc_day_of_the_model(tmp_path: Any) -> None:
    with SqliteCache() as cache:
        _modelled(cache)
        etas = [START, START + timedelta(hours=4)]
        air = route_air_quality(_route(), _ctx(tmp_path, cache), DAY, etas=etas)
        assert air.at_distance(0.0, etas[1]) is not None


def test_an_hour_the_model_did_not_give_is_absent_rather_than_the_nearest_one() -> None:
    site = ForecastSite(index=0, route_index=0, lat=45.5, lon=-122.6, cum_dist_m=0.0)
    series = AirSite(site=site, hours=[AirHour(time=datetime(2026, 12, 24, 23), us_aqi=40.0)])
    assert series.at(datetime(2026, 12, 25, 0, 0)) is not None
    assert series.at(datetime(2026, 12, 25, 3, 0)) is None


# --- PurpleAir --------------------------------------------------------------

SENSORS = {
    "api_version": "V1.0.11-0.0.49",
    "location_types": ["outside", "inside"],
    "fields": ["sensor_index", *purpleair.FIELDS],
    "data": [
        [1, 45.5201, -122.6799, 0, 100, 60, 20.0],
        [2, 45.5201, -122.6799, 1, 100, 60, 90.0],
        [3, 45.5201, -122.6799, 0, 30, 60, 400.0],
        [4, 45.5201, -122.6799, 0, 100, None, 12.0],
    ],
}


def test_only_an_outdoor_sensor_that_agrees_with_itself_is_read() -> None:
    found = purpleair.parse_sensors(SENSORS)
    assert [s.pm2_5 for s in found] == [pytest.approx(0.524 * 20.0 - 0.0862 * 60 + 5.75)]


def test_the_correction_does_not_go_below_zero() -> None:
    assert purpleair.corrected(0.0, 100.0) == 0.0


def test_the_key_is_sent_and_never_cached(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    sent: dict[str, Any] = {}

    def get(url: str, **kwargs: Any) -> httpx.Response:
        sent.update(kwargs, url=url)
        return httpx.Response(200, json=SENSORS, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setenv(purpleair.KEY_ENV_VAR, "a-secret")
    path = tmp_path / "cache.sqlite"
    with SqliteCache(path) as cache:
        found = purpleair.route_purpleair(_route(), _ctx(tmp_path, cache), DAY)
    assert found.near(45.52, -122.68) is not None
    assert sent["headers"] == {"X-API-Key": "a-secret"}
    assert sent["params"]["nwlat"] > sent["params"]["selat"]
    assert sent["params"]["nwlng"] < sent["params"]["selng"]
    assert b"a-secret" not in path.read_bytes()
