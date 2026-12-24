"""The FCC's LTE map as data: a tile's opacity is what a carrier filed (scope 7.7; ADR 0076)."""

from __future__ import annotations

import warnings
from datetime import datetime
from typing import Any

import numpy as np
import pytest

from longrun.core.data import fcc_lte
from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.data.tiles import tile_for
from longrun.core.geo.segments import segment_route
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.profile import PreferenceProfile
from longrun.core.scorers import cell_coverage as cells
from longrun.core.scorers._common import ROUTE_SUMMARY_ID

LAT, LON = 37.15, -91.36


def _png(alpha: np.ndarray) -> bytes:
    """An RGBA tile with this alpha, as the service sends one."""
    from rasterio.io import MemoryFile

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with MemoryFile() as file:
            with file.open(driver="PNG", width=256, height=256, count=4, dtype="uint8") as image:
                image.write(np.full((3, 256, 256), 90, dtype=np.uint8), indexes=[1, 2, 3])
                image.write(alpha.astype(np.uint8), 4)
            return bytes(file.read())


def _palette_png(opacity: int) -> bytes:
    from rasterio.io import MemoryFile

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with MemoryFile() as file:
            with file.open(driver="PNG", width=256, height=256, count=1, dtype="uint8") as image:
                image.write(np.zeros((1, 256, 256), dtype=np.uint8))
                image.write_colormap(1, {0: (90, 90, 90, opacity)})
            return bytes(file.read())


def _route(points: int = 121) -> Route:
    """About 5.3 km eastward, well inside one tile."""
    return Route(
        id="r",
        points=[
            RoutePoint(lat=LAT, lon=LON + i * 0.0005, cum_dist_m=i * 44.4) for i in range(points)
        ],
    )


def _score(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, tiles: dict[str, bytes | int | Exception]
) -> Any:
    """`tiles` is each carrier's service: a PNG, 404, or what asking for it raises."""

    def ask(service: str, x: int, y: int, ctx: Any) -> dict[str, Any]:
        found = tiles.get(service, 404)
        if isinstance(found, Exception):
            raise found
        if isinstance(found, int):
            return {"status": found}
        return {"status": 200, "mask": fcc_lte.pack(found)}

    monkeypatch.setattr(fcc_lte, "_fetch_tile", ask)
    route = _route()
    ctx = ScorerContext(
        layers=FileLayerStore(tmp_path),
        rasters=FileRasterStore(tmp_path),
        cache=SqliteCache(),
        clock=FrozenClock(datetime(2026, 12, 24, 9)),
        coverage=CoverageManifest(),
        profile=PreferenceProfile(),
        budget=Budget(),
    )
    return cells.cell_coverage(route, segment_route(route, way_ids=[1] * len(route.points)), ctx)


def _summary(result: Any) -> dict[str, Any]:
    return next(m for m in result.measurements if m.segment_id == ROUTE_SUMMARY_ID).values


def test_a_point_lands_in_the_tile_the_basemap_would_use() -> None:
    x, y, column, row = fcc_lte.pixel_of(LAT, LON)
    assert (x, y) == tile_for(LAT, LON, fcc_lte.ZOOM)
    assert 0 <= column < 256 and 0 <= row < 256
    assert fcc_lte.pixel_of(LAT, LON + 0.01)[2] > column
    assert fcc_lte.pixel_of(LAT - 0.01, LON)[3] > row


@pytest.mark.parametrize("opacity", [0, 255])
def test_a_flat_tile_comes_as_a_palette_and_reads_the_same(opacity: int) -> None:
    assert set(np.unique(fcc_lte.opacity(_palette_png(opacity)))) == {opacity}


def test_an_edge_is_good_to_one_pixel_and_no_more() -> None:
    """A waterfront street is a pixel outside a map drawn over land, and has signal."""
    alpha = np.zeros((256, 256))
    alpha[:, :100] = 255
    covered = fcc_lte.unpack(fcc_lte.pack(_png(alpha)))
    assert covered[50, 100] and not covered[50, 101]
    assert not fcc_lte.unpack(fcc_lte.pack(_png(np.zeros((256, 256))))).any()


def test_a_gap_every_carrier_leaves_is_flagged_from_where_it_starts(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    alpha = np.full((256, 256), 255)
    edge = fcc_lte.pixel_of(LAT, LON + 0.01)[2]
    alpha[:, edge:] = 0
    services = dict.fromkeys(fcc_lte.SERVICES.values(), _png(alpha))
    services[fcc_lte.SERVICES["Verizon"]] = _png(np.zeros((256, 256)))
    result = _score(tmp_path, monkeypatch, services)

    summary = _summary(result)
    assert summary["carriers"] == "AT&T, T-Mobile, UScellular"
    assert 0.7 < summary["dark_fraction"] < 0.9
    assert "Verizon 5.3 km" in summary["longest_gap_by_carrier"]
    assert [f.reason_code for f in result.flags] == ["no_signal_gap"]
    assert result.flags[0].segment_id != "s00000"
    checked = next(c for c in result.coverage if c.checked)
    assert (checked.source, checked.vintage) == ("fcc_lte", fcc_lte.VINTAGE)
    assert any("2021" in (c.reason or "") for c in result.coverage)


def test_a_carrier_that_could_not_be_read_leaves_the_rest_unknown_not_dark(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = _png(np.zeros((256, 256)))
    services: dict[str, Any] = dict.fromkeys(fcc_lte.SERVICES.values(), empty)
    services[fcc_lte.SERVICES["AT&T"]] = TimeoutError("slow")
    result = _score(tmp_path, monkeypatch, services)
    assert not result.flags
    assert result.measurements[0].values["no_signal"] is None
    assert result.measurements[0].confidence == 0.0
    assert any(not c.checked and "slow" in (c.reason or "") for c in result.coverage)


def test_a_place_the_map_does_not_draw_is_not_a_place_without_signal(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _score(tmp_path, monkeypatch, {})
    assert not result.flags and not result.measurements
    assert not result.coverage[0].checked
    assert "draws nothing here" in (result.coverage[0].reason or "")


def test_a_map_nobody_could_read_is_not_said_to_draw_nothing(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _score(
        tmp_path, monkeypatch, dict.fromkeys(fcc_lte.SERVICES.values(), TimeoutError("slow"))
    )
    reason = result.coverage[0].reason or ""
    assert "slow" in reason and "draws nothing" not in reason
