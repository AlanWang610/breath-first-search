"""`render(gpx, layers)`: a static map image, for a person to look at (scope 7.9).

M2 struck this from the package on the ground that compositing tiles needs an image library.
It needs one that reads a JPEG, burns in a line and writes a PNG, and rasterio has done all
three since M0 (ADR 0082). So there is no new dependency: tiles are decoded by GDAL, lines are
shapely buffers rasterized onto the canvas, and the PNG is GDAL's.

**A picture travels without its page**, so everything a reader is owed is in the pixels: the
credit scope 14 asks for, a scale bar, and the name of the segment.

**The background is optional and says when it is missing.** A tile that will not come, or a
budget that ran out, leaves plain ground under the same lines and a note naming why. The
lines are the plan's own and never depend on anybody's server.
"""

from __future__ import annotations

import math
import unicodedata
import warnings
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np

from longrun.core.data.tiles import (
    USGS_NAIP,
    TileProvider,
    fetch_tile,
    pixel_of,
    provider_from_env,
)
from longrun.core.export.attribution import credits
from longrun.core.export.sheet_html import (
    OPTION_COLOUR,
    PLACE_COLOUR,
    TIER_COLOUR,
    WORST_N,
    passed_over,
    worst_by_segment,
    worst_last,
)
from longrun.core.export.worst import worst_stretches

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.base import Cache
    from longrun.core.models.context import Budget
    from longrun.core.models.geometry import Route
    from longrun.core.models.plan import Plan

#: What can be drawn under and over the route. `basemap` is the configured provider (ADR
#: 0023); `imagery` is NAIP at half a metre, which is slower and shows a sidewalk.
LAYERS: tuple[str, ...] = ("basemap", "imagery", "alternatives", "flags", "places")
DEFAULT_LAYERS: tuple[str, ...] = ("basemap", "alternatives", "flags", "places")

WIDTH, HEIGHT = 768, 512
#: Most tiles one image can touch: four across and three down, and one more each way when
#: the frame straddles a boundary. A picture is not a plan, so this is not the plan's ten.
TILES_PER_IMAGE = 20
#: Closer than this and a segment is drawn without the junctions that explain it.
MAX_ZOOM = 18
_MARGIN_PX = 60
#: From this zoom, about 7 m to a pixel, places are drawn over the line and at full size.
NEAR_ZOOM = 14
#: How far a rail stands off the line, in canvas pixels: clear of a flag's own colour.
RAIL_GAP = 18

_GROUND = (246, 247, 249)
_INK = (27, 29, 32)
_LINE = "#3a4552"


@dataclass(frozen=True)
class Stroke:
    """One line on the map."""

    points: Sequence[tuple[float, float]]
    colour: str
    width_px: float = 4.0
    dashed: bool = False
    #: Drawn as two rails either side of the line, so the ground under it stays visible.
    rails: bool = False


@dataclass(frozen=True)
class Dot:
    lat: float
    lon: float
    colour: str
    radius_px: float = 5.0
    hollow: bool = False
    #: A place beside the line and not an end of it: on a map of a long run there are hundreds,
    #: so below `NEAR_ZOOM` they are drawn small and under the line.
    place: bool = False


@dataclass(frozen=True)
class Rendered:
    """A PNG, and what its reader has to be told that the pixels cannot say."""

    png: bytes
    width: int
    height: int
    credit: str
    notes: tuple[str, ...] = field(default=())


