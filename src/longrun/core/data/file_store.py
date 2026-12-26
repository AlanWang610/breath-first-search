"""File-backed stores: GeoPackage vectors and COG rasters (scope 4.4, 11).

The implementation the test suite runs on. A 30 km route buffered 400 m is a few
thousand OSM ways — tens of megabytes at most — so a corridor extract fits comfortably in
memory and a shapely 2 `STRtree` answers the four queries in `core.data.base` without a
database server anywhere near CI.

That is the whole payoff of the `LayerStore` seam: `PostGISLayerStore` is a second
implementation of an interface the golden suite has already exercised, rather than the
foundation everything is coupled to. A `network`-marked equivalence test keeps them
honest against each other.

Fixtures are produced by a dev command that runs the corridor queries once against the
live database, so the committed GeoPackage is literally the answer PostGIS gave.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

import geopandas as gpd
import numpy as np

from longrun.core.data.base import RasterWindow
from longrun.core.data.loads import Load, Loads, of_files, stamp
from longrun.core.data.street_names import OTHER_NAMES, folded
from longrun.core.geo.segments import corridor_polygon
from longrun.core.models.geometry import BBox, Corridor, Route

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Mapping, Sequence

    from geopandas import GeoDataFrame

    from longrun.core.models.context import Budget

WGS84 = "EPSG:4326"

#: Fixture formats, in precedence order, one file per layer.
#:
#: GeoPackage is what a fixture freeze writes and what a real golden route carries — it is
#: compact and it is exactly what the database returned. GeoJSON exists for the *synthetic*
#: goldens, whose entire value is that a reviewer can read every tag in a diff and check the
#: expectation by hand; a GeoPackage is a binary blob and `.gitattributes` treats it as one.
#: A zipped GeoPackage is the same file at a fifth of the size: a wide tag table is mostly
#: nulls, SQLite stores each one, and GDAL reads it through the archive (ADR 0091).
LAYER_SUFFIXES = (".gpkg", ".gpkg.zip", ".geojson")


class LayerNotFound(FileNotFoundError):
    """A layer was requested that this fixture directory does not carry.

    Distinct from an empty result: "no water fountains in the corridor" and "nobody ever
    extracted the water layer" are different claims, and only the first is evidence
    (scope 3.6).
    """


class FileLayerStore:
    """Vector layers read from GeoPackages in a directory, one file per layer."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self._cache: dict[str, GeoDataFrame] = {}
        self._vintages: dict[str, str] = {}
        self.loads = Loads(self._load_of)

    def _load_of(self, layer: str) -> Load:
        path = self._path(layer)
        return {} if path is None else of_files([path])

    def _path(self, layer: str) -> Path | None:
        """The file backing a layer, or None when the fixture does not carry it."""
        for suffix in LAYER_SUFFIXES:
            candidate = self.root / f"{layer}{suffix}"
            if candidate.exists():
                return candidate
        return None

    def _load(self, layer: str) -> GeoDataFrame:
        if layer in self._cache:
            return self._cache[layer]
        self.loads.reading(layer)
        path = self._path(layer)
        if path is None:
            wanted = ", ".join(f"{layer}{suffix}" for suffix in LAYER_SUFFIXES)
            raise LayerNotFound(f"no {layer!r} layer under {self.root}: looked for {wanted}")
        frame = gpd.read_file(path)
        if frame.crs is None:
            frame = frame.set_crs(WGS84)
        elif frame.crs.to_string() != WGS84:
            frame = frame.to_crs(WGS84)
        self._cache[layer] = frame
        return frame

    def has_layer(self, layer: str) -> bool:
        """Whether this fixture carries a layer at all (scope 3.6)."""
        if self._path(layer) is not None:
            return True
        self.loads.reading(layer)
        return False

    def is_loaded(self, layer: str) -> bool:
        """A file with features in it, or an empty one cut from a source that was loaded."""
        if self.vintage(layer) is not None:
            return True
        return self.has_layer(layer) and not self._load(layer).empty

    def ways_in_corridor(self, corridor: Corridor) -> GeoDataFrame:
        return self._clip("ways", corridor_polygon(corridor))

    def ways_named(
        self, corridor: Corridor, words: Sequence[Sequence[str]], *, others: bool = False
    ) -> GeoDataFrame:
        """The corridor's ways whose name or ref has one of each of `words` in it somewhere."""
        ways = self.ways_in_corridor(corridor)
        said = np.full(len(ways), "", dtype=object)
        for column in ("name", "ref", *(OTHER_NAMES if others else ())):
            if column in ways.columns:
                said = said + " " + ways[column].fillna("").astype(str).to_numpy(dtype=object)
        held = [
            all(any(word in text for word in either) for either in words)
            for text in map(folded, said)
        ]
        return ways[np.array(held, dtype=bool)]

    def street_names(self, corridor: Corridor) -> list[str]:
        ways = self.ways_in_corridor(corridor)
        return sorted(set(ways["name"].dropna().astype(str))) if "name" in ways.columns else []

    def ways_beside(self, lines: Any, reach_deg: float) -> GeoDataFrame:
        frame = self._load("ways")
        found = frame.sindex.query(lines, predicate="dwithin", distance=reach_deg)[1]
        return frame.iloc[np.unique(found)]

    def points_in_corridor(
        self, corridor: Corridor, kinds: list[str], layer: str = "amenities"
    ) -> GeoDataFrame:
        frame = self._clip(layer, corridor_polygon(corridor))
        if kinds and "kind" in frame.columns:
            frame = frame[frame["kind"].isin(kinds)]
        return frame

    def polygons_intersecting(self, corridor: Corridor, layer: str) -> GeoDataFrame:
        return self._clip(layer, corridor_polygon(corridor))

    def lines_crossing(self, route: Route, layer: str) -> GeoDataFrame:
        from shapely.geometry import LineString

        line = LineString([(p.lon, p.lat) for p in route.points])
        frame = self._load(layer)
        hits = frame.sindex.query(line, predicate="intersects")
        return frame.iloc[hits]

    def _clip(self, layer: str, geometry: Any) -> GeoDataFrame:
        """Spatial-index query then exact predicate, as PostGIS would."""
        frame = self._load(layer)
        if frame.empty:
            return frame
        # Sorted, because the tree answers in an order that depends on the polygon asked: two
        # ways at the same distance from a point were matched differently by two windows that
        # both held them.
        candidates = np.sort(frame.sindex.query(geometry, predicate="intersects"))
        return frame.iloc[candidates]

    def vintage(self, layer: str) -> str | None:
        """Source vintage for the manifest's snapshot pins (scope 6.4)."""
        return self._vintages.get(layer)

    def set_vintage(self, layer: str, vintage: str) -> None:
        self._vintages[layer] = vintage


