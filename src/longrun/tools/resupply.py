"""Scope 7.5: water, toilets, food, and the gaps between them.

`resupply_schedule` is a thin wrapper over the scorer - the value of the mapping, not of any
code here. `services_along` is a wrapper with the two arguments scope 7.5 gives it: how far
off the route to look, and for what (ADR 0078).
"""

from __future__ import annotations

from typing import Any

from longrun.tools.base import (
    ToolSettings,
    read_route,
    register_scorers,
    scoring_context,
    start_of,
    unavailable,
)

#: Scope 7 tool name -> the scorer that answers it.
TOOLS = {"resupply_schedule": "resupply_schedule"}

#: The day a service question is opened on when nobody gives one. Nothing `services_along`
#: measures changes with the date; the scoring context needs one to exist.
ANY_DAY = "2026-01-01"


def services(
    settings: ToolSettings,
    gpx_path: str,
    buffer_m: float | None = None,
    types: list[str] | None = None,
) -> dict[str, Any]:
    """`services_along` over one route, for the tool and the command alike."""
    from longrun.core.geo.segments import segment_route
    from longrun.core.scorers.services import DEFAULT_BUFFER_M, SERVICE_CATEGORIES, services_along

    unknown = sorted(set(types or ()) - set(SERVICE_CATEGORIES))
    if unknown:
        known = ", ".join(SERVICE_CATEGORIES)
        return unavailable(
            "services_along", f"no such type: {', '.join(unknown)}; the types are {known}"
        )
    reach = DEFAULT_BUFFER_M if buffer_m is None else buffer_m
    if not 0 < reach <= MAX_BUFFER_M:
        return unavailable("services_along", f"buffer_m must be over 0 and at most {MAX_BUFFER_M}")
    route = read_route(gpx_path)
    with scoring_context(settings, route, start_of(ANY_DAY)) as ctx:
        result = services_along(
            route,
            segment_route(route),
            ctx,
            buffer_m=reach,
            types={category for category in SERVICE_CATEGORIES if category in types}
            if types
            else None,
        )
    return dict(result.model_dump(mode="json"))


#: The furthest a caller may look, in metres. Past the corridor a fixture was frozen with
#: (400 m) a frozen layer holds nothing, and past this it is a map search, not a route's.
MAX_BUFFER_M = 5_000.0


def register(server: Any, settings: ToolSettings) -> None:
    register_scorers(server, settings, TOOLS)

    @server.tool(
        name="services_along",
        description=(
            "Scope 7.5: water, toilets, food and urgent care beside a GPX route, from OSM and "
            "Overture Places, with the distance to the next of each. types is any of water, "
            "toilet, food, medical (default all); buffer_m is how far off the route to look "
            "(default 200). Urgent care is always looked for within 2 km."
        ),
    )
    def _services_along(
        gpx_path: str,
        buffer_m: float | None = None,
        types: list[str] | None = None,
        date: str | None = None,
        start: str | None = None,
    ) -> dict[str, Any]:
        """`date` and `start` are accepted because every other scorer tool takes them, and
        unused because nothing here changes with the hour."""
        return services(settings, gpx_path, buffer_m, types)


__all__ = ["ANY_DAY", "MAX_BUFFER_M", "TOOLS", "register", "services"]
