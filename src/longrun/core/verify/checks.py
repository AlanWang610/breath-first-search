"""The ten `gpx_verify` checks (scope 7.9), and one for the points a runner asked to pass.

Each returns structured offenders rather than a boolean, because scope 8.1 step 9 sends a
failure back to rerouting with the failing segment — a bare False would leave the loop
nothing to act on.

A check that cannot run reports `skipped`, never `passed`. That distinction is the whole
point: check 6 needs a closures result and check 9 needs time constraints in the request,
and reporting either as a pass because its input was missing would be exactly the silent
false assurance scope 3.6 exists to prevent.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from longrun.core.geo.dem import SPIKE_THRESHOLD_M
from longrun.core.geo.gpx import haversine_m, off_line_m
from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.request import LockedRange, PlanRequest, TimeConstraints
from longrun.core.models.verification import CheckResult

#: Scope 7.9 check 3: a gap larger than this means the track is not continuous.
MAX_POINT_GAP_M = 100.0

#: Scope 7.9 check 2: a trackpoint further than this from a routable way is off-network.
MAX_SNAP_DISTANCE_M = 15.0

#: How near the line a place the runner asked to pass must be. A park or a campus is a place
#: with no street at its middle, and a line round its edge passes it.
MAX_MISS_M = 150.0

#: Scope 7.9 check 8.
CROSSING_SPEED_LIMIT_KPH = 40.0


def _result(
    number: int,
    name: str,
    offenders: list[str],
    detail: str | None = None,
) -> CheckResult:
    return CheckResult(
        number=number,
        name=name,
        status="failed" if offenders else "passed",
        offenders=offenders,
        detail=detail,
    )


def _skip(number: int, name: str, reason: str) -> CheckResult:
    return CheckResult(number=number, name=name, status="skipped", detail=reason)


def check_1_valid_gpx(route: Route) -> CheckResult:
    """Valid GPX 1.1 with a usable track."""
    offenders = []
    if len(route.points) < 2:
        offenders.append("route has fewer than two points")
    return _result(1, "valid_gpx", offenders)


def check_2_on_network(route: Route, snapped_distances_m: list[float] | None) -> CheckResult:
    """Every trackpoint within 15 m of a routable way with foot != no."""
    if snapped_distances_m is None:
        return _skip(2, "on_network", "no map-matching result available")
    offenders = [
        f"point {i} is {d:.0f} m from the nearest routable way"
        for i, d in enumerate(snapped_distances_m)
        if d > MAX_SNAP_DISTANCE_M
    ]
    return _result(2, "on_network", offenders)


def gap_indices(route: Route) -> list[int]:
    """The point after each gap check 3 fails on."""
    return [
        i
        for i in range(1, len(route.points))
        if haversine_m(
            route.points[i - 1].lat,
            route.points[i - 1].lon,
            route.points[i].lat,
            route.points[i].lon,
        )
        > MAX_POINT_GAP_M
    ]


def check_3_no_gaps(route: Route) -> CheckResult:
    """No inter-point gap greater than 100 m."""
    offenders = []
    for i in range(1, len(route.points)):
        a, b = route.points[i - 1], route.points[i]
        gap = haversine_m(a.lat, a.lon, b.lat, b.lon)
        if gap > MAX_POINT_GAP_M:
            offenders.append(f"{gap:.0f} m gap between points {i - 1} and {i}")
    return _result(3, "no_gaps", offenders)


def check_4_elevation_sane(elevations: list[float | None] | None) -> CheckResult:
    """Elevation consistent with the DEM: no interpolation artifacts, no spikes."""
    if elevations is None:
        return _skip(4, "elevation_sane", "no elevation sampled")
    if elevations and all(each is None for each in elevations):
        # Nothing to be insane is not sane: a line off the edge of its terrain passed this.
        return _skip(4, "elevation_sane", "the terrain model covers none of the route")
    offenders = []
    for i in range(1, len(elevations) - 1):
        prev, cur, nxt = elevations[i - 1], elevations[i], elevations[i + 1]
        if prev is None or cur is None or nxt is None:
            continue
        if (
            abs(cur - prev) > SPIKE_THRESHOLD_M
            and abs(nxt - cur) > SPIKE_THRESHOLD_M
            and abs(nxt - prev) < SPIKE_THRESHOLD_M
        ):
            offenders.append(f"elevation spike at point {i}: {cur:.0f} m")
    return _result(4, "elevation_sane", offenders)


def check_5_no_illegal_ways(
    legality_offenders: list[str] | None, unverified: str | None = None
) -> CheckResult:
    """No access=private, motorway, or railway ROW segments.

    `unverified` says where a supplied line may be on one. Fail beats skip beats pass, as in
    check 6: it neither fails the plan nor clears it.
    """
    if legality_offenders is None:
        return _skip(5, "no_illegal_ways", "legality scorer did not run")
    if unverified and not legality_offenders:
        return _skip(5, "no_illegal_ways", unverified).model_copy(update={"undecided": True})
    return _result(5, "no_illegal_ways", list(legality_offenders))


def check_6_no_active_closures(
    closure_offenders: list[str] | None,
    unanswered: list[str] | None = None,
) -> CheckResult:
    """No overlap with active closures.

    Skipped whenever the closures scorer had no adapter to consult — reporting a pass
    would claim the route was checked against closure data that was never fetched.

    **Fail beats skip beats pass**, and the order is the whole design (ADR 0013). A closure
    found in a jurisdiction that answered is a fact whatever another jurisdiction's silence
    says, so partial coverage must not discard it — which is what judging by `requires=`
    alone would do, since that skips whenever *any* entry of the kind is unchecked. But a
    route where two of four jurisdictions have no adapter has not been cleared either, and
    reporting `passed` there is the vacuous pass this check exists to avoid.
    """
    if closure_offenders is None:
        return _skip(6, "no_active_closures", "no closure data available for this route")
    if closure_offenders:
        return _result(6, "no_active_closures", list(closure_offenders))
    if unanswered:
        return _skip(
            6,
            "no_active_closures",
            f"no closure adapter for {', '.join(sorted(unanswered))}",
        )
    return _result(6, "no_active_closures", [])


def check_7_distance_in_tolerance(
    route: Route, target_km: float | None, tolerance_pct: float
) -> CheckResult:
    """Total distance within tolerance of the target."""
    if target_km is None:
        return _skip(7, "distance_in_tolerance", "no target distance requested")
    actual_km = route.length_m / 1000.0
    slack = target_km * tolerance_pct / 100.0
    if abs(actual_km - target_km) > slack:
        return _result(
            7,
            "distance_in_tolerance",
            [f"{actual_km:.1f} km against a {target_km:.1f} km target (±{slack:.1f})"],
        )
    return _result(7, "distance_in_tolerance", [])


def check_8_no_dangerous_crossings(crossing_offenders: list[str] | None) -> CheckResult:
    """No unsignalized crossing of trunk/primary with maxspeed > 40."""
    if crossing_offenders is None:
        return _skip(8, "no_dangerous_crossings", "crossings scorer did not run")
    return _result(8, "no_dangerous_crossings", list(crossing_offenders))


def check_9_time_constraints(
    constraints: TimeConstraints, etas: list[datetime] | None, place: LatLon | None = None
) -> CheckResult:
    """No hard time-constraint violation at projected pace.

    Measured by `overruns_min`, as the flag the loop arbitrates on is, so the check and the
    flag cannot disagree about a night the clocks change.
    """
    from longrun.core.plan.constraints import overruns_min

    if etas is None or not etas:
        return _skip(9, "time_constraints", "no ETAs available")
    if (
        constraints.arrive_by is None
        and constraints.earliest_start is None
        and constraints.total_budget is None
    ):
        return _skip(9, "time_constraints", "no time constraints requested")

    said = {
        "arrives_late": "finishes {:.0f} min after arrive-by",
        "starts_early": "starts {:.0f} min before the earliest permitted start",
        "over_time_budget": "exceeds the time budget by {:.0f} min",
    }
    broken = overruns_min(constraints, etas[0], etas[-1], place)
    offenders = [said[code].format(minutes) for code, minutes in broken.items()]
    return _result(9, "time_constraints", offenders)


def check_10_locks_intact(
    route: Route, locked: list[LockedRange], original: Route | None
) -> CheckResult:
    """Locked segments unchanged from the locked geometry (scope 7.9 check 10).

    Two things were wrong here until M8, and the check passed nothing either way because
    nothing ever passed `original` - every plan in this project's history reported check 10
    as skipped, which is why neither showed up.

    The first: it took the *new* route's segments and then searched the *original* route's
    points, so it asked whether the lock existed on the line it was set against. That is
    true by construction. What scope 7.9 asks is whether the line inside the lock **moved**,
    which needs both routes.

    The second: a lock is a range in metres, and a reroute renumbers distances after the
    span it changed - so comparing point to point by index would report every lock after a
    detour as broken. `route_diff` already finds where two lines diverge in the original's
    own distance frame, within a tolerance that exists for exactly this, so a lock is
    intact when no divergence overlaps it.
    """
    if original is None:
        return _skip(10, "locks_intact", "no pre-edit route to compare against")
    if not locked:
        return _result(10, "locks_intact", [])

    from longrun.core.plan.diff import route_diff

    spans = route_diff(original, route).spans
    offenders = []
    for lock in locked:
        moved = [s for s in spans if s.start_m < lock.end_m and s.end_m > lock.start_m]
        if moved:
            worst = max(s.max_offset_m for s in moved)
            offenders.append(
                f"locked range {lock.start_m:.0f}-{lock.end_m:.0f} m moved by up to {worst:.0f} m"
            )
    return _result(10, "locks_intact", offenders)


def check_11_passes_through(route: Route, request: PlanRequest) -> CheckResult | None:
    """The line goes where it was asked to (scope 6.1), or says by how far it does not.

    Not one of scope 7.9's ten. A router takes a point to the nearest path it can use, however
    far that is, so a point on an airfield or inside an avoided area was passed 300 m away
    with every check green (ADR 0070). `None` when no point was asked for and both ends are
    where they should be: there is nothing to report and nothing was skipped.
    """
    first, last = route.points[0], route.points[-1]
    asked = [
        (f"via point {number}", via, off_line_m(route.points, via.lat, via.lon))
        for number, via in enumerate(request.via, start=1)
    ]
    if request.start is not None:
        gap = haversine_m(request.start.lat, request.start.lon, first.lat, first.lon)
        asked.insert(0, ("the start", request.start, gap))
    if request.end is not None and request.end != request.start:
        gap = haversine_m(request.end.lat, request.end.lon, last.lat, last.lon)
        asked.append(("the finish", request.end, gap))

    offenders = []
    for name, place, miss in asked:
        if miss <= MAX_MISS_M:
            continue
        said = f"the line misses {name} ({place.lat:.5f}, {place.lon:.5f}) by {miss:.0f} m"
        if _inside_any(place, request.avoid_polygons):
            said += ", which is inside an area to avoid"
        offenders.append(said)
    if not offenders and not request.via:
        return None
    return _result(11, "passes_through", offenders)


def _inside_any(point: LatLon, areas: list[dict[str, Any]]) -> bool:
    from shapely.geometry import Point, shape

    return any(
        shape(area.get("geometry") or area).covers(Point(point.lon, point.lat)) for area in areas
    )
