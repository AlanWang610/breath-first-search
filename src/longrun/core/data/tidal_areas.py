"""Beaches by the sea and tidal flats, as ground, into PostGIS (scope 7.6, ADR 0156).

A beach is an area on the map and hardly ever a way: of 2.7 million ways loaded for six regions,
none was tagged as one. So `access_hours` is given the areas themselves, and asks whether the line
is in one.

**Only what the tide comes to.** A lake has beaches too, and so has a river. A beach is kept where
OSM's coastline is beside it, which is the mean high water line of the sea and of its bays. Ground
the map says the tide covers is kept wherever it is. A salt marsh is not: it is flooded by some
tides of the year, and nobody runs through one.

**A table and a schema of its own**, as the levels of traffic stress have (ADR 0025). A vintage is
recorded by schema, so a region can be given its beaches with its streets left as they are, and one
that has none loaded is not taken for one that has no beach (scope 3.6).

Like `osm.py`, nothing in `core/` imports this but for the tags: it needs the `ingest` extra.
"""

from __future__ import annotations

import math
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from longrun.core.data.ddl import record_vintage
from longrun.core.data.osm import extract_vintage

if TYPE_CHECKING:  # pragma: no cover
    from pathlib import Path

WGS84 = 4326

DEFAULT_SCHEMA = "osm_tidal"
TABLE = "tidal_areas"

#: `tidal` is ground the map says the sea covers. `beach` is ground beside the sea.
GroundKind = Literal["tidal", "beach"]

#: Spellings of `tidal=yes` in OSM. Anything else, `tidal=no` among it, is not a yes.
TIDAL_VALUES: frozenset[str] = frozenset({"yes", "true", "1"})

#: How near the coastline a beach is one of the sea. 319 of the Bay Area's 385 touch it and 344 are
#: within this; the next is a pond's, 200 m away. It is asked of the beach and never of a run.
BY_THE_SEA_M = 150.0

#: Something other than ground that carries `tidal=yes`: a river, a pier, a road over a ford.
_NOT_GROUND = ("waterway", "man_made", "highway")

_DEGREE_M = 111_320.0


def ground_kind(tags: dict[str, Any]) -> GroundKind | None:
    """What an area is to the tide, or None where it is nothing to it.

    A wetland counts only as a tidal flat: in Phoenix 13 marshes say `tidal=yes`.
    """
    said = {key: str(tags.get(key, "")).strip().lower() for key in ("natural", "tidal", "wetland")}
    if said["tidal"] == "no" or said["natural"] == "water":
        return None
    if said["natural"] == "wetland":
        return "tidal" if said["wetland"] == "tidalflat" else None
    if said["tidal"] in TIDAL_VALUES:
        return None if any(key in tags for key in _NOT_GROUND) else "tidal"
    return "beach" if said["natural"] == "beach" else None


@dataclass(frozen=True)
class TidalArea:
    #: The way's id, or a relation's as its negative, as osm2pgsql has them.
    area_id: int
    kind: GroundKind
    tags: dict[str, Any]
    wkb_hex: str


@dataclass
class TidalReport:
    vintage: str
    counts: dict[str, int] = field(default_factory=dict)
    #: Beaches the coastline is not beside.
    inland: int = 0
    #: Relations with a member outside the extract, which have no outline here.
    broken: int = 0
    elapsed_s: float = 0.0

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    def line(self) -> str:
        """What a load says of itself."""
        parts = [f"{n:,} {kind}" for kind, n in sorted(self.counts.items())]
        return (
            f"{self.total:,} area(s) the tide comes to ({', '.join(parts) or 'none'}); left out: "
            f"{self.inland:,} beach(es) not by the sea, {self.broken:,} not whole in the extract"
        )


