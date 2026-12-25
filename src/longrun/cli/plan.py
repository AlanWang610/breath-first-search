"""`longrun plan` — generate a route and score it (scope 6.1, 8.1, 10.1).

The other half of scope 6.1. Repair mode takes geometry from the user and never needs a
router; generate mode asks for a route between points and cannot work without one. From
the route onwards both are the same code — `repair.score_route` — because two entry points
that each scored a route their own way would drift, and the golden suite only watches one.

Three things this command deliberately does not do.

**It does not geocode.** Endpoints are `lat,lon`. A geocoder is a network dependency with
a licence and a rate limit, and putting one in the way of the first generated route would
make an M3 exit criterion depend on an M4-shaped decision. The agent (§8.1 step 1) is
where a place name becomes a coordinate.

**It does not iterate.** Scope 8.1's loop — score, arbitrate, reroute, re-score, up to five
rounds — is the agent's, in M5. What runs here is steps 2 through 5 once: route, segment,
score, verify. `--alternatives` asks the router for candidates and scores each, which is
the raw material step 6 needs and stops short of choosing between them.

**It does not shape a route to a target distance.** `--target-km` reaches the plan request,
so `gpx_verify` check 7 measures against it and reports the shortfall; what it does not do
is search for a loop of that length. Scope 8.1 step 4 is a routing search, and building one
before the arbitration that would steer it is building it blind.
"""

from __future__ import annotations

from datetime import datetime
from datetime import time as time_type
from pathlib import Path
from typing import Any

import typer

from longrun.agent.loop import MAX_ROUNDS
from longrun.cli.repair import _gpx_waypoints, score_route
from longrun.core.data.cache import CacheMiss, SqliteCache, cache_path_from_env, offline_from_env
from longrun.core.geo.gpx import gpx_write
from longrun.core.models.context import Budget
from longrun.core.models.geometry import LatLon
from longrun.core.models.plan import SnapshotPins
from longrun.core.models.request import PlanRequest, TimeWindow
from longrun.core.pacing.curves import start_or_usual
from longrun.core.preferences.standing import standing_for
from longrun.core.preferences.store import load_profile
from longrun.core.routing.avoid import area_from_polygon
from longrun.core.routing.base import NoRouteError, RouterUnavailable
from longrun.core.routing.cached import CachedRouter
from longrun.core.routing.custom_model import costing, drawn_with, with_hills
from longrun.core.routing.hills import CheckedHills
from longrun.runtime import PLAN_LATENCY_BUDGET_S

#: The hour a plan is paced and scored at when nothing names one.
DEFAULT_START = "07:00"


def _point(text: str, label: str) -> LatLon:
    try:
        lat, _, lon = text.partition(",")
        return LatLon(lat=float(lat), lon=float(lon))
    except (TypeError, ValueError) as exc:
        typer.echo(f"error: could not read --{label} {text!r}; expected lat,lon", err=True)
        raise typer.Exit(code=2) from exc


