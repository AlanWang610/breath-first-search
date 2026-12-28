"""OSM into PostGIS — step 1 of the scope 13 region build (ADR 0009, ADR 0010).

This is the gap M1.7b named and M2 did not close. `PostGISLayerStore.DEFAULT_LAYER_TABLES`
maps `ways` to `osm.ways` and seven siblings, `longrun freeze-fixture` is written and
tested against a live database, and until now **nothing created those tables** — so six
scorers reported `unavailable` on a real corridor for want of a layer, not for want of an
answer.

**Nothing in `core/` imports this**, exactly as with `overture.py`. `osmium` lives in the
`ingest` extra while `core/` must import on a bare `uv sync`, and `conftest._block_network`
fails any non-`network` test that opens an off-host socket. The path is: this module writes
PostGIS, `freeze-fixture` writes a GeoPackage from it, `FileLayerStore` serves that, and no
scorer knows a `.pbf` exists.

The split inside the module matters for the same reason. The **vocabulary** — which tags
make a way worth keeping, which `amenity` value is a water source, which `barrier` stops a
runner — is pure, is what a scorer's answer depends on, and is unit-tested in CI. The
**reading and writing** needs osmium, a 233 MB file and a database, and is `network`-marked.

Two shapes here are measurements rather than taste, and ADR 0010 records both:

* **The tag filter runs in osmium's C++ chain, not in Python.** Testing `"highway" in
  dict(obj.tags)` on the Python side materialises an object for each of the 2.55 M Bay Area
  ways that are then thrown away: 70.7 s against 15.1 s for the identical 938,678 ways out.
* **Geometry goes to `COPY` as the hex the factory produced.** Decoding it to `bytes` at
  parse time and re-encoding at insert time cost 130 s for nothing.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from longrun.core.data.ddl import EmptyAnswer

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Iterator, Sequence
    from pathlib import Path

WGS84 = 4326

#: Default schema. Overridable so a build can stage into a scratch schema and swap, the
#: same parameter `PostGISLayerStore(tables=...)` and `freeze-fixture --schema` exist for.
DEFAULT_SCHEMA = "osm"

#: A way is worth keeping if a segment could lie on it or a scorer could read it. Both
#: `highway` and `railway` are here: `legality._check_railway` needs to see a bare
#: `railway=rail` linestring to call it trespass, and it can only see one that was loaded.
#:
#: This tuple is passed to `osmium.filter.KeyFilter`, so it is also the C++-side filter —
#: a key added here costs a full reload, which is why the vocabularies below are
#: deliberately a little wider than today's scorers ask for.
WAY_KEYS: tuple[str, ...] = ("highway", "railway", "footway", "cycleway")

#: Rail values that make a way a railway line in its own right, for the `railways` layer
#: `hazards` reads with `lines_crossing`. Deliberately excludes `disused`, `abandoned`,
#: `razed` and `construction`: an at-grade crossing of a lifted line is not a hazard, and
#: `legality.RAILWAY_ROW` draws the same distinction for the same reason.
RAILWAY_VALUES: frozenset[str] = frozenset(
    {"rail", "light_rail", "subway", "tram", "monorail", "narrow_gauge", "funicular"}
)

#: Point features that stop or slow a runner, for `osm.nodes`. `crossings.SIGNAL_KINDS`
#: and `stop_density.STOP_KINDS` name what they ask for; this is that plus the neighbours
#: it would be absurd to have to reload a region to add.
NODE_KINDS: dict[str, frozenset[str]] = {
    "highway": frozenset({"traffic_signals", "crossing", "stop", "give_way", "mini_roundabout"}),
    "railway": frozenset({"level_crossing", "crossing"}),
    "barrier": frozenset(
        {
            "gate",
            "lift_gate",
            "swing_gate",
            "kissing_gate",
            "stile",
            "bollard",
            "cycle_barrier",
            # Named by scope 7.6 as a hazard rather than by 7.2 as a stop, and it is both:
            # a cattle grid is something you slow for and something you can turn an ankle
            # on. `hazards` reads it; `stop_density` counts it like any other barrier.
            "cattle_grid",
            # What `_gates` reads beside the gates above (ADR 0150). A closed one on a way a
            # runner may use is one in sixteen of all that are.
            "chain",
            "block",
            "jersey_barrier",
            "sliding_gate",
            "wicket_gate",
            "hampshire_gate",
            "sally_port",
            "turnstile",
            "full-height_turnstile",
            "door",
            "fence",
            "wall",
            "yes",
        }
    ),
}

#: Resupply, for `osm.amenities`. `services.SERVICE_CATEGORIES` maps these to water, toilet
#: and food; the extras (`bakery`, `greengrocer`, `marketplace`, `water_tap`) are loaded
#: unclassified so that teaching a scorer a new kind is a code change and not a reload.
AMENITY_KINDS: dict[str, frozenset[str]] = {
    "amenity": frozenset(
        {
            "drinking_water",
            "water_point",
            "fountain",
            "toilets",
            "cafe",
            "fast_food",
            "restaurant",
            "marketplace",
            # Urgent care (scope 7.5, ADR 0078). Kept whole: `services.category_of` reads
            # `emergency` and `urgent_care` off them, and refuses one that says neither.
            "hospital",
            "clinic",
            # Parking is not resupply, and it shares this layer because it shares the
            # question asked of it: a point feature near the route. `crew_points` reads it
            # (scope 7.7); `services.category_of` classifies it as nothing and ignores it.
            "parking",
            "parking_space",
            "parking_entrance",
        }
    ),
    "shop": frozenset(
        {"convenience", "supermarket", "deli", "greengrocer", "bakery", "general", "kiosk"}
    ),
    "man_made": frozenset({"water_tap", "drinking_fountain"}),
}

#: Keys that can make a *node* a row, for the C++-side filter on the node pass. The union
#: of both vocabularies: one pass classifies into `nodes` or `amenities` afterwards, since
#: a node can only be one of the two and reading the file twice to find out would cost more
#: than the handful of nodes that carry a key and no matching value.
POINT_KEYS: tuple[str, ...] = tuple(dict.fromkeys([*NODE_KINDS, *AMENITY_KINDS]))

#: Keys that can make a *closed way* an amenity. Narrower than `POINT_KEYS` on purpose:
#: `highway` is in there, and a way pass filtered on it would readmit every road.
AREA_KEYS: tuple[str, ...] = tuple(AMENITY_KINDS)


# --- vocabulary: pure, and what a scorer's answer depends on ----------------


def way_is_wanted(tags: dict[str, Any]) -> bool:
    """Whether a way is worth a row. Mirrors the C++ filter, and is what tests it."""
    return any(key in tags for key in WAY_KEYS)


def is_railway_line(tags: dict[str, Any]) -> bool:
    """Whether a way is a live railway line rather than a road with tracks in it.

    A tram on a street is `railway=tram` *and* `highway=*`, and a runner crosses it at
    grade like any other road marking. A bare `railway=rail` linestring is a right of way.
    """
    if "highway" in tags:
        return False
    return str(tags.get("railway", "")).strip().lower() in RAILWAY_VALUES


def _kind_from(tags: dict[str, Any], vocabulary: dict[str, frozenset[str]]) -> str | None:
    """First tag value that appears in the vocabulary, in declaration order.

    Order is the resolution rule, not an accident: a `shop=convenience` counter inside a
    building tagged `amenity=cafe` reads as the cafe, because `amenity` is declared first
    and it is the tag on the object being asked about.
    """
    for key, values in vocabulary.items():
        value = str(tags.get(key, "")).strip().lower()
        if value in values:
            return value
    return None


def node_kind(tags: dict[str, Any]) -> str | None:
    """The `kind` column for a control node, or None if it is not one.

    `kind` carries the raw OSM value because that is what the scorers match on —
    `crossings.is_signalized` tests `kind == "traffic_signals"`. Normalising here would put
    a translation table between the tag and the test, in a place no test can see.
    """
    return _kind_from(tags, NODE_KINDS)


def amenity_kind(tags: dict[str, Any]) -> str | None:
    """The `kind` column for a service point, or None if it is not one."""
    return _kind_from(tags, AMENITY_KINDS)


# --- schema -----------------------------------------------------------------

#: Column definitions per table, less the geometry, which varies by type. Tags are `jsonb`
#: because that is what `PostGISLayerStore` expands into the flat columns a scorer reads —
#: the one place OSM's open tag space meets a fixed schema.
TABLE_COLUMNS: dict[str, str] = {
    "ways": "way_id bigint PRIMARY KEY, tags jsonb NOT NULL",
    "railways": "way_id bigint PRIMARY KEY, tags jsonb NOT NULL",
    "nodes": "node_id bigint PRIMARY KEY, kind text NOT NULL, tags jsonb NOT NULL",
    "amenities": "osm_id bigint PRIMARY KEY, kind text NOT NULL, tags jsonb NOT NULL",
}

#: PostGIS geometry type per table.
TABLE_GEOMETRY: dict[str, str] = {
    "ways": "LineString",
    "railways": "LineString",
    "nodes": "Point",
    "amenities": "Point",
}

#: Primary key column per table, which is also the upsert conflict target.
TABLE_KEY: dict[str, str] = {
    "ways": "way_id",
    "railways": "way_id",
    "nodes": "node_id",
    "amenities": "osm_id",
}

TABLES: tuple[str, ...] = tuple(TABLE_COLUMNS)


def create_statements(schema: str = DEFAULT_SCHEMA) -> list[str]:
    """DDL for the four OSM tables, idempotent and in dependency order.

    The GIST index is the convention `deploy/postgis/init/01-schemas.sql` records, and it
    is the index that decides whether the scope 6.4 budget is met: every scorer begins by
    intersecting a corridor buffer against a layer.
    """
    statements: list[str] = [f"CREATE SCHEMA IF NOT EXISTS {schema}"]
    for table in TABLES:
        columns = TABLE_COLUMNS[table]
        geometry = TABLE_GEOMETRY[table]
        statements.append(
            f"CREATE TABLE IF NOT EXISTS {schema}.{table} "
            f"({columns}, geom geometry({geometry}, {WGS84}) NOT NULL)"
        )
        statements.append(
            f"CREATE INDEX IF NOT EXISTS {table}_geom_idx ON {schema}.{table} USING GIST (geom)"
        )
    # `kind` is the only non-spatial predicate a scorer sends: `points_in_corridor` filters
    # on it, and without this the corridor rows are all re-read to discard most of them.
    for table in ("nodes", "amenities"):
        statements.append(f"CREATE INDEX IF NOT EXISTS {table}_kind_idx ON {schema}.{table} (kind)")
    # Where each region's extract was whole and of what day, so that an older one loaded over
    # its edge does not take out the streets a newer one brought (ADR 0088).
    statements.append(
        f"CREATE TABLE IF NOT EXISTS {schema}.loads (region text PRIMARY KEY, "
        f"vintage text NOT NULL, box geometry(Polygon, {WGS84}) NOT NULL)"
    )
    return statements


# --- reading the extract ----------------------------------------------------


@dataclass(frozen=True)
class OsmRow:
    """One row bound for one table, with geometry already in WGS84 hex WKB."""

    table: str
    osm_id: int
    kind: str | None
    tags: dict[str, Any]
    wkb_hex: str


@dataclass
class LoadReport:
    """What a load did, for the build manifest and for the operator watching it."""

    vintage: str
    counts: dict[str, int] = field(default_factory=dict)
    #: Rows OSM no longer has, removed from the extract's box.
    removed: int = 0
    elapsed_s: float = 0.0

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def _header_reader(path: Path) -> Any:
    """A reader that is asked for the header and nothing else. A plain one starts on the streets
    too, and letting go of it waits for them: 2 to 6 s for a region."""
    import osmium

    return osmium.io.Reader(str(path), osmium.osm.osm_entity_bits.NOTHING)


def extract_vintage(path: Path) -> str:
    """The extract's own timestamp, for `meta.layer_vintage`.

    Read from the pbf header rather than from the file's mtime: a copied or re-downloaded
    file has a new mtime and the same data, and scope 6.4 wants a plan's sources pinned to
    something two plans can be compared on. Falls back to the modification date when a
    producer wrote no replication timestamp, which some clipped extracts do not.
    """
    from datetime import UTC, datetime

    reader = _header_reader(path)
    try:
        header = reader.header()
        for key in ("osmosis_replication_timestamp", "timestamp"):
            value = header.get(key, "")
            if value:
                return str(value)
    finally:
        reader.close()

    return datetime.fromtimestamp(path.stat().st_mtime, UTC).date().isoformat()


def extract_box(path: Path) -> tuple[float, float, float, float] | None:
    """The west, south, east, north box a clipped extract says it is whole inside."""
    reader = _header_reader(path)
    try:
        box = reader.header().box()
        if not box.valid():
            return None
        low, high = box.bottom_left, box.top_right
        return (low.lon, low.lat, high.lon, high.lat)
    finally:
        reader.close()


def read_ways(path: Path) -> Iterator[OsmRow]:
    """Ways and railway lines, filtered in osmium's C++ chain.

    `with_locations` is what turns a way's node list into coordinates, and it is the reason
    nodes cannot also be filtered away here: the location cache has to see every node in
    the file even though almost none of them become a row.
    """
    import osmium
    from osmium.geom import WKBFactory

    factory = WKBFactory()
    processor = (
        osmium.FileProcessor(str(path))
        .with_locations("flex_mem")
        .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
        .with_filter(osmium.filter.KeyFilter(*WAY_KEYS))
    )
    for obj in processor:
        # The EntityFilter above already guarantees this; the isinstance is what tells a
        # type checker so, and it costs one pointer comparison per way.
        if not isinstance(obj, osmium.osm.Way):  # pragma: no cover - filtered upstream
            continue
        tags = dict(obj.tags)
        try:
            wkb = factory.create_linestring(obj)
        except (osmium.InvalidLocationError, RuntimeError):
            # A way whose nodes fall outside the extract. Skipped rather than partially
            # reconstructed: half a linestring is a geometry that answers corridor queries
            # wrongly rather than not at all.
            continue
        table = "railways" if is_railway_line(tags) else "ways"
        yield OsmRow(table=table, osm_id=obj.id, kind=None, tags=tags, wkb_hex=wkb)


def read_points(path: Path) -> Iterator[OsmRow]:
    """Control nodes and service points, from nodes, closed ways and relations.

    Ways matter here and it is not a nicety: a supermarket, a park toilet block and most
    cafes are mapped as building polygons, so a nodes-only load would find the drinking
    fountains and miss almost every shop. Their centroid is what a `points_in_corridor`
    query is asking for anyway — "is there water within 200 m of the line".

    **Two filtered passes, not one unfiltered one.** A single pass has to see all 30.2 M
    Bay Area nodes in Python to decide which are control nodes, which is the same mistake
    ADR 0010 records for the ways pass and costs more here because there are ten times as
    many nodes. Split, each pass carries a `KeyFilter` and the second half of the file is
    never built into Python objects. The node pass also drops `with_locations`, which is
    pure overhead when every object already carries its own coordinate.

    A place drawn as a *relation* - a hospital of several buildings, a car park with a hole in
    it - comes last, from passes of its own (`_read_relations`).
    """
    import osmium
    from osmium.geom import WKBFactory
    from shapely import from_wkb
    from shapely.geometry import Polygon

    factory = WKBFactory()
    relations = _relations(path)
    drawn = {relation.kind for relation in relations}
    #: What nodes and ways already say of the kinds some relation is of.
    said: list[OsmRow] = []

    nodes = (
        osmium.FileProcessor(str(path))
        .with_filter(osmium.filter.EntityFilter(osmium.osm.NODE))
        .with_filter(osmium.filter.KeyFilter(*POINT_KEYS))
    )
    for obj in nodes:
        if not isinstance(obj, osmium.osm.Node):  # pragma: no cover - filtered upstream
            continue
        tags = dict(obj.tags)
        control = node_kind(tags)
        kind = control or amenity_kind(tags)
        if kind is None:
            continue
        row = OsmRow(
            table="nodes" if control is not None else "amenities",
            osm_id=obj.id,
            kind=kind,
            tags=tags,
            wkb_hex=factory.create_point(obj),
        )
        if control is None and kind in drawn:
            said.append(row)
        yield row

    areas = (
        osmium.FileProcessor(str(path))
        .with_locations("flex_mem")
        .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
        .with_filter(osmium.filter.KeyFilter(*AREA_KEYS))
    )
    for obj in areas:
        if not isinstance(obj, osmium.osm.Way):  # pragma: no cover - filtered upstream
            continue
        tags = dict(obj.tags)
        kind = amenity_kind(tags)
        if kind is None:
            continue
        try:
            line = from_wkb(bytes.fromhex(factory.create_linestring(obj)))
        except (osmium.InvalidLocationError, RuntimeError, ValueError):
            continue
        coords = list(line.coords)
        if len(coords) < 2:
            continue
        # A closed way is an area, and its area centroid is where the shop is. An open way
        # tagged as a shop is a mapping error, and its midpoint is the honest guess.
        closed = coords[0] == coords[-1] and len(coords) >= 4
        shape = Polygon(coords).centroid if closed else line.interpolate(0.5, normalized=True)
        row = OsmRow(
            table="amenities",
            # Negated so a way-derived amenity cannot collide with a node-derived one in
            # the same table. The sign is the provenance: recoverable and unique, which a
            # synthetic surrogate key would not be.
            osm_id=-obj.id,
            kind=kind,
            tags=tags,
            wkb_hex=shape.wkb_hex,
        )
        if kind in drawn:
            said.append(row)
        yield row

    yield from _read_relations(path, relations, said)


#: Added to a relation's id before it is negated, so that it cannot be a way's: Overpass's own
#: number for the same purpose. Way ids are at 1.5 thousand million and relation ids at 24 million.
RELATION_ID_BASE = 3_600_000_000

#: Relation types that are a place with ground of its own.
PLACE_RELATIONS = frozenset({"multipolygon", "site"})

#: How far outside a relation's outline its own node may be, in degrees (~20 m): a door's node is
#: beside the wall as often as on it.
AT_THE_WALL_DEG = 0.0002


@dataclass(frozen=True)
class _Relation:
    """A service a relation draws, and the ways and nodes that draw it."""

    osm_id: int
    kind: str
    tags: dict[str, Any]
    ways: tuple[int, ...]
    nodes: tuple[int, ...]


def _relations(path: Path) -> list[_Relation]:
    import osmium

    found: list[_Relation] = []
    processor = (
        osmium.FileProcessor(str(path))
        .with_filter(osmium.filter.EntityFilter(osmium.osm.RELATION))
        .with_filter(osmium.filter.KeyFilter(*AREA_KEYS))
    )
    for obj in processor:
        if not isinstance(obj, osmium.osm.Relation):  # pragma: no cover - filtered upstream
            continue
        tags = dict(obj.tags)
        kind = amenity_kind(tags)
        if kind is None or tags.get("type") not in PLACE_RELATIONS:
            continue
        members = [(m.type, m.ref) for m in obj.members if m.role != "inner"]
        ways, nodes = (tuple(ref for t, ref in members if t == of) for of in ("w", "n"))
        found.append(_Relation(obj.id, kind, tags, ways, nodes))
    return found


def _read_relations(path: Path, relations: list[_Relation], said: list[OsmRow]) -> Iterator[OsmRow]:
    """The services drawn as relations, each at a point somebody on foot can come to.

    **Where a runner would go**, because the point is what a distance is measured to and a
    hospital is 300 m across: its emergency entrance where somebody has mapped one, else its main
    entrance, else any other, and with none the place on its outline nearest its middle. A
    relation's centroid can be in a courtyard, or another building.

    **A place already loaded is not loaded again.** A node or a way of the same kind and name in
    or on the outline, or one of the relation's own ways, is the same place mapped twice. It is
    only another where the relation says it takes emergencies and that one does not.
    """
    import osmium
    from shapely import from_wkb
    from shapely.geometry import LineString, MultiPoint, Point
    from shapely.ops import nearest_points, polygonize, unary_union
    from shapely.strtree import STRtree

    if not relations:
        return

    def by_id(entity: Any, ids: set[int]) -> Any:
        return (
            osmium.FileProcessor(str(path))
            .with_filter(osmium.filter.EntityFilter(entity))
            .with_filter(osmium.filter.IdFilter(ids))
        )

    # The nodes of a few hundred ways are looked up by id. A location cache would hold all
    # thirty million of a region's to find them.
    lines: dict[int, list[int]] = {}
    for way in by_id(osmium.osm.WAY, {ref for r in relations for ref in r.ways}):
        lines[way.id] = [node.ref for node in way.nodes]
    wanted = {ref for refs in lines.values() for ref in refs} | {
        ref for r in relations for ref in r.nodes
    }
    at: dict[int, tuple[float, float]] = {}
    for node in by_id(osmium.osm.NODE, wanted):
        if node.location.valid():
            at[node.id] = (node.location.lon, node.location.lat)
    doors: list[tuple[int, Any]] = []
    tagged: Any = (
        osmium.FileProcessor(str(path))
        .with_filter(osmium.filter.EntityFilter(osmium.osm.NODE))
        .with_filter(osmium.filter.KeyFilter("entrance", "emergency"))
    )
    for node in tagged:
        rank = _door(dict(node.tags))
        if rank is not None and node.location.valid():
            doors.append((rank, Point(node.location.lon, node.location.lat)))
    door_tree = STRtree([door for _, door in doors])
    places = [from_wkb(bytes.fromhex(row.wkb_hex)) for row in said]
    said_tree = STRtree(places)

    for relation in relations:
        parts = [
            LineString(line)
            for ref in relation.ways
            if len(line := [at[n] for n in lines.get(ref, ()) if n in at]) > 1
        ]
        outline: Any = unary_union(list(polygonize(unary_union(parts))) or parts)
        if outline.is_empty:
            outline = MultiPoint([at[n] for n in relation.nodes if n in at])
        if outline.is_empty:
            # Not one member is in the extract.
            continue
        ground = outline.buffer(AT_THE_WALL_DEG)
        doubles = (said[int(i)] for i in said_tree.query(ground, predicate="intersects"))
        if any(_is_said(relation, row) for row in doubles):
            continue
        middle = outline.centroid
        inside = [doors[int(i)] for i in door_tree.query(ground, predicate="intersects")]
        if inside:
            point = min(inside, key=lambda door: (door[0], door[1].distance(middle)))[1]
        else:
            edge = outline.boundary if outline.area else outline
            point = nearest_points(edge, middle)[0]
        yield OsmRow(
            table="amenities",
            osm_id=-(RELATION_ID_BASE + relation.osm_id),
            kind=relation.kind,
            tags=relation.tags,
            wkb_hex=point.wkb_hex,
        )


def _door(tags: dict[str, Any]) -> int | None:
    """How good a way into a building this node is, 0 the best, or None if it is not one."""
    emergency, entrance = (
        str(tags.get(key, "")).strip().lower() for key in ("emergency", "entrance")
    )
    if emergency == "emergency_ward_entrance" or entrance == "emergency_ward_entrance":
        return 0
    if entrance in ("", "no", "exit", "emergency", "service", "staircase", "garage"):
        return None
    return 1 if entrance == "main" else 2


def _is_said(relation: _Relation, row: OsmRow) -> bool:
    """Whether a node's or a way's row is this relation's own place."""
    if row.kind != relation.kind:
        return False
    same = -row.osm_id in relation.ways or _name(relation.tags) == _name(row.tags)
    return same and all(
        relation.tags.get(key) != "yes" or row.tags.get(key) == "yes"
        for key in ("emergency", "urgent_care")
    )


