"""A region's staged rasters: made whole, found by route, read before the network (ADR 0089).

The published rasters are stood in for by small GeoTIFFs with the same shape of problem: canopy
in strips in Web Mercator over two tiles, one-metre ground in UTM with an unflown hole.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from longrun.core.data.file_store import FileRasterStore
from longrun.core.data.rasters import staged_terrain, three_dep_urls
from longrun.core.models.context import Budget
from longrun.core.models.geometry import BBox, Route, RoutePoint
from longrun.core.models.plan import SnapshotPins
from longrun.core.models.profile import PreferenceProfile
from longrun.regions import terrain
from longrun.runtime import open_context

LAT, LON = 42.35, -71.08
BOX = (LON - 0.004, LAT - 0.004, LON + 0.004, LAT + 0.004)


def _route(*points: tuple[float, float]) -> Route:
    return Route(
        id="r",
        points=[
            RoutePoint(lat=lat, lon=lon, cum_dist_m=100.0 * i)
            for i, (lat, lon) in enumerate(points)
        ],
    )


def _write(path: Path, array: Any, transform: Any, crs: str, nodata: float | None = None) -> str:
    import rasterio

    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=array.shape[0],
        width=array.shape[1],
        count=1,
        dtype=array.dtype,
        crs=crs,
        transform=transform,
        nodata=nodata,
    ) as out:
        out.write(array, 1)
    return str(path)


def _degrees(path: Path, value: float, box: tuple[float, float, float, float] = BOX) -> str:
    from rasterio.transform import from_bounds

    return _write(
        path,
        np.full((80, 80), value, dtype="float32"),
        from_bounds(*box, 80, 80),
        "EPSG:4326",
        -9999.0,
    )


def _stage(root: Path, region: str, bounds: tuple[float, ...], **files: str) -> None:
    folder = root / region
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.json").write_text(
        json.dumps(
            {
                "region": region,
                "bounds": list(bounds),
                "layers": {
                    name: {
                        "files": [Path(f).name],
                        "resolution_m": 10.0,
                        "vintage": f"{name}@{region}",
                    }
                    for name, f in files.items()
                },
            }
        ),
        encoding="utf-8",
    )


# --- staging ----------------------------------------------------------------


def test_tiles_for_names_every_degree_and_none_it_only_touches() -> None:
    assert terrain.tiles_for((-122.75, 37.2, -121.7, 38.2)) == [
        "n38w122",
        "n38w123",
        "n39w122",
        "n39w123",
    ]
    assert terrain.tiles_for((-123.0, 37.0, -122.0, 38.0)) == ["n38w123"]


def test_a_degree_of_open_ocean_has_no_tile_and_a_failure_is_not_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Bay Area's extract runs over the Farallones, where USGS publishes no ground."""
    import httpx

    codes = {"n38w124": 404, "n38w123": 200, "n37w124": 503}
    monkeypatch.setattr(
        httpx,
        "head",
        lambda url, timeout: httpx.Response(next(c for t, c in codes.items() if t in url)),
    )
    monkeypatch.setattr(terrain, "tiles_for", lambda bounds: list(codes))
    assert terrain.published_tiles((0, 0, 0, 0)) == ["n38w123", "n37w124"]


