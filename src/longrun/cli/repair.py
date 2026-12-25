"""`longrun repair` - improve and score a user-supplied GPX (scope 6.1, 10.1).

Repair mode is the entry path scope 6.1 expects experienced users to take: "same scoring and
improvement loop, applied to a user-supplied GPX. Locks respected." The line is the runner's,
so it is never snapped or redrawn; a round replaces one flagged stretch and leaves every other
point where it was. It is improved when a router covers it and only scored when none does, or
when `--score-only` asks for that - which is what every golden route runs, since a golden
pins what the scorers say about one line.

What this module is, is argument parsing and output. `longrun.planning` is the rest.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from longrun.agent.loop import MAX_ROUNDS
from longrun.core.data.cache import CacheMiss, SqliteCache, cache_path_from_env, offline_from_env
from longrun.core.export.formats import export_plan
from longrun.core.export.sheet_md import render_markdown
from longrun.core.models.context import Budget
from longrun.core.models.plan import Plan, SnapshotPins
from longrun.core.plan.attempts import tries
from longrun.core.plan.lengths import LONGER_SAID, OFF_TARGET_SAID, SHORTER_SAID, TOO_LONG_SAID
from longrun.core.plan.unverified import sentences, unverified_in
from longrun.core.plan.versions import store_plan
from longrun.core.plan.warnings import (
    OFFLINE_SAID,
    PAST_SAID,
    closed_to_runners,
    heat_unread,
    kept_line,
    no_turns,
    private_ends,
)
from longrun.core.preferences.remarks import profile_in_use
from longrun.core.preferences.standing import standing_for
from longrun.core.preferences.store import load_profile
from longrun.planning import (
    DEFAULT_START,
    BadRequest,
    Where,
    already_there,
    build_request,
    parse_overrides,
    read_line,
    run_plan,
)
from longrun.runtime import PLAN_LATENCY_BUDGET_S

if TYPE_CHECKING:  # pragma: no cover
    from longrun.agent.loop import LoopOutcome


def repair(
    gpx_path: Path = typer.Argument(
        ..., help="Route to improve and score: GPX 1.1, or a stored plan.json with its locks."
    ),
    date: datetime | None = typer.Option(
        None, "--date", formats=["%Y-%m-%d"], help="Run date. Default for a plan.json: its own."
    ),
    start: str | None = typer.Option(
        None, "--start", help=f"Start time, HH:MM. Default: your usual start, or {DEFAULT_START}."
    ),
    start_window: str | None = typer.Option(
        None,
        "--start-window",
        help="Acceptable start times as HH:MM-HH:MM, past midnight if need be; the best is chosen.",
    ),
    earliest_start: str | None = typer.Option(
        None, "--earliest-start", help="Do not start before HH:MM."
    ),
    arrive_by: str | None = typer.Option(
        None, "--arrive-by", help="Finish by HH:MM, or YYYY-MM-DDTHH:MM on another day."
    ),
    total_budget: str | None = typer.Option(
        None, "--total-budget", help="Longest the whole run may take, H:MM."
    ),
    score_only: bool = typer.Option(
        False, "--score-only", help="Score the line exactly as given and reroute nothing."
    ),
    rounds: int = typer.Option(MAX_ROUNDS, "--rounds", help="Most stretches to reroute."),
    lock: list[str] = typer.Option(
        [], "--lock", help="Stretch never to reroute, START-END in metres. Repeatable."
    ),
    avoid_name: list[str] = typer.Option(
        [], "--avoid-name", help="A way or place no reroute may use, by name. Repeatable."
    ),
    overrides: list[str] = typer.Option(
        [], "--set", help="A preference for this run only, key=value, e.g. sun.hot=-1. Repeatable."
    ),
    forget: list[str] = typer.Option(
        [],
        "--forget",
        help="A field of a stored plan.json that no longer holds, e.g. overrides or "
        "avoid_names. Repeatable.",
    ),
    neutral: bool = typer.Option(
        False, "--neutral", help="Draw reroutes with stock foot_priority, not your fitted vector."
    ),
    router_url: str | None = typer.Option(None, "--router", help="GraphHopper base URL."),
    region: str | None = typer.Option(
        None, "--region", help="Region whose graph to reroute on. Default: from the line."
    ),
    profile_path: Path | None = typer.Option(None, "--profile", help="Preference profile YAML."),
    no_standing: bool = typer.Option(
        False,
        "--no-standing",
        help="Leave out the raised floors, notes and known roads kept beside the profile.",
    ),
    fixtures: Path | None = typer.Option(None, "--fixtures", help="Layer/raster directory."),
    snapshot_path: Path | None = typer.Option(
        None, "--snapshot", help="Data-snapshot pins (JSON), recorded in the manifest."
    ),
    out: Path | None = typer.Option(None, "--out", help="Directory for outputs."),
    offline: bool = typer.Option(False, "--offline", help="Fail on a cache miss."),
    cache_path: Path | None = typer.Option(
        None, "--cache", help="Cache/cassette file. Overrides LONGRUN_CACHE_DIR."
    ),
    remote_rasters: bool = typer.Option(
        False, "--remote-rasters", help="Read 3DEP and canopy over the network."
    ),
    target_km: str | None = typer.Option(
        None, "--target-km", help="Distance to keep to: 30, a range like 28-32, or 20mi."
    ),
    tolerance_pct: float | None = typer.Option(
        None,
        "--tolerance-pct",
        help="How far off the target is still on it, and how much longer a line without a "
        "target may get for a danger, in percent. Default: 10.",
    ),
    utc_offset: float | None = typer.Option(
        None, "--utc-offset", help="Hours from UTC at the route, e.g. -7 for PDT."
    ),
) -> None:
    """Improve an existing route where it is flagged, and write a plan sheet."""
    # Either door turns no-miss mode on: the `--offline` flag, or the environment variable
    # that golden and contract runs export. Honouring only the flag would silently ignore a
    # caller who went to the trouble of exporting it.
    offline = offline or offline_from_env()
    rounds = 0 if score_only else rounds
    budget = Budget(latency_budget_s=PLAN_LATENCY_BUDGET_S)
    try:
        route, stored = read_line(gpx_path)
        profile = (load_profile if no_standing else profile_in_use)(profile_path)
        asked = build_request(
            {
                "date": date,
                "start": start,
                "start_window": start_window,
                "earliest_start": earliest_start,
                "arrive_by": arrive_by,
                "total_budget": total_budget,
                "target_km": target_km,
                "tolerance_pct": tolerance_pct,
                "avoid_names": avoid_name,
                "overrides": parse_overrides(overrides),
                "locked": lock,
                "utc_offset_hours": utc_offset,
            },
            route=route,
            stored=stored,
            forget=forget,
            curves=profile.pacing.value,
        )
        where = Where(
            root=fixtures or Path("data"),
            offline=offline,
            remote_rasters=remote_rasters,
            router_url=router_url,
            region=region,
            snapshot=load_snapshot(snapshot_path),
        )
    except BadRequest as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    with SqliteCache(cache_path or cache_path_from_env(), offline=offline) as cache:
        try:
            ran = run_plan(
                asked,
                where,
                cache=cache,
                budget=budget,
                profile=profile,
                route=route,
                over=None if out is None else already_there(out / "plan.json", route),
                rounds=rounds,
                neutral=neutral,
                standing=standing_for(profile_path, leave_out=no_standing),
                # With no --out the sheet is what stdout is for.
                report=lambda line: typer.echo(line, err=out is None),
            )
        except CacheMiss as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(code=5) from exc
    write_outputs(ran.outcome, out, rounds=rounds)


def say_closed(plan: Plan) -> None:
    """Old answers, closed ground, a day that is over and a missing turn list, for every command
    that leaves a plan to run by."""
    said = [
        *(each for each in plan.warnings if each.startswith((OFFLINE_SAID, PAST_SAID))),
        *closed_to_runners(plan.results, plan.segments),
        *private_ends(plan.results, plan.segments),
        *no_turns(plan.cues),
    ]
    for line in said:
        typer.echo(f"warning: {line}", err=True)


def write_outputs(outcome: LoopOutcome, out: Path | None, *, rounds: int) -> Plan:
    """The sheet, the plan and the course (scope 9), or the sheet on the terminal.

    One writer for both commands: generate mode had its own until M34, and it was the one
    that wrote no course. The scratchpad goes out only when there were rounds to record.
    """
    plan, pad = outcome.plan, outcome.scratchpad
    assert plan is not None
    if rounds > 0:
        typer.echo(f"loop: {tries(plan.attempts)}, status {pad.status}", err=out is None)
    if plan.start_choice is not None:
        chose = plan.start_choice
        when = "%H:%M" if chose.start.date() == plan.request.date else "%Y-%m-%d %H:%M"
        typer.echo(f"start {chose.start:{when}}: {chose.reason}", err=out is None)

    say_closed(plan)
    for unread in heat_unread(plan.results, plan.segments):
        typer.echo(f"warning: {unread}", err=True)
    for said in plan.warnings:
        if said.startswith((LONGER_SAID, SHORTER_SAID, TOO_LONG_SAID, OFF_TARGET_SAID)):
            typer.echo(f"warning: {said}", err=True)
    for doubt in sentences(unverified_in(plan)):
        typer.echo(doubt, err=out is None)

    sheet = render_markdown(plan)
    if out is None:
        _echo_utf8(sheet)
        return plan
    out.mkdir(parents=True, exist_ok=True)
    if rounds > 0:
        pad.save(out / "scratchpad.json")
    store_plan(plan, out / "plan.json")
    (out / "sheet.md").write_text(sheet, encoding="utf-8")
    # Called `course.gpx` rather than `route.gpx`: it is the route *plus its waypoints*, a
    # different artefact from the line the runner handed in, and `longrun repair route.gpx
    # --out .` would otherwise overwrite their input.
    (out / "course.gpx").write_bytes(export_plan(plan, "gpx").body)
    typer.echo(f"wrote {out / 'sheet.md'}, {out / 'plan.json'} and {out / 'course.gpx'}")
    for result in plan.results:
        if (line := kept_line(result)) is not None:
            typer.echo(f"kept from the plan that was here: {result.name}: {line}")
    return plan


def load_snapshot(path: Path | None) -> SnapshotPins:
    """Read the data-snapshot pins, or return empty ones.

    Empty is the honest default rather than an error: a run against fixtures that carry no
    recorded vintage should report no vintage, not a made-up one.
    """
    if path is None:
        return SnapshotPins()
    try:
        return SnapshotPins.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise BadRequest(f"could not read --snapshot {path}: {exc}") from exc


def _echo_utf8(text: str) -> None:
    """Print without tripping over a Windows console's default code page.

    The sheet contains en dashes and degree signs; a cp1252 stdout raises on those, which
    would turn a successful plan into a crash at the last step.
    """
    stream = sys.stdout
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is not None:
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):  # pragma: no cover
            pass
    typer.echo(text)


def register(app: typer.Typer) -> None:
    app.command("repair")(repair)


__all__ = ["load_snapshot", "register", "repair", "write_outputs"]
