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
    fixtures: Path = typer.Option(
        Path("data"), "--fixtures", help="Directory holding transit_stops and the timetable."
    ),
) -> None:
    """What leaves the stations near a point, at the time you would walk to each.

    Read from `transit_timetable.json`, the agency's published schedule as a freeze sliced
    it. For a time in the next two hours, amended by the agency's live feed where it has one
    (ADR 0079). Exits 1 when no timetable is frozen under `--fixtures`.
    """
    from longrun.core.data.file_store import FileLayerStore, LayerNotFound
    from longrun.core.data.timetable import boards_near
    from longrun.core.models.transit import line_times
    from longrun.tools.base import ToolSettings, start_of
    from longrun.tools.logistics import live_timetable

    timetable = live_timetable(replace(ToolSettings.from_env(), root=fixtures))
    if not timetable.has_timetable():
        typer.echo(f"error: no timetable is frozen under {fixtures}", err=True)
        raise typer.Exit(code=1)
    at = start_of(date, time)
    try:
        found = boards_near(FileLayerStore(fixtures), timetable, lat, lon, at, radius_m=radius_m)
    except LayerNotFound as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if not found:
        typer.echo(f"no station within {radius_m:.0f} m")
        return
    for board, walk in found:
        typer.echo(
            f"{board.station or board.stop_key} - {walk:.0f} m walk, "
            f"reached {board.arrive_at:%H:%M}"
        )
        if board.lines:
            for line in board.lines:
                times = ", ".join(line_times(line))
                last = f" (last tonight {line.last:%H:%M})" if line.last else ""
                typer.echo(f"  {line.route} to {line.headsign}: {times}{last}")
        else:
            typer.echo(f"  {board.summary()}")
        for note in board.notes():
            typer.echo(f"  note: {note}")
    typer.echo(f"timetable {timetable.vintage()}")


def register(app: typer.Typer) -> None:
    app.command("transit-at")(transit_at)


__all__ = ["register", "transit_at"]
