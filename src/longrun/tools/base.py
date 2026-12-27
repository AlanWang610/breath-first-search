"""What every tool needs: where the data is, and how to open a context around a route.

Scope 4.1 calls these "stateless, Pydantic-schema'd tools". Stateless means per call: a
tool is handed a route and a date and opens its own context, so two calls share nothing
and the server holds no plan between them. What it does *not* mean is configuration-free -
where the fixtures are and which cassette to replay are properties of the process, not of
the question, and passing them on every call would put them in every schema.

Every tool returns a mapping rather than raising. A missing layer, an absent adapter or a
cassette with no answer is a *reason* in the result, which is scope 3.6's rule applied to
the one surface where a caller is a program rather than a person - and a program reading a
stack trace learns less than one reading `{"checked": false, "reason": ...}`.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from datetime import time as time_type
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from longrun.core.data.where import data_dir
from longrun.core.models.plan import SnapshotPins

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import LatLon, Route, RoutePoint, Segment
    from longrun.core.models.measurement import ScorerResult
    from longrun.core.models.request import TimeWindow
    from longrun.core.pacing.model import ETAVector
    from longrun.regions.routers import Resolved


@dataclass(frozen=True)
class ToolSettings:
    """One per server process, read at start-up from the environment."""

    root: Path = field(default_factory=data_dir)
    cache_path: Path | None = None
    offline: bool = False
    snapshot: SnapshotPins = field(default_factory=SnapshotPins)
    #: The one router every request goes to, given by hand (`serve --router`). Without it each
    #: route goes to its own region's, as a plan's does; the environment's is read there, below
    #: the registry, so one set for the first region does not draw every other city's routes.
    router_url: str | None = None

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> ToolSettings:
        """Read at call time, never at import - `conftest._clear_longrun_env`'s rule."""
        from longrun.core.data.cache import cache_path_from_env, offline_from_env

        source = os.environ if env is None else env
        cache = cache_path_from_env(source)
        return cls(
            root=data_dir(env=source),
            cache_path=Path(cache) if isinstance(cache, Path) else None,
            offline=offline_from_env(source),
        )


#: The call that is being answered, which the server sets: how a tool says where it has got to.
CALL: ContextVar[Any] = ContextVar("call", default=None)

#: How long a client may take over one line of progress before it is told no more of them.
TAKEN_WITHIN_S = 1.0


def reporting(said: list[str]) -> Callable[[str], None]:
    """A `report` that keeps each line in `said` and sends it on as MCP progress (scope 4.4).

    For a tool that takes minutes. It stays synchronous (`tools.server`), so the line goes from
    its thread to the loop. `mcp` sends nothing to a client that gave no token. One that has gone
    away, or does not read, is told no more, and the plan goes on: it is written where it was
    asked for, whoever still listens.
    """
    import anyio
    from anyio import from_thread

    call = CALL.get()

    async def send(line: str) -> None:
        with anyio.fail_after(TAKEN_WITHIN_S):
            await call.report_progress(len(said), message=line)

    def report(line: str) -> None:
        nonlocal call
        said.append(line)
        if call is None:
            return
        try:
            from_thread.run(send, line)
        except Exception:  # noqa: BLE001 - whatever is wrong is the listener's, not the plan's
            call = None

    return report


def read_route(gpx_path: str) -> Route:
    """`import_route` (scope 7.8), which is `gpx_read` under the name the scope gives it."""
    from longrun.core.geo.gpx import gpx_read

    path = Path(gpx_path)
    return gpx_read(path, route_id=path.stem)


def ends_of(line: Route) -> list[RoutePoint]:
    """What a line is placed in a region by."""
    return [line.points[0], line.points[-1]]


def router_for(settings: ToolSettings, points: Sequence[LatLon | RoutePoint]) -> Any:
    """The router whose graph these points are on, found the way a plan finds it."""
    from longrun.core.routing.graphhopper import GraphHopperRouter

    return GraphHopperRouter(_chosen(settings, points).url)


def refusal(
    name: str, exc: Exception, settings: ToolSettings, points: Sequence[LatLon | RoutePoint]
) -> dict[str, Any]:
    """A routing failure as a tool's reason, with what a plan is told would help."""
    from longrun.core.routing.base import RoutingError
    from longrun.regions.routers import explain

    if isinstance(exc, RoutingError):
        explain(exc, _chosen(settings, points))
    return unavailable(name, f"{type(exc).__name__}: {exc}")


