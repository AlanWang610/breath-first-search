"""`longrun diff` - where two plans part company, and what that changes (scope 7.8).

Two `plan.json` files give the whole answer: each place the lines differ, with every
scorer's flags compared there. A GPX file carries no scores, so when either side is one the
answer is the geometry, and the output says that is all it is.
"""

from __future__ import annotations

from pathlib import Path

import typer

from longrun.core.models.geometry import Route
from longrun.core.models.plan import Plan


def diff(
    a: Path = typer.Argument(..., help="A plan.json or a GPX file."),
    b: Path = typer.Argument(..., help="The one to compare with it."),
) -> None:
    """Compare two plans, or two GPX files, place by place."""
    from longrun.core.plan.diff import plan_diff, route_diff

    first, second = _read(a), _read(b)
    if isinstance(first, Plan) and isinstance(second, Plan):
        for line in plan_diff(first, second).lines():
            typer.echo(line)
        return
    geometry = route_diff(_line(first), _line(second))
    typer.echo(f"line: {geometry.summary()}")
    for span in geometry.spans:
        typer.echo(
            f"{span.start_m / 1000:.2f}-{span.end_m / 1000:.2f} km "
            f"(up to {span.max_offset_m:.0f} m apart)"
        )
    for new in geometry.added:
        at = f"{new.start_m / 1000:.2f}"
        if new.replaces:
            typer.echo(
                f"{at}-{new.end_m / 1000:.2f} km: {new.length_m / 1000:.2f} km another way "
                f"({new.length_delta_m:+.0f} m)"
            )
        else:
            typer.echo(f"{new.length_m / 1000:.2f} km added at {at} km")
    typer.echo("no scores compared: that needs a plan.json on both sides", err=True)


def _read(path: Path) -> Plan | Route:
    from longrun.core.geo.gpx import gpx_read

    try:
        if path.suffix.lower() == ".json":
            return Plan.model_validate_json(path.read_text(encoding="utf-8"))
        return gpx_read(path, route_id=path.stem)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: could not read {path}: {exc}", err=True)
        raise typer.Exit(code=2) from exc


def _line(source: Plan | Route) -> Route:
    return source.route if isinstance(source, Plan) else source


def register(app: typer.Typer) -> None:
    app.command("diff")(diff)
