"""What is loaded for each region on this machine (scope 10.3's region status).

Scope 10.3 asks for "which layers loaded, resolution, adapter coverage", and scope 13 step 5
already writes all three into the region's build manifest. This reads them back as data, for
`longrun region-status`, the `region_status` tool and the panel beside the map.

**Three answers and never a blank.** A layer is loaded with a row count and a vintage; it is
absent, with the build's own reason; or the region was not built here, which says nothing
about whether it could be. A plan in a region with no `cell_coverage` reads differently once
somebody can see that the layer was never there.

The rows are not counted again: the manifest records what the build found, with its date, and a
panel that quietly counted would take seconds and then disagree with it.

**How old a source is, is asked and never read back.** The coverage report ends with each age on
the day of the build, which a month later would still say "2 days old, current". Those lines are
left out here, and `region_now` asks the database and the disk instead, for all three doors.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from longrun.core.data.where import regions_dir, terrain_dir

#: What one cell or one row of each layer resolves. The rasters are national and are read at
#: plan time rather than loaded (ADR 0007), so no build step can report them.
RASTERS: dict[str, tuple[str, str]] = {
    "dem": ("1/3 arc-second, about 10 m", "USGS 3DEP, read at plan time"),
    "canopy": ("about 1 m", "Meta / WRI canopy height, read at plan time"),
}
RESOLUTION: dict[str, str] = {
    "ways": "each OSM way",
    "railways": "each OSM way",
    "tidal_areas": "each OSM area",
    "water_areas": "each OSM area, and the sea by OSM's coastline",
    "nodes": "each OSM node",
    "places": "each Overture place",
    "amenities": "each OSM feature",
    "boundaries": "state, county and place",
    "flowlines": "each NHD flowline",
    "parks": "each PAD-US unit",
    "transit_stops": "each GTFS stop",
    "cell_coverage": "each polygon a carrier filed",
    "buildings": "each Overture footprint",
}

#: The kinds a build asks the registry about, and the count prefix each is written under.
_KINDS = {
    "closures": "",
    "trail_status": "trail_status.",
    "access_hours": "access_hours.",
    "speed_survey": "speed_survey.",
}

_LAYER = re.compile(
    r"(?P<name>\w+): (?:(?P<rows>[\d,]+) row\(s\)|(?P<none>0 rows IN THIS REGION)"
    r"|ABSENT \((?P<why>.*)\))(?:, vintage (?P<vintage>.+))?"
)


#: What begins a line of the coverage report. A line is a sentence and may hold the "; " that
#: joins them, so a piece that does not begin like one belongs to the line before it.
_LINE = re.compile(r"\s*[\w][\w .()-]*: ")

#: Lines of the report that were true of the day it was written: `region_now` has today's.
_OF_THAT_DAY = ("age of ", "routing graph: ")
#: How a feed that loaded half of what a plan reads is written down, by a build and here.
_FEED_GAP = "warning: gtfs "


class LayerStatus(BaseModel):
    name: str
    loaded: bool
    rows: int | None = None
    vintage: str | None = None
    resolution: str | None = None
    #: Why it is not loaded, or where it comes from when it is read rather than loaded.
    note: str | None = None


class AdapterStatus(BaseModel):
    """How many of the region's jurisdictions one kind of record can be asked about."""

    kind: str
    covered: int
    of: int
    #: Best tier held to a count of jurisdictions: 1 is an agency's own feed (scope 7.10).
    by_tier: dict[int, int] = Field(default_factory=dict)
    #: Covered by an adapter that waits on a key nobody has set, so not answered today.
    key_missing: int = 0


class StepStatus(BaseModel):
    name: str
    status: str
    detail: str = ""
    at: str | None = None


class SourceAge(BaseModel):
    """One source against scope 5's cadence today: `freshness.Age`, as data."""

    source: str
    #: current, STALE, missing or unknown (ADR 0088).
    state: str
    as_of: date | None = None
    days: int = 0
    cadence_days: int
    text: str


class RegionNow(BaseModel):
    """What is true of a region today, asked of the database and of the graph on the disk."""

    asked_on: date
    sources: list[SourceAge] = Field(default_factory=list)
    graph: str
    graph_detail: str
    warnings: list[str] = Field(default_factory=list)
    #: Whether anything was not found, not known, or past its cadence.
    behind: bool = False
    #: The command that renews what is behind, where one does.
    renew: str | None = None

    def lines(self) -> list[str]:
        return [
            *(age.text for age in self.sources),
            *self.warnings,
            f"graph: {self.graph}, {self.graph_detail}",
            *([f"renew: {self.renew}"] if self.renew else []),
        ]


