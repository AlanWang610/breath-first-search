"""`LayerStore` against the real database (scope 4.4, 5, 13).

The second implementation of the interface in `core.data.base`, and the reason that seam
exists. `FileLayerStore` is what the test suite runs on; this is what a region build feeds
and what a fixture freeze reads to *produce* those fixtures, so a committed GeoPackage is
literally the answer PostGIS gave rather than a hand-drawn approximation of it.

Three things are deliberate.

**The corridor polygon is built in Python, not in SQL.** `core.geo.segments.corridor_polygon`
is shared with the file store, so both implementations query the identical geometry and the
`network`-marked equivalence test isolates *query* differences instead of quietly comparing
two different questions.

**Tags come in two shapes, and nothing may read one as a column.** Asked directly, as `freeze`
does, this expands osm2pgsql's one `jsonb` column into a column per tag, as a GeoPackage has
them. `fetch`, which a live plan reads through (`live.RegionLayerStore`), leaves them in
one `tags` column, because expanding them took most of a long plan's time. So a scorer goes
through `frames.frame_tags` or `tagged_rows`: `frame["highway"]` works on every fixture, and
finds no road at all on a live plan.

**A missing table raises `LayerNotFound`.** "No water fountains in the corridor" and "nobody
ever loaded the water layer" are different claims and only the first is evidence (scope
3.6), so an absent table can never reach a scorer as an empty result.

The tables named below are the contract the loaders in `regions/` satisfy. A plan given no
fixture reads them, for the region its route is in (ADR 0090).
"""

from __future__ import annotations

import os
from itertools import groupby
from operator import itemgetter
from typing import TYPE_CHECKING, Any

import shapely

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.frames import TAGS_COLUMN
from longrun.core.data.loads import Load, stamp
from longrun.core.data.street_names import OTHER_NAMES, sql_folded
from longrun.core.geo.segments import corridor_polygon
from longrun.core.routing.lts import (
    AADT_CONFLATED_COLUMN,
    HPMS_SPEED_COLUMN,
    SURVEY_SOURCE_COLUMN,
    SURVEY_SPEED_COLUMN,
)

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Mapping, Sequence

    from geopandas import GeoDataFrame

    from longrun.core.models.geometry import Corridor, Route

WGS84 = 4326

#: Where the development database lives. Defined here rather than in each caller so the
#: CLI and the contract tests cannot drift apart on it. The password is the username; the
#: compose file binds the port to 127.0.0.1, which is what makes that acceptable.
DSN_ENV_VAR = "LONGRUN_POSTGIS_DSN"
DEFAULT_DSN = "postgresql://longrun:longrun@localhost:5432/longrun"

#: Layer name -> qualified table, one schema per layer group as the init SQL creates them.
#: Overridable per store so a region build can point at a staging schema without a code
#: change.
DEFAULT_LAYER_TABLES: dict[str, str] = {
    "ways": "osm.ways",
    "nodes": "osm.nodes",
    "amenities": "osm.amenities",
    "railways": "osm.railways",
    # Beaches by the sea and tidal flats, for `access_hours` (ADR 0156). A schema of its own, so a
    # region whose streets were loaded before it had them is not taken for one with no beach.
    "tidal_areas": "osm_tidal.tidal_areas",
    # Lakes, rivers and the sea, for the line that is over them (ADR 0157).
    "water_areas": "osm_water.water_areas",
    "parks": "padus.units",
    "buildings": "overture.buildings",
    # Shops, cafes and clinics beside OSM's amenities (ADR 0078). Optional: `services` reads
    # OSM alone where no region build has loaded it.
    "places": "overture.places",
    "flowlines": "nhd.flowlines",
    "boundaries": "tiger.boundaries",
    # Service *summaries* per stop, for the corridor question "is a stop here useful at
    # this hour". The timetable itself (`gtfs.departures` and its siblings, M26.5) is not
    # a layer: a board is a lookup by stop and time, and reaches a plan through the
    # `Timetable` seam instead (ADR 0065). See core/data/gtfs.py and core/data/timetable.py.
    "transit_stops": "gtfs.stops",
    # `national.load_fcc_bdc` writes this (M13.4), from a file somebody downloads by hand:
    # the FCC needs no credential and its CDN 403s every non-browser request. Mapped since
    # before the loader existed, so `cell_coverage` reported "no layer" rather than "no
    # table mapped" - one of those names a missing dataset and the other a missing line of
    # code, and until M13.4 it was honestly both.
    "cell_coverage": "fcc_bdc.cell_coverage",
}

