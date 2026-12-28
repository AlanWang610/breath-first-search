"""Overture Places: food, toilets and urgent care beside OSM's own (scope 5, 7.5, ADR 0078).

Scope 5 names two sources for "water, toilets, food, urgent care" - OSM amenities and
Overture Places - and until M33 only the first was read. The two are good at different
things. OSM knows taps and public toilets, which are street furniture somebody walked past.
Overture is assembled from business listings, so it knows shops, cafes and clinics, and has
almost nothing to say about water: central Kansas City held 35,286 places on 2026-12-24, and
one public restroom among them, at confidence 0.05.

**Loaded per region**, like the buildings (`overture.py`, ADR 0088): a city's services are a
few thousand points, and reading them costs one bounding-box scan of the Parquet.

**What is left out, and why.**

* `public_fountain`. Overture's are the decorative kind - Kansas City's are its monuments -
  and `services.category_of` refuses OSM's for the same reason.
* A place whose `operating_status` says it is closed, permanently or for now. The scan
  above held 885 of them.
* A place below `MIN_CONFIDENCE`. Overture's number is its own estimate that the place
  exists, and a shop that is not there is worse than one nobody mentioned.
* The generic `emergency_or_urgent_care_facility`. In practice it holds individual
  physicians by name; only the categories that name a facility are read.

**No opening hours.** The schema has no column for them (read 2026-12-24), so every place
here arrives with hours unknown. `resupply_schedule` counts it, says "hours not on the map" of it
and not that it is open, and gives the longest wait for food without such places (ADR 0153).

Ingest, like `osm.py`: nothing in `core/` imports this, and duckdb is in the `ingest` extra.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from longrun.core.data.ddl import EmptyAnswer
from longrun.core.data.overture import DEFAULT_RELEASE, S3_ROOT, connect, latest_release

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable, Iterable

    from longrun.core.models.geometry import BBox

WGS84 = 4326

DEFAULT_SCHEMA = "overture"
TABLE = "places"

PLACES_PATH = "theme=places/type=place/*"

#: Overture's own estimate that the place exists. Below it a listing is as likely to be a
#: duplicate, a home address or a shop that moved.
MIN_CONFIDENCE = 0.7

#: Overture `taxonomy.primary` -> the `kind` `services.SERVICE_CATEGORIES` matches on.
#:
#: Written in OSM's words where OSM has one, so a scorer reads one vocabulary whichever
#: source a point came from. `gas_station` is a convenience store to a runner: water, food
#: and usually a toilet, at the kind of road where nothing else is.
KIND_OF: dict[str, str] = {
    "public_restroom": "toilets",
    "convenience_store": "convenience",
    "gas_station": "convenience",
    "grocery_store": "supermarket",
    "supermarket": "supermarket",
    "organic_grocery_store": "supermarket",
    "international_grocery_store": "supermarket",
    "asian_grocery_store": "supermarket",
    "cafe": "cafe",
    "coffee_shop": "cafe",
    "delicatessen": "deli",
    "fast_food_restaurant": "fast_food",
    "urgent_care_clinic": "urgent_care",
    "walk_in_clinic": "urgent_care",
    "emergency_department": "emergency_department",
}


@dataclass(frozen=True)
class PlaceRow:
    """One place bound for `overture.places`."""

    place_id: str
    kind: str
    lon: float
    lat: float
    tags: dict[str, Any]


def places_query(bbox: BBox, release: str = DEFAULT_RELEASE) -> str:
    """The duckdb SQL that pulls one region's service places out of Overture.

    Filtered on the published `bbox` struct for the reason `buildings_query` gives. The
    category and status tests are here rather than after the read, because nine places in
    ten are neither food, toilet nor clinic.
    """
    wanted = ", ".join(f"'{name}'" for name in sorted(KIND_OF))
    return f"""
        SELECT id, taxonomy."primary", names."primary", confidence, operating_status,
               ST_X(geometry), ST_Y(geometry),
               list_distinct(list_transform(sources, s -> s.dataset))
        FROM read_parquet('{S3_ROOT}/{release}/{PLACES_PATH}', hive_partitioning = 1)
        WHERE bbox.xmin BETWEEN {bbox.min_lon} AND {bbox.max_lon}
          AND bbox.ymin BETWEEN {bbox.min_lat} AND {bbox.max_lat}
          AND taxonomy."primary" IN ({wanted})
    """


def to_rows(records: Iterable[tuple[Any, ...]]) -> list[PlaceRow]:
    """Query rows as places, less the closed and the doubtful."""
    out: list[PlaceRow] = []
    for place_id, category, label, confidence, status, lon, lat, datasets in records:
        kind = KIND_OF.get(str(category or ""))
        if kind is None or lon is None or lat is None:
            continue
        if str(status or "").endswith("closed") or float(confidence or 0.0) < MIN_CONFIDENCE:
            continue
        tags: dict[str, Any] = {
            "category": str(category),
            "confidence": round(float(confidence), 3),
            "datasets": ";".join(sorted(str(d) for d in datasets or ())),
        }
        if label:
            tags["name"] = str(label)
        out.append(
            PlaceRow(place_id=str(place_id), kind=kind, lon=float(lon), lat=float(lat), tags=tags)
        )
    return out


def create_statements(schema: str = DEFAULT_SCHEMA) -> list[str]:
    """DDL for the places table, idempotent, in the shape `PostGISLayerStore` reads."""
    return [
        f"CREATE SCHEMA IF NOT EXISTS {schema}",
        f"CREATE TABLE IF NOT EXISTS {schema}.{TABLE} "
        f"(place_id text PRIMARY KEY, kind text NOT NULL, release text NOT NULL, "
        f"tags jsonb NOT NULL, geom geometry(Point, {WGS84}) NOT NULL)",
        f"CREATE INDEX IF NOT EXISTS {TABLE}_geom_idx ON {schema}.{TABLE} USING GIST (geom)",
        f"CREATE INDEX IF NOT EXISTS {TABLE}_kind_idx ON {schema}.{TABLE} (kind)",
    ]


def read_places(bbox: BBox, release: str) -> list[PlaceRow]:
    """One region's service places, over the network."""
    connection = connect()
    try:
        return to_rows(connection.execute(places_query(bbox, release)).fetchall())
    finally:
        connection.close()


