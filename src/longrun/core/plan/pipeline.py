"""One scoring pass over one route - scope 8.1 steps 4, 5 and 9, and nothing else.

Extracted from `cli/repair.py::score_route` in M5.1, because scope 8.1 step 6 scores a
candidate route repeatedly against one open context and the CLI scores one route once.
Before this both were the same function, and that function also built the context, rendered
the sheet and wrote files - so the loop could not reuse it without inheriting a `typer.echo`
and a fresh `Budget` per candidate.

Two things stay out on purpose. **The context is passed in**, so nothing here reads the
environment or opens a connection; `longrun.runtime` owns that, above `core/`, because it
constructs an `AdapterRegistry` (ADR 0014). And **nothing here renders**: the sheet is
written by the caller, which is also where `typer` lives.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from itertools import groupby
from typing import TYPE_CHECKING, Any

from longrun.core.data.cache import CacheMiss
from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.frames import frame_tags
from longrun.core.geo.dem import elevation_profile, sample_elevation
from longrun.core.geo.followed import follow_a_way
from longrun.core.geo.matching import assign_way_ids
from longrun.core.geo.segments import corridor, segment_route
from longrun.core.models.context import Budget, ScorerContext, WorkedOut
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint, Segment
from longrun.core.models.measurement import ScorerResult
from longrun.core.models.plan import Manifest, Plan
from longrun.core.models.profile import PreferenceProfile
from longrun.core.models.request import PlanRequest
from longrun.core.models.routing import NOT_REQUESTED, CueSheet
from longrun.core.models.verification import VerifyReport
from longrun.core.models.waypoint import PlanWaypoint
from longrun.core.pacing.on_route import pace_route
from longrun.core.plan.arbitrate import residual_flags
from longrun.core.plan.constraints import start_of, time_constraint_result
from longrun.core.plan.metrics import PLAN_DETOUR_REASON, acceptance_metrics
from longrun.core.plan.opening import when_open
from longrun.core.plan.warnings import (
    by_ferry,
    clock_change,
    closed_first,
    explicit_warnings,
    no_turns,
    not_by_ferry,
    of_the_checks,
    told_apart,
)
from longrun.core.scorers.registry import NO_STAND_INS, run_late, run_scorers
from longrun.core.scorers.services import RESUPPLY_CATEGORIES
from longrun.core.verify.checks import gap_indices
from longrun.core.verify.runner import gpx_verify

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.plan.ways import RouteWays


@dataclass(frozen=True)
class ScoredRoute:
    """What one pass produced, before anyone decides what to do about it.

    `route` is returned rather than assumed to be the input: map matching answers with a
    *different* point list, and elevation is written onto the points from the terrain model
    (scope 7.1) rather than read from the GPX.

    `caveats` is carried here rather than left with the `ETAVector` because it is the only
    output of a pass that has nowhere else to go - `Plan` has no field for it, so today
    `longrun export` re-renders a stored plan without the scope 6.2 extrapolation warning.
    M5.2 moves it onto `Plan`; until then it at least survives the function boundary.

    `coverage` is per pass and not per context, for the reason `score_once` gives.
    """

    route: Route
    segments: list[Segment]
    results: list[ScorerResult]
    etas: list[datetime]
    elevation: Any = None
    verify: VerifyReport | None = None
    caveats: list[str] = field(default_factory=list)
    coverage: CoverageManifest = field(default_factory=CoverageManifest)
    #: Only the safety scorers were asked, because `enough` was known then (ADR 0129).
    cut: bool = False
    #: Its `registry.LATE` results are the line's it was weighed against (`score_late`).
    waiting: bool = False


def score_once(
    route: Route,
    request: PlanRequest,
    ctx: ScorerContext,
    *,
    start_at: datetime,
    router: Any = None,
    manifest: Manifest | None = None,
    original: Route | None = None,
    only: Collection[str] | None = None,
    carried: Sequence[ScorerResult] = (),
    carried_as_of: datetime | None = None,
    carried_route: Route | None = None,
    carried_segments: Sequence[Segment] | None = None,
    elevations: list[float | None] | None = None,
    ways: RouteWays | None = None,
    enough: Callable[[ScoredRoute], bool] | None = None,
    stand_ins: Mapping[str, ScorerResult] = NO_STAND_INS,
) -> ScoredRoute:
    """Score a route once against an open context.

    `original` is the line this one is being proposed *instead of*, and it is what makes
    scope 7.9's check 10 possible: a lock is intact when the new line has not moved inside
    it. `None` on a first pass, where there is nothing yet to have moved away from.

    `router` changes exactly one thing: where way ids come from. Repair mode has none and
    snaps geometrically (`core.geo.matching`); generate mode has the router that drew the
    route, so `POST /match` returns real `osm_way_id` values per edge - risk R4's finding,
    and what scope 6.2's accepted-road set is built from.

    **Coverage belongs to the pass, not to the context**, and that is what makes a context
    reusable across candidates. `CoverageManifest.record` is a bare append, so scoring four
    candidates against one shared manifest would put four copies of every entry into the
    block `expectation.digest` compares verbatim. It is also the wrong claim: a candidate
    that was scored and rejected is not what the sheet reports having checked.

    `only` / `carried` / `carried_as_of` make this a partial pass - see `run_scorers`, which
    is where the merge happens and why. `carried_route` / `carried_segments` say what line
    and what segmentation those stored results were measured against, and `run_scorers`
    refuses to carry anything without them: a `segment_id` is positional, so across a
    geometry edit a carried measurement's id is an index into a list that no longer exists
    (ADR 0032). A refresh passes the stored plan's own route and segments, and the pass keeps
    that cut, so nothing moves and nothing is dropped.

    `elevations` supplies the per-point terrain heights instead of reading the DEM. A refresh
    passes the stored route's, which is both the semantically right answer - terrain does not
    change between Tuesday and Friday - and the thing that makes `longrun refresh` runnable
    on a machine with no rasters. Without it `sample_elevation` returns all-`None` off-DEM and
    the pass writes that onto the route, so a refresh on such a machine would silently destroy
    the profile it was refreshing.

    `ways` says which way each segment is on, for a line that has been matched already: the
    stored plan's own answer on a refresh, and the router's laid on the edited line on an edit
    (`core.plan.ways`). It takes the place of both ways of finding out, and unlike `router` it
    leaves the geometry alone.

    `enough` is handed the line as the safety scorers and the checks have it. Every check reads
    those scorers and the line itself, so they are what they would be at the end. Where it says
    that this settles the line, nothing more is scored and the result is marked `cut`.
    `stand_ins` are `run_scorers`'s, and mark it `waiting`: `score_late` has the rest to do.
    """
    outer = ctx.coverage
    ctx.coverage = CoverageManifest()
    if router is not None:
        ctx.router = router
    external_before = len(getattr(ctx.cache, "calls", ()))
    try:
        scored = _score_pass(
            route,
            request,
            ctx,
            start_at=start_at,
            router=router,
            manifest=manifest,
            original=original,
            only=only,
            carried=carried,
            carried_as_of=carried_as_of,
            carried_route=carried_route,
            carried_segments=carried_segments,
            elevations=elevations,
            ways=ways,
            enough=enough,
            stand_ins=stand_ins,
        )
        if manifest is not None:
            # The cache logs every external call; the manifest wants the ones this pass
            # made. Taken by position rather than by clearing the log, because the cache
            # belongs to the plan and outlives the pass - scope 8.1 step 6 runs several.
            for call in list(getattr(ctx.cache, "calls", ()))[external_before:]:
                manifest.record(call)
            # After the calls: an old answer that was used is told by what is recorded of it.
            record_spend(manifest, ctx.budget)
        return replace(scored, coverage=ctx.coverage)
    finally:
        ctx.coverage = outer
        ctx.worked_out = None


def _score_pass(
    route: Route,
    request: PlanRequest,
    ctx: ScorerContext,
    *,
    start_at: datetime,
    router: Any,
    manifest: Manifest | None,
    original: Route | None = None,
    only: Collection[str] | None = None,
    carried: Sequence[ScorerResult] = (),
    carried_as_of: datetime | None = None,
    carried_route: Route | None = None,
    carried_segments: Sequence[Segment] | None = None,
    elevations: list[float | None] | None = None,
    ways: RouteWays | None = None,
    enough: Callable[[ScoredRoute], bool] | None = None,
    stand_ins: Mapping[str, ScorerResult] = NO_STAND_INS,
) -> ScoredRoute:
    """The pass itself, with `ctx.coverage` already scoped to it by `score_once`."""
    # Repair mode has no router by design (scope 6.1), so it snaps geometrically instead;
    # without that every way-tag scorer reads `unknown` for the whole route and the
    # commonest entry mode is the least useful.
    matched = (
        matched_way_ids(route, router, kept_only=ctx.from_own_cache and ctx.again_at is None)
        if router is not None and ways is None
        else None
    )
    snapped: list[float] | None
    if ways is not None:
        segments, snapped = ways.segments, ways.snapped_m
        ctx.coverage.record(ways.coverage)
    elif matched is not None:
        # The matcher returns the route **snapped to the graph**, which is a different
        # point list from the one it was given - 268 points for 228 in, on a route the same
        # router had just drawn. That snapped geometry is the answer, not a by-product: it
        # is the one that is provably on the network.
        route, way_ids = matched
        segments = segment_route(route, way_ids=way_ids)
        ctx.coverage.record(router_coverage(way_ids))
        # Zero for **every** point, including the ones with no way id. The matched geometry
        # is edge geometry: `/match` returns the path *through the graph*, so each of its
        # points lies on a way whether or not an `osm_way_id` detail range happened to
        # cover it - the ranges are half-open and leave gaps at junctions.
        snapped = [0.0] * len(route.points)
    else:
        match = match_ways(route, ctx)
        segments = segment_route(route, way_ids=match.way_ids if match else None)
        snapped = walkable_distances(route, ctx, match) if match is not None else None
        if match is not None:
            ctx.coverage.record(matching_coverage(match))

    # sample_elevation already returns all-None where the DEM has no coverage, which is
    # what "unknown elevation" looks like downstream (scope 12).
    #
    # A supplied vector replaces the read rather than filling gaps in it. Merging the two
    # would be the wrong rule for a first pass on a user's GPX, where scope 7.1 is explicit
    # that elevation comes from the terrain model and never from the file; the supplied
    # vector on a refresh is a terrain-model value already, so the two cases stay distinct.
    if elevations is not None and len(elevations) != len(route.points):
        raise ValueError(
            f"supplied {len(elevations)} elevations for a route of {len(route.points)} points"
        )
    if elevations is None:
        elevations = sample_elevation(route, ctx.rasters)
    elevation = elevation_profile(route, elevations)
    # Scope 7.1: elevation comes from the terrain model, never from the GPX. Writing it
    # onto the stored route makes that true of `plan.json` too, so a later `export` or
    # `route_diff` reads the same numbers this run scored - without the DEM.
    route = route.model_copy(
        update={
            "points": [
                point.model_copy(update={"ele_m": value})
                for point, value in zip(route.points, elevations, strict=True)
            ]
        }
    )

    # What the pacing and the scorers each ask of this line is worked out once.
    ctx.worked_out = WorkedOut(route)
    # The runner's curve, the unpaved stretches and the stops on the line (scope 7.3).
    eta_vector = pace_route(route, segments, ctx, start_at, elevations)

    def as_scored(results: list[ScorerResult], *, cut: bool = False) -> ScoredRoute:
        # Verification runs before the plan is assembled so the plan can carry its own report:
        # `plan.json` is the golden-test artifact and the scope 10.3 API contract, and a
        # verification the plan cannot report is one every later consumer has to recompute from
        # inputs it may no longer have.
        report = gpx_verify(
            route,
            request,
            segments=segments,
            results=results,
            etas=eta_vector.etas,
            elevations=elevations,
            snapped_distances_m=snapped,
            original=original,
        )
        return ScoredRoute(
            route=route,
            segments=segments,
            results=results,
            etas=eta_vector.etas,
            elevation=elevation,
            verify=report,
            caveats=list(eta_vector.caveats),
            cut=cut,
            waiting=bool(stand_ins) and not cut,
        )

    cut = False

    def settled(results: list[ScorerResult]) -> bool:
        nonlocal cut
        cut = enough is not None and enough(as_scored(results))
        return cut

    results = run_scorers(
        route,
        segments,
        ctx,
        eta_vector.etas,
        manifest,
        only=only,
        carried=carried,
        carried_as_of=carried_as_of,
        carried_route=carried_route,
        carried_segments=carried_segments,
        enough=None if enough is None else settled,
        stand_ins=stand_ins,
    )

    limits = time_constraint_result(request.time_constraints, eta_vector.etas, start_of(route))
    if limits is not None:
        results.append(limits)

    scored = as_scored(results, cut=cut)
    if manifest is not None:
        versions = getattr(ctx.features, "versions", None)
        if versions is not None:
            manifest.snapshot.adapter_versions.update(versions())
    return scored


def score_late(scored: ScoredRoute, ctx: ScorerContext, manifest: Manifest) -> ScoredRoute:
    """A line that is kept, with what `score_once` was spared of it."""
    outer, ctx.coverage = ctx.coverage, scored.coverage
    ctx.worked_out = WorkedOut(scored.route)
    try:
        results = run_late(
            scored.results, scored.route, scored.segments, ctx, scored.etas, manifest
        )
    finally:
        ctx.coverage, ctx.worked_out = outer, None
    return replace(scored, results=results, waiting=False)


#: Which scorer's copy of a duplicated waypoint to keep. `services_along` and
#: `resupply_schedule` read the same nodes layer with the same buffer, so every fountain
#: arrives twice; the resupply copy carries an ETA and whether the place is open at it, which
#: is strictly more for the same point. A priority table rather than "first wins", because
#: `SCORERS` is ordered by dependency and that order is free to change.
WAYPOINT_PRIORITY = ("resupply_schedule", "services_along", "bailouts", "crew_points")


def merge_waypoints(
    results: list[ScorerResult], start: datetime | None = None
) -> list[PlanWaypoint]:
    """Every scorer's waypoints, deduplicated and ordered along the route.

    Dedup is on `(kind, position, metre along the route)`, the position at six decimal places -
    about 11 cm, far finer than two scorers disagreeing and far coarser than float noise. The
    distance is in the key because a runner who passes one fountain at 10 km and again at
    70 km has two chances to drink, and a sheet that lists the first alone hides the second.
    So is what a signal is to be crossed for, since two roads can meet at one. Its label is given
    its kilometre here and nowhere earlier: an edit moves every distance after it.
    Sorting by `(cum_dist_m, kind, label)` is a total order for the same reason
    `ScorerResult.worst` has one: without it the list reorders between runs and anything
    counting it flaps.

    Water, a toilet or a shop that is shut when the run gets there is not among them. Only
    `services_along` has it then, which does not ask the hour, and a watch announced water at
    fountains that the plan's own figures held to be drained for the winter. `start` is when the
    run begins: what was shut for another start says nothing of this one.
    """
    rank = {name: index for index, name in enumerate(WAYPOINT_PRIORITY)}
    best: dict[tuple[str, float, float, int, str], PlanWaypoint] = {}

    def key_of(waypoint: PlanWaypoint) -> tuple[str, float, float, int, str]:
        return (
            waypoint.kind,
            round(waypoint.position.lat, 6),
            round(waypoint.position.lon, 6),
            round(waypoint.cum_dist_m),
            waypoint.label if waypoint.kind == "crossing" else "",
        )

    hours = next((r for r in results if r.name == "resupply_schedule"), None)
    asked = hours is not None and bool(hours.measurements) and hours.carried_from in (None, start)
    open_then = {key_of(each) for each in hours.waypoints} if hours is not None else set()
    for result in results:
        for waypoint in result.waypoints:
            key = key_of(waypoint)
            if (
                asked
                and result.name == "services_along"
                and waypoint.kind in RESUPPLY_CATEGORIES
                and key not in open_then
            ):
                continue
            held = best.get(key)
            if held is None or rank.get(waypoint.scorer, 99) < rank.get(held.scorer, 99):
                best[key] = waypoint
    return sorted(
        (_with_its_km(each) for each in best.values()),
        key=lambda w: (w.cum_dist_m, w.kind, w.label),
    )


def _with_its_km(waypoint: PlanWaypoint) -> PlanWaypoint:
    if waypoint.kind != "crossing":
        return waypoint
    label = f"{waypoint.label} at km {waypoint.cum_dist_m / 1000:.2f}"
    return waypoint.model_copy(update={"label": label})


def record_spend(manifest: Manifest, budget: Budget) -> None:
    """Scope 6.4: "budgets are recorded in the manifest", and what each was allowed.

    Called again by whatever spends after the last scoring pass - the cue sheet, the imagery
    spot-check - because the counters are totals and the last reading is the true one.
    """
    manifest.api_calls_used = budget.api_calls_used
    manifest.router_calls_used = budget.router_calls_used
    manifest.imagery_tiles_used = budget.imagery_tiles_used
    manifest.raster_windows_used = budget.raster_windows_used
    manifest.elapsed_s = round(budget.elapsed_s, 1)
    # Tier-4 searches and readings and the imagery spot-check each spend from a pool of their
    # own, and all of them are model calls the plan made.
    manifest.model_calls_used = (
        budget.model_calls_used
        + budget.extraction_calls_used
        + budget.search_calls_used
        + budget.searched_readings_used
        + budget.spot_checks_used
    )
    manifest.model_tokens_used = budget.model_tokens_used
    manifest.caps = {
        "api_calls": budget.api_calls_max,
        "router_calls": budget.router_calls_max,
        "imagery_tiles": budget.imagery_tiles_max,
        "model_calls": budget.model_calls_max
        + budget.extraction_calls_max
        + budget.search_calls_max
        + budget.searched_readings_max
        + budget.spot_checks_max,
        **({"seconds": budget.latency_budget_s} if budget.latency_budget_s else {}),
    }
    for note in (*budget.degradation, *_past_their_age(manifest)):
        if note not in manifest.degradation:
            manifest.degradation.append(note)


def _past_their_age(manifest: Manifest) -> list[str]:
    """A line for each service whose old answers this plan had to go by, with their date."""
    given: dict[str, list[str]] = {}
    for call in manifest.tool_calls:
        if call.as_of is not None:
            given.setdefault(call.tool, []).append(call.as_of)
    return [
        f"{tool} did not answer this time; used what it said on {min(when)[:16]} UTC"
        for tool, when in sorted(given.items())
    ]


def build_plan(
    scored: ScoredRoute,
    request: PlanRequest,
    *,
    profile: PreferenceProfile,
    coverage: Any,
    manifest: Manifest,
    plan_id: str | None = None,
    cues: CueSheet | None = None,
    warnings: Sequence[str] = (),
    avoid_read: Mapping[str, str] | None = None,
) -> Plan:
    """Assemble the stored plan from one pass's output.

    `warnings` are the caller's own, said before what the pass itself could not check. Closed
    ground and failed checks come before both. A note on `manifest` that the runner is misled
    without is said with them, and not kept among the notes as well (ADR 0117).
    """
    verify = not_by_ferry(scored.verify, cues)
    told, notes = told_apart(manifest.degradation)
    if told:
        manifest = manifest.model_copy(update={"degradation": notes})
    beside = [
        *warnings,
        *(said for said in told if said not in warnings),
        *by_ferry(cues),
        *([] if cues is None else no_turns(cues)),
        *clock_change(scored.route, scored.etas),
        *explicit_warnings(
            scored.results,
            scored.segments,
            coverage,
            scored.etas[0] if scored.etas else None,
        ),
        *when_open(scored.results, scored.etas, request, start_of(scored.route)),
    ]
    return Plan(
        id=plan_id or f"{scored.route.id}-{uuid.uuid4().hex[:8]}",
        request=request,
        route=scored.route,
        avoid_read=dict(avoid_read or {}),
        drawn_on_ways=all(point.way_id is not None for point in scored.route.points),
        drawn_parts=_drawn_parts(scored.route),
        segments=scored.segments,
        results=scored.results,
        etas=scored.etas,
        residual_flags=residual_flags(scored.results, scored.segments, scored.route.length_m),
        coverage=coverage,
        profile=profile,
        verify=verify,
        elevation=scored.elevation,
        manifest=manifest,
        pacing_caveats=scored.caveats,
        waypoints=merge_waypoints(scored.results, scored.etas[0] if scored.etas else None),
        warnings=closed_first([*of_the_checks(verify, scored.segments, beside, notes), *beside]),
        # `None` means the caller did not say, which is not the same as asking and getting
        # nothing back.
        cues=cues if cues is not None else CueSheet(checked=False, reason=NOT_REQUESTED),
        # Scope 7.1's acceptance metrics, minus the detour ratio. The two LTS numbers are
        # a read of `segment_hostility`'s own route summary and cost nothing; they have
        # been computed on every plan since M1 and reached no sheet, no API and no test.
        # The detour ratio needs a second routing call against a 200-call cap, and scope
        # 7.1 asks for it "for a set of reference routes" rather than for every plan - so
        # `longrun metrics --router` fills it and this leaves it honestly unmeasured.
        metrics=acceptance_metrics(
            scored.route,
            scored.results,
            reasons=[PLAN_DETOUR_REASON],
        ).as_dict(),
    )


def match_ways(route: Route, ctx: ScorerContext) -> Any:
    """Snap the route to OSM ways, or None when there is no ways layer to snap to."""
    try:
        ways = ctx.layers.ways_in_corridor(corridor(route))
    except (LayerNotFound, FileNotFoundError):
        ctx.coverage.record(
            CoverageEntry(
                source="way_matching",
                kind="osm_tags",
                checked=False,
                reason="no ways layer available to match the route against",
            )
        )
        return None
    return assign_way_ids(route, ways)


def walkable_distances(route: Route, ctx: ScorerContext, match: Any) -> list[float]:
    """How far each point is from a way a runner may be on (scope 7.9 check 2).

    `match` snaps to the nearest way of any kind, which is right for reading tags: a point on
    a `foot=no` way has to be found on it for `legality` to say so. It is wrong for "within
    15 m of a routable way with `foot != no`", so where the nearest way is barred the
    distance is measured again to the nearest one that is not.
    """
    from longrun.core.scorers.legality import violation_of

    ways = ctx.layers.ways_in_corridor(corridor(route))
    used = {way for way in match.way_ids if way is not None}
    if not used or "way_id" not in ways.columns:
        return list(match.distances_m)
    tags = frame_tags(ways, only=("highway", "railway", "foot", "access"))
    barred = {
        way_id
        for way_id, each in zip(ways["way_id"], tags, strict=True)
        if violation_of({key: value for key, value in each.items() if isinstance(value, str)})
    }
    if not used & barred:
        return list(match.distances_m)
    allowed = assign_way_ids(route, ways[~ways["way_id"].isin(barred)])
    return list(allowed.distances_m)


#: How far apart the points are that are put in a gap that is a straight road.
FILL_EVERY_M = 25.0


def _drawn_parts(route: Route) -> list[tuple[int, int]]:
    """The runs of points a router drew, of a line it drew some of and not all."""
    runs = [
        [index for index, _ in run]
        for drawn, run in groupby(enumerate(route.points), lambda each: each[1].way_id is not None)
        if drawn
    ]
    parts = [(run[0], run[-1]) for run in runs]
    return [] if parts == [(0, len(route.points) - 1)] else parts


def filled_along_roads(route: Route, ctx: ScorerContext) -> Route:
    """`route` with points put in where two of its own are far apart on a straight road.

    A line drawn by hand, or saved by its turns, has nothing between one corner and the next.
    Check 3 counted 40 gaps in one along the streets of Kansas City, and four rounds went to
    joining what was never parted. No metre of the line moves: the new points are on it. A gap
    stays the gap it is unless its straight line runs along one way, or ways that meet, from end to
    end (`follow_a_way`): 15 m from whatever way is nearest was true of lines through buildings
    (ADR 0124). Whether a runner may be on that way is for checks 2 and 5.
    """
    gaps = gap_indices(route)
    if not gaps:
        return route
    try:
        ways = ctx.layers.ways_in_corridor(corridor(route))
    except (LayerNotFound, FileNotFoundError):
        return route
    roads = {at for at, is_one in zip(gaps, follow_a_way(route, gaps, ways), strict=True) if is_one}
    if not roads:
        return route
    whole: list[RoutePoint] = []
    for index, point in enumerate(route.points):
        if index in roads:
            before = route.points[index - 1]
            steps = max(2, math.ceil((point.cum_dist_m - before.cum_dist_m) / FILL_EVERY_M))
            whole += [_between(before, point, step / steps) for step in range(1, steps)]
        whole.append(point)
    return route.model_copy(update={"points": whole})


def _between(a: RoutePoint, b: RoutePoint, share: float) -> RoutePoint:
    def part(x: float, y: float) -> float:
        return x + (y - x) * share

    return RoutePoint(
        lat=part(a.lat, b.lat),
        lon=part(a.lon, b.lon),
        cum_dist_m=part(a.cum_dist_m, b.cum_dist_m),
    )


#: What the coverage entry of a router's own match says, and how a stored plan is known to
#: have been matched that way when it is scored again.
ROUTER_MATCHED = "matched by the router"


def router_coverage(
    way_ids: Sequence[int | None], *, unmatched: str | None = None
) -> CoverageEntry:
    """How much of the line the router put on a way. `unmatched` is why the rest was not asked."""
    known = sum(1 for each in way_ids if each is not None)
    reason = f"{known} of {len(way_ids)} points {ROUTER_MATCHED}"
    if unmatched is not None:
        reason += f"; the rest is new ground without way tags ({unmatched})"
    return CoverageEntry(
        source="way_matching",
        kind="osm_tags",
        checked=True,
        reason=reason,
        confidence=round(known / len(way_ids), 3),
    )


def matching_coverage(match: Any) -> CoverageEntry:
    """Report how much of the route carries way tags at all (scope 3.6, 12).

    Recorded on **every** run, and that is a correction rather than a tidy-up. Until the
    OSM loader landed there was no real corridor to notice it on, and the entry was written
    only when `is_usable` was False - below 50%. The first real corridor snapped 62% of its
    points, so 38% of the route had no tags, every tag-driven scorer quietly described the
    other 62%, and the sheet said nothing at all.

    That is precisely the failure mode scope 12 names: a partial answer presented as a whole
    one. A silence at 62% and a warning at 49% is a cliff no reader can see.
    """
    rate = match.match_rate
    if rate >= 1.0:
        return CoverageEntry(
            source="way_matching",
            kind="osm_tags",
            checked=True,
            reason=None,
            confidence=1.0,
        )
    unmatched = len(match.way_ids) - match.matched
    tail = (
        "tag-driven scorers cover a minority of this route"
        if not match.is_usable
        else f"{unmatched} point(s) carry no way tags"
    )
    return CoverageEntry(
        source="way_matching",
        kind="osm_tags",
        checked=match.is_usable,
        reason=(
            f"{rate:.0%} of route points snapped to a way within {match.tolerance_m:.0f} m; {tail}"
        ),
        confidence=round(rate, 3),
    )


def matched_way_ids(
    route: Route, router: Any, *, kept_only: bool = False
) -> tuple[Route, list[int | None]] | None:
    """The snapped route and its per-point way ids, or None when the matcher could not say.

    Returns both, because the matcher's answer is a *different route*: it snaps each point
    onto the graph and returns the resulting geometry, which has its own point count. Using
    the ids against the original points would put every tag on the wrong point.

    None rather than a list of Nones, so the caller falls back to geometric snapping: a
    matcher that returned nothing is a reason to use the fallback, not a reason to score a
    route with no tags at all.
    """
    drawn = [point.way_id for point in route.points]
    if all(way_id is not None for way_id in drawn):
        # A line the router drew says which way it is on. Matching it again asks the graph to
        # guess what it has just told us, and the guess was a different line: a drawn 88.2 km
        # loop came back from `/match` as 89.7 km with a third of its points on no way.
        return route, drawn
    try:
        matched, way_ids = router.map_match(route)
    except CacheMiss:
        # Re-raised for the reason `map_match` gives: an offline miss must be loud, and
        # this handler is the second place it would otherwise become a silent fall-back. An edit
        # or a refresh offline does without: nothing says what the router had for this line.
        if not kept_only:
            raise
        return None
    except Exception:  # noqa: BLE001 - matching is optional; the route is not
        return None
    if not way_ids or len(way_ids) != len(matched.points) or not any(way_ids):
        return None
    return matched, list(way_ids)


__all__ = ["ScoredRoute", "build_plan", "record_spend", "score_once"]
