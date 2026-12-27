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
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from longrun.core.data.cache import SqliteCache, cache_file, cache_path_from_env
from longrun.core.data.file_store import FileLayerStore, FileRasterStore, LayerNotFound
from longrun.core.data.postgis import DEFAULT_LAYER_TABLES, DSN_ENV_VAR, dsn_from_env
from longrun.core.data.rasters import MOSTLY_HELD, StagedTerrain, staged_terrain
from longrun.core.data.timetable import FileTimetable
from longrun.core.data.where import data_dir, no_regions, no_terrain
from longrun.core.geo.skylines import SKYLINES_FILE, SkylineStore
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import LatLon, RoutePoint
from longrun.core.models.plan import SnapshotPins
from longrun.core.models.profile import PreferenceProfile
from longrun.core.models.request import TimeWindow
from longrun.core.preferences.standing import Standing, load_standing

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.base import Cache
    from longrun.core.routing.cached import CachedRouter

#: Scope 6.4: "target end-to-end latency <= ~3 min". Enforced from M5.2 rather than only
#: measured by two `slow` tests - scope 8.1 runs up to five rounds of rerouting and
#: re-scoring, so the first thing that can overrun the target is the loop.
PLAN_LATENCY_BUDGET_S = 180.0

#: The same clock for re-scoring a plan that is already stored: moving its start, editing its
#: line, comparing other lines past a stretch. Longer, because stopping one early is worth
#: nothing - the stored plan stays readable meanwhile, and a pass cut short is not written over
#: it (`versions.store_rescored`). 20 km takes about 200 s on a busy machine.
RESCORE_LATENCY_BUDGET_S = 600.0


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
    standing: Standing | None = None,
    drawn: bool = False,
    again: bool = False,
) -> Iterator[ScorerContext]:
    """Open the one context a plan is scored against, and close its cache afterwards.

    Held open with `with`: the SQLite connection is otherwise left to the garbage collector,
    and on Windows an unclosed handle keeps a file lock, so a leaked one can stop the next
    run - or a test's `tmp_path` cleanup - from removing the file.

    `cache` and `budget` can be supplied by a caller that needed them *before* the context
    - generate mode does, because the router is wrapped in the cache and the route has to
    exist before a context can be built around it. A supplied cache is not closed here: it
    belongs to whoever opened it.

    `standing` is read from beside the profile unless it is given.

    `drawn` says a router was asked for this plan (`Plan.had_router`). It is then on the
    context again, so a refresh keeps the crew's driving times the plan was made with.

    `again` asks every service that has news again, for a refresh.
    """
    standing = load_standing() if standing is None else standing
    # Precedence: an explicit path, then LONGRUN_CACHE_DIR, then the runner's own directory. A
    # golden route pins its cassette in the route directory and passes it here.
    budget = budget or Budget(latency_budget_s=latency_budget_s)
    with (
        _cache_for(cache_path, offline, root, cache) as cache,
        _layers_for(route, root, snapshot, offline, budget, cache) as (layers, timetable),
    ):
        # Scope 6.4: every source in the manifest carries a vintage. The store is what the
        # scorers ask, so the pins go in here rather than being stitched on afterwards - a
        # coverage entry then reports the vintage of the data it actually read.
        for layer, vintage in snapshot.layer_vintages.items():
            layers.set_vintage(layer, vintage)

        # A region's own rasters, when most of the route is in one (ADR 0089, 0090) - or all of
        # it, where the caller let the rest be read over the network. Not in a replay, whose
        # answer may not depend on what this machine has staged.
        replay = is_replay(root, offline)
        staged = (
            None if replay else staged_terrain(route, least=1.0 if remote_rasters else MOSTLY_HELD)
        )
        if staged is not None:
            pin_terrain(snapshot, staged, root)
        elif not (replay or remote_rasters or (root / "dem.tif").exists()) and (
            why := no_terrain()
        ):
            budget.note(f"no terrain: {why}. Climbs and the shade of hills were not worked out")
        # Off unless asked. A local fixture of the same name still wins, so this only fills
        # gaps - and a GDAL /vsicurl/ read bypasses the cache, the budget and
        # LONGRUN_OFFLINE, which is a hole worth keeping deliberate (ADR 0007).
        remote = remote_raster_map(route, remote_rasters)
        # Imported here rather than at module scope so `longrun --version` does not pay for
        # entry-point scanning, and so a third-party adapter that will not import cannot
        # break a command that never asked for one. `discover()` reports rather than raises,
        # but the import itself is still work nobody asked for on most invocations.
        from longrun.adapters.registry import build_registry

        dated = is_dated(cache, root, offline)
        if hasattr(cache, "own"):
            cache.own = offline and dated
        if hasattr(cache, "tell"):
            cache.tell(budget.note)
        if again and hasattr(cache, "ask_again"):
            cache.ask_again()
        ctx = ScorerContext(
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
            made_on=datetime.now().date() if dated else None,
            made_at=datetime.now(UTC) if dated else None,
            coverage=CoverageManifest(),
            profile=profile,
            budget=budget,
            snapshot=snapshot.layer_vintages,
            features=build_registry(
                cache,
                budget,
                offline=offline,
                extractor=plan_extractor(search=not offline, budget=budget),
            ),
            utc_offset_hours=utc_offset,
            start_window=start_window,
            router=_named_router(cache, budget, snapshot, replay),
            timetable=timetable,
            skylines=_skylines_for(cache, root),
            standing=standing,
        )
        from longrun.regions.routers import covering, router_along

        if drawn:
            ctx.router = router_along(route, ctx, graph=snapshot.graph_identity)
        if not replay:
            ctx.matcher = covering(route, ctx, graph=snapshot.graph_identity)
        yield ctx


