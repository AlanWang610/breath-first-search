"""Scope 6.1 and 8.1 as tools: make a plan, or improve a line somebody already has.

Every other tool in this package answers one question about one route. These two are the
planner itself, and until M34 a chat client had every measurement and no way to ask for a
plan. They take what `longrun plan` and `longrun repair` take, under the same names, and are
read by the same `planning.build_request`.

They write the plan and hand back where, with the summary a caller needs to talk about it: a
100 km plan is megabytes of measurements, and `render_plan_sheet` reads the file.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from longrun.agent.loop import CHECKS_TOO
from longrun.core.models.context import PLAN_MINUTES_MAX, PLAN_MINUTES_MIN
from longrun.core.models.measurement import FlagKind
from longrun.core.plan.attempts import tries
from longrun.core.plan.versions import store_plan
from longrun.tools.base import ToolSettings, ends_of, router_for, unavailable

#: In the description, because that is all of a tool's own text that a client is shown.
_MINUTES = (
    f"`minutes` is how long the search for a better line may take, {PLAN_MINUTES_MIN:g} to "
    f"{PLAN_MINUTES_MAX:g}: 3 when left out, and a run of 80 km or more often needs 6. "
    f"`rounds` is the most stretches to reroute for their flags. {CHECKS_TOO}"
)


def register(server: Any, settings: ToolSettings) -> None:
    @server.tool(
        name="plan",
        description=(
            "Scope 8.1: draw a run between points, or a loop of a target distance, improve it, "
            "score it, and write plan.json. Places are 'lat,lon', a name, or 'stop:NAME'. "
            + _MINUTES
        ),
    )
    def plan(
        start: str,
        date: str,
        out_dir: str,
        end: str | None = None,
        via: list[str] | None = None,
        loop: bool = False,
        target_km: str | None = None,
        tolerance_pct: float | None = None,
        start_time: str | None = None,
        start_window: str | None = None,
        earliest_start: str | None = None,
        arrive_by: str | None = None,
        total_budget: str | None = None,
        avoid_names: list[str] | None = None,
        avoid_polygons: list[dict[str, Any]] | None = None,
        overrides: dict[str, Any] | None = None,
        utc_offset_hours: float | None = None,
        neutral: bool = False,
        rounds: int = 5,
        minutes: float | None = None,
    ) -> dict[str, Any]:
        """`overrides` are for this plan only. Nothing here changes the runner's profile."""
        fields = {
            "from": start,
            "to": end,
            "via": via,
            "loop": loop or None,
            "date": date,
            "target_km": target_km,
            "tolerance_pct": tolerance_pct,
            "start": start_time,
            "start_window": start_window,
            "earliest_start": earliest_start,
            "arrive_by": arrive_by,
            "total_budget": total_budget,
            "avoid_names": avoid_names,
            "avoid_polygons": avoid_polygons,
            "overrides": overrides,
            "utc_offset_hours": utc_offset_hours,
        }
        return _run(settings, fields, out_dir, rounds=rounds, neutral=neutral, minutes=minutes)

    @server.tool(
        name="repair",
        description=(
            "Scope 6.1 repair mode: improve a GPX where it is flagged, keep the rest of the "
            "line as given, score it, and write plan.json. score_only reroutes nothing. " + _MINUTES
        ),
    )
    def repair(
        gpx_path: str,
        out_dir: str,
        date: str | None = None,
        start_time: str | None = None,
        start_window: str | None = None,
        earliest_start: str | None = None,
        arrive_by: str | None = None,
        total_budget: str | None = None,
        target_km: str | None = None,
        locks: list[str] | None = None,
        avoid_names: list[str] | None = None,
        avoid_polygons: list[dict[str, Any]] | None = None,
        overrides: dict[str, Any] | None = None,
        forget: list[str] | None = None,
        utc_offset_hours: float | None = None,
        neutral: bool = False,
        score_only: bool = False,
        rounds: int = 5,
        minutes: float | None = None,
    ) -> dict[str, Any]:
        """`locks` are stretches never to reroute, each 'START-END' in metres.

        `gpx_path` may be a stored plan.json: its locks, via points and limits still hold, and
        `date` is then optional. That is how a `lock_segment` takes effect. A `pin_waypoint` off
        the line only fails check 11 here: `longrun edit reroute` draws a line through it where
        the plan has a start and an end, and `longrun edit choose` puts one into a runner's own.
        The line is taken off `avoid_names` and `avoid_polygons` where there is a way round.
        `forget` names fields of that plan which no longer hold, such as `overrides`.
        """
        fields = {
            "date": date,
            "start": start_time,
            "start_window": start_window,
            "earliest_start": earliest_start,
            "arrive_by": arrive_by,
            "total_budget": total_budget,
            "target_km": target_km,
            "locked": locks,
            "avoid_names": avoid_names,
            "avoid_polygons": avoid_polygons,
            "overrides": overrides,
            "utc_offset_hours": utc_offset_hours,
        }
        return _run(
            settings,
            fields,
            out_dir,
            rounds=0 if score_only else rounds,
            gpx=gpx_path,
            neutral=neutral,
            minutes=minutes,
            forget=forget or (),
        )

    @server.tool(
        name="metrics",
        description=(
            "Scope 7.1: a stored plan's acceptance metrics: the fraction of its length at LTS 3 "
            "or more, its LTS 4 segments, and its length over the shortest legal route. The last "
            "asks the router; detour=false leaves it out. Changes nothing."
        ),
    )
    def metrics(plan_path: str, detour: bool = True) -> dict[str, Any]:
        from longrun.agent.edits import load_plan
        from longrun.core.plan.metrics import acceptance_metrics, metrics_with_router
        from longrun.core.routing.base import RoutingError

        try:
            plan = load_plan(Path(plan_path))
        except (OSError, ValueError) as exc:
            return unavailable("metrics", f"could not read {plan_path}: {exc}")
        why = "the shortest legal route was not asked for"
        if detour and settings.offline:
            why = "offline, so the shortest legal route was not asked for"
        elif detour:
            try:
                router = router_for(settings, ends_of(plan.route))
            except (RoutingError, ValueError) as exc:
                why = f"shortest legal route: {exc}"
            else:
                measured = metrics_with_router(plan.route, plan.results, router)
                return {"name": "metrics", "checked": True, **measured.as_dict()}
        measured = acceptance_metrics(plan.route, plan.results, reasons=[why])
        return {"name": "metrics", "checked": True, **measured.as_dict()}


