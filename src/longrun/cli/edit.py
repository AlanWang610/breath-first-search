"""`longrun edit` — scope 10.3's five gestures, before any map control exists (scope 3.9).

Scope 3.9's rule is that a capability exists as a tool and a command before it gets a UI
control, and §10.3 names five: lock a range, unlock one, choose an alternative for a flagged
stretch, drag in a via point, draw an avoid polygon. This is all five, and it is also how
M11 is tested at all — a headless agent cannot drag on a MapLibre canvas, and a milestone
whose only door was a browser would ship unverified.

**Every command operates on a stored `plan.json`**, and that is the choice worth stating.
The alternative is the scratchpad, which is the loop's working state — but the
scratchpad is written only by the agent loop, `longrun repair` produces none, and
`rescore` needs the plan's stored *measurements* to carry anyway. A plan carries the
request (locks, vias, avoid polygons), the line, the segmentation and the results, which is
every input these five need. The loop picks locks and vias back up through
`PlanRequest`, which is where `_fresh` reads them from.

**Three of the five change the request and leave the line where it is**, and they say so
rather than implying a route that honours them. Redrawing is a routing call, it is
`reroute`'s job, and a via nobody has routed through is a via `gpx_verify` will report. The
two that change the line — `choose` and `reroute` — re-score in the same command, because a
plan carrying an edited line and measurements of the old one is the state this milestone
exists to prevent.
"""

from __future__ import annotations

import json
from datetime import datetime
from datetime import time as time_type
from pathlib import Path
from typing import Any

import typer

from longrun.cli.repair import can_write, out_for_a_plan, say_warnings
from longrun.core.data.cache import CACHE_HELP, offline_from_env
from longrun.core.data.where import data_dir
from longrun.core.export.sheet_md import render_markdown
from longrun.core.geo.gpx import GpxError, gpx_read
from longrun.core.models.geometry import LatLon
from longrun.core.models.measurement import Tier
from longrun.core.models.plan import TOO_SMALL_TO_SAY, Plan, ground_line
from longrun.core.models.routing import RoutingPolicy
from longrun.core.plan.alternatives import ScoredAlternative
from longrun.core.plan.edits import (
    OWN_LINE,
    NotAnEdit,
    freed_note,
    has_ends,
    how_to_pass,
    how_to_stay_out,
    insert_via,
    lock_range,
    on_line,
    scored_at,
    unlock_range,
    with_chosen,
)
from longrun.core.plan.refresh import checked_for_request, rescore_plan
from longrun.core.plan.versions import OutOfTime, store_plan, store_rescored
from longrun.core.plan.warnings import CHECK_SAID, told_apart
from longrun.core.routing.avoid import area_from_polygon
from longrun.core.scorers.registry import SCORERS, StalePrior, UnknownScorer, closure
from longrun.runtime import RESCORE_LATENCY_BUDGET_S, open_context

edit = typer.Typer(
    name="edit",
    help="Scope 10.3's direct manipulation, against a stored plan.",
    no_args_is_help=True,
)


#: What replaces a stretch by a line the runner drew.
_CHOOSE = "longrun edit choose {plan} --from-m M --to-m M --alternative LINE.gpx"


_OUT = "Write here instead of over the plan: a file, or a folder for its plan.json."


def _load(path: Path) -> Plan:
    try:
        return Plan.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        typer.echo(f"error: could not read {path}: {exc}", err=True)
        raise typer.Exit(code=2) from exc


def _write(plan: Plan, path: Path) -> None:
    """Store a plan whose request was changed and whose line was not, with what that failed."""
    before = set(plan.warnings)
    plan = checked_for_request(plan)
    store_plan(plan, path)
    for said in plan.warnings:
        if said.startswith(CHECK_SAID) and said not in before:
            typer.echo(f"warning: {said}", err=True)
    typer.echo(f"wrote {path}")


def _point(text: str) -> LatLon:
    try:
        lat, _, lon = text.partition(",")
        return LatLon(lat=float(lat), lon=float(lon))
    except (TypeError, ValueError) as exc:
        typer.echo(f"error: could not read {text!r}; expected lat,lon", err=True)
        raise typer.Exit(code=2) from exc