def render_route(
    route: Route,
    *,
    cache: Cache,
    budget: Budget,
    layers: Sequence[str] = DEFAULT_LAYERS,
    plan: Plan | None = None,
    span: tuple[float, float] | None = None,
    label: str | None = None,
) -> Rendered:
    """The whole route, or the stretch `span` names in metres, with the chosen layers.

    Raises `ValueError` for a layer that is not one of `LAYERS`, naming them: a misspelled
    layer that was dropped would be a map silently missing what somebody asked to see.
    """
    unknown = [layer for layer in layers if layer not in LAYERS]
    if unknown:
        raise ValueError(f"unknown layer(s) {', '.join(unknown)}; choose from {', '.join(LAYERS)}")
    line = [(p.lat, p.lon) for p in route.points]
    if len(line) < 2:
        raise ValueError("a route needs two points to be drawn")

    strokes: list[Stroke] = []
    dots: list[Dot] = []
    if plan is not None and "alternatives" in layers:
        strokes += [
            Stroke([(lat, lon) for lon, lat in option["points"]], OPTION_COLOUR, 4.0, dashed=True)
            for option in passed_over(plan)
        ]
    strokes.append(Stroke(line, _LINE, 5.0))
    if plan is not None and "flags" in layers:
        worst = worst_by_segment(plan)
        strokes += [
            Stroke(line[s.start_idx : s.end_idx + 1], TIER_COLOUR[worst[s.id].tier], 6.0)
            for s in worst_last(plan, worst)
            if s.end_idx > s.start_idx
        ]
    if plan is not None and "places" in layers:
        dots += [
            Dot(w.position.lat, w.position.lon, PLACE_COLOUR.get(w.kind, OPTION_COLOUR), place=True)
            for w in plan.waypoints
        ]
    dots += [Dot(*line[0], _LINE, 8.0), Dot(*line[-1], _LINE, 8.0, hollow=True)]

    framed = [*line, *(p for s in strokes if s.dashed for p in s.points)]
    if span is not None:
        framed = [
            (p.lat, p.lon) for p in route.points if span[0] - 1 <= p.cum_dist_m <= span[1] + 1
        ]
        if not framed:
            raise ValueError(f"nothing between {span[0]:.0f} m and {span[1]:.0f} m on this route")

        # Which stretch was asked for, without covering what is on the ground there.
        strokes.append(Stroke(framed, _LINE, 1.5, rails=True))

    provider, notes = _provider(layers)
    owed = credits(plan) if plan is not None else ""
    return draw(
        strokes,
        dots,
        framed,
        provider=provider,
        cache=cache,
        budget=budget,
        credit=owed,
        label=label,
        notes=notes,
    )


def sheet_segments(plan: Plan) -> list[str]:
    """The segments the plan sheet lists in full, in route order: the five worst of each scorer."""
    listed = {
        each.worst.segment_id
        for result in plan.results
        for each in worst_stretches(result, plan.segments, WORST_N)
    }
    return [s.id for s in plan.segments if s.id in listed]


def _provider(layers: Sequence[str]) -> tuple[TileProvider | None, list[str]]:
    if "imagery" in layers:
        return USGS_NAIP, []
    if "basemap" not in layers:
        return None, []
    provider = provider_from_env()
    if provider is None:
        return None, ["no background: tiles are switched off (LONGRUN_TILE_PROVIDER=none)"]
    return provider, []


def draw(
    strokes: Sequence[Stroke],
    dots: Sequence[Dot],
    framed: Sequence[tuple[float, float]],
    *,
    provider: TileProvider | None,
    cache: Cache,
    budget: Budget,
    credit: str = "",
    label: str | None = None,
    notes: Iterable[str] = (),
) -> Rendered:
    """Everything on one canvas, framed on `framed`.

    Drawn at twice the size and averaged down, which is all the anti-aliasing there is.
    """
    zoom = _zoom(framed)
    centre = _centre(framed, zoom)
    origin = (centre[0] - WIDTH / 2, centre[1] - HEIGHT / 2)
    canvas = np.empty((HEIGHT * 2, WIDTH * 2, 3), dtype=np.float32)
    canvas[:] = _GROUND
    said = list(notes)
    drawn = False
    if provider is not None:
        drawn, why = _background(canvas, origin, zoom, provider, cache, budget)
        if why:
            said.append(why)

    def place(lat: float, lon: float) -> tuple[float, float]:
        x, y = pixel_of(lat, lon, zoom)
        return (x - origin[0]) * 2, (y - origin[1]) * 2

    laid = [(stroke, _visible(canvas, [place(*p) for p in stroke.points])) for stroke in strokes]
    under = [dot for dot in dots if dot.place] if zoom < NEAR_ZOOM else []
    for dot in under:
        x, y = place(dot.lat, dot.lon)
        _disc(canvas, x, y, 3.5, _rgb(dot.colour))
    # Every white casing before any colour, or each segment's casing would cut the last one.
    for casing in (True, False):
        for stroke, lines in laid:
            _stroke(canvas, lines, stroke, casing=casing)
    for dot in (dot for dot in dots if not under or not dot.place):
        x, y = place(dot.lat, dot.lon)
        _disc(canvas, x, y, dot.radius_px * 2 + 3, (255, 255, 255))
        _disc(canvas, x, y, dot.radius_px * 2, _rgb(dot.colour))
        if dot.hollow:
            _disc(canvas, x, y, dot.radius_px, (255, 255, 255))

    flat = canvas.reshape(HEIGHT, 2, WIDTH, 2, 3).mean(axis=(1, 3))
    credits_line = "; ".join(
        c for c in (provider.attribution if provider and drawn else "", credit) if c
    )
    floor = HEIGHT - 6
    if credits_line:
        floor = _text(flat, credits_line, right=WIDTH - 6, bottom=floor) - 4
    _scale_bar(flat, framed, zoom, floor)
    if label:
        _text(flat, label, left=6, top=6)
    return Rendered(_png(flat), WIDTH, HEIGHT, credits_line, tuple(said))