def plan(
    request_file: Path | None = typer.Argument(
        None, help="Request YAML (scope 10.1). Its keys stand in for the options below."
    ),
    start_point: str | None = typer.Option(None, "--from", help="Origin as lat,lon."),
    end_point: str | None = typer.Option(None, "--to", help="Destination as lat,lon."),
    via: list[str] = typer.Option([], "--via", help="Intermediate point, repeatable."),
    date: datetime | None = typer.Option(None, "--date", formats=["%Y-%m-%d"], help="Run date."),
    start: str | None = typer.Option(
        None, "--start", help=f"Start time, HH:MM. Default: your usual start, or {DEFAULT_START}."
    ),
    start_window: str | None = typer.Option(
        None,
        "--start-window",
        help="Acceptable start times as HH:MM-HH:MM, swept by start_time_optimizer.",
    ),
    target_km: float | None = typer.Option(None, "--target-km", help="Target distance."),
    avoid_high_stress: bool = typer.Option(
        False, "--avoid-high-stress", help="Down-weight LTS 3 and 4 ways in the router."
    ),
    neutral: bool = typer.Option(
        False,
        "--neutral",
        help="Draw with stock foot_priority, even if your profile holds a fitted vector.",
    ),
    avoid_name: list[str] = typer.Option(
        [], "--avoid-name", help="A way or place to stay off, by name. Repeatable."
    ),
    avoid_polygon: list[Path] = typer.Option(
        [], "--avoid-polygon", help="GeoJSON polygon to stay out of. Repeatable."
    ),
    alternatives: int = typer.Option(
        0, "--alternatives", help="Also score N router alternatives between the same ends."
    ),
    rounds: int = typer.Option(
        MAX_ROUNDS, "--rounds", help="Scope 8.1 step 6's cap. 0 scores the route once."
    ),
    router_url: str | None = typer.Option(None, "--router", help="GraphHopper base URL."),
    region: str | None = typer.Option(
        None, "--region", help="Region whose graph to route on. Default: from the waypoints."
    ),
    profile_path: Path | None = typer.Option(None, "--profile", help="Preference profile YAML."),
    no_standing: bool = typer.Option(
        False,
        "--no-standing",
        help="Leave out the raised floors, notes and known roads kept beside the profile.",
    ),
    fixtures: Path | None = typer.Option(None, "--fixtures", help="Layer/raster directory."),
    snapshot_path: Path | None = typer.Option(None, "--snapshot", help="Data-snapshot pins."),
    out: Path | None = typer.Option(None, "--out", help="Directory for outputs."),
    offline: bool = typer.Option(False, "--offline", help="Fail on a cache miss."),
    cache_path: Path | None = typer.Option(None, "--cache", help="Cache/cassette file."),
    remote_rasters: bool = typer.Option(
        False, "--remote-rasters", help="Read 3DEP and canopy over the network."
    ),
    utc_offset: float | None = typer.Option(None, "--utc-offset", help="Hours from UTC."),
    say: str | None = typer.Option(
        None,
        "--say",
        help="The request in words (scope 1). Needs a model or a recorded reading.",
    ),
    today: datetime | None = typer.Option(
        None,
        "--today",
        formats=["%Y-%m-%d"],
        help="The day --say's relative words ('Saturday') are read against. Default: today.",
    ),
) -> None:
    """Route between points and score the result through the scope 8.1 loop."""
    from longrun.core.routing.graphhopper import GraphHopperRouter
    from longrun.regions.routers import resolve

    if request_file is not None:
        try:
            asked = _read_request(request_file)
        except (OSError, ValueError) as exc:
            typer.echo(f"error: could not read {request_file}: {exc}", err=True)
            raise typer.Exit(code=2) from exc
        start_point = start_point or asked.get("from")
        end_point = end_point or asked.get("to")
        via = via or [str(v) for v in asked.get("via", [])]
        date = date or _as_datetime(asked.get("date"))
        start = start or asked.get("start")
        target_km = target_km if target_km is not None else asked.get("target_km")
        utc_offset = utc_offset if utc_offset is not None else asked.get("utc_offset_hours")
        start_window = start_window or asked.get("start_window")
        avoid_name = avoid_name or [str(name) for name in asked.get("avoid_names", [])]
        avoid_polygon = avoid_polygon or [Path(p) for p in asked.get("avoid_polygons", [])]
        say = say or asked.get("say")
        today = today or _as_datetime(asked.get("today"))

    # Either door turns no-miss mode on, as `repair` has always done and this had not:
    # golden and contract runs export the variable rather than passing the flag.
    offline = offline or offline_from_env()
    store = cache_path or cache_path_from_env()
    # Made here rather than beside the cache, because reading a sentence is part of the
    # plan: its model call and its lookups are charged to the plan's budget, and its time
    # to the plan's ~180 s (scope 6.4).
    budget = Budget(latency_budget_s=PLAN_LATENCY_BUDGET_S)

    if say is not None:
        if start_point or end_point or via:
            typer.echo("error: give --say or --from/--to/--via, not both", err=True)
            raise typer.Exit(code=2)
        said = _read_say(
            say, today=(today or datetime.now()).date(), store=store, offline=offline, budget=budget
        )
        start_point = start_point or said.get("from")
        end_point = end_point or said.get("to")
        via = said.get("via", [])
        date = date or said.get("date")
        start = start or said.get("start")
        target_km = target_km if target_km is not None else said.get("target_km")
        avoid_name = avoid_name or said.get("avoid_names", [])

    if not start_point:
        typer.echo("error: give --from, or a request file with a `from` key", err=True)
        raise typer.Exit(code=2)
    if date is None:
        typer.echo("error: give --date, or a request file with a `date` key", err=True)
        raise typer.Exit(code=2)
    if neutral and avoid_high_stress:
        typer.echo(
            "error: --neutral and --avoid-high-stress ask for two vectors; give one", err=True
        )
        raise typer.Exit(code=2)

    waypoints = [_point(start_point, "from")]
    waypoints.extend(_point(text, "via") for text in via)
    if end_point:
        waypoints.append(_point(end_point, "to"))
    elif len(waypoints) > 1:
        # A route with vias and no destination is a loop back to the start, which is the
        # commonest long-run shape and the one a `--to` would be an odd way to express.
        waypoints.append(waypoints[0])
    else:
        typer.echo("error: give --to, or --via points to loop through", err=True)
        raise typer.Exit(code=2)

    # Filled in last, so a time somebody gave - `--start 07:00` included - is never mistaken
    # for one nobody did and overridden by the request file or the sentence.
    start, usual = start_or_usual(start, load_profile(profile_path).pacing.value, DEFAULT_START)
    if usual and start_window is None:
        typer.echo(usual)
    window = _window(start_window)
    areas = _avoid_areas(avoid_polygon)
    try:
        hour, _, minute = start.partition(":")
        start_at = datetime.combine(date.date(), time_type(int(hour), int(minute or 0)))
    except ValueError as exc:
        typer.echo(f"error: could not read --start {start!r}; expected HH:MM", err=True)
        raise typer.Exit(code=2) from exc
    if window is not None:
        # `PlanRequest` refuses a start time and a window together (scope 6.1 offers one or
        # the other), so the window's own earliest stands in as the hour this plan is paced
        # and scored at. Earliest rather than the midpoint, and said out loud rather than
        # picked quietly: it is a time the runner named, and the sweep is what reports what
        # the later ones look like.
        start_at = datetime.combine(date.date(), window.earliest)
        typer.echo(
            f"start window {window.earliest:%H:%M}-{window.latest:%H:%M}; "
            f"scoring at {window.earliest:%H:%M} and sweeping the rest"
        )

    snapshot = _snapshot(snapshot_path)

    # The cache is opened *before* the router, because the router is wrapped in it. Until
    # M5.4 nothing cached a route and nothing charged one to the budget, so scope 6.4's
    # 200-call cap counted forecasts and adapters and not the calls scope 8.1 step 6 makes
    # most of - and no golden could replay a reroute, which is the loop's whole subject.
    with SqliteCache(store, offline=offline) as cache:
        # M9: five regions, five graphs, five ports. Resolved from the waypoints unless
        # `--region` or `--router` says otherwise, and never guessed - a route whose ends fall
        # in two regions, or in none, falls back to the single-region default and says so,
        # because a line drawn on the wrong region's graph has real streets and a real
        # elevation profile and belongs to a different city.
        chosen = resolve(waypoints, region=region, explicit=router_url)
        engine = GraphHopperRouter(chosen.url)
        router = CachedRouter(
            engine,
            cache,
            budget,
            # A route is a function of the graph it was drawn on, and scope 13 rebuilds
            # that. Two graphs must not share a cache key.
            graph=snapshot.graph_identity,
        )
        if chosen.region and snapshot.region is None:
            snapshot.region = chosen.region
        # M6.1 made the six scope 7.1 parameters a vector; M24 lets a runner's own fit be it.
        # NEUTRAL unless their profile holds a vector they saved (`tune --save`, ADR 0051)
        # or a flag names one - ADR 0021 ships neutral, and risk R1 is the measurement
        # behind it. A neutral vector emits no model at all, so the request body, and
        # therefore every cache key, is what it was before any of this existed.
        profile = load_profile(profile_path)
        drawn = drawn_with(profile, neutral=neutral, avoid_high_stress=avoid_high_stress)
        typer.echo(f"routing {len(waypoints)} point(s) through {chosen.note}")

        try:
            drawn = with_hills(drawn, profile, router)
            typer.echo(f"drawn with {drawn.text}")
            checked = CheckedHills(router, drawn, profile)
            route = checked.route(waypoints, custom_model=costing(drawn, profile))
            if (settled := checked.settled(drawn)) != drawn:
                drawn = settled
                typer.echo(f"drawn with {drawn.text}")
            model = costing(drawn, profile)
        except RouterUnavailable as exc:
            # Distinct exits, because they need different things done about them: a missing
            # router is a service to start, and a missing route is a route to change.
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(code=3) from exc
        except NoRouteError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(code=4) from exc
        except CacheMiss as exc:
            # Offline and unrecorded. Its own exit code because it is neither of the above:
            # nothing is down and no route is impossible - this cassette does not hold the
            # answer, and the thing to do is record it.
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(code=5) from exc

        typer.echo(f"routed {route.length_m / 1000:.2f} km over {len(route.points)} point(s)")

        # The request carries the *asked-for* geometry, not the routed geometry:
        # `route_diff` and any later re-plan need to know what was requested, and `loop` is
        # what says a route ending where it started was meant to.
        request = PlanRequest(
            mode="generate",
            date=date.date(),
            start=waypoints[0],
            end=waypoints[-1],
            via=list(waypoints[1:-1]),
            loop=waypoints[0] == waypoints[-1],
            # One or the other, never both - and the window is the stronger statement:
            # a runner who gave one said they have not fixed an hour yet.
            start_time=None if window is not None else start_at.time(),
            start_window=window,
            target_distance_km=target_km,
            utc_offset_hours=utc_offset,
            # Scope 6.4's must-avoids, reaching the request for the first time from a
            # command in M12.3 - `PlanSubmission` grew the same two fields in the same
            # commit, because a parameter one surface has and the other does not is what
            # scope 3.9 forbids. `_policy` folds both into the frozen `RoutingPolicy`, so
            # an avoid given here shapes every line this plan draws; one added to a stored
            # plan afterwards shapes none of them, and `longrun edit avoid` says so.
            avoid_names=list(avoid_name),
            avoid_polygons=areas,
        )
        shared: dict[str, Any] = {
            "start_at": start_at,
            "profile": profile,
            "root": fixtures or Path("data"),
            "snapshot": snapshot,
            "offline": offline,
            "remote_rasters": remote_rasters,
            "utc_offset": utc_offset,
            "router": checked,
            "cache": cache,
            "budget": budget,
            # Every plan this command writes - the loop's, `--rounds 0`'s and each
            # alternative's - was drawn with the same model, so each sheet says the same.
            "drawn_with": drawn,
            "standing": standing_for(profile_path, leave_out=no_standing),
        }

        if rounds > 0:
            # The model goes with the loop, not into `shared`: `score_route` scores one pass
            # and never re-routes, so it has no use for it. Passing it to the opening
            # `router.route` and to nothing else is how `--avoid-high-stress` shaped the
            # first line and no reroute after it, for every plan between M5 and M8.
            _iterate(request, route, shared, rounds=rounds, out=out, custom_model=model)
        else:
            score_route(route, request, out=out, **shared)

        # `max_paths` is a total, not an extra: GraphHopper returns the primary path first,
        # and in generate mode the primary path *is* the route just drawn. Asking for one
        # more and skipping it is the difference between three alternatives and two plus a
        # duplicate, which this scored - and wrote to its own directory - on every run
        # until M5.4. And no request at all when none were asked for: `--alternatives 0`
        # used to build a body, post it, and slice the answer away.
        candidates = (
            checked.alternatives(route, None, k=alternatives + 1, custom_model=model)[1:]
            if alternatives > 0
            else []
        )
        shared["drawn_with"] = checked.settled(drawn)
        for index, candidate in enumerate(candidates[:alternatives]):
            # Scored, not compared. Scope 8.1 step 6 chooses between candidates and that is
            # arbitration's job with the agent driving it (M5.5); what this produces is the
            # raw material - a scored plan per candidate, in its own directory.
            typer.echo(f"alternative {index}: {candidate.length_m / 1000:.2f} km")
            score_route(
                candidate,
                request,
                out=(out / f"alt-{index}") if out else None,
                **shared,
            )


