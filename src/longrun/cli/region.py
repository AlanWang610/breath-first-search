"""Region build commands (scope 10.1, 13).

The build is five idempotent steps and this module grows one command per step as they
land. `load-osm` is step 1 and the one M2 left owed: six scorers report `unavailable` on
the `bay-urban` golden for want of a `ways` layer, `longrun freeze-fixture` is written and
tested and has nothing to freeze from.

Dev-only, and it says so by needing things CI does not have — the `ingest` extra, a 233 MB
extract and a live PostGIS:

    docker compose -f deploy/docker-compose.yml up -d
    uv run longrun load-osm data/osm/bayarea.osm.pbf --region bayarea
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from longrun.core.data.postgis import dsn_from_env, why_not_connected


def load_osm(
    pbf: Path = typer.Argument(..., help="OSM extract to load, clipped to the region."),
    region: str = typer.Option(..., "--region", help="Region name for meta.layer_vintage."),
    dsn: str | None = typer.Option(None, "--dsn", help="PostGIS connection string."),
    schema: str = typer.Option("osm", "--schema", help="Schema to load into."),
    source_url: str | None = typer.Option(
        None, "--source-url", help="Where the extract came from, recorded with the vintage."
    ),
    truncate: bool = typer.Option(
        False, "--truncate", help="Empty the tables first, for a rebuild from scratch."
    ),
) -> None:
    """Load an OSM extract into `<schema>.{ways,railways,nodes,amenities}` (ADR 0009, 0010).

    Idempotent by upsert on the OSM id, so re-running it is a no-op and two regions that
    share a boundary way agree about it rather than collide. `--truncate` is the escape
    hatch for a rebuild, and it is not the default because a second region's load would
    then silently destroy the first.
    """
    if not pbf.exists():
        typer.echo(f"error: no such file: {pbf}", err=True)
        raise typer.Exit(code=2)

    try:
        import psycopg
    except ImportError as exc:  # pragma: no cover - psycopg is a declared dependency
        typer.echo("error: psycopg is not installed", err=True)
        raise typer.Exit(code=2) from exc

    try:
        from longrun.core.data.osm import load_extract
    except ImportError as exc:
        typer.echo("error: the ingest extra is not installed: uv sync --extra ingest", err=True)
        raise typer.Exit(code=2) from exc

    target = dsn or dsn_from_env()
    try:
        connection = psycopg.connect(target, connect_timeout=10)
    except (psycopg.Error, UnicodeError) as exc:
        why = why_not_connected(target, exc)
        typer.echo(f"error: could not connect to the database: {why}", err=True)
        raise typer.Exit(code=2) from exc

    size_mb = pbf.stat().st_size / 1e6
    typer.echo(f"loading {pbf.name} ({size_mb:.0f} MB) into {schema} as region {region!r}")

    with connection:
        report = load_extract(
            pbf,
            connection,
            region=region,
            schema=schema,
            source_url=source_url,
            truncate=truncate,
        )

    for table, count in report.counts.items():
        typer.echo(f"  {schema}.{table}: {count:,} feature(s)")
    typer.echo(
        f"loaded {report.total:,} feature(s) in {report.elapsed_s:.0f}s, vintage {report.vintage}"
    )
    if report.total == 0:
        typer.echo("error: the extract produced no features", err=True)
        raise typer.Exit(code=1)
    if schema == "osm":
        load_tidal_areas(pbf, region=region, dsn=dsn, source_url=source_url)
        load_water_areas(pbf, region=region, dsn=dsn, source_url=source_url)


def load_tidal_areas(
    pbf: Path = typer.Argument(..., help="OSM extract of the region, as `load-osm` takes it."),
    region: str = typer.Option(..., "--region", help="Region name for meta.layer_vintage."),
    dsn: str | None = typer.Option(None, "--dsn", help="PostGIS connection string."),
    source_url: str | None = typer.Option(
        None, "--source-url", help="Where the extract came from, recorded with the vintage."
    ),
) -> None:
    """Load a region's beaches by the sea and tidal flats, and nothing else (ADR 0156).

    `load-osm` and a region build do this too. By itself it gives a region that is loaded already
    what it lacks: its streets, their levels and its graph are left as they are.
    """
    if not pbf.exists():
        typer.echo(f"error: no such file: {pbf}", err=True)
        raise typer.Exit(code=2)
    try:
        import osmium  # noqa: F401
    except ImportError as exc:
        typer.echo("error: the ingest extra is not installed: uv sync --extra ingest", err=True)
        raise typer.Exit(code=2) from exc
    from longrun.core.data.tidal_areas import load_tidal_areas as load

    with _connect(dsn) as connection:
        report = load(pbf, connection, region=region, source_url=source_url)
    typer.echo(f"{region}: {report.line()}, vintage {report.vintage}")


def load_water_areas(
    pbf: Path = typer.Argument(..., help="OSM extract of the region, as `load-osm` takes it."),
    region: str = typer.Option(..., "--region", help="Region name for meta.layer_vintage."),
    dsn: str | None = typer.Option(None, "--dsn", help="PostGIS connection string."),
    source_url: str | None = typer.Option(
        None, "--source-url", help="Where the extract came from, recorded with the vintage."
    ),
) -> None:
    """Load a region's lakes, rivers and sea, and nothing else (ADR 0157).

    `load-osm` and a region build do this too. By itself it gives a region that is loaded already
    what it lacks: its streets, their levels and its graph are left as they are.
    """
    if not pbf.exists():
        typer.echo(f"error: no such file: {pbf}", err=True)
        raise typer.Exit(code=2)
    try:
        import osmium  # noqa: F401
    except ImportError as exc:
        typer.echo("error: the ingest extra is not installed: uv sync --extra ingest", err=True)
        raise typer.Exit(code=2) from exc
    from longrun.core.data.water_areas import load_water_areas as load

    with _connect(dsn) as connection:
        report = load(pbf, connection, region=region, source_url=source_url)
    typer.echo(f"{region}: {report.line()}, vintage {report.vintage}")


def _connect(dsn: str | None) -> Any:
    """Open the build's database connection, or exit saying why it could not."""
    try:
        import psycopg
    except ImportError as exc:  # pragma: no cover - psycopg is a declared dependency
        typer.echo("error: psycopg is not installed", err=True)
        raise typer.Exit(code=2) from exc

    target = dsn or dsn_from_env()
    try:
        return psycopg.connect(target, connect_timeout=10)
    except (psycopg.Error, UnicodeError) as exc:
        why = why_not_connected(target, exc)
        typer.echo(f"error: could not connect to the database: {why}", err=True)
        raise typer.Exit(code=2) from exc


