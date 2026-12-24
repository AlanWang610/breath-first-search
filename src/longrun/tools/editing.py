"""Scope 7.8: changing a plan rather than measuring one.

Five of these were new in M5 and cheap, because scope 9 and 10.1 already promised them and
the pieces each needed already existed. Two were not, and said so. `pin_waypoint` is the
sixth as of M11 - what it was waiting for was not effort but an owner: something that could
edit a *stored* request, since the loop takes its router waypoints from `PlanRequest` and a
via held anywhere else is a via no round will draw through. `place_notes` was the seventh,
once something modelled a user's note (`core/preferences/standing.py`, ADR 0071).
"""

from __future__ import annotations

from typing import Any

from longrun.tools.base import ToolSettings, read_route, unavailable


def register(server: Any, settings: ToolSettings) -> None:
    @server.tool(name="import_route", description="Scope 7.8: read a GPX into a route.")
    def import_route(gpx_path: str) -> dict[str, Any]:
        route = read_route(gpx_path)
        return {
            "route_id": route.id,
            "length_m": route.length_m,
            "points": len(route.points),
            "name": route.name,
        }

    @server.tool(name="lock_segment", description="Scope 7.8: exclude a range from rerouting.")
    def lock_segment(
        scratchpad_path: str, start_m: float, end_m: float, reason: str | None = None
    ) -> dict[str, Any]:
        """Writes through the scratchpad, which is where a lock has to live.

        A lock held only in a caller's memory is one the loop cannot honour on the next
        round and a later edit cannot know about - and scope 6.4 makes locks a property of the
        plan, not of the conversation.
        """
        from longrun.core.plan.scratchpad import Scratchpad

        pad = Scratchpad.load(scratchpad_path)
        pad.lock(start_m, end_m, reason=reason)
        pad.save(scratchpad_path)
        return {"locked": [r.model_dump(mode="json") for r in pad.locked]}

    @server.tool(name="route_diff", description="Scope 7.8: where two routes differ.")
    def route_diff_tool(gpx_a: str, gpx_b: str) -> dict[str, Any]:
        from longrun.core.plan.diff import route_diff

        diff = route_diff(read_route(gpx_a), read_route(gpx_b))
        return {
            "length_delta_m": diff.length_delta_m,
            "shared_fraction": round(diff.shared_fraction, 3),
            "summary": diff.summary(),
            "spans": [
                {
                    "start_m": round(s.start_m, 1),
                    "end_m": round(s.end_m, 1),
                    "max_offset_m": round(s.max_offset_m, 1),
                }
                for s in diff.spans
            ],
        }

    @server.tool(name="distance_markers", description="Scope 7.8: waypoints every N metres.")
    def distance_markers(gpx_path: str, interval_m: float = 1000.0) -> dict[str, Any]:
        route = read_route(gpx_path)
        markers: list[dict[str, Any]] = []
        target = interval_m
        for point in route.points:
            if point.cum_dist_m >= target:
                markers.append({"at_m": round(target), "lat": point.lat, "lon": point.lon})
                target += interval_m
        return {"interval_m": interval_m, "markers": markers}

    @server.tool(name="refresh_plan", description="Scope 7.8: re-score a stored plan.")
    def refresh_plan(
        plan_path: str, date: str, start: str = "07:00", write: bool = False
    ) -> dict[str, Any]:
        """The same function `longrun refresh` calls, so the two cannot drift.

        Re-scores the stored *route* rather than re-drawing it: a refresh answers "is this
        still true today", and re-routing would answer a different question.

        `write` defaults to False here and to True on the CLI, deliberately. An agent
        calling a tool that reads like a query should not silently overwrite the user's file.

        The context is opened with the stored plan's own snapshot pins. `ToolSettings.snapshot`
        defaults to empty and `from_env` never fills it, so every fresh coverage entry
        reported `vintage=None` while the manifest it was merged into still claimed the
        original pins.
        """
        from dataclasses import replace as _replace
        from pathlib import Path as _Path

        from longrun.core.models.plan import Plan
        from longrun.core.plan.refresh import rescore_plan
        from longrun.tools.base import scoring_context, start_of

        stored = Plan.model_validate_json(_Path(plan_path).read_text(encoding="utf-8"))
        start_at = start_of(date, start)
        pinned = _replace(settings, snapshot=stored.manifest.snapshot)
        with scoring_context(pinned, stored.route, start_at) as ctx:
            out = rescore_plan(stored, ctx, start_at=start_at)
        if write:
            _Path(plan_path).write_text(out.plan.model_dump_json(indent=2), encoding="utf-8")
        return {
            "plan_id": out.plan.id,
            "was": stored.request.date.isoformat(),
            "now": start_at.date().isoformat(),
            "rescored": list(out.delta.rescored),
            "carried": list(out.delta.carried),
            "changed": out.delta.lines(),
            "residual_flags": len(out.plan.residual_flags),
            "verify": out.plan.verify.summary() if out.plan.verify else None,
            "written": plan_path if write else None,
        }

    @server.tool(name="pin_waypoint", description="Scope 7.8: add a via point to a plan.")
    def pin_waypoint(
        scratchpad_path: str, lat: float, lon: float, at_m: float | None = None
    ) -> dict[str, Any]:
        """Writes through the scratchpad, for the same reason `lock_segment` does.

        This refused until M11 because "a via point is a property of the request, and
        editing a stored request in place has no owner yet". `Scratchpad.add_via` is that
        owner, and the reason it is the right one is the other half of the old refusal:
        the loop takes its waypoints from `PlanRequest`, so a via anywhere else is a via
        no round will route through.

        **Adding a via does not redraw the line**, and the result says so rather than
        implying otherwise. Drawing it is a routing call against the plan's own frozen
        policy, which is `longrun edit reroute`'s job and not a side effect of a pin.
        Until then the stored route does not visit the new point, and `gpx_verify` is
        what says so.
        """
        from longrun.core.models.geometry import LatLon
        from longrun.core.plan.scratchpad import Scratchpad

        pad = Scratchpad.load(scratchpad_path)
        point = LatLon(lat=lat, lon=lon)
        index = pad.add_via(point, at_m=at_m)
        pad.save(scratchpad_path)
        return {
            "checked": True,
            "via": [p.model_dump(mode="json") for p in pad.request.via],
            "inserted_at": index,
            "routed": False,
            "reason": "the stored line still runs where it did; re-route to draw through it",
        }

    @server.tool(
        name="place_notes",
        description=(
            "Scope 7.8: write down what the runner said about a way or an area, or list what "
            "is written down when no note is given."
        ),
    )
    def place_notes(
        note: str | None = None,
        way_id: int | None = None,
        area: list[list[float]] | None = None,
        radius_m: float | None = None,
        effect: str = "avoid",
        severity: float = 0.5,
    ) -> dict[str, Any]:
        """`area` is [lat, lon] points: one with `radius_m` round it, or a polygon.

        Stored as `stated`, so only what the runner themselves said belongs here. `effect` is
        `avoid`, `good` or `note`: the first two reach `segment_hostility` as a prior.
        """
        from datetime import date

        from longrun.core.models.geometry import LatLon
        from longrun.core.preferences.standing import add_note, load_notes
        from longrun.core.preferences.store import ProfileError

        try:
            added = None
            if note is not None:
                where: dict[str, Any] = {"way_id": way_id, "effect": effect, "severity": severity}
                where["area"] = [LatLon(lat=p[0], lon=p[1]) for p in area or []]
                where["radius_m"] = radius_m
                added = add_note(note, on=date.today(), **where)
            notes = load_notes()
        except (ProfileError, ValueError, IndexError) as exc:
            return unavailable("place_notes", str(exc))
        return {
            "name": "place_notes",
            "checked": True,
            "added": added.id if added else None,
            "notes": [n.model_dump(mode="json", exclude_none=True) for n in notes],
        }

    @server.tool(name="remove_place_note", description="Scope 7.8: take back one place note.")
    def remove_place_note(note_id: str) -> dict[str, Any]:
        from longrun.core.preferences.standing import remove_note
        from longrun.core.preferences.store import ProfileError

        try:
            gone = remove_note(note_id)
        except ProfileError as exc:
            return unavailable("remove_place_note", str(exc))
        return {"name": "remove_place_note", "checked": True, "removed": gone.note}


__all__ = ["register"]