def _bounds(points: Sequence[tuple[float, float]], zoom: int) -> tuple[float, float, float, float]:
    at = [pixel_of(lat, lon, zoom) for lat, lon in points]
    xs, ys = [x for x, _ in at], [y for _, y in at]
    return min(xs), min(ys), max(xs), max(ys)


def _zoom(points: Sequence[tuple[float, float]]) -> int:
    for zoom in range(MAX_ZOOM, 0, -1):
        left, top, right, bottom = _bounds(points, zoom)
        if right - left <= WIDTH - 2 * _MARGIN_PX and bottom - top <= HEIGHT - 2 * _MARGIN_PX:
            return zoom
    return 0


def _centre(points: Sequence[tuple[float, float]], zoom: int) -> tuple[float, float]:
    left, top, right, bottom = _bounds(points, zoom)
    return (left + right) / 2, (top + bottom) / 2


def _background(
    canvas: Any,
    origin: tuple[float, float],
    zoom: int,
    provider: TileProvider,
    cache: Cache,
    budget: Budget,
) -> tuple[bool, str | None]:
    """Whether any tile was drawn, and why some were not.

    Past the zoom a provider serves, its last zoom is stretched: a coarse picture of the
    right place, where a refusal would be none.
    """
    served = min(zoom, provider.maxzoom)
    side = 256.0 * 2 ** (zoom - served)
    tiles = 2**served
    first_x, last_x = math.floor(origin[0] / side), math.floor((origin[0] + WIDTH - 1) / side)
    first_y, last_y = math.floor(origin[1] / side), math.floor((origin[1] + HEIGHT - 1) / side)
    # The centre of every canvas pixel, in the world's own pixels at `zoom`.
    xs = origin[0] + (np.arange(WIDTH * 2) + 0.5) / 2
    ys = origin[1] + (np.arange(HEIGHT * 2) + 0.5) / 2
    drawn, failed, why = 0, 0, ""
    for y in range(max(first_y, 0), min(last_y, tiles - 1) + 1):
        for x in range(first_x, last_x + 1):
            lat, lon = _tile_centre(served, x % tiles, y)
            try:
                budget.check_deadline()
                tile = fetch_tile(provider, lat, lon, served, cache=cache, budget=budget)
            except Exception as exc:  # noqa: BLE001 - a background is never worth a failure
                failed += 1
                why = why or f"{type(exc).__name__}: {exc}"
                continue
            if tile.data is None:
                failed += 1
                why = why or str(tile.reason)
                continue
            pixels = pixels_of(tile.data)
            cols = np.flatnonzero((xs >= x * side) & (xs < (x + 1) * side))
            rows = np.flatnonzero((ys >= y * side) & (ys < (y + 1) * side))
            from_x = ((xs[cols] - x * side) / side * pixels.shape[1]).astype(int)
            from_y = ((ys[rows] - y * side) / side * pixels.shape[0]).astype(int)
            canvas[np.ix_(rows, cols)] = pixels[np.ix_(from_y, from_x)]
            drawn += 1
    if not failed:
        return True, None
    missing = "no background" if not drawn else f"{failed} of {drawn + failed} tiles missing"
    return drawn > 0, f"{missing} ({why})"


def _tile_centre(z: int, x: int, y: int) -> tuple[float, float]:
    n = 2**z
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 0.5) / n))))
    return lat, (x + 0.5) / n * 360.0 - 180.0