def test_the_ground_for_the_graph_reaches_as_far_as_the_extract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The staged DEM where it covers the extract, else a wider one, fetched once."""
    west, south, east, north = BOX
    _stage(tmp_path, "r", BOX, dem=_degrees(tmp_path / "r" / "dem.tif", 5.0))
    inside = (west + 0.001, south + 0.001, east - 0.001, north - 0.001)
    assert terrain.graph_ground("r", inside, root=tmp_path) == (tmp_path / "r/dem.tif", "dem@r")

    wide = (west - 0.01, south, east, north)
    fetched: list[Any] = []

    def stage_dem(bounds: Any, tiles: Any, target: Path) -> Path:
        fetched.append(bounds)
        return Path(_degrees(target, 6.0, bounds))

    monkeypatch.setattr(terrain, "published_tiles", lambda bounds: ["n43w072"])
    monkeypatch.setattr(terrain, "stage_dem", stage_dem)
    monkeypatch.setattr(terrain, "_dated", lambda urls, name: f"{name}@2026-03-23")
    for _ in range(2):
        assert terrain.graph_ground("r", wide, root=tmp_path) == (
            tmp_path / "r/dem-graph.tif",
            "3dep-13@2026-03-23",
        )
    assert fetched == [wide]
    assert terrain.held_ground("r", wide, root=tmp_path) == (
        tmp_path / "r/dem-graph.tif",
        "3dep-13@2026-03-23",
    )

    # The terrain is renewed: the wider file is of the ground before, and is fetched again.
    index = tmp_path / "r" / "index.json"
    index.write_text(index.read_text(encoding="utf-8").replace("dem@r", "dem@later"))
    assert terrain.held_ground("r", wide, root=tmp_path) is None
    terrain.graph_ground("r", wide, root=tmp_path)
    assert fetched == [wide, wide]


def test_a_staging_that_dies_leaves_the_terrain_there_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refresh wrote over `dem.tif` in place, under an index that still named the old one."""
    dem = tmp_path / "r" / "dem.tif"
    canopy = tmp_path / "r" / "canopy.tif"

    def put(text: str) -> Any:
        return lambda *args: Path(args[-1]).write_text(text, encoding="utf-8") and args[-1]

    class Index:
        def raise_for_status(self) -> None: ...
        def json(self) -> dict[str, Any]:
            return {}

    tile = {"id": "1", "bbox": BOX}
    monkeypatch.setattr("httpx.get", lambda *a, **k: Index())
    monkeypatch.setattr(terrain, "index_bounds", lambda payload: {"tiles": [tile]})
    monkeypatch.setattr(terrain, "published_tiles", lambda box: ["n39w095"])
    monkeypatch.setattr(terrain, "_dated", lambda urls, name: f"{name}@1")
    monkeypatch.setattr(terrain, "find_lidar", lambda box, get: [])
    monkeypatch.setattr(terrain, "stage_canopy", put("old"))
    monkeypatch.setattr(terrain, "stage_dem", put("old"))

    def stage() -> Any:
        return terrain.stage_region("r", BOX, root=tmp_path, force=True, get=lambda *_: {})

    stage()
    before = (tmp_path / "r" / "index.json").read_text(encoding="utf-8")

    def dies(*_: Any) -> Path:
        raise OSError("the network went")

    monkeypatch.setattr(terrain, "stage_dem", put("new"))
    monkeypatch.setattr(terrain, "_dated", lambda urls, name: f"{name}@2")
    monkeypatch.setattr(terrain, "stage_canopy", dies)
    with pytest.raises(OSError, match="the network went"):
        stage()
    assert dem.read_text(encoding="utf-8") == "old"
    assert (tmp_path / "r" / "index.json").read_text(encoding="utf-8") == before

    # Killed part way through moving a whole one in: the next run finishes the move.
    monkeypatch.setattr(terrain, "stage_canopy", put("new"))
    whole = terrain._adopt
    calls: list[Path] = []

    def killed(folder: Path) -> None:
        calls.append(folder)
        if len(calls) == 2:
            (folder / "incoming" / "canopy.tif").replace(folder / "canopy.tif")
            raise KeyboardInterrupt
        whole(folder)

    monkeypatch.setattr(terrain, "_adopt", killed)
    with pytest.raises(KeyboardInterrupt):
        stage()
    monkeypatch.setattr(terrain, "_adopt", whole)
    whole(tmp_path / "r")
    assert dem.read_text(encoding="utf-8") == canopy.read_text(encoding="utf-8") == "new"
    index = json.loads((tmp_path / "r" / "index.json").read_text(encoding="utf-8"))
    assert index["layers"]["dem"]["vintage"] == "3dep-13@2"
    assert not (tmp_path / "r" / "incoming").exists()


