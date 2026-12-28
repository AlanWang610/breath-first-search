"""The FCC's own LTE coverage map, which needs no account and no download (scope 7.7).

The FCC's Broadband Data Collection is a file per state behind a page that answers only
browsers (ADR 0076). What the FCC does serve to anyone is *LTE Coverage as of May 15, 2021*:
the voice coverage AT&T, T-Mobile, UScellular and Verizon filed, drawn as map tiles in its
own ArcGIS Online organisation (`fcc.maps.arcgis.com`). A tile's pixel is opaque where the
carrier filed coverage and transparent where it did not, so the picture is the data.

At zoom 10 a pixel is about 120 m on the ground at these latitudes, against a gap that has to
be 3 km to matter, and a day's running is one or two tiles per carrier. An edge drawn that
coarsely is only good to a pixel, so a point one pixel outside coverage counts as inside. What
is cached is the answer, one bit a pixel, not the picture.

**It is drawn over land only.** A street on a waterfront is saved by that pixel; a long bridge
is not, and reads as a gap its carriers may well cover.

It is old. Networks have grown since, so a gap here may have closed, and `VINTAGE` goes on
every answer. A loaded BDC file is newer and is preferred.
"""

from __future__ import annotations

import base64
import math
import warnings
import zlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np

from longrun.core.data.cache import STATIC_DAY, fetch
from longrun.core.data.forecast import DEFAULT_USER_AGENT, ask, describe_failure
from longrun.core.data.outage import within
from longrun.core.data.tiles import MAX_LATITUDE

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route

TILE_ROOT = "https://tiles.arcgis.com/tiles/YnOQrIGdN9JGtBh4/arcgis/rest/services"
#: Carrier -> the FCC's service. The trailing underscore is theirs.
SERVICES: dict[str, str] = {
    "AT&T": "ATT_Mobility_LTE_Voice",
    "T-Mobile": "TMobile_LTE_Voice_",
    "UScellular": "UScellular_LTE_Voice",
    "Verizon": "Verizon_Wireless_LTE_Voice",
}
VINTAGE = "fcc-lte-voice-2021-05-15"
ZOOM = 10
TILE_PX = 256
#: Coverage is solid and its edges are antialiased, so half-opaque is the edge itself.
OPAQUE = 128
HTTP_TIMEOUT_S = 20.0


@dataclass
class LteCoverage:
    """Per carrier, whether each route point is inside what it filed. None: not established."""

    covered: dict[str, list[bool | None]] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)

    @property
    def answered(self) -> bool:
        return any(value is not None for marks in self.covered.values() for value in marks)


def pixel_of(lat: float, lon: float, zoom: int = ZOOM) -> tuple[int, int, int, int]:
    """`(tile x, tile y, column, row)` in Web Mercator."""
    n = TILE_PX * 2**zoom
    clamped = math.radians(max(-MAX_LATITUDE, min(MAX_LATITUDE, lat)))
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(clamped)) / math.pi) / 2.0 * n)
    x, y = min(max(x, 0), n - 1), min(max(y, 0), n - 1)
    return x // TILE_PX, y // TILE_PX, x % TILE_PX, y % TILE_PX


def opacity(png: bytes) -> np.ndarray:
    """A tile's alpha, 0-255. The service sends RGBA, or one palette band when a tile is flat."""
    from rasterio.errors import NotGeoreferencedWarning
    from rasterio.io import MemoryFile

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NotGeoreferencedWarning)
        with MemoryFile(png) as file, file.open() as image:
            if image.count == 4:
                return np.asarray(image.read(4))
            if image.count != 1:
                raise ValueError(f"unexpected {image.count}-band coverage tile")
            alpha = np.full(256, 255, dtype=np.uint8)
            for index, colour in image.colormap(1).items():
                alpha[index] = colour[3]
            return np.asarray(alpha[image.read(1)])


def pack(png: bytes) -> str:
    """A tile as cached: one bit a pixel, covered or not."""
    bits = np.packbits(opacity(png) >= OPAQUE)
    return base64.b64encode(zlib.compress(bits.tobytes(), 9)).decode("ascii")


def unpack(mask: str) -> np.ndarray:
    """The cached bits as booleans, grown by the one pixel an edge is uncertain by."""
    bits = np.frombuffer(zlib.decompress(base64.b64decode(mask)), dtype=np.uint8)
    covered = np.unpackbits(bits).reshape(TILE_PX, TILE_PX).astype(bool)
    padded = np.pad(covered, 1)
    grown = np.zeros_like(covered)
    for down in range(3):
        for across in range(3):
            grown |= padded[down : down + TILE_PX, across : across + TILE_PX]
    return grown


def _fetch_tile(service: str, x: int, y: int, ctx: ScorerContext) -> dict[str, Any]:
    import httpx

    def get() -> httpx.Response:
        response = httpx.get(
            f"{TILE_ROOT}/{service}/MapServer/tile/{ZOOM}/{y}/{x}",
            headers={"User-Agent": DEFAULT_USER_AGENT},
            timeout=within(HTTP_TIMEOUT_S),
        )
        return response if response.status_code == 404 else response.raise_for_status()

    response = ask(ctx, TILE_ROOT, get)
    if response.status_code == 404:
        # The service draws no tile where a carrier has nothing for a long way round.
        return {"status": 404}
    if not response.content.startswith(b"\x89PNG"):
        raise ValueError(f"expected a PNG from {service}")
    return {"status": 200, "mask": pack(response.content)}


def route_lte(route: Route, ctx: ScorerContext) -> LteCoverage:
    """What each carrier filed at each point of the route, through the cache."""
    pixels = [pixel_of(p.lat, p.lon) for p in route.points]
    out = LteCoverage()
    drawn = 0
    for carrier, service in SERVICES.items():
        tiles: dict[tuple[int, int], np.ndarray | bool | None] = {}
        for x, y in sorted({(x, y) for x, y, _, _ in pixels}):
            args = {"service": service, "z": ZOOM, "x": x, "y": y}

            def tile_at(x: int = x, y: int = y, service: str = service) -> dict[str, Any]:
                return _fetch_tile(service, x, y, ctx)

            try:
                payload = fetch(ctx.cache, "fcc_lte.tile", args, STATIC_DAY, tile_at)
                if payload["status"] == 404:
                    tiles[x, y] = False
                else:
                    tiles[x, y] = unpack(payload["mask"])
                    drawn += 1
            except Exception as exc:
                tiles[x, y] = None
                out.reasons.append(describe_failure(exc))
        marks: list[bool | None] = []
        for x, y, column, row in pixels:
            tile = tiles[x, y]
            marks.append(bool(tile[row, column]) if isinstance(tile, np.ndarray) else tile)
        out.covered[carrier] = marks
    if not drawn:
        # No tile for anybody is a place off the map, not a place with no signal.
        out.covered = {carrier: [None] * len(pixels) for carrier in SERVICES}
        if not out.reasons:
            out.reasons.append("the FCC's LTE map draws nothing here")
    out.reasons = sorted(set(out.reasons))
    return out


__all__ = [
    "OPAQUE",
    "SERVICES",
    "VINTAGE",
    "ZOOM",
    "LteCoverage",
    "opacity",
    "pack",
    "pixel_of",
    "route_lte",
    "unpack",
]
