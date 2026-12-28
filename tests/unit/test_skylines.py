"""Shade that is worked out once, kept, and stopped in time (scope 5, 6.4; ADR 0090)."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import Point

from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.geo import svf
from longrun.core.geo.dsm import cell_for, rasterize_buildings, tile_specs
from longrun.core.geo.segments import segment_route
from longrun.core.geo.skylines import KEEP_DAYS, SkylineStore, source_key
from longrun.core.geo.svf import TILE_THREADS, corridor_horizons
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.profile import PreferenceProfile
from longrun.core.scorers.registry import PRIOR_DEPENDENCIES, SCORERS
from longrun.core.scorers.sun import sun_exposure

LAT, LON = 39.0, -94.5
#: ~43 m of longitude here.
STEP = 0.0005
TODAY = date(2026, 12, 25)


def _route(points: int = 12) -> Route:
    return Route(
        id="skyline",
        points=[
            RoutePoint(lat=LAT, lon=LON + i * STEP, cum_dist_m=i * 43.0) for i in range(points)
        ],
    )


def _dem(root: Path, bump_m: float = 0.0, width_deg: float = 0.03) -> None:
    import rasterio
    from rasterio.transform import from_origin

    res = 0.0001
    size = (int(0.02 / res), int(width_deg / res))
    band = np.zeros(size, dtype="float32")
    band[size[0] // 2 + 6 : size[0] // 2 + 12, :] = bump_m
    with rasterio.open(
        root / "dem.tif",
        "w",
        driver="GTiff",
        height=size[0],
        width=size[1],
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_origin(LON - 0.01, LAT + 0.01, res, res),
        nodata=-9999.0,
    ) as dst:
        dst.write(band, 1)


@pytest.fixture
def opened(tmp_path: Path) -> Iterator[Any]:
    """A fresh plan each time: skylines held in memory belong to one plan's raster store."""
    with SqliteCache() as cache:

        def plan(budget: Budget | None = None, skylines: SkylineStore | None = None) -> Any:
            return ScorerContext(
                layers=FileLayerStore(tmp_path),
                rasters=FileRasterStore(tmp_path),
                cache=cache,
                clock=FrozenClock(datetime(2026, 9, 12, 12, 0)),
                coverage=CoverageManifest(),
                profile=PreferenceProfile(),
                budget=budget or Budget(),
                skylines=skylines,
            )

        yield plan