def what_helps(settings: ToolSettings, points: Sequence[LatLon | RoutePoint]) -> list[str]:
    """What would get this ground a router of its own, for an answer that lacks one."""
    hint = _chosen(settings, points).hint
    return [hint[0].upper() + hint[1:]] if hint else []


def _chosen(settings: ToolSettings, points: Sequence[LatLon | RoutePoint]) -> Resolved:
    from longrun.core.models.geometry import LatLon
    from longrun.regions.routers import resolve

    asked = [LatLon(lat=p.lat, lon=p.lon) for p in points]
    return resolve(asked, explicit=settings.router_url)


def start_of(date: str, start: str | None = None) -> datetime:
    """That day at `start`, or at the hour the runner usually starts, as `plan` has it."""
    if not start:
        from longrun.core.pacing.curves import start_or_usual
        from longrun.planning import DEFAULT_START

        start, _ = start_or_usual(None, _profile().pacing.value, DEFAULT_START)
    hour, _, minute = start.partition(":")
    return datetime.combine(
        datetime.strptime(date, "%Y-%m-%d").date(), time_type(int(hour), int(minute or 0))
    )


@contextmanager
def scoring_context(
    settings: ToolSettings,
    route: Route,
    start_at: datetime,
    *,
    window: TimeWindow | None = None,
) -> Iterator[ScorerContext]:
    """The same context `repair` and the loop score against, opened for one call."""
    from longrun.runtime import open_context

    with open_context(
        route=route,
        root=settings.root,
        snapshot=settings.snapshot,
        start_at=start_at,
        profile=_profile(),
        offline=settings.offline,
        cache_path=settings.cache_path,
        start_window=window,
    ) as ctx:
        yield ctx


def paced(route: Route, ctx: ScorerContext, start_at: datetime) -> ETAVector:
    """When the run gets to each point of a GPX, as a plan of the same line has it.

    Matched to its ways first: the surface, and which signals are the runner's to wait at, are
    read by way, and without them the same line had another finish.
    """
    from longrun.core.geo.dem import sample_elevation
    from longrun.core.geo.segments import segment_route
    from longrun.core.pacing.on_route import pace_route
    from longrun.core.plan.pipeline import match_ways

    match = match_ways(route, ctx)
    segments = segment_route(route, way_ids=match.way_ids if match else None)
    return pace_route(route, segments, ctx, start_at, sample_elevation(route, ctx.rasters))


def _profile() -> Any:
    from longrun.core.preferences.remarks import profile_in_use

    return profile_in_use()


def score_with(
    settings: ToolSettings,
    scorer: str,
    gpx_path: str,
    date: str,
    start: str | None,
    *,
    window: TimeWindow | None = None,
) -> Any:
    """Run one scorer over one route and return its result as a mapping.

    The scorer list lives in `core/scorers/registry.py`, which M5.1 moved out of `cli/` for
    exactly this: the tool layer and the agent loop need the same list and may not import
    a CLI command.

    That scorer and what it reads, and no other: the four of scope 7.2 on a 99 km line took six
    minutes, most of it the shade of a run nobody had asked the shade of.
    """
    from longrun.core.plan.pipeline import score_once
    from longrun.core.plan.unverified import sentences, unverified
    from longrun.core.scorers.registry import SCORERS, closure, load_scorer
    from longrun.regions.routers import covering
    from longrun.runtime import is_replay

    module_path = SCORERS.get(scorer)
    if module_path is None:
        return unavailable(scorer, f"no scorer named {scorer!r}")
    if load_scorer(module_path) is None:  # pragma: no cover - every listed scorer imports
        return unavailable(scorer, "scorer not implemented yet")

    route = read_route(gpx_path)
    start_at = start_of(date, start)
    with scoring_context(settings, route, start_at, window=window) as ctx:
        if scorer == "crew_points" and not is_replay(settings.root, settings.offline):
            # There is no plan here to have had a router, and the drives are half of the question.
            graph = settings.snapshot.graph_identity
            ctx.router = covering(route, ctx, graph=graph, explicit=settings.router_url)
        scored = score_once(
            route, _request(route, start_at), ctx, start_at=start_at, only=closure([scorer])
        )
    result = next((r for r in scored.results if r.name == scorer), None)
    if result is None:  # pragma: no cover
        return unavailable(scorer, "the pass produced no result for this scorer")
    doubts = sentences(unverified([result], scored.segments))
    # Scope 7: "per-segment measurements plus a `worst` list". First, since the measurements of a
    # long line are more than a client reads.
    answer: dict[str, Any] = {
        "name": result.name,
        "start_at": start_at.isoformat(),
        "worst": worst_of(result, scored.segments),
        **result.model_dump(mode="json"),
    }
    if doubts:
        answer["unverified"] = doubts
    if notes := ctx.budget.degradation:
        # Why there is no map to have measured by, which no reason above can say.
        answer["notes"] = list(notes)
    return answer