#: Geometry column every layer table carries, in EPSG:4326.
GEOM_COLUMN = "geom"

#: Where a region build's speed-survey merge lives (M18). Optional: a database built before
#: it, or a region with no survey, simply has no table and its ways read as they always did.
SURVEY_TABLE = "speed_survey.way_speed"

#: The HPMS volume conflation `regions/lts` prefers to OSM's tag. Nothing writes it today
#: (ADR 0012); when something does, the scorer reads it through the same join.
AADT_TABLE = "osm.way_aadt"

#: `meta.layer_vintage`'s name for a region's routing graph: a row with its ground.
GRAPH_SCHEMA = "graph"

#: Added round the ground still to be read, so that nothing on its edge is lost to the rounding
#: of cutting it out: a tenth of a millimetre. What it brings too much is dropped again.
_A_HAIR_DEG = 1e-9

#: The share of an area below which only what is missing of it is asked for, a piece at a time.
#: Above it the pieces are most of the ground, and asking for each cost more than it saved.
_A_LITTLE = 0.05

#: Layers that share a schema with another source's layer, and the source that is theirs. A
#: vintage is recorded per schema and source, and buildings are not as old as places.
LAYER_SOURCES = {"buildings": "overture_buildings", "places": "overture_places"}

#: Schemas whose rows are joined to a layer's own as it is read (`_with_way_inputs`).
JOINED_SCHEMAS = {"ways": ("hpms", "speed_survey")}

#: Layers loaded by the whole state. Two regions in one state read the same rows, so a load by
#: either is a load for both: Kansas City and the Ozarks share Missouri's places.
WHOLE_STATE_LAYERS = frozenset({"boundaries", "cell_coverage"})

#: Column holding OSM tags as `jsonb`, expanded into flat columns on read. Absent on
#: layers that have no tags (PAD-US units, TIGER boundaries), which is not an error.


def _still_to_read(area: Any, held: Any) -> Any:
    """The part of `area` not in `held`, or None where that cannot be shown to be all of it.

    A buffer can leave out a part of what it is drawn round and not say so. Ground lost here would
    be kept as read, and its rows missed for the whole plan, so it is proved (ADR 0125, 0126).
    """
    rest = area if held is None else area.difference(held)
    missing = shapely.buffer(rest, _A_HAIR_DEG)
    return missing if not rest.is_empty and missing.covers(rest) else None


