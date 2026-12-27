"""What a chat client needs to hold the conversation scope 10.2 describes.

Scope 10.2 has a runner answer in ordinary words - "use B for segment 14", "avoid Foothill
Expressway", "I don't mind sun when it's cool" - and those become locks, constraints and
confirmed profile entries. A chat client brings its own model, so it needs two things the
other groups do not give it: a plan's facts by segment id, and the edits themselves as calls
on a **stored plan**. `lock_segment` and `pin_waypoint` work on a scratchpad, which is what
the loop resumes; a finished plan is not one.

`read_reply` is the same reader the web pane uses, for a client that would rather hand the
sentence over. `edit_plan` does one thing it proposed, or one thing the client worked out.

**No tool here writes a preference.** `read_reply` can propose one; `edit_plan` refuses it, and
saving it is `profile_set`'s and `profile_keep`'s, which write only when told the runner said yes.

No tool here records a verdict or an answer to a pair, and none may (ADR 0022).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from longrun.tools.base import ToolSettings, reporting, unavailable

#: What each operation of `edit_plan` reads beside the plan. Anything else given with one is
#: refused: a `date` sent with a lock was dropped, and the plan stayed on its own day.
READS = {
    "lock": {"start_m", "end_m"},
    "unlock": {"start_m", "end_m", "mine"},
    "choose": {"start_m", "end_m", "points"},
    "avoid": {"place"},
    "via": {"place"},
    "reroute": set[str](),
    "refresh": {"date", "start_time"},
}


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
            "it asks for. Changes nothing; pass one back to `edit_plan` to do it, whole or in "
            "part. A `preference` is `profile_set`'s to save."
        ),
    )
    def read_reply(plan_path: str, message: str) -> dict[str, Any]:
        from longrun.agent.chat import read_message, router_offers
        from longrun.agent.edits import load_plan
        from longrun.core.preferences.remarks import profile_in_use
        from longrun.runtime import today_at

        path = Path(plan_path)
        plan = load_plan(path)
        reply = read_message(
            message,
            plan,
            profile_in_use(),
            today=today_at(plan.route.points[0]),
            offers=router_offers(path, settings),
        )
        return {
            "name": "read_reply",
            "checked": reply.read_by != "none",
            # Without the empty ones: `edit_plan` refuses what it does not know, and a proposal
            # is handed back to it as it came.
            **reply.model_dump(mode="json", exclude_none=True),
        }

    @server.tool(
        name="edit_plan",
        description=(
            "Scope 10.2: do one operation on a stored plan: lock, unlock, choose, avoid, via, "
            "reroute or refresh. Distances are metres from the start; `choose` needs the "
            "points of the line to use. `date` and `start_time` are for refresh only; "
            "mine=true unlocks only what the runner locked."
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
        mine: bool = False,
        summary: str | None = None,
    ) -> dict[str, Any]:
        """`line` and `summary` come with what `read_reply` proposed: the line it was measured
        on, which is checked, and its words, which are not read."""
        from pydantic import ValidationError

        from longrun.agent.chat import CannotDo, Proposal, apply
        from longrun.core.data.cache import CacheMiss
        from longrun.core.plan.edits import NotAnEdit
        from longrun.core.plan.versions import OutOfTime
        from longrun.core.routing.base import RoutingError

        given: dict[str, Any] = {
            "start_m": start_m,
            "end_m": end_m,
            "points": points or [],
            "place": place or None,
            "date": date or None,
            "start_time": start_time or None,
            "mine": mine,
        }
        if (reads := READS.get(operation)) is not None:
            # Empty or zero is how a client that fills in every argument says "not given".
            unread = [name for name in given if given[name] and name not in reads]
            if unread:
                return unavailable("edit_plan", "; ".join(_unread(operation, n) for n in unread))
            given = {name: given[name] for name in given if name in reads}
        said: list[str] = []
        try:
            proposal = Proposal.model_validate(
                {"operation": operation, "summary": "", "line": line or None, **given}
            )
            plan = apply(proposal, Path(plan_path), settings, reporting(said))
        except ValidationError as exc:
            return unavailable("edit_plan", "; ".join(e["msg"] for e in exc.errors()))
        except (CannotDo, NotAnEdit, OutOfTime, RoutingError, CacheMiss, ValueError) as exc:
            return unavailable("edit_plan", str(exc))
        return {
            "name": "edit_plan",
            "checked": True,
            "written": plan_path,
            "length_m": plan.route.length_m,
            "locked": [lock.model_dump(mode="json") for lock in plan.request.locked],
            "events": said,
            "warnings": list(plan.warnings),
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
            "Scope 10.3: which layers each region loaded, at what resolution, how many of its "
            "jurisdictions have an adapter, and under `now` how old each source is today and "
            "whether the routing graph is of them. `now_unknown` says why nobody could tell."
        ),
    )
    def region_status(region: str | None = None) -> dict[str, Any]:
        from longrun.core.data.where import no_regions, regions_dir
        from longrun.regions.status import region_statuses_now

        found = region_statuses_now(region=region)
        if not found:
            why = f"no region {region!r} in {regions_dir()}"
            if not region_statuses_now():
                why = f"no region file was read: {no_regions()}"
            return unavailable("region_status", why)
        return {
            "name": "region_status",
            "checked": True,
            "regions": [s.model_dump(mode="json") for s in found],
        }


def _unread(operation: str, name: str) -> str:
    whose = " and ".join(each for each, reads in READS.items() if name in reads)
    return f"{operation} does not use `{name}`, which is for {whose}"


__all__ = ["register"]