def worst_of(result: ScorerResult, segments: Sequence[Segment]) -> list[dict[str, Any]]:
    """The flags to read first, each with the kilometre it is at."""
    begins = {segment.id: segment.cum_start_m for segment in segments}
    return [
        {
            "km": round(begins[flag.segment_id] / 1000.0, 2) if flag.segment_id in begins else None,
            **flag.model_dump(mode="json"),
        }
        for flag in result.worst()
    ]


def _request(route: Route, start_at: datetime) -> Any:
    from longrun.core.models.request import PlanRequest

    return PlanRequest(mode="repair", date=start_at.date(), start_time=start_at.time())


def register_scorers(server: Any, settings: ToolSettings, mapping: dict[str, str]) -> None:
    """Register one tool per scorer, so a group module is a declaration.

    Every scope 7.2/7.4/7.5/7.6/7.7 tool has the same shape - a route, a date, a start
    time, a `ScorerResult` back - so writing eight near-identical closures by hand would
    be eight places for them to drift.
    """
    for tool_name, scorer in mapping.items():
        _register_one(server, settings, tool_name, scorer)


def _register_one(server: Any, settings: ToolSettings, tool_name: str, scorer: str) -> None:
    @server.tool(
        name=tool_name,
        description=(
            f"Scope 7: {scorer} over a GPX route. date is YYYY-MM-DD and start the hour, HH:MM."
        ),
    )
    def run(gpx_path: str, date: str, start: str | None = None) -> dict[str, Any]:
        return dict(score_with(settings, scorer, gpx_path, date, start))


#: What stands between a tool this build lacks and one that works.
#:
#: This replaced a `milestone` field, and the replacement is the fix rather than a rename.
#: Each absent tool used to name the milestone it would land in, and by the end of M7 four
#: of the six named a milestone that had already shipped without them - `cue_sheet` and
#: `place_notes` said "M6"; `pin_waypoint`, `imagery_tile` and `render` said "M7". Every MCP
#: client was being told a promise about *when* that had quietly become false, and the
#: roadmap had run out, so the next honest value would have been an "M8" that does not
#: exist. A promise of when rots the moment its date passes; a statement of *what blocks
#: it* does not, so that is what is recorded:
#:
#: * `decision` - needs a choice only a person can make (a tile provider, and the scope 14
#:   obligation that comes with it). Writing code will not unblock it.
#: * `work` - nothing stands in the way except building it.
#: * `data` - needs a source this build does not load.
Blocker = Literal["decision", "work", "data"]


def unavailable(name: str, reason: str, *, blocked_on: Blocker | None = None) -> dict[str, Any]:
    """A tool that cannot answer says so in the shape a tool that can would have used.

    The `NOT_YET_IMPLEMENTED` treatment M4 proved: a capability the scope names and this
    build does not have is reported by name, with the reason, rather than omitted from the
    tool list - because a caller cannot tell an absent tool from a tool that found nothing.

    `blocked_on` is left off for a tool that *does* exist and failed on this particular
    input, like `gpx_read` on a file that will not parse. That is a reason, not a gap.
    """
    out: dict[str, Any] = {"name": name, "checked": False, "reason": reason}
    if blocked_on:
        out["blocked_on"] = blocked_on
    return out


__all__ = [
    "Blocker",
    "ToolSettings",
    "paced",
    "read_route",
    "reporting",
    "register_scorers",
    "score_with",
    "scoring_context",
    "start_of",
    "unavailable",
]
