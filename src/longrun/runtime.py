"""The composition root: where a `ScorerContext` is built out of the environment.

Above `core/` for one reason and it is the reason ADR 0014 gives: this constructs an
`AdapterRegistry`, and `core/` declares a `FeatureSource` Protocol rather than importing the
registry that satisfies it. Beside `regions/` rather than inside `cli/` for another: the
agent loop, the MCP tool layer and the job runner all need the same context, and none of
them may import a CLI command.

**One plan is one context**, and therefore one `Budget`, one `SqliteCache` and one
`CoverageManifest`. That is a change of meaning rather than of shape: until M5.1 the context
was built inside the function that scored a single route, so `longrun plan --alternatives 3`
built four of them and ran four independent 200-call budgets against a scope 6.4 cap of 200.
Scope 8.1 step 6 scores several candidates per round for up to five rounds, which would have
made that sixteen.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from longrun.core.data.cache import SqliteCache, cache_path_from_env
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.data.rasters import StagedTerrain, staged_terrain
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.plan import SnapshotPins
from longrun.core.models.profile import PreferenceProfile
from longrun.core.models.request import TimeWindow

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.routing.cached import CachedRouter

#: Scope 6.4: "target end-to-end latency <= ~3 min". Enforced from M5.2 rather than only
#: measured by two `slow` tests - scope 8.1 runs up to five rounds of rerouting and
#: re-scoring, so the first thing that can overrun the target is the loop.
PLAN_LATENCY_BUDGET_S = 180.0


@contextmanager
def open_context(
    *,
    route: Any,
    root: Path,
    snapshot: SnapshotPins,
    start_at: datetime,
    profile: PreferenceProfile,
    offline: bool = False,
    cache_path: Path | None = None,
    remote_rasters: bool = False,
    utc_offset: float | None = None,
    start_window: TimeWindow | None = None,
    latency_budget_s: float | None = PLAN_LATENCY_BUDGET_S,
    cache: SqliteCache | None = None,
    budget: Budget | None = None,
) -> Iterator[ScorerContext]:
    """Open the one context a plan is scored against, and close its cache afterwards.

    Held open with `with`: the SQLite connection is otherwise left to the garbage collector,
    and on Windows an unclosed handle keeps a file lock, so a leaked one can stop the next
    run - or a test's `tmp_path` cleanup - from removing the file.

    `cache` and `budget` can be supplied by a caller that needed them *before* the context
    - generate mode does, because the router is wrapped in the cache and the route has to
    exist before a context can be built around it. A supplied cache is not closed here: it
    belongs to whoever opened it.
    """
    # Precedence: an explicit path, then LONGRUN_CACHE_DIR, then in-memory. A golden route
    # pins its cassette in the route directory and passes it here, because the autouse
    # fixture that clears LONGRUN_* would otherwise leave the env var with nothing in it and
    # every forecast key would miss.
    store = cache_path or cache_path_from_env()
    with _cache_for(store, offline, cache) as cache:
        layers = FileLayerStore(root)
        # Scope 6.4: every source in the manifest carries a vintage. The store is what the
        # scorers ask, so the pins go in here rather than being stitched on afterwards - a
        # coverage entry then reports the vintage of the data it actually read.
        for layer, vintage in snapshot.layer_vintages.items():
            layers.set_vintage(layer, vintage)

        # A region's own rasters, when the whole route is in one (ADR 0089). Not offline: a
        # golden is offline, and its answer may not depend on what this machine has staged.
        staged = None if offline else staged_terrain(route)
        if staged is not None:
            pin_terrain(snapshot, staged, root)
        # Off unless asked. A local fixture of the same name still wins, so this only fills
        # gaps - and a GDAL /vsicurl/ read bypasses the cache, the budget and
        # LONGRUN_OFFLINE, which is a hole worth keeping deliberate (ADR 0007).
        remote = remote_raster_map(route, remote_rasters)
        budget = budget or Budget(latency_budget_s=latency_budget_s)
        # Imported here rather than at module scope so `longrun --version` does not pay for
        # entry-point scanning, and so a third-party adapter that will not import cannot
        # break a command that never asked for one. `discover()` reports rather than raises,
        # but the import itself is still work nobody asked for on most invocations.
        from longrun.adapters.registry import build_registry
        from longrun.core.data.timetable import FileTimetable

        yield ScorerContext(
            layers=layers,
            rasters=FileRasterStore(
                root,
                remote=remote,
                offline=offline,
                budget=budget,
                staged=staged.files if staged is not None else None,
            ),
            cache=cache,
            clock=FrozenClock(start_at),
            coverage=CoverageManifest(),
            profile=profile,
            budget=budget,
            snapshot=snapshot.layer_vintages,
            features=build_registry(
                cache, budget, offline=offline, extractor=plan_extractor(search=not offline)
            ),
            utc_offset_hours=utc_offset,
            start_window=start_window,
            # Always a `FileTimetable`: a corridor frozen before M26 has no slice, and every
            # board it is asked for says `no_timetable` rather than nothing at all.
            # The live half asks nothing unless the run is near and its feed publishes
            # (ADR 0079).
            router=_named_router(cache, budget, snapshot, offline),
            timetable=FileTimetable(root, live=live_transit(cache, budget, offline=offline)),
        )


def _named_router(
    cache: Any, budget: Budget, snapshot: SnapshotPins, offline: bool
) -> CachedRouter | None:
    """The router the environment names, for the drive times of a line no router drew.

    Only one named outright. Guessing a region's default port would make a plan's crew table
    depend on what else is running on the machine.
    """
    from longrun.core.routing.cached import CachedRouter
    from longrun.core.routing.graphhopper import URL_ENV_VAR, GraphHopperRouter

    url = os.environ.get(URL_ENV_VAR, "").strip()
    if offline or not url:
        return None
    return CachedRouter(GraphHopperRouter(url), cache, budget, graph=snapshot.graph_identity)


def live_transit(cache: Any, budget: Budget | None = None, *, offline: bool = False) -> Any:
    """The live half of a timetable, on the wall clock (ADR 0079).

    The one clock here that is not the plan's: whether an agency's feed can say anything about
    a run depends on when the plan is made. `core/` reads no clock, so it is handed one.
    """
    from longrun.core.data.realtime import LiveTransit

    return LiveTransit(cache, budget, offline=offline, now=lambda: datetime.now(UTC))


def plan_extractor(*, search: bool = False) -> Any:
    """The tier-4 extractor a plan asks, and a cassette recording asks the same one (M22.11).

    Built here because this is the one layer that may see both halves: the page book, the
    fetcher and the extractor from `adapters/`, and the model call from `agent/` - which
    `adapters/` may not import (M22.6). `build_registry`'s docstring named the failure this
    prevents: the day tier 4 is wired into planning and not into recording, the two ask
    different questions and a golden replays a cassette that answers none of the plan's.

    With no model configured, or no `agent` extra installed, the reader is `None` and a
    page's reading is a skip that still replays whatever was recorded.

    `search` lets it look for a page where nobody has decided one (scope 7.10, ADR 0080). Off
    for a recording: what a search found, nobody reviewed, and a cassette is committed.
    """
    from longrun.adapters.extraction.model import ModelExtractor
    from longrun.adapters.extraction.pages import default_book
    from longrun.adapters.extraction.text import fetch_page_text

    try:
        from longrun.agent.discovery import plan_searcher
        from longrun.agent.extraction import page_reader, unavailable_reason

        read, unavailable = page_reader(), unavailable_reason()
        searcher = plan_searcher() if search else None
    except ImportError:
        read, searcher, unavailable = (
            None,
            None,
            "the agent extra is not installed; tier 4 has no model to read with",
        )
    return ModelExtractor(
        default_book(),
        fetch=fetch_page_text,
        read=read,
        search=searcher,
        unavailable=unavailable,
    )


@contextmanager
def _cache_for(
    store: Path | str, offline: bool, existing: SqliteCache | None
) -> Iterator[SqliteCache]:
    """Own a cache, or borrow one. A borrowed cache outlives this context."""
    if existing is not None:
        yield existing
        return
    with SqliteCache(store, offline=offline) as opened:
        yield opened


def pin_terrain(snapshot: SnapshotPins, staged: StagedTerrain, root: Path) -> None:
    """Write what the staged rasters are into the plan's pins (scope 6.4).

    In place, because the caller's `SnapshotPins` is the one its `Manifest` is built with and
    which rasters answer is only known here. A raster the root carries is what gets read, so
    its pin is left alone.
    """
    for layer in staged.files:
        if (root / f"{layer}.tif").exists():
            continue
        if layer in staged.vintages:
            snapshot.layer_vintages[layer] = staged.vintages[layer]
        if layer == "dem":
            snapshot.dem_resolution_m = staged.resolutions_m.get(layer)
        elif layer == "canopy":
            snapshot.canopy_version = staged.vintages.get(layer)


def remote_raster_map(route: Any, enabled: bool) -> dict[str, list[str]]:
    """National raster URLs, or nothing at all when remote reads were not asked for."""
    if not enabled:
        return {}
    from longrun.core.data.rasters import three_dep_urls

    return {"dem": three_dep_urls(route)}


__all__ = [
    "PLAN_LATENCY_BUDGET_S",
    "live_transit",
    "open_context",
    "pin_terrain",
    "plan_extractor",
    "remote_raster_map",
]
