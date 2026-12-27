"""`longrun refresh` - re-score a stored plan against a new date (scope 7.8, 10.1).

Advertised in `cli/__init__.py` since the first commit and built in M10. Argument parsing,
context and output; the work is `core.plan.refresh.rescore_plan`, which the `refresh_plan`
MCP tool calls too - one function, two doors.

`longrun refresh plan.json`, as scope 10.1 writes it, asks again about the plan's own day and
hour: the weather and the closures may have changed since. `--date` and `--start` move it. It
never defaults to today: a command that reads the wall clock is one the golden harness cannot
freeze, which is scope 3.3's rule applied to a CLI.
"""

from __future__ import annotations

from datetime import datetime
from datetime import time as time_type
from pathlib import Path

import typer

from longrun.agent.edits import todays_profile
from longrun.cli.repair import out_for_a_plan, say_warnings
from longrun.core.data.cache import CACHE_HELP, offline_from_env
from longrun.core.data.where import data_dir
from longrun.core.export.sheet_md import render_markdown
from longrun.core.models.plan import Plan
from longrun.core.plan.edits import scored_at
from longrun.core.plan.refresh import rescore_plan
from longrun.core.plan.versions import OutOfTime, store_rescored
from longrun.core.preferences.floors import FloorViolation
from longrun.core.preferences.remarks import profile_in_use
from longrun.core.preferences.standing import load_standing, standing_dir
from longrun.core.preferences.store import ProfileError
from longrun.core.scorers.freshness import rescore_set
from longrun.core.scorers.registry import SCORERS, StalePrior, UnknownScorer, closure
from longrun.core.scorers.rests_on import out_of_date
from longrun.runtime import RESCORE_LATENCY_BUDGET_S, open_context


