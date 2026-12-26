"""`longrun profile` and `longrun notes` - what a runner prefers, and what they know (6.3, 7.8).

`set` and `floor` write what was typed. `say` reads a sentence with a model, shows the one
change it makes of it, and writes only after a yes. `keep` is scope 6.3's "keep that": the
overrides one stored plan was made with become standing preferences. `undo` takes back what was
inferred from what they said after their runs, which `longrun feedback` keeps (ADR 0095).

Everything `profile` writes is `stated`, one entry at a time, and every other line of a profile
kept by hand is left as it was (`store.save_entry`).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
import yaml

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.geometry import LatLon, RoutePoint
    from longrun.core.models.plan import Plan
    from longrun.core.models.profile import PreferenceProfile

#: A value may start with a minus sign, which click otherwise reads as an option.
_SIGNED = {"ignore_unknown_options": True}

profile_app = typer.Typer(help="What you prefer: show it, change it.", no_args_is_help=True)
notes_app = typer.Typer(help="Notes on ways and places you know.", no_args_is_help=True)

_PROFILE = typer.Option(None, "--profile", help="Preference profile YAML.")
_BESIDE = typer.Option(None, "--profile", help="The profile this is kept beside.")


@contextmanager
def _refusals() -> Iterator[None]:
    """A refused value is an answer: the reason, and exit 2."""
    from longrun.core.preferences.floors import FloorViolation
    from longrun.core.preferences.store import ProfileError

    try:
        yield
    except (ProfileError, FloorViolation) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc


@profile_app.command("show")
def show(profile_path: Path | None = _PROFILE) -> None:
    """Every entry, who said it, and the safety floors beside them."""
    from longrun.core.preferences.remarks import inferred_lines, load_remarks, profile_in_use
    from longrun.core.preferences.standing import load_standing, standing_dir
    from longrun.core.preferences.store import describe_entry
    from longrun.core.preferences.wording import AXIS_MEANINGS, WEIGHT_MEANINGS, WEIGHT_SCALE

    where = standing_dir(profile_path)
    with _refusals():
        profile, standing = profile_in_use(profile_path), load_standing(where)
        remarks = load_remarks(where).remarks
    for line in standing.unread:
        typer.echo(f"warning: {line}", err=True)
    for key, meaning in AXIS_MEANINGS.items():
        typer.echo(f"{key}: {describe_entry(getattr(profile, key))}")
        typer.echo(f"    {meaning}")
        for line in inferred_lines(profile, only={key}, noted=True):
            typer.echo(f"    {line}")
    curves = profile.pacing.value
    typer.echo(f"pacing: {curves.provenance}, {curves.flat_speed_ms:.2f} m/s on the flat")
    if curves.habits.typical_start:
        typer.echo(f"    you usually start at {curves.habits.typical_start}")
    for line in inferred_lines(profile, only={"pacing"}, noted=True):
        typer.echo(f"    {line}")
    typer.echo(f"weights (`profile set ... --weight`), how much each counts {WEIGHT_SCALE}:")
    for key, counted in WEIGHT_MEANINGS.items():
        typer.echo(f"    {key}: {counted}")
    typer.echo("safety floors (they can be raised, never lowered):")
    for key, value in standing.floors.model_dump().items():
        typer.echo(f"    {key}: {value:g}")
    typer.echo(f"accepted roads: {len(standing.accepted)}; place notes: {len(standing.notes)}")
    if remarks:
        typer.echo(
            f"remarks after runs: {len(remarks)}; `longrun profile undo [ENTRY]` takes back what "
            "they infer"
        )


@profile_app.command("undo")
def undo(
    what: str | None = typer.Argument(
        None, help="An entry (grade) or a topic (hills, pace). Left out, everything."
    ),
    profile_path: Path | None = _PROFILE,
) -> None:
    """Take back what was inferred from your remarks after runs. What you stated stays."""
    from longrun.core.preferences.remarks import undo_inferred

    with _refusals():
        lines = undo_inferred(what, profile_path=profile_path)
    for line in lines:
        typer.echo(f"undone: {line}")
    typer.echo("remarks from here on count again" if lines else "nothing was inferred")


@profile_app.command("set", context_settings=_SIGNED)
def set_command(
    key: str = typer.Argument(..., help="An entry, or a part: surface, sun.hot, surface.weight."),
    value: str = typer.Argument(..., help="Its value: dirt, 3, true, -0.5."),
    weight: float | None = typer.Option(
        None,
        "--weight",
        help="How much it counts when two lines are compared, -1 to 1: 0 once, 1 double, -1 not at "
        "all. For surface, how strongly you want it. `profile show` says which entries have one.",
    ),
    profile_path: Path | None = _PROFILE,
) -> None:
    """State one preference."""
    from longrun.core.preferences.store import load_profile, state_entry, state_overrides

    axis, _, part = key.partition(".")
    parsed: Any = yaml.safe_load(value)
    with _refusals():
        if part == "weight":  # as `--set surface.weight=0.8` has it for one run
            if weight is not None:
                raise typer.BadParameter("give the weight once", param_hint="--weight")
            stated, _kept = state_overrides(load_profile(profile_path), {key: parsed}, on=_today())
            _save(stated, axis, profile_path)
            return
        stated = state_entry(
            load_profile(profile_path),
            axis,
            {part: parsed} if part else parsed,
            weight,
            on=_today(),
        )
        _save(stated, axis, profile_path)


@profile_app.command("say")
def say(
    statement: str = typer.Argument(..., help='In words: "I don\'t mind sun when it is cool".'),
    yes: bool = typer.Option(False, "--yes", help="Save without asking."),
    profile_path: Path | None = _PROFILE,
) -> None:
    """Read a sentence into one change, show it, and save it if you say so."""
    from longrun.agent.model import ModelFailed, settings_from_env
    from longrun.agent.profile_updates import apply, propose
    from longrun.core.preferences.remarks import profile_in_use
    from longrun.core.preferences.store import describe_entry, load_profile

    settings = settings_from_env()
    if not settings.available:
        typer.echo(
            "error: reading a sentence needs a model and none is configured; "
            "`longrun profile set KEY VALUE` needs none",
            err=True,
        )
        raise typer.Exit(code=3)
    with _refusals():
        held = profile_in_use(profile_path)
        try:
            update = propose(statement, held)
        except ModelFailed as exc:
            typer.echo(f"error: {exc}; nothing was read and nothing changed", err=True)
            raise typer.Exit(code=3) from exc
        if update is None:
            typer.echo("nothing in that is a preference this profile holds; nothing changed")
            return
        stated = apply(load_profile(profile_path), update, on=_today())
        typer.echo(f'from "{update.because}":')
        typer.echo(f"  {update.axis}: {describe_entry(getattr(held, update.axis))}")
        typer.echo(f"  becomes {describe_entry(getattr(stated, update.axis))}")
        if not yes and not typer.confirm("save it?", default=False):
            typer.echo("nothing changed")
            return
        _save(stated, update.axis, profile_path)


@profile_app.command("keep")
def keep(
    plan_path: Path = typer.Argument(..., help="Stored plan (plan.json)."),
    profile_path: Path | None = _PROFILE,
) -> None:
    """Make the overrides one plan was run with your standing preferences (scope 6.3)."""
    from longrun.core.preferences.store import load_profile, state_overrides

    plan = _read_plan(plan_path)
    if not plan.request.overrides:
        typer.echo("that plan was made with your profile as it stands; nothing to keep")
        return
    with _refusals():
        stated, kept = state_overrides(
            load_profile(profile_path), plan.request.overrides, on=_today()
        )
        for axis in kept:
            _save(stated, axis, profile_path)
    if not kept:
        typer.echo("your profile already says what that plan was run with; nothing to keep")


@profile_app.command("floor")
def floor(
    name: str = typer.Argument(..., help="wbgt_hard_c, lts_hard, dry_gap_hard_min, ..."),
    value: float = typer.Argument(..., help="The stricter limit."),
    profile_path: Path | None = _BESIDE,
) -> None:
    """Raise a safety floor. One that would loosen it is refused."""
    from longrun.core.preferences.standing import (
        floor_note,
        load_standing,
        raise_floor,
        standing_dir,
    )
    from longrun.core.preferences.store import load_profile

    where = standing_dir(profile_path)
    with _refusals():
        written = getattr(raise_floor(name, value, where), name)
        used = getattr(load_standing(where).floors, name)
    on = "every plan" if where == standing_dir() else f"plans drawn with {profile_path}"
    typer.echo(f"{name} is now {written:g} on {on}")
    for key in ("water_gap_max_min", "traffic_tolerance"):
        said = floor_note(key, getattr(load_profile(profile_path), key).value, where)
        if said:
            typer.echo(f"  {key}: {said}")
    if used != written:
        typer.echo(f"  your own floor of {used:g} is stricter, and still holds on those plans too")


@notes_app.command("add")
def add(
    note: str = typer.Argument(..., help='What you know: "overgrown in summer".'),
    way: int | None = typer.Option(None, "--way", help="OSM way id."),
    at: str | None = typer.Option(None, "--at", help="A point as lat,lon, with --radius."),
    radius: float | None = typer.Option(None, "--radius", help="Metres round --at."),
    area: str | None = typer.Option(None, "--area", help="A polygon: 'lat,lon lat,lon lat,lon'."),
    plan_path: Path | None = typer.Option(None, "--plan", help="A stored plan, with --km."),
    km: float | None = typer.Option(None, "--km", help="Where on --plan; its way is noted."),
    effect: str = typer.Option("avoid", "--effect", help="avoid, good, or note (words only)."),
    severity: float = typer.Option(0.5, "--severity", help="How much an avoid counts, 0 to 1."),
    profile_path: Path | None = _BESIDE,
) -> None:
    """Write a note about a way or an area. Hostility reads it on every plan."""
    from longrun.core.preferences.feedback import place_on_plan
    from longrun.core.preferences.standing import add_note, standing_dir
    from longrun.runtime import today_at

    given = [way is not None, at is not None, area is not None, plan_path is not None]
    if sum(given) != 1 or (plan_path is None) != (km is None):
        typer.echo("error: say where: one of --way, --at, --area, or --plan with --km", err=True)
        raise typer.Exit(code=2)
    where: dict[str, Any] = {"effect": effect, "severity": severity}
    place: LatLon | RoutePoint | None = None
    if plan_path is not None and km is not None:
        plan = _read_plan(plan_path)
        place = plan.route.points[0]
        with _refusals():
            where.update(place_on_plan(plan, km * 1000.0))
    elif way is not None:
        where["way_id"] = way
    else:
        where["area"] = [_point(text) for text in (at or area or "").split()]
        where["radius_m"] = radius
        place = where["area"][0] if where["area"] else None
    with _refusals():
        added = add_note(note, on=today_at(place), directory=standing_dir(profile_path), **where)
    typer.echo(f"{added.id}: {added.note} ({added.effect}, {_where(added)})")


@notes_app.command("list")
def list_command(profile_path: Path | None = _BESIDE) -> None:
    """Every note."""
    from longrun.core.preferences.standing import load_notes, standing_dir

    with _refusals():
        notes = load_notes(standing_dir(profile_path))
    for note in notes:
        typer.echo(f"{note.id}: {note.note} ({note.effect}, {_where(note)})")
    if not notes:
        typer.echo("no notes")


@notes_app.command("remove")
def remove(
    note_id: str = typer.Argument(..., help="The note's id, as `list` prints it."),
    profile_path: Path | None = _BESIDE,
) -> None:
    """Take a note back."""
    from longrun.core.preferences.standing import remove_note, standing_dir

    with _refusals():
        gone = remove_note(note_id, standing_dir(profile_path))
    typer.echo(f"removed {gone.id}: {gone.note}")


def _save(stated: PreferenceProfile, key: str, path: Path | None) -> None:
    from longrun.core.preferences.standing import floor_note, standing_dir
    from longrun.core.preferences.store import describe_entry, load_profile, save_entry

    held = load_profile(path)
    written = save_entry(key, getattr(stated, key), path)
    typer.echo(f"{key}: {describe_entry(getattr(held, key))}")
    typer.echo(f"  is now {describe_entry(getattr(stated, key))}, in {written}")
    said = floor_note(key, getattr(stated, key).value, standing_dir(path))
    if said:
        typer.echo(f"  {said}")


def _read_plan(path: Path) -> Plan:
    from longrun.core.models.plan import Plan

    try:
        return Plan.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        typer.echo(f"error: could not read {path}: {exc}", err=True)
        raise typer.Exit(code=2) from exc


def _where(note: Any) -> str:
    if note.way_id is not None:
        return f"way {note.way_id}"
    if note.radius_m is not None:
        return f"within {note.radius_m:g} m of {note.area[0].lat:.5f},{note.area[0].lon:.5f}"
    return f"an area of {len(note.area)} points"


def _point(text: str) -> LatLon:
    from longrun.core.models.geometry import LatLon

    try:
        lat, _, lon = text.partition(",")
        return LatLon(lat=float(lat), lon=float(lon))
    except (TypeError, ValueError) as exc:
        typer.echo(f"error: could not read {text!r}; expected lat,lon", err=True)
        raise typer.Exit(code=2) from exc


def _today() -> date:
    """Wall time, which `cli/` may read and `core/` may not."""
    return date.today()


def register(app: typer.Typer) -> None:
    app.add_typer(profile_app, name="profile")
    app.add_typer(notes_app, name="notes")


__all__ = ["notes_app", "profile_app", "register"]
