"""`heat_stress` with the sun and the wind in it (scope 7.4, 8.3; ADR 0074).

The physics is held to the published program in `test_heat_balance.py`. What is pinned here is
the wiring: which sunshine the index is computed from, what it says when an input is missing,
and that the start-time sweep and the scorer cannot give two answers for one hour.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
import pytest

from longrun.core.data.cache import SqliteCache, args_hash
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.data.forecast import USER_AGENT_ENV_VAR, open_meteo_args, sample_points
from longrun.core.geo.segments import segment_route
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.measurement import FlagKind
from longrun.core.models.profile import PreferenceEntry, PreferenceProfile
from longrun.core.scorers import start_time_optimizer as sweep
from longrun.core.scorers import sun
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.scorers.heat import MEASURED_SUN, OPEN_SKY, SIMPLIFIED, heat_stress, wbgt_c

DAY = date(2026, 7, 15)
START = datetime(2026, 7, 15, 13, 0)
POINTS = 21


@pytest.fixture(autouse=True)
def _open_meteo_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(USER_AGENT_ENV_VAR, "")


def _route() -> Route:
    return Route(
        id="r",
        points=[
            RoutePoint(lat=39.0, lon=-94.6 + i * 0.0005, cum_dist_m=i * 44.0, ele_m=250.0)
            for i in range(POINTS)
        ],
    )


def _etas(route: Route) -> list[datetime]:
    return [START + timedelta(seconds=15 * i) for i in range(len(route.points))]


def _ctx(tmp_path: Any, *, wind: float | None = 2.0, cloud: float = 0.0) -> ScorerContext:
    """A hot, humid Kansas City afternoon, recorded for both UTC days the sweep touches."""
    cache = SqliteCache()
    for day in (DAY, DAY + timedelta(days=1)):
        hourly = {
            "time": [f"{day.isoformat()}T{h:02d}:00" for h in range(24)],
            "temperature_2m": [32.0] * 24,
            "relative_humidity_2m": [55.0] * 24,
            "wind_speed_10m": [wind] * 24,
            "cloud_cover": [cloud] * 24,
        }
        for site in sample_points(_route()):
            key = args_hash(open_meteo_args(site.lat, site.lon, day))
            cache.put(
                "open_meteo.forecast",
                key,
                day.isoformat(),
                {"hourly": hourly, "hourly_units": {"wind_speed_10m": "m/s"}},
            )
    return ScorerContext(
        layers=FileLayerStore(tmp_path),
        rasters=FileRasterStore(tmp_path),
        cache=cache,
        clock=FrozenClock(START),
        coverage=CoverageManifest(),
        profile=PreferenceProfile(),
        budget=Budget(api_calls_max=0),
        utc_offset_hours=-5.0,
    )


def _horizons(monkeypatch: pytest.MonkeyPatch, angle_rad: float | np.ndarray) -> None:
    """Every point sees a skyline this high all round, or each its own."""

    class _Coverage:
        answered = True
        confidence = 1.0

        @staticmethod
        def entries() -> list[Any]:
            return []

        @staticmethod
        def describe() -> str:
            return "a stand-in"

    class _Settings:
        rung = 0

    class _Horizons:
        horizons = np.full((POINTS, 8), np.reshape(angle_rad, (-1, 1)))
        svf = np.full(POINTS, np.cos(angle_rad) ** 2)
        support = np.ones(POINTS)
        uncast = np.zeros(POINTS, dtype=bool)
        coverage = _Coverage()
        settings = _Settings()

    for module in (sun, sweep):
        monkeypatch.setattr(module, "corridor_horizons", lambda route, ctx: _Horizons())


def _summary(result: Any) -> dict[str, Any]:
    return next(m for m in result.measurements if m.segment_id == ROUTE_SUMMARY_ID).values


def _run(ctx: ScorerContext) -> tuple[Any, Any]:
    route = _route()
    segments = segment_route(route, way_ids=[1] * POINTS)
    etas = _etas(route)
    shade = sun.sun_exposure(route, segments, ctx, etas)
    return shade, heat_stress(route, segments, ctx, etas, prior=[shade])


def test_the_same_air_is_hotter_in_the_sun_than_behind_a_wall(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gap ADR 0004 left: 32 C and 55% read the same on a trail and on open asphalt."""
    _horizons(monkeypatch, 0.0)
    _, open_road = _run(_ctx(tmp_path))
    _horizons(monkeypatch, 1.5)
    _, canyon = _run(_ctx(tmp_path))

    hot, cool = _summary(open_road)["max_wbgt_c"], _summary(canyon)["max_wbgt_c"]
    assert hot > cool + 2.0
    assert {f.reason_code for f in open_road.flags} == {"wbgt_above_hard_floor"}
    assert MEASURED_SUN in _summary(open_road)["formula"]
    assert "W/m2 of sun" in open_road.flags[0].detail


