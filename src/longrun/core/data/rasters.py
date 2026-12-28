"""Where the national rasters live, and how to name the tile you need (scope 5, 13).

`FileRasterStore` already reads a COG over `/vsicurl/` given a URL; this is the part that
works out *which* URL. Two sources, and they are named very differently:

* **3DEP** is deterministic. Tiles are one degree square, named for their north-west
  corner — `n38w123` covers latitude 37-38 and longitude -123 to -122 — so the URL is
  arithmetic and needs no index and no network to compute.
* **Meta/WRI canopy** is not. Tiles are quadkeys and the mapping from a coordinate to a
  tile id lives in a 15 MB `tiles.geojson`, so resolving one means fetching an index —
  which goes through the cache like every other external read, and is keyed by nothing but
  the release, because a tile index has no date.

**The network is not used by default.** A context reads the rasters its fixture directory
carries, then the ones a region build staged on this machine (`staged_terrain`, ADR 0089), and
reaches S3 only when asked with `--remote-rasters`. That is not timidity:
`conftest._block_network` fails any non-`network` test that opens an off-host socket, so a store
that silently reached S3 would make every golden route unrunnable in CI — and GDAL's
`/vsicurl/` reads bypass `cache.fetch`, the budget and `LONGRUN_OFFLINE` entirely, which is a
hole worth keeping deliberate rather than accidental.

Mosaicking is the region build's concern (scope 13 step 3, `regions/terrain.py`). A route in no
staged region still gets every ten-metre tile it has a point in (`three_dep_urls`).
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from longrun.core.data.where import terrain_dir

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route

#: 1/3 arc-second (~10 m) 3DEP, the resolution with national coverage. 1 m LiDAR exists for
#: some counties under a different prefix and a different tiling; scope 7.4 wants it "where
#: LiDAR exists", which is a region-build lookup rather than a URL template.
THREE_DEP_ROOT = "https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/13/TIFF/current"

CANOPY_ROOT = "https://dataforgood-fb-data.s3.amazonaws.com/forests/v1/alsgedi_global_v6_float"

#: The tile index, fetched once and cached. It has no date — a release is a release — so it
#: is keyed under a fixed day like the NWS `/points` lookup.
CANOPY_INDEX_URL = f"{CANOPY_ROOT}/tiles.geojson"
CANOPY_INDEX_DAY = "static"
#: What a manifest calls that release (scope 6.4).
CANOPY_VERSION = "meta-wri-chm-v1"

#: Where a region build stages its rasters (`regions/terrain.py`, ADR 0089), one folder a region.
TERRAIN_ROOT = "data/terrain"
STAGED_INDEX = "index.json"

HTTP_TIMEOUT_S = 60.0


def three_dep_tile(lat: float, lon: float) -> str:
    """The 3DEP tile name covering a coordinate, e.g. `n38w123`.

    Named for the north-west corner, so a point at 37.8 N is in the `n38` row and a point
    at 122.4 W is in the `w123` column. Off by one either way and the read succeeds against
    the wrong hill.
    """
    north = math.ceil(lat)
    west = math.ceil(abs(lon)) if lon < 0 else math.floor(lon)
    hemisphere = "n" if lat >= 0 else "s"
    meridian = "w" if lon < 0 else "e"
    return f"{hemisphere}{abs(north):02d}{meridian}{abs(west):03d}"


def three_dep_url(lat: float, lon: float) -> str:
    tile = three_dep_tile(lat, lon)
    return f"{THREE_DEP_ROOT}/{tile}/USGS_13_{tile}.tif"


def canopy_tile_url(tile_id: str) -> str:
    return f"{CANOPY_ROOT}/chm/{tile_id}.tif"


def canopy_tile_for(lat: float, lon: float, ctx: ScorerContext) -> str | None:
    """The canopy tile covering a coordinate, or None when the index does not have one.

    The index is fetched through `cache.fetch`, so an offline run replays it and a run
    without a recording says so rather than reaching out. Only the tile ids and their
    bounding boxes are kept — the raw file is 15 MB of geometry and nothing here needs the
    polygons.
    """
    from longrun.core.data.cache import fetch
    from longrun.core.data.outage import MAX_SILENCES, ask, within

    def producer() -> Any:
        import httpx

        def get() -> Any:
            response = httpx.get(
                CANOPY_INDEX_URL, timeout=within(HTTP_TIMEOUT_S), follow_redirects=True
            )
            response.raise_for_status()
            return index_bounds(response.json())

        return ask(ctx, CANOPY_INDEX_URL, get, patience=MAX_SILENCES)

    index = fetch(ctx.cache, "canopy.tile_index", {"release": "v6"}, CANOPY_INDEX_DAY, producer)
    for entry in index.get("tiles", []):
        min_lon, min_lat, max_lon, max_lat = entry["bbox"]
        if min_lon <= lon <= max_lon and min_lat <= lat <= max_lat:
            return str(entry["id"])
    return None


def index_bounds(payload: dict[str, Any]) -> dict[str, Any]:
    """Reduce the tile index to ids and bounding boxes, which is all a lookup needs."""
    tiles = []
    for feature in payload.get("features", []):
        properties = feature.get("properties") or {}
        tile_id = properties.get("tile") or properties.get("id") or properties.get("quadkey")
        geometry = feature.get("geometry") or {}
        coords = geometry.get("coordinates") or []
        flat = _flatten(coords)
        if tile_id is None or not flat:
            continue
        lons = [x for x, _ in flat]
        lats = [y for _, y in flat]
        tiles.append({"id": str(tile_id), "bbox": [min(lons), min(lats), max(lons), max(lats)]})
    return {"tiles": tiles}


def _flatten(coords: Any) -> list[tuple[float, float]]:
    if (
        isinstance(coords, list)
        and len(coords) == 2
        and all(isinstance(v, int | float) for v in coords)
    ):
        return [(float(coords[0]), float(coords[1]))]
    if isinstance(coords, list):
        return [point for item in coords for point in _flatten(item)]
    return []


def remote_rasters(route: Route, ctx: ScorerContext | None = None) -> dict[str, str]:
    """URLs for the national rasters covering a route's centroid.

    Returned as the `remote` map `FileRasterStore` takes, so a local fixture of the same
    name still wins — which is what lets a golden route stay hermetic while a real run
    reaches for the same layer name.
    """
    from longrun.core.geo.projections import centroid

    middle = centroid(route)
    urls = {"dem": three_dep_url(middle.lat, middle.lon)}
    if ctx is not None:
        tile = canopy_tile_for(middle.lat, middle.lon, ctx)
        if tile is not None:
            urls["canopy"] = canopy_tile_url(tile)
    return urls


@dataclass(frozen=True)
class StagedTerrain:
    """One region's rasters on this machine, and what each was made from (ADR 0089)."""

    region: str
    bounds: tuple[float, float, float, float]
    #: Layer name to its files. More than one only for lidar, which has one per UTM zone.
    files: dict[str, tuple[Path, ...]]
    vintages: dict[str, str]
    resolutions_m: dict[str, float]


