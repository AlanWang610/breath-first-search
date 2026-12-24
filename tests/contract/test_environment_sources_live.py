"""AirNow's files and the FCC's LTE map, asked for real (ADR 0075, 0076).

Neither is a documented API with a version, so what the unit tests pin - the columns, the
paths, that an opaque pixel is coverage - can change underneath them. `network`-marked.

    uv run pytest tests/contract/test_environment_sources_live.py -m network
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from longrun.core.data.airnow import route_airnow
from longrun.core.data.cache import SqliteCache
from longrun.core.data.fcc_lte import SERVICES, route_lte
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.profile import PreferenceProfile

pytestmark = pytest.mark.network


def _route(lat: float, lon: float, step: float = 0.001) -> Route:
    points = [
        RoutePoint(lat=lat, lon=lon + i * step, cum_dist_m=i * 90_000 * step) for i in range(50)
    ]
    return Route(id="contract", points=points)


def _ctx(cache: SqliteCache, tmp_path: Path) -> ScorerContext:
    return ScorerContext(
        layers=FileLayerStore(tmp_path),
        rasters=FileRasterStore(tmp_path),
        cache=cache,
        clock=FrozenClock(datetime.now()),
        coverage=CoverageManifest(),
        profile=PreferenceProfile(),
        budget=Budget(),
    )


def test_airnow_has_a_forecast_and_monitors_for_portland_today(tmp_path: Path) -> None:
    with SqliteCache() as cache:
        found = route_airnow(_route(45.52, -122.68), _ctx(cache, tmp_path), date.today(), -8.0)
    area = found.area_near(45.52, -122.66)
    assert area is not None, found.forecast_reason
    assert area.category
    assert found.monitor_near(45.52, -122.66) is not None, found.observed_reason


def test_airnow_still_keeps_a_past_days_files(tmp_path: Path) -> None:
    """Why a golden can be recorded after its date."""
    with SqliteCache() as cache:
        day = date(2026, 9, 15)
        found = route_airnow(_route(39.04, -94.62), _ctx(cache, tmp_path), day, -5.0)
    area = found.area_near(39.04, -94.6)
    assert area is not None and area.aqi == 49.0


def test_a_city_is_covered_and_the_open_ocean_is_not_on_the_map(tmp_path: Path) -> None:
    with SqliteCache() as cache:
        ctx = _ctx(cache, tmp_path)
        city = route_lte(_route(39.04, -94.62), ctx)
        ocean = route_lte(_route(20.0, -140.0), ctx)
    assert set(city.covered) == set(SERVICES) and not city.reasons
    assert all(city.covered["AT&T"]) and all(city.covered["T-Mobile"])
    assert not any(value for marks in ocean.covered.values() for value in marks)


def test_the_ozarks_have_a_gap_somebody_filed(tmp_path: Path) -> None:
    """Rural Missouri is where a coverage scorer has to find something."""
    with SqliteCache() as cache:
        rural = route_lte(_route(37.15, -91.45), _ctx(cache, tmp_path))
    assert any(value is False for value in rural.covered["Verizon"])
    assert any(rural.covered["AT&T"])
