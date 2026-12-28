"""`longrun transit-at` - the next departures near a point (scope 7.7, M26.12, ADR 0079).

The command half of `transit_at`, which scope 3.9 asks for before any UI control: tool and
CLI read the same `boards_near` over the same frozen timetable, so the two cannot answer
the same question differently.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import typer


def transit_at(
    lat: float = typer.Option(..., "--lat", help="Latitude of the point."),
    lon: float = typer.Option(..., "--lon", help="Longitude of the point."),
    date: str = typer.Option(..., "--date", help="Local date, YYYY-MM-DD."),
    time: str = typer.Option("07:00", "--time", help="Local time you leave the point, HH:MM."),
    radius_m: float = typer.Option(1000.0, "--radius-m", help="How far to look for stations."),
    fixtures: Path | None = typer.Option(
        None, "--fixtures", help="Directory of frozen layers; a built region otherwise."
    ),
) -> None:
    """What leaves the stations near a point, at the time you would walk to each.

    Read from the schedules the region build loaded, or from the slice frozen beside a
    fixture. For a time in the next two hours, amended by the agency's live feed where it has
    one (ADR 0079). Exits 1 when neither has a timetable for the point.
    """
    from longrun.core.export.departures import credits_of
    from longrun.core.models.transit import bound_for, last_said, line_times
    from longrun.tools.base import ToolSettings, start_of
    from longrun.tools.logistics import boards_at

    settings = ToolSettings.from_env()
    if fixtures is not None:
        settings = replace(settings, root=fixtures)
    try:
        found, vintage = boards_at(settings, lat, lon, start_of(date, time), radius_m)
    except LookupError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if not found:
        typer.echo(f"no station within {radius_m:.0f} m")
        return
    for board, walk in found:
        typer.echo(
            f"{board.station or board.stop_key} - {walk:.0f} m in a straight line, "
            f"reached {board.arrive_at:%H:%M}"
        )
        if board.lines:
            for line in board.lines:
                times = ", ".join(line_times(line))
                last = f" ({last_said(line)})" if line.last else ""
                typer.echo(f"  {bound_for(line.route, line.headsign)}: {times}{last}")
        else:
            typer.echo(f"  {board.summary()}")
        for note in board.notes():
            typer.echo(f"  note: {note}")
    typer.echo(f"timetable {vintage}")
    for credit in credits_of(board for board, _ in found):
        typer.echo(credit)


def register(app: typer.Typer) -> None:
    app.command("transit-at")(transit_at)


__all__ = ["register", "transit_at"]
