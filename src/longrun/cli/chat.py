"""`longrun chat` and `longrun versions` - talk to a stored plan, and see what it used to be.

Scope 3.9's half of the chat pane: the same `agent.chat.read_message` and `agent.chat.apply`,
at a terminal. What is read is only ever *proposed*. With a message on the command line the
proposals are printed and nothing changes unless `--yes` is there; with none, this is a
conversation and each proposal is asked about.

A preference takes `--save`, not `--yes`. The two answer different questions - "change this
plan" and "change what you know about me" - and scope 6.3 wants the second confirmed as itself.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from longrun.tools.base import ToolSettings

if TYPE_CHECKING:  # pragma: no cover
    from longrun.agent.chat import Proposal, Turn


def chat(
    plan_path: Path = typer.Argument(..., help="Stored plan (plan.json)."),
    message: str | None = typer.Argument(None, help="One message; without it, a conversation."),
    yes: bool = typer.Option(False, "--yes", help="Make the changes to the plan it proposes."),
    save: bool = typer.Option(False, "--save", help="Save the preferences it proposes."),
) -> None:
    """Ask about a plan, or tell it what to change, in ordinary words."""

    if message is not None:
        done = _exchange(plan_path, message, [], yes=yes, save=save, ask=False)
        raise typer.Exit(code=0 if done else 1)

    typer.echo('Ask, or say what to change. "help" lists what always works; "quit" leaves.')
    history: list[Turn] = []
    while True:
        try:
            said = typer.prompt(">", prompt_suffix=" ").strip()
        except typer.Abort:
            typer.echo("")
            return
        if said.lower() in {"quit", "exit", "q"}:
            return
        _exchange(plan_path, said, history, yes=yes, save=save, ask=True)


def _exchange(
    plan_path: Path, said: str, history: list[Turn], *, yes: bool, save: bool, ask: bool
) -> bool:
    """One message, its answer, and whatever of it was accepted. False when it was not read."""
    from longrun.agent.chat import Turn, read_message, router_offers
    from longrun.agent.edits import load_plan
    from longrun.core.preferences.remarks import profile_in_use
    from longrun.runtime import today_at

    try:
        plan = load_plan(plan_path)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: could not read {plan_path}: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    settings = ToolSettings.from_env()
    reply = read_message(
        said,
        plan,
        profile_in_use(),
        today=today_at(plan.route.points[0]),
        history=history,
        offers=router_offers(plan_path, settings),
    )
    typer.echo(reply.text)
    history += [Turn(who="runner", text=said), Turn(who="planner", text=reply.text[:4000])]
    ok = reply.read_by != "none"
    for proposal in reply.proposals:
        about_me = proposal.operation == "preference"
        if len(reply.proposals) > 1 or reply.read_by == "model":
            typer.echo(f"- {proposal.summary}")
        if not (save if about_me else yes):
            if not ask:
                flag, what = ("--save", "saved") if about_me else ("--yes", "changed")
                typer.echo(f"nothing was {what}; run it again with {flag} to do this")
                continue
            if not typer.confirm("Save this to your profile?" if about_me else "Do this?"):
                continue
        ok = _do(proposal, plan_path, settings) and ok
    return ok


def _do(proposal: Proposal, plan_path: Path, settings: ToolSettings) -> bool:
    from longrun.agent import chat as reader
    from longrun.agent.edits import load_plan
    from longrun.cli.repair import say_warnings
    from longrun.core.data.cache import CacheMiss
    from longrun.core.plan.edits import NotAnEdit
    from longrun.core.plan.versions import OutOfTime
    from longrun.core.preferences.store import load_profile, save_entry, state_entry
    from longrun.core.routing.base import RoutingError

    try:
        if proposal.operation == "preference":
            assert proposal.key is not None
            stated = state_entry(
                load_profile(None),
                proposal.key,
                proposal.value,
                weight=proposal.weight,
                on=date.today(),
            )
            where = save_entry(proposal.key, getattr(stated, proposal.key))
            typer.echo(f"saved {proposal.key} to {where}")
        else:
            said: list[str] = []

            def report(line: str) -> None:
                said.append(line)
                typer.echo(line)

            reader.apply(proposal, plan_path, settings, report)
            say_warnings(load_plan(plan_path), said=said)
            typer.echo(f"wrote {plan_path}")
    except (reader.CannotDo, NotAnEdit, OutOfTime, RoutingError, CacheMiss, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        return False
    return True


def versions(
    plan_path: Path = typer.Argument(..., help="Stored plan (plan.json)."),
) -> None:
    """List the versions of a plan that its edits replaced, oldest first.

    Each line ends with a path `longrun diff` takes, so two of them can be compared.
    """
    from longrun.core.plan.versions import list_versions

    found = list_versions(plan_path)
    if not found:
        typer.echo(f"error: no plan at {plan_path}", err=True)
        raise typer.Exit(code=2)
    for version in found:
        state = "current" if version.current else "replaced"
        typer.echo(
            f"{version.number:>3}  {state} {version.written_at:%Y-%m-%d %H:%M} UTC  {version.path}"
        )


def register(app: typer.Typer) -> None:
    app.command("chat")(chat)
    app.command("versions")(versions)


__all__ = ["chat", "register", "versions"]