def _as_datetime(value: Any) -> datetime | None:
    """A request file's `date`, whatever YAML decided it was.

    `yaml.safe_load` returns a `date` for an unquoted 2026-09-15 and a `str` for a quoted
    one, and a golden route's `request.yaml` is hand-written - so both arrive.
    """
    from datetime import date as date_type

    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date_type):
        return datetime(value.year, value.month, value.day)
    return datetime.strptime(str(value), "%Y-%m-%d")


def _read_say(
    text: str, *, today: Any, store: Path | str, offline: bool, budget: Budget
) -> dict[str, Any]:
    """Scope 8.1 step 1 from the command line: a sentence becomes this command's options.

    Everything understood is printed before anything is routed, because a misread sentence
    produces a confident plan for the wrong run, and the runner is the only one who can see
    that it was misread. Anything the sentence said that no option holds is printed as not
    acted on, never dropped silently.
    """
    from longrun.agent.sentence import read_sentence

    with SqliteCache(store, offline=offline) as cache:
        reading = read_sentence(text, today=today, cache=cache, budget=budget)

    if reading.intent is None:
        typer.echo(f"error: could not read the sentence: {reading.reason}", err=True)
        raise typer.Exit(code=2)
    intent = reading.intent
    source = "recorded reading" if reading.recorded else "model"
    typer.echo(f"read ({source}): {text!r}")

    out: dict[str, Any] = {}
    for label, resolved in (("from", reading.start), ("to", reading.end)):
        if resolved is None:
            continue
        typer.echo(f"  {label}: {resolved.name!r} -> " + _describe(resolved))
        if resolved.point is not None:
            out[label] = f"{resolved.point.lat:.6f},{resolved.point.lon:.6f}"
    for resolved in reading.via:
        typer.echo(f"  via: {resolved.name!r} -> " + _describe(resolved))
        if resolved.point is not None:
            out.setdefault("via", []).append(f"{resolved.point.lat:.6f},{resolved.point.lon:.6f}")
    if reading.unresolved:
        names = ", ".join(repr(r.name) for r in reading.unresolved)
        typer.echo(
            f"error: could not place {names}; say it differently or give --from/--to", err=True
        )
        raise typer.Exit(code=2)
    if intent.loop and "to" not in out and "from" in out:
        out["to"] = out["from"]
        typer.echo("  a loop: it ends where it starts")

    if intent.date is not None:
        out["date"] = datetime(intent.date.year, intent.date.month, intent.date.day)
        typer.echo(f"  date: {intent.date.isoformat()}")
    if intent.start_time:
        out["start"] = intent.start_time
        typer.echo(f"  start: {intent.start_time}")
    if intent.target_km is not None:
        out["target_km"] = intent.target_km
        typer.echo(f"  target: {intent.target_km:g} km")
    if intent.avoid:
        out["avoid_names"] = list(intent.avoid)
        typer.echo(f"  avoid: {', '.join(intent.avoid)}")
    if intent.notes:
        typer.echo(f"  not acted on: {intent.notes}")
    return out


