"""Scope 7.7: getting there, getting out, and being reachable.

Each tool is a thin wrapper over a scorer that already exists - the value of this module is
the mapping, not the code. `transit_at` is the exception: it is a question about a point
rather than a route, so it reads the timetable directly (M26.12, ADR 0065).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from longrun.tools.base import ToolSettings, register_scorers, start_of, unavailable

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.timetable import FileTimetable

#: Scope 7 tool name -> the scorer that answers it.
TOOLS = {
    "transit": "transit",
    "bailouts": "bailouts",
    "crew_points": "crew_points",
    "cell_coverage": "cell_coverage",
    "start_time_optimizer": "start_time_optimizer",
}


def live_timetable(settings: ToolSettings) -> FileTimetable:
    """The frozen timetable with its live half, for the two doors that ask about a point."""
    from longrun.core.data.cache import SqliteCache
    from longrun.core.data.timetable import FileTimetable
    from longrun.runtime import live_transit

    cache = SqliteCache(settings.cache_path or ":memory:", offline=settings.offline)
    return FileTimetable(settings.root, live=live_transit(cache))


def register(server: Any, settings: ToolSettings) -> None:
    register_scorers(server, settings, TOOLS)

    @server.tool(
        name="transit_at",
        description=(
            "Scope 7.7: the next departures from the stations within radius_m of a point, at "
            "the time a runner walking there from it would arrive. Read from the timetable "
            "frozen beside the fixtures (ADR 0065); for a time in the next two hours, amended "
            "by the agency's live feed where it publishes one, with live_at set, and with its "
            "service alerts up to two weeks ahead (ADR 0079). date is YYYY-MM-DD and time "
            "HH:MM, local."
        ),
    )
    def _transit_at(
        lat: float, lon: float, date: str, time: str = "07:00", radius_m: float = 1000.0
    ) -> dict[str, Any]:
        """Departure boards near a point (M26.12).

        Takes a point rather than a stop id, as `cue_sheet` takes points rather than a GPX:
        a caller asking "can I get home from here" has a place, not an agency's stop code.
        A timetable that is not there is a reason without `blocked_on`: the tool exists, and
        this data root has no slice for it to read.
        """
        from longrun.core.data.file_store import FileLayerStore, LayerNotFound
        from longrun.core.data.timetable import boards_near

        timetable = live_timetable(settings)
        if not timetable.has_timetable():
            return unavailable(
                "transit_at",
                f"no timetable is frozen under {settings.root.name}; "
                "freeze-fixture --layers transit_timetable writes one",
            )
        at = start_of(date, time)
        try:
            found = boards_near(
                FileLayerStore(settings.root), timetable, lat, lon, at, radius_m=radius_m
            )
        except LayerNotFound:
            return unavailable("transit_at", "no transit stops layer under this data root")
        return {
            "name": "transit_at",
            "checked": True,
            "at": at.isoformat(),
            "radius_m": radius_m,
            "vintage": timetable.vintage(),
            "boards": [
                {"walk_m": walk, "summary": board.summary(), **board.model_dump(mode="json")}
                for board, walk in found
            ],
        }


__all__ = ["TOOLS", "live_timetable", "register"]
