"""HPMS traffic volumes, conflated onto OSM ways at region build (M31; amends ADR 0012).

ADR 0012 closed risk R2 by its fallback because, on 2026-09-10, **no unauthenticated
endpoint served HPMS**: the FHWA shapefiles were 404 and every `geo.dot.gov` service it found
answered "Token Required". Re-checked 2026-12-18 for M31, the national `HPMS_Public_Release`
service still asks for a token - but the same server now lists **`Hosted/HPMS_FULL_<ST>_<year>`
for every state and every year 2020-2025, and those answer without one**: polylines with
`aadt`, `f_system`, `through_lanes`, `speed_limit` and `route_name`, 2,000 records a page.
Kansas City's box alone holds 13,673 Missouri sections with a volume.

Everything downstream was already waiting. `regions/lts.py` left-joins `osm.way_aadt` when it
exists, `PostGISLayerStore` carries it onto the plan-time `ways` layer as `aadt_conflated`,
and `aadt_of` reads that first (ADR 0025's forward hazard, closed in M18). Nothing had ever
written the table. This writes it.

**Matching is `speed_surveys`' rules** (ADR 0053), because the problem is the same one - a
line with a number onto the ways it describes: within `MATCH_DISTANCE_M` for at least
`MIN_OVERLAP` of the shorter line, and within `MATCH_BEARING_DEG` of each other. Names are a
tie-breaker and not a gate here, unlike surveys: HPMS writes `US-71` and `W 20TH ST`, OSM
writes `ref=US 71` and `West 20th Street`, and a gate that refused every spelling difference
would refuse the arterials HPMS exists to describe. Where several sections claim a way, the
longest overlap wins, then a matching name, then the **higher** volume - for a pedestrian
the conservative reading.

**R2's measurement is reported, not just run.** The spike asked for the match rate on OSM
`trunk|primary|secondary` and said "under 60%, cut the feature". `HpmsReport.match_rate` is
that number for every build, in the manifest.

**A state's posted speeds are held against the signs before they are used** (ADR 0088). The
field is what each state wrote in it, and Missouri's says 65 or 70 mph on city streets signed at
35. `believed_speeds` compares the two where a way has both, and takes none of a state's speeds
off the interstates when they do not agree, or when there are too few signs to tell. Its volumes
are another field, and stay.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from longrun.core.data.ddl import ensure, fetched_at, record_vintage
from longrun.core.routing.lts import KPH_PER_MPH, parse_maxspeed
from longrun.regions.speed_surveys import (
    MATCH_BEARING_DEG,
    MATCH_DISTANCE_M,
    MIN_OVERLAP,
    Candidate,
    _bearing,
    _bearing_difference,
    _lines,
    _names,
    normalise_name,
)

SERVICE = "https://geo.dot.gov/server/rest/services/Hosted/HPMS_FULL_{state}_{year}/FeatureServer/0"
PAGE = 2000
#: Years probed, newest first. A state's newest service is the one used.
YEARS = (2025, 2024, 2023, 2022, 2021, 2020)
#: What the server answers, inside a 200, for a service that is not there or wants a token. With
#: its database down every service answers 500, and that says nothing of what there is.
NO_SUCH_SERVICE = frozenset({400, 401, 403, 404, 498, 499})

TABLE = "osm.way_aadt"
VINTAGE_SCHEMA = "hpms"

#: The road classes R2's match rate is measured on - the spike's own denominator.
MEASURED_CLASSES = ("trunk", "primary", "secondary")
#: Classes a section may be matched to at all. HPMS covers arterials and collectors (scope
#: 12); a footway is never what an HPMS section measured.
ROAD_CLASSES = (
    "motorway",
    "motorway_link",
    "trunk",
    "trunk_link",
    "primary",
    "primary_link",
    "secondary",
    "secondary_link",
    "tertiary",
    "tertiary_link",
    "unclassified",
    "residential",
)
#: A posted speed this far from the sign, either way, is not the speed of that road.
APART_MPH = 15
#: The share of a state's compared ways that may be that far out. On 25 December 2026 the six
#: regions had Missouri at 62% of 928 ways and every other state between 0% and 3%: a wrong match
#: here and there, against a field that is wrong.
MAX_APART = 0.20
#: Fewer signed ways than this settle nothing. The smallest state that was compared had 670.
MIN_COMPARED = 50

#: Index search margin in degrees around a section, refined in metres by the matcher.
SEARCH_DEG = 0.0005

#: Census FIPS -> USPS, the code the service names its states by. Public, and fixed.
USPS = {
    "01": "AL", "02": "AK", "04": "AZ", "05": "AR", "06": "CA", "08": "CO", "09": "CT",
    "10": "DE", "11": "DC", "12": "FL", "13": "GA", "15": "HI", "16": "ID", "17": "IL",
    "18": "IN", "19": "IA", "20": "KS", "21": "KY", "22": "LA", "23": "ME", "24": "MD",
    "25": "MA", "26": "MI", "27": "MN", "28": "MS", "29": "MO", "30": "MT", "31": "NE",
    "32": "NV", "33": "NH", "34": "NJ", "35": "NM", "36": "NY", "37": "NC", "38": "ND",
    "39": "OH", "40": "OK", "41": "OR", "42": "PA", "44": "RI", "45": "SC", "46": "SD",
    "47": "TN", "48": "TX", "49": "UT", "50": "VT", "51": "VA", "53": "WA", "54": "WV",
    "55": "WI", "56": "WY", "72": "PR",
}  # fmt: skip


@dataclass(frozen=True)
class Section:
    """One HPMS section with a volume."""

    aadt: float
    line: Any
    f_system: int | None = None
    route_id: str | None = None
    name: str | None = None
    year: int | None = None
    #: The posted limit in mph, as published; `None` where the state left it empty.
    speed_limit_mph: float | None = None


@dataclass(frozen=True)
class VolumeMatch:
    way_id: int
    aadt: float
    f_system: int | None
    route_id: str | None
    year: int | None
    overlap_m: float
    offset_m: float
    bearing_diff_deg: float
    name_matched: bool
    speed_limit_kph: float | None = None
    #: OSM's own `maxspeed` on the way, and the state whose section this is: what a posted speed
    #: is held against, and by.
    signed_kph: float | None = None
    state: str = ""

    @property
    def interstate(self) -> bool:
        return self.f_system == 1


def posted_mph(value: Any) -> float | None:
    """HPMS's `speed_limit` when it is a limit: a multiple of five a road could be signed at.

    The Field Manual codes a section with no posted limit 999, and states also leave 0.
    """
    try:
        mph = float(value)
    except (TypeError, ValueError):
        return None
    return mph if 5 <= mph <= 85 and mph % 5 == 0 else None


def sections_from_geojson(payload: dict[str, Any], *, year: int | None = None) -> list[Section]:
    """Sections from one query page answered as GeoJSON; rows with no volume are dropped."""
    found: list[Section] = []
    for feature in payload.get("features", []):
        props = feature.get("properties") or {}
        aadt = props.get("aadt")
        geometry = feature.get("geometry")
        if aadt in (None, 0) or not geometry:
            continue
        found.append(
            Section(
                aadt=float(aadt),
                line=_lines(geometry),
                f_system=int(props["f_system"]) if props.get("f_system") is not None else None,
                route_id=str(props["route_id"]) if props.get("route_id") is not None else None,
                name=props.get("route_name"),
                year=int(props.get("data_year") or year or 0) or None,
                speed_limit_mph=posted_mph(props.get("speed_limit")),
            )
        )
    return found


#: What is asked for: scope 5's "AADT, functional class, posted speed where populated".
FIELDS = ("aadt", "f_system", "route_id", "route_name", "data_year", "speed_limit")


def query_params(bounds: tuple[float, float, float, float], offset: int) -> dict[str, str]:
    minx, miny, maxx, maxy = bounds
    return {
        "where": "aadt IS NOT NULL AND aadt > 0",
        "geometry": f"{minx},{miny},{maxx},{maxy}",
        "geometryType": "esriGeometryEnvelope",
        "inSR": "4326",
        "outSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": ",".join(FIELDS),
        "orderByFields": "objectid",
        "resultOffset": str(offset),
        "resultRecordCount": str(PAGE),
        "f": "geojson",
    }


def newest_year(state: str, probe: Callable[[str], dict[str, Any]]) -> int | None:
    """The newest year whose service answers for this state without a token, or `None`.

    An outage raises `ValueError`: read as no service, it gave the build an older year's volumes,
    or none for one state of two, and called the step done.
    """
    for year in YEARS:
        url = SERVICE.format(state=state, year=year)
        answer = probe(url + "?f=json")
        if (error := answer.get("error")) is not None:
            code = error.get("code") if isinstance(error, dict) else None
            if code not in NO_SUCH_SERVICE:
                raise ValueError(f"{url}: {error}")
        elif answer.get("type") == "Feature Layer":
            return year
    return None


def fetch_sections(
    state: str,
    year: int,
    bounds: tuple[float, float, float, float],
    get: Callable[[str, dict[str, str]], dict[str, Any]],
) -> list[Section]:
    """Every section with a volume in the box, page by page."""
    url = SERVICE.format(state=state, year=year) + "/query"
    found: list[Section] = []
    offset = 0
    while True:
        page = get(url, query_params(bounds, offset))
        if "error" in page:
            raise ValueError(f"{url}: {page['error']}")
        features = page.get("features", [])
        found.extend(sections_from_geojson(page, year=year))
        exceeded = bool(
            page.get("exceededTransferLimit")
            or page.get("properties", {}).get("exceededTransferLimit")
        )
        if len(features) < PAGE and not exceeded:
            return found
        offset += len(features)
        if not features:
            return found


def match_section(section: Section, candidates: Sequence[Candidate]) -> list[VolumeMatch]:
    """Every way this section describes, by `speed_surveys`' geometric rules."""
    from pyproj import Transformer
    from shapely.ops import transform

    from longrun.core.geo.projections import utm_epsg

    if section.line.is_empty:
        return []
    centre = section.line.centroid
    to_metres = Transformer.from_crs(4326, utm_epsg(centre.y, centre.x), always_xy=True).transform
    measured = transform(to_metres, section.line)
    if measured.length == 0:
        return []
    reach = measured.buffer(MATCH_DISTANCE_M)
    wanted = normalise_name(section.name)

    found: list[VolumeMatch] = []
    for candidate in candidates:
        way = transform(to_metres, candidate.line)
        if way.is_empty or way.length == 0:
            continue
        inside = way.intersection(reach)
        if inside.is_empty or inside.length / min(way.length, measured.length) < MIN_OVERLAP:
            continue
        along = measured.intersection(way.buffer(MATCH_DISTANCE_M))
        way_bearing, section_bearing = _bearing(inside), _bearing(along)
        if way_bearing is None or section_bearing is None:
            continue
        difference = _bearing_difference(way_bearing, section_bearing)
        if difference > MATCH_BEARING_DEG:
            continue
        middle = inside.interpolate(0.5, normalized=True)
        found.append(
            VolumeMatch(
                way_id=candidate.way_id,
                aadt=section.aadt,
                f_system=section.f_system,
                route_id=section.route_id,
                year=section.year,
                overlap_m=round(float(inside.length), 1),
                offset_m=round(float(middle.distance(measured)), 2),
                bearing_diff_deg=round(difference, 2),
                name_matched=bool(wanted and wanted in _names(candidate.tags)),
                speed_limit_kph=None
                if section.speed_limit_mph is None
                else round(section.speed_limit_mph * KPH_PER_MPH, 1),
                signed_kph=parse_maxspeed(candidate.tags.get("maxspeed")),
            )
        )
    return found


