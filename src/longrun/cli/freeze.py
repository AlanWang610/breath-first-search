"""`longrun freeze-fixture` — turn a live corridor into committed test fixtures (scope 11).

The mechanism the whole test strategy rests on. Most scorers need PostGIS for ground
truth, but the test suite must not touch a database and CI has no service containers. The
resolution is to run the corridor queries **once**, against the real thing, and commit
what came back: a golden route's GeoPackage is then literally the answer PostGIS gave,
rather than a hand-drawn approximation of it that drifts from the production path.

That is only true because the freeze goes through `PostGISLayerStore` rather than issuing
its own SQL. The same corridor geometry, the same predicate, the same tag flattening as a
scorer would get — so anything the fixture does not contain is something a scorer would
not have seen either. A freeze with a private query would be a second implementation, and
a fixture that agreed with nothing.

`network`-marked wherever it is exercised, and never run in CI.

    docker compose -f deploy/docker-compose.yml up -d
    uv run longrun freeze-fixture route.gpx --out tests/golden/routes/bay-urban/fixtures
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer

from longrun.core.data.air import route_air_quality
from longrun.core.data.airnow import route_airnow
from longrun.core.data.alerts import route_alerts
from longrun.core.data.cache import SqliteCache
from longrun.core.data.fcc_lte import route_lte
from longrun.core.data.file_store import FileLayerStore, FileRasterStore, _resolution_m
from longrun.core.data.forecast import DEFAULT_SPACING_M, route_forecast
from longrun.core.data.postgis import (
    DEFAULT_LAYER_TABLES,
    PostGISLayerStore,
    dsn_from_env,
    why_not_connected,
)
from longrun.core.geo.gpx import GpxError, gpx_read
from longrun.core.geo.segments import corridor
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.plan import SnapshotPins
from longrun.core.models.profile import PreferenceProfile

if TYPE_CHECKING:  # pragma: no cover
    from geopandas import GeoDataFrame

    from longrun.core.models.geometry import Corridor

#: Layers whose features are points, and so are fetched with the point query. Everything
#: else goes through `polygons_intersecting`, which in `PostGISLayerStore` is the same
#: `ST_Intersects` against the same corridor polygon — the three method names on the
#: protocol describe what a *scorer* is asking, not three different predicates.
POINT_LAYERS = frozenset({"nodes", "amenities", "places", "transit_stops"})

#: The layers a fixture carries. Fewer than `DEFAULT_LAYER_TABLES` on purpose: freezing a
#: layer no scorer reads inflates the corridor extract for nothing, and the cap on
#: committed fixture size is what keeps the golden suite fast.
#:
#: `railways` and `flowlines` joined when `hazards` landed and started reading them.
#: `boundaries` joined in M4, when jurisdiction discovery stopped being something only a
#: region build did. The note that used to stand here - "no *scorer* reads it ... both of
#: which have a live database" - was true until `closures` needed to know whose closure
#: feed to consult, and a golden route has no database at all.
DEFAULT_LAYERS: tuple[str, ...] = (
    "ways",
    "nodes",
    "amenities",
    "places",
    "parks",
    "railways",
    "tidal_areas",
    "water_areas",
    "flowlines",
    "transit_stops",
    "transit_timetable",
    "boundaries",
)

#: Freeze targets that are not a `LayerStore` layer. `transit_timetable` is the slice of the
#: timetable a fixture's stops board from (M26.7), written as `transit_timetable.json` and
#: read through the `Timetable` seam rather than as a layer (ADR 0065).
FILE_TARGETS = frozenset({"transit_timetable"})

#: Boundary levels a fixture carries. States are excluded deliberately: every row of
#: `tiger.boundaries` carries `statefp`, so a route's state is a column read off the
#: counties it crosses, and a state polygon is megabytes of coastline for a fact already
#: in hand. `FROZEN_BOUNDARY_LEVELS` is why adding `boundaries` costs kilobytes.
FROZEN_BOUNDARY_LEVELS = frozenset({"county", "place"})


def _everything_in_corridor(store: PostGISLayerStore, layer: str, box: Corridor) -> GeoDataFrame:
    """Every feature of a layer meeting the corridor, whatever its geometry type.

    Point layers are asked with no `kinds` filter, so the fixture holds what a scorer
    *could* ask for rather than only what today's scorers do — a fixture pruned to the
    current kind lists would have to be re-frozen every time a scorer learns a new one.
    """
    if layer in POINT_LAYERS:
        return store.points_in_corridor(box, [], layer=layer)
    frame = store.polygons_intersecting(box, layer)
    if layer == "boundaries" and "level" in frame.columns:
        # See FROZEN_BOUNDARY_LEVELS: a state polygon is the whole coastline of California
        # to establish a fact `statefp` already carries on every county row.
        frame = frame[frame["level"].isin(FROZEN_BOUNDARY_LEVELS)]
    return frame


def _write_layer(frame: GeoDataFrame, path: Path) -> int:
    """Write one layer, dropping columns GeoPackage cannot carry.

    Two kinds of column go: values GDAL cannot hold (below), and **names that differ only
    in case**. A GeoPackage is SQLite and its column names are case-insensitive, so a
    corridor carrying both OSM's `fixme` and `FIXME` - which a wide one always does -
    fails the whole write with `FieldError: Error adding field 'FIXME'`. The first spelling
    wins, which is the one a scorer asking `tags.get("fixme")` would have read anyway.
    """
    seen: set[str] = set()
    keep: list[str] = []
    for column in frame.columns:
        if column == frame.geometry.name:
            keep.append(column)
            continue
        lowered = column.lower()
        if lowered in seen or not _is_simple(frame[column]):
            continue
        seen.add(lowered)
        keep.append(column)
    trimmed = frame[keep]
    packed = path.with_name(f"{path.name}.zip")
    # Both, or a layer that crossed the line since the last freeze would leave its old copy
    # beside the new one, and the store reads the unzipped one first.
    for stale in (path, packed):
        stale.unlink(missing_ok=True)
    trimmed.to_file(path, driver="GPKG")
    if path.stat().st_size > PACK_ABOVE_BYTES:
        pack_layer(path)
    return len(trimmed)


#: A frozen layer over this is committed zipped. Smaller ones are left as they are: `ogrinfo`
#: and a database browser open a plain GeoPackage, and there is nothing to save.
PACK_ABOVE_BYTES = 1024 * 1024


def pack_layer(path: Path) -> Path:
    """Replace a GeoPackage with a zip of it, the same bytes whenever it is packed."""
    from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

    packed = path.with_name(f"{path.name}.zip")
    # A fixed date, or packing one layer twice would be a change to commit.
    member = ZipInfo(path.name, (1980, 1, 1, 0, 0, 0))
    member.compress_type = ZIP_DEFLATED
    with ZipFile(packed, "w") as archive:
        archive.writestr(member, path.read_bytes(), compresslevel=9)
    path.unlink()
    return packed


def _is_simple(column: Any) -> bool:
    """Whether a column holds scalars a GeoPackage column can hold.

    A nested `jsonb` value survives tag flattening as a dict, and GDAL will either refuse
    it or stringify it inconsistently. Dropping it is honest; a scorer reading it would
    have to handle the same thing coming back as a string from the fixture and as a dict
    from the database, which is exactly the divergence the equivalence test forbids.
    """
    return not any(isinstance(value, dict | list) for value in column.head(50))


def _clip_dem(source: str, box: Corridor, path: Path) -> float:
    """Window the DEM to the corridor bbox, and report its ground resolution in metres.

    The resolution is a manifest pin, not a detail: scope 6.4 lets the ray-cast degrade
    to a coarser raster under the time budget, so a plan has to record which rung it
    actually ran on.
    """
    import rasterio
    from rasterio.windows import from_bounds

    with rasterio.open(source) as src:
        # Snapped to whole source pixels. An unsnapped float window rounds on read, so two
        # clips of the same raster with slightly different bounds can land on a different
        # pixel grid - and then the same route samples different cells and reports a
        # different elevation gain. A frozen fixture has to be reproducible from its bounds.
        window = from_bounds(
            box.bbox.min_lon, box.bbox.min_lat, box.bbox.max_lon, box.bbox.max_lat, src.transform
        )
        window = window.round_offsets(op="floor").round_lengths(op="ceil")
        array = src.read(1, window=window, boundless=True, fill_value=src.nodata)
        profile = src.profile | {
            "height": array.shape[0],
            "width": array.shape[1],
            "transform": src.window_transform(window),
            "compress": "lzw",
            "predictor": 3,
            "driver": "GTiff",
        }
        with rasterio.open(path, "w", **profile) as dst:
            dst.write(array, 1)
        # Shared with FileRasterStore so a frozen fixture's recorded resolution and the
        # one a later run reads back are the same number, converted the same way.
        return _resolution_m(src) or 0.0


def freeze_fixture(
    gpx_path: Path = typer.Argument(..., help="Route whose corridor to freeze."),
    out: Path = typer.Option(..., "--out", help="Fixture directory to write."),
    dsn: str | None = typer.Option(None, "--dsn", help="PostGIS connection string."),
    schema: str | None = typer.Option(
        None, "--schema", help="Read every layer from this schema instead of its default."
    ),
    layers: str = typer.Option(
        ",".join(DEFAULT_LAYERS), "--layers", help="Comma-separated layers to freeze."
    ),
    buffer_m: float = typer.Option(400.0, "--buffer-m", help="Corridor buffer (scope 5)."),
    dem: str | None = typer.Option(
        None,
        "--dem",
        help="DEM to clip: a path or a /vsicurl/ URL. A remote one may not exit; see below.",
    ),
    region: str | None = typer.Option(
        None,
        "--region",
        help="Region whose vintages to pin. Default: the route's snapshot.json `region`.",
    ),
    timetable_for: Path | None = typer.Option(
        None,
        "--timetable-for",
        help="Slice the timetable for only the stops this plan.json asked boards for.",
    ),
) -> None:
    """Freeze a route's corridor from PostGIS into committed fixtures.

    **A `--dem` over `/vsicurl/` writes everything and then does not exit.** Observed on
    Windows while freezing `kc-stateline`: every layer, the clipped GeoTIFF and
    `snapshot.json` were complete, and the process then sat at **zero CPU for half an hour**.
    GDAL keeps its CURL handles alive past the `with rasterio.open(...)` block, so the
    interpreter never finishes tearing down.

    The output is complete when the last line prints. Kill it. What makes this worth writing
    down rather than shrugging at is the second-order effect: two such processes left over
    from an earlier session held `Scripts/longrun.exe` open and made `uv sync` fail with
    "Access is denied", which looks nothing like its cause.

    Not worked around with `os._exit`, which would risk truncating a buffered write to save
    a keystroke on a command run once per region."""
    try:
        import psycopg
    except ImportError as exc:  # pragma: no cover - psycopg is a declared dependency
        typer.echo("error: psycopg is not installed", err=True)
        raise typer.Exit(code=2) from exc

    try:
        route = gpx_read(gpx_path, route_id=gpx_path.stem)
    except GpxError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    wanted = [name.strip() for name in layers.split(",") if name.strip()]
    unknown = [
        name for name in wanted if name not in DEFAULT_LAYER_TABLES and name not in FILE_TARGETS
    ]
    if unknown:
        typer.echo(
            f"error: no table mapped for {', '.join(unknown)}; "
            f"known layers are {', '.join(sorted({*DEFAULT_LAYER_TABLES, *FILE_TARGETS}))}",
            err=True,
        )
        raise typer.Exit(code=2)

    target = dsn or dsn_from_env()
    try:
        connection = psycopg.connect(target, connect_timeout=10)
    except (psycopg.Error, UnicodeError) as exc:
        why = why_not_connected(target, exc)
        typer.echo(f"error: could not connect to the database: {why}", err=True)
        raise typer.Exit(code=2) from exc

    out.mkdir(parents=True, exist_ok=True)
    box = corridor(route, buffer_m=buffer_m)
    pins = SnapshotPins()
    snapshot = out.parent / "snapshot.json"
    # M26.3: a vintage is asked of the region the route is in. Unscoped, it was the newest
    # row for the schema anywhere, and `ozarks-thin` pinned Boston's feed.
    region = region or _snapshot_region(snapshot)
    refrozen: set[str] = set()

    with connection:
        # `--schema` is the option `PostGISLayerStore`'s `tables` parameter exists for: a
        # region build loading into a staging schema, or a test working in a throwaway
        # one, without a code change and without a second set of SQL.
        tables = (
            {
                name: f"{schema}.{table.partition('.')[2]}"
                for name, table in DEFAULT_LAYER_TABLES.items()
            }
            if schema
            else None
        )
        store = PostGISLayerStore(connection, tables=tables, region=region)
        for layer in wanted:
            if layer in FILE_TARGETS:
                continue
            # A layer that does not exist is reported and skipped, never written as an
            # empty file: an empty GeoPackage in a fixture is indistinguishable from a
            # corridor that genuinely contains nothing, and scope 3.6 needs those apart.
            if not store.has_layer(layer):
                typer.echo(f"skipped {layer}: no such table in this database")
                continue
            frame = _everything_in_corridor(store, layer, box)
            count = _write_layer(frame, out / f"{layer}.gpkg")
            refrozen.add(layer)
            if layer == "transit_stops":
                vintage = _transit_vintage(store, frame, pins)
            else:
                vintage = store.vintage(layer)
            if vintage is not None:
                pins.layer_vintages[layer] = vintage
                # Scope 6.4 asks for the extract date by name, and until the OSM loader
                # existed there was nothing to read it from. `ways` is the layer that
                # carries it: every other OSM layer came out of the same file.
                if layer == "ways":
                    pins.osm_extract_date = vintage
                    # And its traffic counts and posted speeds are on the ways.
                    pins.hpms_vintage = store.schema_vintage("hpms")
            typer.echo(f"froze {layer}: {count} features, vintage {vintage or 'unrecorded'}")

        if "transit_timetable" in wanted:
            only = None if timetable_for is None else asked_stops(timetable_for)
            _freeze_timetable(connection, store, box, out, schema or "gtfs", pins, only=only)
            refrozen.add("transit_timetable")

    if dem:
        pins.dem_resolution_m = _clip_dem(dem, box, out / "dem.tif")
        typer.echo(f"froze dem: {pins.dem_resolution_m:.0f} m resolution")

    merged = _merge_pins(snapshot, pins, refrozen=refrozen)
    snapshot.write_text(merged.model_dump_json(indent=2) + "\n", encoding="utf-8")
    typer.echo(f"wrote {snapshot}")


def _freeze_timetable(
    connection: Any,
    store: PostGISLayerStore,
    box: Corridor,
    out: Path,
    schema: str,
    pins: SnapshotPins,
    *,
    only: list[str] | None = None,
) -> None:
    """Write the timetable slice for the stops this fixture carries (M26.7).

    `only` narrows it to the stops a plan asked boards for (M26.13). A corridor through a bus
    network is hundreds of stops - boston-winter's 400 m holds 291, and their slice is 16 MB,
    twice the headroom ADR 0031 leaves - while its plan asks about nine. Which stops a plan
    asks about does not depend on the timetable (`transit` takes the nearest stop, `bailouts`
    the nearest served one by the summary), so a slice taken from a plan scored without one
    covers the plan scored with it.

    The stops come from the fixture's own `transit_stops.gpkg` when it has one, so the slice
    answers for exactly the stops a scorer will be handed; otherwise from the corridor. A
    corridor with no stop writes no slice, and removes a stale one: no file is what
    `FileTimetable` reads as `no_timetable`, and a board is only asked for at a stop.
    """
    import geopandas as gpd

    from longrun.core.data.gtfs import timetable_slice
    from longrun.core.data.timetable import SLICE_FILE, write_slice

    stops_file = out / "transit_stops.gpkg"
    if only is not None:
        frame = gpd.GeoDataFrame({"stop_key": only})
    elif stops_file.exists():
        frame = gpd.read_file(stops_file)
    elif store.has_layer("transit_stops"):
        frame = store.points_in_corridor(box, [], layer="transit_stops")
    else:
        frame = gpd.GeoDataFrame()
    keys = list(frame["stop_key"]) if "stop_key" in frame.columns else []
    path = out / SLICE_FILE
    timetable = timetable_slice(connection, keys, schema=schema)
    if not timetable.stops:
        if path.exists():
            path.unlink()
        typer.echo("froze transit_timetable: no stop in this fixture, so no slice")
        return
    size = write_slice(timetable, path)
    vintage = "+".join(timetable.feeds[feed].vintage for feed in sorted(timetable.feeds))
    if vintage:
        pins.layer_vintages["transit_timetable"] = vintage
    typer.echo(
        f"froze transit_timetable: {len(timetable.stops)} stops, "
        f"{len(timetable.departures):,} departures, {size / 1024:.0f} KB, vintage {vintage}"
    )


def asked_stops(plan_path: Path) -> list[str]:
    """The stops a stored plan asked departure boards for, from its scorers' `departures`."""
    from longrun.core.models.plan import Plan

    plan = Plan.model_validate_json(plan_path.read_text(encoding="utf-8"))
    boards = [board for result in plan.results for board in result.departures]
    # Where another agency's bus was the answer, the stop it was asked of as well.
    return sorted({key for b in boards for key in (b.stop_key, b.asked_key) if key})


