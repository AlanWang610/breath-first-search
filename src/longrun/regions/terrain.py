"""A region's terrain and canopy, staged as local tiled rasters (scope 5, 13 step 3; ADR 0089).

ADR 0007 left both rasters on S3 and read windows of them at plan time. That holds for a short
route over 3DEP and nothing else: the canopy tiles are 65536-pixel strips with no overviews, so
the smallest window costs whole rows of the planet, and a 90 km route opens about fifty of them.
A plan has three minutes (scope 6.4). A region build has as long as it needs, so the region's
own piece is fetched here, once, into `data/terrain/<region>/`:

* `dem.tif` - 3DEP 1/3 arc-second, the ten-metre ground every region has.
* `lidar-<epsg>.tif` - 3DEP one-metre lidar at `LIDAR_CELL_M`, where any was flown. One file
  per UTM zone, because that is how USGS publishes it.
* `canopy.tif` - Meta/WRI canopy height, halved in resolution by taking the tallest pixel.
* `dem-graph.tif` - the same ground over the whole routing extract, for a region whose extract is
  wider than its polygon. Only the graph import reads it (`graph_ground`).
* `index.json` - the box, and what each file was made from. `core.data.rasters` finds a staged
  region through it, and a file it does not name is not read.

Two metres rather than one is scope 5's own figure for the surface model. It is a quarter of the
bytes, and it is what 3DEP's first overview already holds.
"""

from __future__ import annotations

import json
import math
import shutil
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import repeat
from pathlib import Path
from typing import Any

from longrun.core.data.rasters import (
    CANOPY_INDEX_URL,
    CANOPY_VERSION,
    STAGED_INDEX,
    TERRAIN_ROOT,
    canopy_tile_url,
    index_bounds,
    three_dep_tile,
    three_dep_url,
)

Bounds = tuple[float, float, float, float]

#: The National Map's product search: which one-metre tiles exist over a box.
TNM_PRODUCTS = "https://tnmaccess.nationalmap.gov/api/v1/products"
LIDAR_DATASET = "Digital Elevation Model (DEM) 1 meter"

#: The cell lidar is staged at. Scope 5: "DSM downsampled to 2 m".
LIDAR_CELL_M = 2.0

#: Beyond the region, in degrees, so a route along its edge still has a horizon: the ray-cast
#: looks this far and further only over ground a plan does not reach.
MARGIN_DEG = 0.01

#: Tiles fetched at once. The wait is S3's, so this is about the network and not the cores.
FETCHERS = 8

NODATA = -9999.0

#: How GDAL should treat a bucket: do not list it, and join neighbouring ranges.
GDAL_ENV: dict[str, str] = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES",
    "GDAL_HTTP_MAX_RETRY": "5",
    "GDAL_HTTP_RETRY_DELAY": "2",
    "VSI_CACHE": "TRUE",
}


@dataclass(frozen=True)
class LidarTile:
    """One published one-metre tile."""

    url: str
    title: str
    published: str


def tiles_for(bounds: Bounds) -> list[str]:
    """The one-degree 3DEP tiles a box meets, and none that it only touches the edge of."""
    west, south, east, north = bounds
    lats = [row + 0.5 for row in range(math.floor(south), math.ceil(north))]
    lons = [column + 0.5 for column in range(math.floor(west), math.ceil(east))]
    return sorted({three_dep_tile(lat, lon) for lat in lats for lon in lons})


def _tile_url(tile: str) -> str:
    # The middle of the tile named for its north-west corner.
    return three_dep_url(int(tile[1:3]) - 0.5, -int(tile[4:7]) + 0.5)


def published_tiles(bounds: Bounds) -> list[str]:
    """`tiles_for`, less the ones USGS has no file for: a degree of open ocean is not published.

    Only a 404 says that. Any other failure is left for the read to raise on, because a tile
    that was merely unreachable would otherwise become a hole nobody chose.
    """
    import httpx

    return [
        tile
        for tile in tiles_for(bounds)
        if httpx.head(_tile_url(tile), timeout=60).status_code != 404
    ]


