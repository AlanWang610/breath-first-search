"""Scope 7.7: getting there, getting out, and being reachable.

Each tool is a thin wrapper over a scorer that already exists - the value of this module is
the mapping, not the code. `transit_at` is the exception: it is a question about a point
rather than a route, so it reads the timetable directly (M26.12, ADR 0065).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from longrun.tools.base import ToolSettings, register_scorers, score_with, start_of, unavailable

if TYPE_CHECKING:  # pragma: no cover
    from datetime import datetime

    from longrun.core.models.transit import DepartureBoard

#: Scope 7 tool name -> the scorer that answers it.
TOOLS = {
    "transit": "transit",
    "bailouts": "bailouts",
    "crew_points": "crew_points",
    "cell_coverage": "cell_coverage",
}


def boards_at(
    settings: ToolSettings, lat: float, lon: float, at: datetime, radius_m: float
) -> tuple[list[tuple[DepartureBoard, float]], str | None]:
    """The boards near a point and the timetable's vintage, for the two doors that ask.

    `LookupError` with the reason where there is no timetable to read: neither a region
    built here nor a slice under the data root.
    """
    from longrun.core.data.file_store import LayerNotFound
    from longrun.core.data.timetable import boards_near
    from longrun.core.data.where import no_regions
    from longrun.regions.routers import region_specs
    from longrun.runtime import open_transit, runners_cache

    with (
        runners_cache(settings.cache_path, offline=settings.offline, root=settings.root) as cache,
        open_transit(lat, lon, root=settings.root, cache=cache, offline=settings.offline) as (
            layers,
            timetable,
        ),
    ):
        if not timetable.has_timetable():
            unread = "" if region_specs() else f": no region file was read ({no_regions()})"
            raise LookupError(
                "no region built here has a timetable for this point, and none is frozen "
                f"under {settings.root.name}{unread}"
            )
        try:
            found = boards_near(layers, timetable, lat, lon, at, radius_m=radius_m)
        except LayerNotFound as exc:
            raise LookupError("no transit stops layer to look for a station in") from exc
        return found, timetable.vintage()


def register(server: Any, settings: ToolSettings) -> None:
    register_scorers(server, settings, TOOLS)

    @server.tool(
        name="start_time_optimizer",
        description=(
            "Scope 7.7: a route's heat, sun, daylight, open services and trains home for each "
            "start in a window, and which gates, parks, tides and closures it meets while they "
            "are shut (on_arrival, there only when some start meets one). window is HH:MM-HH:MM, "
            "past midnight if need be; without one, the hours around start. It is told of no time "
            "limit, so its coolest and shadiest are of every start; a plan's own sheet marks the "
            "starts that break one."
        ),
    )
    def start_time_optimizer(
        gpx_path: str, date: str, window: str | None = None, start: str | None = None
    ) -> dict[str, Any]:
        """The one scorer tool whose question is a span of hours and not one."""
        from longrun.planning import BadRequest, read_window

        try:
            asked = read_window(window)
        except BadRequest as exc:
            return unavailable("start_time_optimizer", str(exc))
        if asked is not None and start:
            return unavailable("start_time_optimizer", "give `window` or `start`, not both")
        if asked is not None:
            start = f"{asked.earliest:%H:%M}"
        name = "start_time_optimizer"
        return dict(score_with(settings, name, gpx_path, date, start, window=asked))

    @server.tool(
        name="transit_at",
        description=(
            "Scope 7.7: the next departures from the stations within radius_m of a point, at "
            "the time a runner walking there from it would arrive, in a straight line "
            "(walk_m): over a river or up a bluff it is further. Read from the schedules a "
            "built region loaded, or the slice frozen beside a fixture (ADR 0065); for a time "
            "in the next two hours, amended by the agency's live feed where it publishes one, "
            "with live_at set, and with its service alerts up to two weeks ahead (ADR 0079). "
            "date is YYYY-MM-DD and time HH:MM, local."
        ),
    )
    def _transit_at(
        lat: float, lon: float, date: str, time: str = "07:00", radius_m: float = 1000.0
    ) -> dict[str, Any]:
        """Departure boards near a point (M26.12).

        Takes a point rather than a stop id, as `cue_sheet` takes points rather than a GPX:
        a caller asking "can I get home from here" has a place, not an agency's stop code.
        A timetable that is not there is a reason without `blocked_on`: the tool exists, and
        this machine has no schedule for it to read.
        """
        at = start_of(date, time)
        try:
            found, vintage = boards_at(settings, lat, lon, at, radius_m)
        except LookupError as exc:
            return unavailable("transit_at", str(exc))
        return {
            "name": "transit_at",
            "checked": True,
            "at": at.isoformat(),
            "radius_m": radius_m,
            "vintage": vintage,
            "boards": [
                {"walk_m": walk, "summary": board.summary(), **board.model_dump(mode="json")}
                for board, walk in found
            ],
        }


__all__ = ["TOOLS", "boards_at", "register"]
