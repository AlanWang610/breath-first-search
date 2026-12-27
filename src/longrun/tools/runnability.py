"""Scope 7.2: is this runnable? Tag-only measurements over the corridor.

Each tool is a thin wrapper over a scorer that already exists - the value of this module is
the mapping, not the code. A tool the scope names and this build cannot provide is
registered anyway and reports why, because a caller cannot tell an absent tool from a tool
that found nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from longrun.tools.base import (
    ToolSettings,
    ends_of,
    read_route,
    refusal,
    register_scorers,
    router_for,
    scoring_context,
    start_of,
    unavailable,
    what_helps,
)

#: Scope 7 tool name -> the scorer that answers it.
TOOLS = {
    "segment_hostility": "segment_hostility",
    "crossings": "crossings",
    "stop_density": "stop_density",
    "surface_profile": "surface_profile",
    "grade": "grade",
    "scenery": "scenery",
}


def register(server: Any, settings: ToolSettings) -> None:
    register_scorers(server, settings, TOOLS)

    @server.tool(
        name="cue_sheet",
        description=(
            "Scope 7.2: the turn list along a GPX or a stored plan, or for a route drawn "
            "between points, with turn count and ambiguity flags."
        ),
    )
    def cue_sheet(
        path: str | None = None,
        points: list[list[float]] | None = None,
        profile: str = "foot",
        gpx_path: str | None = None,
    ) -> dict[str, Any]:
        """`path` is scope 7.2's `cue_sheet(gpx)`; `points` are [lat, lon] to route between.
        `gpx_path` is `path` under the name the other tools have for it.

        A GPX has no turns in it, so its line is matched to the graph and the turns are the
        matched line's. A stored plan answers from the cue sheet it holds. Until M34 only
        `points` was taken, and re-routing a GPX between its ends would have described a
        different line.
        """
        from longrun.core.models.geometry import LatLon
        from longrun.core.models.plan import Plan
        from longrun.core.plan.cues import cues_for
        from longrun.core.plan.unnamed import describe_ways
        from longrun.core.routing.base import NoRouteError, RouterUnavailable
        from longrun.runtime import today_at

        path = path or gpx_path
        if (path is None) == (points is None):
            return unavailable("cue_sheet", "give either `path` or `points`")
        cross_at = None
        if path is not None and path.lower().endswith(".json"):
            plan = Plan.model_validate_json(Path(path).read_text(encoding="utf-8"))
            cross_at = [
                {"cum_dist_m": w.cum_dist_m, "text": w.label} for w in plan.signals_to_cross_at
            ]
            route, sheet = plan.route, plan.cues
            if not sheet.checked:
                sheet = cues_for(route, router_for(settings, ends_of(route)))
        elif path is not None:
            route = read_route(path)
            sheet = cues_for(route, router_for(settings, ends_of(route)))
        else:
            waypoints = [LatLon(lat=float(p[0]), lon=float(p[1])) for p in points or []]
            try:
                router = router_for(settings, waypoints)
                route, sheet = router.route_cues(waypoints, profile=profile)
            except (RouterUnavailable, NoRouteError) as exc:
                # No `blocked_on`: the tool exists now, so this is a fact about the call
                # rather than a gap in the build.
                return refusal("cue_sheet", exc, settings, waypoints)

        if any(cue.street_name is None and cue.way is None for cue in sheet.cues):
            start = start_of(today_at(route.points[0]).isoformat())
            with scoring_context(settings, route, start) as ctx:
                sheet = describe_ways(route, sheet, ctx.layers)
        why = [sheet.reason] if sheet.reason else []
        if not sheet.checked:
            why += what_helps(settings, ends_of(route))
        return {
            "name": "cue_sheet",
            "checked": sheet.checked,
            "reason": sheet.reason if sheet.checked else ". ".join(why),
            "route_id": route.id,
            "length_m": round(route.length_m, 1),
            "turn_count": sheet.turn_count,
            "ambiguous_count": len(sheet.ambiguous),
            "cues": [c.model_dump(mode="json") for c in sheet.cues],
            # A stored plan counts on these; a bare GPX has not been looked at for them.
            "cross_at": cross_at,
        }


__all__ = ["TOOLS", "register"]