def terrain_root() -> Path:
    """Where a region build stages terrain: `LONGRUN_TERRAIN_DIR`, else `data/terrain` of the
    folder it is started in. A plan reads it from `where.terrain_dir`, which looks further."""
    return Path(os.environ.get("LONGRUN_TERRAIN_DIR") or TERRAIN_ROOT).expanduser()


#: The least of a route a staged region must hold to be the one it is read from.
MOSTLY_HELD = 0.5


def staged_terrain(
    route: Route, root: Path | None = None, *, least: float = MOSTLY_HELD
) -> StagedTerrain | None:
    """The staged region that holds most of a route, or None where none holds `least` of it.

    All of it was asked until ADR 0090, and a 110 km line that went 700 m past the north edge
    lost its elevation, its shade and its pace on every hill for the whole way. Past the edge
    there is no value, and everything that reads one says how much it was missing. The smaller
    box wins where two regions hold as much. An index that will not parse, or names a file that
    is gone, is passed over, because a build may be rewriting it. So is a folder not named after
    the region its index names: it is a copy somebody set aside, and `kcmetro.old105`, whose box
    was the smaller, was read in place of the region that had replaced it.
    """
    folder = terrain_dir() if root is None else root
    if not route.points or not folder.is_dir():
        return None
    found: list[tuple[tuple[float, float], StagedTerrain]] = []
    for path in sorted(folder.glob(f"*/{STAGED_INDEX}")):
        try:
            index = json.loads(path.read_text(encoding="utf-8"))
            region = str(index.get("region") or path.parent.name)
            w, s, e, n = (float(v) for v in index["bounds"])
            entries = {name: entry for name, entry in index["layers"].items() if entry["files"]}
            files = {
                name: tuple(path.parent / str(f) for f in entry["files"])
                for name, entry in entries.items()
            }
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        if region != path.parent.name:
            continue
        held = sum(w <= p.lon <= e and s <= p.lat <= n for p in route.points)
        share = held / len(route.points)
        if not held or share < least:
            continue
        files = {name: paths for name, paths in files.items() if all(p.exists() for p in paths)}
        found.append(
            (
                (-share, (e - w) * (n - s)),
                StagedTerrain(
                    region=region,
                    bounds=(w, s, e, n),
                    files=files,
                    vintages={
                        name: str(entries[name]["vintage"])
                        for name in files
                        if entries[name].get("vintage")
                    },
                    resolutions_m={
                        name: float(entries[name]["resolution_m"])
                        for name in files
                        if entries[name].get("resolution_m")
                    },
                ),
            )
        )
    return min(found, key=lambda pair: pair[0])[1] if found else None


def three_dep_urls(route: Route) -> list[str]:
    """Every one-degree 3DEP tile a route has a point in.

    Not the one under its centroid: San Francisco to San Jose crosses 122 W, and half of
    that route had no elevation.
    """
    cells = {(math.floor(p.lat), math.floor(p.lon)) for p in route.points}
    return sorted({three_dep_url(lat + 0.5, lon + 0.5) for lat, lon in cells})


__all__ = [
    "CANOPY_VERSION",
    "STAGED_INDEX",
    "TERRAIN_ROOT",
    "StagedTerrain",
    "index_bounds",
    "staged_terrain",
    "terrain_root",
    "three_dep_urls",
    "CANOPY_INDEX_URL",
    "CANOPY_ROOT",
    "THREE_DEP_ROOT",
    "canopy_tile_for",
    "canopy_tile_url",
    "remote_rasters",
    "three_dep_tile",
    "three_dep_url",
]