def load_tiger(
    region: str = typer.Option(..., "--region", help="Region name for meta.layer_vintage."),
    states: str = typer.Option(
        ..., "--states", help="Comma-separated two-digit state FIPS codes, e.g. 06,32."
    ),
    dsn: str | None = typer.Option(None, "--dsn", help="PostGIS connection string."),
    into: Path | None = typer.Option(None, "--into", help="Where downloads are cached."),
) -> None:
    """Load Census boundaries into `tiger.boundaries` (scope 13 step 4).

    States are required rather than defaulted: places are published per state, so a build
    has to know which states its polygon touches before it can ask for them. A region on a
    state line — scope 11 names one deliberately — passes both.
    """
    from longrun.core.data.national import load_tiger as run

    codes = [s.strip() for s in states.split(",") if s.strip()]
    if not codes:
        typer.echo("error: --states needs at least one FIPS code", err=True)
        raise typer.Exit(code=2)

    with _connect(dsn) as connection:
        counts = run(connection, region, codes, into=into)
    for what, count in counts.items():
        typer.echo(f"  {what}: {count:,} boundary(ies)")


def load_nhd(
    region: str = typer.Option(..., "--region", help="Region name for meta.layer_vintage."),
    huc4: str = typer.Option(..., "--huc4", help="Comma-separated HUC4 watershed codes."),
    dsn: str | None = typer.Option(None, "--dsn", help="PostGIS connection string."),
    into: Path | None = typer.Option(None, "--into", help="Where downloads are cached."),
) -> None:
    """Load NHD flowlines into `nhd.flowlines` (scope 7.6 water crossings).

    Per watershed, not per state: California's NHD download is 1,831 MB and the San
    Francisco Bay HUC4 is 121 MB for the same water a Bay Area region can reach.
    """
    from longrun.core.data.national import load_nhd as run

    codes = [s.strip() for s in huc4.split(",") if s.strip()]
    if not codes:
        typer.echo("error: --huc4 needs at least one watershed code", err=True)
        raise typer.Exit(code=2)

    with _connect(dsn) as connection:
        counts = run(connection, region, codes, into=into)
    for code, count in counts.items():
        typer.echo(f"  HUC4 {code}: {count:,} flowline(s)")


def load_gtfs(
    region: str | None = typer.Option(
        None, "--region", help="Region name for meta.layer_vintage. Default: the spec's."
    ),
    feeds: str | None = typer.Option(
        None, "--feeds", help="Comma-separated `id=path.zip` pairs, e.g. metro=data/gtfs/metro.zip."
    ),
    spec_path: Path | None = typer.Option(
        None, "--spec", help="Load the feeds a region spec declares, with their sources."
    ),
    dsn: str | None = typer.Option(None, "--dsn", help="PostGIS connection string."),
) -> None:
    """Summarise GTFS feeds into `gtfs.stops` (scope 7.7).

    One row per boardable stop carrying what serves it and when, for the corridor
    question, and since M26.5 the timetable by service beside it, which a freeze slices for
    a departure board (ADR 0065). See `core/data/gtfs.py`.

    Feeds are named rather than discovered: scope 13 asks for "all intersecting GTFS
    feeds", and discovery needs a registry with its own key and its own licence.

    `--spec` (M26.2) loads what a region spec declares - each feed with the url and terms
    written beside it - without re-running the rest of the region's layers step. `--feeds`
    names zips by hand and records no source.
    """
    from longrun.core.data.gtfs import FeedNotAZip, FeedSource, check_feed, usable_feeds
    from longrun.core.data.gtfs import load_gtfs as run

    if (feeds is None) == (spec_path is None):
        typer.echo("error: give exactly one of --feeds and --spec", err=True)
        raise typer.Exit(code=2)

    parsed: dict[str, Path] = {}
    sources: dict[str, FeedSource] | None = None
    if spec_path is not None:
        from longrun.regions.build import RegionSpec

        spec = RegionSpec.load(spec_path)
        region = region or spec.name
        parsed, refused = usable_feeds({name: feed.path for name, feed in spec.gtfs.items()})
        for line in refused:
            typer.echo(f"skipped {line}", err=True)
        sources = spec.gtfs
    if region is None:
        typer.echo("error: --region is required with --feeds", err=True)
        raise typer.Exit(code=2)

    for item in (feeds or "").split(",") if feeds else []:
        feed_id, _, location = item.strip().partition("=")
        if not feed_id or not location:
            typer.echo(f"error: expected id=path, got {item!r}", err=True)
            raise typer.Exit(code=2)
        path = Path(location)
        if not path.exists():
            typer.echo(f"error: no such feed: {path}", err=True)
            raise typer.Exit(code=2)
        # Before connecting: a web page saved as a zip is an input error, the same as a
        # missing file, and needs no database to say so (M26.1).
        try:
            check_feed(path)
        except FeedNotAZip as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(code=2) from exc
        parsed[feed_id] = path

    with _connect(dsn) as connection:
        counts = run(connection, region, parsed, sources=sources, log=typer.echo)
    for feed_id, count in counts.items():
        typer.echo(f"  {feed_id}: {count:,} stop(s)")
    if not any(counts.values()):
        typer.echo("error: no stop had a readable timetable", err=True)
        raise typer.Exit(code=1)