def _describe(resolved: Any) -> str:
    if resolved.point is None:
        return f"not placed ({resolved.note})"
    where = f"{resolved.point.lat:.5f},{resolved.point.lon:.5f}"
    named = f" ({resolved.place})" if resolved.place else ""
    caveat = f" - {resolved.note}" if resolved.note else ""
    return where + named + caveat


def _read_request(path: Path) -> dict[str, Any]:
    """Scope 10.1's `longrun plan request.yaml`, which the CLI has never accepted.

    The same three keys a golden route's `request.yaml` already carries, plus the two
    endpoints - so a generate-mode golden needs no second schema.
    """
    import yaml

    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError("a request file is a mapping")
    return raw


def _iterate(
    request: PlanRequest,
    route: Any,
    shared: dict[str, Any],
    *,
    rounds: int,
    out: Path | None,
    custom_model: dict[str, Any] | None = None,
) -> None:
    """Scope 8.1's loop, through the same pieces `repair` scores one pass with.

    The context is opened here rather than inside `score_route` because the loop scores
    several candidates per round against **one** budget and one cache - which is what
    M5.1 took `score_route` apart for.
    """
    from longrun.agent.loop import call_sites_from_env, plan_route
    from longrun.core.export.sheet_md import render_markdown
    from longrun.runtime import open_context

    with open_context(
        route=route,
        root=shared["root"],
        snapshot=shared["snapshot"],
        start_at=shared["start_at"],
        profile=shared["profile"],
        offline=shared["offline"],
        remote_rasters=shared["remote_rasters"],
        utc_offset=shared["utc_offset"],
        cache=shared["cache"],
        budget=shared["budget"],
        start_window=request.start_window,
        standing=shared["standing"],
    ) as ctx:
        outcome = plan_route(
            request,
            ctx,
            start_at=shared["start_at"],
            route=route,
            router=shared["router"],
            profile=shared["profile"],
            snapshot=shared["snapshot"],
            max_rounds=rounds,
            custom_model=custom_model,
            drawn_with=shared["drawn_with"],
            # Whatever the environment supports. With no key this is `NO_MODEL` and the
            # plan is identical apart from a terser close-call line (ADR 0015).
            sites=call_sites_from_env(shared["budget"]),
        )

    pad = outcome.scratchpad
    typer.echo(f"loop: {pad.round} round(s), status {pad.status}")

    if out:
        out.mkdir(parents=True, exist_ok=True)
        pad.save(out / "scratchpad.json")

    if outcome.plan is None:  # pragma: no cover - a failed route already exited
        typer.echo("error: no plan was produced", err=True)
        raise typer.Exit(code=4)

    sheet = render_markdown(
        outcome.plan,
        elevation=outcome.scored.elevation if outcome.scored else None,
        verify=outcome.scored.verify if outcome.scored else None,
    )
    if out:
        (out / "sheet.md").write_text(sheet, encoding="utf-8")
        (out / "plan.json").write_text(outcome.plan.model_dump_json(indent=2), encoding="utf-8")
        # Generate mode writes its own outputs rather than going through
        # `repair.score_route`, so the GPX has to be wired here too. Found by the golden
        # suite: `loop-bayarea` is the only generate-mode route and it was the only one
        # that wrote no course.
        gpx_write(
            outcome.plan.route,
            out / "course.gpx",
            waypoints=_gpx_waypoints(outcome.plan),
        )
        typer.echo(f"wrote {out / 'sheet.md'}, {out / 'plan.json'} and {out / 'course.gpx'}")
    else:
        typer.echo(sheet)