def is_dated(cache: Any, root: Path, offline: bool) -> bool:
    """Whether a plan is made today: any but the replay of a recording. Offline it is then made from
    what a runner's own cache was told, and says so."""
    return not is_replay(root, offline) or is_own_cache(cache)


def runners_cache(
    path: Path | str | None = None, *, offline: bool = False, root: Path | None = None
) -> SqliteCache:
    """The cache a command answers from, which knows from the first question whose it is.

    A name is looked up before there is a plan, and said "not in the cassette" to somebody who
    has none. `root` is where the layers are: only frozen ones make a cache a recording.
    """
    cache = SqliteCache(cache_file(path), offline=offline)
    cache.own = offline and is_dated(cache, data_dir(root), offline)
    if not offline and is_own_cache(cache):
        cache.forget_old()
    return cache


def is_own_cache(cache: Cache) -> bool:
    """Whether this is the runner's own cache and not a recording somebody named.

    A plan made offline from the first is made today, from what was heard before. One made from a
    recording is a replay, and has no today.
    """
    path, own = getattr(cache, "path", None), cache_path_from_env()
    if path is None or not isinstance(own, Path):
        return False
    # One file has many spellings: `~`, a link, `x/../x`.
    return bool(Path(path).resolve() == own.resolve())


#: Set `LONGRUN_POSTGIS_DSN` to this to plan without a database at all.
NO_DATABASE = "none"

#: A database on this machine answers in milliseconds; one that is down should not cost a
#: plan its first ten seconds.
CONNECT_TIMEOUT_S = 3


def reads_files(root: Path) -> bool:
    """Whether a layer directory is a fixture: it carries at least one frozen layer.

    A fixture is complete as it stands - a layer it lacks is one nobody froze, and filling
    the gap from whatever database this machine runs would make a golden depend on it.
    """
    from longrun.core.data.file_store import LAYER_SUFFIXES

    return root.is_dir() and any(
        (root / f"{layer}{suffix}").exists()
        for layer in DEFAULT_LAYER_TABLES
        for suffix in LAYER_SUFFIXES
    )


def is_replay(root: Path, offline: bool) -> bool:
    """Whether a run is a recording played back: offline, over the layers frozen beside it.

    Offline alone asks no service outside this machine. The region's database, its terrain and
    the skylines kept from other plans are on it, and a plan made offline reads them as any plan
    does (ADR 0116). Reading none of them, it asked the router about a map with no name, and
    the same command with the same cache stopped at a line it held.
    """
    return offline and reads_files(root)


