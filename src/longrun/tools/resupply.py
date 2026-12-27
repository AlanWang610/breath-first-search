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


def services(
    settings: ToolSettings,
    gpx_path: str,
    buffer_m: float | None = None,
    types: list[str] | None = None,
    day: str | None = None,
    start: str | None = None,
) -> dict[str, Any]:
    """`services_along` over one route, for the tool and the command alike.

    `day` is today, where the route is, unless somebody says otherwise: a city's own list of
    fountains is fetched for one, and kept for it. With a `start` urgent care is read at the hour
    the run passes it, and one that is shut then is named only as shut. Without one no hours are
    read, and those of the rest are `resupply_schedule`'s in either case.
    """
    from longrun.core.geo.dem import sample_elevation
    from longrun.core.geo.segments import segment_route
    from longrun.core.pacing.on_route import pace_route
    from longrun.core.scorers.services import DEFAULT_BUFFER_M, SERVICE_CATEGORIES, services_along
    from longrun.runtime import today_at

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
    start_at = start_of(day or today_at(route.points[0]).isoformat(), start)
    with scoring_context(settings, route, start_at) as ctx:
        segments = segment_route(route)
        etas = None
        if start:
            heights = sample_elevation(route, ctx.rasters)
            etas = pace_route(route, segments, ctx, start_at, heights).etas
        result = services_along(
            route,
            segments,
            ctx,
            etas,
            buffer_m=reach,
            types={category for category in SERVICE_CATEGORIES if category in types}
            if types
            else None,
        )
    answer = dict(result.model_dump(mode="json"))
    return answer | ({"notes": list(notes)} if (notes := ctx.budget.degradation) else {})


#: The furthest a caller may look, in metres. Past the corridor a fixture was frozen with
#: (400 m) a frozen layer holds nothing, and past this it is a map search, not a route's.
MAX_BUFFER_M = 5_000.0


def register(server: Any, settings: ToolSettings) -> None:
    register_scorers(server, settings, TOOLS)

    @server.tool(
        name="services_along",
        description=(
            "Scope 7.5: water, toilets, food and urgent care beside a GPX route, from OSM, "
            "Overture Places and a city's own list where it has one, with the distance to the "
            "next of each. types is any of water, toilet, food, medical (default all); "
            "buffer_m is how far off the route to look (default 200). Urgent care is always "
            "looked for within 2 km; with start (HH:MM) it is read at the hour the run passes, "
            "and resupply_schedule reads the hours of the rest."
        ),
    )
    def _services_along(
        gpx_path: str,
        buffer_m: float | None = None,
        types: list[str] | None = None,
        date: str | None = None,
        start: str | None = None,
    ) -> dict[str, Any]:
        return services(settings, gpx_path, buffer_m, types, date, start)


__all__ = ["MAX_BUFFER_M", "TOOLS", "register", "services"]
