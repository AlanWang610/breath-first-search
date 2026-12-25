"""The map's own endpoints: other ways past a stretch, and another hour (scope 10.3).

Kept out of `app.py` because they are one surface - what the map and the start-time slider
send - and held to the same three rules it states: an **id and never a path** (ADR 0036), a
job for every write, and no capability the shell does not have. `alternatives` is
`longrun edit alternatives`; `start` is `longrun refresh --start` on the plan's own date.
"""

from __future__ import annotations

from datetime import time as time_type
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import Field, model_validator

# At module level because FastAPI resolves a handler's return annotation from its module's
# globals. Not a cycle: `app.py` imports this module inside `create_app`.
from longrun.api.app import JobView, _plan_path
from longrun.api.body import Body

if TYPE_CHECKING:  # pragma: no cover
    from fastapi import FastAPI

    from longrun.jobs.runner import JobRunner

#: Where the last alternatives found for each plan are kept, beside `jobs/`. Not on the plan:
#: they are options nobody took, and a plan that carried them would change its bytes - and so
#: lose its verdicts (ADR 0048) - because somebody looked.
ALTERNATIVES_DIR = "alternatives"


class AlternativesQuery(Body):
    """A stretch of the stored line, in metres, as every other gesture sends one."""

    start_m: float = Field(ge=0, description="Where the stretch begins, metres from the start.")
    end_m: float = Field(gt=0, description="Where it ends.")
    k: int = Field(default=3, ge=1, le=5, description="How many lines to ask the router for.")

    @model_validator(mode="after")
    def _check_order(self) -> AlternativesQuery:
        if self.end_m <= self.start_m:
            raise ValueError("a range must have positive length")
        return self


class StartEdit(Body):
    """The hour the slider was left at. The date is the plan's own and is not on offer."""

    at: time_type = Field(description="The new start time, HH:MM.")


def register(app: FastAPI, jobs: JobRunner, plans: Path) -> None:
    """Add these routes to `app`. Called by `create_app`, before the page is mounted at `/`."""
    from fastapi import HTTPException

    def _stored_at(plan_id: str) -> Path:
        path = _plan_path(plans, plan_id)
        if path is None:
            raise HTTPException(status_code=404, detail=f"no stored plan {plan_id!r}")
        return path

    def _started(plan_id: str, work: Any, changes: Path | None = None) -> JobView:
        job_id = jobs.submit(work, changes=None if changes is None else str(changes))
        return JobView(job_id=job_id, status=jobs.status(job_id), plan_id=plan_id)

    @app.post("/api/plans/{plan_id}/alternatives", status_code=202)
    async def find_alternatives(plan_id: str, query: AlternativesQuery) -> JobView:
        """Ask the router for other ways past a stretch, and score each. Changes no plan."""
        path = _stored_at(plan_id)
        return _started(
            plan_id,
            lambda report: _find_alternatives(
                path, plan_id, _kept_at(plans, plan_id), query, report
            ),
        )

    @app.get("/api/plans/{plan_id}/alternatives")
    async def read_alternatives(plan_id: str) -> dict[str, Any]:
        """The last ones found, while the plan is still the one they were scored against.

        An edit moves the line, and an alternative to a line that is gone would be drawn from
        nowhere to nowhere; another hour or profile is another set of deltas. `found: null`
        then, with the reason.
        """
        import anyio

        path = _stored_at(plan_id)
        return await anyio.to_thread.run_sync(_current_alternatives, path, _kept_at(plans, plan_id))

    @app.post("/api/plans/{plan_id}/start", status_code=202)
    async def move_start(plan_id: str, edit: StartEdit) -> JobView:
        """Leave at another hour: re-score what reads the clock and carry the rest."""
        path = _stored_at(plan_id)
        return _started(plan_id, lambda report: _move_start(path, plan_id, edit.at, report), path)


def _kept_at(plans: Path, plan_id: str) -> Path:
    return plans / ALTERNATIVES_DIR / f"{plan_id}.json"


def _find_alternatives(
    path: Path, plan_id: str, kept: Path, query: AlternativesQuery, report: Any
) -> Any:
    from longrun.alternatives import alternatives_for
    from longrun.core.models.plan import Plan
    from longrun.core.plan.scratchpad import Scratchpad
    from longrun.tools.base import ToolSettings

    stored = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    settings = ToolSettings.from_env()
    found = alternatives_for(
        stored,
        query.start_m,
        query.end_m,
        root=settings.root,
        k=query.k,
        cache_path=settings.cache_path,
        offline=settings.offline,
        router_url=settings.router_url,
        report=report,
    )
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text(found.model_dump_json(indent=2), encoding="utf-8")
    for note in found.notes:
        report(note)
    report(f"{len(found.options)} other way(s) past {query.start_m:.0f}-{query.end_m:.0f} m")
    return Scratchpad(
        plan_id=plan_id, request=stored.request, route=stored.route, status="complete"
    )


def _current_alternatives(path: Path, kept: Path) -> dict[str, Any]:
    from longrun.core.models.plan import Plan
    from longrun.core.plan.alternatives import StretchAlternatives, stale

    if not kept.is_file():
        return {"found": None, "reason": None}
    found = StretchAlternatives.model_validate_json(kept.read_text(encoding="utf-8"))
    stored = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    if (reason := stale(found, stored)) is not None:
        return {"found": None, "reason": reason}
    return {"found": found.model_dump(mode="json"), "reason": None}


def _move_start(path: Path, plan_id: str, at: time_type, report: Any) -> Any:
    from longrun.core.models.plan import Plan
    from longrun.core.plan.edits import scored_at
    from longrun.core.plan.refresh import affected_scorers, rescore_plan
    from longrun.core.plan.scratchpad import Scratchpad
    from longrun.core.plan.versions import store_rescored
    from longrun.runtime import RESCORE_LATENCY_BUDGET_S, open_context
    from longrun.tools.base import ToolSettings

    stored = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    settings = ToolSettings.from_env()
    start_at = scored_at(stored, at=at)
    affected = affected_scorers(stored, start_at=start_at)
    if affected:
        report(f"starting at {at:%H:%M}: re-scoring the {len(affected)} that read the clock")
        with open_context(
            route=stored.route,
            root=settings.root,
            snapshot=stored.manifest.snapshot,
            start_at=start_at,
            profile=stored.profile,
            offline=settings.offline,
            cache_path=settings.cache_path,
            utc_offset=stored.request.utc_offset_hours,
            start_window=stored.request.start_window,
            drawn=stored.manifest.drawn_with is not None,
            latency_budget_s=RESCORE_LATENCY_BUDGET_S,
        ) as ctx:
            moved = rescore_plan(stored, ctx, start_at=start_at, only=affected)
        store_rescored(moved, path)
        for line in moved.delta.lines():
            report(line)
        stored = moved.plan
    else:
        report(f"this plan already starts at {at:%H:%M}")
    return Scratchpad(
        plan_id=plan_id, request=stored.request, route=stored.route, status="complete"
    )


__all__ = ["ALTERNATIVES_DIR", "AlternativesQuery", "StartEdit", "register"]
