"""Open water, as areas, into PostGIS (ADR 0157).

Lakes, ponds and rivers are areas in OSM. The sea is not: it is whatever lies to the right of the
ways tagged `natural=coastline`, which follow the high water line round the land and round every
island. So the sea is put together here, out of the coastline and the edge of the extract.

**Ground over the water is taken out of it**: piers, breakwaters and bridges, and the beaches, flats
and marshes a tide leaves. What is left is where nobody can have run.

**Cut into pieces.** One region's sea is a single area of some 100,000 corners, and a plan asks for
a few hundred metres of it.

**A table and a schema of its own**, as the tidal areas have (ADR 0156): a region loaded before
there was one is known to lack it, and is not taken for one with no water.

Like `osm.py`, nothing in `core/` imports this: it needs the `ingest` extra.
"""

from __future__ import annotations

import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import shapely

from longrun.core.data.ddl import record_vintage
from longrun.core.data.osm import extract_box, extract_vintage

if TYPE_CHECKING:  # pragma: no cover
    from pathlib import Path

WGS84 = 4326

DEFAULT_SCHEMA = "osm_water"
TABLE = "water_areas"

#: `sea` is the sea and its bays, by the coastline. `inland` is water drawn as an area.
WaterKind = Literal["sea", "inland"]

_YES = frozenset({"yes", "true", "1"})

#: How water is drawn as an area.
_WET = (
    ("natural", "water"),
    ("waterway", "riverbank"),
    ("waterway", "dock"),
    ("landuse", "reservoir"),
)

#: Ground that is out of the water for some of the day or is waded, and what is built over water or
#: out into it.
_DRY = (
    *(("natural", kind) for kind in ("beach", "sand", "shoal", "mud", "wetland", "shingle")),
    *(("natural", kind) for kind in ("bare_rock", "rock", "scree", "isthmus")),
    *(("man_made", kind) for kind in ("pier", "breakwater", "groyne", "quay", "bridge", "dyke")),
)

#: A piece with more corners than this is cut in two.
_CORNERS = 256

#: To either side of a piece of coastline, in degrees: about a decimetre.
_ASIDE = 1e-6

#: The share of the coastline round a face that has to agree that it is sea, or that it is not.
_AGREED = 0.95


def water_or_ground(tags: dict[str, Any]) -> Literal["water", "ground"] | None:
    """What an area is to a line over it: open water, ground to stand on, or nothing known.

    A basin that is dry for part of the year is not open water, nor is a tank with a roof.
    """
    said = {key: str(value).strip().lower() for key, value in tags.items()}
    if any(said.get(key) == kind for key, kind in _DRY):
        return "ground"
    wet = any(said.get(key) == kind for key, kind in _WET)
    if not wet or _YES & {said.get(key) for key in ("intermittent", "seasonal", "covered")}:
        return None
    return None if said.get("location") in {"underground", "indoor"} else "water"


@dataclass(frozen=True)
class WaterArea:
    #: The way's id, or a relation's as its negative. Of the sea, which has none, a number.
    area_id: int
    #: Which piece of it this is.
    part: int
    kind: WaterKind
    shape: Any


@dataclass
class WaterReport:
    vintage: str
    counts: dict[str, int] = field(default_factory=dict)
    #: Faces between coastlines that do not agree on which side the sea is.
    unclear: int = 0
    #: Water with no outline here: a member is outside the extract, or its ways do not close.
    broken: int = 0
    elapsed_s: float = 0.0

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    def line(self) -> str:
        """What a load says of itself."""
        parts = [f"{n:,} {kind}" for kind, n in sorted(self.counts.items())]
        return (
            f"{self.total:,} piece(s) of open water ({', '.join(parts) or 'none'}); left out: "
            f"{self.unclear:,} the coastline is unclear about, {self.broken:,} not whole in the "
            "extract"
        )


