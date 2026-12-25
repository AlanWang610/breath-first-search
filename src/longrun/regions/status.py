"""What is loaded for each region on this machine (scope 10.3's region status).

Scope 10.3 asks for "which layers loaded, resolution, adapter coverage", and scope 13 step 5
already writes all three into the region's build manifest. This reads them back as data, for
`longrun region-status`, the `region_status` tool and the panel beside the map.

**Three answers and never a blank.** A layer is loaded with a row count and a vintage; it is
absent, with the build's own reason; or the region was not built here, which says nothing
about whether it could be. A plan in a region with no `cell_coverage` reads differently once
somebody can see that the layer was never there.

Nothing here opens a database. The manifest records what the build found, with its date, and a
panel that quietly counted rows would take seconds and then disagree with it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

SPECS_DIR = Path("deploy/regions")

#: What one cell or one row of each layer resolves. The rasters are national and are read at
#: plan time rather than loaded (ADR 0007), so no build step can report them.
RASTERS: dict[str, tuple[str, str]] = {
    "dem": ("1/3 arc-second, about 10 m", "USGS 3DEP, read at plan time"),
    "canopy": ("about 1 m", "Meta / WRI canopy height, read at plan time"),
}
RESOLUTION: dict[str, str] = {
    "ways": "each OSM way",
    "railways": "each OSM way",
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

    def _router_lines(self) -> list[str]:
        if self.router is None:
            return ["  router: none configured"]
        state = {True: ", answering", False: ", not answering", None: ""}[self.router_answers]
        return [f"  router: {self.router}{state}"]


def region_statuses(
    specs: Path = SPECS_DIR, *, probe: Callable[[str], bool] | None = None
) -> list[RegionStatus]:
    """Every region with a spec, built or not. `probe` asks a router URL whether it answers."""
    from longrun.regions.routers import load_registry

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
        notes=notes
        + [f"warning: {text}" for step in steps.values() for text in step.get("warnings") or []],
    )


def _layers(report: str) -> tuple[list[LayerStatus], list[str]]:
    """`coverage_report`'s lines as data, and whatever in them is not about a layer."""
    if not report:
        return [], ["this build wrote no coverage report"]
    layers, notes = [], []
    for text in report.split("; "):
        match = _LAYER.fullmatch(text.strip())
        if match is None:
            notes.append(text.strip())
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
    "RegionStatus",
    "StepStatus",
    "region_statuses",
    "router_answers",
]
