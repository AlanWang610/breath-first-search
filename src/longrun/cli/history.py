"""`longrun ingest-history` - run history becomes a pacing curve (scope 6.2).

Local-first and enforced rather than promised (scope 3.7): the files are read where they
sit - a Strava export straight out of its zip - nothing is copied, only derived curves are
written, and the first and last 500 m of every activity are dropped before anything looks
at where it was.

`--remote-rasters` is the one exception to "nothing leaves the machine", and it is off
unless asked, as it is for `repair` and `plan`: it reads 3DEP over the network, so which
one-degree tiles a history covers, and which blocks of them, reach USGS's public bucket.
It is worth asking for, because a watch's altimeter understates hills and a plan grades
on terrain. Known roads are matched by each run's own region's router, which is on this
machine unless a `LONGRUN_GRAPHHOPPER_URL_<REGION>` says it is elsewhere.

Writes nothing unless asked. A derivation printed and not saved is the useful default for
the first run, when what a person wants to know is whether the numbers look like them.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.pacing.curves import PacingCurves
    from longrun.core.pacing.history import Activity, ElevationSource

#: The grade bins printed for a person to check against their own sense of their running.
SHOWN_BINS = range(-12, 14, 2)


def ingest_history(
    source: Path = typer.Argument(
        ...,
        help="A Strava or Garmin export (.zip or its unzipped folder), a folder of "
        ".fit/.gpx/.tcx files, or one file.",
    ),
    profile_path: Path | None = typer.Option(None, "--profile", help="Preference profile YAML."),
    router_url: str | None = typer.Option(
        None,
        "--router",
        help="GraphHopper base URL, for the accepted-road set. Default: each run's region's own.",
    ),
    remote_rasters: bool = typer.Option(
        False,
        "--remote-rasters",
        help="Grade on 3DEP terrain read over the network, as plans do, not device elevation.",
    ),
    race: list[str] = typer.Option(
        [], "--race", help="Id of an activity that was a race, to leave out. Repeatable."
    ),
    save: bool = typer.Option(
        False, "--save", help="Write the curves and what they imply to the profile."
    ),
) -> None:
    """Derive a pacing curve from run history."""
    from longrun.core.pacing.history import ingest
    from longrun.core.preferences.inferred import inferred_entries
    from longrun.core.preferences.standing import save_accepted, standing_dir
    from longrun.core.preferences.store import describe_entry, load_profile, save_entry

    if not source.exists():
        typer.echo(f"error: {source} does not exist", err=True)
        raise typer.Exit(code=2)

    activities, notes = read_source(source)
    unknown = sorted(set(race) - {a.activity_id for a in activities})
    if unknown:
        typer.echo(f"error: no activity called {', '.join(unknown)}", err=True)
        raise typer.Exit(code=2)

    elevation: ElevationSource = "device"
    if remote_rasters:
        activities, uncovered, tiles = _on_terrain(activities)
        elevation = "terrain"
        typer.echo(
            f"terrain: 3DEP elevation from {tiles} tile(s); {uncovered} activity(ies) had "
            "none (outside the US, on a tile edge, or all inside the privacy trim)"
        )
    else:
        notes.append(
            "grades use the device's own elevation, which understates hills: pass "
            "--remote-rasters to grade on the 3DEP terrain a plan is scored on"
        )

    from longrun.core.pacing.population import DRIFT_FROM_M
    from longrun.core.routing.graphhopper import GraphHopperRouter
    from longrun.regions.routers import RegionRouters

    router: Any = RegionRouters() if router_url is None else GraphHopperRouter(router_url)

    history = ingest(activities, router=router, elevation=elevation, races=race)
    curves = history.curves

    typer.echo(f"provenance: {curves.provenance}")
    typer.echo(f"longest effort: {(curves.longest_effort_m or 0) / 1000:.1f} km")
    typer.echo(f"flat speed: {curves.flat_speed_ms:.3f} m/s ({_pace(curves.flat_speed_ms)})")
    whose = (
        ""
        if (curves.longest_effort_m or 0) >= DRIFT_FROM_M
        else (f" (most people's: yours shows in runs of {DRIFT_FROM_M / 1000:.0f} km or more)")
    )
    typer.echo(f"fatigue drift: {curves.fatigue_drift_pct_per_10km:.2f}% per 10 km{whose}")
    typer.echo(
        f"measured grade bins: {len(curves.speed_by_grade_bin)}"
        + (f" (on {curves.grade_elevation} elevation)" if curves.grade_elevation else "")
    )
    for line in _grade_table(curves):
        typer.echo(line)
    for line in _habit_lines(curves):
        typer.echo(line)
    if history.surface_m:
        off = history.surface_m["unpaved"] / sum(history.surface_m.values())
        typer.echo(f"surface: {off:.0%} off pavement, at {curves.unpaved_factor:.2f}x your speed")
    if history.accepted_ways:
        typer.echo(f"accepted roads: {len(history.accepted_ways)} way(s) run twice or more")
    for note in [*notes, *history.reasons]:
        typer.echo(f"  note: {note}")

    # INFERRED, never STATED: these are measured, and scope 6.3 keeps `stated` for what a
    # person actually said - so a runner who tells the profile otherwise still wins.
    profile = load_profile(profile_path)
    entries, refused = inferred_entries(history, profile, on=_today())
    for key in ("surface", "grade"):
        if key in entries:
            typer.echo(f"{key}: {describe_entry(entries[key])}")
    for line in refused:
        typer.echo(f"  {line}")

    if not save:
        typer.echo("nothing written (pass --save to store this)")
        return

    for key, entry in entries.items():
        typer.echo(f"wrote {key} to {save_entry(key, entry, profile_path)}")
    if history.way_runs:
        beside = standing_dir(profile_path)
        typer.echo(f"wrote {save_accepted(history.way_runs, on=_today(), directory=beside)}")


def read_source(source: Path, *, quiet: bool = False) -> tuple[list[Activity], list[str]]:
    """Activities from any of the four shapes a history arrives in, and what was skipped."""

    def say(line: str) -> None:
        if not quiet:
            typer.echo(line)

    from longrun.core.pacing.garmin import is_garmin_export, read_garmin
    from longrun.core.pacing.history import READABLE_SUFFIXES, read_activity
    from longrun.core.pacing.strava import is_strava_export, read_export

    if is_strava_export(source):
        export = read_export(source)
        say(f"Strava export: {len(export.activities)} run(s) read of {export.listed} activities")
        if export.not_runs:
            skipped = ", ".join(f"{kind} {count}" for kind, count in export.not_runs.items())
            say(f"  not runs, never opened: {skipped}")
        for entry in export.unreadable:
            say(f"  {entry}")
        return export.activities, list(export.notes)

    if is_garmin_export(source):
        garmin = read_garmin(source)
        say(
            f"Garmin export: {len(garmin.activities)} activity(ies) read of {garmin.files} "
            f"file(s); {garmin.no_track} held no track"
        )
        for entry in garmin.unreadable:
            say(f"  {entry}")
        return garmin.activities, [
            "the Garmin reader was written from descriptions of the archive and has never "
            "been tried on a real one: check the counts above against what you expect"
        ]

    if source.is_dir():
        files = sorted(p for p in source.rglob("*") if p.name.lower().endswith(READABLE_SUFFIXES))
        if not files:
            typer.echo(f"error: no .fit, .gpx or .tcx files under {source}", err=True)
            raise typer.Exit(code=2)
    else:
        files = [source]

    activities = []
    unreadable = 0
    for path in files:
        try:
            activity = read_activity(path.name, path.read_bytes())
        except Exception as exc:  # noqa: BLE001 - one bad file is not the whole history
            say(f"  {path.name}: {type(exc).__name__}: {exc}")
            unreadable += 1
            continue
        if activity is None:
            say(f"  {path.name}: no track points")
            unreadable += 1
            continue
        activities.append(activity)
    say(f"read {len(activities)} activity(ies), {unreadable} unreadable")
    return activities, []


def _on_terrain(activities: list[Activity]) -> tuple[list[Activity], int, int]:
    """3DEP under every activity, one store per one-degree tile, the tile under its middle."""
    import tempfile

    from longrun.core.data.file_store import FileRasterStore
    from longrun.core.data.rasters import three_dep_url
    from longrun.core.geo.dem import sample_elevation
    from longrun.core.models.context import Budget
    from longrun.core.models.geometry import Route
    from longrun.core.pacing.history import with_terrain

    # One window per activity. The plan-sized default of 500 is a ceiling on one plan's
    # reads, and a history is not a plan.
    budget = Budget(raster_windows_max=max(1, len(activities)))
    stores: dict[str, FileRasterStore] = {}
    # An empty root, so a `dem.tif` in the working directory cannot stand in for 3DEP.
    with tempfile.TemporaryDirectory() as empty:

        def sample(route: Route) -> list[float | None]:
            middle = route.points[len(route.points) // 2]
            url = three_dep_url(middle.lat, middle.lon)
            if url not in stores:
                stores[url] = FileRasterStore(Path(empty), remote={"dem": url}, budget=budget)
            return sample_elevation(route, stores[url])

        on_terrain, uncovered = with_terrain(activities, sample)
    return on_terrain, uncovered, len(stores)


def _grade_table(curves: PacingCurves) -> list[str]:
    lines = []
    for lower in SHOWN_BINS:
        speed = curves.speed_by_grade_bin.get(f"{lower:+d}")
        if speed is None:
            continue
        lines.append(
            f"  {lower:+3d} to {lower + 2:+3d}%  {_pace(speed)}  "
            f"({speed / curves.flat_speed_ms:.2f}x flat)"
        )
    return lines


def _habit_lines(curves: PacingCurves) -> list[str]:
    """Scope 6.2's habits and sensitivities, each only when enough runs said it."""
    habits = curves.habits
    lines = []
    if habits.typical_start and habits.usual_starts:
        low, high = habits.usual_starts
        lines.append(f"usual start: {habits.typical_start} (half of your runs {low}-{high})")
    if habits.walks_from_pct is not None and habits.walk_speed_ms is not None:
        lines.append(
            f"walk breaks: on climbs from {habits.walks_from_pct:g}%, at "
            f"{_pace(habits.walk_speed_ms)}"
        )
    if habits.stopped_s_per_km is not None:
        lines.append(f"standing: {habits.stopped_s_per_km:.0f} s per km")
    if curves.descent_factor != 1.0:
        lines.append(f"descents: {curves.descent_factor:.2f}x the population's downhill speed")
    if curves.hr_drift_pct_per_10km is not None:
        lines.append(f"heart-rate drift: {curves.hr_drift_pct_per_10km:.2f}% per 10 km")
    return lines


def _pace(speed_ms: float) -> str:
    seconds = round(1000 / speed_ms)
    return f"{seconds // 60}:{seconds % 60:02d}/km"


def _today() -> date:
    """Wall time, which `cli/` may read and `core/` may not."""
    return date.today()


def register(app: typer.Typer) -> None:
    app.command("ingest-history")(ingest_history)


__all__ = ["ingest_history", "read_source", "register"]