def _avoid_areas(paths: list[Path]) -> list[dict[str, Any]]:
    """Each `--avoid-polygon` file as an area the router will not enter (scope 6.4).

    Rounded at `AREA_PRECISION` and size-checked here, before anything is routed, for the
    reasons `avoid.area_from_polygon` gives: an unrounded coordinate poisons the routing
    cache key (M5.13), and an over-cap area closes the parallel streets a detour was going
    to use.

    An over-cap or unreadable polygon **stops the plan** rather than being dropped with a
    note, and that is the one place this differs from `avoid_names`. A name that will not
    geocode is a note because the runner gave prose and prose is ambiguous; a polygon is a
    shape they drew, there is nothing to be uncertain about, and routing through it after
    they asked otherwise is the outcome scope 6.4 rules out.
    """
    import json

    out: list[dict[str, Any]] = []
    for index, path in enumerate(paths):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            typer.echo(f"error: could not read {path}: {exc}", err=True)
            raise typer.Exit(code=2) from exc
        area, refusal = area_from_polygon(raw, area_id=f"avoid-{index}")
        if area is None:
            typer.echo(f"error: {path}: {refusal}", err=True)
            raise typer.Exit(code=2)
        out.append(area)
    return out


def _window(text: str | None) -> TimeWindow | None:
    """`HH:MM-HH:MM` as scope 6.1's start window, or None when nobody gave one.

    None rather than a whole-day default: "I have not fixed an hour" and "any hour" are
    different requests, and a scorer that could not tell them apart would sweep forty-eight
    candidates for a runner who simply named a time.
    """
    if not text:
        return None
    earliest, _, latest = str(text).partition("-")
    try:
        return TimeWindow(
            earliest=time_type.fromisoformat(earliest.strip()),
            latest=time_type.fromisoformat(latest.strip()),
        )
    except ValueError as exc:
        typer.echo(f"error: could not read --start-window {text!r}; expected HH:MM-HH:MM", err=True)
        raise typer.Exit(code=2) from exc


def _snapshot(path: Path | None) -> SnapshotPins:
    if path is None:
        return SnapshotPins()
    return SnapshotPins.model_validate_json(path.read_text(encoding="utf-8"))


def register(app: typer.Typer) -> None:
    app.command("plan")(plan)
