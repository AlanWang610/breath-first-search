"""`longrun services` - water, toilets, food and urgent care beside a route (scope 7.5).

The command half of the `services_along` tool, which scope 3.9 asks for before any UI
control: both call `tools.resupply.services`, so the two cannot answer differently.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import typer


def services(
    gpx_path: Path = typer.Argument(..., help="Route to look beside."),
    buffer_m: float = typer.Option(200.0, "--buffer-m", help="How far off the route to look."),
    types: str | None = typer.Option(
        None, "--types", help="Comma-separated: water, toilet, food, medical. Default all."
    ),
    fixtures: Path | None = typer.Option(
        None, "--fixtures", help="Directory of frozen layers. Default: the server's."
    ),
) -> None:
    """What a runner can use beside a route, in the order it is reached.

    From OSM amenities and, where a region build has loaded them, Overture Places. Opening
    hours are a question about an arrival time, and `longrun repair` answers it.
    """
    from longrun.tools.base import ToolSettings
    from longrun.tools.resupply import services as answer

    settings = ToolSettings(root=fixtures) if fixtures else ToolSettings.from_env()
    wanted = [name.strip() for name in types.split(",") if name.strip()] if types else None
    found = answer(settings, str(gpx_path), buffer_m, wanted)
    if found.get("reason"):
        typer.echo(f"error: {found['reason']}", err=True)
        raise typer.Exit(code=2)

    for place in sorted(found["waypoints"], key=lambda w: (w["cum_dist_m"], w["kind"])):
        note = f" ({place['detail']})" if place.get("detail") else ""
        typer.echo(
            f"{place['cum_dist_m'] / 1000:6.1f} km  {place['kind']:<8} {place['label']}, "
            f"{place['offset_m']:.0f} m off{note}"
        )
    # Absent where nothing was measured: with no amenities layer the coverage below is all of it.
    summary: dict[str, Any] = next(
        (m["values"] for m in found["measurements"] if m["segment_id"] == "route"), {}
    )
    for category in ("water", "toilet", "food"):
        gap = summary.get(f"max_{category}_gap_m")
        if gap is not None:
            typer.echo(f"longest stretch without {category}: {gap / 1000:.1f} km")
    for entry in found["coverage"]:
        if not entry["checked"]:
            typer.echo(f"not checked: {entry['reason']}")


def register(app: typer.Typer) -> None:
    app.command("services")(services)


__all__ = ["register", "services"]