def read_water_areas(path: Path) -> tuple[list[WaterArea], WaterReport]:
    """The open water of an extract, without the ground that is over it."""
    import osmium
    from osmium.geom import WKBFactory

    started = time.perf_counter()
    factory = WKBFactory()
    tags = osmium.filter.TagFilter(("natural", "coastline"), *_WET, *_DRY)
    wanted = osmium.osm.WAY | osmium.osm.RELATION | osmium.osm.AREA
    processor = (
        osmium.FileProcessor(str(path))
        .with_areas(tags)
        .with_filter(osmium.filter.EntityFilter(wanted))
        .with_filter(tags)
    )
    coast: list[str] = []
    water: dict[int, str] = {}
    ground: list[str] = []
    drawn: set[int] = set()
    for obj in processor:
        if isinstance(obj, osmium.osm.Way):
            if obj.tags.get("natural") == "coastline":
                try:
                    coast.append(factory.create_linestring(obj))
                except (osmium.InvalidLocationError, RuntimeError):
                    continue  # its nodes are outside the extract
        elif isinstance(obj, osmium.osm.Relation):
            if obj.tags.get("type") == "multipolygon" and (
                water_or_ground(dict(obj.tags)) == "water"
            ):
                drawn.add(-obj.id)
        elif isinstance(obj, osmium.osm.Area):
            what = water_or_ground(dict(obj.tags))
            if what is None:
                continue
            area_id = obj.orig_id() if obj.from_way() else -obj.orig_id()
            try:
                outline = factory.create_multipolygon(obj)
            except RuntimeError:  # its ways do not close
                if what == "water":
                    drawn.add(area_id)
                continue
            if what == "water":
                water[area_id] = outline
            else:
                ground.append(outline)

    lines = _shapes(coast)
    seas, unclear = sea(lines, extract_box(path)) if len(lines) else ([], 0)
    report = WaterReport(extract_vintage(path), unclear=unclear, broken=len(drawn - set(water)))
    whole: list[tuple[int, WaterKind, Any]] = [(n, "sea", shape) for n, shape in enumerate(seas, 1)]
    whole += [(n, "inland", shape) for n, shape in zip(water, _shapes(water.values()), strict=True)]
    dry = shapely.STRtree(_shapes(ground))
    found = [
        WaterArea(area_id, part, kind, shape)
        for area_id, kind, area in whole
        for part, shape in enumerate(_less(pieces(area), dry))
    ]
    for each in found:
        report.counts[each.kind] = report.counts.get(each.kind, 0) + 1
    report.elapsed_s = time.perf_counter() - started
    return found, report


def sea(coast: Any, edge: tuple[float, float, float, float] | None = None) -> tuple[list[Any], int]:
    """The areas to the right of the coastline inside `edge`, and how many it is unclear about.

    The coastline and the edge cut the extract into faces. Each is land or sea by the side of the
    coast it is on. A coastline with a piece missing leaves the two joined, and its two sides
    disagree: that face is left out, rather than a town taken for the sea.
    """
    box = shapely.box(*(shapely.total_bounds(coast) if edge is None else edge))
    inside = shapely.intersection(coast, box)
    faces = shapely.get_parts(
        shapely.polygonize([shapely.union_all([*inside, shapely.boundary(box)])])
    )
    if not len(faces):
        return [], 0
    # The pieces between corners, each with a point to its right and one to its left.
    corners, of = shapely.get_coordinates(inside, return_index=True)
    follows = of[1:] == of[:-1]
    start, step = corners[:-1][follows], np.diff(corners, axis=0)[follows]
    length = np.hypot(step[:, 0], step[:, 1])
    start, step, length = start[length > 0], step[length > 0], length[length > 0]
    middle = start + step / 2
    right = np.column_stack([step[:, 1], -step[:, 0]]) / length[:, None] * _ASIDE
    votes = []
    for side in (middle + right, middle - right):
        face, point = shapely.STRtree(shapely.points(side)).query(faces, predicate="contains")
        votes.append(np.bincount(face, length[point], len(faces)).astype(float))
    wet, every = votes[0], votes[0] + votes[1]
    share = np.divide(wet, every, out=np.zeros_like(wet), where=every > 0)
    unclear = (share > 1 - _AGREED) & (share < _AGREED)
    return list(faces[share >= _AGREED]), int(unclear.sum())