def read_tidal_areas(path: Path) -> tuple[list[TidalArea], TidalReport]:
    """The areas of an extract the tide comes to, those drawn as relations put together."""
    import osmium
    from osmium.geom import WKBFactory

    started = time.perf_counter()
    factory = WKBFactory()
    keys = osmium.filter.KeyFilter("natural", "tidal")
    wanted = osmium.osm.WAY | osmium.osm.RELATION | osmium.osm.AREA
    processor = (
        osmium.FileProcessor(str(path))
        .with_areas(keys)
        .with_filter(osmium.filter.EntityFilter(wanted))
        .with_filter(keys)
    )
    coast: list[str] = []
    found: list[TidalArea] = []
    drawn: set[int] = set()
    for obj in processor:
        if isinstance(obj, osmium.osm.Way):
            if obj.tags.get("natural") == "coastline":
                try:
                    coast.append(factory.create_linestring(obj))
                except (osmium.InvalidLocationError, RuntimeError):
                    continue  # its nodes are outside the extract
        elif isinstance(obj, osmium.osm.Relation):
            if obj.tags.get("type") == "multipolygon" and ground_kind(dict(obj.tags)):
                drawn.add(-obj.id)
        elif isinstance(obj, osmium.osm.Area):
            tags = dict(obj.tags)
            if (kind := ground_kind(tags)) is not None:
                area_id = obj.orig_id() if obj.from_way() else -obj.orig_id()
                found.append(TidalArea(area_id, kind, tags, factory.create_multipolygon(obj)))
    kept = by_the_sea(found, coast)
    report = TidalReport(
        vintage=extract_vintage(path),
        inland=len(found) - len(kept),
        broken=len(drawn - {area.area_id for area in found}),
        elapsed_s=time.perf_counter() - started,
    )
    for area in kept:
        report.counts[area.kind] = report.counts.get(area.kind, 0) + 1
    return kept, report


def by_the_sea(areas: Iterable[TidalArea], coast: list[str]) -> list[TidalArea]:
    """The areas without the beaches no coastline is beside. A tidal flat needs none."""
    import shapely

    every = list(areas)
    beaches = [area for area in every if area.kind == "beach"]
    near: set[int] = set()
    if beaches and coast:
        grounds = shapely.from_wkb([bytes.fromhex(area.wkb_hex) for area in beaches])
        lines = shapely.from_wkb([bytes.fromhex(line) for line in coast])
        _, south, _, north = shapely.total_bounds(grounds)
        # Metres enough for a region: a degree or two from top to bottom.
        scale = [_DEGREE_M * math.cos(math.radians((south + north) / 2.0)), _DEGREE_M]
        tree = shapely.STRtree(shapely.transform(lines, lambda at: at * scale))
        hits = tree.query(
            shapely.transform(grounds, lambda at: at * scale),
            predicate="dwithin",
            distance=BY_THE_SEA_M,
        )[0]
        near = {beaches[int(i)].area_id for i in hits}
    return [area for area in every if area.kind != "beach" or area.area_id in near]


def create_statements(schema: str = DEFAULT_SCHEMA) -> list[str]:
    """DDL for the table, idempotent, in the shape `PostGISLayerStore` reads.

    A row is a region's: an area on the edge of two is in both, and the line is in it once.
    """
    return [
        f"CREATE SCHEMA IF NOT EXISTS {schema}",
        f"CREATE TABLE IF NOT EXISTS {schema}.{TABLE} (region text NOT NULL, "
        "area_id bigint NOT NULL, kind text NOT NULL, tags jsonb NOT NULL, "
        f"geom geometry(MultiPolygon, {WGS84}) NOT NULL, PRIMARY KEY (region, area_id))",
        f"CREATE INDEX IF NOT EXISTS {TABLE}_geom_idx ON {schema}.{TABLE} USING GIST (geom)",
    ]


def load_tidal_areas(
    path: Path,
    connection: Any,
    region: str,
    schema: str = DEFAULT_SCHEMA,
    source_url: str | None = None,
) -> TidalReport:
    """Put an extract's areas in place of what this region had. No other table is touched.

    None at all is an answer, and is dated like any other: Kansas City has no sea.
    """
    from psycopg.types.json import Jsonb

    areas, report = read_tidal_areas(path)
    with connection.cursor() as cursor:
        for statement in create_statements(schema):
            cursor.execute(statement)
        cursor.execute(f"DELETE FROM {schema}.{TABLE} WHERE region = %s", (region,))
        cursor.executemany(
            f"INSERT INTO {schema}.{TABLE} (region, area_id, kind, tags, geom) "
            "VALUES (%s, %s, %s, %s, ST_GeomFromEWKB(decode(%s, 'hex')))",
            [(region, a.area_id, a.kind, Jsonb(a.tags), _with_srid(a.wkb_hex)) for a in areas],
        )
        record_vintage(cursor, schema, "openstreetmap", region, report.vintage, source_url)
    connection.commit()
    return report


def _with_srid(wkb_hex: str) -> str:
    import shapely

    shape = shapely.set_srid(shapely.from_wkb(bytes.fromhex(wkb_hex)), WGS84)
    return str(shapely.to_wkb(shape, hex=True, include_srid=True))


__all__ = [
    "BY_THE_SEA_M",
    "DEFAULT_SCHEMA",
    "TABLE",
    "TIDAL_VALUES",
    "GroundKind",
    "TidalArea",
    "TidalReport",
    "by_the_sea",
    "create_statements",
    "ground_kind",
    "load_tidal_areas",
    "read_tidal_areas",
]