@pytest.fixture
def casts(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """How many tiles were built, whoever asked."""
    built: list[int] = []
    real = svf.build_tile

    def counted(spec: Any, *args: Any, **kwargs: Any) -> Any:
        built.append(spec.index)
        return real(spec, *args, **kwargs)

    monkeypatch.setattr(svf, "build_tile", counted)
    return built


# --- kept between plans -------------------------------------------------------


def test_a_second_plan_of_the_same_ground_casts_nothing_and_reads_the_same_shade(
    tmp_path: Path, opened: Any, casts: list[int]
) -> None:
    _dem(tmp_path, bump_m=40.0)
    path = tmp_path / "kept" / "skylines.sqlite"
    first = corridor_horizons(_route(), opened(skylines=SkylineStore(path, TODAY)))
    built = len(casts)
    second = corridor_horizons(_route(), opened(skylines=SkylineStore(path, TODAY)))

    assert built > 0 and len(casts) == built
    assert first.horizons.max() > 0.1, "the ridge should show"
    np.testing.assert_array_equal(first.horizons, second.horizons)
    np.testing.assert_array_equal(first.support, second.support)
    assert first.coverage == second.coverage


def test_a_raster_replaced_since_is_not_answered_from_the_old_one(
    tmp_path: Path, opened: Any
) -> None:
    """Staging a region again keeps the name. A stale skyline looks exactly like a right one."""
    path = tmp_path / "skylines.sqlite"
    _dem(tmp_path)
    flat = corridor_horizons(_route(), opened(skylines=SkylineStore(path, TODAY)))
    _dem(tmp_path, bump_m=40.0)
    os.utime(tmp_path / "dem.tif", ns=(1, 1))
    ridge = corridor_horizons(_route(), opened(skylines=SkylineStore(path, TODAY)))
    assert ridge.horizons.max() > flat.horizons.max() + 0.1


def test_nothing_is_kept_where_what_it_came_from_cannot_be_named(
    tmp_path: Path, opened: Any
) -> None:
    from longrun.core.geo.raycast import LADDER

    _dem(tmp_path)
    gpd.GeoDataFrame({"height": [9.0]}, geometry=[Point(LON, LAT).buffer(1e-4)], crs=4326).to_file(
        tmp_path / "buildings.geojson", driver="GeoJSON"
    )
    ctx = opened()
    layers = ("dem", "canopy", "buildings")
    assert source_key(ctx, LADDER[0], cell_for(ctx), layers) is None
    ctx.layers.set_vintage("buildings", "overture-2026-12")
    named = source_key(ctx, LADDER[0], cell_for(ctx), layers)
    ctx.layers.set_vintage("buildings", "overture-2027-01")
    assert named is not None
    assert source_key(ctx, LADDER[0], cell_for(ctx), layers) != named

    remote = opened()
    remote.rasters = FileRasterStore(tmp_path / "none", remote={"dem": "https://example.org/x.tif"})
    assert source_key(remote, LADDER[0], 1.0, ("dem",)) is None


def test_a_damaged_file_costs_a_cast_and_never_a_plan(
    tmp_path: Path, opened: Any, casts: list[int]
) -> None:
    _dem(tmp_path)
    path = tmp_path / "skylines.sqlite"
    path.write_bytes(b"not a database at all, and longer than a header would be" * 9)
    found = corridor_horizons(_route(), opened(skylines=SkylineStore(path, TODAY)))
    assert casts and found.coverage.answered


def test_what_nobody_has_read_in_months_is_dropped(tmp_path: Path, opened: Any) -> None:
    import sqlite3

    path = tmp_path / "skylines.sqlite"
    _dem(tmp_path)
    corridor_horizons(_route(), opened(skylines=SkylineStore(path, TODAY)))
    _dem(tmp_path, bump_m=10.0)
    os.utime(tmp_path / "dem.tif", ns=(1, 1))
    later = TODAY + timedelta(days=KEEP_DAYS + 1)
    corridor_horizons(_route(), opened(skylines=SkylineStore(path, later)))
    db = sqlite3.connect(path)
    try:
        assert db.execute("SELECT COUNT(*) FROM source").fetchone() == (1,)
        assert db.execute("SELECT COUNT(DISTINCT source) FROM skyline").fetchone() == (1,)
    finally:
        db.close()


# --- stopped in time ----------------------------------------------------------


def _late(budget_s: float) -> Budget:
    """A plan whose time is all but gone the moment shade is asked for."""
    budget = Budget(latency_budget_s=budget_s)
    budget.started_at -= budget_s * 0.999
    return budget


def test_shade_stops_in_time_and_says_what_it_did_not_measure(
    tmp_path: Path, opened: Any, casts: list[int]
) -> None:
    """499 s of one 86 km plan went here, and thirteen scorers never ran."""
    _dem(tmp_path, width_deg=0.5)
    route = _route(points=900)  # ~39 km: more tiles than are begun at once
    tiles = len(tile_specs(route, cell_m=1.0, corridor_m=0.0))
    assert tiles > TILE_THREADS + 2
    ctx = opened(_late(0.5))
    etas = [datetime(2026, 9, 12, 12) + timedelta(seconds=15 * i) for i in range(len(route.points))]
    segments = segment_route(route)
    result = sun_exposure(route, segments, ctx, etas)

    assert len(casts) < tiles
    measured = {m.segment_id for m in result.measurements}
    assert segments[0].id in measured and segments[-1].id not in measured
    gap = [e for e in result.coverage if e.kind == "surface_model" and not e.checked]
    assert any("not worked out for" in (e.reason or "") and "38.7" in (e.reason or "") for e in gap)
    assert any("shade worked out for" in line for line in ctx.budget.degradation)

    # The start-time sweep asks for the same ground, and does not start on the rest.
    again = len(casts)
    corridor_horizons(route, ctx)
    assert len(casts) == again


def test_a_plan_made_again_leaves_the_shade_the_first_had_no_time_for(
    tmp_path: Path, opened: Any, casts: list[int]
) -> None:
    """With all the time there is, and with that ground worked out by another plan since."""
    from longrun.core.data.replay import Tape

    _dem(tmp_path, bump_m=40.0, width_deg=0.5)
    route, late, kept = _route(points=900), _late(0.5), tmp_path / "skylines.sqlite"
    late.tape = Tape()
    first = corridor_horizons(route, opened(late, SkylineStore(kept, TODAY)))
    assert first.uncast.any() and first.settings.rung != "full"
    whole = corridor_horizons(
        route, opened(Budget(), SkylineStore(kept, TODAY)), settings=first.settings
    )
    assert not whole.uncast.any()
    again = corridor_horizons(
        route, opened(Budget(tape=Tape(late.tape.to_keep())), SkylineStore(kept, TODAY))
    )
    assert again.settings == first.settings
    assert np.array_equal(again.uncast, first.uncast)
    assert np.array_equal(again.horizons, first.horizons)


def test_a_plan_made_again_counts_what_its_shade_was_cast_from_as_the_first_did(
    tmp_path: Path, opened: Any
) -> None:
    """Counted by tile, and the tiles are cut anew round what is not kept yet: 836 footprints with
    no height were 993 after another plan beside the same cache."""
    from longrun.core.data.replay import Tape

    _dem(tmp_path, bump_m=40.0, width_deg=0.5)
    kept, tape = SkylineStore(tmp_path / "skylines.sqlite", TODAY), Tape()
    route, part = _route(points=900), _route(points=400)
    first = corridor_horizons(route, opened(Budget(tape=tape), SkylineStore(tmp_path / "1", TODAY)))
    corridor_horizons(part, opened(skylines=kept))
    another = corridor_horizons(route, opened(skylines=kept))
    assert another.coverage != first.coverage, "or this shows nothing"
    following = Tape(json.loads(json.dumps(tape.to_keep())))
    again = corridor_horizons(route, opened(Budget(tape=following), kept))
    assert again.coverage == first.coverage and following.strayed is None


def test_shade_from_kept_skylines_stands_on_what_they_were_cast_from(
    tmp_path: Path, opened: Any
) -> None:
    """Nobody reads a footprint then, and a replay where they are cast again would read them."""
    _dem(tmp_path, bump_m=40.0)
    (tmp_path / "canopy.tif").write_bytes((tmp_path / "dem.tif").read_bytes())
    far = {"type": "Point", "coordinates": [0, 0]}
    said = {"type": "Feature", "properties": {"height": 1.0}, "geometry": far}
    held = json.dumps({"type": "FeatureCollection", "features": [said]})
    (tmp_path / "buildings.geojson").write_text(held, encoding="utf-8")
    store, read = SkylineStore(tmp_path / "skylines.sqlite", TODAY), []
    for _ in range(2):
        ctx = opened(skylines=store)
        ctx.layers.set_vintage("buildings", "2026-12")
        corridor_horizons(_route(), ctx)
        read.append((ctx.layers.loads.read, ctx.rasters.loads.read))
    assert read[0][0]["buildings"] and read[0][1]["dem"] and read[0][1]["canopy"]
    assert read[1] == read[0]


def test_a_plan_with_time_casts_every_tile(tmp_path: Path, opened: Any) -> None:
    _dem(tmp_path)
    assert not corridor_horizons(_route(), opened(Budget(latency_budget_s=600.0))).uncast.any()


def test_what_can_fail_a_route_runs_before_shade() -> None:
    order = list(SCORERS)
    for name in ("legality", "segment_hostility", "lighting", "hazards", "closures"):
        assert order.index(name) < order.index("sun_exposure")
    for name, needs in PRIOR_DEPENDENCIES.items():
        assert all(order.index(need) < order.index(name) for need in needs)


# --- footprints ---------------------------------------------------------------


def test_only_footprints_a_ray_can_reach_are_drawn_and_every_unknown_is_counted() -> None:
    route = Route(
        id="slant",
        points=[
            RoutePoint(lat=LAT + i * STEP, lon=LON + i * STEP, cum_dist_m=i * 70.0)
            for i in range(28)
        ],
    )
    spec = tile_specs(route, cell_m=2.0, corridor_m=0.0)[0]
    corner = Point(LON + 27 * STEP, LAT)  # in the box, ~1.1 km from the line
    frame = gpd.GeoDataFrame(
        {"height": [12.0, 30.0, None], "num_floors": [None, None, None]},
        geometry=[Point(LON, LAT).buffer(2e-4), corner.buffer(2e-4), corner.buffer(1e-4)],
        crs="EPSG:4326",
    )
    everything, missing = rasterize_buildings(frame, spec)
    reachable, also_missing = rasterize_buildings(frame, spec, route)
    assert everything.max() == 30.0 and reachable.max() == 12.0
    assert missing == also_missing == 1
