"""Scope 7.9: reading, writing and checking a route.

`gpx_verify` is the one that matters: scope 8.1 step 9 sends its failures back to step 6,
and its three-state result - passed, failed, **skipped** - is the thing a caller must not
flatten. A check that could not run is not a check that succeeded.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from longrun.core.plan.whole import unwritable
from longrun.tools.base import ToolSettings, read_route, start_of, unavailable

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.verification import CheckResult


def register(server: Any, settings: ToolSettings) -> None:
    @server.tool(name="gpx_read", description="Scope 7.9: parse a GPX 1.1 file.")
    def gpx_read_tool(gpx_path: str) -> dict[str, Any]:
        from longrun.core.geo.gpx import GpxError, gpx_places

        try:
            route = read_route(gpx_path)
            places = gpx_places(gpx_path)
        except GpxError as exc:
            return unavailable("gpx_read", str(exc))
        return {
            "route_id": route.id,
            "points": len(route.points),
            "length_m": route.length_m,
            "waypoints": places,
        }

    @server.tool(
        name="gpx_write",
        description=(
            "Scope 7.9: write a route out as GPX 1.1 with waypoints. `route` is a GPX path; each "
            "waypoint is {lat, lon, label, kind, detail?}, kind one of water, toilet, food, "
            "bailout, hazard, gate, marker, crew, medical, crossing. For a stored plan's own "
            "waypoints, use export."
        ),
    )
    def gpx_write_tool(
        gpx_path: str, destination: str, waypoints: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        from typing import get_args

        from longrun.core.geo.gpx import gpx_write
        from longrun.core.models.geometry import LatLon
        from longrun.core.models.waypoint import WaypointKind

        if why := unwritable(Path(destination)):
            return unavailable("gpx_write", why)
        kinds = get_args(WaypointKind)
        placed = []
        for each in waypoints or []:
            if each.get("kind") not in kinds:
                return unavailable(
                    "gpx_write", f"kind {each.get('kind')!r} is not one of {', '.join(kinds)}"
                )
            try:
                at = LatLon(lat=each["lat"], lon=each["lon"])
            except (KeyError, ValueError) as exc:
                return unavailable("gpx_write", f"a waypoint has no usable lat and lon: {exc}")
            placed.append((at, str(each.get("label") or each["kind"]), each["kind"], _text(each)))
        written = gpx_write(read_route(gpx_path), destination, placed)
        return {"wrote": str(written), "waypoints": len(placed)}

    @server.tool(name="gpx_verify", description="Scope 7.9: the ten checks.")
    def gpx_verify_tool(gpx_path: str, date: str, start: str | None = None) -> dict[str, Any]:
        from longrun.core.geo.gpx import GpxError
        from longrun.core.models.verification import CheckResult
        from longrun.core.plan.buildings import through_buildings
        from longrun.core.plan.pipeline import score_once
        from longrun.core.plan.unverified import sentences, unverified
        from longrun.core.verify.checks import CHECK_NAMES, check_1_gpx_file
        from longrun.tools.base import scoring_context

        try:
            valid = check_1_gpx_file(Path(gpx_path))
        except OSError as exc:
            return unavailable("gpx_verify", str(exc))
        try:
            route = read_route(gpx_path)
        except GpxError as exc:
            # A failed check and not an error: "this file is broken" is the answer asked for.
            if valid.passed:
                valid = valid.model_copy(update={"status": "failed", "offenders": [str(exc)]})
            unread = "the file could not be read as a route"
            return _report(
                [
                    valid,
                    *(
                        CheckResult(number=n, name=name, status="skipped", detail=unread)
                        for n, name in enumerate(CHECK_NAMES[1:], start=2)
                    ),
                ]
            )
        start_at = start_of(date, start)
        request = _request(start_at)
        with scoring_context(settings, route, start_at) as ctx:
            scored = score_once(route, request, ctx, start_at=start_at)
            between = through_buildings(scored.route, ctx.layers)
        report = scored.verify
        if report is None:  # pragma: no cover - a pass always verifies
            return unavailable("gpx_verify", "the pass produced no verification report")
        # Check 1 is about the file that was handed over, and not about what it was read into.
        return _report([valid, *report.results[1:]]) | {
            # What no check covers either: a road past the runner's floor that the line may be on.
            # Nor do they look at the line between its points.
            "unverified": [*between, *sentences(unverified(scored.results, scored.segments))],
            "notes": list(ctx.budget.degradation),
        }

    @server.tool(
        name="imagery_tile",
        description=(
            "Scope 7.9: the aerial tile containing a point, for a spot-check of a flagged "
            "segment. US coverage, zoom 16 at most (about 1.9 m a pixel)."
        ),
    )
    def imagery_tile(lat: float, lon: float, zoom: int = 16) -> dict[str, Any]:
        """An aerial tile, base64-encoded, from the configured provider (ADR 0023).

        Scope 7.9 caps this at "~10 calls per plan", which is `Budget.imagery_tiles_max`.
        A tool call opens its own budget, like every tool here, so the cap binds inside a
        plan - where scope 8.1 step 8 would spend it - rather than across separate calls.
        """
        import base64

        from longrun.core.data.tiles import TileConfigError, fetch_tile, provider_from_env
        from longrun.core.models.context import Budget
        from longrun.runtime import runners_cache

        try:
            provider = provider_from_env()
        except TileConfigError as exc:
            return unavailable("imagery_tile", str(exc), blocked_on="decision")
        if provider is None:
            return unavailable(
                "imagery_tile",
                "tiles are switched off (LONGRUN_TILE_PROVIDER=none)",
                blocked_on="decision",
            )
        if provider.kind != "imagery":
            # Refused rather than served: a spot-check asks what is on the ground, and a
            # topographic map answers a different question while looking like an answer.
            return unavailable(
                "imagery_tile",
                f"the configured provider {provider.id!r} draws a map, not aerial imagery",
                blocked_on="decision",
            )

        with runners_cache(
            settings.cache_path, offline=settings.offline, root=settings.root
        ) as cache:
            try:
                tile = fetch_tile(provider, lat, lon, zoom, cache=cache, budget=Budget())
            except Exception as exc:  # noqa: BLE001 - a tile that will not come is a reason
                return unavailable("imagery_tile", f"{type(exc).__name__}: {exc}")

        answer: dict[str, Any] = {
            "name": "imagery_tile",
            "provider": tile.provider,
            "z": tile.z,
            "x": tile.x,
            "y": tile.y,
            "requested_zoom": tile.requested_zoom,
            "url": tile.url,
            "attribution": tile.attribution,
        }
        if tile.requested_zoom != tile.z:
            answer["note"] = (
                f"zoom {tile.requested_zoom} clamped to {tile.z}, the most {tile.provider} serves"
            )
        if not tile.found:
            # The tool exists and found nothing *here*, so no `blocked_on`: that is a fact
            # about this point, not a gap in the build.
            return {**answer, "checked": False, "reason": tile.reason}
        return {
            **answer,
            "checked": True,
            "media_type": tile.media_type,
            "data_base64": base64.b64encode(tile.data or b"").decode("ascii"),
        }

    @server.tool(
        name="render",
        description=(
            "Scope 7.9: a static map image (PNG) of a plan.json or a GPX, for a person to look "
            "at. `segment` or `start_m`/`end_m` frames one stretch. Layers: basemap or imagery "
            "(half a metre a pixel, slow), alternatives, flags, places."
        ),
    )
    def render(
        path: str,
        layers: list[str] | None = None,
        segment: str | None = None,
        start_m: float | None = None,
        end_m: float | None = None,
        destination: str | None = None,
    ) -> dict[str, Any]:
        """What `longrun render` draws. Written to `destination`, or returned in base64."""
        import base64

        from longrun.core.export.render import DEFAULT_LAYERS, TILES_PER_IMAGE, render_route
        from longrun.core.models.context import Budget
        from longrun.core.models.plan import Plan
        from longrun.runtime import runners_cache

        if destination is not None and (why := unwritable(Path(destination))):
            return unavailable("render", why)
        plan = None
        if path.lower().endswith(".json"):
            plan = Plan.model_validate_json(Path(path).read_text(encoding="utf-8"))
        route = plan.route if plan is not None else read_route(path)
        span = None
        if segment is not None:
            found = next((s for s in (plan.segments if plan else []) if s.id == segment), None)
            if found is None:
                return unavailable("render", f"no segment {segment!r}; a GPX has none at all")
            span = (found.cum_start_m, found.cum_start_m + found.length_m)
        elif start_m is not None or end_m is not None:
            span = (start_m or 0.0, route.length_m if end_m is None else end_m)

        with runners_cache(
            settings.cache_path, offline=settings.offline, root=settings.root
        ) as cache:
            try:
                drawn = render_route(
                    route,
                    cache=cache,
                    budget=Budget(imagery_tiles_max=TILES_PER_IMAGE),
                    layers=layers or DEFAULT_LAYERS,
                    plan=plan,
                    span=span,
                    label=segment,
                )
            except ValueError as exc:
                return unavailable("render", str(exc))
        answer: dict[str, Any] = {
            "checked": True,
            "media_type": "image/png",
            "width": drawn.width,
            "height": drawn.height,
            "attribution": drawn.credit,
            "notes": list(drawn.notes),
        }
        if destination is None:
            return {**answer, "data_base64": base64.b64encode(drawn.png).decode("ascii")}
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(drawn.png)
        return {**answer, "wrote": str(target)}


def _report(checks: list[CheckResult]) -> dict[str, Any]:
    from longrun.core.models.verification import VerifyReport

    report = VerifyReport(results=checks)
    return {
        "summary": report.summary(),
        "passed": report.passed,
        # Every check, in all three states. A caller that sees only failures cannot
        # tell a check that ran clean from one that never ran - scope 12's subject.
        "checks": [
            {
                "number": c.number,
                "name": c.name,
                "status": c.status,
                "offenders": c.offenders,
                "at_km": [round(at / 1000.0, 2) for at in c.at_m],
                "detail": c.detail,
            }
            for c in checks
        ],
    }


def _text(waypoint: dict[str, Any]) -> str | None:
    detail = waypoint.get("detail")
    return None if detail is None else str(detail)


def _request(start_at: Any) -> Any:
    from longrun.core.models.request import PlanRequest

    return PlanRequest(mode="repair", date=start_at.date(), start_time=start_at.time())


__all__ = ["register"]