def load_places(
    connection: Any,
    region: str,
    bbox: BBox,
    *,
    release: str | None = None,
    schema: str = DEFAULT_SCHEMA,
    reader: Callable[[BBox, str], list[PlaceRow]] = read_places,
) -> int:
    """Load a region's service places into `<schema>.places`. Returns how many.

    Replaces what the region's box held: a place absent from the new release has closed,
    and an upsert alone would keep a shop on the map for ever. An answer of nothing replaces
    nothing and dates nothing (ADR 0088): no region has no cafe, so it is a read that failed.
    """
    release = release or latest_release()
    rows = reader(bbox, release)
    if not rows:
        raise EmptyAnswer(f"Overture's {release} release has no place in {region}'s box")
    with connection.cursor() as cursor:
        for statement in create_statements(schema):
            cursor.execute(statement)
        cursor.execute(
            f"DELETE FROM {schema}.{TABLE} WHERE geom && ST_MakeEnvelope(%s, %s, %s, %s, {WGS84})",
            (bbox.min_lon, bbox.min_lat, bbox.max_lon, bbox.max_lat),
        )
        cursor.executemany(
            f"INSERT INTO {schema}.{TABLE} (place_id, kind, release, tags, geom) "
            f"VALUES (%s, %s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), {WGS84})) "
            "ON CONFLICT (place_id) DO UPDATE SET kind = EXCLUDED.kind, "
            "release = EXCLUDED.release, tags = EXCLUDED.tags, geom = EXCLUDED.geom",
            [(r.place_id, r.kind, release, json.dumps(r.tags), r.lon, r.lat) for r in rows],
        )
        cursor.execute(
            "INSERT INTO meta.layer_vintage (layer_schema, source, region, vintage, source_url) "
            "VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (layer_schema, source, region) DO UPDATE SET "
            "vintage = EXCLUDED.vintage, source_url = EXCLUDED.source_url, loaded_at = now()",
            (
                schema,
                "overture_places",
                region,
                f"overture-places-{release}",
                f"{S3_ROOT}/{release}/theme=places",
            ),
        )
    connection.commit()
    return len(rows)


__all__ = [
    "DEFAULT_SCHEMA",
    "KIND_OF",
    "MIN_CONFIDENCE",
    "PLACES_PATH",
    "TABLE",
    "PlaceRow",
    "create_statements",
    "load_places",
    "places_query",
    "read_places",
    "to_rows",
]