def refresh(
    plan_path: Path = typer.Argument(..., help="Stored plan (plan.json) to re-score."),
    date: datetime | None = typer.Option(
        None, "--date", formats=["%Y-%m-%d"], help="New run date. Default: the plan's own."
    ),
    start: str | None = typer.Option(
        None, "--start", help="New start time, HH:MM. Default: the plan's own."
    ),
    out: Path | None = typer.Option(
        None,
        "--out",
        help="Write here instead of over the stored plan: a file, or a folder for its plan.json.",
    ),
    only: str | None = typer.Option(
        None, "--only", help="Comma-separated scorers to re-run, instead of the usual set."
    ),
    every: bool = typer.Option(False, "--all", help="Re-run every scorer, carrying none."),
    saved_profile: bool = typer.Option(
        False,
        "--saved-profile",
        help="Re-run every scorer against your profile as it is saved now, dropping what this "
        "plan asked for itself.",
    ),
    profile_path: Path | None = typer.Option(
        None, "--profile", help="Preference profile. Defaults to ~/.longrun/profile.yaml."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Say what would be re-run and carried, then stop."
    ),
    fixtures: Path | None = typer.Option(None, "--fixtures", help="Layer/raster directory."),
    cache_path: Path | None = typer.Option(None, "--cache", help=CACHE_HELP),
    offline: bool = typer.Option(False, "--offline", help="Fail on a cache miss."),
    remote_rasters: bool = typer.Option(
        False, "--remote-rasters", help="Read 3DEP and canopy over the network."
    ),
    resample_elevation: bool = typer.Option(
        False,
        "--resample-elevation",
        help="Re-read the DEM instead of keeping the stored profile.",
    ),
    replace: bool = typer.Option(
        False, "--replace", help="Write over the stored plan even if time ran out."
    ),
    fail_on_new_hard: bool = typer.Option(
        False, "--fail-on-new-hard", help="Exit 1 if a hard flag appeared since the plan."
    ),
) -> None:
    """Re-score what the date, or a floor, preference or note changed since, can move."""
    out = out_for_a_plan(out)
    if only and every:
        typer.echo("error: choose one of --only or --all", err=True)
        raise typer.Exit(code=2)

    if saved_profile and only:
        typer.echo("error: --saved-profile re-runs every scorer; drop --only", err=True)
        raise typer.Exit(code=2)

    try:
        stored = Plan.model_validate_json(plan_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        typer.echo(f"error: could not read {plan_path}: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    try:
        hour, _, minute = (start or "").partition(":")
        at = time_type(int(hour), int(minute or 0)) if start else None
        start_at = scored_at(stored, on=date.date() if date else None, at=at)
    except ValueError as exc:
        typer.echo(f"error: could not read --start {start!r}; expected HH:MM", err=True)
        raise typer.Exit(code=2) from exc

    try:
        profile = (
            profile_in_use(profile_path) if saved_profile else todays_profile(stored, profile_path)
        )
        standing = load_standing(standing_dir(profile_path))
    except (ProfileError, FloorViolation) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    if every or saved_profile:
        requested = set(SCORERS)
    elif only:
        requested = {name.strip() for name in only.split(",") if name.strip()}
    else:
        requested = set(rescore_set())

    # Widened here rather than inside `run_scorers`, so the widening can be *reported*: it
    # refuses an unclosed set precisely so a caller with a terminal says what it added.
    due = out_of_date(stored, profile, standing)
    try:
        wanted = closure({*requested, *due})
    except (StalePrior, UnknownScorer) as exc:  # pragma: no cover - closure does not raise
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    unknown = sorted(wanted - set(SCORERS))
    if unknown:
        typer.echo(f"error: no scorer answers to {unknown}", err=True)
        raise typer.Exit(code=2)
    if added := sorted(wanted - requested - set(due)):
        typer.echo(f"also re-scoring {', '.join(added)}, which a requested scorer reads")

    carried = [name for name in SCORERS if name not in wanted]
    if dry_run:
        typer.echo(f"would re-score {len(wanted)}: {', '.join(sorted(wanted))}")
        typer.echo(f"would carry {len(carried)}: {', '.join(carried)}")
        for name, why in due.items():
            typer.echo(f"{name}: {why}")
        return

    with open_context(
        route=stored.route,
        root=data_dir(fixtures),
        snapshot=stored.manifest.snapshot,
        start_at=start_at,
        profile=profile,
        standing=standing,
        offline=offline or offline_from_env(),
        cache_path=cache_path,
        remote_rasters=remote_rasters,
        utc_offset=stored.request.utc_offset_hours,
        # A refresh keeps sweeping the window the plan was asked for. Dropping it here
        # would make `longrun refresh` quietly answer a different question from the one
        # `longrun plan` answered about the same route.
        start_window=stored.request.start_window,
        drawn=stored.had_router,
        latency_budget_s=RESCORE_LATENCY_BUDGET_S,
        again=True,
    ) as ctx:
        refreshed = rescore_plan(
            stored,
            ctx,
            start_at=start_at,
            only=wanted,
            resample_elevation=resample_elevation,
        )

    destination = out or plan_path
    try:
        store_rescored(refreshed, destination, replace=replace)
    except OutOfTime as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    sheet = destination.parent / "sheet.md"
    # A sheet beside a plan.json is that plan's, and it is what gets read on the morning. Beside a
    # plan under another name it may be another plan's (`versions._write_beside`).
    if destination.name == "plan.json" and (out or sheet.exists()):
        sheet.write_text(render_markdown(refreshed.plan), encoding="utf-8", newline="\n")

    changed = refreshed.delta.lines()
    for line in changed:
        typer.echo(line)
    say_warnings(refreshed.plan, said=changed)
    typer.echo(f"wrote {destination}")

    if fail_on_new_hard and refreshed.delta.new_hard_flags:
        typer.echo(f"new hard flag(s): {', '.join(refreshed.delta.new_hard_flags)}", err=True)
        raise typer.Exit(code=1)


def register(app: typer.Typer) -> None:
    app.command("refresh")(refresh)


__all__ = ["refresh", "register"]