def pixels_of(data: bytes) -> Any:
    """A JPEG or PNG as `(rows, columns, 3)`, on this module's ground where it is clear."""
    from rasterio.enums import ColorInterp
    from rasterio.io import MemoryFile

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # "not georeferenced", which a tile never is
        with MemoryFile(data) as held, held.open() as image:
            bands = image.read()
            palette = image.colormap(1) if image.colorinterp[0] == ColorInterp.palette else None
    if palette is not None:
        table = np.array([palette.get(i, (0, 0, 0, 255)) for i in range(256)], dtype=np.float32)
        bands = np.moveaxis(table[bands[0]], -1, 0)
    if bands.shape[0] < 3:
        bands = np.concatenate([bands[:1]] * 3 + [bands[1:2]])
    out = np.moveaxis(bands[:3], 0, -1).astype(np.float32)
    if bands.shape[0] == 4:
        alpha = bands[3][..., None].astype(np.float32) / 255
        out = out * alpha + np.array(_GROUND, dtype=np.float32) * (1 - alpha)
    return out


def mark_tile(
    data: bytes, tile: tuple[int, int, int], line: Sequence[tuple[float, float]]
) -> bytes:
    """One tile as a PNG with `line` marked by a rail either side, the ground left visible."""
    zoom, column, row = tile
    ground = pixels_of(data)
    height, width = ground.shape[:2]
    canvas = ground.repeat(2, axis=0).repeat(2, axis=1)
    at = []
    for lat, lon in line:
        x, y = pixel_of(lat, lon, zoom)
        at.append(((x / 256 - column) * width * 2, (y / 256 - row) * height * 2))
    rails = Stroke(line, _LINE, 1.5, rails=True)
    lines = _visible(canvas, at)
    for casing in (True, False):
        _stroke(canvas, lines, rails, casing=casing)
    return _png(canvas.reshape(height, 2, width, 2, 3).mean(axis=(1, 3)))


# --- drawing ----------------------------------------------------------------


def _rgb(colour: str) -> tuple[int, int, int]:
    return int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16)


def _burn(canvas: Any, shapes: list[Any], colour: tuple[int, int, int]) -> None:
    from rasterio.features import rasterize

    shapes = [s for s in shapes if not s.is_empty]
    if not shapes:
        return
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mask = rasterize(shapes, out_shape=canvas.shape[:2], fill=0, default_value=1, dtype="uint8")
    canvas[mask == 1] = colour


def _visible(canvas: Any, at: list[tuple[float, float]]) -> list[Any]:
    """The parts of a line on the canvas. A 100 km route at zoom 18 is mostly not."""
    from shapely.geometry import LineString, box

    if len(at) < 2:
        return []
    seen = LineString(at).intersection(box(-60, -60, canvas.shape[1] + 60, canvas.shape[0] + 60))
    return [g for g in getattr(seen, "geoms", [seen]) if g.geom_type == "LineString"]


def _stroke(canvas: Any, lines: list[Any], stroke: Stroke, *, casing: bool) -> None:
    from shapely.ops import substring

    from longrun.core.geo.around import around

    width = stroke.width_px  # Half of it, at twice the size.
    if stroke.dashed:
        lines = [
            substring(line, start, start + 18)
            for line in lines
            for start in np.arange(0, line.length, 30)
        ]
    if stroke.rails:
        inner, outer = (RAIL_GAP, RAIL_GAP + 2 * width)
        if casing:
            inner, outer = inner - 2, outer + 2
        shapes = [around(line, outer).difference(around(line, inner)) for line in lines]
    else:
        shapes = [around(line, width + 3 if casing else width) for line in lines]
    _burn(canvas, shapes, (255, 255, 255) if casing else _rgb(stroke.colour))


def _disc(canvas: Any, x: float, y: float, radius: float, colour: tuple[int, int, int]) -> None:
    from shapely.geometry import Point

    inside = -radius <= x <= canvas.shape[1] + radius and -radius <= y <= canvas.shape[0] + radius
    if inside:
        _burn(canvas, [Point(x, y).buffer(radius)], colour)