class PostGISLayerStore:
    """Vector layers read from PostGIS. Satisfies `core.data.base.LayerStore`."""

    def __init__(
        self,
        connection: Any,
        tables: dict[str, str] | None = None,
        *,
        region: str | None = None,
    ) -> None:
        """Wrap an open psycopg connection.

        The connection is injected rather than opened here: a region build runs many
        queries inside one transaction, and a store that owned its own connection would
        either leak one per instance or commit in the middle of a build.

        `region` scopes `vintage()` to the region that asked (M26.3). Without it a vintage
        is the most recent row for the schema, which is how `ozarks-thin` came to pin
        `gtfs-mbta` for a county with no transit agency at all.
        """
        self._conn = connection
        self._tables = dict(DEFAULT_LAYER_TABLES) if tables is None else dict(tables)
        self._vintages: dict[str, str] = {}
        self._region = region

    # --- layer resolution ---------------------------------------------------

    def _exists(self, table: str) -> bool:
        with self._conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s) IS NOT NULL", (table,))
            row = cur.fetchone()
        return bool(row and row[0])

    def _has_column(self, table: str, column: str) -> bool:
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass(%s) "
                "AND attname = %s AND NOT attisdropped",
                (table, column),
            )
            return cur.fetchone() is not None

    def has_layer(self, layer: str) -> bool:
        """Whether the layer's table exists at all (scope 3.6)."""
        table = self._tables.get(layer)
        return False if table is None else self._exists(table)

    def is_loaded(self, layer: str) -> bool:
        """Whether a loader recorded this layer for this region.

        Not whether the table has rows, which may be another region's.
        """
        return self.has_layer(layer) and self.vintage(layer) is not None

    def _require_table(self, layer: str) -> str:
        table = self._tables.get(layer)
        if table is None:
            raise LayerNotFound(f"no table mapped for layer {layer!r}")
        if not self._exists(table):
            raise LayerNotFound(f"no {layer!r} layer: table {table} does not exist")
        return table

    def _columns(self, table: str) -> list[str]:
        schema, _, name = table.partition(".")
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = %s AND table_name = %s "
                "ORDER BY ordinal_position",
                (schema, name),
            )
            return [row[0] for row in cur.fetchall()]

    # --- queries ------------------------------------------------------------

    def ways_in_corridor(self, corridor: Corridor) -> GeoDataFrame:
        return self._intersecting("ways", corridor_polygon(corridor).wkt)

    def ways_named(
        self, corridor: Corridor, words: Sequence[Sequence[str]], *, others: bool = False
    ) -> GeoDataFrame:
        """The corridor's ways whose name or ref has one of each of `words` in it somewhere."""
        table = self._require_table("ways")
        keys = ("name", "ref", *(OTHER_NAMES if others else ()))
        said, folds = sql_folded(f"concat_ws(' ', {', '.join(f"tags->>'{key}'" for key in keys)})")
        # A name is folded once however many words it is held against.
        having = " AND ".join(
            "(" + " OR ".join(["strpos(said, %s) > 0"] * len(either)) + ")" for either in words
        )
        return self._rows(
            f"SELECT way_id, tags, ST_AsBinary({GEOM_COLUMN}) AS wkb FROM {table} "
            f"WHERE ST_Intersects({GEOM_COLUMN}, ST_GeomFromText(%s, {WGS84}))"
            + (f" AND EXISTS (SELECT FROM (SELECT {said} OFFSET 0) way(said) WHERE {having})")
            * bool(words)
            + " ORDER BY way_id",
            [
                corridor_polygon(corridor).wkt,
                *(folds if words else ()),
                *(word for either in words for word in either),
            ],
        )

    def street_names(self, corridor: Corridor) -> list[str]:
        """Every name a way in the corridor has, once each. A second or two for a metro area."""
        table = self._require_table("ways")
        with self._conn.cursor() as cur:
            cur.execute(
                f"SELECT DISTINCT tags->>'name' FROM {table} "
                f"WHERE ST_Intersects({GEOM_COLUMN}, ST_GeomFromText(%s, {WGS84})) "
                "AND tags->>'name' IS NOT NULL",
                [corridor_polygon(corridor).wkt],
            )
            return sorted(name for (name,) in cur.fetchall())

    def ways_beside(self, lines: Any, reach_deg: float) -> GeoDataFrame:
        """Ways within reach of any line, by a lookup in the index for each.

        Lateral, because the server cannot guess how few that finds: joined, it read the whole
        table instead and took five seconds for what takes a quarter of one.
        """
        table = self._require_table("ways")
        return self._rows(
            "WITH line AS MATERIALIZED "
            f"(SELECT ST_GeomFromWKB(wkb, {WGS84}) AS geom FROM unnest(%s::bytea[]) AS given(wkb)) "
            "SELECT DISTINCT ON (way_id) found.* FROM line CROSS JOIN LATERAL "
            f"(SELECT way_id, tags, ST_AsBinary(w.{GEOM_COLUMN}) AS wkb FROM {table} w "
            f"WHERE ST_DWithin(w.{GEOM_COLUMN}, line.geom, %s) OFFSET 0) found ORDER BY way_id",
            [[bytes(line) for line in shapely.to_wkb(lines)], reach_deg],
        )

    def _rows(self, sql: str, params: list[Any]) -> GeoDataFrame:
        with self._conn.cursor() as cur:
            cur.execute(sql, params)
            return _to_geodataframe(cur.fetchall(), ["way_id", "tags", "wkb"], spread=False)

    def points_in_corridor(
        self, corridor: Corridor, kinds: list[str], layer: str = "amenities"
    ) -> GeoDataFrame:
        return self._intersecting(layer, corridor_polygon(corridor).wkt, kinds=kinds)

    def polygons_intersecting(self, corridor: Corridor, layer: str) -> GeoDataFrame:
        return self._intersecting(layer, corridor_polygon(corridor).wkt)

    def lines_crossing(self, route: Route, layer: str) -> GeoDataFrame:
        """Features the route line itself crosses, not the corridor around it."""
        line = "LINESTRING(" + ", ".join(f"{p.lon} {p.lat}" for p in route.points) + ")"
        return self._intersecting(layer, line)

    def fetch(
        self, layer: str, area: Any, *, held: Any = None, scattered: bool = False
    ) -> GeoDataFrame:
        """Every row touching `area` and not already touching `held` (M34).

        What `RegionLayerStore` grows its in-memory window with. The exclusion is by geometry,
        so ground fetched twice cannot bring a row twice and no layer needs a key this method
        would have to know the name of. It runs here and not in the query: the area held grows
        with every fetch, and the server tested each row against all of it - a tenth of a
        second for the first tile of a long route and four for the thirtieth (ADR 0090).

        Where little of it is not held, only that is asked about. A detour adds a street or two
        to a strip a hundred kilometres long, and the whole strip was read again for them:
        106,000 ways for 74 new ones, in every round (ADR 0125).

        `scattered` says the area is in pieces of its own, as the tiles of a long route are.

        `tags` stays the one column it is in the table, a dict per row: `frame_tags` reads it.
        """
        missing = _still_to_read(area, held)
        if missing is not None and (scattered or missing.area < _A_LITTLE * area.area):
            frame = self._intersecting(layer, missing.wkt, spread=False, scattered=True)
            shapely.prepare(area)
            frame = frame[shapely.intersects(frame.geometry.to_numpy(), area)]
        else:
            frame = self._intersecting(layer, area.wkt, spread=False)
        if held is None or frame.empty:
            return frame
        shapely.prepare(held)
        return frame[~shapely.intersects(frame.geometry.to_numpy(), held)]

    def _intersecting(
        self,
        layer: str,
        geometry_wkt: str,
        kinds: list[str] | None = None,
        spread: bool = True,
        scattered: bool = False,
    ) -> GeoDataFrame:
        """Index pass then exact predicate, which is what `ST_Intersects` plans to.

        The GIST index answers the bounding-box stage and the exact predicate filters what
        survives - the same two-stage shape `FileLayerStore._clip` imitates with an STRtree.

        `scattered` is for an area in pieces far apart, whose one box is most of a city: the
        index is asked about each piece, and the answer is the rows whose own box meets one.
        The caller drops what only came near. The server would hold every corner of a forest
        against each piece of ground: two seconds, for the 8 rows of 40 it left out.
        """
        table = self._require_table(layer)
        columns = self._columns(table)
        selected = [c for c in columns if c != GEOM_COLUMN]

        projection = ", ".join(f'"{c}"' for c in selected)
        where = f'ST_Intersects("{GEOM_COLUMN}", ST_GeomFromText(%s, {WGS84}))'
        if scattered:
            where = (
                f"ctid = ANY(ARRAY(SELECT DISTINCT row.ctid "
                f"FROM (SELECT ST_Subdivide(ST_GeomFromText(%s, {WGS84}), 8) AS piece) pieces "
                f'JOIN {table} row ON row."{GEOM_COLUMN}" && pieces.piece))'
            )
        sql = (
            f"SELECT {projection + ', ' if projection else ''}"
            f'ST_AsBinary("{GEOM_COLUMN}") AS wkb '
            f"FROM {table} "
            f"WHERE {where}"
        )
        params: list[Any] = [geometry_wkt]
        if kinds and "kind" in columns:
            sql += " AND kind = ANY(%s)"
            params.append(list(kinds))

        joined: list[str] = []
        if layer == "ways" and "way_id" in columns:
            sql, joined = self._with_way_inputs(sql)

        with self._conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

        names = [*selected, "wkb", *joined]
        return _to_geodataframe(_in_one_order(rows, names), names, spread=spread)

    def _with_way_inputs(self, sql: str) -> tuple[str, list[str]]:
        """The `ways` query, with the LTS inputs a region build merged beside OSM (M18).

        A surveyed speed (ADR 0053) and a conflated volume ride on the way they were merged
        onto, under the column names the build's `way_lts` pass also reads - so the scorer
        measures with the inputs the router's graph was built from. Freezing a fixture reads
        through here, so a frozen `ways` layer carries them too. The query is wrapped rather
        than rewritten, and only for a table that exists, so a database with neither runs
        exactly what it always did.
        """
        selects: list[str] = []
        joins: list[str] = []
        joined: list[str] = []
        if self._exists(SURVEY_TABLE):
            selects += [
                f's.speed_85_kph AS "{SURVEY_SPEED_COLUMN}"',
                f's.source AS "{SURVEY_SOURCE_COLUMN}"',
            ]
            joins.append(f"LEFT JOIN {SURVEY_TABLE} s ON s.way_id = q.way_id")
            joined += [SURVEY_SPEED_COLUMN, SURVEY_SOURCE_COLUMN]
        if self._exists(AADT_TABLE):
            selects.append(f'a.aadt AS "{AADT_CONFLATED_COLUMN}"')
            joins.append(f"LEFT JOIN {AADT_TABLE} a ON a.way_id = q.way_id")
            joined.append(AADT_CONFLATED_COLUMN)
            # A table from before posted speeds were stored (ADR 0088) has no such column.
            if self._has_column(AADT_TABLE, "speed_limit_kph"):
                selects.append(f'a.speed_limit_kph AS "{HPMS_SPEED_COLUMN}"')
                joined.append(HPMS_SPEED_COLUMN)
        if not joined:
            return sql, []
        return f"SELECT q.*, {', '.join(selects)} FROM ({sql}) q {' '.join(joins)}", joined

    # --- manifest -----------------------------------------------------------

    def vintage(self, layer: str) -> str | None:
        """Source vintage for the manifest's snapshot pins (scope 6.4).

        Read from `meta.layer_vintage`, which the loaders write at load time, so the
        manifest reports what the database actually holds rather than what a loader
        remembered to report. A region-specific row wins over a nationally loaded one,
        because the region build is the more recent and more specific statement.
        """
        if layer in self._vintages:
            return self._vintages[layer]
        table = self._tables.get(layer)
        if table is None:
            return None
        schema = table.partition(".")[0]
        if self._region is None:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT vintage FROM meta.layer_vintage WHERE layer_schema = %s "
                    "AND (%s::text IS NULL OR source = %s) "
                    "ORDER BY (region = '') ASC, loaded_at DESC LIMIT 1",
                    (schema, LAYER_SOURCES.get(layer), LAYER_SOURCES.get(layer)),
                )
                row = cur.fetchone()
            return None if row is None else str(row[0])
        return self._region_vintage(schema, LAYER_SOURCES.get(layer))

    def schema_vintage(self, schema: str) -> str | None:
        """This region's vintage for something built from the layers rather than one of them."""
        return self._region_vintage(schema)

    def _region_vintage(self, schema: str, only: str | None = None) -> str | None:
        """This region's vintage for a schema, or the national one, or `None` (M26.3).

        A region row wins over a national one, as before. What changed is that another
        region's row no longer answers: Kansas City has no GTFS feed, and the honest vintage
        for a layer nothing was loaded into is none at all. A region with several sources
        in one schema - two GTFS feeds - joins them with `+` in a stable order, because the
        layer holds both and a pin naming one would be a statement about half of it.
        """
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT region, source, vintage FROM meta.layer_vintage "
                "WHERE layer_schema = %s AND region IN (%s, '') "
                "AND (%s::text IS NULL OR source = %s) "
                "ORDER BY (region = '') ASC, source ASC, loaded_at DESC",
                (schema, self._region, only, only),
            )
            rows = cur.fetchall()
        own = [str(vintage) for region, _source, vintage in rows if region == self._region]
        if own:
            return "+".join(own)
        national = [str(vintage) for region, _source, vintage in rows if region == ""]
        return national[0] if national else None

    def load_of(self, layer: str) -> Load:
        """Which load of each of a layer's sources this region reads, or none where it has none.

        A vintage does not say: the same release loaded twice has one, and `loaded_at` is the day
        a kept file was fetched. The row itself does. Every loader writes it again in the
        commit that ends the load, and its `xmin` is the number of that transaction. Every
        database has it, whichever version of longrun loaded it.
        """
        table = self._tables.get(layer)
        if table is None or not self._exists(table):
            return {}
        schema, only = table.partition(".")[0], LAYER_SOURCES.get(layer)
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT source, region, vintage, extract(epoch FROM loaded_at), xmin::text "
                "FROM meta.layer_vintage WHERE (region IN (%s, '') OR %s) AND "
                "((layer_schema = %s AND (%s::text IS NULL OR source = %s)) "
                "OR layer_schema = ANY(%s)) ORDER BY source, region",
                (
                    self._region or "",
                    layer in WHOLE_STATE_LAYERS,
                    schema,
                    only,
                    only,
                    list(JOINED_SCHEMAS.get(layer, ())),
                ),
            )
            found: dict[str, list[Any]] = {}
            for source, *load in cur.fetchall():
                found.setdefault(str(source), []).extend(load)
            if layer == "transit_stops" and self._exists(f"{schema}.feeds"):
                # A feed two regions share is loaded for both by either.
                cur.execute(
                    "SELECT 'gtfs_' || feed, extract(epoch FROM loaded_at) "
                    f"FROM {schema}.feeds "
                    "WHERE 'gtfs_' || feed = ANY(%s)",
                    (list(found),),
                )
                for source, loaded_at in cur.fetchall():
                    found[source].append(loaded_at)
        return {source: stamp(*load) for source, load in found.items()}

    def source_vintage(self, layer: str, source: str) -> str | None:
        """One source's vintage within a layer's schema, whichever region loaded it.

        For a layer whose rows name their source - `transit_stops` carries `feed` - so a pin
        can say which feeds a frozen frame actually holds, rather than which ones its region
        loaded. A feed's version is the same whichever region loaded it.
        """
        table = self._tables.get(layer)
        if table is None:
            return None
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT vintage FROM meta.layer_vintage WHERE layer_schema = %s AND source = %s "
                "ORDER BY loaded_at DESC LIMIT 1",
                (table.partition(".")[0], source),
            )
            row = cur.fetchone()
        return None if row is None else str(row[0])

    def set_vintage(self, layer: str, vintage: str) -> None:
        self._vintages[layer] = vintage