def _vsi(url: str) -> str:
    """How GDAL opens a source: over the network when it is there, and as a path otherwise."""
    return f"/vsicurl/{url}" if "://" in url else url


def lidar_tiles(payload: dict[str, Any]) -> list[LidarTile]:
    """One-metre tiles out of a National Map answer, oldest first.

    Oldest first because they are painted in this order: where two surveys flew the same
    ground, the later one is what stays.
    """
    found = {
        str(item["downloadURL"]): LidarTile(
            url=str(item["downloadURL"]),
            title=str(item.get("title") or ""),
            published=str(item.get("publicationDate") or ""),
        )
        for item in payload.get("items", [])
        if str(item.get("downloadURL") or "").lower().endswith(".tif")
    }
    return sorted(found.values(), key=lambda t: (t.published, t.url))


def find_lidar(bounds: Bounds, get: Callable[[str, dict[str, Any]], Any]) -> list[LidarTile]:
    """Every one-metre tile over a box, paged until the service has no more."""
    page = 200
    items: list[Any] = []
    while True:
        answer = get(
            TNM_PRODUCTS,
            {
                "datasets": LIDAR_DATASET,
                "bbox": ",".join(f"{v:.6f}" for v in bounds),
                "outputFormat": "JSON",
                "max": page,
                "offset": len(items),
            },
        )
        batch = answer.get("items")
        if not isinstance(batch, list) or (answer.get("errors") and not batch):
            # No answer, and not ground nobody has flown.
            raise ValueError(f"{TNM_PRODUCTS} gave no list of tiles: {str(answer)[:200]}")
        items.extend(batch)
        if not batch or len(items) >= int(answer.get("total") or 0):
            return lidar_tiles({"items": items})


def _profile(**extra: Any) -> dict[str, Any]:
    return {
        "driver": "GTiff",
        "count": 1,
        "tiled": True,
        "blockxsize": 512,
        "blockysize": 512,
        "compress": "deflate",
        "zlevel": 1,
        "BIGTIFF": "IF_SAFER",
        **extra,
    }


def _finish(partial: Path, target: Path) -> Path:
    """Rename a whole file into place, so an interrupted build never leaves half of one."""
    partial.replace(target)
    return target


def stage_dem(bounds: Bounds, tiles: Sequence[str], target: Path) -> Path:
    """The ten-metre ground under a box, as one file however many tiles it spans."""
    import rasterio
    from rasterio.merge import merge

    urls = [_vsi(_tile_url(tile)) for tile in tiles]
    sources = [rasterio.open(url) for url in urls]
    try:
        array, transform = merge(sources, bounds=bounds, nodata=NODATA)
        crs = sources[0].crs
    finally:
        for source in sources:
            source.close()
    partial = target.with_suffix(".part.tif")
    height, width = array.shape[1:]
    profile = _profile(
        dtype="float32",
        predictor=3,
        nodata=NODATA,
        crs=crs,
        transform=transform,
        height=height,
        width=width,
    )
    with rasterio.open(partial, "w", **profile) as out:
        out.write(array[0], 1)
    return _finish(partial, target)


#: `GroundGrid.java`'s header: magic, width, height, west, north, cell width, cell height.
GRID_HEADER = "<8s2i4d"
GRID_MAGIC = b"LRGRID01"
#: The tag that carries a graph DEM's vintage, since the index is only of what a plan reads.
VINTAGE_TAG = "LONGRUN_VINTAGE"
#: And the one that carries the vintage of the staged `dem.tif` it was made beside.
BESIDE_TAG = "LONGRUN_BESIDE"
WIDE_DEM = "dem-graph.tif"