def resolve_conflicts(matches: Iterable[VolumeMatch]) -> list[VolumeMatch]:
    """One volume per way: the longest overlap, then a matching name, then the higher volume."""
    best: dict[int, VolumeMatch] = {}
    for match in matches:
        held = best.get(match.way_id)
        if held is None or _rank(match) > _rank(held):
            best[match.way_id] = match
    return [best[way_id] for way_id in sorted(best)]


def _rank(match: VolumeMatch) -> tuple[float, bool, float]:
    return (match.overlap_m, match.name_matched, match.aadt)


@dataclass(frozen=True)
class SpeedCheck:
    """One state's posted speeds off the interstates, held against the signs OSM has."""

    state: str
    #: Ways given a posted speed, those of them that OSM has a sign for, and those of *them*
    #: where the two are `APART_MPH` or more apart.
    posted: int
    compared: int
    apart: int

    @property
    def refused(self) -> str | None:
        """Why none of them is taken, or None when they stand up."""
        if self.compared < MIN_COMPARED:
            why = (
                f"{self.compared} of the {self.posted} way(s) with one have a sign in OSM "
                f"to hold it against, and {MIN_COMPARED} are needed"
            )
        elif self.apart / self.compared > MAX_APART:
            why = (
                f"{self.apart} of the {self.compared} way(s) that also have a sign in OSM are "
                f"{APART_MPH} mph or more from it"
            )
        else:
            return None
        return f"HPMS posted speeds of {self.state} not taken off the interstates: {why}"


