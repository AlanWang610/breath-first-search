"""Building footprints and heights from Overture, over S3 (scope 5, 13).

Overture publishes GeoParquet on a public S3 bucket, partitioned by theme. duckdb's spatial
extension reads it directly with a bounding-box filter, so a corridor's buildings come back
without staging a national extract — which is what makes building heights reachable in M2
at all, well before the scope 13 region build exists.

Two ways in. A region build loads its box into `overture.buildings` (`load_buildings`, ADR
0088), and an ad-hoc corridor can still be frozen straight to a GeoPackage.

**Nothing in `core/` imports this.** It is ingest: `dsm.py` reads buildings through
`LayerStore.polygons_intersecting`. Two reasons that
separation is not fussiness. `conftest._block_network` fails any non-`network` test that
opens an off-host socket, so a `dsm.py` that reached S3 would make every golden route
scoring `sun_exposure` unrunnable in CI. And duckdb lives in the `ingest` extra, while
`core/` has to import on a bare `uv sync`.

So this module writes a table or a GeoPackage, a store reads it, and the DSM never knows S3
exists.
"""

from __future__ import annotations

import collections
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from longrun.core.data.ddl import EmptyAnswer

if TYPE_CHECKING:  # pragma: no cover
    from pathlib import Path

    from longrun.core.models.geometry import BBox

S3_ROOT = "s3://overturemaps-us-west-2/release"

#: Where the bucket answers a plain listing, which says which releases it still holds.
LISTING_URL = "https://overturemaps-us-west-2.s3.us-west-2.amazonaws.com/"

#: The `meta.layer_vintage` prefix. The release a region holds is recorded, not assumed.
VINTAGE_PREFIX = "overture-"

#: The release a query names when nobody gives it one. A load never uses it: Overture keeps
#: about two releases, some sixty days, so a constant is a build that works for two months
#: and a refresh that renews nothing. `latest_release` is what a region loads (ADR 0088).
DEFAULT_RELEASE = "2026-12-16.0"

#: Overture's buildings theme. `height` is metres above ground where present, and it is
#: frequently absent — `dsm.building_height_m` is what decides what to do about that.
BUILDINGS_PATH = "theme=buildings/type=building/*"

#: Columns worth carrying into a fixture. Everything else in the schema is provenance and
#: naming that a shade calculation has no use for, and a corridor of downtown buildings is
#: large enough that the difference matters.
COLUMNS = ("id", "height", "num_floors", "geometry")

#: Rows taken from duckdb at a time, so memory is a property of this and not of the region.
BATCH_ROWS = 50_000


#: What the plan sheet credits the buildings theme under. It contains OSM's buildings, so the
#: whole theme is ODbL, and Esri's rows in it are CC BY. Every record names its own, which
#: `load_buildings` tallies.
BUILDINGS_LICENCES = frozenset({"ODbL-1.0", "CC-BY-4.0"})

#: What asks for no credit: the public domain, and the two licences that give a work to it.
UNCREDITED_LICENCES = frozenset({"LicenseRef-Public-Domain-US", "CC0-1.0", "PDDL-1.0"})


@dataclass
class BuildingsLoad:
    """What a region's load brought in, and under what (scope 14: "check per theme at
    ingest; record in manifest")."""

    count: int = 0
    licences: collections.Counter[str] = field(default_factory=collections.Counter)

    def licence_line(self) -> str:
        """The licences found, and a warning when the plan sheet's credit does not cover one."""
        found = ", ".join(f"{name} {n:,}" for name, n in self.licences.most_common())
        other = sorted(set(self.licences) - BUILDINGS_LICENCES - UNCREDITED_LICENCES)
        warning = f"; NOT COVERED by the sheet's credit: {', '.join(other)}" if other else ""
        return f"overture buildings licence: {found or 'none stated'}{warning}"


def releases_in(listing: str) -> list[str]:
    """Release names out of an S3 listing, oldest first."""
    import re

    return sorted(re.findall(r"<Prefix>release/(\d{4}-\d{2}-\d{2}\.\d+)/</Prefix>", listing))