def test_terrain_is_as_old_as_the_oldest_layer_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #55, item 3: a build that kept every file called them all fetched today."""
    index = tmp_path / "r" / "index.json"
    fetched: list[str] = []

    def put(name: str) -> Any:
        def stage(*args: Any) -> Any:
            fetched.append(name)
            Path(args[-1]).write_bytes(b"x")
            return args[-1]

        return stage

    class Index:
        def raise_for_status(self) -> None: ...
        def json(self) -> dict[str, Any]:
            return {}

    monkeypatch.setattr("httpx.get", lambda *a, **k: Index())
    monkeypatch.setattr(terrain, "index_bounds", lambda _: {"tiles": [{"id": "1", "bbox": BOX}]})
    monkeypatch.setattr(terrain, "published_tiles", lambda box: ["n39w095"])
    monkeypatch.setattr(terrain, "_dated", lambda urls, name: f"{name}@1")
    monkeypatch.setattr(terrain, "find_lidar", lambda box, get: [])
    monkeypatch.setattr(terrain, "stage_canopy", put("canopy"))
    monkeypatch.setattr(terrain, "stage_dem", put("dem"))

    def stage(old: str | None, *, each: bool) -> dict[str, Any]:
        """What the index says after a build over one that says `old`, whose canopy is gone."""
        held = json.loads(index.read_text(encoding="utf-8"))
        held["staged_at"] = old
        for entry in held["layers"].values():
            entry.update(staged_at=old) if each else entry.pop("staged_at", None)
        index.write_text(json.dumps(held), encoding="utf-8")
        (tmp_path / "r" / "canopy.tif").unlink()
        fetched.clear()
        terrain.stage_region("r", BOX, root=tmp_path, get=lambda *_: {})
        assert fetched == ["canopy"]
        return dict(json.loads(index.read_text(encoding="utf-8")))

    terrain.stage_region("r", BOX, root=tmp_path, get=lambda *_: {})
    long_ago = "2025-01-02T00:00:00+00:00"
    for each in (True, False):  # An index from before each layer had a date of its own.
        now = stage(long_ago, each=each)
        assert now["staged_at"] == now["layers"]["dem"]["staged_at"] == long_ago
        assert now["layers"]["canopy"]["staged_at"] > "2026"
    assert stage(None, each=True)["staged_at"] is None, "of no known age, and not of today"


def test_the_grid_the_importer_maps_is_the_dem_with_its_holes_named(tmp_path: Path) -> None:
    """The layout `GroundGrid.java` reads: its header, then rows from the north."""
    import struct

    from rasterio.transform import from_origin

    ground = np.arange(12, dtype="float32").reshape(3, 4)
    ground[1, 2] = -9999.0
    dem = _write(tmp_path / "d.tif", ground, from_origin(-71, 42, 0.25, 0.5), "EPSG:4326", -9999.0)
    raw = terrain.write_grid(Path(dem), tmp_path / "g.grid").read_bytes()
    header = struct.unpack_from(terrain.GRID_HEADER, raw)
    assert struct.calcsize(terrain.GRID_HEADER) == 48
    assert header == (b"LRGRID01", 4, 3, -71.0, 42.0, 0.25, 0.5)
    cells = np.frombuffer(raw, "<f4", offset=48).reshape(3, 4)
    assert np.isnan(cells[1, 2]) and cells[0, 3] == 3 and cells[2, 0] == 8