class RegionStatus(BaseModel):
    name: str
    built: bool
    updated_at: str | None = None
    #: Step name to whether it is complete.
    steps: dict[str, bool] = Field(default_factory=dict)
    details: list[StepStatus] = Field(default_factory=list)
    layers: list[LayerStatus] = Field(default_factory=list)
    adapters: list[AdapterStatus] = Field(default_factory=list)
    router: str | None = None
    #: `None` when nobody asked it.
    router_answers: bool | None = None
    notes: list[str] = Field(default_factory=list)
    #: `None` when nobody asked, or when nothing answered: `now_unknown` then says why.
    now: RegionNow | None = None
    now_unknown: str | None = None

    def lines(self) -> list[str]:
        """For a terminal and for a chat client."""
        if not self.built:
            return [f"{self.name}: not built on this machine", *self._router_lines()]
        out = [f"{self.name}: built {(self.updated_at or 'at an unrecorded time')[:10]}"]
        unfinished = [d for d in self.details if not self.steps.get(d.name, False)]
        out += [f"  step {d.name}: {d.status} - {d.detail}" for d in unfinished]
        for layer in self.layers:
            if layer.rows is not None:
                text = f"{layer.rows:,} row(s), vintage {layer.vintage or 'unrecorded'}"
            else:
                text = ("" if layer.loaded else "not loaded: ") + (layer.note or "no reason given")
            scale = f" [{layer.resolution}]" if layer.resolution else ""
            out.append(f"  {layer.name}: {text}{scale}")
        for adapter in self.adapters:
            tiers = ", ".join(f"{n} at tier {t}" for t, n in sorted(adapter.by_tier.items()))
            waiting = f"; {adapter.key_missing} wait on a key" if adapter.key_missing else ""
            out.append(
                f"  {adapter.kind}: {adapter.covered} of {adapter.of} jurisdictions have an "
                f"adapter{f' ({tiers})' if tiers else ''}{waiting}"
            )
        return [*out, *(f"  {note}" for note in self.notes), *self._router_lines()]

    def at(self, now: RegionNow) -> RegionStatus:
        """This, with what is true today in place of what the build found of the same things."""
        notes = [note for note in self.notes if not note.startswith(_FEED_GAP)]
        return self.model_copy(update={"now": now, "notes": notes})

    def _router_lines(self) -> list[str]:
        if self.router is None:
            return ["  router: none configured"]
        state = {True: ", answering", False: ", not answering", None: ""}[self.router_answers]
        return [f"  router: {self.router}{state}"]


def region_statuses(
    specs: Path | None = None, *, probe: Callable[[str], bool] | None = None
) -> list[RegionStatus]:
    """Every region with a spec, built or not. `probe` asks a router URL whether it answers."""
    from longrun.regions.routers import load_registry

    specs = regions_dir(specs)
    registry_path = specs / "routers.yaml"
    routers = load_registry(registry_path) if registry_path.is_file() else {}
    out = []
    for spec in sorted(specs.glob("*.yaml")) if specs.is_dir() else []:
        if spec.name == registry_path.name:
            continue
        status = _read(spec)
        if entry := routers.get(status.name):
            status.router = entry.url
            status.router_answers = probe(entry.url) if probe else None
        out.append(status)
    return out


def region_now(connection: Any, spec_path: Path) -> RegionNow:
    """How old one region's sources are today, whether its graph is of them, and what renews it."""
    from longrun.core.data.gtfs import feed_gaps
    from longrun.regions.build import RegionSpec
    from longrun.regions.freshness import ages
    from longrun.regions.state import CURRENT, NO_INGEST, UNKNOWN, graph_state

    spec = RegionSpec.load(spec_path)
    # The checkout the spec is of, which need not be the folder this is asked from.
    root, terrain = spec_path.parent.parent.parent, terrain_dir()
    known = ages(connection, spec, terrain=terrain)
    graph, why = graph_state(spec, connection, root=root, terrain=terrain)
    late = any(age.state != CURRENT for age in known)
    # A build leaves a graph alone that does not say what it is of (ADR 0088).
    only = " --only graph --force" if graph == UNKNOWN else ""
    behind = late or graph != CURRENT
    renewable = behind and (late or not why.endswith(NO_INGEST))
    return RegionNow(
        asked_on=datetime.now(UTC).date(),
        sources=[
            SourceAge(
                source=age.source,
                state=age.state,
                as_of=age.as_of,
                days=age.days,
                cadence_days=age.cadence_days,
                text=age.line(),
            )
            for age in known
        ],
        graph=graph,
        graph_detail=why,
        warnings=[f"warning: {gap}" for gap in feed_gaps(connection, spec.name)],
        behind=behind,
        renew=(
            f"{_run_in(root)} build-region {spec_path.relative_to(root)}"
            + (" --refresh stale" if late else only)
            if renewable
            else None
        ),
    )


def _run_in(root: Path) -> str:
    """`longrun` as it is run to build something, which is from the top of the checkout."""
    return "uv run longrun" if root == Path() else f"uv run --directory {root} longrun"


