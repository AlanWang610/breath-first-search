"""A region from a polygon: everything a spec declares by hand, derived (M30, scope 13).

Scope 13 says `build_region(polygon)`. Until M30 the polygon was the smallest of the inputs
a person prepared: a spec written by hand, an OSM extract found on Geofabrik and clipped by
a separate script, HUC4 codes the spec said "a region author already knows", GTFS zips
downloaded one by one, and a port picked in `routers.yaml`. Each of those has a national
source that can answer it:

* **the OSM extract** - Geofabrik's `index-v1.json`, which carries every extract's boundary.
  The cover of least total area, in at most `MOST_PARTS` extracts, is chosen: a region inside
  one state reads that state, and one straddling a state line reads the two states, clipped
  each and merged - not the sub-region that holds both, which for Portland-Vancouver is
  `us-west` at 3.45 GB against Oregon and Washington's 624 MB together.
* **HUC4** - the USGS Watershed Boundary Dataset's map service, asked which four-digit
  basins the polygon's box touches. The Kansas City spec was hand-written with two; the
  service names three (1024 Missouri-Nishnabotna clips the north edge).
* **GTFS** - the Mobility Database catalog, filtered to active feeds whose stated box meets
  the region's. A feed whose box spans many times the region's (Amtrak, Megabus) is an
  intercity operator, reported and left out - its stops inside the region are a sliver of a
  national timetable, and loading the whole of it is a different decision.
* **the port and heap** - the next free pair in `routers.yaml`, and a heap sized by the
  clipped extract.

What none of them can answer is said rather than guessed: the FCC's current coverage files
arrive by hand (a plan reads its 2021 map without them, ADR 0076), and a GTFS feed's licence is
recorded as the catalog states it with **no `redistribution` line**, because ADR 0066 makes
that a grant a person makes by name.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

GEOFABRIK_INDEX = "https://download.geofabrik.de/index-v1.json"
WBD_HUC4_QUERY = "https://hydro.nationalmap.gov/arcgis/rest/services/wbd/MapServer/2/query"
MDB_CATALOG = "https://files.mobilitydatabase.org/feeds_v2.csv"

#: A feed whose stated box is this many times the region's box is treated as intercity.
NATIONAL_RATIO = 25.0

#: And it must also be this big, in square degrees. The ratio alone calls every city's own
#: system intercity when the region is a small part of the city: over Boston's first 0.012 square
#: degrees it left out the MBTA, whose box is 1.9. The smallest true intercity box in the
#: catalog's Oregon rows is 2.4 and a state's is ten, so a few bus lines get in and no city's
#: transit is left out.
INTERCITY_AREA = 4.0

#: The most extracts a region is read from. Three meets a corner where three states touch;
#: past that the one enclosing sub-region is the saner download.
MOST_PARTS = 3

#: Heap by the clipped extract's size in MB. Not by area, which was tried and does not
#: predict it: the Ozarks' box is 0.14 square degrees and serves on 1g, Boston's first was 0.012 and
#: needed 2g, because what costs memory is ways, and it had 45 times the Ozarks' ways in a
#: twelfth of the area. The Bay Area's 233 MB extract is the one known large point (6g).
_HEAPS = ((10.0, "1g"), (100.0, "2g"), (200.0, "4g"))
_LARGEST_HEAP = "6g"
#: Before an extract is clipped there is nothing to size by; this is what most regions use.
UNSIZED_HEAP = "2g"


@dataclass(frozen=True)
class Extract:
    """One Geofabrik extract: what it is called, where its pbf is, and how big its boundary is."""

    id: str
    url: str
    area: float

    @property
    def md5_url(self) -> str:
        return f"{self.url}.md5"

    @property
    def filename(self) -> str:
        return self.url.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class Basin:
    huc4: str
    name: str


@dataclass(frozen=True)
class Feed:
    """A GTFS feed the catalog places in the region."""

    key: str
    provider: str
    url: str
    mdb_id: str
    licence_url: str | None = None
    #: The catalog's own copy of the zip, for when the agency's address is dead.
    mirror_url: str | None = None


@dataclass
class Derived:
    """Everything `region-init` worked out, and what it left out with the reason."""

    name: str
    bounds: tuple[float, float, float, float]
    extracts: list[Extract]
    basins: list[Basin]
    feeds: list[Feed]
    port: int
    xmx: str
    notes: list[str] = field(default_factory=list)


def outside_us(shape: Any, index: Mapping[str, Any]) -> bool:
    """Whether less than half of a polygon is in the states Geofabrik publishes.

    The terrain, basins, traffic counts, parks and boundaries are all federal, so a region
    anywhere else would be derived without a word and then fail at the terrain step.
    """
    from shapely import unary_union
    from shapely.geometry import shape as to_shape

    states = [
        boundary
        for feature in index.get("features", [])
        if "us" in str((feature.get("properties") or {}).get("id")).split("/")[:-1]
        and feature.get("geometry")
        and (boundary := to_shape(feature["geometry"])).intersects(shape)
    ]
    inside = unary_union(states).intersection(shape).area if states else 0.0
    return bool(inside < shape.area / 2)


def choose_extracts(
    shape: Any, index: Mapping[str, Any], *, most: int = MOST_PARTS
) -> list[Extract]:
    """The Geofabrik extracts to read the region from: the cover of least total area.

    A single extract that contains the polygon is a cover of one, so a region inside a state
    gets that state. A region across a state line gets the states, because the smallest
    *single* extract holding both is a multi-state sub-region several times their size -
    Kansas City's is `us-midwest`, 2.3 GB, to read a box forty kilometres wide. Area stands
    in for download size, which the index does not carry. Geofabrik's boundaries overlap a
    little at their edges, so adjacent states' union covers the line between them.

    Empty when nothing in `most` extracts covers it.
    """
    from itertools import combinations

    from shapely import unary_union
    from shapely.geometry import shape as to_shape

    touching: list[tuple[Extract, Any]] = []
    for feature in index.get("features", []):
        props = feature.get("properties") or {}
        url = (props.get("urls") or {}).get("pbf")
        geometry = feature.get("geometry")
        if not url or not geometry:
            continue
        boundary = to_shape(geometry)
        if not boundary.intersects(shape):
            continue
        touching.append(
            (Extract(id=str(props.get("id")), url=str(url), area=float(boundary.area)), boundary)
        )

    best: tuple[float, list[Extract]] | None = None
    for size in range(1, most + 1):
        for combo in combinations(touching, size):
            total = sum(extract.area for extract, _ in combo)
            if best is not None and total >= best[0]:
                continue
            if unary_union([boundary for _, boundary in combo]).contains(shape):
                best = (total, sorted((extract for extract, _ in combo), key=lambda e: e.id))
    return best[1] if best else []


def wbd_params(bounds: tuple[float, float, float, float]) -> dict[str, str]:
    minx, miny, maxx, maxy = bounds
    return {
        "geometry": f"{minx},{miny},{maxx},{maxy}",
        "geometryType": "esriGeometryEnvelope",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "huc4,name",
        "returnGeometry": "false",
        "f": "json",
    }


def basins_from_wbd(payload: Mapping[str, Any]) -> list[Basin]:
    """HUC4 basins from a WBD query answer, sorted by code."""
    if "error" in payload:
        raise ValueError(f"the WBD service answered with an error: {payload['error']}")
    found = {
        str(f["attributes"]["huc4"]): str(f["attributes"].get("name") or "")
        for f in payload.get("features", [])
        if f.get("attributes", {}).get("huc4")
    }
    return [Basin(huc4=code, name=found[code]) for code in sorted(found)]


def _float(row: Mapping[str, str], key: str) -> float | None:
    try:
        return float(row.get(key) or "")
    except ValueError:
        return None


def feeds_from_catalog(
    rows: Iterable[Mapping[str, str]],
    bounds: tuple[float, float, float, float],
    *,
    ratio: float = NATIONAL_RATIO,
) -> tuple[list[Feed], list[str]]:
    """Active GTFS feeds whose box meets the region's, and a note for each one left out."""
    minx, miny, maxx, maxy = bounds
    region_area = max((maxx - minx) * (maxy - miny), 1e-9)
    kept: list[Feed] = []
    dropped: list[str] = []
    keys: set[str] = set()
    for row in rows:
        if row.get("data_type") != "gtfs" or not row.get("urls.direct_download"):
            continue
        box = [
            _float(row, f"location.bounding_box.{edge}")
            for edge in (
                "minimum_longitude",
                "minimum_latitude",
                "maximum_longitude",
                "maximum_latitude",
            )
        ]
        if any(v is None for v in box):
            continue
        fminx, fminy, fmaxx, fmaxy = (float(v) for v in box)  # type: ignore[arg-type]
        if fmaxx < minx or fminx > maxx or fmaxy < miny or fminy > maxy:
            continue
        provider = (row.get("provider") or "").strip()
        status = (row.get("status") or "").strip() or "unstated"
        if status != "active":
            dropped.append(f"{provider} (mdb-{row.get('id')}): status {status}")
            continue
        area = (fmaxx - fminx) * (fmaxy - fminy)
        spans = area / region_area
        if spans > ratio and area > INTERCITY_AREA:
            dropped.append(
                f"{provider} (mdb-{row.get('id')}): its box is {spans:,.0f}x the region's - "
                "an intercity operator, not loaded"
            )
            continue
        key = _slug(provider) or f"mdb-{row.get('id')}"
        if key in keys:
            key = f"{key}-{row.get('id')}"
        keys.add(key)
        kept.append(
            Feed(
                key=key,
                provider=provider,
                url=str(row["urls.direct_download"]),
                mdb_id=str(row.get("id")),
                licence_url=(row.get("urls.license") or "").strip() or None,
                mirror_url=(row.get("urls.latest") or "").strip() or None,
            )
        )
    return kept, dropped