@pytest.mark.parametrize("above", [0, 6, 7])
def test_canopy_is_staged_across_two_tiles_and_keeps_the_tallest_pixel(
    tmp_path: Path, above: int
) -> None:
    """The first Boston build wrote a canopy of nothing but zeros, and looked finished.

    The row a box starts at in a published tile had the wrong sign, so every band was empty.
    `above` is how many source rows lie north of the box: zero hid the bug.
    """
    import rasterio
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds

    west, south, east, north = transform_bounds("EPSG:4326", "EPSG:3857", *BOX)
    cell = 2.0
    left, top = west - 4 * cell, north + above * cell
    rows = 2 * (int((top - south) / cell / 2) + 4)
    columns = 2 * (int((east - left) / cell / 4) + 1)
    rng = np.random.default_rng(1)
    whole = rng.integers(1, 40, size=(rows, 2 * columns), dtype="uint8")
    urls = [
        _write(
            tmp_path / "a.tif", whole[:, :columns], from_origin(left, top, cell, cell), "EPSG:3857"
        ),
        _write(
            tmp_path / "b.tif",
            whole[:, columns:],
            from_origin(left + columns * cell, top, cell, cell),
            "EPSG:3857",
        ),
    ]
    out = terrain.stage_canopy(BOX, urls, tmp_path / "canopy.tif")
    with rasterio.open(out) as staged:
        got = staged.read(1)
        assert staged.res == (4.0, 4.0)
        row0 = round((top - staged.transform.f) / 4.0)
        column0 = round((staged.transform.c - left) / 4.0)
    halved = whole.reshape(rows // 2, 2, columns, 2).max(axis=(1, 3))
    want = halved[row0:, column0:][: got.shape[0], : got.shape[1]]
    assert (got[: want.shape[0], : want.shape[1]] == want).all()
    assert got[: want.shape[0], : want.shape[1]].min() > 0


def test_lidar_is_painted_oldest_first_and_holes_stay_unknown(tmp_path: Path) -> None:
    import rasterio
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds

    west, _, _, north = transform_bounds("EPSG:4326", "EPSG:26919", *BOX)
    left, top = float(round(west)), float(round(north))
    old = np.full((200, 200), 10.0, dtype="float32")
    new = np.full((200, 200), 20.0, dtype="float32")
    new[:, 100:] = -999999.0
    origin = from_origin(left, top, 1.0, 1.0)
    tiles = terrain.lidar_tiles(
        {
            "items": [
                {
                    "downloadURL": _write(
                        tmp_path / "new.tif", new, origin, "EPSG:26919", -999999.0
                    ),
                    "publicationDate": "2024-01-01",
                },
                {
                    "downloadURL": _write(
                        tmp_path / "old.tif", old, origin, "EPSG:26919", -999999.0
                    ),
                    "publicationDate": "2015-01-01",
                },
                {"downloadURL": "https://example.invalid/report.zip"},
            ]
        }
    )
    assert [t.published for t in tiles] == ["2015-01-01", "2024-01-01"]
    out = terrain.stage_lidar(BOX, tiles, tmp_path)
    assert list(out) == ["26919"]
    with rasterio.open(out["26919"]) as staged:
        ground = staged.read(1, masked=True)
        assert staged.res == (2.0, 2.0)
    assert float(ground[20, 20]) == 20.0  # the newer survey
    assert float(ground[20, 80]) == 10.0  # where the newer one did not fly
    assert ground.mask[-1, -1]  # and nobody flew here


# --- finding and reading ----------------------------------------------------


def test_a_staged_region_answers_for_a_route_wholly_inside_it(tmp_path: Path) -> None:
    _stage(tmp_path, "city", BOX, dem=_degrees(tmp_path / "city" / "dem.tif", 5.0))
    wide = (BOX[0] - 1, BOX[1] - 1, BOX[2] + 1, BOX[3] + 1)
    _stage(tmp_path, "state", wide, dem=_degrees(tmp_path / "state" / "dem.tif", 6.0))
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "index.json").write_text("{", encoding="utf-8")

    inside = staged_terrain(_route((LAT, LON), (LAT + 0.001, LON)), tmp_path)
    assert inside is not None and inside.region == "city"  # the smaller box
    leaving = staged_terrain(_route((LAT, LON), (LAT + 0.5, LON)), tmp_path)
    assert leaving is not None and leaving.region == "state"
    assert staged_terrain(_route((LAT, LON), (10.0, 10.0), (11.0, 10.0)), tmp_path) is None


def test_a_folder_not_named_after_its_region_is_passed_over(tmp_path: Path) -> None:
    """`kcmetro.old105` lay beside `kcmetro` for 13 minutes of a swap, and its box was the
    smaller, so Kansas City was planned on terrain that had been replaced."""
    wide = (BOX[0] - 1, BOX[1] - 1, BOX[2] + 1, BOX[3] + 1)
    _stage(tmp_path, "city", BOX, dem=_degrees(tmp_path / "city" / "dem.tif", 5.0))
    (tmp_path / "city").rename(tmp_path / "city.old")
    route = _route((LAT, LON), (LAT + 0.001, LON))
    assert staged_terrain(route, tmp_path) is None

    _stage(tmp_path, "city", wide, dem=_degrees(tmp_path / "city" / "dem.tif", 6.0))
    found = staged_terrain(route, tmp_path)
    assert found is not None and found.bounds == wide
    assert found.files["dem"] == (tmp_path / "city" / "dem.tif",)