def _name(tags: dict[str, Any]) -> str:
    return str(tags.get("name") or "").strip().casefold()


# --- writing ----------------------------------------------------------------


#: Rows held in memory before a `COPY` flushes them. The point is that peak memory is a
#: property of this number and not of the extract: buffering a region's ways whole is ~3 GB
#: for the Bay Area and grows with every larger region, which is the same mistake ADR 0003
#: rejected for DSM tiles ("tile, never bbox") in a different shape.
BATCH_ROWS = 100_000


class _Sink:
    """Batched `COPY` into a temp table, upserted into the live one at the end.

    Staging then upserting is what makes the step idempotent, and ADR 0010 records why it
    has to be: OSM ids are global, so two regions sharing a boundary way are making the
    same claim about it and the second load should be a no-op. A straight `COPY` into the
    live table fails on the first shared way — exactly where a resumed build resumes.
    """

    def __init__(self, cursor: Any, schema: str, table: str) -> None:
        self._cursor = cursor
        self._schema = schema
        self._table = table
        self._staging = f"stage_{table}"
        self._buffer: list[OsmRow] = []
        self.written = 0
        self.removed = 0

        key = TABLE_KEY[table]
        columns = TABLE_COLUMNS[table]
        self._key = key
        self._has_kind = "kind text" in columns
        self._names = [key, *(["kind"] if self._has_kind else []), "tags", "geom"]
        self._types = ["bigint", *(["text"] if self._has_kind else []), "jsonb", "text"]

        cursor.execute(f"DROP TABLE IF EXISTS pg_temp.{self._staging}")
        cursor.execute(
            f"CREATE TEMP TABLE {self._staging} "
            f"({columns.replace(' PRIMARY KEY', '')}, "
            f"geom geometry({TABLE_GEOMETRY[table]}, {WGS84}) NOT NULL)"
        )

    def add(self, row: OsmRow) -> None:
        self._buffer.append(row)
        if len(self._buffer) >= BATCH_ROWS:
            self.flush()

    def flush(self) -> None:
        from psycopg.types.json import Jsonb

        if not self._buffer:
            return
        statement = f"COPY pg_temp.{self._staging} ({', '.join(self._names)}) FROM STDIN"
        with self._cursor.copy(statement) as copy:
            copy.set_types(self._types)
            for row in self._buffer:
                values: list[Any] = [row.osm_id]
                if self._has_kind:
                    values.append(row.kind)
                # The geometry goes over as the hex the factory produced. Decoding it to
                # `bytes` and re-encoding here cost 130 s on the Bay Area for nothing.
                values.extend([Jsonb(row.tags), row.wkb_hex])
                copy.write_row(tuple(values))
        self.written += len(self._buffer)
        self._buffer.clear()

    def commit(
        self, box: tuple[float, float, float, float] | None = None, newer: Sequence[str] = ()
    ) -> int:
        """Upsert everything staged into the live table and drop the staging table.

        `box` is where the extract is complete. A row with a vertex inside it that the
        extract does not carry has been deleted from OSM since the last load, and goes: an
        upsert alone keeps every demolished street, and a weekly refresh would only ever
        add. A vertex inside, not merely a line across, because that is the rule the clip
        keeps ways by.

        `newer` names regions whose own load is of a later day. Where one of their boxes meets
        this one, theirs is the ground's answer and this extract says nothing about it.
        """
        self.flush()
        theirs = (
            f"EXISTS (SELECT 1 FROM {self._schema}.loads n WHERE n.region = ANY(%s) "
            "AND {0}.geom && n.box AND ST_Intersects(ST_Points({0}.geom), n.box))"
        )
        if self.written:
            if newer:
                self._cursor.execute(
                    f"DELETE FROM pg_temp.{self._staging} s WHERE {theirs.format('s')}",
                    (list(newer),),
                )
            updates = ", ".join(
                f"{name} = EXCLUDED.{name}" for name in self._names if name != self._key
            )
            names = ", ".join(self._names)
            # `DISTINCT ON` because an extract can carry the same id twice, and Postgres
            # refuses to update the same row twice in one statement rather than picking a
            # winner. Without it the load dies on whichever duplicate the region contains.
            self._cursor.execute(
                f"INSERT INTO {self._schema}.{self._table} ({names}) "
                f"SELECT DISTINCT ON ({self._key}) {names} FROM pg_temp.{self._staging} "
                f"ORDER BY {self._key} "
                f"ON CONFLICT ({self._key}) DO UPDATE SET {updates}"
            )
            if box is not None:
                self._cursor.execute(
                    f"WITH box AS (SELECT ST_MakeEnvelope(%s, %s, %s, %s, {WGS84}) AS g) "
                    f"DELETE FROM {self._schema}.{self._table} t USING box "
                    "WHERE t.geom && box.g AND ST_Intersects(ST_Points(t.geom), box.g) "
                    f"AND NOT EXISTS (SELECT 1 FROM pg_temp.{self._staging} s "
                    f"WHERE s.{self._key} = t.{self._key})"
                    + (f" AND NOT {theirs.format('t')}" if newer else ""),
                    (*box, list(newer)) if newer else box,
                )
                self.removed = self._cursor.rowcount
        self._cursor.execute(f"DROP TABLE IF EXISTS pg_temp.{self._staging}")
        return self.written