@edit.command("lock")
def lock_command(
    plan_path: Path = typer.Argument(..., help="Stored plan (plan.json)."),
    start_m: float = typer.Option(..., "--from-m", help="Where the locked range begins."),
    end_m: float = typer.Option(..., "--to-m", help="Where it ends."),
    reason: str | None = typer.Option(None, "--reason", help="Why, for the sheet."),
) -> None:
    """Exclude a range from rerouting (scope 6.4, 10.3)."""
    plan = _load(plan_path)
    try:
        start_m, end_m = on_line(plan.route, start_m, end_m)
    except NotAnEdit as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    locked = lock_range(plan.request.locked, start_m, end_m, reason, source="user")
    edited = plan.model_copy(update={"request": plan.request.model_copy(update={"locked": locked})})
    typer.echo(f"locked {start_m:.0f}-{end_m:.0f} m; {len(locked)} lock(s) on this plan")
    _write(edited, plan_path)


@edit.command("unlock")
def unlock_command(
    plan_path: Path = typer.Argument(..., help="Stored plan (plan.json)."),
    start_m: float = typer.Option(..., "--from-m", help="Where the released range begins."),
    end_m: float = typer.Option(..., "--to-m", help="Where it ends."),
    mine: bool = typer.Option(
        False, "--mine", help="Only release locks the runner set, leaving the loop's standing."
    ),
) -> None:
    """Release a locked range, trimming a lock it only partly covers (scope 10.3)."""
    plan = _load(plan_path)
    try:
        kept, freed = unlock_range(
            plan.request.locked, start_m, end_m, source="user" if mine else None
        )
    except NotAnEdit as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    if not freed:
        typer.echo(f"nothing locked in {start_m:.0f}-{end_m:.0f} m")
    for lock in freed:
        typer.echo(freed_note(lock, start_m, end_m))
    edited = plan.model_copy(update={"request": plan.request.model_copy(update={"locked": kept})})
    _write(edited, plan_path)


@edit.command("via")
def via_command(
    plan_path: Path = typer.Argument(..., help="Stored plan (plan.json)."),
    at: str = typer.Option(..., "--at", help="The via point as lat,lon."),
    at_m: float | None = typer.Option(
        None, "--at-m", help="Where along the line it belongs, if not where the point is."
    ),
) -> None:
    """Add a via point to the request (scope 7.8's `pin_waypoint`, scope 10.3's drag).

    The line is left alone. Drawing one through the new point is a routing call - `longrun edit
    reroute`, or `longrun repair` of a line you brought (ADR 0140) - and until it happens
    `gpx_verify` is what reports that the stored route does not visit it.
    """
    plan = _load(plan_path)
    via, index = insert_via(plan.request.via, _point(at), plan.route, at_m)
    edited = plan.model_copy(update={"request": plan.request.model_copy(update={"via": via})})
    typer.echo(f"via {index + 1} of {len(via)}; the stored line still runs where it did")
    if has_ends(plan.request):
        typer.echo(f"re-route to draw through it: longrun edit reroute {plan_path}")
    else:
        typer.echo(how_to_pass(plan.request, plan_path))
    _write(edited, plan_path)


