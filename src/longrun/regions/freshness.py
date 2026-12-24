"""How old each of a region's sources is, against scope 5's refresh cadence (ADR 0088).

Scope 5 gives every layer a cadence and scope 13 says "rebuild weekly for OSM and GTFS,
quarterly for the rest", and nothing said when a region was past it. The coverage report does
now, `longrun region-status` asks without building, and `build-region --refresh stale` renews
exactly what this module calls stale.

A source's age is counted from the date its **data** carries where it carries one, because
reloading a month-old extract today does not make it a day old: OSM from the extract's own
timestamp, GTFS from when the zip was downloaded. The rest carry a release name or none, and
count from when they were loaded.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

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
    Source("gtfs", WEEKLY, "gtfs", ("layers",)),
    Source("places", WEEKLY, "overture", ("layers",), prefix="overture_places"),
    Source("buildings", QUARTERLY, "overture", ("layers",), prefix="overture_buildings"),
    Source("hpms", ANNUAL, "hpms", ("hpms", "way_lts", "graph")),
    Source("padus", ANNUAL, "padus", ("layers", "jurisdictions")),
    Source("nhd", ANNUAL, "nhd", ("layers",)),
    Source("tiger", ANNUAL, "tiger", ("layers", "jurisdictions")),
    Source("terrain", ANNUAL, "", ("terrain",)),
)
BY_NAME = {source.name: source for source in SOURCES}


@dataclass(frozen=True)
class Age:
    """One source of one region, and whether it is past its cadence."""

    source: str
    as_of: date
    days: int
    cadence_days: int
    vintages: tuple[str, ...]

    @property
    def stale(self) -> bool:
        return self.days > self.cadence_days

    def line(self) -> str:
        state = "STALE" if self.stale else "current"
        shown = ", ".join(self.vintages[:3]) + (
            f" and {len(self.vintages) - 3} more" if len(self.vintages) > 3 else ""
        )
        return (
            f"{self.source}: {state}, as of {self.as_of.isoformat()} ({self.days} day(s) old, "
            f"refresh every {self.cadence_days}), {shown}"
        )


def ages(
    connection: Any, spec: RegionSpec, *, today: date | None = None, terrain: Path | None = None
) -> list[Age]:
    """Every source the region has loaded, in scope 5's order. One never loaded is not here:
    that is the coverage report's ABSENT, and it has no age."""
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
    for source in SOURCES:
        dated = [
            (_as_of(source.name, name, vintage, loaded_at, spec), str(vintage))
            for schema, name, vintage, loaded_at in rows
            if schema == source.schema and str(name).startswith(source.prefix)
        ]
        if source.name == "terrain":
            dated = _terrain((terrain or terrain_root()) / spec.name / STAGED_INDEX)
        if dated:
            oldest = min(day for day, _ in dated)
            out.append(
                Age(
                    source=source.name,
                    as_of=oldest,
                    days=(now - oldest).days,
                    cadence_days=source.cadence_days,
                    vintages=tuple(vintage for _, vintage in dated),
                )
            )
    return out


def _as_of(source: str, name: str, vintage: str, loaded_at: datetime, spec: RegionSpec) -> date:
    loaded = loaded_at.astimezone(UTC).date()
    if source == "osm":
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
        day = datetime.fromisoformat(staged["staged_at"]).date()
        return [(day, str(e["vintage"])) for e in staged["layers"].values() if e.get("vintage")]
    except (OSError, ValueError, KeyError, AttributeError):
        return []


def resolve(names: list[str], known: list[Age]) -> list[str]:
    """`--refresh`'s value as source names: `stale` is what is past its cadence, `all` is all.

    A name nothing here knows is an error rather than a no-op, because a refresh that renewed
    nothing looks exactly like one that worked.
    """
    if names == ["all"]:
        return [source.name for source in SOURCES]
    if names == ["stale"]:
        return [age.source for age in known if age.stale]
    unknown = sorted(set(names) - set(BY_NAME))
    if unknown:
        raise ValueError(
            f"no source called {', '.join(unknown)}; one of {', '.join(BY_NAME)}, or stale, or all"
        )
    return [source.name for source in SOURCES if source.name in names]


__all__ = ["BY_NAME", "SOURCES", "Age", "Source", "ages", "resolve"]