def test_a_route_that_slips_past_the_edge_keeps_the_region_it_is_in(tmp_path: Path) -> None:
    """110 km through Kansas City went 700 m past the staged box at its north end, and the
    whole plan had no elevation, no shade and flat pacing (ADR 0090)."""
    _stage(tmp_path, "city", BOX, dem=_degrees(tmp_path / "city" / "dem.tif", 5.0))
    route = _route((LAT, LON), (LAT + 0.0005, LON), (LAT + 0.001, LON), (LAT + 0.5, LON))

    held = staged_terrain(route, tmp_path)
    assert held is not None and held.region == "city"
    # Where the rest can be read over the network, a region that holds only part stands aside.
    assert staged_terrain(route, tmp_path, least=1.0) is None


def test_a_staged_file_that_is_gone_is_not_offered(tmp_path: Path) -> None:
    _stage(tmp_path, "city", BOX, dem="dem.tif")
    found = staged_terrain(_route((LAT, LON), (LAT + 0.001, LON)), tmp_path)
    assert found is not None and found.files == {}


def test_staged_reads_are_not_charged_and_a_root_file_wins(tmp_path: Path) -> None:
    staged = Path(_degrees(tmp_path / "staged" / "dem.tif", 5.0))
    budget = Budget(raster_windows_max=0)
    store = FileRasterStore(
        tmp_path / "root",
        remote={"dem": "https://example.invalid/dem.tif"},
        budget=budget,
        staged={"dem": [staged]},
    )
    box = BBox(min_lon=LON - 0.001, min_lat=LAT - 0.001, max_lon=LON + 0.001, max_lat=LAT + 0.001)
    window = store.read_window_meta("dem", box)
    assert window is not None and float(window.array.max()) == 5.0
    assert store.has_layer("dem") and not store.has_layer("canopy")
    _degrees(tmp_path / "root" / "dem.tif", 1.0)
    window = store.read_window_meta("dem", box)
    assert window is not None and float(window.array.max()) == 1.0


