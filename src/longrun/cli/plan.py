"""`longrun plan` - generate a route and score it (scope 6.1, 8.1, 10.1).

The other half of scope 6.1. Repair mode takes geometry from the user and works without a
router; generate mode asks for a route between points and cannot. Everything after the
options are read is `longrun.planning`, which `longrun repair`, the MCP tools and the API run
too: what lives here is which option means what, and which exit code a failure gets.

Three ways to say what you want, and they add up: a sentence (`--say`), a request file, and
the options. An option beats the file, and the file beats the sentence.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import typer

from longrun.agent.loop import MAX_ROUNDS
from longrun.cli.repair import load_snapshot, write_outputs
from longrun.core.data.cache import CacheMiss, offline_from_env
from longrun.core.models.context import BudgetExceeded
from longrun.core.preferences.remarks import profile_in_use
from longrun.core.preferences.standing import standing_for
from longrun.core.preferences.store import load_profile
from longrun.core.routing.avoid import area_from_polygon
from longrun.core.routing.base import NoRouteError, RouterUnavailable
from longrun.planning import (
    DEFAULT_START,
    FIELDS,
    BadRequest,
    Places,
    Where,
    budget_for,
    build_request,
    parse_overrides,
    read_say,
    run_plan,
)
from longrun.runtime import runners_cache

#: Request-file keys that are not `build_request`'s: how to read the file, and how to run it.
#: `fixtures_from` belongs to the golden suite, whose requests are also run by hand.
FILE_ONLY = frozenset({"say", "today", "rounds", "minutes", "fixtures_from"})


def plan(
    request_file: Path | None = typer.Argument(
        None, help="Request YAML (scope 10.1). Its keys stand in for the options below."
    ),
    start_point: str | None = typer.Option(
        None, "--from", help="Origin: lat,lon, a place name, or stop:NAME for a transit stop."
    ),
    end_point: str | None = typer.Option(None, "--to", help="Destination, given the same way."),
    via: list[str] = typer.Option([], "--via", help="Intermediate point, repeatable."),
    loop: bool = typer.Option(
        False, "--loop", help="End where the run starts. Needs --target-km, or --via points."
    ),
    date: datetime | None = typer.Option(None, "--date", formats=["%Y-%m-%d"], help="Run date."),
    start: str | None = typer.Option(
        None, "--start", help=f"Start time, HH:MM. Default: your usual start, or {DEFAULT_START}."
    ),
    start_window: str | None = typer.Option(
        None,
        "--start-window",
        help="Acceptable start times as HH:MM-HH:MM, past midnight if need be; the best is chosen.",
    ),
    earliest_start: str | None = typer.Option(
        None, "--earliest-start", help="Do not start before HH:MM."
    ),
    arrive_by: str | None = typer.Option(
        None, "--arrive-by", help="Finish by HH:MM, or YYYY-MM-DDTHH:MM on another day."
    ),
    total_budget: str | None = typer.Option(
        None, "--total-budget", help="Longest the whole run may take, H:MM."
    ),
    target_km: str | None = typer.Option(
        None, "--target-km", help="Distance to aim for: 30, a range like 28-32, or 20mi."
    ),
    tolerance_pct: float | None = typer.Option(
        None,
        "--tolerance-pct",
        help="How far off the target is still on it, in percent. Default: 10.",
    ),
    overrides: list[str] = typer.Option(
        [], "--set", help="A preference for this run only, key=value, e.g. sun.hot=-1. Repeatable."
    ),
    avoid_high_stress: bool = typer.Option(
        False, "--avoid-high-stress", help="Down-weight LTS 3 and 4 ways in the router."
    ),
    neutral: bool = typer.Option(
        False,
        "--neutral",
        help="Draw without your fitted vector or hills. Stated surface and scenery still count.",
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
    rounds: int | None = typer.Option(
        None,
        "--rounds",
        min=0,
        help=f"Most stretches to reroute. 0 scores the route once. Default: {MAX_ROUNDS}.",
    ),
    minutes: float | None = typer.Option(
        None,
        "--minutes",
        help="How long the search for a better line may take, 1 to 10. A run of 80 km or more "
        "often needs 6. Default: 3.",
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
    """Route between points and improve and score the result (scope 8.1)."""
    try:
        filed = _read_request(request_file) if request_file is not None else {}
    except (OSError, ValueError) as exc:
        typer.echo(f"error: could not read {request_file}: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    if neutral and avoid_high_stress:
        _refuse("--neutral and --avoid-high-stress ask for two vectors; give one")

    options: dict[str, Any] = {
        "from": start_point,
        "to": end_point,
        "via": via,
        "loop": loop or None,
        "date": date,
        "start": start,
        "start_window": start_window,
        "earliest_start": earliest_start,
        "arrive_by": arrive_by,
        "total_budget": total_budget,
        "target_km": target_km,
        "tolerance_pct": tolerance_pct,
        "avoid_names": avoid_name,
        "avoid_polygons": _avoid_areas(
            avoid_polygon or [Path(p) for p in _paths(filed.get("avoid_polygons"))]
        ),
        "utc_offset_hours": utc_offset,
    }
    rounds = _rounds(rounds, filed.get("rounds"))
    say = say or filed.get("say")
    today = today or filed.get("today")
    asked_in_file = {k: v for k, v in filed.items() if k not in FILE_ONLY and k != "avoid_polygons"}

    # Either door turns no-miss mode on, as `repair` has always done and this had not:
    # golden and contract runs export the variable rather than passing the flag.
    offline = offline or offline_from_env()
    # Made here rather than beside the router, because reading a sentence and placing a name
    # are part of the plan: their calls are charged to the plan's budget and their time to
    # the plan's ~180 s (scope 6.4).
    try:
        budget = budget_for(filed.get("minutes") if minutes is None else minutes)
    except BadRequest as exc:
        _refuse(str(exc))

    with runners_cache(cache_path, offline=offline, root=fixtures or Path("data")) as cache:
        try:
            said: dict[str, Any] = {}
            settled: list[str] = []
            if say is not None:
                if any(_given(options, asked_in_file, key) for key in ("from", "to", "via")):
                    _refuse("give --say or --from/--to/--via, not both")
                said = read_say(
                    str(say),
                    today=_as_day(today),
                    cache=cache,
                    budget=budget,
                    report=typer.echo,
                    settled=settled,
                    region=region,
                )
            fields = _layered(said, asked_in_file, options)
            in_file = filed.get("overrides") or {}
            if not isinstance(in_file, dict):
                raise BadRequest(
                    f"could not read overrides {in_file!r}; expected `preference: value` pairs"
                )
            fields["overrides"] = {
                **said.get("overrides", {}),
                **in_file,
                **parse_overrides(overrides),
            }
            where = Where(
                root=fixtures or Path("data"),
                offline=offline,
                remote_rasters=remote_rasters,
                router_url=router_url,
                region=region,
                snapshot=load_snapshot(snapshot_path),
            )
            # With nobody's standing files, a runner's remarks are left out too.
            profile = (load_profile if no_standing else profile_in_use)(profile_path)
            ran = run_plan(
                build_request(
                    fields,
                    place=Places(where, cache, budget, typer.echo),
                    curves=profile.pacing.value,
                    settled=settled,
                ),
                where,
                cache=cache,
                budget=budget,
                profile=profile,
                rounds=rounds,
                neutral=neutral,
                avoid_high_stress=avoid_high_stress,
                standing=standing_for(profile_path, leave_out=no_standing),
                alternatives=alternatives,
                report=typer.echo,
            )
        except BadRequest as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(code=2) from exc
        # Distinct exits, because they need different things done about them: a missing
        # router is a service to start, a missing route is a route to change, and an
        # unrecorded answer is neither - nothing is down and no route is impossible, this
        # cassette does not hold it, and the thing to do is record it.
        except RouterUnavailable as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(code=3) from exc
        except NoRouteError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(code=4) from exc
        except CacheMiss as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(code=5) from exc
        except BudgetExceeded as exc:
            # Only before the first line: after it, a spent budget is a note on the sheet.
            typer.echo(f"error: no line was drawn before a limit was reached: {exc}", err=True)
            raise typer.Exit(code=6) from exc

    write_outputs(ran.outcome, out, rounds=rounds)
    for index, each in enumerate(ran.alternatives):
        assert each.plan is not None
        # Scored, not compared: the raw material, a scored plan per candidate.
        typer.echo(f"alternative {index}: {each.plan.route.length_m / 1000:.2f} km")
        write_outputs(each, (out / f"alt-{index}") if out else None, rounds=0)


def _given(options: dict[str, Any], filed: dict[str, Any], key: str) -> bool:
    return bool(options.get(key) or filed.get(key))


#: Answers to one question: giving any of them by a stronger door sets the others aside, so
#: `--start 08:00` over a file's window is a start time and not a contradiction.
_ONE_QUESTION = ({"start", "start_window"}, {"to", "loop"}, {"target_km", "tolerance_pct"})


def _layered(*sources: dict[str, Any]) -> dict[str, Any]:
    """The weakest source first; each later one replaces what it answers.

    A time somebody gave - `--start 07:00` included - is never mistaken for one nobody did,
    because the default is filled in after this and not before (Codex on #29).
    """
    out: dict[str, Any] = {}
    for source in sources:
        given = {k: v for k, v in source.items() if v not in (None, "", [], {})}
        for group in _ONE_QUESTION:
            if group & set(given):
                out = {k: v for k, v in out.items() if k not in group}
        out.update(given)
    return out


def _as_day(value: Any) -> Any:
    from datetime import date as date_type

    if value is None:
        return datetime.now().date()
    if isinstance(value, datetime):
        return value.date()
    return value if isinstance(value, date_type) else date_type.fromisoformat(str(value))


def _refuse(message: str) -> None:
    typer.echo(f"error: {message}", err=True)
    raise typer.Exit(code=2)


def _read_request(path: Path) -> dict[str, Any]:
    """Scope 10.1's `longrun plan request.yaml`: the options, under `build_request`'s names."""
    import yaml

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"not YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("a request file is a mapping")
    unknown = sorted(str(key) for key in set(raw) - FIELDS - FILE_ONLY)
    if unknown:
        # Whatever it holds: an empty value is no answer, and a name nobody reads is a typo.
        known = ", ".join(sorted(FIELDS | FILE_ONLY - {"fixtures_from"}))
        raise ValueError(f"unknown key(s) {', '.join(unknown)}; known: {known}")
    return raw


def _rounds(option: int | None, filed: Any) -> int:
    if option is not None:
        return option
    if filed is None:
        return MAX_ROUNDS
    if isinstance(filed, bool) or not isinstance(filed, int) or filed < 0:
        _refuse(f"could not read rounds {filed!r}; expected a whole number, 0 or more")
    return int(filed)


def _paths(value: Any) -> list[str]:
    """`avoid_polygons` in a request file: files, or one file."""
    items = value if isinstance(value, list) else [] if value is None else [value]
    if not all(isinstance(item, str) for item in items):
        _refuse(f"could not read avoid_polygons {value!r}; expected GeoJSON file names")
    return items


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


def register(app: typer.Typer) -> None:
    app.command("plan")(plan)