def _scale_bar(flat: Any, framed: Sequence[tuple[float, float]], zoom: int, floor: int) -> None:
    lat = framed[len(framed) // 2][0]
    metres_per_px = 40075016.686 * math.cos(math.radians(lat)) / (256 * 2**zoom)
    metres = max(
        (m for e in range(1, 6) for m in (10**e, 2 * 10**e, 5 * 10**e) if m / metres_per_px <= 150),
        default=10,
    )
    length = max(round(metres / metres_per_px), 1)
    flat[floor - 8 : floor, 6 : 10 + length] = 255
    flat[floor - 6 : floor - 2, 8 : 8 + length] = _INK
    name = f"{metres} M" if metres < 1000 else f"{metres // 1000} KM"
    _text(flat, name, left=6, bottom=floor - 8)


#: Capitals and figures, five rows of three. Enough for a credit and a segment id, and the
#: alternative is a font file and a library to read it.
_GLYPHS: dict[str, str] = {
    "A": "010101111101101", "B": "110101110101110", "C": "011100100100011",
    "D": "110101101101110", "E": "111100110100111", "F": "111100110100100",
    "G": "011100101101011", "H": "101101111101101", "I": "111010010010111",
    "J": "001001001101010", "K": "101101110101101", "L": "100100100100111",
    "M": "101111111101101", "N": "110101101101101", "O": "010101101101010",
    "P": "110101110100100", "Q": "010101101110011", "R": "110101110101101",
    "S": "011100010001110", "T": "111010010010010", "U": "101101101101111",
    "V": "101101101101010", "W": "101101111111101", "X": "101101010101101",
    "Y": "101101010010010", "Z": "111001010100111", "0": "111101101101111",
    "1": "010110010010111", "2": "110001010100111", "3": "110001010001110",
    "4": "101101111001001", "5": "111100110001110", "6": "011100111101111",
    "7": "111001010010010", "8": "111101111101111", "9": "111101111001110",
    ".": "000000000000010", ",": "000000000010100", ":": "000010000010000",
    ";": "000010000010100", "-": "000000111000000", "/": "001001010100100",
    "(": "010100100100010", ")": "010001001001010", "+": "000010111010000",
    "'": "010010000000000", "&": "010101010101011", "_": "000000000000111",
}  # fmt: skip


def _text(
    flat: Any,
    text: str,
    *,
    left: int | None = None,
    right: int | None = None,
    top: int | None = None,
    bottom: int | None = None,
) -> int:
    """Ink on a white plate, each dot of the glyph two pixels square. Returns the plate's top."""
    plain = unicodedata.normalize("NFKD", text.replace("©", "(C)")).upper()
    # A credit is never shortened, so a
    # long one is set on as many lines as it needs.
    per_line = (WIDTH - 24) // 8
    lines, row = [], ""
    for word in plain.split():
        if row and len(row) + 1 + len(word) > per_line:
            lines.append(row)
            row = ""
        row = f"{row} {word}".strip()[:per_line]
    lines.append(row)
    height, width = len(lines) * 14 + 4, max(len(each) for each in lines) * 8 + 6
    x0 = left if left is not None else (right or WIDTH) - width
    y0 = top if top is not None else (bottom or HEIGHT) - height
    flat[y0 : y0 + height, x0 : x0 + width] = 255
    for number, each in enumerate(lines):
        for index, letter in enumerate(each):
            bits = _GLYPHS.get(letter)
            if bits is None:
                continue
            for bit in (i for i, on in enumerate(bits) if on == "1"):
                y = y0 + 4 + number * 14 + (bit // 3) * 2
                x = x0 + 4 + index * 8 + (bit % 3) * 2
                flat[y : y + 2, x : x + 2] = _INK
    return y0


def _png(flat: Any) -> bytes:
    from rasterio.io import MemoryFile

    bands = np.moveaxis(np.clip(np.rint(flat), 0, 255).astype(np.uint8), -1, 0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with MemoryFile() as held:
            with held.open(
                driver="PNG", height=bands.shape[1], width=bands.shape[2], count=3, dtype="uint8"
            ) as image:
                image.write(bands)
            return bytes(held.read())


__all__ = [
    "DEFAULT_LAYERS",
    "HEIGHT",
    "LAYERS",
    "TILES_PER_IMAGE",
    "WIDTH",
    "Dot",
    "Rendered",
    "Stroke",
    "draw",
    "mark_tile",
    "pixels_of",
    "render_route",
    "sheet_segments",
]
