"""What a chat client needs to hold the conversation scope 10.2 describes.

Scope 10.2 has a runner answer in ordinary words - "use B for segment 14", "avoid Foothill
Expressway", "I don't mind sun when it's cool" - and those become locks, constraints and
confirmed profile entries. A chat client brings its own model, so it needs two things the
other groups do not give it: a plan's facts by segment id, and the edits themselves as calls
on a **stored plan**. `lock_segment` and `pin_waypoint` work on a scratchpad, which is what
the loop resumes; a finished plan is not one.

`read_reply` is the same reader the web pane uses, for a client that would rather hand the
sentence over. `edit_plan` does one thing it proposed, or one thing the client worked out.

**A preference is written only when the runner has said yes.** `state_profile_entry` without
`confirmed` returns what would change. That flag is the client's word for the runner's, which
is as much as a tool can hold; it is off by default so that forgetting it saves nothing.

No tool here records a verdict or an answer to a pair, and none may (ADR 0022).
"""

from __future__ import annotations

from datetime import date as date_type
from pathlib import Path
from typing import Any

from longrun.tools.base import ToolSettings, unavailable


def register(server: Any, settings: ToolSettings) -> None:
    @server.tool(
        name="explain_plan",
        description=(
            "Scope 10.2: what a stored plan recorded, by segment id. A segment number, a topic "
            "such as 'water' or 'traffic', or neither for the summary and the close calls."
        ),
    )
    def explain_plan(
        plan_path: str, segment: int | None = None, topic: str | None = None
    ) -> dict[str, Any]:
        from longrun.agent.edits import load_plan
        from longrun.core.plan import explain

        plan = load_plan(Path(plan_path))
        if segment is not None:
            found = explain.find_segment(plan, str(segment))
            if found is None:
                return unavailable("explain_plan", f"this plan has no segment {segment}")
            lines = explain.explain_segment(plan, found)
        elif topic is not None:
            scorer = explain.topic_of(topic)
            if scorer is None:
                return unavailable("explain_plan", f"no part of a plan is about {topic!r}")
            lines = explain.explain_topic(plan, scorer)
        else:
            lines = [*explain.explain_plan(plan), *explain.explain_close_calls(plan)]
        return {"name": "explain_plan", "checked": True, "lines": lines}

    @server.tool(
        name="read_reply",
        description=(
            "Scope 10.2: read what a runner said about a stored plan and return the operations "
            "it asks for. Changes nothing; pass one back to `edit_plan` to do it."
        ),
    )
    def read_reply(plan_path: str, message: str) -> dict[str, Any]:
        from longrun.agent.chat import read_message, router_offers
        from longrun.agent.edits import load_plan
        from longrun.core.preferences.store import load_profile

        path = Path(plan_path)
        reply = read_message(
            message,
            load_plan(path),
            load_profile(None),
            today=date_type.today(),
            offers=router_offers(path, settings),
        )
        return {
            "name": "read_reply",
            "checked": reply.read_by != "none",
            **reply.model_dump(mode="json"),
        }

    @server.tool(
        name="edit_plan",
        description=(
            "Scope 10.2: do one operation on a stored plan: lock, unlock, choose, avoid, via, "
            "reroute or refresh. Distances are metres from the start; `choose` needs the "
            "points of the line to use."
        ),
    )
    def edit_plan(
        plan_path: str,
        operation: str,
        start_m: float | None = None,
        end_m: float | None = None,
        points: list[tuple[float, float]] | None = None,
        place: str | None = None,
        date: str | None = None,
        start_time: str | None = None,
        line: str | None = None,
    ) -> dict[str, Any]:
        from pydantic import ValidationError

        from longrun.agent.chat import CannotDo, Proposal, apply
        from longrun.core.data.cache import CacheMiss
        from longrun.core.plan.edits import NotAnEdit
        from longrun.core.routing.base import RoutingError

        said: list[str] = []
        try:
            proposal = Proposal.model_validate(
                {
                    "operation": operation,
                    "summary": "",
                    "start_m": start_m,
                    "end_m": end_m,
                    "points": points or [],
                    "place": place,
                    "date": date,
                    "start_time": start_time,
                    "line": line,
                }
            )
            plan = apply(proposal, Path(plan_path), settings, said.append)
        except ValidationError as exc:
            return unavailable("edit_plan", "; ".join(e["msg"] for e in exc.errors()))
        except (CannotDo, NotAnEdit, RoutingError, CacheMiss, ValueError) as exc:
            return unavailable("edit_plan", str(exc))
        return {
            "name": "edit_plan",
            "checked": True,
            "written": plan_path,
            "length_m": plan.route.length_m,
            "locked": [lock.model_dump(mode="json") for lock in plan.request.locked],
            "events": said,
        }

    @server.tool(
        name="state_profile_entry",
        description=(
            "Scope 6.3: save one preference as the runner's own statement. Without "
            "confirmed=true it returns what would change and saves nothing; ask the runner "
            "first. Safety floors cannot be loosened through it."
        ),
    )
    def state_profile_entry(
        key: str, value: Any, weight: float | None = None, confirmed: bool = False
    ) -> dict[str, Any]:
        from longrun.core.preferences.describe import describe_entry
        from longrun.core.preferences.store import (
            ProfileError,
            load_profile,
            save_entry,
            state_entry,
        )

        held = load_profile(None)
        try:
            stated = state_entry(held, key, value, weight=weight, on=date_type.today())
        except (ProfileError, ValueError) as exc:
            return unavailable("state_profile_entry", str(exc))
        entry = getattr(stated, key)
        if confirmed:
            save_entry(key, entry)
        return {
            "name": "state_profile_entry",
            "checked": True,
            "saved": confirmed,
            "was": describe_entry(key, getattr(held, key).model_dump(mode="json")["value"]),
            "now": describe_entry(key, entry.model_dump(mode="json")["value"]),
        }

    @server.tool(
        name="plan_versions",
        description=(
            "Scope 10.3: the versions of a stored plan its edits replaced, oldest first. Each "
            "has a path `route_diff` takes."
        ),
    )
    def plan_versions(plan_path: str) -> dict[str, Any]:
        from longrun.core.plan.versions import list_versions

        found = list_versions(Path(plan_path))
        if not found:
            return unavailable("plan_versions", f"no plan at {plan_path}")
        return {
            "name": "plan_versions",
            "checked": True,
            "versions": [v.model_dump(mode="json") for v in found],
        }

    @server.tool(
        name="region_status",
        description=(
            "Scope 10.3: which layers each region loaded, at what resolution, and how many of "
            "its jurisdictions have an adapter."
        ),
    )
    def region_status(region: str | None = None) -> dict[str, Any]:
        from longrun.regions.status import region_statuses, router_answers

        found = [s for s in region_statuses(probe=router_answers) if region in (None, s.name)]
        if not found:
            return unavailable("region_status", f"no region {region!r} in this checkout")
        return {
            "name": "region_status",
            "checked": True,
            "regions": [s.model_dump(mode="json") for s in found],
        }


__all__ = ["register"]