def _snapshot_region(snapshot: Path) -> str | None:
    """The region a route's `snapshot.json` already records, if it records one."""
    if not snapshot.exists():
        return None
    try:
        return SnapshotPins.model_validate_json(snapshot.read_text(encoding="utf-8")).region
    except (ValueError, OSError):
        return None


def _transit_vintage(store: Any, frame: GeoDataFrame, pins: SnapshotPins) -> str | None:
    """The vintage of the feeds a frozen `transit_stops` frame actually holds (M26.3).

    Read off the frame's `feed` column rather than asked of the region: a pin is a statement
    about what the fixture contains, and a corridor with six BART stations holds BART whatever
    else its region loaded. An empty frame holds no feed and pins none - `null`, which is the
    true answer for a corridor no agency serves, where `gtfs-bart` was another region's.

    Also writes `gtfs_feed_versions`, which scope 6.4 names and nothing filled until now.
    """
    if frame.empty or "feed" not in frame.columns:
        return None
    vintages: list[str] = []
    for feed in sorted({str(value) for value in frame["feed"].dropna()}):
        vintage = store.source_vintage("transit_stops", f"gtfs_{feed}")
        if vintage is None:
            # Loaded before M26.2, with no row of its own: say so rather than guess a version.
            vintage = f"gtfs-{feed}@unrecorded"
        vintages.append(vintage)
        pins.gtfs_feed_versions[feed] = vintage.partition("@")[2]
    return "+".join(vintages) or None