def region_terms(
    spec_path: Path = typer.Argument(..., help="Region spec YAML, whose `gtfs` holds them."),
    dsn: str | None = typer.Option(None, "--dsn", help="PostGIS connection string."),
) -> None:
    """Write a region file's transit terms and live addresses over the loaded ones (ADR 0135).

    A feed's licence, its link, its credit, its redistribution basis and where it publishes
    GTFS-realtime (ADR 0079), in `gtfs.feeds`: what a build would write, without fetching or
    loading a timetable. Nothing else is changed.
    """
    from longrun.core.data.gtfs import record_feed_terms
    from longrun.regions.build import RegionSpec

    spec = RegionSpec.load(spec_path)
    with _connect(dsn) as connection:
        changed, absent = record_feed_terms(connection, spec.name, spec.gtfs)
    count = f"{len(changed)} of {len(spec.gtfs)}"
    typer.echo(f"{spec.name}: terms and live addresses of {count} feed(s) written")
    for feed in changed:
        source = spec.gtfs[feed]
        live = {"trips": source.realtime_trips, "alerts": source.realtime_alerts}
        asked = " and ".join(what for what, url in live.items() if url)
        typer.echo(
            f"  {feed}: {source.licence or 'not recorded'}" + (f"; live {asked}" if asked else "")
        )
    if absent:
        typer.echo(f"  not loaded for {spec.name}, so left alone: {', '.join(absent)}")


