"""Dry-gap thresholds shrink with the heat of the gap itself (scope 8.3; ADR 0074)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from longrun.core.models.geometry import Route, RoutePoint, Segment
from longrun.core.models.measurement import FlagKind, ScorerResult, SegmentMeasurement
from longrun.core.preferences.floors import DRY_GAP_HARD_MIN
from longrun.core.scorers.resupply_schedule import _flag_gaps, _gaps, _wbgt_by_minute

START = datetime(2026, 7, 15, 6, 0)
#: Ten half-hour segments, one route point at each end.
ETAS = [START + timedelta(minutes=30 * i) for i in range(11)]
SEGMENTS = [
    Segment(id=f"s{i:05d}", index=i, start_idx=i, end_idx=i + 1, cum_start_m=i * 5e3, length_m=5e3)
    for i in range(10)
]
ROUTE = Route(
    id="r",
    points=[RoutePoint(lat=39.0, lon=-94.0 + i * 0.0578, cum_dist_m=i * 5e3) for i in range(11)],
)


def _heat(values: list[float | None]) -> list[ScorerResult]:
    return [
        ScorerResult(
            name="heat_stress",
            measurements=[
                SegmentMeasurement(segment_id=s.id, values={"wbgt_c": v}, confidence=1.0)
                for s, v in zip(SEGMENTS, values, strict=True)
            ],
        )
    ]


def _flags(
    marks: list[float], wbgt: list[float | None], food: list[float] | None = None
) -> list[Any]:
    gaps = _gaps(marks, 300.0, _wbgt_by_minute(_heat(wbgt), SEGMENTS, ETAS))
    result = ScorerResult(name="resupply_schedule")
    limits = {"water_max": 90.0, "water_hard": DRY_GAP_HARD_MIN, "toilet_max": 120.0}
    _flag_gaps(result, ROUTE, SEGMENTS, ETAS, gaps, [], food or [], **limits)
    return result.flags


def test_a_hot_afternoon_does_not_shorten_a_cool_mornings_gap() -> None:
    """Three gaps of 85 minutes, two cool and one at the hard floor: only that one is dry."""
    wbgt: list[float | None] = [15.0] * 6 + [30.0] * 4
    flags = _flags([85.0, 170.0, 180.0, 265.0], wbgt)
    assert [f.segment_id for f in flags] == ["s00006"]
    assert "over the hard limit of 75 min" in flags[0].detail and "30.0 C" in flags[0].detail
    assert flags[0].kind is FlagKind.HARD
    # All of the dry stretch, from three hours in to the end, and not the segment it starts in:
    # an edit that takes the line past a tap in the middle of it takes the flag off.
    assert flags[0].ground_m == ((30_000.0, 45_000.0),)


def test_every_dry_gap_is_flagged_where_it_starts() -> None:
    flags = _flags([100.0, 200.0], [10.0] * 10)
    assert [f.segment_id for f in flags] == ["s00000", "s00003", "s00006"]
    assert {f.kind for f in flags} == {FlagKind.SOFT}
    assert not any("scaled" in f.detail for f in flags)


@pytest.mark.parametrize("wbgt", [None, 20.0])
def test_unknown_heat_shortens_nothing(wbgt: float | None) -> None:
    assert not _flags([85.0, 170.0, 255.0], [wbgt] * 10)


@pytest.mark.parametrize("tolerance", [0.0, -5.0])
def test_a_runner_who_tolerates_no_dry_gap_is_told_of_every_one(
    tmp_path: Any, tolerance: float
) -> None:
    """The hard floor went unevaluated: the scorer died dividing by the tolerance."""
    import geopandas as gpd
    from shapely.geometry import Point

    from longrun.core.data.cache import SqliteCache
    from longrun.core.data.file_store import FileLayerStore, FileRasterStore
    from longrun.core.models.context import Budget, FrozenClock, ScorerContext
    from longrun.core.models.coverage import CoverageManifest
    from longrun.core.models.geometry import Route, RoutePoint
    from longrun.core.models.profile import PreferenceProfile
    from longrun.core.scorers.resupply_schedule import resupply_schedule

    gpd.GeoDataFrame(
        {"kind": ["drinking_water"], "amenity": ["drinking_water"]},
        geometry=[Point(-94.6 + 8 * 0.01, 39.0)],
        crs="EPSG:4326",
    ).to_file(tmp_path / "amenities.geojson", driver="GeoJSON")
    route = Route(
        id="r",
        points=[
            RoutePoint(lat=39.0, lon=-94.6 + i * 0.01, cum_dist_m=i * 865.0) for i in range(11)
        ],
    )
    segments = [s.model_copy(update={"cum_start_m": s.index * 865.0}) for s in SEGMENTS]
    unset = PreferenceProfile()
    entry = unset.water_gap_max_min.model_copy(update={"value": tolerance})
    profile = unset.model_copy(update={"water_gap_max_min": entry})
    ctx = ScorerContext(
        layers=FileLayerStore(tmp_path),
        rasters=FileRasterStore(tmp_path),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(START),
        coverage=CoverageManifest(),
        profile=profile,
        budget=Budget(),
        utc_offset_hours=-5.0,
    )
    result = resupply_schedule(route, segments, ctx, ETAS, prior=_heat([10.0] * 10))
    dry = [f for f in result.flags if f.reason_code.startswith("dry_gap")]
    # Four hours to the one fountain and one after it: a floor broken, and a tolerance.
    assert [f.kind for f in dry] == [FlagKind.HARD, FlagKind.SOFT]


def test_a_gap_with_shops_in_it_says_so_and_is_no_shorter_for_it() -> None:
    """Ten hours "without open water" past a shop every half hour is not a desert."""
    cool: list[float | None] = [10.0] * 10
    bare, shops = _flags([], cool), _flags([], cool, food=[60.0, 100.0, 240.0])
    assert "selling food" not in bare[0].detail
    assert shops[0].detail.endswith("; 3 places selling food on the way, at most 140 min apart")
    assert [(f.kind, f.severity) for f in shops] == [(f.kind, f.severity) for f in bare]