def _in_one_order(rows: list[Any], names: Sequence[str]) -> list[Any]:
    """The rows by their way, or else by their shape, whichever order the server found them in.

    It has none of its own: four times the same question of Portland's ways came back in four
    orders. Whatever a scorer settles by the first of two that are equal, as what to call a road
    with two carriageways of two names, was another thing on the next run of the same plan.
    """
    key = itemgetter(names.index("way_id" if "way_id" in names else "wkb"))
    out: list[Any] = []
    for _, same in groupby(sorted(rows, key=key), key):
        # Two buildings on one outline, or two nodes in one place: by all they say.
        alike = list(same)
        out += alike if len(alike) == 1 else sorted(alike, key=repr)
    return out


def _to_geodataframe(rows: list[Any], columns: list[str], *, spread: bool = True) -> GeoDataFrame:
    """Build a WGS84 GeoDataFrame, expanding a `tags` column into flat columns when `spread`.

    `spread` is for a caller that writes a GeoPackage or compares with one. A live plan's rows
    are not (see the module's own note).
    """
    import geopandas as gpd
    from shapely import from_wkb

    if rows and not spread:
        data = dict(zip(columns, zip(*rows, strict=True), strict=True))
        shapes = from_wkb([None if wkb is None else bytes(wkb) for wkb in data.pop("wkb")])
        return gpd.GeoDataFrame(data, geometry=shapes, crs=f"EPSG:{WGS84}")

    records: list[dict[str, Any]] = []
    geometries: list[Any] = []

    for row in rows:
        record = dict(zip(columns, row, strict=True))
        wkb = record.pop("wkb")
        geometries.append(None if wkb is None else from_wkb(bytes(wkb)))
        tags = record.pop(TAGS_COLUMN, None)
        if isinstance(tags, dict):
            # A real column wins over a tag of the same name: `way_id` is the join key,
            # and a stray `tags->>'way_id'` must not be able to displace it.
            record = {**tags, **record}
        records.append(record)

    if not records:
        empty = [c for c in columns if c != "wkb"]
        return gpd.GeoDataFrame({c: [] for c in empty}, geometry=[], crs=f"EPSG:{WGS84}")
    return gpd.GeoDataFrame(records, geometry=geometries, crs=f"EPSG:{WGS84}")