@contextmanager
def region_database(root: Path) -> Iterator[Any | None]:
    """A read-only connection to the region database, or None where a plan reads files.

    None as well when nothing answers, and `_layers_for` is what says so on the sheet: a
    machine with no PostGIS can still route, and the plan it gets has no map in it.
    """
    if reads_files(root) or os.environ.get(DSN_ENV_VAR, "").strip() == NO_DATABASE:
        yield None
        return
    import psycopg

    from longrun.core.data.live import STATEMENT_LIMIT_S

    try:
        connection = psycopg.connect(
            dsn_from_env(),
            connect_timeout=CONNECT_TIMEOUT_S,
            autocommit=True,
            # A machine that has gone closes nothing, and a read would wait hours for it. Asked
            # after 10 s of silence, a live one answers however long its query takes.
            keepalives_idle=10,
            keepalives_interval=5,
            keepalives_count=3,
            # Every query is planned for the place it asks about. Left to itself the server plans
            # one for any place at its eleventh asking, and the signals along 100 km, a quarter
            # of a second ten times over, were then given up on after twenty (ADR 0125). Nor is
            # one compiled: the ground a detour adds is a few rows the server takes for millions,
            # and it spent longer on that than on reading them.
            options="-c default_transaction_read_only=on -c plan_cache_mode=force_custom_plan "
            f"-c jit=off -c statement_timeout={STATEMENT_LIMIT_S * 1000:.0f}",
        )
    except (psycopg.Error, UnicodeError):
        # An address that does not parse as well: its error quotes it, password and all.
        # `longrun region-status` says which of the two it is.
        yield None
        return
    try:
        yield connection
    finally:
        connection.close()


def region_of(points: Sequence[LatLon]) -> str | None:
    """The region holding both ends of a line, whether or not a router was asked."""
    from longrun.regions.routers import region_for, region_specs

    return region_for([points[0], points[-1]], region_specs()).region


def pin_snapshot(snapshot: SnapshotPins, points: Sequence[LatLon], root: Path) -> SnapshotPins:
    """The snapshot, with every vintage the region database holds (scope 6.4).

    Called *before* the router is wrapped in the cache: the graph identity is part of the
    key a route is recorded under, so a snapshot pinned afterwards would file this week's
    routes under last week's graph.
    """
    region = snapshot.region or region_of(points)
    if region is None:
        return snapshot
    with region_database(root) as connection:
        if connection is None:
            return snapshot
        from longrun.core.data.live import RegionSource, pin_region

        try:
            source = RegionSource(region, connection=connection)
            return source.ask(lambda: pin_region(snapshot, connection, region))
        except LayerNotFound:
            # Said on the sheet by `_layers_for`, which asks the same database.
            return snapshot


@contextmanager
def _layers_for(
    route: Any, root: Path, snapshot: SnapshotPins, offline: bool, budget: Budget, cache: Any
) -> Iterator[tuple[Any, Any]]:
    """The layer store and timetable a plan reads: a fixture's files, or the region's tables.

    Until M34 this was always the files, so a live plan on a built region read no map at all
    and reported no flags (ADR 0090).
    """
    region = None if reads_files(root) else snapshot.region or region_of(route.points)
    # The live half asks nothing unless the run is near and its feed publishes (ADR 0079).
    live = live_transit(cache, budget, offline=offline)
    with region_database(root) as connection:
        if connection is not None and region is not None:
            from longrun.core.data.live import RegionLayerStore, RegionSource, RegionTimetable

            source = RegionSource(region, budget.degradation.append, connection)
            layers = RegionLayerStore(connection, region, source, budget)
            present = layers.has_layer("transit_stops")
            if not layers.has_layer("ways") and source.lost is None:
                budget.degradation.append(
                    f"no map: the database holds no ways for {region}, so nothing that reads OSM "
                    "was scored"
                )
            yield layers, RegionTimetable(connection, present, live=live, source=source)
            return
        if not reads_files(root):
            budget.degradation.append(
                "no map layers: "
                + (
                    _in_no_region()
                    if region is None
                    else f"the region database for {region} did not answer"
                )
                + ", so nothing that reads OSM, parks, transit or water was scored"
            )
        # A `FileTimetable` whether or not a slice is there: a corridor frozen before M26 has
        # none, and every board it is asked for says `no_timetable` rather than nothing.
        yield FileLayerStore(root), FileTimetable(root, live=live)


def _in_no_region() -> str:
    """Why a route has no region: none is there, or none was found to look in."""
    from longrun.regions.routers import region_specs

    if region_specs():
        return "no built region contains this route"
    return f"no region file was read ({no_regions()})"