class FileRasterStore:
    """Rasters read from GeoTIFFs in a directory, one file per layer.

    Also serves remote COGs through GDAL's `/vsicurl/`, which is how 3DEP is read
    without staging a national DEM locally — the tiles on
    `prd-tnm.s3.amazonaws.com` support range requests.
    """

    def __init__(
        self,
        root: Path | str,
        remote: Mapping[str, str | Sequence[str]] | None = None,
        offline: bool = False,
        budget: Budget | None = None,
        staged: Mapping[str, Sequence[Path]] | None = None,
    ) -> None:
        self.root = Path(root)
        #: A region's own rasters (ADR 0089): read after `root` and before the network, and
        #: never charged, because the budget meters what leaves the machine.
        self.staged = {name: tuple(paths) for name, paths in (staged or {}).items()}
        self.remote = remote or {}
        self.offline = offline
        self.budget = budget
        self.loads = Loads(self._load_of)

    def _files(self, layer: str) -> list[Path]:
        local = self.root / f"{layer}.tif"
        return [local] if local.exists() else list(self.staged.get(layer, ()))

    def _load_of(self, layer: str) -> Load:
        """Its files; or the addresses it is read from, which offline it is not read from."""
        if files := self._files(layer):
            return of_files(files)
        if self.offline or layer not in self.remote:
            return {}
        value = self.remote[layer]
        return {url: stamp(url) for url in ([value] if isinstance(value, str) else value)}

    def _source(self, layer: str) -> str:
        return self._sources(layer)[0]

    def _sources(self, layer: str) -> list[str]:
        """A local file if there is one, else a staged one, else remote COGs.

        Offline forbids the last.

        A GDAL `/vsicurl/` read does not pass through `core.data.cache`: it does not spend
        the API budget, it is not recorded in a cassette, and `LONGRUN_OFFLINE` cannot see
        it. ADR 0007 accepts that as a deliberate exception for content-addressed rasters
        and closes the two holes it leaves - offline refuses a remote read outright, and a
        remote read that does happen is metered.
        """
        self.loads.reading(layer)
        if files := self._files(layer):
            return [str(path) for path in files]
        if layer in self.remote:
            if self.offline:
                raise LayerNotFound(
                    f"remote raster {layer!r} refused in offline mode: a /vsicurl/ read "
                    "is kept nowhere"
                )
            value = self.remote[layer]
            urls = [value] if isinstance(value, str) else list(value)
            if self.budget is not None:
                self.budget.spend_raster_window(len(urls))
            return [f"/vsicurl/{url}" for url in urls]
        raise LayerNotFound(f"no raster {layer!r} under {self.root} or in remote map")

    def has_layer(self, layer: str) -> bool:
        """Whether the raster exists at all (scope 3.6).

        Distinct from `read_window` returning None, which today means any of "no such
        raster", "the read failed" and "no coverage at this bbox". Only the first is a
        statement about the *store*, and only this method makes it.
        """
        if self._files(layer) or layer in self.remote:
            return True
        self.loads.reading(layer)
        return False

    def read_window(self, layer: str, bbox: BBox) -> tuple[Any, Any] | None:
        """An (array, affine transform) window, or None where there is no coverage."""
        window = self.read_window_meta(layer, bbox)
        return None if window is None else (window.array, window.transform)

    def read_window_meta(self, layer: str, bbox: BBox) -> RasterWindow | None:
        """The window plus the metadata a reprojection needs.

        The bbox arrives in WGS84 and the raster is in whatever CRS it was published in,
        so the bounds are transformed into the source CRS before the window is cut. That
        transform is not optional and its absence was a silent wrong answer: feeding
        degrees to a projected raster's transform produces a window a few pixels wide, and
        because the read is `boundless=True` it comes back as a full-size array of nodata
        rather than as an error. 3DEP at 1 m is projected and the Meta/WRI canopy is Web
        Mercator, so every source this store exists to read except the 10 m DEM would have
        been quietly empty.
        """
        from rasterio.errors import RasterioIOError

        try:
            sources = self._sources(layer)
        except LayerNotFound:
            return None
        windows: list[RasterWindow] = []
        for source in sources:
            try:
                windows.append(_window(source, bbox, clip=len(sources) > 1))
            except (RasterioIOError, _OutsideRaster):
                continue
        return _mosaic(windows)

    def fingerprint(self, layer: str) -> list[list[Any]] | None:
        """What a layer is read from - path, size, time - or None where it is not a file here.

        For whatever is worked out from a raster and kept: the file is replaced when a region
        is staged again, and a name alone would not say so.
        """
        self.loads.reading(layer)
        try:
            stats = [(path, path.stat()) for path in self._files(layer)]
        except OSError:
            return None
        return [[str(p.resolve()), s.st_size, s.st_mtime_ns] for p, s in stats] or None

    def resolution_m(self, layer: str) -> float | None:
        """Ground resolution in **metres**, recorded in the manifest (1 m vs 10 m 3DEP)."""
        import rasterio

        try:
            with rasterio.open(self._source(layer)) as src:
                return _resolution_m(src)
        except Exception:
            return None