@edit.command("avoid")
def avoid_command(
    plan_path: Path = typer.Argument(..., help="Stored plan (plan.json)."),
    polygon_path: Path = typer.Option(..., "--polygon", help="GeoJSON polygon to stay out of."),
) -> None:
    """Add an avoid polygon to the request (scope 6.4, 10.3).

    The polygon is rounded at `AREA_PRECISION` and size-checked **here**, before it is
    stored, for the reasons `avoid.area_from_polygon` gives: an unrounded coordinate poisons
    the routing cache key, and an over-cap area closes the parallel streets a detour was
    going to use. An area that is refused is refused by name with its size, never dropped.
    """
    plan = _load(plan_path)
    try:
        raw = json.loads(polygon_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        typer.echo(f"error: could not read {polygon_path}: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    area, refusal = area_from_polygon(raw, area_id=f"avoid-{len(plan.request.avoid_polygons)}")
    if area is None:
        typer.echo(f"error: {refusal}", err=True)
        raise typer.Exit(code=2)

    polygons = [*plan.request.avoid_polygons, area]
    edited = plan.model_copy(
        update={"request": plan.request.model_copy(update={"avoid_polygons": polygons})}
    )
    typer.echo(f"{len(polygons)} avoid area(s) on this plan")
    # `RoutingPolicy` is frozen and resolved once, persisted so an edit in another process
    # cannot compute a different one. The honest answer to "avoid this now" is a re-route,
    # not a patch to a policy the first half of the line was already drawn without.
    typer.echo(f"the stored line was drawn without it; {how_to_stay_out(plan.request, plan_path)}")
    if has_ends(plan.request):
        typer.echo(f"   longrun edit reroute {plan_path}")
    else:
        typer.echo("or choose another way past the stretch that is in it, which stays out of it:")
        typer.echo(f"   longrun edit alternatives {plan_path} --from-m M --to-m M --out DIR")
    _write(edited, plan_path)


def _by_tier(option: ScoredAlternative) -> list[str]:
    """What moves in each tier, less the tiers where nothing does."""
    said = []
    for delta in option.tiers:
        parts = [f"{delta.hard:+d} hard"] if delta.hard else []
        if abs(delta.severity) >= TOO_SMALL_TO_SAY:
            parts.append(f"{delta.severity:+.2f} severity")
        if parts:
            said.append(f"{Tier(delta.tier).name.lower()} {', '.join(parts)}")
    return said


@edit.command("alternatives")
def alternatives_command(
    plan_path: Path = typer.Argument(..., help="Stored plan (plan.json)."),
    start_m: float = typer.Option(..., "--from-m", help="Where the stretch begins."),
    end_m: float = typer.Option(..., "--to-m", help="Where it ends."),
    k: int = typer.Option(3, "--k", min=1, max=5, help="How many lines to ask the router for."),
    router_url: str | None = typer.Option(None, "--router", help="GraphHopper base URL."),
    region: str | None = typer.Option(None, "--region", help="Region whose graph to route on."),
    fixtures: Path | None = typer.Option(None, "--fixtures", help="Layer/raster directory."),
    cache_path: Path | None = typer.Option(None, "--cache", help=CACHE_HELP),
    offline: bool = typer.Option(False, "--offline", help="Fail on a cache miss."),
    out: Path | None = typer.Option(None, "--out", help="Write each line here as GPX."),
) -> None:
    """Find other ways past a stretch and score each one (scope 8.4, 10.3).

    Changes nothing. With `--out` each line is a GPX that `longrun edit choose --alternative`
    takes, and the command that would choose it is printed.
    """
    from longrun.alternatives import alternatives_for
    from longrun.core.data.cache import CacheMiss
    from longrun.core.geo.gpx import gpx_write, normalize
    from longrun.core.models.geometry import Route
    from longrun.core.routing.base import RoutingError

    can_write(out, folder=True)
    plan = _load(plan_path)
    try:
        found = alternatives_for(
            plan,
            start_m,
            end_m,
            root=data_dir(fixtures),
            k=k,
            cache_path=cache_path,
            offline=offline or offline_from_env(),
            router_url=router_url,
            region=region,
            report=typer.echo,
        )
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except RoutingError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=3) from exc
    except CacheMiss as exc:  # offline and unrecorded; `longrun plan`'s exit for the same
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=5) from exc

    for note in found.notes:
        typer.echo(note)
    for option in found.options:
        more = f"{option.length_delta_m / 1000:+.2f} km"
        numbers = [*ground_line(option.hard_ground_delta_m), *_by_tier(option)]
        typer.echo("; ".join([f"{option.option}: {more}", *numbers, option.verdict]))
        for change in option.changes:
            typer.echo(f"   {change}")
        if out is not None:
            out.mkdir(parents=True, exist_ok=True)
            path = out / f"alternative-{option.option}.gpx"
            gpx_write(
                Route(id=option.option, points=normalize([(*p, None) for p in option.points])),
                path,
            )
            typer.echo(
                f"   longrun edit choose {plan_path} --from-m {option.start_m:.1f} "
                f"--to-m {option.end_m:.1f} --alternative {path}"
            )