def believed_speeds(rows: Sequence[VolumeMatch]) -> tuple[list[VolumeMatch], list[SpeedCheck]]:
    """The rows without the posted speeds of a state whose speeds do not stand up, and the check
    of each state that has any. Volumes and interstates are left as they are."""
    checks = []
    for state in sorted({r.state for r in rows}):
        posted = [
            (r.speed_limit_kph, r.signed_kph)
            for r in rows
            if r.state == state and not r.interstate and r.speed_limit_kph is not None
        ]
        signed = [(kph, sign) for kph, sign in posted if sign is not None]
        # Half a mile an hour of room, for what rounding to a tenth of a km/h does to 15 mph.
        apart = sum(abs(kph - sign) / KPH_PER_MPH > APART_MPH - 0.5 for kph, sign in signed)
        if posted:
            checks.append(SpeedCheck(state, len(posted), len(signed), apart))
    refused = {check.state for check in checks if check.refused}
    return [
        replace(r, speed_limit_kph=None) if r.state in refused and not r.interstate else r
        for r in rows
    ], checks


@dataclass
class HpmsReport:
    sections: int = 0
    matched: int = 0
    posted: int = 0
    measured: int = 0
    measured_matched: int = 0
    vintage: str | None = None
    by_state: dict[str, int] = field(default_factory=dict)
    speeds: list[SpeedCheck] = field(default_factory=list)

    @property
    def warnings(self) -> list[str]:
        """What a reader of the region has to know: whose posted speeds were not believed."""
        return [check.refused for check in self.speeds if check.refused]

    @property
    def match_rate(self) -> float | None:
        """R2's number: the share of `trunk|primary|secondary` ways that carry a volume."""
        return self.measured_matched / self.measured if self.measured else None

    def summary(self) -> str:
        if not self.sections:
            return "no HPMS section with a volume answered for this region"
        rate = self.match_rate
        r2 = (
            f"{rate:.0%} of {self.measured} trunk/primary/secondary way(s)"
            if rate is not None
            else "no trunk/primary/secondary way"
        )
        states = ", ".join(f"{s} {n}" for s, n in sorted(self.by_state.items()))
        return (
            f"{self.matched} way(s) carry an HPMS volume from {self.sections} section(s) "
            f"({states}), {self.posted} of them a posted speed; R2 "
            f"match rate {r2}; vintage {self.vintage}"
        )


