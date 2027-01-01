"""How old each of a region's sources is, against scope 5's refresh cadence (ADR 0088).

Scope 5 gives every layer a cadence and scope 13 says "rebuild weekly for OSM and GTFS,
quarterly for the rest", and nothing said when a region was past it. The coverage report does
now, `longrun region-status` asks without building, and `build-region --refresh stale` renews
exactly what this module calls stale.

A source's age is counted from the date its **data** carries where it carries one, because
reloading a month-old extract today does not make it a day old: OSM from the extract's own
timestamp, GTFS from when the zip was downloaded. The rest carry a release name or none, and
count from when they were **fetched**, which is what `meta.layer_vintage.loaded_at` and the
terrain index hold (`ddl.record_vintage`). A build that loads a file from last year's refresh
again has renewed nothing, and a refresh that died before its download has not either: a source
is dated by a load that finished with data from that source.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from longrun.regions.state import CURRENT, MISSING, STALE, UNKNOWN, terrain_missing

if TYPE_CHECKING:  # pragma: no cover
    from longrun.regions.build import RegionSpec

WEEKLY, QUARTERLY, ANNUAL = 7, 92, 366


@dataclass(frozen=True)
class Source:
    """One refreshable source: its cadence, its schema in `meta.layer_vintage`, its steps."""

    name: str
    cadence_days: int
    schema: str
    steps: tuple[str, ...]
    #: What `meta.layer_vintage.source` starts with, where one schema holds two sources.
    prefix: str = ""


#: Scope 5's table. The graph is not a row: it is rebuilt by whatever changes a way's level.
SOURCES: tuple[Source, ...] = (
    Source(
        "osm",
        WEEKLY,
        "osm",
        ("osm_graph", "layers", "speed_surveys", "hpms", "way_lts", "graph"),
    ),
    # Read from the same extract, each into a table of its own: a region loaded before there was
    # one lacks it, whatever the age of its streets (ADR 0156, ADR 0157).
    Source("tidal_areas", WEEKLY, "osm_tidal", ("layers",)),
    Source("water_areas", WEEKLY, "osm_water", ("layers",)),
    Source("gtfs", WEEKLY, "gtfs", ("layers",)),
    Source("places", WEEKLY, "overture", ("layers",), prefix="overture_places"),
    Source("buildings", QUARTERLY, "overture", ("layers",), prefix="overture_buildings"),
    Source("hpms", ANNUAL, "hpms", ("hpms", "way_lts", "graph")),
    Source("padus", ANNUAL, "padus", ("layers", "jurisdictions")),
    Source("nhd", ANNUAL, "nhd", ("layers",)),
    Source("tiger", ANNUAL, "tiger", ("layers", "jurisdictions")),
    # The graph's slopes are of the staged ground (ADR 0089).
    Source("terrain", ANNUAL, "", ("terrain", "graph")),
)
BY_NAME = {source.name: source for source in SOURCES}


@dataclass(frozen=True)
class Age:
    """One source of one region, and whether it is past its cadence.

    `current` is only ever said of one that was looked for and found. `lacking` is what a source
    is missing, and one that is here with no date anybody recorded is unknown.

    `but` is what is true of it today whatever its age: a feed fetched this morning whose calendar
    begins in January. It does not make the source stale, because fetching it again gives the
    same file.
    """

    source: str
    as_of: date | None
    days: int
    cadence_days: int
    vintages: tuple[str, ...]
    lacking: str | None = None
    but: tuple[str, ...] = ()

    @property
    def state(self) -> str:
        if self.lacking is not None:
            return MISSING
        if self.as_of is None:
            return UNKNOWN
        return STALE if self.days > self.cadence_days else CURRENT

    @property
    def stale(self) -> bool:
        return self.state == STALE

    def line(self) -> str:
        state = self.state
        if state in (MISSING, UNKNOWN) or self.as_of is None:
            return f"{self.source}: {state}, {self.lacking or 'no date recorded'}"
        shown = ", ".join(self.vintages[:3]) + (
            f" and {len(self.vintages) - 3} more" if len(self.vintages) > 3 else ""
        )
        but = f", but {' and '.join(self.but)}" if self.but else ""
        return (
            f"{self.source}: {state}{but}, as of {self.as_of.isoformat()} ({self.days} day(s) old, "
            f"refresh every {self.cadence_days}), {shown}"
        )


def ages(
    connection: Any, spec: RegionSpec, *, today: date | None = None, terrain: Path | None = None
) -> list[Age]:
    """Every source the spec asks for, in scope 5's order, the ones it does not have included."""
    from longrun.core.data.rasters import STAGED_INDEX, terrain_root

    now = today or datetime.now(UTC).date()
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass('meta.layer_vintage')")
        found = cursor.fetchone()
        rows: list[tuple[str, str, str, datetime]] = []
        if found and found[0]:
            cursor.execute(
                "SELECT layer_schema, source, vintage, loaded_at FROM meta.layer_vintage "
                "WHERE region = %s ORDER BY layer_schema, source",
                (spec.name,),
            )
            rows = cursor.fetchall()

    out: list[Age] = []
    folder = (terrain or terrain_root()) / spec.name
    for source in SOURCES:
        dated = [
            (_as_of(source.name, name, vintage, loaded_at, spec), str(vintage))
            for schema, name, vintage, loaded_at in rows
            if schema == source.schema
            and str(name).startswith(source.prefix)
            # A feed the spec dropped is not one of the region's sources any more.
            and (source.name != "gtfs" or _feed(name) in spec.gtfs)
            and (source.name != "nhd" or name == "nhd" or name[4:] in spec.huc4)
        ]
        lacking = None if dated else "not loaded"
        if source.name == "terrain":
            lacking = terrain_missing(folder)
            dated = [] if lacking else _terrain(folder / STAGED_INDEX)
        elif source.name == "nhd" and not any(name == "nhd" for _, name, *_ in rows):
            # A row for each basin, or from before that one row for them all.
            loaded = {name[4:] for schema, name, *_ in rows if schema == source.schema}
            absent = sorted(set(spec.huc4) - loaded)
            lacking = f"not loaded: {', '.join(absent)}" if absent else None
        elif source.name == "gtfs":
            loaded = {_feed(name) for schema, name, *_ in rows if schema == source.schema}
            absent = sorted(set(spec.gtfs) - loaded)
            lacking = f"not loaded: {', '.join(absent)}" if absent else None
        if not dated and not {"gtfs": spec.gtfs, "nhd": spec.huc4}.get(source.name, True):
            continue  # The spec asks for none.
        oldest = min((day for day, _ in dated), default=None)
        out.append(
            Age(
                source=source.name,
                as_of=oldest,
                days=(now - oldest).days if oldest else 0,
                cadence_days=source.cadence_days,
                vintages=tuple(vintage for _, vintage in dated),
                lacking=lacking,
                but=_not_running(connection, spec, now) if source.name == "gtfs" else (),
            )
        )
    return out