class _OutsideRaster(Exception):
    """One of several files, and the box misses it."""


def _window(source: str, bbox: BBox, *, clip: bool) -> RasterWindow:
    """One file's window. `clip` refuses a box the file does not meet at all."""
    import rasterio
    from rasterio.warp import transform_bounds
    from rasterio.windows import from_bounds

    with rasterio.open(source) as src:
        bounds = (bbox.min_lon, bbox.min_lat, bbox.max_lon, bbox.max_lat)
        if src.crs is not None and src.crs.to_string() != WGS84:
            bounds = transform_bounds(WGS84, src.crs, *bounds)
        held = src.bounds
        if clip and not (
            bounds[0] < held.right
            and bounds[2] > held.left
            and bounds[1] < held.top
            and bounds[3] > held.bottom
        ):
            raise _OutsideRaster(source)
        # Snapped to whole source pixels before reading. `src.read` rounds a
        # fractional window anyway, but `window_transform` does not - it returns the
        # fractional origin, so the transform then claims the returned pixels sit up
        # to half a cell from where they are. Everything downstream inverts that
        # transform to find a coordinate's cell, so the lie propagates into every
        # elevation sample. Snapping makes the transform describe the array.
        window = from_bounds(*bounds, transform=src.transform)
        window = window.round_offsets(op="floor").round_lengths(op="ceil")
        # Asked past an edge, rasterio reads through a virtual raster, which gives the same
        # values several times slower. Nearly every window is inside the file (ADR 0125).
        inside = (
            window.col_off >= 0
            and window.row_off >= 0
            and window.col_off + window.width <= src.width
            and window.row_off + window.height <= src.height
        )
        array = (
            src.read(1, window=window)
            if inside
            else src.read(1, window=window, boundless=True, fill_value=src.nodata)
        )
        return RasterWindow(
            array=array,
            transform=src.window_transform(window),
            crs=src.crs,
            nodata=None if src.nodata is None else float(src.nodata),
            res_m=_resolution_m(src),
        )


