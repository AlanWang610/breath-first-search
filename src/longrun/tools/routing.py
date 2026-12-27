"""Scope 7.1: drawing a line, and what the ground under it does.

The one group whose tools are not scorers. `pacing_model` is scope 7.3 and the scaffold's
module list gives it no home of its own; it goes here because an ETA is a property of a
drawn route, and a group of one would be a file for the sake of the table.
"""

from __future__ import annotations

import tempfile
from bisect import bisect_right
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from longrun.core.plan.whole import unwritable
from longrun.tools.base import (
    ToolSettings,
    ends_of,
    read_route,
    refusal,
    router_for,
    start_of,
    unavailable,
    what_helps,
)

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.geometry import Route
    from longrun.core.models.request import PlanRequest
    from longrun.core.models.routing import RoutingPolicy


def register(server: Any, settings: ToolSettings) -> None:
    @server.tool(name="geocode", description="Scope 8.1 step 1: a place name to a point.")
    def geocode_tool(query: str, limit: int = 5) -> dict[str, Any]:
        """The last thing standing between a sentence and a `PlanRequest`."""
        from longrun.core.data.geocode import SOURCE, geocode
        from longrun.core.export.attribution import attributions_for
        from longrun.core.models.geometry import Route, RoutePoint
        from longrun.tools.base import scoring_context, start_of

        # A geocode needs a cache and a budget, which live on a context, and a context is
        # built around a route. A one-point stand-in is honest about that rather than
        # opening a second door for this one tool to use.
        stand_in = Route(
            id="geocode",
            points=[
                RoutePoint(lat=0.0, lon=0.0, cum_dist_m=0.0),
                RoutePoint(lat=0.0, lon=0.001, cum_dist_m=111.0),
            ],
        )
        with scoring_context(settings, stand_in, start_of("2026-01-01")) as ctx:
            found = geocode(query, ctx, limit=limit)
        return {
            "query": found.query,
            "checked": found.answered,
            "reason": found.reason,
            "places": [
                {"name": p.name, "lat": p.lat, "lon": p.lon, "kind": p.kind} for p in found.places
            ],
            # A plan made from the point is given coordinates, and cannot say where they are from.
            "attribution": "; ".join(each.line() for each in attributions_for([SOURCE])),
        }

    def _vector(neutral: bool, router: Any) -> tuple[Any, Any, Any]:
        """The router, model and record these tools draw with, as `plan` uses them.

        Both drew with no model until M24, so a runner's saved fit would never have reached
        chat (scope 3.9: one surface). The profile is read per call, as `scoring_context`
        reads it, so a `tune --save` applies without restarting the server.
        """
        from longrun.core.preferences.remarks import profile_in_use
        from longrun.core.routing.custom_model import costing, drawn_with, on_graph
        from longrun.core.routing.hills import CheckedHills

        profile = profile_in_use()
        drawn = on_graph(drawn_with(profile, neutral=neutral), profile, router)
        return CheckedHills(router, drawn, profile), costing(drawn, profile), drawn

    @server.tool(name="route", description="Scope 7.1: draw a pedestrian route.")
    def route(
        points: list[list[float]],
        profile: str = "foot",
        neutral: bool = False,
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: dict[str, Any] | None = None,
        destination: str | None = None,
    ) -> dict[str, Any]:
        """Draw a line through `points` ([lat, lon] each) and write it as a GPX.

        The GPX is at the returned `gpx_path`, which is what every other tool here takes; name
        a `destination` to choose where. `ways` is the line from start to finish, one entry per
        stretch on one OSM way, with that way's tags and the graph's own values for it.

        `avoid_polygons` are GeoJSON polygons to stay out of. The line is drawn with the
        runner's saved vector, unless `neutral` leaves it and their hills out or `custom_model`
        gives a GraphHopper custom model to use in its place. `drawn_with` names every term sent.
        """
        from longrun.core.models.geometry import LatLon
        from longrun.core.routing.avoid import area_from_polygon
        from longrun.core.routing.base import NoRouteError, RouterUnavailable
        from longrun.core.routing.graphhopper import (
            WAY_ID_DETAIL,
            encoded_along,
            path_to_route,
            route_body,
            summary_details,
            where_asked,
        )

        if destination is not None and (why := unwritable(Path(destination))):
            return unavailable("route", why)
        areas: list[dict[str, Any]] = []
        for index, polygon in enumerate(avoid_polygons or []):
            area, why = area_from_polygon(polygon, area_id=f"avoid_{index}")
            if area is None:
                # Drawn without it, the line could run through what it was told to avoid.
                return unavailable("route", f"avoid polygon {index + 1}: {why}")
            areas.append(area)
        waypoints = [LatLon(lat=p[0], lon=p[1]) for p in points]
        try:
            router = router_for(settings, waypoints)
            checked, model, vector = _vector(neutral, router)
            text = vector.text
            if custom_model is not None:
                model, text = custom_model, "the custom model given"
            elif vector.hills == "routed":
                # Which of its models may be used is settled first. The request below is the
                # one that says what the line is made of.
                checked.route(
                    waypoints, profile=profile, avoid_polygons=areas or None, custom_model=model
                )
                model, text = checked.used, checked.settled(vector).text
            details = (*summary_details(has_lts="lts" in router.encoded_values()), WAY_ID_DETAIL)
            body = route_body(waypoints, profile, areas or None, model, details=details)
            path = where_asked(router.paths, body, waypoints)[0]
            drawn = path_to_route(path, route_id="generated")
        except (RouterUnavailable, NoRouteError) as exc:
            return refusal("route", exc, settings, waypoints)
        return {"drawn_with": text} | _line(settings, drawn, destination, encoded_along(path))

    @server.tool(name="alternatives", description="Scope 7.1: candidates to score.")
    def alternatives(
        gpx_path: str,
        start_m: float | None = None,
        end_m: float | None = None,
        k: int = 3,
        neutral: bool = False,
        segment_idx: int | None = None,
        avoid_names: list[str] | None = None,
    ) -> dict[str, Any]:
        """Other lines for one part of a route, each the whole route with that part replaced.

        `gpx_path` may be a stored plan.json: what that plan was to stay off, each of these
        stays off too. `avoid_names` are streets or places to stay off besides; `notes` says
        what each name was taken for, or that it could not be honoured. A street there is no
        line without is opened, as it is for a plan (past one part, near the run's own points
        only), and `notes` says so; `along_avoided` is how much of a candidate runs on it.
        With no candidates, `reason` says why.

        Name the part in metres (`start_m`, `end_m`) or as `segment_idx`, the number in a
        segment's id on the plan sheet. With neither, whole-route alternatives between the
        same two ends. Each candidate is written as a GPX of its own. `k` is the most to give.
        """
        from longrun.core.models.geometry import LatLon
        from longrun.core.plan.avoided import open_if_shut, readings
        from longrun.core.routing.base import NoRouteError, RouterUnavailable
        from longrun.core.routing.detour import variants
        from longrun.core.routing.spurs import joiner, without_doubling, without_spurs

        line, request, policy = _staying_off(settings, gpx_path, avoid_names or [])
        if segment_idx is not None:
            segments = _segments_of(settings, line)
            if not 0 <= segment_idx < len(segments):
                return unavailable(
                    "alternatives", f"no segment {segment_idx}: the route has {len(segments)}"
                )
            start_m, end_m = segments[segment_idx].cum_start_m, segments[segment_idx].cum_end_m
        around = None if start_m is None or end_m is None else (start_m, end_m)
        try:
            router, model, vector = _vector(neutral, router_for(settings, ends_of(line)))
        except RouterUnavailable as exc:
            return refusal("alternatives", exc, settings, ends_of(line))

        def others(areas: list[dict[str, Any]] | None) -> list[Route]:
            if around is None:
                drawn = router.alternatives(
                    line, None, k=k + 1, avoid_polygons=areas, custom_model=model
                )
                join = joiner(router, areas, model)
                found = [without_doubling(without_spurs(each), join) for each in drawn]
            else:
                found = variants(
                    router, line, *around, k=k + 1, custom_model=model, avoid_polygons=areas or []
                )
            if not found:
                raise NoRouteError(ends[0], ends[1])
            return found

        reason = None
        ends = [LatLon(lat=p.lat, lon=p.lon) for p in (line.points[0], line.points[-1])]
        points = [p for p in (request.start, *request.via, request.end) if p is not None]
        try:
            found, policy = open_if_shut(policy, points or ends, others, all_along=around is None)
        except NoRouteError:
            found = []
        # The router counts its first line among them, and that is most often this one. Taken out
        # here and not before: a street is opened where there is no line, not for want of another.
        found = [each for each in found if not _same_line(line, each)][: max(k, 0)]
        if not found:
            part = "" if around is None else f" for km {around[0] / 1000:g} to {around[1] / 1000:g}"
            kept = " that stays off what it is to avoid" if policy.avoid_polygons else ""
            reason = ". ".join(
                [
                    f"the router has no other line{part}{kept}",
                    *what_helps(settings, ends_of(line)),
                ]
            )
        return {
            "count": len(found),
            "around_m": around,
            "candidates": [
                {"id": each.id}
                | _line(settings, each, None)
                | {"along_avoided": _along(settings, each, request.avoid_names, readings(policy))}
                for each in found
            ],
            "drawn_with": router.settled(vector).text,
            "notes": [
                *policy.read_as,
                *policy.notes,
                *([policy.opened] if policy.opened else []),
            ],
        } | ({} if reason is None else {"reason": reason})

    @server.tool(name="map_match", description="Scope 7.1: snap a track to the graph.")
    def map_match(gpx_path: str, destination: str | None = None) -> dict[str, Any]:
        """The ways a recorded track followed, and the track redrawn along them as a GPX."""
        if destination is not None and (no := unwritable(Path(destination))):
            return unavailable("map_match", no)
        track = read_route(gpx_path)
        matched, way_ids = router_for(settings, ends_of(track)).map_match(track)
        known = sum(1 for w in way_ids if w is not None)
        if not known:
            why = ["no router here could match the track to its graph"]
            return unavailable("map_match", ". ".join(why + what_helps(settings, ends_of(track))))
        return {"way_ids_known": known} | _line(settings, matched, destination)

    @server.tool(name="elevation_profile", description="Scope 7.1: gain, loss and climbs.")
    def elevation_profile(gpx_path: str, date: str, start: str | None = None) -> dict[str, Any]:
        from longrun.core.data.where import no_terrain
        from longrun.core.geo.dem import elevation_profile as profile_of
        from longrun.core.geo.dem import sample_elevation
        from longrun.tools.base import scoring_context

        route = read_route(gpx_path)
        with scoring_context(settings, route, start_of(date, start)) as ctx:
            elevations = sample_elevation(route, ctx.rasters)
        if all(each is None for each in elevations):
            # A gain of 0 m is what a flat route has.
            lacking = no_terrain()
            why = "no terrain model here covers this route" + (f": {lacking}" if lacking else "")
            return unavailable("elevation_profile", why)
        return profile_of(route, elevations).model_dump(mode="json")

    @server.tool(name="pacing_model", description="Scope 7.3: ETAs along the route.")
    def pacing_model(gpx_path: str, date: str, start: str | None = None) -> dict[str, Any]:
        from longrun.core.geo.dem import sample_elevation
        from longrun.core.geo.segments import segment_route
        from longrun.core.pacing.on_route import pace_route
        from longrun.core.plan.pipeline import match_ways
        from longrun.tools.base import scoring_context

        route = read_route(gpx_path)
        start_at = start_of(date, start)
        with scoring_context(settings, route, start_at) as ctx:
            elevations = sample_elevation(route, ctx.rasters)
            match = match_ways(route, ctx)
            segments = segment_route(route, way_ids=match.way_ids if match else None)
            etas = pace_route(route, segments, ctx, start_at, elevations)
        return {
            "start": etas.etas[0].isoformat() if etas.etas else None,
            "finish": etas.etas[-1].isoformat() if etas.etas else None,
            "moving_time_s": etas.moving_time_s,
            "stopped_time_s": etas.stopped_time_s,
            # Scope 6.2's obligations travel with the ETAs, never separately: a caller that
            # gets times without the extrapolation warning has the least useful half.
            "caveats": list(etas.caveats),
        }