def vintage_of(rows: Sequence[VolumeMatch], years: Mapping[str, int]) -> str | None:
    """`KS2025.MO2025.<hash>` - the `+aadt<vintage>` on the graph's identity.

    The state-years say where the volumes came from and the hash says what was merged, which
    is `speed_surveys.vintage_of`'s rule. The years alone kept one identity while the volumes
    under it moved - a revised service, a changed matching rule, new OSM geometry - so a
    route cached on the old graph was served as if it had been drawn on the new one. A posted
    speed is merged too, so it is hashed where there is one.
    """
    if not rows:
        return None
    text = "\n".join(
        f"{r.way_id}|{r.aadt:.1f}"
        + ("" if r.speed_limit_kph is None else f"|{r.speed_limit_kph:.1f}")
        for r in sorted(rows, key=lambda r: r.way_id)
    )
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    return ".".join([*(f"{state}{year}" for state, year in sorted(years.items())), digest])


def create_statements() -> list[str]:
    return [
        f"CREATE TABLE IF NOT EXISTS {TABLE} ("
        "way_id bigint PRIMARY KEY, "
        "aadt real NOT NULL, "
        "f_system smallint, "
        "route_id text, "
        "data_year smallint, "
        "overlap_m real NOT NULL, "
        "offset_m real NOT NULL, "
        "bearing_diff_deg real NOT NULL, "
        "name_matched boolean NOT NULL, "
        "region text NOT NULL, "
        "vintage text NOT NULL)",
        f"CREATE INDEX IF NOT EXISTS way_aadt_region_idx ON {TABLE} (region)",
        # ADR 0088. Added rather than declared above so an earlier table gains it in place.
        f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS speed_limit_kph real",
    ]