def available_releases(timeout_s: float = 60.0) -> list[str]:
    """The releases the bucket holds now, oldest first."""
    import httpx

    response = httpx.get(
        LISTING_URL,
        params={"list-type": "2", "prefix": "release/", "delimiter": "/"},
        timeout=timeout_s,
    )
    response.raise_for_status()
    return releases_in(response.text)


def resolve_release(wanted: str = DEFAULT_RELEASE, available: list[str] | None = None) -> str:
    """`wanted` if it is still published, and otherwise the newest release that is."""
    held = available_releases() if available is None else available
    if not held:
        raise RuntimeError("the Overture bucket lists no releases")
    return wanted if wanted in held else held[-1]


def latest_release() -> str:
    """The newest release Overture publishes, which is the one a region loads.

    What scope 6.4 asks for is that a plan records its vintage, and each loader writes the
    release it read into `meta.layer_vintage`.
    """
    return resolve_release("")


def connect() -> Any:
    """A duckdb connection that can read Overture. Needs the `ingest` extra."""
    import duckdb

    connection = duckdb.connect()
    connection.execute("INSTALL spatial; LOAD spatial;")
    connection.execute("INSTALL httpfs; LOAD httpfs;")
    connection.execute("SET s3_region='us-west-2';")
    return connection


def buildings_query(bbox: BBox, release: str = DEFAULT_RELEASE) -> str:
    """The duckdb SQL that pulls one corridor's buildings out of Overture.

    Filtered on the published `bbox` struct rather than on the geometry, because that is
    what the Parquet row groups are ordered by: a spatial predicate over the geometry
    column would read the whole theme to answer a question about one city.
    """
    columns = ", ".join(c for c in COLUMNS if c != "geometry")
    return f"""
        SELECT {columns}, ST_AsWKB(geometry) AS wkb,
               list_distinct(list_transform(sources, s -> s.license)) AS licences
        FROM read_parquet('{S3_ROOT}/{release}/{BUILDINGS_PATH}', filename = true,
                          hive_partitioning = 1)
        WHERE bbox.xmin BETWEEN {bbox.min_lon} AND {bbox.max_lon}
          AND bbox.ymin BETWEEN {bbox.min_lat} AND {bbox.max_lat}
    """


def fetch_buildings(bbox: BBox, release: str | None = None) -> Any:
    """A GeoDataFrame of building footprints with heights, in WGS84.

    Needs the `ingest` extra (duckdb) and the network. `network`-marked wherever it is
    exercised.
    """
    import geopandas as gpd
    from shapely import from_wkb

    release = release or latest_release()
    connection = connect()
    rows = connection.execute(buildings_query(bbox, release)).fetchall()
    names = [c for c in COLUMNS if c != "geometry"]

    records = [dict(zip(names, row[: len(names)], strict=True)) for row in rows]
    geometries = [from_wkb(bytes(row[len(names)])) for row in rows]
    connection.close()

    if not records:
        return gpd.GeoDataFrame({name: [] for name in names}, geometry=[], crs="EPSG:4326")
    return gpd.GeoDataFrame(records, geometry=geometries, crs="EPSG:4326")