def _same_line(line: Route, other: Route) -> bool:
    from longrun.core.plan.diff import route_diff

    return route_diff(line, other).same_line


def _along(
    settings: ToolSettings, line: Route, names: list[str], read: dict[str, str]
) -> list[str]:
    """What the plan sheet would say of a line that is on a street it was to stay off."""
    from longrun.core.plan.avoided import along_avoided
    from longrun.tools.base import scoring_context

    if not names:
        return []
    with scoring_context(settings, line, start_of("2026-01-01")) as ctx:
        return along_avoided(line, names, ctx.layers, read)


def _staying_off(
    settings: ToolSettings, path: str, names: list[str]
) -> tuple[Route, PlanRequest, RoutingPolicy]:
    """The line at `path`, the request behind it, and what another line for it must stay out of.

    A GPX has no request of its own; a plan has.
    """
    from longrun.core.models.plan import Plan
    from longrun.core.models.request import PlanRequest
    from longrun.core.models.routing import RoutingPolicy
    from longrun.core.plan.avoided import policy_for
    from longrun.runtime import today_at
    from longrun.tools.base import scoring_context

    if path.lower().endswith(".json"):
        plan = Plan.model_validate_json(Path(path).read_text(encoding="utf-8"))
        line, request = plan.route, plan.request
        settings = replace(settings, snapshot=plan.manifest.snapshot.model_copy(deep=True))
    else:
        line = read_route(path)
        request = PlanRequest(mode="repair", date=today_at(line.points[0]))
    request = request.model_copy(update={"avoid_names": [*request.avoid_names, *names]})
    if not request.avoid_names:
        return line, request, RoutingPolicy(avoid_polygons=list(request.avoid_polygons))
    with scoring_context(settings, line, start_of(request.date.isoformat())) as ctx:
        return line, request, policy_for(request, None, ctx, line)


