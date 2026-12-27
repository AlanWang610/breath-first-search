"""Scope 7.8: changing a plan rather than measuring one.

Five of these were new in M5 and cheap, because scope 9 and 10.1 already promised them and
the pieces each needed already existed. Two were not, and said so. `pin_waypoint` is the
sixth as of M11 - what it was waiting for was not effort but an owner: something that could
edit a *stored* request, since the loop takes its router waypoints from `PlanRequest` and a
via held anywhere else is a via no round will draw through. `place_notes` was the seventh,
once something modelled a user's note (`core/preferences/standing.py`, ADR 0071).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, cast

from longrun.core.models.geometry import Route
from longrun.core.models.plan import Plan
from longrun.core.plan.versions import store_plan
from longrun.core.plan.whole import unwritable
from longrun.tools.base import (
    ToolSettings,
    read_route,
    reporting,
    scoring_context,
    start_of,
    unavailable,
)


def _plan_or_route(path: str) -> Plan | Route:
    if path.lower().endswith(".json"):
        return Plan.model_validate_json(Path(path).read_text(encoding="utf-8"))
    return read_route(path)


def _stored_plan(path: str) -> tuple[Plan, Path]:
    """The plan to change and the file it is in: for a scratchpad, the plan.json it is of.

    A `ValueError` says why there is none, and what to give instead.
    """
    from longrun.core.plan.scratchpad import plan_beside

    where = Path(path)
    if (found := plan_beside(where)) is not None:
        beside, said = found
        if beside is None:
            raise ValueError(said)
        where = beside
    try:
        return Plan.model_validate_json(where.read_text(encoding="utf-8")), where
    except OSError as exc:
        raise ValueError(f"could not read {where}: {exc.strerror}") from exc
    except ValueError as exc:
        raise ValueError(
            f"{where} is not a stored plan. Give the plan.json that `plan` or `repair` wrote; for "
            "a GPX, give `repair` the `locks` and `via` points with it"
        ) from exc


def _store(plan: Plan, path: Path, **request: Any) -> None:
    from longrun.core.plan.refresh import checked_for_request

    edited = plan.model_copy(update={"request": plan.request.model_copy(update=request)})
    store_plan(checked_for_request(edited), path)


def _route_of(source: Plan | Route) -> Route:
    return source.route if isinstance(source, Plan) else source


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

    @server.tool(
        name="lock_segment",
        description=(
            "Scope 7.8: exclude a range of a stored plan.json from rerouting, in metres from the "
            "start. `written` is the file it is in."
        ),
    )
    def lock_segment(
        plan_path: str, start_m: float, end_m: float, reason: str | None = None
    ) -> dict[str, Any]:
        """Writes to the stored plan, also when it is given the scratchpad beside it (ADR 0149).

        `repair` on the plan is the round that honours it.

        A lock held only in a caller's memory is one the loop cannot honour on the next
        round and a later edit cannot know about - and scope 6.4 makes locks a property of the
        plan, not of the conversation.
        """
        from longrun.core.plan.edits import lock_range, on_line

        try:
            plan, path = _stored_plan(plan_path)
            start_m, end_m = on_line(plan.route, start_m, end_m)
        except ValueError as exc:
            return unavailable("lock_segment", str(exc))
        locked = lock_range(plan.request.locked, start_m, end_m, reason)
        _store(plan, path, locked=locked)
        return {
            "checked": True,
            "written": str(path),
            "locked": [r.model_dump(mode="json") for r in locked],
        }

    @server.tool(
        name="route_diff",
        description="Scope 7.8: where two routes differ, and what each scorer says there.",
    )
    def route_diff_tool(a: str, b: str) -> dict[str, Any]:
        """`a` and `b` are each a GPX file or a stored `plan.json`.

        The per-difference score deltas need a plan on both sides, since a GPX carries no
        scores; without them `scored` is false rather than the deltas merely absent.
        """
        from longrun.core.plan.diff import plan_diff, route_diff

        try:
            first, second = _plan_or_route(a), _plan_or_route(b)
        except (OSError, ValueError) as exc:
            return unavailable("route_diff", str(exc))
        diff = route_diff(_route_of(first), _route_of(second))
        out: dict[str, Any] = {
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
            "added": [
                {
                    "start_m": round(s.start_m, 1),
                    "end_m": round(s.end_m, 1),
                    "length_m": round(s.length_m, 1),
                    "max_offset_m": round(s.max_offset_m, 1),
                }
                for s in diff.added
            ],
            "scored": False,
        }
        if isinstance(first, Plan) and isinstance(second, Plan):
            full = plan_diff(first, second)
            out["scored"] = True
            out["results"] = full.results.summary()
            out["spans"] = [
                {
                    "start_m": round(s.start_m, 1),
                    "end_m": round(s.end_m, 1),
                    "b_start_m": round(s.b_start_m, 1),
                    "b_end_m": round(s.b_end_m, 1),
                    "max_offset_m": round(s.max_offset_m, 1),
                    "length_delta_m": round(s.length_delta_m, 1),
                    "scores": [delta.model_dump(mode="json") for delta in s.scores],
                }
                for s in full.spans
            ]
            # What the spans leave of the whole. Without it a crossing a span adds and the rest
            # of the line takes away reads as one more.
            out["elsewhere"] = [delta.model_dump(mode="json") for delta in full.elsewhere]
        return out

    @server.tool(
        name="distance_markers",
        description="Scope 7.8: a waypoint every N km or miles, with its ETA.",
    )
    def distance_markers(
        path: str, interval: str = "5km", date: str | None = None, start: str | None = None
    ) -> dict[str, Any]:
        """`path` is a stored `plan.json`, whose own ETAs are used, or a GPX file.

        A GPX has no ETAs: give a `date` and they come from the pacing model at `start`.
        """
        from longrun.core.export.markers import distance_markers as markers_along
        from longrun.core.export.markers import parse_interval

        try:
            every = parse_interval(interval)
        except ValueError as exc:
            return unavailable("distance_markers", str(exc))
        try:
            source = _plan_or_route(path)
        except (OSError, ValueError) as exc:
            return unavailable("distance_markers", str(exc))
        route = _route_of(source)
        etas = source.etas if isinstance(source, Plan) else []
        if etas and (date or start):
            return unavailable(
                "distance_markers",
                "a stored plan's markers have its own times; `refresh_plan` gives it another day "
                "or hour",
            )
        if start and not date:
            return unavailable("distance_markers", "give a date with `start`: times need both")
        if not etas and date is not None:
            from longrun.core.geo.dem import sample_elevation
            from longrun.core.pacing.model import pacing_model

            with scoring_context(settings, route, start_of(date, start)) as ctx:
                etas = pacing_model(
                    route,
                    start_of(date, start),
                    curves=ctx.profile.pacing.value,
                    elevations=sample_elevation(route, ctx.rasters),
                ).etas
        return {
            "interval": interval,
            "markers": [
                {
                    "at_m": round(m.cum_dist_m, 1),
                    "label": m.label,
                    "lat": m.position.lat,
                    "lon": m.position.lon,
                    "eta": m.eta.isoformat() if m.eta else None,
                }
                for m in (markers_along(route, etas, every) if every else [])
            ],
        }

    @server.tool(
        name="export",
        description=(
            "Scope 7.8: write a stored plan as md, html, gpx, fit or tcx. A watch shows about 200 "
            "course points (50 on some older ones, `course_points`); `parts` splits a FIT or TCX "
            "into that many courses, or `auto` for the fewest that lose no turn, marker, danger or "
            "place with water, and keep a bailout every 3 km."
        ),
    )
    def export(
        plan_path: str,
        format: str,
        destination: str,
        markers: str = "5km",
        parts: int | Literal["auto"] = 1,
        course_points: int = 200,
    ) -> dict[str, Any]:
        """What `longrun export` writes, from the same function, with the same notes."""
        from longrun.core.export.course import ExportError
        from longrun.core.export.formats import (
            FORMATS,
            ExportFormat,
            export_parts,
            export_plan,
            part_path,
        )
        from longrun.core.export.markers import parse_interval

        if format not in FORMATS:
            return unavailable("export", f"{format!r} is not one of {', '.join(FORMATS)}")
        if course_points < 1:
            return unavailable("export", "course_points must be at least 1")
        if why := unwritable(Path(destination)):
            return unavailable("export", why)
        fmt = cast(ExportFormat, format)
        try:
            plan = Plan.model_validate_json(Path(plan_path).read_text(encoding="utf-8"))
            every = parse_interval(markers)
            if parts == 1:
                written = [export_plan(plan, fmt, markers=every, course_points=course_points)]
            else:
                written = export_parts(plan, fmt, parts, markers=every, course_points=course_points)
        except (OSError, ExportError, ValueError) as exc:
            return unavailable("export", str(exc))
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        files = []
        for number, each in enumerate(written, start=1):
            path = part_path(target, number, len(written))
            path.write_bytes(each.body)
            files.append(
                {
                    "wrote": str(path),
                    "bytes": len(each.body),
                    "points": each.points,
                    "notes": list(each.notes),
                }
            )
        answer = {"checked": True, "media_type": written[0].media_type}
        return {**answer, **files[0]} if len(files) == 1 else {**answer, "files": files}

    @server.tool(
        name="refresh_plan",
        description=(
            "Scope 7.8: re-score a stored plan, for its own day and hour or for the date "
            "(YYYY-MM-DD) and start (HH:MM) given. saved_profile=true scores all of it by the "
            "runner's saved profile and drops what the plan asked for itself. Writes only with "
            "write=true."
        ),
    )
    def refresh_plan(
        plan_path: str,
        date: str | None = None,
        start: str | None = None,
        saved_profile: bool = False,
        write: bool = False,
    ) -> dict[str, Any]:
        """The same function `longrun refresh` calls, so the two cannot drift.

        Without `date` or `start` it asks again about the plan's own.

        `saved_profile` scores it by the runner's profile as it is saved now, and by all of it:
        what this plan asked for itself is dropped.

        Re-scores the stored *route* rather than re-drawing it: a refresh answers "is this
        still true today", and re-routing would answer a different question.

        `write` defaults to False here and to True on the CLI, deliberately. An agent
        calling a tool that reads like a query should not silently overwrite the user's file.

        The context is opened as `longrun refresh` opens it: the runner's preferences and floors
        as they stand (`todays_profile`), and the stored plan's own snapshot pins, UTC offset,
        start window and re-scoring clock. `ToolSettings.snapshot` defaults to empty and
        `from_env` never fills it, so every fresh coverage entry reported `vintage=None` while
        the manifest it was merged into still claimed the original pins.
        """
        from pathlib import Path as _Path

        from longrun.agent.edits import todays_profile
        from longrun.core.models.plan import Plan
        from longrun.core.plan.edits import scored_at
        from longrun.core.plan.refresh import rescore_plan
        from longrun.core.plan.versions import OutOfTime, store_rescored
        from longrun.core.preferences.remarks import profile_in_use
        from longrun.core.scorers.registry import SCORERS
        from longrun.runtime import RESCORE_LATENCY_BUDGET_S, open_context

        stored = Plan.model_validate_json(_Path(plan_path).read_text(encoding="utf-8"))
        asked = start_of(date or stored.request.date.isoformat(), start or "00:00")
        start_at = scored_at(
            stored, on=asked.date() if date else None, at=asked.time() if start else None
        )
        reporting([])(
            f"scoring {stored.route.length_m / 1000:.1f} km again for {start_at:%Y-%m-%d %H:%M}"
        )
        with open_context(
            route=stored.route,
            root=settings.root,
            snapshot=stored.manifest.snapshot,
            start_at=start_at,
            profile=profile_in_use() if saved_profile else todays_profile(stored),
            offline=settings.offline,
            cache_path=settings.cache_path,
            utc_offset=stored.request.utc_offset_hours,
            start_window=stored.request.start_window,
            drawn=stored.had_router,
            latency_budget_s=RESCORE_LATENCY_BUDGET_S,
            again=True,
        ) as ctx:
            out = rescore_plan(
                stored, ctx, start_at=start_at, only=set(SCORERS) if saved_profile else None
            )
        if write:
            try:
                store_rescored(out, _Path(plan_path))
            except OutOfTime as exc:
                return unavailable("refresh_plan", str(exc))
        return {
            "plan_id": out.plan.id,
            "was": stored.request.date.isoformat(),
            "now": start_at.date().isoformat(),
            "rescored": list(out.delta.rescored),
            "carried": list(out.delta.carried),
            "changed": out.delta.lines(),
            "residual_flags": len(out.plan.residual_flags),
            "verify": out.plan.verify.summary() if out.plan.verify else None,
            "warnings": list(out.plan.warnings),
            "written": plan_path if write else None,
        }

    @server.tool(
        name="plan_alternatives",
        description="Scope 8.4, 10.3: other ways past a stretch of a stored plan, scored.",
    )
    def plan_alternatives(
        plan_path: str, start_m: float, end_m: float, k: int = 3
    ) -> dict[str, Any]:
        """What the map draws dashed, with the same numbers. Changes nothing.

        Separate from `alternatives`, which takes a GPX and returns unscored lengths: a score
        delta needs the plan's date, hour, profile and vector.
        """
        from pathlib import Path as _Path

        from longrun.alternatives import alternatives_for
        from longrun.core.data.cache import CacheMiss
        from longrun.core.models.plan import Plan
        from longrun.core.routing.base import RoutingError

        stored = Plan.model_validate_json(_Path(plan_path).read_text(encoding="utf-8"))
        try:
            found = alternatives_for(
                stored,
                start_m,
                end_m,
                root=settings.root,
                k=k,
                cache_path=settings.cache_path,
                offline=settings.offline,
                router_url=settings.router_url,
            )
        except (CacheMiss, RoutingError, ValueError) as exc:
            return unavailable("plan_alternatives", f"{type(exc).__name__}: {exc}")
        return {"name": "plan_alternatives", "checked": True, **found.model_dump(mode="json")}

    @server.tool(
        name="pin_waypoint",
        description=(
            "Scope 7.8: add a via point to a stored plan.json. `written` is the file it is in, "
            "and `reason` how the line comes to go through it."
        ),
    )
    def pin_waypoint(
        plan_path: str, lat: float, lon: float, at_m: float | None = None
    ) -> dict[str, Any]:
        """Writes to the stored plan's request, as `lock_segment` does.

        The loop takes its waypoints from `PlanRequest`, so a via anywhere else is a via no
        round will route through.

        **Adding a via does not redraw the line**, and the result says so rather than
        implying otherwise. Drawing it is a routing call against the plan's own frozen
        policy, which is `longrun edit reroute`'s job and not a side effect of a pin. A
        runner's own line is taken by it by the next `repair` (ADR 0140).
        Until then the stored route does not visit the new point, and `gpx_verify` is
        what says so.
        """
        from longrun.core.models.geometry import LatLon
        from longrun.core.plan.edits import how_to_pass, insert_via

        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return unavailable("pin_waypoint", f"{lat}, {lon} is no place: latitude comes first")
        try:
            plan, path = _stored_plan(plan_path)
        except ValueError as exc:
            return unavailable("pin_waypoint", str(exc))
        via, index = insert_via(plan.request.via, LatLon(lat=lat, lon=lon), plan.route, at_m)
        _store(plan, path, via=via)
        return {
            "checked": True,
            "written": str(path),
            "via": [p.model_dump(mode="json") for p in via],
            "inserted_at": index,
            "routed": False,
            "reason": "the stored line still runs where it did; " + how_to_pass(plan.request, path),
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
        from longrun.core.models.geometry import LatLon
        from longrun.core.preferences.standing import add_note, load_notes
        from longrun.core.preferences.store import ProfileError
        from longrun.runtime import today_at

        try:
            added = None
            if note is not None:
                where: dict[str, Any] = {"way_id": way_id, "effect": effect, "severity": severity}
                where["area"] = [LatLon(lat=p[0], lon=p[1]) for p in area or []]
                where["radius_m"] = radius_m
                on = today_at(where["area"][0] if where["area"] else None)
                added = add_note(note, on=on, **where)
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