def pieces(area: Any) -> Iterator[Any]:
    """The polygons of an area, each cut in two until none has many corners."""
    for shape in shapely.get_parts(area):
        if shapely.get_type_id(shape) != shapely.GeometryType.POLYGON:
            continue  # a cut along an edge leaves a line
        if shapely.get_num_coordinates(shape) <= _CORNERS:
            yield shape
            continue
        west, south, east, north = shapely.bounds(shape)
        if east - west > north - south:
            half = (west + east) / 2
            boxes = (west, south, half, north), (half, south, east, north)
        else:
            half = (south + north) / 2
            boxes = (west, south, east, half), (west, half, east, north)
        for each in boxes:
            yield from pieces(shapely.intersection(shape, shapely.box(*each)))


def _less(shapes: Iterator[Any], ground: Any) -> Iterator[Any]:
    """Each of `shapes` without the ground over it, and nothing where that is all of it."""
    for shape in shapes:
        over = ground.geometries[ground.query(shape, predicate="intersects")]
        left = shapely.difference(shape, shapely.union_all(over)) if len(over) else shape
        parts = shapely.get_parts(left)
        parts = parts[shapely.get_type_id(parts) == shapely.GeometryType.POLYGON]
        if len(parts):
            yield shapely.multipolygons(parts)


def _shapes(wkb_hex: Any) -> Any:
    read = shapely.from_wkb(np.array([bytes.fromhex(each) for each in wkb_hex], dtype=object))
    return shapely.make_valid(read)


def create_statements(schema: str = DEFAULT_SCHEMA) -> list[str]:
    """DDL for the table, idempotent, in the shape `PostGISLayerStore` reads."""
    return [
        f"CREATE SCHEMA IF NOT EXISTS {schema}",
        f"CREATE TABLE IF NOT EXISTS {schema}.{TABLE} (region text NOT NULL, kind text NOT NULL, "
        f"area_id bigint NOT NULL, part integer NOT NULL, "
        f"geom geometry(MultiPolygon, {WGS84}) NOT NULL, "
        "PRIMARY KEY (region, kind, area_id, part))",
        f"CREATE INDEX IF NOT EXISTS {TABLE}_geom_idx ON {schema}.{TABLE} USING GIST (geom)",
    ]


def load_water_areas(
    path: Path,
    connection: Any,
    region: str,
    schema: str = DEFAULT_SCHEMA,
    source_url: str | None = None,
) -> WaterReport:
    """Put an extract's water in place of what this region had. No other table is touched."""
    areas, report = read_water_areas(path)
    with connection.cursor() as cursor:
        for statement in create_statements(schema):
            cursor.execute(statement)
        cursor.execute(f"DELETE FROM {schema}.{TABLE} WHERE region = %s", (region,))
        cursor.executemany(
            f"INSERT INTO {schema}.{TABLE} (region, kind, area_id, part, geom) "
            "VALUES (%s, %s, %s, %s, ST_GeomFromEWKB(%s))",
            [(region, a.kind, a.area_id, a.part, wkb) for a, wkb in _with_wkb(areas)],
        )
        record_vintage(cursor, schema, "openstreetmap", region, report.vintage, source_url)
    connection.commit()
    return report


def _with_wkb(areas: Sequence[WaterArea]) -> Iterator[tuple[WaterArea, bytes]]:
    shapes = shapely.set_srid(np.array([a.shape for a in areas], dtype=object), WGS84)
    yield from zip(areas, shapely.to_wkb(shapes, include_srid=True), strict=True)


__all__ = [
    "DEFAULT_SCHEMA",
    "TABLE",
    "WaterArea",
    "WaterKind",
    "WaterReport",
    "create_statements",
    "load_water_areas",
    "pieces",
    "read_water_areas",
    "sea",
    "water_or_ground",
]