def region_statuses_now(
    specs: Path | None = None, *, region: str | None = None, dsn: str | None = None
) -> list[RegionStatus]:
    """What `longrun region-status` prints, for a page and a chat client: what each build
    recorded, whether its router answers, and how old its sources are today. With no database
    the first two are still worth reading, and the third says why it is not there."""
    import psycopg

    from longrun.core.data.postgis import dsn_from_env, why_not_connected
    from longrun.runtime import NO_DATABASE

    where = regions_dir(specs)
    found = [s for s in region_statuses(where, probe=router_answers) if region in (None, s.name)]
    target = dsn or dsn_from_env()
    if target == NO_DATABASE:
        return [s.model_copy(update={"now_unknown": "no database is configured"}) for s in found]
    out = []
    try:
        with psycopg.connect(target, connect_timeout=3, autocommit=True) as connection:
            for status in found:
                try:
                    now = region_now(connection, where / f"{status.name}.yaml")
                except (psycopg.Error, OSError, ValueError) as exc:
                    if connection.closed:
                        raise
                    out.append(status.model_copy(update={"now_unknown": _first_line(exc)}))
                else:
                    out.append(status.at(now))
    except (psycopg.Error, UnicodeError) as exc:
        why = f"the database did not answer: {why_not_connected(target, exc)}"
        out += [s.model_copy(update={"now_unknown": why}) for s in found[len(out) :]]
    return out


def _first_line(exc: Exception) -> str:
    return (str(exc).strip().splitlines() or [type(exc).__name__])[0]


def router_answers(url: str) -> bool:
    """Whether a GraphHopper is up at `url`. Local, so a short wait is an answer."""
    import httpx

    try:
        return httpx.get(f"{url}/health", timeout=0.5).is_success
    except (httpx.HTTPError, OSError):
        return False


def _read(spec: Path) -> RegionStatus:
    manifest = spec.with_suffix(".build.json")
    if not manifest.is_file():
        return RegionStatus(name=spec.stem, built=False)
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        steps: dict[str, dict[str, Any]] = dict(data.get("steps") or {})
    except (OSError, ValueError, AttributeError, TypeError):
        return RegionStatus(
            name=spec.stem, built=True, notes=["the build manifest could not be read"]
        )
    layers, notes = _layers(str((steps.get("coverage_report") or {}).get("detail") or ""))
    return RegionStatus(
        name=spec.stem,
        built=True,
        updated_at=data.get("updated_at"),
        # The manifest stores `status`; `complete` is a property and never reaches the JSON.
        steps={
            name: bool(step.get("complete", step.get("status") == "done"))
            for name, step in steps.items()
        },
        details=[
            StepStatus(
                name=name,
                status=str(step.get("status", "unknown")),
                detail=str(step.get("detail") or ""),
                at=step.get("at"),
            )
            for name, step in steps.items()
        ],
        layers=layers,
        adapters=_adapters((steps.get("jurisdictions") or {}).get("counts") or {}),
        # What is wrong first: the rest describes each feed and raster, and is long.
        notes=sorted(
            [
                *notes,
                *(f"warning: {t}" for step in steps.values() for t in step.get("warnings") or []),
            ],
            key=lambda note: not note.startswith("warning"),
        ),
    )


def _layers(report: str) -> tuple[list[LayerStatus], list[str]]:
    """`coverage_report`'s lines as data, and whatever in them is not about a layer."""
    if not report:
        return [], ["this build wrote no coverage report"]
    layers, notes = [], []
    for text in _lines(report):
        match = _LAYER.fullmatch(text)
        if match is None:
            if not text.startswith(_OF_THAT_DAY):
                notes.append(text)
            continue
        name = match["name"]
        empty = match["none"] is not None
        layers.append(
            LayerStatus(
                name=name,
                loaded=match["rows"] is not None,
                rows=int(match["rows"].replace(",", "")) if match["rows"] else None,
                vintage=match["vintage"],
                resolution=RESOLUTION.get(name),
                note="the table holds nothing in this region" if empty else match["why"],
            )
        )
    layers += [
        LayerStatus(name=name, loaded=True, resolution=resolution, note=note)
        for name, (resolution, note) in RASTERS.items()
    ]
    return layers, notes


def _lines(report: str) -> list[str]:
    """The lines `coverage_report` wrote, which its step joined with "; "."""
    lines: list[str] = []
    for piece in report.split("; "):
        if lines and not _LINE.match(piece):
            lines[-1] += f"; {piece}"
        else:
            lines.append(piece.strip())
    return lines


def _adapters(counts: Mapping[str, Any]) -> list[AdapterStatus]:
    total = sum(int(counts.get(level, 0)) for level in ("state", "county", "place", "park"))
    out = []
    for kind, prefix in _KINDS.items():
        if f"{prefix}with_adapter" not in counts:
            continue
        out.append(
            AdapterStatus(
                kind=kind,
                covered=int(counts[f"{prefix}with_adapter"]),
                of=total,
                by_tier={
                    tier: int(counts[f"{prefix}tier_{tier}"])
                    for tier in (1, 2, 3, 4)
                    if counts.get(f"{prefix}tier_{tier}")
                },
                key_missing=int(counts.get(f"{prefix}key_missing", 0)),
            )
        )
    return out


__all__ = [
    "AdapterStatus",
    "LayerStatus",
    "RegionNow",
    "RegionStatus",
    "SourceAge",
    "StepStatus",
    "region_now",
    "region_statuses",
    "region_statuses_now",
    "router_answers",
]
