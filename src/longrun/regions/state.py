"""Whether what a region is made of is older than what it was made from (ADR 0088).

A build's manifest says which steps finished. It cannot say that what they made is still right:
a refresh that dies half way leaves new streets under an old graph, and the record of the graph
is still true. So each thing built says what it was built from, where it is kept - the levels in
`meta.layer_vintage`, a graph in its own folder, the terrain in its index - and this module holds
those against what is here now. `build-region` runs again what has fallen behind, whatever failed
before, and `region-status` says so.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from longrun.regions.build import RegionSpec

CURRENT, STALE, MISSING, UNKNOWN = "current", "STALE", "missing", "unknown"

#: Said of a package this machine lacks. Installing it is what settles the question, and a
#: graph is not built again for it.
NO_INGEST = "is not installed: uv sync --extra ingest"


def loaded_osm(connection: Any, region: str) -> str | None:
    """The date of the extract whose streets are in `osm.ways` for this region."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass('meta.layer_vintage')")
        found = cursor.fetchone()
        if not found or found[0] is None:
            return None
        cursor.execute(
            "SELECT vintage FROM meta.layer_vintage "
            "WHERE layer_schema = 'osm' AND source = 'openstreetmap' AND region = %s",
            (region,),
        )
        row = cursor.fetchone()
    return None if row is None else str(row[0])


def layers_behind(spec: RegionSpec, connection: Any) -> str | None:
    """Why `osm.ways` is not of the extract on disk, or None when it is or there is none."""
    from longrun.core.data.osm import extract_vintage

    extract = spec.osm_extract
    if extract is None or not extract.exists():
        return None
    held, here = loaded_osm(connection, spec.name), extract_vintage(extract)
    if held == here:
        return None
    return f"the streets loaded are of {held or 'no extract'} and the extract here is {here}"


def levels_behind(spec: RegionSpec, connection: Any) -> str | None:
    """Why `osm_lts.way_lts` is not of the extract, surveys and volumes here now."""
    from longrun.core.data.osm import extract_vintage
    from longrun.regions import lts

    extract = spec.osm_extract
    if extract is None or not extract.exists():
        return None
    held = lts.recorded_vintage(connection, spec.name)
    now = lts.current_vintage(connection, spec.name, extract_vintage(extract))
    return None if held == now else f"the levels are of {held or 'nothing'} and would be of {now}"


def terrain_missing(folder: Path) -> str | None:
    """What a staged region's index is missing, or names and does not have."""
    from longrun.core.data.rasters import STAGED_INDEX

    index = folder / STAGED_INDEX
    if not index.exists():
        return f"no {index}"
    try:
        layers = json.loads(index.read_text(encoding="utf-8"))["layers"]
        named = [name for entry in layers.values() for name in entry.get("files", [])]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return f"{index} cannot be read"
    gone = sorted(name for name in named if not (folder / name).exists())
    return f"{index} names {', '.join(gone)}, which is not there" if gone else None


def graph_state(spec: RegionSpec, connection: Any) -> tuple[str, str]:
    """A region's routing graph as one of this module's words, and what it is or lacks."""
    from longrun.core.data.rasters import terrain_root
    from longrun.regions import lts, routers
    from longrun.regions.graphhopper import (
        graph_elevation,
        graph_identity,
        graph_location,
        is_finished,
        lacking,
        wants_ground,
    )
    from longrun.regions.terrain import held_ground

    entry = routers.load_registry().get(spec.name)
    if entry is None:
        return MISSING, f"{spec.name} has no entry in {routers.REGISTRY_PATH}"
    if not entry.config_path.exists():
        return MISSING, f"no {entry.config_path}"
    graph = graph_location(entry.config_path)
    if not is_finished(graph):
        return MISSING, f"{'an unfinished' if graph.exists() else 'no'} graph at {graph}"
    held = graph_identity(graph)
    if held is None:
        return UNKNOWN, f"{graph} does not say what it was built from"
    levels = lts.recorded_vintage(connection, spec.name)
    if levels is None:
        return UNKNOWN, f"{graph} is of {held}, and no levels are loaded to hold that against"
    if held != levels:
        return STALE, f"{graph} is of {held} and the levels here are of {levels}"
    try:
        behind = levels_behind(spec, connection)
    except ModuleNotFoundError as exc:
        # osmium reads the extract's date, and only a machine that builds regions has it.
        return (
            UNKNOWN,
            f"{graph} is of {held}, and {exc.name}, which reads the extract, {NO_INGEST}",
        )
    if behind:
        return STALE, f"{graph} is of {held}: {behind}"
    if without := lacking(graph, entry.config_path):
        return STALE, (
            f"{graph} was built before its config asked for {', '.join(without)}. It routes as it "
            "did. To have that, package the import wrapper again (deploy/README.md) and build it"
        )
    if wants_ground(entry.config_path):
        slopes = graph_elevation(graph)
        ground = held_ground(spec.name, spec.osm_bbox or spec.bounds(), root=terrain_root())
        if ground is None:
            return UNKNOWN, f"{graph} has slopes from {slopes}, and that ground is not staged here"
        if slopes != ground[1]:
            return STALE, f"{graph} has slopes from {slopes} and the ground here is {ground[1]}"
    return CURRENT, f"{graph}, of {held}"


__all__ = [
    "CURRENT",
    "MISSING",
    "NO_INGEST",
    "STALE",
    "UNKNOWN",
    "graph_state",
    "layers_behind",
    "levels_behind",
    "loaded_osm",
    "terrain_missing",
]