def _merge_pins(
    snapshot: Path, fresh: SnapshotPins, *, refrozen: set[str] | None = None
) -> SnapshotPins:
    """Fold this run's pins into whatever the route already recorded.

    A freeze names its layers, so most runs re-freeze *some* of them. Writing the pins
    whole would then silently drop every pin this run did not produce — re-freezing the
    vector layers would erase `dem_resolution_m`, which scope 6.4 requires the manifest to
    carry and which nothing downstream would notice was missing.

    A route's `snapshot.json` also carries hand-written `extra` notes ("canopy not fetched:
    the tile index is 15 MB and this corridor is downtown"). Those are provenance a
    reviewer wrote, and no freeze should be able to delete them. Delete the file to start
    clean; that is the deliberate act, and overwriting is not.

    **A layer this run re-froze takes this run's pin, including having none** (M26.3). The
    old rule only ever added, so re-freezing `ozarks-thin`'s empty stop layer could never
    remove the `gtfs-mbta` pin it should not have had. `refrozen` is the layers this run
    wrote; for those, an absent fresh pin removes the old one.
    """
    if not snapshot.exists():
        return fresh

    try:
        previous = SnapshotPins.model_validate_json(snapshot.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        typer.echo(f"warning: could not read {snapshot}, replacing it: {exc}", err=True)
        return fresh

    merged = previous.model_copy(deep=True)
    for layer in refrozen or set():
        if layer not in fresh.layer_vintages:
            merged.layer_vintages.pop(layer, None)
    if "transit_stops" in (refrozen or set()):
        merged.gtfs_feed_versions = dict(fresh.gtfs_feed_versions)
    merged.layer_vintages.update(fresh.layer_vintages)
    merged.extra.update(fresh.extra)
    if fresh.dem_resolution_m is not None:
        merged.dem_resolution_m = fresh.dem_resolution_m
    if fresh.canopy_version is not None:
        merged.canopy_version = fresh.canopy_version
    if fresh.osm_extract_date is not None:
        merged.osm_extract_date = fresh.osm_extract_date
        merged.hpms_vintage = fresh.hpms_vintage
    return merged


def freeze_cassette(
    gpx_path: Path = typer.Argument(..., help="Route whose forecast to record."),
    date: datetime = typer.Option(..., "--date", formats=["%Y-%m-%d"], help="Run date."),
    out: Path = typer.Option(..., "--out", help="Cassette file to write (cache.sqlite)."),
    spacing_m: float = typer.Option(
        DEFAULT_SPACING_M, "--spacing-m", help="Distance between forecast sites."
    ),
    fixtures: Path | None = typer.Option(
        None, "--fixtures", help="Layer directory, for the adapter pass."
    ),
    with_adapters: bool = typer.Option(
        False, "--with-adapters", help="Also record jurisdiction adapter responses."
    ),
    with_routes: bool = typer.Option(
        False, "--with-routes", help="Also record router answers: map-match and detours."
    ),
    with_extraction: bool = typer.Option(
        False,
        "--with-extraction",
        help="Also record tier-4 readings - never page text. Implies --with-adapters; billed.",
    ),
    router_url: str | None = typer.Option(None, "--router", help="GraphHopper base URL."),
    graph: str | None = typer.Option(
        None, "--graph", help="Graph identity for the route cache key, e.g. the extract date."
    ),
) -> None:
    """Record a route's forecast into a cassette a golden run can replay.

    The same argument as `freeze-fixture`: this calls the *same* `route_forecast` a scorer
    calls, so the cassette is literally what the API answered and holds exactly the keys a
    scorer will ask for. A hand-written one would be a second implementation of the key
    derivation and would drift the first time a rounding rule changed.

    A forecast for a past date can never be re-fetched, so record before the day arrives
    and treat the file as permanent. That is also why a golden pins an absolute date.
    """
    try:
        route = gpx_read(gpx_path, route_id=gpx_path.stem)
    except GpxError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    if with_extraction:
        # A reading is a model call per adopted page, so a recording that asks for readings
        # with no model to make them would record nothing and say "recorded" (M22.15).
        from longrun.agent.model import settings_from_env

        settings = settings_from_env()
        if not settings.available:
            typer.echo(f"error: --with-extraction reads pages: {settings.missing_reason}", err=True)
            raise typer.Exit(code=2)
        with_adapters = True

    # The forecast and air-quality passes read no layers, so this defaulted to the route
    # directory and nobody noticed. An adapter pass needs `boundaries` and `parks`, which
    # live in `<route>/fixtures/`, so the directory has to be nameable.
    root = fixtures if fixtures is not None else gpx_path.parent

    out.parent.mkdir(parents=True, exist_ok=True)
    with SqliteCache(out, offline=False) as cache:
        ctx = ScorerContext(
            layers=FileLayerStore(root),
            rasters=FileRasterStore(root),
            cache=cache,
            clock=FrozenClock(date),
            coverage=CoverageManifest(),
            profile=PreferenceProfile(),
            budget=Budget(),
        )
        # The whole local day, whatever hour the plan starts: west of Greenwich its evening
        # is the next UTC day, which is a key of its own (ADR 0075).
        whole_day = [date, date + timedelta(hours=23)]
        forecast = route_forecast(route, ctx, date.date(), also=whole_day, spacing_m=spacing_m)
        # Air quality is a second endpoint on its own grid, so it is a second set of keys.
        # Recorded here rather than in a separate command because a golden needs both, and
        # a cassette that carries one and not the other is a route that half-scores. PurpleAir
        # is left out on purpose: its terms forbid passing its data on, and a cassette does.
        air = route_air_quality(route, ctx, date.date(), etas=whole_day)
        airnow = route_airnow(route, ctx, date.date(), air.utc_offset_hours)
        lte = route_lte(route, ctx)
        # What is in force now, so only for a run NWS can speak for: a past day records nothing.
        ctx.made_on, ctx.made_at = datetime.now().date(), datetime.now(UTC)
        warnings = route_alerts(route, ctx, date.date())
        adapters = (
            _record_adapters(route, ctx, date, readings=with_extraction) if with_adapters else None
        )
        routes = _record_routes(route, ctx, router_url, graph) if with_routes else None
        recorded = len(cache.keys())

    for site in forecast.sites:
        state = site.provider if site.hours else f"none ({site.reason})"
        typer.echo(f"  site {site.site.index} at {site.site.cum_dist_m / 1000:.1f} km: {state}")
    typer.echo(f"  air quality: {sum(1 for s in air.sites if s.hours)} of {len(air.sites)} site(s)")
    typer.echo(
        f"  airnow: {len(airnow.areas)} area(s) near, {len(airnow.monitors)} PM2.5 monitor(s)"
        + "".join(f"; {r}" for r in (airnow.forecast_reason, airnow.observed_reason) if r)
    )
    typer.echo(f"  lte map: {'; '.join(lte.reasons) or 'read for every carrier'}")
    typer.echo(
        f"  weather warnings: {len(warnings.alerts)} on the line, {len(warnings.zones)} zone(s)"
        + "".join(f"; {reason}" for reason in warnings.reasons)
    )
    for line in [*(adapters or []), *(routes or [])]:
        typer.echo(f"  {line}")
    asked = ctx.budget.api_calls_used + ctx.budget.router_calls_used
    typer.echo(f"wrote {out}: {recorded} key(s), {asked} API call(s)")
    if not forecast.answered and not air.answered:
        typer.echo("error: nothing was recorded", err=True)
        raise typer.Exit(code=1)


def _record_routes(route: Any, ctx: Any, url: str | None, graph: str | None) -> list[str]:
    """Record what the router says about this route, through the production wrapper.

    `freeze-fixture`'s argument once more: this goes through `CachedRouter`, so the
    recorded keys are the ones a plan will ask for. A hand-written route cassette would be
    a second implementation of the key derivation and would drift the first time the
    rounding rule changed.

    What gets recorded is the map-match - which is what generate mode needs before it can
    score anything - and a detour around the middle of the route, which is what scope 8.1
    step 6 asks for and the only thing that lets a golden exercise the loop offline.
    """
    from longrun.core.routing.cached import CachedRouter
    from longrun.core.routing.graphhopper import GraphHopperRouter

    router = CachedRouter(GraphHopperRouter(url), ctx.cache, ctx.budget, graph=graph)
    lines: list[str] = []

    try:
        matched, way_ids = router.map_match(route)
    except Exception as exc:  # noqa: BLE001 - a recording pass reports, it does not fail
        lines.append(f"map match: {type(exc).__name__}: {exc}")
    else:
        known = sum(1 for w in way_ids if w is not None)
        lines.append(f"map match: {len(matched.points)} point(s), {known} way id(s)")

    span = (route.length_m * 0.40, route.length_m * 0.50)
    try:
        found = router.alternatives(route, span, k=1)
    except Exception as exc:  # noqa: BLE001
        lines.append(f"detour: {type(exc).__name__}: {exc}")
    else:
        # An empty answer is reported and not recorded - `alternatives` turns an outage
        # into the same empty list a genuinely undetourable span produces, and a cassette
        # that pinned one as the other would be permanent.
        lines.append(
            f"detour around {span[0] / 1000:.1f}-{span[1] / 1000:.1f} km: "
            + (f"{found[0].length_m / 1000:.2f} km" if found else "none offered")
        )
    return lines


def _record_adapters(route: Any, ctx: Any, when: datetime, *, readings: bool = False) -> list[str]:
    """Record every jurisdiction adapter this route would ask, into the same cassette.

    The same argument as the forecast pass: this goes through the *production* registry, so
    what lands in the cassette is exactly the keys a scorer will ask for. A hand-written one
    would be a second implementation of the key derivation and would drift the first time a
    rounding rule changed.

    A WZDx feed for a past date can no more be re-fetched than a forecast can, so record
    before the pinned date arrives and treat the file as permanent.
    """
    from longrun.adapters.extraction.model import READ_TOOL
    from longrun.adapters.extraction.text import PAGE_TOOL
    from longrun.adapters.registry import build_registry
    from longrun.core.data.cache import RoutedCache, SqliteCache
    from longrun.core.data.jurisdictions import (
        SCORED_KINDS,
        jurisdictions_for,
        route_jurisdictions,
    )
    from longrun.core.geo.segments import corridor, corridor_polygon
    from longrun.runtime import plan_extractor

    scan = route_jurisdictions(route, ctx)
    if not scan.jurisdictions:
        return [f"adapters: nothing to ask - {'; '.join(scan.reasons) or 'no jurisdictions'}"]

    # The extractor a plan asks (M22.11), so recording asks what replaying will. A page's
    # text may never enter a cassette (ADR 0063), so it goes to a scratch cache thrown away
    # when this returns. A reading - the facts read, never the page - enters the cassette
    # only when the recording asks for it by name (`--with-extraction`, M22.15); otherwise
    # it goes to the scratch cache too.
    kept_out = (PAGE_TOOL,) if readings else (PAGE_TOOL, READ_TOOL)
    cache = RoutedCache(ctx.cache, SqliteCache(), kept_out)
    registry = build_registry(cache, ctx.budget, offline=False, extractor=plan_extractor())
    polygon = corridor_polygon(corridor(route))
    lines: list[str] = []
    # The questions a plan will put, and only those: each kind asks the jurisdictions its
    # scorer asks, so nothing is recorded that no replay will read.
    for kind in SCORED_KINDS:
        asked = jurisdictions_for(kind, scan)
        if not asked:
            lines.append(f"{kind}: no jurisdiction of this kind on the route")
            continue
        found = registry.fetch(kind, asked, polygon, when.date())
        answered = sum(1 for a in found.answers if a.checked)
        lines.append(
            f"{kind}: {answered} of {len(found.answers)} jurisdiction(s) answered, "
            f"{len(found.features)} feature(s)"
        )
    return lines


def register(app: typer.Typer) -> None:
    app.command("freeze-fixture")(freeze_fixture)
    app.command("freeze-cassette")(freeze_cassette)
