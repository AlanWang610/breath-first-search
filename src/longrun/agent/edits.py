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
    OWN_LINE,
    NotAnEdit,
    has_ends,
    how_to_repair,
    scored_at,
    with_chosen,
)
from longrun.core.plan.versions import store_plan, store_rescored
from longrun.core.plan.warnings import JUMPS_SAID
from longrun.core.plan.whole import read_whole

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
    return Plan.model_validate_json(read_whole(path))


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
    """Replace a stretch with another line, lock it as the runner's, and re-score
    (`with_chosen`).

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
    stored, line = with_chosen(plan, start_m, end_m, replacement, reason)
    report(
        f"spliced {start_m:.0f}-{end_m:.0f} m: {plan.route.length_m / 1000:.2f} -> "
        f"{line.length_m / 1000:.2f} km, and locked it"
    )
    plan = rescore_into(path, stored, line, settings, report, only=only)
    for text in plan.warnings:
        if text.startswith(JUMPS_SAID):
            report(text)
    return plan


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
    from longrun.core.plan.edits import carrier, keep_locks, redraw, told_of
    from longrun.core.routing.avoid import not_honoured
    from longrun.core.routing.custom_model import drawn_again
    from longrun.core.routing.hills import CheckedHills
    from longrun.planning import map_for_names

    stored = load_plan(path)
    if change is not None:
        stored, note = change(stored)
        report(note)
    request = stored.request
    if request.start is None or request.end is None:
        raise NotAnEdit(
            f"{OWN_LINE}. Replace a stretch of it instead, or have it repaired, which keeps the "
            f"rest: {how_to_repair(path)}"
        )

    drawn = drawn_again(stored.manifest.drawn_with, stored.profile)
    if stored.manifest.drawn_with is None:
        report(f"this plan records no vector (repair mode, or stored before M24): {drawn.text}")
    else:
        report(f"drawing with the plan's own vector: {drawn.text}")
    stored = _drawn_by(stored, drawn)

    ends = [request.start, *request.via, request.end]
    with open_router(ends, stored, settings, report) as (router, cache, budget):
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
            # A place it named is an area now, for the next line to be held to.
            stored = stored.model_copy(update={"request": pad.request})
    if (settled := checked.settled(drawn)) != drawn:
        report(f"drawn with {settled.text}")
        stored = _drawn_by(stored, settled)
    was_km = stored.route.length_m / 1000
    stored = told_of(keep_locks(stored, pad, line), budget.looked_up)
    for text in [*pad.policy.notes, *said_of_drawing(pad.policy)]:
        report(text)
    report(f"redrew {was_km:.2f} -> {line.length_m / 1000:.2f} km")
    return rescore_into(path, stored, line, settings, report, only=only, policy=pad.policy)


def stay_off(path: Path, name: str, settings: ToolSettings, report: Report) -> Plan:
    """Keep a street to avoid on a line of the runner's own, for its next repair (ADR 0144).

    The line does not move. The name is looked up now, as `reroute` does, so that one that is
    not there is refused and not stored, and the line is held to it: a plan may not say it is
    clear of a street nobody looked for. A place is kept as the ground it covers, which is what a
    repair takes a line off; by its name it would look for a street.
    """
    from longrun.core.models.context import Budget
    from longrun.core.plan.avoided import along_avoided, policy_for, readings
    from longrun.core.plan.edits import how_to_stay_out, told_of
    from longrun.core.plan.refresh import with_names
    from longrun.core.routing.avoid import NO_STREETS_SAID, not_honoured
    from longrun.planning import map_for_names
    from longrun.runtime import runners_cache

    stored = load_plan(path)
    names = list(dict.fromkeys([*stored.request.avoid_names, name]))
    asked, budget = with_request(stored, avoid_names=names), Budget()
    with (
        runners_cache(settings.cache_path, offline=settings.offline, root=settings.root) as cache,
        map_for_names(
            asked, root=settings.root, cache=cache, budget=budget, offline=settings.offline
        ) as ctx,
    ):
        assert ctx is not None
        policy = policy_for(asked.request, None, ctx, stored.route)
        if text := not_honoured(name, policy):
            raise NotAnEdit(f"{text}; the plan was left as it was")
        still = f"The line has not moved: {how_to_stay_out(asked.request, path, name)}"
        found = [(area, area.get("properties") or {}) for area in policy.avoid_polygons]
        closed = [(area, of) for area, of in found if of.get("asked") == name]
        if any("street" in of for _, of in closed):
            ground = [area["geometry"] for area, _ in closed]
            for other in stored.request.avoid_names:
                has = [area["geometry"] for area, of in found if of.get("asked") == other]
                if other != name and all(each in has for each in ground):
                    raise NotAnEdit(f"{name} is {other}, which this plan is to stay off already")
            on = along_avoided(stored.route, [name], ctx.layers, readings(policy))
            edited = with_names(asked, policy, ctx.layers, drawn=False)
            note = f"staying off {name}, which this route does not run along: a repair keeps off it"
            if on:
                note = f"staying off {name} from the next repair. {on[0]} {still}"
        else:
            areas = list(stored.request.avoid_polygons)
            kept = [area.get("geometry", area) for area in areas]
            for area, _ in closed:
                if area["geometry"] not in kept:
                    areas.append({**area, "id": f"avoid-{len(areas)}"})
            edited = with_request(stored, avoid_polygons=areas)
            note = f"{name} is a place and not a street, so it is kept as an area to avoid. {still}"
            if any(NO_STREETS_SAID in each for each in policy.notes if repr(name) in each):
                note = f"{name} is kept as an area to avoid, as a place. {NO_STREETS_SAID}. {still}"
    return edit_request(path, lambda _: (told_of(edited, budget.looked_up), note), report)


def repair(
    path: Path,
    settings: ToolSettings,
    report: Report,
    *,
    minutes: float | None = None,
    neutral: bool = False,
) -> Plan:
    """Repair a stored line of the runner's own again, in place (scope 6.1, ADR 0144).

    `longrun repair plan.json` through the same `planning.run_repair`: the line is taken off what
    the request avoids and by the points it asks for, then improved where it is flagged. What is
    this function's is that it changes a plan that is there, as `reroute` does. The plan keeps its
    id and its hour, and is left as it was when no router answers or the time ran out.

    The preferences are today's under what the plan asked for itself, as for any search. A line
    nobody drew has no vector of its own to be improved with.
    """
    from longrun.core.plan.attempts import tries
    from longrun.core.plan.diff import plan_diff
    from longrun.core.plan.refresh import RefreshDelta, Refreshed, unreached
    from longrun.core.plan.warnings import kept_line
    from longrun.planning import Where, budget_for, run_repair

    stored = load_plan(path)
    if has_ends(stored.request):
        raise NotAnEdit(DRAWN_HERE)
    ran = run_repair(
        path,
        {},
        Where(
            root=settings.root,
            offline=settings.offline,
            router_url=settings.router_url,
            snapshot=settings.snapshot,
        ),
        cache_path=settings.cache_path,
        budget=budget_for(minutes),
        profile=todays_profile(stored),
        out=path,
        start_at=scored_at(stored),
        neutral=neutral,
        must_improve=True,
        report=report,
    )
    assert ran.outcome.plan is not None
    plan = ran.outcome.plan.model_copy(update={"id": stored.id})
    short = tuple(sorted(unreached(plan) - unreached(stored)))
    store_rescored(Refreshed(plan, RefreshDelta(), short), path)
    report(tries(plan.attempts))
    for line in plan_diff(stored, plan).lines():
        report(line)
    for result in plan.results:
        if (kept := kept_line(result)) is not None:
            report(f"{result.name}: {kept}")
    return plan


#: What a plan with a start and an end is told where a repair of it was asked for in place.
DRAWN_HERE = (
    "this plan was drawn between a start and an end, so there is no line of your own to keep: "
    "re-route it instead (POST /api/plans/{id}/reroute, Re-route on the page)"
)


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
        drawn=stored.had_router,
        latency_budget_s=RESCORE_LATENCY_BUDGET_S,
        again=True,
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
    from longrun.core.models.context import Budget
    from longrun.core.models.geometry import LatLon
    from longrun.core.routing.base import RoutingError
    from longrun.core.routing.cached import CachedRouter, stood_in
    from longrun.core.routing.graphhopper import GraphHopperRouter
    from longrun.regions.routers import explain, resolve
    from longrun.runtime import PLAN_LATENCY_BUDGET_S, runners_cache

    points = [LatLon(lat=p.lat, lon=p.lon) for p in waypoints]
    with runners_cache(settings.cache_path, offline=settings.offline, root=settings.root) as cache:
        chosen = resolve(points, explicit=settings.router_url)
        report(f"routing {len(points)} point(s) through {chosen.note}")
        budget = Budget(latency_budget_s=PLAN_LATENCY_BUDGET_S)
        router = CachedRouter(
            GraphHopperRouter(chosen.url),
            cache,
            budget,
            graph=stored.manifest.snapshot.graph_identity,
        )
        try:
            yield router, cache, budget
        except RoutingError as exc:
            explain(exc, chosen)
            raise
        if held := stood_in(budget):
            report(held)


__all__ = [
    "choose",
    "edit_request",
    "load_plan",
    "open_router",
    "refresh",
    "repair",
    "reroute",
    "rescore_into",
    "stay_off",
    "todays_profile",
    "with_request",
]