def read_catalog(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def next_port(ports: Iterable[int], *, first: int = 8989) -> int:
    """Two past the highest port in use: the admin connector takes `port + 1` (ADR 0026)."""
    used = list(ports)
    return max(used) + 2 if used else first


def heap_for(extract_mb: float | None) -> str:
    """A heap for a graph built from an extract of this size, or the usual one unsized."""
    if extract_mb is None:
        return UNSIZED_HEAP
    for ceiling, heap in _HEAPS:
        if extract_mb < ceiling:
            return heap
    return _LARGEST_HEAP


def _slug(text: str) -> str:
    """A feed key: the provider's leading words, lower case. `Kansas City Area ... (KCATA)`
    becomes `kcata` when it names an acronym, which is what a person would have typed."""
    acronym = re.search(r"\(([A-Za-z0-9-]{2,12})\)", text)
    if acronym:
        return acronym.group(1).lower()
    words = re.findall(r"[a-z0-9]+", text.lower())
    return "-".join(words[:3])


def quoted(text: str) -> str:
    """`text` as a YAML string whatever it spells: bare `on` and `no` load as booleans, and
    `511` as a number. A JSON string is a YAML one."""
    return json.dumps(text)


def render_spec(derived: Derived, *, polygon_file: str, on: date) -> str:
    """The region spec, with where each derived line came from beside it."""
    lines = [
        f"# {derived.name}: written by `longrun region-init` on {on.isoformat()} (M30).",
        "#",
        "# Every value below was derived from the polygon. Edit freely - a hand edit is how a",
        "# person overrules a derivation, and the build reads only this file.",
        "",
        f"name: {quoted(derived.name)}",
        f"polygon: {polygon_file}",
        "",
    ]
    if derived.extracts:
        minx, miny, maxx, maxy = derived.bounds
        ids = " + ".join(f"`{extract.id}`" for extract in derived.extracts)
        lines += [
            f"# Clipped from Geofabrik's {ids}, the least-area cover of the polygon"
            + (", each clipped and then merged:" if len(derived.extracts) > 1 else ":"),
            *(f"#   {extract.url}" for extract in derived.extracts),
            f"#   bbox {minx},{miny},{maxx},{maxy}",
            f"osm_extract: ../../data/osm/{derived.name}.osm.pbf",
            "osm_sources:",
            *(f"  - {extract.url}" for extract in derived.extracts),
        ]
    else:
        lines += [
            f"# No {MOST_PARTS} or fewer Geofabrik extracts cover this polygon; clip one by hand."
        ]
    lines += ["", "# From the USGS Watershed Boundary Dataset, four-digit basins the box meets:"]
    if derived.basins:
        lines += ["huc4:"]
        lines += [f'  - "{b.huc4}"  # {b.name}' for b in derived.basins]
    else:
        lines += ["huc4: []"]
    lines += [
        "",
        "# From the Mobility Database catalog: active feeds whose box meets the region's.",
        "# `redistribution` is absent on purpose - committing a slice is a grant a person",
        "# makes by name (ADR 0066). Loading a feed locally needs no grant.",
    ]
    if derived.feeds:
        lines += ["gtfs:"]
        for feed in derived.feeds:
            lines += [
                f"  {quoted(feed.key)}:  # {feed.provider}, mdb-{feed.mdb_id}",
                f"    path: ../../data/gtfs/{derived.name}/{feed.key}.zip",
                f"    url: {feed.url}",
            ]
            if feed.mirror_url:
                lines += [f"    mirror_url: {feed.mirror_url}"]
            if feed.licence_url:
                lines += [f"    licence_url: {feed.licence_url}"]
    else:
        lines += ["gtfs: {}"]
    if derived.notes:
        lines += ["", "# Left out, and why:"]
        lines += [f"#   - {' '.join(note.split())}" for note in derived.notes]
    lines += [
        "",
        "# Cell coverage is the FCC's 2021 LTE map unless `cell_coverage` names a newer file",
        "# (deploy/README.md, ADR 0076).",
        "",
    ]
    return "\n".join(lines)


__all__ = [
    "GEOFABRIK_INDEX",
    "MDB_CATALOG",
    "MOST_PARTS",
    "WBD_HUC4_QUERY",
    "Basin",
    "Derived",
    "Extract",
    "Feed",
    "basins_from_wbd",
    "choose_extracts",
    "feeds_from_catalog",
    "heap_for",
    "next_port",
    "quoted",
    "read_catalog",
    "render_spec",
    "wbd_params",
]