def _line(
    settings: ToolSettings,
    line: Route,
    destination: str | None,
    encoded: list[tuple[float, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """A drawn line as an answer: where its GPX is, and what it is made of (scope 7.1).

    A length and a count of points was all these tools gave until ADR 0090, and every other
    tool asks for a GPX: a chat could draw a route and do nothing with it.
    """
    from longrun.core.geo.gpx import gpx_write

    if destination is None:
        destination = str(Path(tempfile.mkdtemp(prefix="longrun-")) / f"{line.id}.gpx")
    written = gpx_write(line, destination)
    ways, reason = _ways_along(settings, line, encoded or [])
    return {
        "route_id": line.id,
        "gpx_path": str(written),
        "length_m": round(line.length_m, 1),
        "points": len(line.points),
        "ways": ways,
        "tags_checked": reason is None,
    } | ({} if reason is None else {"tags_reason": reason})


def _ways_along(
    settings: ToolSettings, line: Route, encoded: list[tuple[float, dict[str, Any]]]
) -> tuple[list[dict[str, Any]], str | None]:
    """Each stretch on one way, its tags and the graph's values; and why tags are missing."""
    from longrun.core.data.file_store import LayerNotFound
    from longrun.core.geo.segments import segment_route
    from longrun.core.scorers._common import segment_tags, way_tags_in_corridor
    from longrun.tools.base import scoring_context, start_of

    way_ids = [point.way_id for point in line.points]
    segments = segment_route(line, way_ids=way_ids)
    by_way: dict[int, dict[str, Any]] = {}
    reason: str | None = None
    try:
        # A tag has no date; a context needs one.
        with scoring_context(settings, line, start_of("2026-01-01")) as ctx:
            by_way = way_tags_in_corridor(line, ctx)
    except (LayerNotFound, FileNotFoundError) as exc:
        reason = f"no ways layer to read tags from: {exc}"
    starts = [start for start, _ in encoded]
    out: list[dict[str, Any]] = []
    for segment in segments:
        stretch: dict[str, Any] = {
            "id": segment.id,
            "start_m": round(segment.cum_start_m, 1),
            "end_m": round(segment.cum_end_m, 1),
            "way_id": segment.way_id,
            "tags": segment_tags(segment, by_way),
        }
        if encoded:
            middle = (segment.cum_start_m + segment.cum_end_m) / 2
            stretch["encoded"] = encoded[max(bisect_right(starts, middle) - 1, 0)][1]
        out.append(stretch)
    return out, reason


def _segments_of(settings: ToolSettings, line: Route) -> list[Any]:
    """The segments a plan of this line would have, so an index means what the sheet's does."""
    from longrun.core.geo.segments import segment_route
    from longrun.core.plan.pipeline import match_ways
    from longrun.tools.base import scoring_context, start_of

    with scoring_context(settings, line, start_of("2026-01-01")) as ctx:
        match = match_ways(line, ctx)
    return segment_route(line, way_ids=match.way_ids if match else None)


__all__ = ["register"]