def _candidates(connection: Any, section: Section) -> list[Candidate]:
    from shapely import from_wkb

    west, south, east, north = section.line.bounds
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT way_id, tags, ST_AsBinary(geom) FROM osm.ways "
            "WHERE tags->>'highway' = ANY(%s) AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)",
            (
                list(ROAD_CLASSES),
                west - SEARCH_DEG,
                south - SEARCH_DEG,
                east + SEARCH_DEG,
                north + SEARCH_DEG,
            ),
        )
        return [
            Candidate(way_id=int(way_id), tags=dict(tags or {}), line=from_wkb(bytes(wkb)))
            for way_id, tags, wkb in cursor.fetchall()
        ]


def _measured(connection: Any, region_wkt: str) -> set[int]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT way_id FROM osm.ways WHERE tags->>'highway' = ANY(%s) "
            "AND ST_Intersects(geom, ST_GeomFromText(%s, 4326))",
            (list(MEASURED_CLASSES), region_wkt),
        )
        return {int(row[0]) for row in cursor.fetchall()}


def _inputs(way_id: Any, aadt: Any, kph: Any) -> tuple[int, float, float | None]:
    return int(way_id), round(float(aadt), 1), None if kph is None else round(float(kph), 1)


def compute(
    connection: Any,
    *,
    region: str,
    region_wkt: str,
    sections: Mapping[str, tuple[int, Sequence[Section]]],
    as_of: datetime | None = None,
    log: Callable[[str], None] = lambda _: None,
) -> tuple[HpmsReport, bool]:
    """Match a region's sections to its ways and write `osm.way_aadt`; `changed` second.

    `as_of` is when the sections were fetched (`sections_fetched_at`)."""
    report = HpmsReport()
    with connection.cursor() as cursor:
        for statement in create_statements():
            ensure(cursor, statement)
        cursor.execute(
            f"SELECT way_id, aadt, speed_limit_kph FROM {TABLE} WHERE region = %s", (region,)
        )
        before = {_inputs(w, a, s) for w, a, s in cursor.fetchall()}

    matches: list[VolumeMatch] = []
    for state in sorted(sections):
        _, found = sections[state]
        report.sections += len(found)
        for section in found:
            matches.extend(
                replace(match, state=state)
                for match in match_section(section, _candidates(connection, section))
            )
    rows, report.speeds = believed_speeds(resolve_conflicts(matches))
    report.matched = len(rows)
    report.posted = sum(r.speed_limit_kph is not None for r in rows)
    report.vintage = vintage_of(rows, {state: year for state, (year, _) in sections.items()})
    for state, (_, found) in sections.items():
        report.by_state[state] = len(found)
    measured = _measured(connection, region_wkt)
    report.measured = len(measured)
    report.measured_matched = len(measured & {r.way_id for r in rows})
    after = {_inputs(r.way_id, r.aadt, r.speed_limit_kph) for r in rows}

    with connection.cursor() as cursor:
        cursor.execute(f"DELETE FROM {TABLE} WHERE region = %s", (region,))
        for r in rows:
            cursor.execute(
                f"INSERT INTO {TABLE} (way_id, aadt, f_system, route_id, data_year, overlap_m, "
                "offset_m, bearing_diff_deg, name_matched, region, vintage, speed_limit_kph) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (way_id) DO UPDATE SET aadt = EXCLUDED.aadt, "
                "f_system = EXCLUDED.f_system, route_id = EXCLUDED.route_id, "
                "data_year = EXCLUDED.data_year, overlap_m = EXCLUDED.overlap_m, "
                "offset_m = EXCLUDED.offset_m, bearing_diff_deg = EXCLUDED.bearing_diff_deg, "
                "name_matched = EXCLUDED.name_matched, region = EXCLUDED.region, "
                "vintage = EXCLUDED.vintage, speed_limit_kph = EXCLUDED.speed_limit_kph",
                (
                    r.way_id,
                    r.aadt,
                    r.f_system,
                    r.route_id,
                    r.year,
                    r.overlap_m,
                    r.offset_m,
                    r.bearing_diff_deg,
                    r.name_matched,
                    region,
                    report.vintage or "",
                    r.speed_limit_kph,
                ),
            )
        if report.vintage is None:
            # No volume is merged any more, so the last build's vintage must not stay on the
            # identity of a graph scored without one.
            cursor.execute(
                "DELETE FROM meta.layer_vintage WHERE layer_schema = %s AND region = %s",
                (VINTAGE_SCHEMA, region),
            )
        else:
            url = SERVICE.split("/HPMS_FULL")[0]
            record_vintage(cursor, VINTAGE_SCHEMA, "hpms", region, report.vintage, url, as_of=as_of)
    connection.commit()
    log(f"  {report.summary()}")
    return report, after != before