def graph_ground(
    region: str,
    box: Bounds,
    *,
    root: Path = Path(TERRAIN_ROOT),
    force: bool = False,
    log: Callable[[str], None] = lambda _: None,
) -> tuple[Path, str]:
    """The ten-metre ground under a region's whole extract, and its vintage (scope 4.3, 7.1).

    The staged `dem.tif` when it reaches that far. The Bay Area's extract runs well past its
    polygon, and a street outside the staged ground would be flat to the router for no reason
    anybody could see, so there a wider file is staged once and kept.
    """
    import rasterio

    folder = root / region
    wide = folder / WIDE_DEM
    held = held_ground(region, box, root=root)
    if held is not None and not (force and held[0] == wide):
        return held
    folder.mkdir(parents=True, exist_ok=True)
    tiles = published_tiles(box)
    log(f"  staging the ground under the extract: {len(tiles)} one-degree tile(s)")
    # Named and dated before it takes the old one's place: a kill between the two left a file
    # with no date, and a graph built over it has slopes from nobody knows when.
    fresh = wide.with_suffix(".next.tif")
    with rasterio.Env(**GDAL_ENV):
        stage_dem(box, tiles, fresh)
    vintage = _dated([_tile_url(tile) for tile in tiles], "3dep-13")
    with rasterio.open(fresh, "r+") as source:
        source.update_tags(**{VINTAGE_TAG: vintage, BESIDE_TAG: _dem_vintage(folder)})
    return _finish(fresh, wide), vintage


def held_ground(region: str, box: Bounds, *, root: Path) -> tuple[Path, str] | None:
    """What `graph_ground` would answer from this disk alone, or None if it would have to fetch.

    The wider file is of the terrain it was staged beside. Once that has been renewed the file
    is behind it, whether or not the refresh got as far as staging another.
    """
    import rasterio

    folder = root / region
    index = _read_index(folder)
    bounds = index.get("bounds")
    dem = (index.get("layers") or {}).get("dem") or {}
    if bounds and dem.get("files") and _covers(bounds, box) and (folder / "dem.tif").exists():
        return folder / "dem.tif", str(dem.get("vintage"))
    wide = folder / WIDE_DEM
    if not wide.exists():
        return None
    with rasterio.open(wide) as source:
        tags = source.tags()
        # A file from before the second tag has none, and is taken at its word.
        behind = tags.get(BESIDE_TAG, _dem_vintage(folder)) != _dem_vintage(folder)
        if behind or not tags.get(VINTAGE_TAG) or not _covers(source.bounds, box):
            return None
        return wide, str(tags[VINTAGE_TAG])


def _dem_vintage(folder: Path) -> str:
    dem = (_read_index(folder).get("layers") or {}).get("dem") or {}
    return str(dem.get("vintage") or "none")


def _covers(held: Sequence[float], box: Bounds) -> bool:
    """Whether one box holds another, to within the cell a raster's edge is rounded to."""
    cell = 1e-4
    return (
        held[0] <= box[0] + cell
        and held[1] <= box[1] + cell
        and held[2] >= box[2] - cell
        and held[3] >= box[3] - cell
    )


def write_grid(source: Path, target: Path) -> Path:
    """A DEM as the flat file the graph importer maps into memory; no-data becomes NaN.

    Flat because the importer runs on a JVM with no GeoTIFF reader, and mapped because the Bay
    Area's is over a gigabyte. The caller deletes it: it says nothing the DEM does not.
    """
    import struct

    import numpy as np
    import rasterio
    from rasterio.windows import Window

    with rasterio.open(source) as dem, target.open("wb") as out:
        step = dem.transform
        out.write(
            struct.pack(
                GRID_HEADER, GRID_MAGIC, dem.width, dem.height, step.c, step.f, step.a, -step.e
            )
        )
        rows = 512
        for top in range(0, dem.height, rows):
            window = Window(0, top, dem.width, min(rows, dem.height - top))
            cells = dem.read(1, window=window).astype("<f4")
            if dem.nodata is not None:
                cells[cells == np.float32(dem.nodata)] = np.nan
            out.write(cells.tobytes())
    return target