def _not_running(connection: Any, spec: RegionSpec, today: date) -> tuple[str, ...]:
    """Each of the spec's feeds that has no service on this date, by its own calendar, or most of
    whose routes have none after a day that is near."""
    from longrun.core.data.gtfs import read_feed_records

    records = [r for r in read_feed_records(connection, spec.name) if r.feed in spec.gtfs]
    return tuple(
        f"for {r.feed} {why}"
        for r in records
        if (why := r.not_running(today) or r.routes_ending(today))
    )


def _feed(name: str) -> str:
    return str(name).removeprefix("gtfs_")


def _as_of(source: str, name: str, vintage: str, loaded_at: datetime, spec: RegionSpec) -> date:
    loaded = loaded_at.astimezone(UTC).date()
    if source in ("osm", "tidal_areas", "water_areas"):
        try:
            return min(loaded, date.fromisoformat(str(vintage)[:10]))
        except ValueError:
            return loaded
    if source == "gtfs":
        feed = spec.gtfs.get(name.removeprefix("gtfs_"))
        if feed is not None and feed.path.exists():
            fetched = datetime.fromtimestamp(feed.path.stat().st_mtime, UTC).date()
            return min(loaded, fetched)
    return loaded


def _terrain(index: Path) -> list[tuple[date, str]]:
    try:
        staged = json.loads(index.read_text(encoding="utf-8"))
        day = datetime.fromisoformat(staged["staged_at"]).astimezone(UTC).date()
        return [(day, str(e["vintage"])) for e in staged["layers"].values() if e.get("vintage")]
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return []


def resolve(names: list[str], known: list[Age]) -> list[str]:
    """`--refresh`'s value as source names: `stale` is all that is not current, `all` is all.

    A name nothing here knows is an error rather than a no-op, because a refresh that renewed
    nothing looks exactly like one that worked.
    """
    if names == ["all"]:
        return [source.name for source in SOURCES]
    if names == ["stale"]:
        return [age.source for age in known if age.state != CURRENT]
    unknown = sorted(set(names) - set(BY_NAME))
    if unknown:
        raise ValueError(
            f"no source called {', '.join(unknown)}; one of {', '.join(BY_NAME)}, or stale, or all"
        )
    return [source.name for source in SOURCES if source.name in names]


__all__ = ["BY_NAME", "SOURCES", "Age", "Source", "ages", "resolve"]