@pytest.mark.parametrize(
    ("weights", "reason", "in_shade"),
    [
        ({"hot": 1.0}, "shaded_against_preference", True),
        ({"hot": -1.0}, "exposed_against_preference", False),
        # 32 C is not cool, so a wish for sun in the cold has nothing to say of it.
        ({"cool": 1.0}, None, False),
    ],
)
def test_who_likes_the_sun_in_the_heat_is_told_of_the_shade_and_of_the_heat(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    weights: dict[str, float],
    reason: str | None,
    in_shade: bool,
) -> None:
    """Phoenix's golden street has no shade on it, so nothing there is against the preference."""
    half = POINTS // 2
    _horizons(monkeypatch, np.where(np.arange(POINTS) < half, 1.5, 0.0))
    route = _route()
    segments = segment_route(route, way_ids=[1] * half + [2] * (POINTS - half))
    ctx = _ctx(tmp_path)

    def judged(profile: PreferenceProfile) -> tuple[Any, Any]:
        with_it = replace(ctx, profile=profile)
        shade = sun.sun_exposure(route, segments, with_it, _etas(route))
        return shade, heat_stress(route, segments, with_it, _etas(route), prior=[shade])

    plain, heat = judged(PreferenceProfile())
    shade, heat_of_it = judged(PreferenceProfile(sun=PreferenceEntry(value=weights)))

    behind = {s.id for s in segments if s.end_idx < half}
    open_road = {s.id for s in segments if s.start_idx >= half}
    assert behind and open_road
    flagged = {f.segment_id for f in shade.flags}
    if reason is None:
        assert not flagged
    else:
        assert {(f.reason_code, f.kind) for f in shade.flags} == {(reason, FlagKind.SOFT)}
        assert flagged >= (behind if in_shade else open_road)
        assert not flagged & (open_road if in_shade else behind)
        said = "0% sunlit at 32 C, against a stated sun preference"
        assert not in_shade or shade.flags[0].detail == said

    # What was measured is the same for everybody, and so is what the heat does.
    assert plain.flags == [] and shade.measurements == plain.measurements
    assert heat.flags and heat_of_it.flags == heat.flags


@pytest.mark.parametrize("weight", [1.0, -1.0])
def test_after_dark_there_is_no_sun_or_shade_to_prefer(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, weight: float
) -> None:
    """Before dawn every stretch was "0% sunlit, against a stated sun preference"."""
    _horizons(monkeypatch, 1.5)  # Shade all the way, once the sun is up.
    route = _route()
    segments = segment_route(route, way_ids=[1] * (POINTS // 2) + [2] * (POINTS - POINTS // 2))
    entry = PreferenceEntry(value={"cool": weight, "hot": weight})
    ctx = replace(_ctx(tmp_path), profile=PreferenceProfile(sun=entry))

    def flagged(hours: float) -> list[str]:
        etas = [when + timedelta(hours=hours) for when in _etas(route)]
        return [f.reason_code for f in sun.sun_exposure(route, segments, ctx, etas).flags]

    assert flagged(-9.0) == [] == flagged(10.0)
    assert bool(flagged(0.0)) is (weight > 0)


def test_cloud_and_wind_each_bring_it_down(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _horizons(monkeypatch, 0.0)
    base = _summary(_run(_ctx(tmp_path))[1])["max_wbgt_c"]
    assert _summary(_run(_ctx(tmp_path, cloud=100.0))[1])["max_wbgt_c"] < base - 1.0
    assert _summary(_run(_ctx(tmp_path, wind=8.0))[1])["max_wbgt_c"] < base - 0.5


def test_without_a_shade_measurement_it_assumes_open_sky_and_says_so(tmp_path: Any) -> None:
    route = _route()
    segments = segment_route(route, way_ids=[1] * POINTS)
    result = heat_stress(route, segments, _ctx(tmp_path), _etas(route), prior=[])
    assert OPEN_SKY in _summary(result)["formula"]
    assert any(c.kind == "shade" and not c.checked for c in result.coverage)
    assert result.measurements[0].values["solar_w_m2"] > 500.0


def test_without_wind_it_falls_back_to_the_approximation_and_says_so(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _horizons(monkeypatch, 0.0)
    _, result = _run(_ctx(tmp_path, wind=None))
    first = result.measurements[0]
    assert first.values["wbgt_c"] == pytest.approx(wbgt_c(32.0, 55.0))
    assert first.values["basis"] == SIMPLIFIED and first.values["globe_temp_c"] is None
    assert any(c.kind == "wind" and not c.checked for c in result.coverage)


def test_the_sweeps_row_for_the_requested_start_is_the_scorers_own_figure(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _horizons(monkeypatch, 0.0)
    ctx = _ctx(tmp_path)
    route = _route()
    segments = segment_route(route, way_ids=[1] * POINTS)
    _, heat = _run(ctx)
    swept = sweep.start_time_optimizer(route, segments, ctx, _etas(route))
    rows = {m.segment_id: m.values for m in swept.measurements}
    assert rows[f"{sweep.CANDIDATE_PREFIX}13:00"]["peak_wbgt_c"] == pytest.approx(
        _summary(heat)["max_wbgt_c"], abs=0.05
    )
    # The last candidate starts at 16:00 and the first at 10:00: different sun, same air.
    assert (
        rows[f"{sweep.CANDIDATE_PREFIX}16:00"]["peak_wbgt_c"]
        != rows[f"{sweep.CANDIDATE_PREFIX}13:00"]["peak_wbgt_c"]
    )


def test_a_person_gets_more_than_the_road_does_from_a_low_sun(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scope 7.4's optional vertical-cylinder / MRT output."""
    _horizons(monkeypatch, 0.0)
    shade, _ = _run(_ctx(tmp_path))
    first = shade.measurements[0].values
    assert first["vertical_cylinder_w_m2"] > 0.0
    assert first["mean_radiant_temp_c"] > 32.0 + 10.0
    per_segment = sum(
        m.values["energy_j_m2"] for m in shade.measurements if m.segment_id != ROUTE_SUMMARY_ID
    )
    assert _summary(shade)["energy_j_m2"] == pytest.approx(per_segment, rel=0.1)