def load_buildings(
    connection: Any,
    region: str,
    bbox: BBox,
    *,
    release: str | None = None,
    schema: str = "overture",
) -> BuildingsLoad:
    """Load a region's buildings into `overture.buildings` (scope 5, 13 step 2).

    Streamed from duckdb into `COPY` in batches, never held as a frame: the Bay Area is
    millions of footprints. PostGIS makes each one a flat MultiPolygon on insert, which is
    work it does faster than shapely. Buildings the release no longer has are removed from
    the box, for the reason `load_frame(replaces=...)` gives.
    """
    release = release or latest_release()
    table = f"{schema}.buildings"
    source = connect()
    result = source.execute(buildings_query(bbox, release))
    with connection.cursor() as cursor:
        cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        cursor.execute(
            f"CREATE TABLE IF NOT EXISTS {table} (id text PRIMARY KEY, height real, "
            "num_floors integer, geom geometry(MultiPolygon, 4326) NOT NULL)"
        )
        cursor.execute(
            f"CREATE INDEX IF NOT EXISTS buildings_geom_idx ON {table} USING GIST (geom)"
        )
        cursor.execute("DROP TABLE IF EXISTS pg_temp.stage_buildings")
        cursor.execute(
            "CREATE TEMP TABLE stage_buildings "
            "(id text, height real, num_floors integer, wkb bytea)"
        )
        loaded = BuildingsLoad()
        with cursor.copy(
            "COPY pg_temp.stage_buildings (id, height, num_floors, wkb) FROM STDIN"
        ) as copy:
            while rows := result.fetchmany(BATCH_ROWS):
                for row in rows:
                    copy.write_row((row[0], row[1], row[2], bytes(row[3])))
                    loaded.licences.update(row[4] or ["not stated"])
                loaded.count += len(rows)
        source.close()
        if not loaded.count:
            raise EmptyAnswer(f"Overture's {release} release has no building in {region}'s box")
        cursor.execute(
            f"INSERT INTO {table} (id, height, num_floors, geom) "
            "SELECT id, height, num_floors, geom FROM (SELECT DISTINCT ON (id) id, height, "
            "num_floors, ST_Multi(ST_Force2D(ST_GeomFromWKB(wkb, 4326))) AS geom "
            "FROM pg_temp.stage_buildings ORDER BY id) s "
            "WHERE GeometryType(geom) = 'MULTIPOLYGON' "
            "ON CONFLICT (id) DO UPDATE SET height = EXCLUDED.height, "
            "num_floors = EXCLUDED.num_floors, geom = EXCLUDED.geom"
        )
        cursor.execute("CREATE INDEX ON pg_temp.stage_buildings (id)")
        cursor.execute(
            # The rule the query selects by: the south-west corner is in the box.
            f"DELETE FROM {table} t WHERE t.geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326) "
            "AND ST_XMin(t.geom) BETWEEN %s AND %s AND ST_YMin(t.geom) BETWEEN %s AND %s "
            "AND NOT EXISTS (SELECT 1 FROM pg_temp.stage_buildings s WHERE s.id = t.id)",
            (
                *(bbox.min_lon, bbox.min_lat, bbox.max_lon, bbox.max_lat),
                *(bbox.min_lon, bbox.max_lon, bbox.min_lat, bbox.max_lat),
            ),
        )
        cursor.execute("DROP TABLE IF EXISTS pg_temp.stage_buildings")
        cursor.execute(
            "INSERT INTO meta.layer_vintage (layer_schema, source, region, vintage, source_url) "
            "VALUES (%s, 'overture_buildings', %s, %s, %s) "
            "ON CONFLICT (layer_schema, source, region) DO UPDATE SET "
            "vintage = EXCLUDED.vintage, source_url = EXCLUDED.source_url, loaded_at = now()",
            (schema, region, f"{VINTAGE_PREFIX}{release}", f"{S3_ROOT}/{release}/theme=buildings"),
        )
    connection.commit()
    return loaded


def freeze_buildings(bbox: BBox, path: Path, release: str | None = None) -> int:
    """Write a corridor's buildings to a GeoPackage a `FileLayerStore` can serve."""
    frame = fetch_buildings(bbox, release)
    if path.exists():
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_file(path, driver="GPKG")
    return len(frame)


__all__ = [
    "BUILDINGS_LICENCES",
    "BUILDINGS_PATH",
    "COLUMNS",
    "DEFAULT_RELEASE",
    "LISTING_URL",
    "S3_ROOT",
    "UNCREDITED_LICENCES",
    "BuildingsLoad",
    "available_releases",
    "buildings_query",
    "connect",
    "fetch_buildings",
    "freeze_buildings",
    "latest_release",
    "load_buildings",
    "releases_in",
    "resolve_release",
]