@contextmanager
def open_transit(
    lat: float, lon: float, *, root: Path, cache: Any, offline: bool = False
) -> Iterator[tuple[Any, Any]]:
    """The stops and the timetable near one point, from wherever a plan there reads them."""
    from longrun.core.models.geometry import Route, RoutePoint

    points = [
        RoutePoint(lat=lat, lon=lon, cum_dist_m=0.0),
        RoutePoint(lat=lat + 1e-5, lon=lon, cum_dist_m=1.1),
    ]
    here = Route(id="here", points=points)  # a metre long, because a route has two ends
    with _layers_for(here, root, SnapshotPins(), offline, Budget(), cache) as found:
        yield found


def _named_router(
    cache: Any, budget: Budget, snapshot: SnapshotPins, replay: bool
) -> CachedRouter | None:
    """The router the environment names, for the drive times of a line no router drew.

    Only one named outright. Guessing a region's default port would make a plan's crew table
    depend on what else is running on the machine.
    """
    from longrun.core.routing.cached import CachedRouter
    from longrun.core.routing.graphhopper import URL_ENV_VAR, GraphHopperRouter

    url = os.environ.get(URL_ENV_VAR, "").strip()
    if replay or not url:
        return None
    return CachedRouter(GraphHopperRouter(url), cache, budget, graph=snapshot.graph_identity)


def live_transit(cache: Any, budget: Budget | None = None, *, offline: bool = False) -> Any:
    """The live half of a timetable, on the wall clock (ADR 0079).

    The one clock here that is not the plan's: whether an agency's feed can say anything about
    a run depends on when the plan is made. `core/` reads no clock, so it is handed one.

    It is read once, at the first question. The feeds' answers are kept by the minute, so a plan
    of three minutes asked each of them up to four times and had to be made again in the same
    four; and its boards were of different moments.
    """
    from longrun.core.data.realtime import LiveTransit

    read: list[datetime] = []

    def moment() -> datetime:
        if not read:
            now = datetime.now(UTC).isoformat()
            said = now if budget is None else budget.decided("live now", now)
            read.append(datetime.fromisoformat(said))
        return read[0]

    return LiveTransit(cache, budget, offline=offline, now=moment)


def plan_extractor(*, search: bool = False, budget: Budget | None = None) -> Any:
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

    `budget` is the plan's, which knows whether it follows another: that plan's pages and readings
    are then had again, with no model and whether or not there is a key for one here.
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
        searched_then=budget is not None
        and budget.decided("tier 4 searches", searcher is not None and read is not None),
    )


@contextmanager
def _cache_for(
    named: Path | None, offline: bool, root: Path, existing: SqliteCache | None
) -> Iterator[SqliteCache]:
    """Own a cache, or borrow one. A borrowed cache outlives this context."""
    if existing is not None:
        yield existing
        return
    with runners_cache(named, offline=offline, root=root) as opened:
        yield opened


def _skylines_for(cache: SqliteCache, root: Path) -> SkylineStore | None:
    """Where this plan's skylines are kept, or None where nothing should be.

    Never beside a fixture, whose directory is committed, and whose replay may not depend on what
    this machine has already worked out.
    """
    if cache.path is None or reads_files(root):
        return None
    return SkylineStore(cache.path.parent / SKYLINES_FILE, date.today())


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


def today_at(place: LatLon | RoutePoint | None = None) -> date:
    """The day it is now: at a place where one is known, and by this machine's clock elsewhere.

    A command about a stored plan or a line knows where the runner is. This machine may be a
    server on UTC, which is in tomorrow from the late afternoon on in California: "refresh for
    tomorrow" would then move the run by two days.
    """
    from longrun.core.geo.solar import local_day

    now = _now()
    if place is None:
        return now.astimezone().date()
    return local_day(now, place.lat, place.lon)


def _now() -> datetime:
    return datetime.now(UTC)


def remote_raster_map(route: Any, enabled: bool) -> dict[str, list[str]]:
    """National raster URLs, or nothing at all when remote reads were not asked for."""
    if not enabled:
        return {}
    from longrun.core.data.rasters import three_dep_urls

    return {"dem": three_dep_urls(route)}


__all__ = [
    "PLAN_LATENCY_BUDGET_S",
    "RESCORE_LATENCY_BUDGET_S",
    "is_replay",
    "live_transit",
    "open_context",
    "pin_snapshot",
    "pin_terrain",
    "plan_extractor",
    "runners_cache",
    "region_database",
    "remote_raster_map",
    "today_at",
]