def _run(
    settings: ToolSettings,
    fields: dict[str, Any],
    out_dir: str,
    *,
    rounds: int,
    gpx: str | None = None,
    neutral: bool = False,
    minutes: float | None = None,
    forget: Sequence[str] = (),
) -> dict[str, Any]:
    from longrun.core.data.cache import CacheMiss
    from longrun.core.models.context import BudgetExceeded
    from longrun.core.preferences.remarks import profile_in_use
    from longrun.core.routing.avoid import area_from_polygon
    from longrun.core.routing.base import RoutingError
    from longrun.planning import (
        BadRequest,
        Places,
        Where,
        already_there,
        budget_for,
        build_request,
        read_line,
        run_plan,
    )
    from longrun.runtime import runners_cache

    areas = []
    for index, polygon in enumerate(fields.get("avoid_polygons") or []):
        area, refusal = area_from_polygon(polygon, area_id=f"avoid-{index}")
        if area is None:
            return {"checked": False, "reason": refusal}
        areas.append(area)
    fields = {**fields, "avoid_polygons": areas}
    where = Where(
        root=settings.root,
        offline=settings.offline,
        router_url=settings.router_url,
        snapshot=settings.snapshot,
    )
    said: list[str] = []
    try:
        budget = budget_for(minutes)
        profile = profile_in_use()
        route, stored, loose = read_line(Path(gpx), budget) if gpx is not None else (None, None, [])
        with runners_cache(
            settings.cache_path, offline=settings.offline, root=settings.root
        ) as cache:
            asked = build_request(
                fields,
                place=Places(where, cache, budget, said.append),
                route=route,
                stored=stored,
                forget=forget,
                curves=profile.pacing.value,
            )
            ran = run_plan(
                asked,
                where,
                cache=cache,
                budget=budget,
                profile=profile,
                route=route,
                over=already_there(Path(out_dir) / "plan.json", route),
                loose=loose,
                rounds=rounds,
                neutral=neutral,
                report=said.append,
            )
    except (BadRequest, RoutingError, BudgetExceeded, CacheMiss, OSError) as exc:
        return {"checked": False, "reason": str(exc), "log": said}

    made, pad = ran.outcome.plan, ran.outcome.scratchpad
    assert made is not None
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    plan_path, pad_path = directory / "plan.json", directory / "scratchpad.json"
    store_plan(made, plan_path)
    pad.save(pad_path)
    return {
        "checked": True,
        "plan_id": made.id,
        "plan_path": str(plan_path),
        "scratchpad_path": str(pad_path),
        "length_m": round(made.route.length_m, 1),
        "start": made.etas[0].isoformat(timespec="minutes") if made.etas else None,
        "finish": made.etas[-1].isoformat(timespec="minutes") if made.etas else None,
        "start_reason": made.start_choice.reason if made.start_choice else None,
        "rounds": pad.round,
        "tries": len(made.attempts),
        "tried": tries(made.attempts),
        "flags": [
            {
                "scorer": flag.scorer,
                "segment_id": flag.segment_id,
                "hard": flag.kind is FlagKind.HARD,
                "reason": flag.detail or flag.reason_code,
            }
            for flag in made.residual_flags[:20]
        ],
        "flags_total": len(made.residual_flags),
        "verify": made.verify.summary() if made.verify else None,
        # What no flag says, the stretches nobody could settle first.
        "warnings": list(made.warnings),
        "notes": list(made.manifest.degradation),
        "log": said,
    }


__all__ = ["register"]