@edit.command("choose")
def choose_command(
    plan_path: Path = typer.Argument(..., help="Stored plan (plan.json)."),
    start_m: float = typer.Option(..., "--from-m", help="Where the replaced stretch begins."),
    end_m: float = typer.Option(..., "--to-m", help="Where it ends."),
    alternative: Path = typer.Option(..., "--alternative", help="GPX of the line to use instead."),
    date: datetime | None = typer.Option(
        None, "--date", formats=["%Y-%m-%d"], help="Date to re-score against. Default: the plan's."
    ),
    start: str | None = typer.Option(None, "--start", help="Start time, HH:MM."),
    only: str | None = typer.Option(
        None, "--only", help="Comma-separated scorers to re-run; the rest are carried."
    ),
    fixtures: Path | None = typer.Option(None, "--fixtures", help="Layer/raster directory."),
    cache_path: Path | None = typer.Option(None, "--cache", help=CACHE_HELP),
    offline: bool = typer.Option(False, "--offline", help="Fail on a cache miss."),
    out: Path | None = typer.Option(None, "--out", help=_OUT),
) -> None:
    """Replace a flagged stretch with an alternative, auto-lock it, and re-score (scope 10.3).

    The splice and the re-score are one command on purpose. A plan carrying an edited line
    and measurements of the old one is exactly the state M11 exists to prevent, and leaving
    the two as separate steps would make it reachable by stopping halfway.

    The chosen stretch auto-locks (scope 7.8, ADR 0019) as the runner's own: they chose it,
    so `longrun edit unlock --mine` can take it back, and the loop's next round will not
    reopen it.
    """
    out = out_for_a_plan(out)
    plan = _load(plan_path)
    try:
        stored, line = with_chosen(
            plan, start_m, end_m, gpx_read(str(alternative)), "chose an alternative"
        )
    except (NotAnEdit, GpxError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    typer.echo(
        f"spliced {start_m:.0f}-{end_m:.0f} m: "
        f"{plan.route.length_m / 1000:.2f} -> {line.length_m / 1000:.2f} km, and locked it"
    )
    _rescore(
        stored,
        line,
        plan_path,
        date,
        start,
        only,
        fixtures,
        cache_path,
        offline,
        out,
    )


@edit.command("reroute")
def reroute_command(
    plan_path: Path = typer.Argument(..., help="Stored plan (plan.json)."),
    date: datetime | None = typer.Option(
        None, "--date", formats=["%Y-%m-%d"], help="Date to re-score against. Default: the plan's."
    ),
    start: str | None = typer.Option(None, "--start", help="Start time, HH:MM."),
    only: str | None = typer.Option(
        None, "--only", help="Comma-separated scorers to re-run; the rest are carried."
    ),
    router_url: str | None = typer.Option(None, "--router", help="GraphHopper base URL."),
    region: str | None = typer.Option(None, "--region", help="Region whose graph to route on."),
    fixtures: Path | None = typer.Option(None, "--fixtures", help="Layer/raster directory."),
    cache_path: Path | None = typer.Option(None, "--cache", help=CACHE_HELP),
    offline: bool = typer.Option(False, "--offline", help="Fail on a cache miss."),
    out: Path | None = typer.Option(None, "--out", help=_OUT),
) -> None:
    """Draw the line again through the request as it now stands, and re-score it.

    This is how `via` and `avoid` take effect, and it is a whole re-route rather than a patch
    because `RoutingPolicy` is frozen and resolved once - persisted so that an edit in
    another process cannot compute a different one. Adding an avoid area to the policy the
    first half of a line was already drawn without would cost the invariant and buy a line
    that is half one thing and half another.
    """
    from longrun.core.data.cache import CacheMiss
    from longrun.core.models.context import Budget
    from longrun.core.plan.edits import carrier, keep_locks, redraw, told_of
    from longrun.core.routing.base import NoRouteError, RouterUnavailable
    from longrun.core.routing.cached import CachedRouter, stood_in
    from longrun.core.routing.custom_model import drawn_again
    from longrun.core.routing.graphhopper import GraphHopperRouter
    from longrun.core.routing.hills import CheckedHills
    from longrun.planning import map_for_names
    from longrun.regions.routers import explain, resolve
    from longrun.runtime import PLAN_LATENCY_BUDGET_S, runners_cache

    out = out_for_a_plan(out)
    plan = _load(plan_path)
    if plan.request.start is None or plan.request.end is None:
        typer.echo(f"error: {OWN_LINE}. Replace a stretch of it instead:", err=True)
        typer.echo(f"   {_CHOOSE.format(plan=plan_path)}", err=True)
        typer.echo(
            "or have it repaired: it is taken by the points and off the areas you added, where "
            "there is a way, and the rest is kept:",
            err=True,
        )
        typer.echo(f"   longrun repair {plan_path} --out DIR", err=True)
        raise typer.Exit(code=2)

    waypoints = [plan.request.start, *plan.request.via, plan.request.end]
    drawn = drawn_again(plan.manifest.drawn_with, plan.profile)
    if plan.manifest.drawn_with is None:
        # Repair mode, or a plan stored before M24: nothing recorded a vector, so the line is
        # drawn with none, and the stored plan now says so rather than "nobody routed this".
        typer.echo(f"this plan records no vector (repair mode, or stored before M24): {drawn.text}")
    else:
        typer.echo(f"drawing with the plan's own vector: {drawn.text}")
    plan = plan.model_copy(
        update={"manifest": plan.manifest.model_copy(update={"drawn_with": drawn})}
    )
    root, offline_too = data_dir(fixtures), offline or offline_from_env()
    with runners_cache(cache_path, offline=offline_too, root=root) as cache:
        budget = Budget(latency_budget_s=PLAN_LATENCY_BUDGET_S)
        chosen = resolve(waypoints, region=region, explicit=router_url)
        router = CachedRouter(
            GraphHopperRouter(chosen.url),
            cache,
            budget,
            graph=plan.manifest.snapshot.graph_identity,
        )
        typer.echo(f"routing {len(waypoints)} point(s) through {chosen.note}")
        try:
            checked = CheckedHills(router, drawn, plan.profile)
            with map_for_names(
                plan, root=root, cache=cache, budget=budget, offline=offline_too
            ) as ctx:
                # A scratchpad is what `redraw` reads, and the one this builds is a carrier
                # rather than the loop's own state: the policy is the plan's own, so the new line
                # is drawn with the costing model the old one was, off the streets it named, plus
                # whatever areas the request has grown since.
                pad = carrier(plan, ctx)
                line = redraw(pad, checked, ctx=ctx)
                # A place it named is an area now, for the next line to be held to.
                plan = plan.model_copy(update={"request": pad.request})
        except (RouterUnavailable, NoRouteError, NotAnEdit) as exc:
            if not isinstance(exc, NotAnEdit):
                explain(exc, chosen)
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(code=3) from exc
        except CacheMiss as exc:
            typer.echo(f"error: {NOT_DRAWN_BEFORE if exc.own else exc}", err=True)
            raise typer.Exit(code=5) from exc

    if held := stood_in(budget):
        typer.echo(held)
    settled = checked.settled(drawn)
    if settled != drawn:
        typer.echo(f"drawn with {settled.text}")
        plan = plan.model_copy(
            update={"manifest": plan.manifest.model_copy(update={"drawn_with": settled})}
        )
    plan = told_of(keep_locks(plan, pad, line), budget.looked_up)
    # What was read as another, or not kept, is a warning on the plan, and printed with them.
    for note in told_apart(pad.policy.notes)[1]:
        typer.echo(note)
    typer.echo(f"redrew {plan.route.length_m / 1000:.2f} -> {line.length_m / 1000:.2f} km")
    _rescore(
        plan,
        line,
        plan_path,
        date,
        start,
        only,
        fixtures,
        cache_path,
        offline,
        out,
        region=region,
        router_url=router_url,
        policy=pad.policy,
    )


#: Offline, a redraw is a new question to the router, whose answer no plan had to ask for.
NOT_DRAWN_BEFORE = (
    "offline, and this cache has no line drawn for this plan as it is now. Redraw it once without "
    "--offline, with the same --cache if one was named"
)


def _rescore(
    stored: Plan,
    line: Any,
    plan_path: Path,
    date: datetime | None,
    start: str | None,
    only: str | None,
    fixtures: Path | None,
    cache_path: Path | None,
    offline: bool,
    out: Path | None,
    *,
    region: str | None = None,
    router_url: str | None = None,
    policy: RoutingPolicy | None = None,
) -> None:
    """Score the edited line against the stored plan, and say what the carry cost.

    Shared by `choose` and `reroute` because they differ only in where the new line came
    from. The stored plan's own date stands in when none is given: an edit asks "what is
    this line now", not "what will it be in March", and silently moving the date would
    change every time-dependent answer under cover of a geometry change.
    """
    from longrun.regions.routers import router_along

    start_at = _start_at(stored, date, start)
    wanted = _wanted(only)
    if wanted is not None and only is not None:
        asked = {name.strip() for name in only.split(",") if name.strip()}
        if added := sorted(wanted - asked):
            typer.echo(f"also re-scoring {', '.join(added)}, which a requested scorer reads")

    with open_context(
        route=line,
        root=data_dir(fixtures),
        snapshot=stored.manifest.snapshot,
        start_at=start_at,
        profile=stored.profile,
        offline=offline or offline_from_env(),
        cache_path=cache_path,
        utc_offset=stored.request.utc_offset_hours,
        start_window=stored.request.start_window,
        latency_budget_s=RESCORE_LATENCY_BUDGET_S,
    ) as ctx:
        router = router_along(
            line,
            ctx,
            graph=stored.manifest.snapshot.graph_identity,
            region=region,
            explicit=router_url,
        )
        rescored = rescore_plan(
            stored,
            ctx,
            start_at=start_at,
            route=line,
            only=wanted,
            router=router,
            policy=policy,
        )

    destination = out or plan_path
    try:
        store_rescored(rescored, destination)
    except OutOfTime as exc:
        # Before the changes and in place of them: they are of a plan that was not kept.
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    changed = rescored.delta.lines()
    for report in changed:
        typer.echo(report)
    say_warnings(rescored.plan, said=changed)
    typer.echo(f"wrote {destination}")
    if out and out.name == "plan.json":
        (out.parent / "sheet.md").write_text(render_markdown(rescored.plan), encoding="utf-8")


def _start_at(stored: Plan, date: datetime | None, start: str | None) -> datetime:
    """The hour to re-score at. The rule is `edits.scored_at`; this only parses `--start`.

    Moved into `core/` in M12: the API grew the same five gestures, and a CLI and a handler
    that each chose their own hour would score the same edit differently.
    """
    day = date.date() if date is not None else None
    if start is None:
        return scored_at(stored, on=day)
    try:
        hour, _, minute = start.partition(":")
        return scored_at(stored, on=day, at=time_type(int(hour), int(minute or 0)))
    except ValueError as exc:
        typer.echo(f"error: could not read --start {start!r}; expected HH:MM", err=True)
        raise typer.Exit(code=2) from exc


def _wanted(only: str | None) -> set[str] | None:
    """The scorers to re-run, closed over what they read - or None for every one of them.

    Widened here rather than inside `run_scorers`, so the widening can be *reported*: it
    refuses an unclosed set precisely so that a caller with a terminal says what it added.
    """
    if not only:
        return None
    requested = {name.strip() for name in only.split(",") if name.strip()}
    try:
        wanted = closure(requested)
    except (StalePrior, UnknownScorer) as exc:  # pragma: no cover - closure does not raise
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    if unknown := sorted(wanted - set(SCORERS)):
        typer.echo(f"error: no scorer answers to {unknown}", err=True)
        raise typer.Exit(code=2)
    return set(wanted)


def register(app: typer.Typer) -> None:
    app.add_typer(edit)


__all__ = ["edit", "register"]