def _cache_file(state: str, year: int, bounds: tuple[float, ...], root: Path) -> Path:
    # The fields are in the key: a file written before one was asked for cannot answer for it.
    key = hashlib.sha256(json.dumps([state, year, bounds, FIELDS]).encode()).hexdigest()[:16]
    return root / f"{state}_{year}_{key}.geojson"


def sections_fetched_at(
    asked: Mapping[str, int], bounds: tuple[float, float, float, float], *, root: Path
) -> datetime:
    """When the oldest of the answers `cached_sections` gave was fetched; `asked` is the year of
    each state."""
    return fetched_at(*(_cache_file(state, year, bounds, root) for state, year in asked.items()))


def cached_sections(
    state: str,
    year: int,
    bounds: tuple[float, float, float, float],
    *,
    root: Path,
    get: Callable[[str, dict[str, str]], dict[str, Any]],
    refresh: bool = False,
) -> list[Section]:
    """`fetch_sections` through a file under `data/national/hpms`, so a rebuild reads disk
    and a refresh does not."""
    from shapely.geometry import mapping

    target = _cache_file(state, year, bounds, root)
    if target.exists() and not refresh:
        return sections_from_geojson(json.loads(target.read_text(encoding="utf-8")), year=year)
    found = fetch_sections(state, year, bounds, get)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Renamed when whole: half a file here would answer every later build that asked.
    partial = target.with_suffix(".part")
    partial.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {
                            "aadt": s.aadt,
                            "f_system": s.f_system,
                            "route_id": s.route_id,
                            "route_name": s.name,
                            "data_year": s.year,
                            "speed_limit": s.speed_limit_mph,
                        },
                        "geometry": mapping(s.line),
                    }
                    for s in found
                ],
            }
        ),
        encoding="utf-8",
    )
    partial.replace(target)
    return found


__all__ = [
    "APART_MPH",
    "MAX_APART",
    "MIN_COMPARED",
    "SERVICE",
    "TABLE",
    "USPS",
    "HpmsReport",
    "Section",
    "SpeedCheck",
    "VolumeMatch",
    "believed_speeds",
    "cached_sections",
    "compute",
    "fetch_sections",
    "match_section",
    "newest_year",
    "query_params",
    "resolve_conflicts",
    "sections_fetched_at",
    "sections_from_geojson",
    "vintage_of",
]
