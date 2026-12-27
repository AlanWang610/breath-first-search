"""The scratchpad: the loop's working state, persisted (scope 4.4, 8.1).

Scope 4.2 rejects a graph-workflow framework on the grounds that the control flow is
known in advance and human-in-the-loop pauses can be handled by persisting state. The loop
writes here between tool calls. It no longer pauses - the runner decided the planner never
asks (ADR 0067) - so nothing resumes from a scratchpad mid-plan; what persists it is the
stored plan.

The scratchpad plus the manifest is the stored plan, which is what `refresh_plan` and
`route_diff` operate on later.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import LatLon, Route, Segment
from longrun.core.models.measurement import ScorerResult
from longrun.core.models.plan import Attempt, Manifest, TradeOff
from longrun.core.models.profile import PreferenceProfile
from longrun.core.models.request import LockedRange, LockSource, PlanRequest
from longrun.core.models.routing import RoutingPolicy
from longrun.core.plan.whole import write_whole

JobStatus = Literal["running", "complete", "failed"]


class Scratchpad(BaseModel):
    """The loop's working state, and with the manifest, the stored plan."""

    plan_id: str
    request: PlanRequest
    #: Optional, because a job can fail before it has a route: no router, or none between
    #: the endpoints. A scratchpad with no route is the record of that failure.
    route: Route | None = None
    #: Distinct from `plan_id`: a job is a run, and a run can be retried or abandoned
    #: while the plan it is building keeps its identity.
    job_id: str | None = None
    profile: PreferenceProfile = PreferenceProfile()
    #: The costing model and avoid-areas every routing call in this plan carries, resolved
    #: once when the plan began. Persisted rather than recomputed, because an edit redraws
    #: the line in a different process and a policy recomputed there could silently differ
    #: from the one the rest of the route was drawn with.
    policy: RoutingPolicy = RoutingPolicy()
    segments: list[Segment] = Field(default_factory=list)
    results: list[ScorerResult] = Field(default_factory=list)
    etas: list[datetime] = Field(default_factory=list)
    locked: list[LockedRange] = Field(default_factory=list)
    trade_offs: list[TradeOff] = Field(default_factory=list)
    #: What each round tried, measured along `route` as it now stands.
    attempts: list[Attempt] = Field(default_factory=list)
    coverage: CoverageManifest = Field(default_factory=CoverageManifest)
    manifest: Manifest = Field(default_factory=Manifest)
    round: int = 0
    status: JobStatus = "running"

    @field_validator("status", mode="before")
    @classmethod
    def _no_longer_waiting(cls, value: Any) -> Any:
        """A job parked before ADR 0067 is one nothing will ever resume, so it failed.

        Not `complete`: a parked job never wrote its plan, and a complete job whose plan id
        resolves to nothing is the 404 `api._finish` exists to prevent. Its old `question`
        field is dropped on load like any other unknown key.
        """
        return "failed" if value == "needs_input" else value

    def lock(
        self,
        start_m: float,
        end_m: float,
        reason: str | None = None,
        *,
        source: LockSource = "user",
    ) -> None:
        """Exclude a range from rerouting (scope 6.4).

        Called explicitly by the runner's edits, and by the loop on a stretch it rerouted:
        a choice already made should not be silently reopened on the next iteration.

        `source` defaults to the runner for the reason `LockedRange.source` gives, so the
        one site that is the loop's own has to say so.

        The rule itself lives in `core.plan.edits.lock_range`, because a lock has two homes
        - this list and `PlanRequest.locked` - and `agent.loop._with_locks` exists because
        they drift. A second implementation would drift the same way somewhere nobody is
        watching.
        """
        from longrun.core.plan.edits import lock_range

        self.locked = lock_range(self.locked, start_m, end_m, reason, source=source)

    def unlock(
        self, start_m: float, end_m: float, *, source: LockSource | None = None
    ) -> list[LockedRange]:
        """Release a stretch of the line, and say what was holding it (scope 10.3).

        See `core.plan.edits.unlock_range` for the rules: a partial overlap is trimmed
        rather than dropped, a trimmed lock keeps its author, and `source` is what lets
        "unlock what I locked" leave the loop's own reroute locks standing.
        """
        from longrun.core.plan.edits import unlock_range

        self.locked, freed = unlock_range(self.locked, start_m, end_m, source=source)
        return freed

    def add_via(self, point: LatLon, *, at_m: float | None = None) -> int:
        """Add a via point to the request of a plan that is being made.

        On the request and nowhere else: `agent.loop` builds its router input as
        `[request.start, *request.via, request.end]`, so a via that is not on
        `PlanRequest.via` is a via the next round will not route through. A stored plan's is
        `insert_via` on the plan: `pin_waypoint` does not write here (ADR 0149).

        The route is deliberately **not** cleared. A line that no longer passes through
        every via is exactly what `gpx_verify` is for, and blanking it here would destroy
        the geometry an edit is meant to refine before anything has been drawn to replace
        it.

        Returns the index it went in at; the ordering rule is `edits.insert_via`'s.
        """
        from longrun.core.plan.edits import insert_via

        via, index = insert_via(self.request.via, point, self.route, at_m)
        self.request = self.request.model_copy(update={"via": via})
        return index

    def locked_ids(self) -> frozenset[str]:
        from longrun.core.geo.segments import locked_segment_ids

        return locked_segment_ids(self.segments, self.locked)

    def result(self, scorer: str) -> ScorerResult | None:
        return next((r for r in self.results if r.name == scorer), None)

    def put_result(self, result: ScorerResult) -> None:
        """Replace a scorer's previous output, so a rerun does not double-count flags."""
        self.results = [r for r in self.results if r.name != result.name]
        self.results.append(result)

    def save(self, path: Path | str) -> Path:
        target = Path(path)
        write_whole(target, self.model_dump_json(indent=2))
        return target

    @classmethod
    def load(cls, path: Path | str) -> Scratchpad:
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8"))

    @classmethod
    def loads(cls, blob: str) -> Scratchpad:
        return cls.model_validate(json.loads(blob))


def plan_beside(path: Path) -> tuple[Path | None, str] | None:
    """For a scratchpad: the `plan.json` it is the record of, and what to say of being given it.

    `None` for any other file. `plan` and `repair` leave both files in one folder, and nothing
    reads a scratchpad there again, so what is done to one is lost (ADR 0149). The two may be of
    different plans: a repair that only scores leaves the scratchpad of the plan before it.
    """
    of = _json(path)
    if "job_id" not in of or "plan_id" not in of:
        return None
    said = f"{path} is the working record of a plan and not the plan"
    beside = path.with_name("plan.json")
    if "id" not in (plan := _json(beside)):
        why = "no plan.json is beside it"
        if beside.exists():
            why = "the plan.json beside it cannot be read"
        return None, f"{said}, and {why}. Give the plan.json that was written"
    if plan["id"] != of["plan_id"]:
        return None, f"{said}, and {beside} is another plan. Give that one if it is the one meant"
    return beside, f"{said}. Give the plan beside it: {beside}"


def _json(path: Path) -> dict[str, Any]:
    """The object in the file at `path`, empty where there is none to read."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}