def stage_canopy(bounds: Bounds, urls: Sequence[str], target: Path) -> Path:
    """Canopy height over a box at half resolution, each cell the tallest of its four.

    Tallest rather than mean for the reason `dsm.build_tile` warps with `max`: a horizon is
    the highest thing on the ray. Read in bands of whole strips, because a strip is the least
    the published file can be read by.
    """
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds
    from rasterio.windows import Window

    with rasterio.open(_vsi(urls[0])) as first:
        cell, crs = first.transform.a, first.crs
        origin_x, origin_y = first.transform.c, first.transform.f
    west, south, east, north = transform_bounds("EPSG:4326", crs, *bounds)
    # The published tiles share one grid; snapping to every second pixel of it keeps the
    # halved cells whole across a tile edge.
    step = 2 * cell
    left = origin_x + math.floor((west - origin_x) / step) * step
    top = origin_y - math.floor((origin_y - north) / step) * step
    width, height = math.ceil((east - left) / step), math.ceil((top - south) / step)
    partial = target.with_suffix(".part.tif")
    profile = _profile(
        dtype="uint8",
        crs=crs,
        transform=from_origin(left, top, step, step),
        height=height,
        width=width,
    )

    def bands() -> Iterable[tuple[str, int, int]]:
        for url in urls:
            with rasterio.open(_vsi(url)) as source:
                source_top, rows = source.transform.f, source.height
            start = round((source_top - top) / step)
            for row in range(max(0, -start), min(height, rows // 2 - start), BAND_ROWS):
                yield url, row, min(BAND_ROWS, height - row, rows // 2 - start - row)

    def read(band: tuple[str, int, int]) -> tuple[int, int, Any]:
        url, row, count = band
        with rasterio.open(_vsi(url)) as source:
            column = round((left - source.transform.c) / step)
            first_column = max(0, column)
            columns = min(column + width, source.width // 2) - first_column
            window = Window(
                2 * first_column,
                2 * (row + round((source.transform.f - top) / step)),
                2 * columns,
                2 * count,
            )
            fine = source.read(1, window=window)
        tallest = fine.reshape(count, 2, columns, 2).max(axis=(1, 3))
        return row, first_column - column, tallest.astype(np.uint8)

    with (
        rasterio.Env(**GDAL_ENV),
        rasterio.open(partial, "w", **profile) as out,
        ThreadPoolExecutor(FETCHERS) as pool,
    ):
        for row, column, tallest in pool.map(read, bands()):
            out.write(tallest, 1, window=Window(column, row, tallest.shape[1], tallest.shape[0]))
    return _finish(partial, target)


#: Rows of the halved canopy read at a time: 512 of them is 1024 published strips.
BAND_ROWS = 512


def _read_lidar(tile: LidarTile, grid: tuple[float, float, int, int]) -> tuple[Any, Any] | None:
    """One tile at `LIDAR_CELL_M`, cut to the staged grid: its window there, and the ground."""
    import numpy as np
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.windows import Window

    left, top, width, height = grid
    with rasterio.open(_vsi(tile.url)) as source:
        column = round((source.bounds.left - left) / LIDAR_CELL_M)
        row = round((top - source.bounds.top) / LIDAR_CELL_M)
        shape = (
            round(source.height * source.res[1] / LIDAR_CELL_M),
            round(source.width * source.res[0] / LIDAR_CELL_M),
        )
        ground = source.read(1, out_shape=shape, resampling=Resampling.average, masked=True).filled(
            np.nan
        )
    r0, c0 = max(0, -row), max(0, -column)
    r1, c1 = min(shape[0], height - row), min(shape[1], width - column)
    if r1 <= r0 or c1 <= c0:
        return None
    # Sixty-fourths of a metre: far below lidar's own error, and the bits it clears are most
    # of what the file would otherwise be.
    kept = np.round(ground[r0:r1, c0:c1] * 64.0) / 64.0
    return Window(column + c0, row + r0, c1 - c0, r1 - r0), kept.astype(np.float32)


def stage_lidar(bounds: Bounds, tiles: Sequence[LidarTile], folder: Path) -> dict[str, Path]:
    """One-metre lidar at `LIDAR_CELL_M`, one file per UTM zone, keyed by EPSG code."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds

    def place(tile: LidarTile) -> tuple[str, LidarTile]:
        with rasterio.open(_vsi(tile.url)) as source:
            return str(source.crs.to_epsg()), tile

    zones: dict[str, list[LidarTile]] = {}
    out: dict[str, Path] = {}
    with rasterio.Env(**GDAL_ENV), ThreadPoolExecutor(FETCHERS) as pool:
        for epsg, tile in pool.map(place, tiles):
            zones.setdefault(epsg, []).append(tile)
        for epsg, members in sorted(zones.items()):
            west, south, east, north = transform_bounds("EPSG:4326", f"EPSG:{epsg}", *bounds)
            cell = LIDAR_CELL_M
            left, top = math.floor(west / cell) * cell, math.ceil(north / cell) * cell
            width, height = math.ceil((east - left) / cell), math.ceil((top - south) / cell)
            target = folder / f"lidar-{epsg}.tif"
            partial = target.with_suffix(".part.tif")
            profile = _profile(
                dtype="float32",
                predictor=3,
                nodata=NODATA,
                crs=f"EPSG:{epsg}",
                transform=from_origin(left, top, cell, cell),
                height=height,
                width=width,
                # Most of the box may be unflown, and an unwritten block costs nothing.
                SPARSE_OK=True,
            )

            grid = (left, top, width, height)
            with rasterio.open(partial, "w+", **profile) as sink:
                # In published order, a few at a time: `map` would hold every tile at once.
                for start in range(0, len(members), FETCHERS):
                    batch = members[start : start + FETCHERS]
                    for piece in pool.map(_read_lidar, batch, repeat(grid)):
                        if piece is None:
                            continue
                        window, ground = piece
                        held = sink.read(1, window=window)
                        flown = np.isfinite(ground)
                        held[flown] = ground[flown]
                        sink.write(held, 1, window=window)
            out[epsg] = _finish(partial, target)
    return out


def stage_region(
    region: str,
    bounds: Bounds,
    *,
    root: Path = Path(TERRAIN_ROOT),
    force: bool = False,
    get: Callable[[str, dict[str, Any]], Any] | None = None,
    log: Callable[[str], None] = lambda _: None,
) -> dict[str, Any]:
    """Stage every raster a region has, and write the index last.

    A file already there is kept unless `force`: the sources are revised yearly at most
    (scope 5), and the lidar alone is gigabytes. A source that has nothing over the region is
    in the index as an empty answer, which is a different fact from one never asked.

    What is fetched goes to a folder beside the staged files, and takes their place when all of
    it is here. A refresh that dies leaves the region the terrain it had.
    """
    import httpx
    import rasterio

    if get is None:
        from longrun.core.data.national import get_json

        get = get_json
    west, south, east, north = bounds
    box = (west - MARGIN_DEG, south - MARGIN_DEG, east + MARGIN_DEG, north + MARGIN_DEG)
    folder = root / region
    folder.mkdir(parents=True, exist_ok=True)
    _adopt(folder)
    fresh = folder / INCOMING
    shutil.rmtree(fresh, ignore_errors=True)
    fresh.mkdir()
    before = _read_index(folder)
    layers: dict[str, Any] = {}

    def kept(layer: str) -> bool:
        entry = (before.get("layers") or {}).get(layer)
        if force or before.get("bounds") != list(box) or entry is None:
            return False
        if not all((folder / name).exists() for name in entry["files"]):
            return False
        # Kept, and as old as it was: only what is fetched is new. An index from before each
        # layer had a date has one for all of them.
        layers[layer] = {"staged_at": before.get("staged_at"), **entry}
        log(f"  {layer}: already staged")
        return True

    def record(layer: str, files: Iterable[Path], **facts: Any) -> None:
        files = sorted(files)
        names = [path.name for path in files]
        size = sum(path.stat().st_size for path in files) / 1e6
        now = datetime.now(UTC).replace(microsecond=0).isoformat()
        layers[layer] = {"files": names, "size_mb": round(size, 1), "staged_at": now, **facts}
        log(f"  {layer}: {', '.join(names) or 'none published here'}, {size:,.0f} MB")

    with rasterio.Env(**GDAL_ENV):
        if not kept("dem"):
            degrees = published_tiles(box)
            path = stage_dem(box, degrees, fresh / "dem.tif")
            record(
                "dem",
                [path],
                resolution_m=10.0,
                tiles=degrees,
                vintage=_dated([_tile_url(tile) for tile in degrees], "3dep-13"),
            )
        if not kept("canopy"):
            index = httpx.get(CANOPY_INDEX_URL, timeout=120, follow_redirects=True)
            index.raise_for_status()
            ids = [
                str(tile["id"])
                for tile in index_bounds(index.json())["tiles"]
                if _meets(tile["bbox"], box)
            ]
            urls = [canopy_tile_url(tile) for tile in ids]
            files = [stage_canopy(box, urls, fresh / "canopy.tif")] if urls else []
            record("canopy", files, resolution_m=2.0, tiles=ids, vintage=CANOPY_VERSION)
        if not kept("lidar"):
            tiles = find_lidar(box, get)
            log(f"  lidar: {len(tiles)} one-metre tile(s) published over the region")
            staged = stage_lidar(box, tiles, fresh) if tiles else {}
            newest = max((t.published for t in tiles), default="")
            record(
                "lidar",
                staged.values(),
                resolution_m=LIDAR_CELL_M,
                source_resolution_m=1.0,
                tiles=[t.title for t in tiles],
                vintage=f"3dep-1m@{newest}" if newest else None,
            )

    dates = [entry["staged_at"] for entry in layers.values()]
    index_file = {
        "region": region,
        "bounds": list(box),
        # As old as the oldest of them, and of no known age when one of them is.
        "staged_at": min(dates) if all(dates) else None,
        "layers": layers,
    }
    partial = fresh / f"{STAGED_INDEX}.part"
    partial.write_text(json.dumps(index_file, indent=2) + "\n", encoding="utf-8")
    partial.replace(fresh / STAGED_INDEX)
    _adopt(folder)
    return index_file


#: Where a region's terrain is staged before it replaces what is there.
INCOMING = "incoming"


def _adopt(folder: Path) -> None:
    """Move a finished staging into place, or finish a move that was interrupted.

    The index is written last into the staging folder, so having one is what says the rest of
    it is whole, and is moved last out of it, so the folder says so until every file has gone.
    """
    fresh = folder / INCOMING
    index = fresh / STAGED_INDEX
    if index.exists():
        for path in sorted(fresh.glob("*.tif")):
            path.replace(folder / path.name)
        index.replace(folder / STAGED_INDEX)
        shutil.rmtree(fresh, ignore_errors=True)


def _read_index(folder: Path) -> dict[str, Any]:
    path = folder / STAGED_INDEX
    if not path.exists():
        return {}
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")))
    except ValueError:
        return {}


def _meets(tile: Sequence[float], box: Bounds) -> bool:
    return tile[0] < box[2] and tile[2] > box[0] and tile[1] < box[3] and tile[3] > box[1]


def _dated(urls: Iterable[str], name: str) -> str:
    """A source and the newest `Last-Modified` among its files, which USGS rewrites in place."""
    from email.utils import parsedate_to_datetime

    import httpx

    days: list[str] = []
    for url in urls:
        header = httpx.head(url, timeout=60).headers.get("last-modified")
        if header:
            days.append(parsedate_to_datetime(header).date().isoformat())
    return f"{name}@{max(days)}" if days else name


__all__ = [
    "LIDAR_CELL_M",
    "LidarTile",
    "find_lidar",
    "graph_ground",
    "held_ground",
    "lidar_tiles",
    "stage_region",
    "tiles_for",
    "write_grid",
]
