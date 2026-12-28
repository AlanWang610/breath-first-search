"""Scope 6.1 and 8.1 as tools: make a plan, or improve a line somebody already has.

Every other tool in this package answers one question about one route. These two are the
planner itself, and until M34 a chat client had every measurement and no way to ask for a
plan. They take what `longrun plan` and `longrun repair` take of the run itself, and it is read by
the same `planning.build_request`. The names differ where a tool's would be two things: `start` is
the origin here, and the hour is `start_time`. Not here: a request file and `--say`, which a client
writes out itself, and what belongs to the machine (`--router`, `--profile`, `--cache` and such),
which is settled when the server starts.

They write the plan and hand back where, with the summary a caller needs to talk about it: a
100 km plan is megabytes of measurements, and `render_plan_sheet` reads the file. What `log` holds
at the end was sent as progress while it happened, to a client that asked for it (scope 4.4).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from longrun.agent.loop import CHECKS_BUT_WITH_0, CHECKS_TOO
from longrun.core.models.context import PLAN_MINUTES_MAX, PLAN_MINUTES_MIN
from longrun.core.models.measurement import FlagKind
from longrun.core.models.plan import Plan
from longrun.core.plan.attempts import tries
from longrun.core.plan.versions import store_plan
from longrun.core.plan.whole import unwritable
from longrun.tools.base import (
    ToolSettings,
    ends_of,
    reporting,
    router_for,
    unavailable,
    what_helps,
)

#: In the description, because that is all of a tool's own text that a client is shown.
_MINUTES = (
    f"`minutes` is how long the search for a better line may take, {PLAN_MINUTES_MIN:g} to "
    f"{PLAN_MINUTES_MAX:g}: 3 when left out, and a run of 80 km or more often needs 6. "
    "`rounds` is the most stretches to reroute for their flags. "
)


def register(server: Any, settings: ToolSettings) -> None:
    @server.tool(
        name="plan",
        description=(
            "Scope 8.1: draw a run between points, or a loop of a target distance, improve it, "
            "score it, and write plan.json. Places are 'lat,lon', a name, or 'stop:NAME'. "
            "avoid_high_stress keeps it off busier roads. alternatives=N scores N of the router's "
            "other lines between the same two ends as well, each a plan.json of its own. "
            + _MINUTES
            + CHECKS_TOO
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
        avoid_high_stress: bool = False,
        alternatives: int = 0,
        rounds: int = 5,
        minutes: float | None = None,
    ) -> dict[str, Any]:
        """`overrides` are for this plan only. Nothing here changes the runner's profile.

        `neutral` and `avoid_high_stress` each replace the runner's own vector, so not both.
        """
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
        return _run(
            settings,
            fields,
            out_dir,
            rounds=rounds,
            neutral=neutral,
            avoid_high_stress=avoid_high_stress,
            alternatives=alternatives,
            minutes=minutes,
        )

    @server.tool(
        name="repair",
        description=(
            "Scope 6.1 repair mode: improve a GPX where it is flagged, keep the rest of the "
            "line as given, score it, and write plan.json. `via` are points the line is taken by, "
            "each 'lat,lon' or a name. score_only reroutes nothing. " + _MINUTES + CHECKS_BUT_WITH_0
        ),
    )
    def repair(
        gpx_path: str,
        out_dir: str,
        via: list[str] | None = None,
        date: str | None = None,
        start_time: str | None = None,
        start_window: str | None = None,
        earliest_start: str | None = None,
        arrive_by: str | None = None,
        total_budget: str | None = None,
        target_km: str | None = None,
        tolerance_pct: float | None = None,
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
        `date` is then optional. That is how a `lock_segment` takes effect, and a `pin_waypoint`:
        the stretch nearest a point the line misses is replaced by one that goes by it, and where
        none may be check 11 fails and says why. The line is taken off `avoid_names` and
        `avoid_polygons` where there is a way round. `tolerance_pct` is how far off `target_km`
        is still on it and, with no target, how much longer the line may get for a danger: 10
        when left out. `forget` names fields of that plan which no longer hold, such as
        `overrides`.
        """
        fields = {
            "via": via,
            "date": date,
            "start": start_time,
            "start_window": start_window,
            "earliest_start": earliest_start,
            "arrive_by": arrive_by,
            "total_budget": total_budget,
            "target_km": target_km,
            "tolerance_pct": tolerance_pct,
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
                found = metrics_with_router(plan.route, plan.results, router).as_dict()
                if found["detour_ratio"] is None:
                    found["reasons"] += what_helps(settings, ends_of(plan.route))
                return {"name": "metrics", "checked": True, **found}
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
    avoid_high_stress: bool = False,
    alternatives: int = 0,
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
        budget_for,
        build_request,
        one_vector,
        run_plan,
        run_repair,
    )
    from longrun.runtime import runners_cache

    if why := unwritable(Path(out_dir), folder=True):
        return {"checked": False, "reason": why}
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
    report = reporting(said)
    try:
        one_vector(neutral, avoid_high_stress)
        budget = budget_for(minutes)
        profile = profile_in_use()
        if gpx is not None:
            ran = run_repair(
                Path(gpx),
                fields,
                where,
                cache_path=settings.cache_path,
                budget=budget,
                profile=profile,
                out=Path(out_dir) / "plan.json",
                forget=forget,
                rounds=rounds,
                neutral=neutral,
                report=report,
            )
        else:
            with runners_cache(
                settings.cache_path, offline=settings.offline, root=settings.root
            ) as cache:
                asked = build_request(
                    fields,
                    place=Places(where, cache, budget, report),
                    curves=profile.pacing.value,
                )
                ran = run_plan(
                    asked,
                    where,
                    cache=cache,
                    budget=budget,
                    profile=profile,
                    rounds=rounds,
                    neutral=neutral,
                    avoid_high_stress=avoid_high_stress,
                    alternatives=alternatives,
                    report=report,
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
    others = []
    for index, each in enumerate(ran.alternatives):
        assert each.plan is not None
        store_plan(each.plan, directory / f"alt-{index}" / "plan.json")
        others.append(_beside(each.plan, directory / f"alt-{index}" / "plan.json"))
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
        **({"alternatives": others} if alternatives > 0 else {}),
    }


def _beside(plan: Plan, path: Path) -> dict[str, Any]:
    """One of the router's other lines, scored and not compared: `route_diff` does that."""
    hard = sum(flag.kind is FlagKind.HARD for flag in plan.residual_flags)
    return {
        "plan_path": str(path),
        "length_m": round(plan.route.length_m, 1),
        "finish": plan.etas[-1].isoformat(timespec="minutes") if plan.etas else None,
        "hard_flags": hard,
        "soft_flags": len(plan.residual_flags) - hard,
        "verify": plan.verify.summary() if plan.verify else None,
        "warnings": list(plan.warnings),
    }


__all__ = ["register"]