def load_extract(
    path: Path,
    connection: Any,
    region: str,
    schema: str = DEFAULT_SCHEMA,
    source_url: str | None = None,
    truncate: bool = False,
    tables: Sequence[str] = TABLES,
) -> LoadReport:
    """Load one `.pbf` into `<schema>.{ways,railways,nodes,amenities}`, or into some of them.

    `tables` is for what changed in how a table is read and not in what OSM says: the amenities
    of the extract that is already loaded, with the streets and their levels left as they are.

    Three filtered passes over the file rather than one unfiltered one. Each pass carries
    its tag test into osmium's C++ chain, so the objects it does not want are never built
    into Python objects at all — 2.55 M of the Bay Area's 3.49 M ways on the first pass,
    and 30.1 M of its 30.2 M nodes on the second. A single pass would have to see every one
    of them in Python to decide, which is what ADR 0010 measured at 70.7 s against 15.1 s.

    Rows stream into the database in batches, so peak memory is `BATCH_ROWS` and not the
    size of the region.

    `meta.layer_vintage` is written last, so a row saying a region loaded is only there
    when it did (scope 6.4).
    """
    started = time.perf_counter()
    vintage = extract_vintage(path)
    box = extract_box(path)
    report = LoadReport(vintage=vintage)

    with connection.cursor() as cursor:
        for statement in create_statements(schema):
            cursor.execute(statement)
        if truncate:
            for table in tables:
                cursor.execute(f"TRUNCATE {schema}.{table}")
        newer: list[str] = []
        if box is not None:
            cursor.execute(
                f"SELECT region FROM {schema}.loads WHERE region <> %s AND vintage > %s "
                f"AND box && ST_MakeEnvelope(%s, %s, %s, %s, {WGS84})",
                (region, vintage, *box),
            )
            newer = [str(row[0]) for row in cursor.fetchall()]

        readers = {read_ways: {"ways", "railways"}, read_points: {"nodes", "amenities"}}
        for reader, fills in readers.items():
            if not fills & set(tables):
                continue
            sinks = {table: _Sink(cursor, schema, table) for table in tables}
            for row in reader(path):
                if row.table in sinks:
                    sinks[row.table].add(row)
            for table, sink in sinks.items():
                report.counts[table] = report.counts.get(table, 0) + sink.commit(box, newer)
                report.removed += sink.removed

        if "ways" in tables and not report.counts.get("ways"):
            raise EmptyAnswer(f"{path} has no way in it that anybody could walk")
        if box is not None:
            cursor.execute(
                f"INSERT INTO {schema}.loads (region, vintage, box) "
                f"VALUES (%s, %s, ST_MakeEnvelope(%s, %s, %s, %s, {WGS84})) "
                "ON CONFLICT (region) DO UPDATE SET vintage = EXCLUDED.vintage, "
                "box = EXCLUDED.box",
                (region, vintage, *box),
            )
        cursor.execute(
            "INSERT INTO meta.layer_vintage (layer_schema, source, region, vintage, source_url) "
            "VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (layer_schema, source, region) DO UPDATE SET "
            "vintage = EXCLUDED.vintage, source_url = EXCLUDED.source_url, loaded_at = now()",
            (schema, "openstreetmap", region, vintage, source_url),
        )
        if truncate:
            # Every region's rows went, so each of them has another map now (ADR 0116).
            cursor.execute(
                "UPDATE meta.layer_vintage SET vintage = vintage "
                "WHERE layer_schema = %s AND source = 'openstreetmap' AND region <> %s",
                (schema, region),
            )
    connection.commit()

    report.elapsed_s = time.perf_counter() - started
    return report


__all__ = [
    "AMENITY_KINDS",
    "DEFAULT_SCHEMA",
    "NODE_KINDS",
    "RAILWAY_VALUES",
    "RELATION_ID_BASE",
    "TABLES",
    "WAY_KEYS",
    "LoadReport",
    "OsmRow",
    "amenity_kind",
    "create_statements",
    "extract_box",
    "extract_vintage",
    "is_railway_line",
    "load_extract",
    "node_kind",
    "read_points",
    "read_ways",
    "way_is_wanted",
]