def build_region(
    spec_path: Path = typer.Argument(
        ...,
        help="Region spec YAML, e.g. deploy/regions/<name>.yaml, or a polygon as GeoJSON.",
    ),
    dsn: str | None = typer.Option(None, "--dsn", help="PostGIS connection string."),
    manifest: Path | None = typer.Option(
        None, "--manifest", help="Where the build manifest is written. Defaults beside the spec."
    ),
    force: bool = typer.Option(False, "--force", help="Re-run steps a previous build finished."),
    only: str | None = typer.Option(
        None, "--only", help="Comma-separated step names to run, e.g. layers,coverage_report."
    ),
    refresh: str | None = typer.Option(
        None,
        "--refresh",
        help=(
            "Fetch sources again and re-run what reads them: `stale` for every one past its "
            "refresh cadence, `all`, or names, e.g. osm,gtfs."
        ),
    ),
    graph: bool = typer.Option(
        True, "--graph/--no-graph", help="Build the routing graph too. Needs a JDK."
    ),
    name: str | None = typer.Option(
        None, "--name", help="With a GeoJSON polygon: the region's name. Defaults to the file's."
    ),
) -> None:
    """Build a region: the five idempotent steps of scope 13.

    Resumable. A run that dies in step 2 picks up in step 2 rather than re-fetching a
    hundred megabytes of TIGER to get there, and a step whose input does not exist is
    recorded as `blocked` with the reason rather than skipped silently.

    Given a polygon rather than a spec (scope 10.1), the spec, router entry and graph config are
    derived from it first, as `region-init` does, and an existing region of that name is built
    from its own spec only if the polygon is the same.
    """
    from longrun.regions import freshness
    from longrun.regions.build import RegionSpec
    from longrun.regions.build import build_region as run

    if not spec_path.exists():
        typer.echo(f"error: no such region spec: {spec_path}", err=True)
        raise typer.Exit(code=2)
    if spec_path.suffix.lower() in (".geojson", ".json"):
        spec_path = _spec_for_polygon(spec_path, name)
    elif name is not None:
        typer.echo("error: --name goes with a GeoJSON polygon; a spec has its own name", err=True)
        raise typer.Exit(code=2)

    try:
        spec = RegionSpec.load(spec_path)
    except (ValueError, OSError) as exc:
        typer.echo(f"error: could not read {spec_path}: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    target = manifest or spec_path.with_suffix(".build.json")
    steps = [s.strip() for s in only.split(",")] if only else None
    typer.echo(f"building region {spec.name!r} from {spec_path}")

    with _connect(dsn) as connection:
        renew: list[str] | None = None
        if refresh is not None:
            asked = [s.strip() for s in refresh.split(",") if s.strip()]
            try:
                renew = freshness.resolve(asked, freshness.ages(connection, spec))
            except ValueError as exc:
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(code=2) from exc
            if not renew:
                typer.echo("nothing to refresh: every source is within its cadence")
                return
            typer.echo(f"refreshing {', '.join(renew)}")
        report = run(
            spec,
            connection,
            target,
            force=force,
            only=steps,
            skip=() if graph else ("graph",),
            refresh=renew,
            log=typer.echo,
        )

    typer.echo(f"manifest: {target}")
    failed = [name for name, record in report.steps.items() if record.status == "failed"]
    if failed:
        typer.echo(f"error: {', '.join(failed)} failed", err=True)
        raise typer.Exit(code=1)
    if not report.complete:
        typer.echo("incomplete: some steps have not run")


def _spec_for_polygon(polygon: Path, name: str | None) -> Path:
    """The spec for a polygon given to `build-region`, written by `region-init` if there is none."""
    import re

    from longrun.regions.build import RegionSpec

    region = name or re.sub(r"[^a-z0-9]+", "-", polygon.stem.lower()).strip("-")
    spec_path = Path(f"deploy/regions/{region}.yaml")
    if spec_path.exists():
        import geopandas as gpd

        given = gpd.read_file(polygon).to_crs(4326).union_all()
        if not RegionSpec.load(spec_path).shape().equals(given):
            typer.echo(
                f"error: region {region!r} exists with another polygon; give this one a --name, "
                f"or edit {spec_path}",
                err=True,
            )
            raise typer.Exit(code=2)
        return spec_path
    region_init(polygon, name=region, fetch=True, refresh=False, force=False)
    return spec_path


def region_status(
    region: str | None = typer.Argument(None, help="One region. Every spec without it."),
    dsn: str | None = typer.Option(None, "--dsn", help="PostGIS connection string."),
    as_json: bool = typer.Option(
        False, "--json", help="What each region loaded, as data. Asks the database nothing."
    ),
) -> None:
    """Say what each region loaded, who can be asked there, and how old its sources are.

    What loaded, at what resolution and under which adapters is read from what `build-region`
    recorded. The ages are asked of the database, against scope 5's refresh cadence. The map's
    region panel shows both. Changes nothing.

    Exits 1 unless everything was looked for, found, and is within its cadence, so a scheduled
    job can act on it. What is missing, or cannot be told, is not current.
    """
    from longrun.core.data.where import no_regions, regions_dir
    from longrun.regions.status import region_now, region_statuses, router_answers

    specs = regions_dir()
    found = [s for s in region_statuses(probe=router_answers) if region in (None, s.name)]
    if not found:
        typer.echo(
            f"error: no such region spec: {specs / f'{region}.yaml'}"
            if any(specs.glob("*.yaml"))
            else f"error: no region file was read: {no_regions()}",
            err=True,
        )
        raise typer.Exit(code=2)
    if as_json:
        typer.echo(json.dumps([s.model_dump(mode="json") for s in found], indent=2))
        return
    for status in found:
        for line in status.lines():
            typer.echo(line)

    behind = False
    # After what the build recorded, which is worth reading on a machine with no database.
    with _connect(dsn) as connection:
        for status in found:
            now = region_now(connection, specs / f"{status.name}.yaml")
            typer.echo(f"{status.name}, by source:")
            for line in now.lines():
                # A feed's gap the build found too is in the lines above.
                if line not in status.notes:
                    typer.echo(f"  {line}")
            behind = behind or now.behind
    if behind:
        raise typer.Exit(code=1)


def region_config(
    spec_path: Path | None = typer.Argument(
        None, help="Region spec YAML. Omitted, every region in the registry is written."
    ),
    check: bool = typer.Option(
        False, "--check", help="Report what would change and write nothing. Exits 1 on a diff."
    ),
) -> None:
    """Write `deploy/graphhopper/config-<region>-lts.yml` from the region spec (ADR 0026).

    Generated rather than copied. `config-phoenix-lts.yml` was a copy of the Bay Area's with
    two lines changed, and it still carried the Bay Area's extract command and bbox in its
    header — wrong from the moment it was written, and invisible because nobody re-reads a
    config they did not change.

    The output is committed, not written at run time: `GraphHopper.load()` compares the
    `profiles` string stored in a built graph against the configured one and refuses a
    mismatch, so a config that regenerated differently would take every built graph offline.
    `--check` is what CI runs.
    """
    from longrun.regions.build import RegionSpec
    from longrun.regions.routers import REGISTRY_PATH, load_registry, render_config

    registry = load_registry(REGISTRY_PATH)
    if not registry:
        typer.echo("error: no router registry at deploy/regions/routers.yaml", err=True)
        raise typer.Exit(code=2)

    if spec_path is not None:
        if not spec_path.exists():
            typer.echo(f"error: no such region spec: {spec_path}", err=True)
            raise typer.Exit(code=2)
        wanted = [(RegionSpec.load(spec_path).name, spec_path)]
    else:
        wanted = [(name, Path(f"deploy/regions/{name}.yaml")) for name in sorted(registry)]

    stale: list[str] = []
    for name, path in wanted:
        entry = registry.get(name)
        if entry is None:
            typer.echo(f"error: {name!r} is not in the router registry", err=True)
            raise typer.Exit(code=2)
        rendered = render_config(entry, path)
        target = entry.config_path
        current = target.read_text(encoding="utf-8") if target.exists() else None
        if current == rendered:
            typer.echo(f"{name}: {target} up to date (port {entry.port}, heap {entry.xmx})")
            continue
        stale.append(name)
        if check:
            typer.echo(f"{name}: {target} DIFFERS from the spec", err=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        # newline="" so the f-string's \n survive as LF on Windows too: .gitattributes
        # normalises the repo to LF, and a CRLF config would show as a diff on every checkout.
        with target.open("w", encoding="utf-8", newline="") as handle:
            handle.write(rendered)
        typer.echo(f"{name}: wrote {target} (port {entry.port}, admin {entry.admin_port})")

    if check and stale:
        typer.echo(
            f"error: {', '.join(stale)} differ from their specs; run `longrun region-config`",
            err=True,
        )
        raise typer.Exit(code=1)


def promote_adapter(
    jurisdiction_id: str = typer.Argument(..., help="tiger:county:29095 or padus:NPS."),
    name: str = typer.Option(..., "--name", help="What to call it in the draft."),
    url: str = typer.Option(..., "--url", help="Where the jurisdiction publishes."),
    kind: str = typer.Option("closures", "--kind", help="closures|trail_status|access_hours."),
    out: Path | None = typer.Option(None, "--out", help="Where to write the module."),
    notes: str | None = typer.Option(None, "--notes", help="What the extraction found."),
    bbox: str | None = typer.Option(
        None,
        "--bbox",
        help="W,S,E,N the page answers for; required for a park manager that is not federal.",
    ),
) -> None:
    """Draft an adapter for a jurisdiction, for a human to finish (scope 7.10).

    Writes a module that does **not** work and says so, and prints the `pyproject.toml` line
    somebody has to paste. Nothing is registered: automatic registration would let a guess
    about a URL become a source of record, which inverts the point of tiers.
    """
    from longrun.adapters.base import valid_jurisdiction_id
    from longrun.adapters.promote import draft_adapter, drafts_parse, needs_extent
    from longrun.core.models.jurisdiction import Jurisdiction

    if not valid_jurisdiction_id(jurisdiction_id):
        typer.echo(
            f"error: {jurisdiction_id!r} is not a jurisdiction id. Expected "
            f"tiger:{{state|county|place}}:{{geoid}} or padus:{{CODE}}[:{{statefp}}:{{manager}}].",
            err=True,
        )
        raise typer.Exit(code=2)
    if kind not in ("closures", "trail_status", "access_hours", "speed_survey", "park_facility"):
        typer.echo(f"error: unknown kind {kind!r}", err=True)
        raise typer.Exit(code=2)

    extent: tuple[float, float, float, float] | None = None
    if bbox is not None:
        try:
            west, south, east, north = (float(v) for v in bbox.split(","))
        except ValueError:
            typer.echo(f"error: --bbox {bbox!r} is not W,S,E,N", err=True)
            raise typer.Exit(code=2) from None
        extent = (west, south, east, north)

    level = "park" if jurisdiction_id.startswith("padus:") else jurisdiction_id.split(":")[1]
    try:
        draft = draft_adapter(
            Jurisdiction(
                id=jurisdiction_id,
                level=level,  # type: ignore[arg-type]
                name=name,
                source="padus" if jurisdiction_id.startswith("padus:") else "tiger",
            ),
            kind,  # type: ignore[arg-type]
            url,
            notes=notes,
            extent=extent,
        )
    except ValueError as exc:
        wanted = "; pass --bbox W,S,E,N" if extent is None and needs_extent(jurisdiction_id) else ""
        typer.echo(f"error: {exc}{wanted}", err=True)
        raise typer.Exit(code=2) from exc
    if not drafts_parse(draft):
        typer.echo("error: the draft did not parse; this is a bug in promote.py", err=True)
        raise typer.Exit(code=1)

    destination = out or Path("src") / Path(*draft.module_name.split(".")).with_suffix(".py")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(draft.source, encoding="utf-8")
    typer.echo(f"wrote {destination}")
    typer.echo("")
    typer.echo("Not registered. Review it, fill in fetch(), then add to pyproject.toml:")
    typer.echo('  [project.entry-points."longrun.adapters"]')
    typer.echo(f"  {draft.registration}")


def adapter_coverage(
    kind: str = typer.Option(
        "all", "--kind", help="closures|trail_status|access_hours|speed_survey|park_facility|all."
    ),
    state: str | None = typer.Option(
        None, "--state", help="Two-digit FIPS: list every jurisdiction in one state."
    ),
    largest: int = typer.Option(
        0, "--largest", help="Also list the N most populous places and their coverage."
    ),
    as_json: bool = typer.Option(False, "--json", help="The full table, for a diff or a test."),
) -> None:
    """Which adapter claims every US state, county and place, and can it be asked (M17).

    Nationwide is measured here, not asserted: a plan only resolves jurisdictions inside a
    frozen fixture, so this is the one place an adapter outside the built regions is ever
    counted. A key that is not set counts as not covered - the adapter exists and nothing
    can ask it.
    """
    from dataclasses import asdict
    from typing import get_args

    from longrun.adapters.registry import discover
    from longrun.core.models.features import FeatureKind
    from longrun.regions.coverage import (
        claimed_agencies,
        coverage_table,
        load_table,
        summarise,
        tier_four,
    )
    from longrun.regions.coverage import (
        largest as largest_places,
    )

    kinds = list(get_args(FeatureKind)) if kind == "all" else [kind]
    if any(k not in get_args(FeatureKind) for k in kinds):
        typer.echo(f"error: unknown kind {kind!r}", err=True)
        raise typer.Exit(code=2)

    from longrun.adapters.portals.catalog import decisions
    from longrun.adapters.portals.catalog import read as read_catalog

    adapters, failures = discover()
    table = load_table()
    rows = coverage_table(adapters, table, kinds)  # type: ignore[arg-type]
    # Tier 3's decisions, so `--largest` says why a place is uncovered as well as that it is.
    decided_by = decisions(read_catalog())
    summary = summarise(rows, table)
    agencies = {k: claimed_agencies(adapters, k) for k in kinds}  # type: ignore[arg-type]
    # Tier 4 beside the coverage, never in it (M22.21): a curated page is a reading waiting
    # on a model key, not a claim that anything was read.
    from longrun.adapters.extraction.pages import read as read_pages
    from longrun.agent.model import settings_from_env

    book = read_pages()
    pages = tier_four(book, kinds, readable=settings_from_env().available)

    if as_json:
        typer.echo(
            json.dumps(
                {
                    "summary": summary,
                    "agencies": agencies,
                    "failures": [asdict(f) for f in failures],
                    "tier_four": pages,
                    "page_failures": [asdict(f) for f in book.failures],
                    "rows": [asdict(r) for r in rows if state is None or r.statefp == state],
                },
                indent=2,
                sort_keys=True,
            )
        )
        return

    names = {e.statefp: e.name for e in table if e.level == "state"}
    for failure in [*failures, *book.failures]:
        typer.echo(f"load failure: {failure.name}: {failure.reason}")
    for k in kinds:
        typer.echo(f"\n{k}")
        four = pages.get(k)
        if four and (four["pages"] or four["refused"]):
            how = (
                "readable with the model key set"
                if four["readable"]
                else "no model key: a recorded reading replays, nothing new is read"
            )
            refused = ", ".join(f"{n} {why}" for why, n in four["refused"].items()) or "none"
            typer.echo(
                f"  tier 4 (pages.yaml, not counted as coverage): {four['pages']} page(s) for "
                f"{len(four['jurisdictions'])} jurisdiction(s), {how}; refused: {refused}"
            )
        if k in ("trail_status", "access_hours"):
            claimed = agencies[k]
            if not claimed:
                typer.echo("  no park agency is claimed by any adapter")
            for entry in claimed:
                flag = " (key not set)" if entry["key_missing"] else ""
                typer.echo(f"  {entry['agency']}: {entry['adapter']}, tier {entry['tier']}{flag}")
            continue
        s = summary[k]
        for tier, states in s["states_by_tier"].items():
            if states:
                typer.echo(f"  statewide at tier {tier}: {len(states)} - " + _states(states, names))
        if s["states_key_missing"]:
            typer.echo(
                f"  statewide, a better claimant's key not set: {len(s['states_key_missing'])} - "
                + _states(s["states_key_missing"], names)
            )
        typer.echo(f"  statewide with every key set: {len(s['states_claimed'])}")
        typer.echo(
            f"  no statewide claimant: {len(s['states_uncovered'])} - "
            + _states(s["states_uncovered"], names)
        )
        typer.echo(
            f"  population in a covered county: {s['county_population_share']:.1%}; "
            f"places covered: {s['places_covered']} of {s['places_total']}"
        )
        if own := s.get("own_roads"):
            typer.echo(
                f"  with a source for their own roads, and not only a state's: "
                f"{own['county']} counties, {own['place']} places"
            )
        if largest:
            for row in largest_places(rows, k, largest):  # type: ignore[arg-type]
                decided = decided_by.get((row.id, k))
                said = f" - catalog: {decided}" if decided else ""
                typer.echo(f"    {row.name} ({row.population:,}): {_how(row)}{said}")
        if state is not None:
            for row in rows:
                if row.kind == k and row.statefp == state:
                    typer.echo(f"    {row.id} {row.name}: {_how(row)}")

    townships = sum(summary["cousubs_uncoverable"].values())
    typer.echo(
        f"\n{townships:,} functioning county subdivisions (townships, New England towns) have "
        "no jurisdiction id level, so no adapter can be registered against them."
    )


def survey_portal(
    platform: str = typer.Argument(..., help="socrata or arcgis."),
    target: str = typer.Argument(
        ..., help="Socrata: the portal's domain. ArcGIS: a layer or service URL, or a search."
    ),
    dataset: str | None = typer.Option(None, "--dataset", help="Socrata: a dataset id."),
    query: str | None = typer.Option(None, "--query", help="Search instead of describing."),
    bbox: str | None = typer.Option(
        None, "--bbox", help="ArcGIS search: west,south,east,north in degrees."
    ),
) -> None:
    """What a portal dataset is, for deciding whether to adopt it - never writes (M21).

    Prints the dataset's name, when its rows last changed, its licence verbatim and whether
    a payload may be committed under it (ADR 0061), its columns and a `catalog.yaml` stub.
    `--query` searches instead: a Socrata domain's catalog, or ArcGIS Online inside a box.
    """
    import httpx

    from longrun.adapters.portals import survey

    try:
        if platform == "socrata" and query:
            lines = survey.search_socrata(target, query)
        elif platform == "socrata" and dataset:
            lines = survey.describe_socrata(target, dataset)
        elif platform == "arcgis" and query:
            if not bbox:
                typer.echo("error: an ArcGIS search needs --bbox", err=True)
                raise typer.Exit(code=2)
            lines = survey.search_arcgis(query, bbox)
        elif platform == "arcgis":
            lines = survey.describe_arcgis(target)
        else:
            typer.echo("error: socrata needs --dataset or --query; platforms are socrata|arcgis")
            raise typer.Exit(code=2)
    except httpx.HTTPError as exc:
        typer.echo(f"error: {type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    for line in lines:
        typer.echo(line)


def _how(row: Any) -> str:
    """One jurisdiction's coverage as a phrase: what answers, and what waits on a key."""
    if row.claimed_tier is None:
        how = "not covered"
    elif row.tier is None:
        how = f"claimed at tier {row.claimed_tier} ({', '.join(row.adapters)}), key not set"
    else:
        how = f"tier {row.tier} ({', '.join(row.adapters)})"
        if row.key_missing:
            how += f"; tier {row.claimed_tier} waits on a key"
    if row.partial:
        how += f"; partial: {', '.join(row.partial)}"
    return how


def _states(fips: list[str], names: dict[str, str]) -> str:
    return ", ".join(names.get(f, f) for f in fips) or "none"


def jurisdiction_table(
    sub_est: Path = typer.Argument(..., help="PEP sub-county totals, e.g. sub-est2023.csv."),
    co_est: Path = typer.Argument(..., help="PEP county totals, e.g. co-est2023-alldata.csv."),
    out: Path | None = typer.Option(None, "--out", help="Defaults to the packaged table."),
) -> None:
    """Rebuild the national jurisdiction table `adapter-coverage` reads (M17).

    From the Census Bureau's Population Estimates Program files, which are public domain:
    https://www2.census.gov/programs-surveys/popest/datasets/ (cities/totals and
    counties/totals). Deterministic, so a rebuild from the same files is the same bytes.
    """
    from longrun.regions.coverage import TABLE, build_table, write_table

    rows = build_table(sub_est, co_est)
    target = out or TABLE
    write_table(rows, target)
    typer.echo(f"wrote {len(rows)} jurisdictions to {target}")


def nps_units(
    boundaries: Path = typer.Argument(..., help="GeoJSON of the NPS LRD nps_boundary layer."),
    read_on: str = typer.Option(..., "--read-on", help="The date it was downloaded, ISO."),
    out: Path | None = typer.Option(None, "--out", help="Defaults to the packaged file."),
) -> None:
    """Rebuild the park-code boxes the NPS adapters choose parks by (M18, ADR 0054).

    From a GeoJSON download of the Land Resources Division's `nps_boundary` layer, a federal
    work and public domain (`adapters/portals/nps_units.py` names the service). Deterministic,
    so a rebuild from the same download and date is the same bytes.
    """
    from longrun.adapters.portals.nps_units import UNITS, build_units, write_units

    units = build_units(json.loads(boundaries.read_text(encoding="utf-8")), read_on=read_on)
    target = out or UNITS
    write_units(units, target)
    boxes = sum(len(b) for b in units["units"].values())
    typer.echo(f"wrote {len(units['units'])} units ({boxes} boxes) to {target}")


def _router_entry(region: str) -> Any:
    from longrun.regions.graphhopper import LaunchError, resolve_entry
    from longrun.regions.routers import REGISTRY_PATH, load_registry

    try:
        return resolve_entry(region, load_registry(REGISTRY_PATH))
    except LaunchError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc


def _run_jvm(argv: list[str]) -> None:
    import subprocess

    typer.echo("running: " + " ".join(argv))
    code = subprocess.run(argv, check=False).returncode  # noqa: S603 - argv we built
    if code:
        raise typer.Exit(code=code)


def router_jar() -> None:
    """Fetch the GraphHopper web jar into `data/graphhopper/`, checked against its sha1 (M27)."""
    from longrun.regions.graphhopper import JAR, JAR_URL, LaunchError, fetch_jar

    if JAR.exists():
        typer.echo(f"already present: {JAR}")
        return
    try:
        digest = fetch_jar()
    except LaunchError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"wrote {JAR} from {JAR_URL} (sha1 {digest})")


def router_import(
    region: str = typer.Argument(..., help="Region name from deploy/regions/routers.yaml."),
    force: bool = typer.Option(
        False, "--force", help="Replace an existing graph. Without it one is refused."
    ),
    xmx: str | None = typer.Option(
        None, "--xmx", help="Heap, e.g. 8g. Defaults to the registry's."
    ),
    config: Path | None = typer.Option(
        None, "--config", help="Another config for this region, e.g. ADR 0001's fallback."
    ),
) -> None:
    """Build a region's graph with the `lts` encoded value (ADR 0001). Replaces import-lts.ps1.

    Reads `JAVA_HOME` (else `java` on PATH) and the region's generated config. Refuses an
    existing graph without `--force`, because GraphHopper would load it and exit 0. A config with
    elevation reads the region's staged 3DEP ground, and stages it first if there is none. An
    existing graph is replaced once the new one is whole, and stays if it never is.
    """
    import subprocess
    from contextlib import nullcontext

    from longrun.regions.graphhopper import (
        ImportFailed,
        LaunchError,
        datareader_file,
        graph_location,
        grid_path,
        ground_grid,
        import_launch,
        java_executable,
        marks_no_sidewalk,
        run_import,
        settle,
        tagged_as,
        wants_ground,
    )

    entry = _router_entry(region)
    chosen = config or entry.config_path
    hilly = chosen.exists() and wants_ground(chosen)
    try:
        if chosen.exists():
            settle(graph_location(chosen))
        launch, stale = import_launch(
            entry,
            java=java_executable(),
            force=force,
            xmx=xmx,
            config=config,
            ground=grid_path(region) if hilly else None,
        )
    except LaunchError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(f"region:  {entry.region}\nconfig:  {launch.config}\ngraph:   {launch.graph}")
    if stale is not None:
        typer.echo("replaces the graph there once this one is whole (--force)")

    def run(argv: list[str]) -> int:
        typer.echo("running: " + " ".join(argv))
        return subprocess.run(argv, check=False).returncode  # noqa: S603 - argv we built

    dem, elevation = _extract_ground(region) if hilly else (None, None)
    levels = tagged_as(datareader_file(launch.config))
    built_from = {
        "graph": levels.read_text(encoding="utf-8").strip() if levels.exists() else None,
        "elevation": elevation,
        "region": region,
    }
    try:
        with ground_grid(region, dem) if dem else nullcontext():
            run_import(launch, built_from, run)
    except ImportFailed as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=exc.code or 1) from exc
    if not marks_no_sidewalk(launch.graph):
        typer.echo(
            "no road in this graph is marked as having no sidewalk: nobody mapped one here, or "
            "the extract was tagged before that was written, and `build-region` tags it again"
        )


def _extract_ground(region: str) -> tuple[Path, str]:
    from longrun.core.data.rasters import terrain_root
    from longrun.regions.build import RegionSpec
    from longrun.regions.terrain import graph_ground

    spec = RegionSpec.load(Path(f"deploy/regions/{region}.yaml"))
    dem, vintage = graph_ground(
        region, spec.osm_bbox or spec.bounds(), root=terrain_root(), log=typer.echo
    )
    typer.echo(f"ground:  {dem} ({vintage})")
    return dem, vintage


def router_serve(
    region: str = typer.Argument(..., help="Region name from deploy/regions/routers.yaml."),
    xmx: str | None = typer.Option(
        None, "--xmx", help="Heap, e.g. 2g. Defaults to the registry's."
    ),
    config: Path | None = typer.Option(
        None, "--config", help="Another config for this region, e.g. ADR 0001's fallback."
    ),
    docker: bool = typer.Option(
        False, "--docker", help="Serve it in a container of its own, detached (scope 4.4)."
    ),
) -> None:
    """Serve a region's graph with the stock jar on its registry port (ADR 0026).

    Replaces run.ps1. Refuses a missing graph rather than letting the stock jar import one.
    """
    from longrun.regions.graphhopper import (
        LaunchError,
        container_launch,
        graph_location,
        java_executable,
        serve_launch,
        settle,
    )

    entry = _router_entry(region)
    chosen = config or entry.config_path
    try:
        if chosen.exists():
            settle(graph_location(chosen))
        launch = (
            container_launch(entry, xmx=xmx, config=config)
            if docker
            else serve_launch(entry, java=java_executable(), xmx=xmx, config=config)
        )
    except LaunchError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    where = (
        f"{entry.url}/  (admin http://{entry.host}:{entry.admin_port}/)"
        if config is None
        else f"the port {launch.config} names"
    )
    typer.echo(f"region:    {entry.region}\nconfig:    {launch.config}\nlistening: {where}")
    if docker:
        import os
        import subprocess

        try:
            done = subprocess.run(launch.argv, check=False, env={**os.environ, **launch.env})
        except FileNotFoundError as exc:
            typer.echo("error: no `docker` on PATH", err=True)
            raise typer.Exit(code=2) from exc
        raise typer.Exit(code=done.returncode)
    _run_jvm(launch.argv)


def _national(url: str, name: str, refresh: bool) -> Path:
    """A national index cached under data/national, fetched once unless --refresh."""
    from longrun.regions.inputs import fetch

    target = Path("data/national") / name
    if refresh or not target.exists():
        fetch(url, target)
    return target


def region_init(
    polygon: Path = typer.Argument(..., help="GeoJSON with the region's polygon."),
    name: str = typer.Option(..., "--name", help="Region name: lower case, digits, dashes."),
    fetch: bool = typer.Option(
        False,
        "--fetch",
        help="Also download and clip the OSM extract and download the GTFS feeds.",
    ),
    refresh: bool = typer.Option(
        False, "--refresh", help="Re-download the national indexes rather than reuse them."
    ),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing spec of this name."),
) -> None:
    """Write a region spec, router entry and graph config from a polygon alone (M30, scope 13).

    Derives the OSM extract (Geofabrik's index), HUC4 basins (the USGS Watershed Boundary
    Dataset), GTFS feeds (the Mobility Database catalog), a port and a heap. What none of
    them can answer - FCC coverage, a feed's redistribution grant - is left out and said.
    """
    import re
    import shutil
    from datetime import date

    import geopandas as gpd
    import httpx

    from longrun.regions import init as derive
    from longrun.regions.routers import REGISTRY_PATH, load_registry, render_config

    if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", name):
        typer.echo(f"error: {name!r} is not a region name (lower case, digits, dashes)", err=True)
        raise typer.Exit(code=2)
    spec_path = Path(f"deploy/regions/{name}.yaml")
    registry = load_registry(REGISTRY_PATH)
    if (spec_path.exists() or name in registry) and not force:
        typer.echo(f"error: region {name!r} exists; --force to overwrite its spec", err=True)
        raise typer.Exit(code=2)
    if not polygon.exists():
        typer.echo(f"error: no such polygon: {polygon}", err=True)
        raise typer.Exit(code=2)

    frame = gpd.read_file(polygon).to_crs(4326)
    shape = frame.geometry.union_all()
    minx, miny, maxx, maxy = (round(float(v), 6) for v in shape.bounds)
    bounds = (minx, miny, maxx, maxy)
    typer.echo(f"region {name!r}: box {minx},{miny},{maxx},{maxy}")

    notes: list[str] = []
    index = json.loads(
        _national(derive.GEOFABRIK_INDEX, "geofabrik-index-v1.json", refresh).read_text()
    )
    if derive.outside_us(shape, index):
        typer.echo(
            f"error: {polygon} is outside the US. Terrain, basins, traffic counts, parks and "
            "place boundaries are read from federal sources that stop there",
            err=True,
        )
        raise typer.Exit(code=2)
    extracts = derive.choose_extracts(shape, index)
    typer.echo(
        "  osm: "
        + (" + ".join(e.id for e in extracts) or f"no {derive.MOST_PARTS} extracts cover it")
    )

    try:
        answer = httpx.get(derive.WBD_HUC4_QUERY, params=derive.wbd_params(bounds), timeout=60)
        answer.raise_for_status()
        basins = derive.basins_from_wbd(answer.json())
    except (httpx.HTTPError, ValueError) as exc:
        basins = []
        notes.append(f"huc4: the WBD service did not answer ({exc}); declare by hand")
    typer.echo("  huc4: " + (", ".join(f"{b.huc4} {b.name}" for b in basins) or "none"))

    catalog = derive.read_catalog(
        _national(derive.MDB_CATALOG, "mdb-feeds_v2.csv", refresh).read_text(encoding="utf-8")
    )
    feeds, dropped = derive.feeds_from_catalog(catalog, bounds)
    notes.extend(f"gtfs: {line}" for line in dropped)
    typer.echo(
        "  gtfs: " + (", ".join(f.key for f in feeds) or "none") + f" ({len(dropped)} left out)"
    )

    extract_mb: float | None = None
    if fetch and extracts:
        from longrun.regions.clip import clip_extracts
        from longrun.regions.inputs import fetch as download
        from longrun.regions.inputs import fetch_feed

        sources: list[Path] = []
        for extract in extracts:
            source = Path("data/osm") / extract.filename
            if not source.exists():
                typer.echo(f"  downloading {extract.url}")
                download(extract.url, source, md5_url=extract.md5_url)
            sources.append(source)
        extract_mb = clip_extracts(
            sources,
            Path(f"data/osm/{name}.osm.pbf"),
            bounds,
            log=lambda line: typer.echo(f"  {line}"),
        ).size_mb
        for feed in feeds:
            why = fetch_feed(
                feed.key,
                [url for url in (feed.url, feed.mirror_url) if url],
                Path(f"data/gtfs/{name}/{feed.key}.zip"),
                log=typer.echo,
            )
            if why is not None:
                notes.append(f"gtfs: {feed.key} did not download ({why}); its entry stays")

    port = derive.next_port(entry.port for key, entry in registry.items() if key != name)
    xmx = derive.heap_for(extract_mb)
    found = derive.Derived(
        name=name,
        bounds=bounds,
        extracts=extracts,
        basins=basins,
        feeds=feeds,
        port=port,
        xmx=xmx,
        notes=notes,
    )

    spec_path.parent.mkdir(parents=True, exist_ok=True)
    polygon_target = spec_path.with_suffix(".geojson")
    if polygon.resolve() != polygon_target.resolve():
        shutil.copyfile(polygon, polygon_target)
    spec_path.write_text(
        derive.render_spec(found, polygon_file=polygon_target.name, on=date.today()),
        encoding="utf-8",
    )
    if name not in registry:
        with REGISTRY_PATH.open("a", encoding="utf-8") as out:
            out.write(f"\n{derive.quoted(name)}:\n  port: {port}\n  xmx: {xmx}\n")
    entry = load_registry(REGISTRY_PATH)[name]
    entry.config_path.write_text(render_config(entry, spec_path), encoding="utf-8")

    typer.echo(f"wrote {spec_path}, {polygon_target}, {entry.config_path}")
    typer.echo(f"  port {entry.port}, heap {entry.xmx}")
    for note in notes:
        typer.echo(f"  left out: {note}")
    typer.echo(
        f"next:\n  uv run longrun build-region {spec_path}\n  uv run longrun router-serve {name}"
    )


def register(app: typer.Typer) -> None:
    app.command("region-init")(region_init)
    app.command("router-jar")(router_jar)
    app.command("router-import")(router_import)
    app.command("router-serve")(router_serve)
    app.command("load-osm")(load_osm)
    app.command("load-tidal-areas")(load_tidal_areas)
    app.command("load-water-areas")(load_water_areas)
    app.command("load-tiger")(load_tiger)
    app.command("load-nhd")(load_nhd)
    app.command("load-gtfs")(load_gtfs)
    app.command("region-terms")(region_terms)
    app.command("build-region")(build_region)
    app.command("region-status")(region_status)
    app.command("region-config")(region_config)
    app.command("promote-adapter")(promote_adapter)
    app.command("adapter-coverage")(adapter_coverage)
    app.command("survey-portal")(survey_portal)
    app.command("jurisdiction-table")(jurisdiction_table)
    app.command("nps-units")(nps_units)