def _mosaic(windows: list[RasterWindow]) -> RasterWindow | None:
    """Several files' answers for one box as one window.

    The file that covers most of the box is the grid, and the others fill what it lacks:
    neighbouring 3DEP tiles share a grid and lidar zones do not, so both go through a warp.
    """
    import numpy as np

    if len(windows) < 2:
        return windows[0] if windows else None

    def flown(window: RasterWindow) -> Any:
        array = np.asarray(window.array, dtype=np.float32)
        known = np.isfinite(array)
        return known if window.nodata is None else known & (array != np.float32(window.nodata))

    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    ordered = sorted(windows, key=lambda w: float(flown(w).mean()), reverse=True)
    base = ordered[0]
    merged = np.where(flown(base), np.asarray(base.array, dtype=np.float32), np.float32(np.nan))
    for other in ordered[1:]:
        if np.isfinite(merged).all():
            break
        # `dst_nodata` NaN, so what the other file lacks too stays unknown.
        warped = np.full(merged.shape, np.nan, dtype=np.float32)
        reproject(
            source=np.where(
                flown(other), np.asarray(other.array, dtype=np.float32), np.float32(np.nan)
            ),
            destination=warped,
            src_transform=other.transform,
            src_crs=other.crs,
            src_nodata=float("nan"),
            dst_transform=base.transform,
            dst_crs=base.crs,
            dst_nodata=float("nan"),
            resampling=Resampling.nearest,
        )
        merged = np.where(np.isfinite(merged), merged, warped)
    return RasterWindow(
        array=merged,
        transform=base.transform,
        crs=base.crs,
        nodata=float("nan"),
        res_m=base.res_m,
    )


def _resolution_m(src: Any) -> float | None:
    """Pixel size in metres, whatever the raster's CRS.

    `transform.a` is degrees for a geographic raster and metres for a projected one, and
    returning the raw number would mean a 10 m DEM reporting `0.0000926`. Converted at the
    window's own latitude rather than at the equator, because the manifest pin is compared
    against a 1 m LiDAR figure and a 15% error would make the two look like different
    products.
    """
    size = abs(float(src.transform.a))
    if src.crs is None or src.crs.is_projected:
        return size
    centre_lat = (src.bounds.bottom + src.bounds.top) / 2.0
    return size * 111320.0 * math.cos(math.radians(centre_lat))
