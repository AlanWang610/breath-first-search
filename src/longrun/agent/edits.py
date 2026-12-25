"""Changing a stored plan: one orchestration behind four surfaces (scope 3.9, 10.2, 10.3).

`core.plan.edits` says what a lock, a splice and a redraw *are*. Turning one into a changed
plan also takes a context, a router and a re-score, and that half existed twice - in
`cli/edit.py` and in `api/app.py`, whose docstrings each promised to keep in step with the
other. A chat pane and the MCP tools a chat client needs would have made it four. So the
sequence lives here, over a plan's path, and the API, the chat pane, `longrun chat` and
the MCP tools call it.

Nothing here decides anything. Every function takes an edit somebody asked for, runs the
same `core` calls in the same order, writes the plan once at the end - an edit that fails
halfway leaves the stored plan as it was - and says what happened through `report`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from longrun.core.models.plan import Plan
from longrun.core.plan.edits import (
    NotAnEdit,
    lock_range,
    locks_after_splice,
    scored_at,
    splice,
)
from longrun.core.plan.versions import store_plan, store_rescored

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.base import Cache
    from longrun.core.models.context import Budget
    from longrun.core.models.geometry import LatLon, Route
    from longrun.core.models.profile import PreferenceProfile
    from longrun.core.models.routing import RoutingPolicy
    from longrun.core.routing.custom_model import DrawnWith
    from longrun.tools.base import ToolSettings

Report = Callable[[str], Any]


def load_plan(path: Path) -> Plan:
    return Plan.model_validate_json(path.read_text(encoding="utf-8"))


def with_request(plan: Plan, **fields: Any) -> Plan:
    """`plan` with `fields` changed on its request, and nothing else touched."""
    return plan.model_copy(update={"request": plan.request.model_copy(update=fields)})


def _drawn_by(plan: Plan, drawn: DrawnWith) -> Plan:
    return plan.model_copy(
        update={"manifest": plan.manifest.model_copy(update={"drawn_with": drawn})}
    )


def todays_profile(stored: Plan, path: Path | None = None) -> PreferenceProfile:
    """The runner's saved preferences as they stand, under what this plan asked for itself.

    What a refresh scores against: "is this still true today" is asked of the runner as much
    as of the weather, and what they said after a run since is part of it (ADR 0095). With
    neither a profile nor a remark saved there is nothing newer than the plan's own.
    """
    from longrun.agent.loop import apply_each_override
    from longrun.core.preferences.remarks import REMARKS_FILE, profile_in_use
    from longrun.core.preferences.standing import standing_dir
    from longrun.core.preferences.store import profile_path_from_env

    kept = (path or profile_path_from_env(), standing_dir(path) / REMARKS_FILE)
    if not any(each.exists() for each in kept):
        return stored.profile
    return apply_each_override(profile_in_use(path), stored.request.overrides)[0]


def edit_request(path: Path, change: Callable[[Plan], tuple[Plan, str]], report: Report) -> Plan:
    """A gesture that changes only the request: lock, unlock, via, avoid.

    The line is not touched and the measurements are not touched, which is what makes these
    safe to do without a router or a context. The checks that read the request are made again.
    """
    from longrun.core.plan.refresh import checked_for_request

    edited, note = change(load_plan(path))
    edited = checked_for_request(edited)
    store_plan(edited, path)
    report(note)
    return edited


def choose(
    path: Path,
    start_m: float,
    end_m: float,
    points: Sequence[LatLon],
    settings: ToolSettings,
    report: Report,
    *,
    only: set[str] | None = None,
    reason: str = "chose an alternative",
) -> Plan:
    """Replace a stretch with another line, lock it as the runner's, and re-score.

    The lock covers the *new* stretch, and every other lock is moved to where its ground now
    is: `splice` changes every distance after the cut (`locks_after_splice`).

    `splice` keeps the heights of the ground it did not touch and leaves the replacement's
    `None`; the re-score reads those from the terrain model, and any it cannot read stay a gap
    that `samples_missing` reports.
    """
    from longrun.core.geo.gpx import normalize
    from longrun.core.models.geometry import Route

    plan = load_plan(path)
    replacement = Route(
        id="alternative",
        points=normalize([(point.lat, point.lon, None) for point in points]),
        source="edited",
    )
    line = splice(plan.route, start_m, end_m, replacement)
    delta_m = line.length_m - plan.route.length_m
    locked = lock_range(
        locks_after_splice(plan.request.locked, start_m, end_m, delta_m),
        start_m,
        end_m + delta_m,
        reason=reason,
        source="user",
    )
    report(
        f"spliced {start_m:.0f}-{end_m:.0f} m: {plan.route.length_m / 1000:.2f} -> "
        f"{line.length_m / 1000:.2f} km, and locked it"
    )
    return rescore_into(path, with_request(plan, locked=locked), line, settings, report, only=only)


def reroute(
    path: Path,
    settings: ToolSettings,
    report: Report,
    *,
    only: set[str] | None = None,
    change: Callable[[Plan], tuple[Plan, str]] | None = None,
    must_honour: Sequence[str] = (),
) -> Plan:
    """Redraw a stored plan through its request as it now stands, and re-score it.

    `change` is applied to the request first and stored only if the redraw works, which is
    how "avoid Foothill Expressway" is one act: a chat reply that stored the avoid and then
    failed to draw would leave a plan claiming to stay off a road it still runs along.

    **The plan's own vector, not today's**: `carrier` rebuilds the costing model from
    `manifest.drawn_with`, so a plan drawn with the runner's fit is redrawn with that fit
    even if a different one has been saved since (ADR 0051).

    Names in `request.avoid_names` are resolved again here. The areas they became were on the
    loop's scratchpad and never on the plan, so a redraw that read only the drawn polygons
    quietly dropped "avoid Ward Parkway" the first time anything else was edited. A name in
    `must_honour` that cannot be turned into an area fails the edit; one the plan already
    failed to honour is reported and drawn without, as the plan itself was.
    """
    from longrun.core.plan.avoided import said_of_drawing
    from longrun.core.plan.edits import carrier, keep_locks, redraw
    from longrun.core.routing.avoid import not_honoured
    from longrun.core.routing.custom_model import drawn_with, hills_again
    from longrun.core.routing.hills import CheckedHills
    from longrun.planning import map_for_names

    stored = load_plan(path)
    if change is not None:
        stored, note = change(stored)
        report(note)
    request = stored.request
    if request.start is None or request.end is None:
        raise NotAnEdit("this plan's request has no start and end to route between")

    if (last := stored.manifest.drawn_with) is not None:
        stored = _drawn_by(stored, hills_again(last))
    if stored.manifest.drawn_with is None:
        report("this plan records no vector (repair mode, or stored before M24): neutral")
        stored = _drawn_by(stored, drawn_with(None))
    else:
        report(f"drawing with the plan's own vector: {stored.manifest.drawn_with.text}")

    ends = [request.start, *request.via, request.end]
    with open_router(ends, stored, settings, report) as (router, cache, budget):
        drawn = stored.manifest.drawn_with or drawn_with(None)
        checked = CheckedHills(router, drawn, stored.profile)
        with map_for_names(
            stored,
            root=settings.root,
            cache=cache,
            budget=budget,
            offline=settings.offline,
        ) as ctx:
            pad = carrier(stored, ctx)
            for name in must_honour:
                if text := not_honoured(name, pad.policy):
                    raise NotAnEdit(f"{text}; the plan was left as it was")
            line = redraw(pad, checked, ctx=ctx)
    if (settled := checked.settled(drawn)) != drawn:
        report(f"drawn with {settled.text}")
        stored = _drawn_by(stored, settled)
    was_km = stored.route.length_m / 1000
    stored = keep_locks(stored, pad, line)
    for text in [*pad.policy.notes, *said_of_drawing(pad.policy)]:
        report(text)
    report(f"redrew {was_km:.2f} -> {line.length_m / 1000:.2f} km")
    return rescore_into(path, stored, line, settings, report, only=only, policy=pad.policy)


def refresh(
    path: Path,
    start_at: datetime,
    settings: ToolSettings,
    report: Report,
    *,
    every: bool = False,
    profile: PreferenceProfile | None = None,
) -> Plan:
    """Re-score a stored plan for a date, keeping its line (scope 7.8's `refresh_plan`).

    Against the runner's floors, notes and preferences as they stand now, which re-runs the
    scorers a change to one of them reaches. `profile` names another profile to use, and re-runs
    them all.
    """
    from longrun.core.plan.refresh import rescore_plan
    from longrun.core.scorers.registry import SCORERS
    from longrun.runtime import RESCORE_LATENCY_BUDGET_S, open_context

    stored = load_plan(path)
    if profile is not None:
        report("scoring against your profile as it stands now")
    with open_context(
        route=stored.route,
        root=settings.root,
        snapshot=stored.manifest.snapshot,
        start_at=start_at,
        profile=profile if profile is not None else todays_profile(stored),
        offline=settings.offline,
        cache_path=settings.cache_path,
        utc_offset=stored.request.utc_offset_hours,
        start_window=stored.request.start_window,
        drawn=stored.manifest.drawn_with is not None,
        latency_budget_s=RESCORE_LATENCY_BUDGET_S,
    ) as ctx:
        refreshed = rescore_plan(
            stored,
            ctx,
            start_at=start_at,
            only=set(SCORERS) if every or profile is not None else None,
        )
    store_rescored(refreshed, path)
    for line in refreshed.delta.lines():
        report(line)
    return refreshed.plan


def rescore_into(
    path: Path,
    stored: Plan,
    line: Route,
    settings: ToolSettings,
    report: Report,
    *,
    only: set[str] | None = None,
    policy: RoutingPolicy | None = None,
) -> Plan:
    """Score an edited line against the stored plan, write it, and say what the carry cost.

    `policy` is what a redraw drew the line under: what it cost to stay off a street, and
    which had to be opened, go on the plan.
    """
    from longrun.core.plan.refresh import rescore_plan
    from longrun.core.scorers.registry import closure
    from longrun.regions.routers import router_along
    from longrun.runtime import RESCORE_LATENCY_BUDGET_S, open_context

    wanted = closure(only) if only is not None else None
    if only is not None and wanted is not None and (added := sorted(set(wanted) - only)):
        # Reported rather than widened quietly, which is the rule `run_scorers` keeps by
        # refusing an unclosed set: a caller who asked for one scorer and got four should
        # be told which three read the first one's output.
        report(f"also re-scoring {', '.join(added)}, which a requested scorer reads")

    start_at = scored_at(stored)
    report("re-scoring the edited line")
    with open_context(
        route=line,
        root=settings.root,
        snapshot=stored.manifest.snapshot,
        start_at=start_at,
        profile=stored.profile,
        offline=settings.offline,
        cache_path=settings.cache_path,
        utc_offset=stored.request.utc_offset_hours,
        start_window=stored.request.start_window,
        latency_budget_s=RESCORE_LATENCY_BUDGET_S,
    ) as ctx:
        rescored = rescore_plan(
            stored,
            ctx,
            start_at=start_at,
            route=line,
            only=set(wanted) if wanted else None,
            # Asked only for the new line's turns, so the sheet describes what will be run.
            router=router_along(
                line,
                ctx,
                graph=stored.manifest.snapshot.graph_identity,
                explicit=settings.router_url,
            ),
            policy=policy,
        )
    store_rescored(rescored, path)
    for note in rescored.delta.lines():
        report(note)
    return rescored.plan


@contextmanager
def open_router(
    waypoints: Sequence[Any], stored: Plan, settings: ToolSettings, report: Report
) -> Iterator[tuple[Any, Cache, Budget]]:
    """The router a stored plan is redrawn on, with the cache and the budget it is behind.

    The cache key carries the plan's own `graph_identity`, so a redraw against a router
    rebuilt since is a miss rather than a stale hit.
    """
    from longrun.core.data.cache import SqliteCache, cache_path_from_env
    from longrun.core.models.context import Budget
    from longrun.core.models.geometry import LatLon
    from longrun.core.routing.cached import CachedRouter, stood_in
    from longrun.core.routing.graphhopper import GraphHopperRouter
    from longrun.regions.routers import resolve
    from longrun.runtime import PLAN_LATENCY_BUDGET_S

    points = [LatLon(lat=p.lat, lon=p.lon) for p in waypoints]
    with SqliteCache(
        settings.cache_path or cache_path_from_env(), offline=settings.offline
    ) as cache:
        chosen = resolve(points, explicit=settings.router_url)
        report(f"routing {len(points)} point(s) through {chosen.note}")
        budget = Budget(latency_budget_s=PLAN_LATENCY_BUDGET_S)
        router = CachedRouter(
            GraphHopperRouter(chosen.url),
            cache,
            budget,
            graph=stored.manifest.snapshot.graph_identity,
        )
        yield router, cache, budget
        if held := stood_in(budget):
            report(held)


__all__ = [
    "choose",
    "edit_request",
    "load_plan",
    "open_router",
    "refresh",
    "reroute",
    "rescore_into",
    "todays_profile",
    "with_request",
]