def test_files_side_by_side_answer_as_one(tmp_path: Path) -> None:
    """San Francisco to San Jose crosses a 3DEP tile edge, and half of it had no elevation."""
    west = (BOX[0], BOX[1], LON, BOX[3])
    east = (LON, BOX[1], BOX[2], BOX[3])
    store = FileRasterStore(
        tmp_path / "root",
        staged={
            "dem": [
                Path(_degrees(tmp_path / "w.tif", 1.0, west)),
                Path(_degrees(tmp_path / "e.tif", 2.0, east)),
            ]
        },
    )
    window = store.read_window_meta(
        "dem",
        BBox(min_lon=LON - 0.002, min_lat=LAT - 0.001, max_lon=LON + 0.002, max_lat=LAT + 0.001),
    )
    assert window is not None
    row = window.array[window.array.shape[0] // 2]
    assert row[1] == 1.0 and row[-2] == 2.0 and np.isfinite(row[1:-1]).all()


def test_the_network_map_names_every_tile_the_route_is_in() -> None:
    urls = three_dep_urls(_route((37.77, -122.4), (37.33, -121.9)))
    assert [u.rsplit("/", 2)[1] for u in urls] == ["n38w122", "n38w123"]


# --- through a context ------------------------------------------------------


def _open(tmp_path: Path, pins: SnapshotPins, **kwargs: Any) -> Any:
    return open_context(
        route=_route((LAT, LON), (LAT + 0.001, LON)),
        root=tmp_path / "root",
        snapshot=pins,
        start_at=datetime(2026, 7, 1, 7),
        profile=PreferenceProfile(),
        **kwargs,
    )


def test_a_plan_reads_the_staged_region_and_pins_what_it_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    regions = tmp_path / "terrain"
    monkeypatch.setenv("LONGRUN_TERRAIN_DIR", str(regions))
    _stage(
        regions,
        "city",
        BOX,
        dem=_degrees(regions / "city" / "dem.tif", 5.0),
        canopy=_degrees(regions / "city" / "canopy.tif", 9.0),
    )
    pins = SnapshotPins()
    with _open(tmp_path, pins) as ctx:
        assert ctx.rasters.has_layer("canopy")
    assert (pins.dem_resolution_m, pins.canopy_version) == (10.0, "canopy@city")
    assert pins.layer_vintages == {"dem": "dem@city", "canopy": "canopy@city"}

    # Offline it is still this machine's own ground. A recording's is what was frozen beside it.
    offline, replay = SnapshotPins(), SnapshotPins()
    with _open(tmp_path, offline, offline=True) as ctx:
        assert ctx.rasters.has_layer("canopy")
    assert offline == pins
    (tmp_path / "root").mkdir()
    (tmp_path / "root" / "ways.gpkg").touch()
    with _open(tmp_path, replay, offline=True) as ctx:
        assert not ctx.rasters.has_layer("canopy")
    assert replay == SnapshotPins()


def test_lidar_is_painted_over_the_ten_metre_ground(tmp_path: Path) -> None:
    from longrun.core.geo.dsm import build_tile, tile_specs

    half = (BOX[0], BOX[1], LON, BOX[3])
    wide = (LON - 0.05, LAT - 0.05, LON + 0.05, LAT + 0.05)
    route = _route((LAT, LON - 0.0005), (LAT, LON + 0.0005))
    with _open(tmp_path, SnapshotPins()) as ctx:
        ctx.rasters = FileRasterStore(
            tmp_path,
            staged={
                "dem": [Path(_degrees(tmp_path / "s" / "dem.tif", 5.0, wide))],
                "lidar": [Path(_degrees(tmp_path / "s" / "lidar.tif", 7.0, half))],
            },
        )
        spec = tile_specs(route)[0]
        tile = build_tile(spec, route, ctx)
        ctx.rasters = FileRasterStore(tmp_path, staged={"dem": ctx.rasters.staged["dem"]})
        coarse = build_tile(spec, route, ctx)
    values = tile.surface[np.isfinite(tile.surface)]
    assert set(np.unique(np.round(values)).tolist()) == {5.0, 7.0}
    assert (tile.valid == coarse.valid).all()  # a hole in the lidar is not a hole in the ground
    # One ground, seen better: not a fourth source `DSM_CONFIDENCE` has no row for.
    assert [c.layer for c in tile.contributions] == ["dem", "canopy", "buildings"]


def test_a_layer_read_from_files_or_a_network_is_known_by_them(tmp_path: Path) -> None:
    """For the record of a plan, which a replay with other terrain is refused by (ADR 0116)."""
    tiles = [Path(_degrees(tmp_path / f"{n}.tif", n)) for n in (1.0, 2.0)]
    far = {"canopy": "https://example.org/canopy.tif"}

    def store(offline: bool = False) -> FileRasterStore:
        return FileRasterStore(tmp_path / "x", remote=far, offline=offline, staged={"dem": tiles})

    here = store()
    box = BBox(min_lon=BOX[0], min_lat=BOX[1], max_lon=BOX[2], max_lat=BOX[3])
    assert here.has_layer("dem") and here.has_layer("canopy") and here.loads.read == {}
    assert here.read_window("dem", box) is not None and not here.has_layer("lidar")
    first = here.loads.read["dem"]
    assert here.loads.read == {"dem": first, "lidar": {}} and len(first) == 2
    # What is worked out from it and kept stands on it, though no window of it is read.
    kept = store()
    assert kept.fingerprint("dem") and kept.loads.read == {"dem": first}
    _degrees(tiles[1], 3.0)
    now = store().loads.now("dem")
    assert now.keys() == first.keys()
    assert [now[str(tile)] == first[str(tile)] for tile in tiles] == [True, False]
    assert store().loads.now("canopy") and not store(offline=True).loads.now("canopy")