def dsn_from_env(env: Mapping[str, str] | None = None) -> str:
    """The database to connect to, from the environment or the development default."""
    source = os.environ if env is None else env
    return source.get(DSN_ENV_VAR, "").strip() or DEFAULT_DSN


def why_not_connected(dsn: str, exc: Exception) -> str:
    """Why there is no connection to `dsn`, with no password in it.

    An address that does not parse is quoted by psycopg, and one with an `@` in its password is
    split there: the rest of the password is taken for the host, and the host is named.
    """
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    unread = f"its address does not parse (`{DSN_ENV_VAR}`, or `--dsn`)"
    try:
        parts = conninfo_to_dict(dsn)
    except psycopg.Error:
        return unread
    if "@" in str(parts.get("host") or "") or isinstance(exc, UnicodeError):
        return unread
    said = (str(exc).strip().splitlines() or [type(exc).__name__])[0]
    if isinstance(exc, psycopg.errors.ConnectionTimeout) and parts.get("host"):
        said = f"{parts['host']}: {said}"  # which it does not say itself
    password = str(parts.get("password") or "")
    # One that is the user's name too, as the default's is, hides nothing.
    return said if password in ("", parts.get("user")) else said.replace(password, "...")


__all__ = [
    "DEFAULT_DSN",
    "DEFAULT_LAYER_TABLES",
    "DSN_ENV_VAR",
    "PostGISLayerStore",
    "dsn_from_env",
    "why_not_connected",
]
