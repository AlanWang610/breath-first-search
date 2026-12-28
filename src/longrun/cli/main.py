"""Typer application root (scope 10.1).

This is the test harness as much as it is the user interface: every golden test runs
through these commands, with no model in the loop. Commands are registered here as their
layers land; the module exists from the first commit so `[project.scripts]` resolves.
"""

from __future__ import annotations

from typing import Any

import typer
from typer.core import TyperGroup

from longrun import __version__
from longrun.cli import (
    api,
    chat,
    diff,
    edit,
    export,
    feedback,
    freeze,
    history,
    label,
    metrics,
    pages,
    plan,
    profile,
    refresh,
    region,
    render,
    repair,
    serve,
    services,
    transit,
    tune,
)


class _Reported(TyperGroup):
    """A profile, floors or notes file that will not do is an `error:` line, whoever read it."""

    def invoke(self, ctx: Any) -> Any:
        from longrun.core.preferences.floors import FloorViolation
        from longrun.core.preferences.store import ProfileError

        try:
            return super().invoke(ctx)
        except (ProfileError, FloorViolation) as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(code=2) from exc


app = typer.Typer(
    name="longrun",
    cls=_Reported,
    help="Verified routes and plan sheets for 20-100 km runs.",
    no_args_is_help=True,
    add_completion=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"longrun {__version__}")
        raise typer.Exit


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show the version and exit.",
    ),
) -> None:
    """Long-run planner."""


repair.register(app)
refresh.register(app)
freeze.register(app)
export.register(app)
region.register(app)
plan.register(app)
edit.register(app)
diff.register(app)
render.register(app)
chat.register(app)
serve.register(app)
history.register(app)
profile.register(app)
feedback.register(app)
metrics.register(app)
tune.register(app)
label.register(app)
pages.register(app)
api.register(app)
transit.register(app)
services.register(app)


if __name__ == "__main__":  # pragma: no cover
    app()
