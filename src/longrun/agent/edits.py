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
    relocate_locks,
    scored_at,
    splice,
)
from longrun.core.plan.versions import store_plan

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.geometry import LatLon, Route
    from longrun.core.models.profile import PreferenceProfile
    from longrun.tools.base import ToolSettings

Report = Callable[[str], Any]


def load_plan(path: Path) -> Plan:
    return Plan.model_validate_json(path.read_text(encoding="utf-8"))


def with_request(plan: Plan, **fields: Any) -> Plan:
    """`plan` with `fields` changed on its request, and nothing else touched."""
    return plan.model_copy(update={"request": plan.request.model_copy(update=fields)})


def edit_request(path: Path, change: Callable[[Plan], tuple[Plan, str]], report: Report) -> Plan:
    """A gesture that changes only the request: lock, unlock, via, avoid.

    The line is not touched and the measurements are not touched, which is what makes these
    safe to do without a router or a context.
    """
    edited, note = change(load_plan(path))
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

    Nothing here samples elevation for the new stretch. `splice` keeps the heights of the
    ground it did not touch and leaves the replacement's `None`, so the gap is real and
    `samples_missing` reports it.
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
    from longrun.core.plan.edits import carrier, redraw

    stored = load_plan(path)
    if change is not None:
        stored, note = change(stored)
        report(note)
    request = stored.request
    if request.start is None or request.end is None:
        raise NotAnEdit("this plan's request has no start and end to route between")

    pad = carrier(stored)
    if request.avoid_names:
        areas, notes = named_areas(stored, settings)
        for text in notes:
            if any(repr(name) in text for name in must_honour):
                raise NotAnEdit(f"{text}; the plan was left as it was")
            report(text)
        pad.policy = pad.policy.model_copy(update={"avoid_polygons": areas})

    if stored.manifest.drawn_with is None:
        from longrun.core.routing.custom_model import drawn_with

        report("this plan records no vector (repair mode, or stored before M24): neutral")
        stored = stored.model_copy(
            update={"manifest": stored.manifest.model_copy(update={"drawn_with": drawn_with(None)})}
        )
    else:
        report(f"drawing with the plan's own vector: {stored.manifest.drawn_with.text}")

    ends = [request.start, *request.via, request.end]
    with open_router(ends, stored, settings, report) as router:
        line = redraw(pad, router)
    report(f"redrew {stored.route.length_m / 1000:.2f} -> {line.length_m / 1000:.2f} km")
    if request.locked:
        kept, lost = relocate_locks(request.locked, stored.route, line)
        for text in lost:
            report(text)
        stored = with_request(stored, locked=kept)
    return rescore_into(path, stored, line, settings, report, only=only)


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

    `profile` re-scores it against another profile as well - the runner's own as it stands
    now, after they stated something. A plan keeps the profile it was scored with, so a
    preference saved beside the map would otherwise change nothing on it. Every scorer runs
    in that case: a preference reaches severities the date does not.
    """
    from longrun.core.plan.refresh import rescore_plan
    from longrun.core.scorers.registry import SCORERS
    from longrun.runtime import open_context

    stored = load_plan(path)
    if profile is not None:
        stored = stored.model_copy(update={"profile": profile})
        report("scoring against your profile as it stands now")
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
    ) as ctx:
        refreshed = rescore_plan(
            stored,
            ctx,
            start_at=start_at,
            only=set(SCORERS) if every or profile is not None else None,
        )
    for line in refreshed.delta.lines():
        report(line)
    store_plan(refreshed.plan, path)
    return refreshed.plan


def rescore_into(
    path: Path,
    stored: Plan,
    line: Route,
    settings: ToolSettings,
    report: Report,
    *,
    only: set[str] | None = None,
) -> Plan:
    """Score an edited line against the stored plan, write it, and say what the carry cost."""
    from longrun.core.plan.refresh import rescore_plan
    from longrun.core.scorers.registry import closure
    from longrun.runtime import open_context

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
    ) as ctx:
        rescored = rescore_plan(
            stored, ctx, start_at=start_at, route=line, only=set(wanted) if wanted else None
        )
    for note in rescored.delta.lines():
        report(note)
    store_plan(rescored.plan, path)
    return rescored.plan


def alternatives_for(
    path: Path, start_m: float, end_m: float, settings: ToolSettings, report: Report
) -> list[Route]:
    """Lines the router offers around one stretch, costed as the plan's own line was.

    A candidate that is the line already is not offered: `alternatives` returns the primary
    path first when nothing better exists, and "use B" must not choose what A already is.
    """
    from longrun.core.plan.diff import route_diff
    from longrun.core.plan.edits import carrier

    stored = load_plan(path)
    pad = carrier(stored)
    areas = list(stored.request.avoid_polygons)
    if stored.request.avoid_names:
        named, notes = named_areas(stored, settings)
        areas.extend(named)
        for text in notes:
            report(text)
    points = stored.route.points
    with open_router([points[0], points[-1]], stored, settings, report) as router:
        found = router.alternatives(
            stored.route,
            (start_m, end_m),
            avoid_polygons=areas or None,
            custom_model=pad.policy.costing(),
        )
    return [line for line in found if route_diff(stored.route, line).spans]


def stretch_of(before: Route, after: Route, start_m: float, end_m: float) -> tuple[Any, ...]:
    """The part of `after` that replaces ground in `before`, as `(start_m, end_m, points)`.

    A candidate from `alternatives` is a whole route that agrees with the plan's everywhere
    but around the stretch asked about. What gets spliced and locked is where they part, not
    the stretch that was asked for: the router leaves the old line where the streets let it.
    """
    from longrun.core.plan.diff import route_diff

    spans = [s for s in route_diff(before, after).spans if s.end_m > start_m and s.start_m < end_m]
    if not spans:
        raise NotAnEdit("the alternative is the line this plan already runs")
    begins, ends = spans[0].start_m, spans[-1].end_m
    # Both lines share the ground up to `begins` and from `ends` on, so distance from the
    # start finds the first join on `after`, and distance from the finish the second.
    tail = after.length_m - (before.length_m - ends)
    inside = [p for p in after.points if begins < p.cum_dist_m < tail]
    return begins, ends, inside


@contextmanager
def open_router(
    waypoints: Sequence[Any], stored: Plan, settings: ToolSettings, report: Report
) -> Iterator[Any]:
    """The router a stored plan is redrawn on, behind the cache.

    The cache key carries the plan's own `graph_identity`, so a redraw against a router
    rebuilt since is a miss rather than a stale hit.
    """
    from longrun.core.data.cache import SqliteCache, cache_path_from_env
    from longrun.core.models.context import Budget
    from longrun.core.models.geometry import LatLon
    from longrun.core.routing.cached import CachedRouter
    from longrun.core.routing.graphhopper import GraphHopperRouter
    from longrun.regions.routers import resolve
    from longrun.runtime import PLAN_LATENCY_BUDGET_S

    points = [LatLon(lat=p.lat, lon=p.lon) for p in waypoints]
    with SqliteCache(
        settings.cache_path or cache_path_from_env(), offline=settings.offline
    ) as cache:
        chosen = resolve(points, explicit=settings.router_url)
        report(f"routing {len(points)} point(s) through {chosen.note}")
        yield CachedRouter(
            GraphHopperRouter(chosen.url),
            cache,
            Budget(latency_budget_s=PLAN_LATENCY_BUDGET_S),
            graph=stored.manifest.snapshot.graph_identity,
        )


def named_areas(stored: Plan, settings: ToolSettings) -> tuple[list[dict[str, Any]], list[str]]:
    """`request.avoid_names` as areas, numbered so they cannot share an id with a drawn one."""
    from longrun.core.routing.avoid import polygons_for_names
    from longrun.runtime import open_context

    request = stored.request
    near = [p for p in (request.start, *request.via, request.end) if p is not None]
    with open_context(
        route=stored.route,
        root=settings.root,
        snapshot=stored.manifest.snapshot,
        start_at=scored_at(stored),
        profile=stored.profile,
        offline=settings.offline,
        cache_path=settings.cache_path,
    ) as ctx:
        areas, notes = polygons_for_names(request.avoid_names, ctx, near=near)
    return [{**area, "id": f"named-{i}"} for i, area in enumerate(areas)], notes


__all__ = [
    "alternatives_for",
    "choose",
    "edit_request",
    "load_plan",
    "named_areas",
    "open_router",
    "refresh",
    "reroute",
    "rescore_into",
    "stretch_of",
    "with_request",
]
