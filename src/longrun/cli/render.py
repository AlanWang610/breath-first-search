"""`longrun render` - static map images of a route, for a person to look at (scope 7.9).

Scope 7.9's `render(gpx, layers)` is "a static map image per segment for human review", so
`--flagged` is the command it describes: one PNG for each segment the sheet lists.
"""

from __future__ import annotations

from pathlib import Path

import typer

from longrun.cli.diff import _read
from longrun.cli.repair import can_write
from longrun.core.data.cache import offline_from_env
from longrun.core.models.context import Budget
from longrun.core.models.plan import Plan
from longrun.runtime import runners_cache


def render(
    source: Path = typer.Argument(..., help="A plan.json or a GPX file."),
    out: Path = typer.Option(..., "--out", help="Folder to write the images in."),
    segment: list[str] = typer.Option([], "--segment", help="A segment id. Repeat for more."),
    flagged: bool = typer.Option(False, "--flagged", help="Every segment the sheet lists."),
    layers: str = typer.Option(
        "basemap,alternatives,flags,places",
        "--layers",
        help="What to draw: basemap or imagery (0.5 m, slow), alternatives, flags, places.",
    ),
) -> None:
    """Draw a plan or a GPX as PNG maps: the whole route, or one image per segment."""
    from longrun.core.data.tiles import TileConfigError
    from longrun.core.export.render import TILES_PER_IMAGE, render_route, sheet_segments

    can_write(out, folder=True)
    read = _read(source)
    plan = read if isinstance(read, Plan) else None
    route = read.route if isinstance(read, Plan) else read
    if plan is None and (segment or flagged):
        typer.echo("error: a GPX has no segments; those need a plan.json", err=True)
        raise typer.Exit(code=2)

    wanted: list[tuple[str, tuple[float, float] | None]] = [("route", None)]
    if plan is not None and (segment or flagged):
        spans = {s.id: (s.cum_start_m, s.cum_start_m + s.length_m) for s in plan.segments}
        unknown = [name for name in segment if name not in spans]
        if unknown:
            typer.echo(f"error: no such segment: {', '.join(unknown)}", err=True)
            raise typer.Exit(code=2)
        names = [*segment, *(sheet_segments(plan) if flagged else [])]
        wanted = [(name, spans[name]) for name in dict.fromkeys(names)]
        if not wanted:
            typer.echo("no segment was flagged")
            return

    out.mkdir(parents=True, exist_ok=True)
    chosen = [layer.strip() for layer in layers.split(",") if layer.strip()]
    with runners_cache(offline=offline_from_env()) as cache:
        for name, span in wanted:
            try:
                drawn = render_route(
                    route,
                    cache=cache,
                    budget=Budget(imagery_tiles_max=TILES_PER_IMAGE),
                    layers=chosen,
                    plan=plan,
                    span=span,
                    label=None if span is None else name,
                )
            except (TileConfigError, ValueError) as exc:
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(code=2) from exc
            path = out / f"{name}.png"
            path.write_bytes(drawn.png)
            for note in drawn.notes:
                typer.echo(f"{name}: {note}", err=True)
            typer.echo(f"wrote {path} ({len(drawn.png) / 1024:.0f} kB)")


def register(app: typer.Typer) -> None:
    app.command("render")(render)
