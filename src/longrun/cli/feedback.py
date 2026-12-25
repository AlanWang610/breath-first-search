"""`longrun feedback PLAN` - what a runner says after a run (scope 6.3, ADR 0095).

Nothing asks for it. Each option is one thing about the run just done, and any of them may be
left out; with none, the command prints what was already said about the plan. What is said is
kept beside the profile. Once two runs agree it settles draws between lines and start hours, and
raises no flag. A finish time is the exception, because it is a measurement: two that agree move the
pace, and flags that read the clock can follow. `longrun profile show` says what it all infers, and
`longrun profile undo` takes that back.

`--say` is read by a model where one is configured, as `longrun profile say` is, and becomes a
*stated* change only on a yes. The words are kept either way.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import typer

from longrun.cli.profile import _read_plan, _refusals, _where, say

_ABOUT = "What to change"


def _topic(flag: str, up: str, down: str, help: str) -> str | None:
    option: str | None = typer.Option(
        None, flag, metavar=f"{down}|{up}", help=help, rich_help_panel=_ABOUT
    )
    return option


def feedback(
    plan_path: Path = typer.Argument(..., help="Stored plan (plan.json) of the run."),
    hills: str | None = _topic("--hills", "more", "fewer", "Climbs."),
    traffic: str | None = _topic("--traffic", "busier", "quieter", "Busier: it was fine."),
    surface: str | None = _topic("--surface", "dirt", "paved", "More of which."),
    sun: str | None = _topic("--sun", "sun", "shade", "At the plan's temperature there."),
    stops: str | None = _topic("--stops", "more", "fewer", "Signals and stop signs."),
    darkness: str | None = _topic("--darkness", "dark", "lit", "Dark: unlit was fine."),
    detours: str | None = _topic("--detours", "more", "fewer", "Extra distance to be nicer."),
    scenery: str | None = _topic("--scenery", "scenic", "direct", "The scenic way or the short."),
    water: str | None = _topic("--water", "later", "sooner", "Refills nearer or further apart."),
    toilets: str | None = _topic("--toilets", "later", "sooner", "The same for toilets."),
    carry: str | None = _topic("--carry", "more", "less", "Water carried."),
    km: str | None = typer.Option(None, "--km", help="Where, as 3-5. Left out, the whole run."),
    temp: float | None = typer.Option(None, "--temp", help="Air temperature in C, for --sun."),
    took: str | None = typer.Option(
        None, "--took", help="How long it took, H:MM or H:MM:SS. Moves your pace."
    ),
    finished: str | None = typer.Option(None, "--finished", help="Or the time of day, HH:MM."),
    started: str | None = typer.Option(
        None, "--started", help="With --finished, if you did not start when the plan did."
    ),
    recording: Path | None = typer.Option(
        None, "--recording", help="Or a FIT, GPX or TCX file of the run. Only its times are kept."
    ),
    ran_on: datetime | None = typer.Option(
        None, "--ran-on", formats=["%Y-%m-%d"], help="The day, if it was not the plan's."
    ),
    words: str | None = typer.Option(None, "--say", help="In your own words."),
    yes: bool = typer.Option(False, "--yes", help="Save what --say was read as without asking."),
    note: str | None = typer.Option(None, "--note", help="A note about a place, with --note-km."),
    note_km: float | None = typer.Option(None, "--note-km", help="Where along the plan."),
    note_effect: str = typer.Option("avoid", "--note-effect", help="avoid, good or note."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Say what it would change, and stop."),
    undo: bool = typer.Option(False, "--undo", help="Delete what was said about this plan."),
    profile_path: Path | None = typer.Option(
        None, "--profile", help="The profile it is kept beside."
    ),
) -> None:
    """Say how a run went. Once two runs agree, it settles close calls in later plans.

    What you liked never raises a flag. How long it took can: two times that agree move your pace,
    and flags that read the clock follow the pace.
    """
    from longrun.core.preferences.feedback import Account, plan_as_run, read, spoken, tell
    from longrun.core.preferences.remarks import load_remarks, take_back, unread
    from longrun.core.preferences.standing import standing_dir
    from longrun.core.preferences.store import ProfileError
    from longrun.runtime import today_at

    plan = _read_plan(plan_path)
    where = standing_dir(profile_path)
    for line in unread(where):
        typer.echo(f"warning: {line}", err=True)
    said = {
        topic: way
        for topic, way in (
            ("hills", hills),
            ("traffic", traffic),
            ("surface", surface),
            ("sun", sun),
            ("stops", stops),
            ("darkness", darkness),
            ("detours", detours),
            ("scenery", scenery),
            ("water", water),
            ("toilets", toilets),
            ("carry", carry),
        )
        if way is not None
    }
    with _refusals():
        if undo:
            gone, notes = take_back(plan.id, where)
            typer.echo(f"deleted {gone} remark(s) about this plan")
            for note_id in notes:
                typer.echo(f"  and the place note {note_id}")
            return
        if not said and not any((took, finished, started, recording, words, note, note_km)):
            lines = spoken(load_remarks(where), plan)
            for line in lines:
                typer.echo(line)
            if not lines:
                typer.echo("nothing said about this plan; --help lists what can be")
            return
        try:
            file = None if recording is None else (recording.name, recording.read_bytes())
        except OSError as exc:
            raise ProfileError(f"could not read {recording}: {exc}") from exc
        day = None if ran_on is None else ran_on.date()
        then = plan_as_run(plan_path, day)
        if then != plan:
            typer.echo(f"read against the plan as it stood on {day or plan.request.date}")
        heard = read(
            then,
            Account(
                said=said,
                km=km,
                temp_c=temp,
                took=took,
                finished=finished,
                started=started,
                recording=file,
                ran_on=day,
                words=words,
                note=note,
                note_km=note_km,
                note_effect=note_effect,
            ),
            today=today_at(plan.route.points[0]),
        )
        told = tell(heard, profile_path=profile_path, save=not dry_run)
    for line in told.remark.lines():
        typer.echo(f"{'heard' if dry_run else 'kept'}: {line}")
    if told.note is not None:
        typer.echo(f"{told.note.id}: {told.note.note} ({told.note.effect}, {_where(told.note)})")
    for line in told.changes:
        typer.echo(f"  {line}")
    for line in told.unmoved:
        typer.echo(f"  not counted: {line}")
    if dry_run:
        typer.echo("nothing was saved")
    elif words is not None:
        _read_words(words, yes, profile_path)


def _read_words(words: str, yes: bool, profile_path: Path | None) -> None:
    from longrun.agent.model import settings_from_env

    if not settings_from_env().available:
        typer.echo("  your words are kept; no model is configured to read a preference from them")
        return
    say(words, yes=yes, profile_path=profile_path)


def register(app: typer.Typer) -> None:
    app.command("feedback")(feedback)


__all__ = ["feedback", "register"]
