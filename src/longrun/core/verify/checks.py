"""The ten `gpx_verify` checks (scope 7.9), one for the points a runner asked to pass, and one
for the weather warnings that are hard (ADR 0011), and one for what they asked to avoid (ADR 0134).

Each returns structured offenders rather than a boolean, because scope 8.1 step 9 sends a
failure back to rerouting with the failing segment — a bare False would leave the loop
nothing to act on.

A check that cannot run reports `skipped`, never `passed`. That distinction is the whole
point: check 6 needs a closures result and check 9 needs time constraints in the request,
and reporting either as a pass because its input was missing would be exactly the silent
false assurance scope 3.6 exists to prevent.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import datetime
from math import ceil, isfinite
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import numpy as np

from longrun.core.geo.dem import spikes
from longrun.core.geo.gpx import gpx_string, haversine_m, off_line_m
from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.request import LockedRange, PlanRequest, TimeConstraints
from longrun.core.models.verification import CheckResult

GPX_NAMESPACE = "http://www.topografix.com/GPX/1/1"

#: In scope 7.9's order, which is also their numbering.
CHECK_NAMES = (
    "valid_gpx",
    "on_network",
    "no_gaps",
    "elevation_sane",
    "no_illegal_ways",
    "no_active_closures",
    "distance_in_tolerance",
    "no_dangerous_crossings",
    "time_constraints",
    "locks_intact",
)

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
    points: Sequence[int] = (),
) -> CheckResult:
    return CheckResult(
        number=number,
        name=name,
        status="failed" if offenders else "passed",
        offenders=offenders,
        detail=detail,
        points=list(points),
    )


def _skip(number: int, name: str, reason: str) -> CheckResult:
    return CheckResult(number=number, name=name, status="skipped", detail=reason)


def check_1_valid_gpx(route: Route) -> CheckResult:
    """Valid GPX 1.1 XML with a usable track: what this route is written as, read back.

    The frame and two points, not the whole line. Every point is the same element with two
    numbers `RoutePoint` has already bounded, and this runs on each candidate a loop scores.
    """
    if len(route.points) < 2:
        return _result(1, "valid_gpx", ["route has fewer than two points"])
    try:
        root = ElementTree.fromstring(
            gpx_string(route.model_copy(update={"points": route.points[:2]}))
        )
    except (ElementTree.ParseError, UnicodeEncodeError) as exc:
        return _result(1, "valid_gpx", [f"does not parse as XML: {exc}"])
    offenders = []
    if root.tag != f"{{{GPX_NAMESPACE}}}gpx" or root.get("version") != "1.1":
        offenders.append(f"is {root.tag} {root.get('version')}, not GPX 1.1")
    if len(root.findall(f".//{{{GPX_NAMESPACE}}}trkpt")) != 2:
        offenders.append("the track did not survive being written")
    return _result(1, "valid_gpx", offenders)


_POINT = frozenset(
    "ele time magvar geoidheight name cmt desc src link sym type fix sat hdop vdop pdop "
    "ageofdgpsdata dgpsid extensions".split()
)
_LINE = frozenset("name cmt desc src link number type extensions".split())

#: What each GPX 1.1 element may hold (topografix.com/GPX/1/1/gpx.xsd). An element not named
#: here holds text. `extensions` may hold anything, and is not looked into.
_GPX_CHILDREN: dict[str, frozenset[str]] = {
    "gpx": frozenset({"metadata", "wpt", "rte", "trk", "extensions"}),
    "metadata": frozenset(
        "name desc author copyright link time keywords bounds extensions".split()
    ),
    "author": frozenset({"name", "email", "link"}),
    "copyright": frozenset({"year", "license"}),
    "link": frozenset({"text", "type"}),
    "wpt": _POINT,
    "rtept": _POINT,
    "trkpt": _POINT,
    "rte": _LINE | {"rtept"},
    "trk": _LINE | {"trkseg"},
    "trkseg": frozenset({"trkpt", "extensions"}),
}


def check_1_gpx_file(path: Path) -> CheckResult:
    """Valid GPX 1.1 XML, asked of a file somebody handed over.

    `check_1_valid_gpx` reads back what this project would write, which says nothing about the
    file a caller asked about: one with another version and made-up elements passed. Raises
    `OSError` when there is no file to read.
    """
    try:
        root = ElementTree.fromstring(path.read_bytes())
    except ElementTree.ParseError as exc:
        return _result(1, "valid_gpx", [f"does not parse as XML: {exc}"])
    if root.tag != f"{{{GPX_NAMESPACE}}}gpx":
        return _result(1, "valid_gpx", [f"the root element is {root.tag}, not a GPX 1.1 gpx"])

    problems = []
    if root.get("version") != "1.1":
        problems.append(f'version is "{root.get("version")}", not "1.1"')
    if not root.get("creator"):
        problems.append("gpx has no creator")
    problems += dict.fromkeys(_misplaced(root))
    tracks = len(root.findall(f"{{{GPX_NAMESPACE}}}trk"))
    unread = f"the file has {tracks} tracks, and only the first was checked"
    return _result(1, "valid_gpx", problems, unread if tracks > 1 else None)


def _misplaced(root: ElementTree.Element) -> Iterator[str]:
    """Elements GPX 1.1 does not have where they are, and points with no usable position."""
    prefix = f"{{{GPX_NAMESPACE}}}"
    waiting = [root]
    while waiting:
        parent = waiting.pop()
        name = parent.tag.removeprefix(prefix)
        if name in ("wpt", "rtept", "trkpt"):
            for key, most in (("lat", 90.0), ("lon", 180.0)):
                try:
                    good = abs(float(parent.get(key, ""))) <= most
                except ValueError:
                    good = False
                if not good:
                    yield f'a {name} has {key} "{parent.get(key)}"'
            height = parent.findtext(f"{prefix}ele")
            if height is not None and not _finite(height):
                yield f'a {name} has ele "{height}"'
        for child in parent:
            if not isinstance(child.tag, str):
                continue
            kind = child.tag.removeprefix(prefix)
            if child.tag == kind or kind not in _GPX_CHILDREN.get(name, frozenset()):
                yield f"{kind} is not an element GPX 1.1 allows in {name}"
            elif kind != "extensions":
                waiting.append(child)


def _finite(text: str) -> bool:
    try:
        return isfinite(float(text))
    except ValueError:
        return False


def check_2_on_network(route: Route, snapped_distances_m: list[float] | None) -> CheckResult:
    """Every trackpoint within 15 m of a routable way with foot != no."""
    if snapped_distances_m is None:
        return _skip(2, "on_network", "no map-matching result available")
    far = {i: d for i, d in enumerate(snapped_distances_m) if d > MAX_SNAP_DISTANCE_M}
    offenders = [f"point {i} is {d:.0f} m from the nearest routable way" for i, d in far.items()]
    return _result(2, "on_network", offenders, points=list(far))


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


def check_3_no_gaps(route: Route, locked: Sequence[LockedRange] = ()) -> CheckResult:
    """No inter-point gap greater than 100 m.

    One in a stretch the runner locked says so: no round may close it, and only they can.
    """
    offenders = []
    for i in gap_indices(route):
        a, b = route.points[i - 1], route.points[i]
        gap = haversine_m(a.lat, a.lon, b.lat, b.lon)
        said = f"{gap:.0f} m gap between points {i - 1} and {i}"
        held = [
            f"{lock.start_m:.0f}-{lock.end_m:.0f} m"
            for lock in locked
            if lock.source != "loop" and lock.holds(a.cum_dist_m, b.cum_dist_m)
        ]
        if held:
            said += (
                f", at km {a.cum_dist_m / 1000:.1f}: left open, because you locked "
                f"{' and '.join(held)}. Unlock it to have the gap closed"
            )
        offenders.append(said)
    return _result(3, "no_gaps", offenders)


def check_4_elevation_sane(
    elevations: list[float | None] | None, route: Route | None = None
) -> CheckResult:
    """Elevation consistent with the DEM: no interpolation artifacts, no spikes."""
    if elevations is None:
        return _skip(4, "elevation_sane", "no elevation sampled")
    if elevations and all(each is None for each in elevations):
        # Nothing to be insane is not sane: a line off the edge of its terrain passed this.
        return _skip(4, "elevation_sane", "the terrain model covers none of the route")
    found = [first for first, _ in spikes(elevations, route)]
    if not found and (blank := sum(height is None for height in elevations)):
        # A spike is seen against its neighbours, so a point with no height hides three.
        return _skip(4, "elevation_sane", f"{blank} of {len(elevations)} points have no height")
    offenders = [f"elevation spike at point {i}: {elevations[i]:.0f} m" for i in found]
    return _result(4, "elevation_sane", offenders, points=found)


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
    shut: list[str] | None = None,
) -> CheckResult:
    """No overlap with active closures.

    Skipped whenever the closures scorer had no adapter to consult — reporting a pass
    would claim the route was checked against closure data that was never fetched.

    **Fail beats skip beats pass**, and the order is the whole design (ADR 0013). A closure
    found in a jurisdiction that answered is a fact whatever another jurisdiction's silence
    says, so partial coverage must not discard it — which is what judging by `requires=`
    alone would do, since that skips whenever *any* entry of the kind is unchecked. But a
    route where two of four jurisdictions have no adapter has not been cleared either, and
    reporting `passed` there is the vacuous pass this check exists to avoid. Nor has one where
    a feed that covers it gave no answer: `unanswered` is what was not heard, and from whom.

    `shut` is what is closed along the line during the run by a record that may not fail a route:
    a city portal's, or one of more than half a year or with no end. It does not fail the check,
    and the check does not pass over it.
    """
    if closure_offenders:
        return _result(6, "no_active_closures", list(closure_offenders))
    short = ""
    if unanswered:
        # What it is short of, whether that is one feed of several or all there are.
        how = "every closure" if closure_offenders is not None else "any closure"
        short = f"not checked for {how}: {'; '.join(unanswered)}"
    if shut:
        said = f"closed on this line, by a record that may not fail it: {'; '.join(shut)}"
        found = _skip(6, "no_active_closures", f"{said}. Also {short}" if short else said)
        return found.model_copy(update={"undecided": True})
    if short:
        return _skip(6, "no_active_closures", short)
    if closure_offenders is None:
        return _skip(6, "no_active_closures", "nobody has looked for closures on this line")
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


#: How finely the new line is searched for the locked one.
_STEP_M = 5.0


def _lost_at(original: Route, route: Route, lock: LockedRange, apart_m: float) -> float | None:
    """Where in `lock` the new line stops running the old one in order, or `None` if it does not.

    The locked points are followed one by one along the new line, never backwards and never
    further than the old line went between them. Every place on the new line that could be the
    current point is kept, since a line that crosses itself passes one more than once.

    What comes before a lock or after it is free to change. When the lock is the whole route
    there is no before or after, so the new line has to start and stop with it.
    """
    if len(original.points) < 2 or len(route.points) < 2:
        return None
    old = np.array([p.cum_dist_m for p in original.points])
    end = min(lock.end_m, float(old[-1]))
    inside = old[(old > lock.start_m) & (old < end)]
    at = np.unique(np.concatenate([[lock.start_m], inside, [end]]))
    wanted = _positions(original, at)

    along = np.arange(0.0, route.length_m + _STEP_M, _STEP_M)
    line = _positions(route, along)
    scale = np.array([np.cos(np.radians(original.points[0].lat)), 1.0]) * 111_195.0

    whole = lock.start_m <= apart_m and end >= old[-1] - apart_m
    close = apart_m + _STEP_M

    def near(place: np.ndarray, first: int, last: int) -> np.ndarray:
        """Which samples from `first` to `last` are at `place`."""
        gap = (line[first:last] - place) * scale
        return np.flatnonzero(np.hypot(gap[:, 0], gap[:, 1]) <= close) + first

    reached = near(wanted[0], 0, len(along))
    if whole:
        reached = reached[along[reached] <= close]
    for index in range(1, len(wanted)):
        if not len(reached):
            return float(at[index - 1])
        ahead = ceil((at[index] - at[index - 1] + 2 * apart_m) / _STEP_M)
        found = near(wanted[index], reached[0], reached[-1] + ahead + 1)
        # The furthest place already reached that is not past this one.
        behind = np.searchsorted(reached, found, side="right") - 1
        reached = found[(behind >= 0) & (found - reached[np.maximum(behind, 0)] <= ahead)]
    if not len(reached):
        return float(at[-1])
    if whole and along[reached[-1]] < route.length_m - close:
        return end
    return None


def _positions(route: Route, at: np.ndarray) -> np.ndarray:
    """`[lon, lat]` at each distance along a route."""
    along = [p.cum_dist_m for p in route.points]
    return np.column_stack(
        [
            np.interp(at, along, [p.lon for p in route.points]),
            np.interp(at, along, [p.lat for p in route.points]),
        ]
    )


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
    # The loop's own locks keep one round from undoing another. Nobody was promised that ground.
    locked = [lock for lock in locked if lock.source != "loop"]
    if not locked:
        return _result(10, "locks_intact", [])

    from longrun.core.plan.diff import SAME_LINE_M, route_diff

    diff = route_diff(original, route)
    spans = diff.spans
    offenders: list[str] = []
    for lock in locked:
        before = len(offenders)
        moved = [s for s in spans if lock.holds(s.start_m, s.end_m)]
        if moved:
            worst = max(s.max_offset_m for s in moved)
            offenders.append(
                f"locked range {lock.start_m:.0f}-{lock.end_m:.0f} m moved by up to {worst:.0f} m"
            )
        # A spur off the middle of a lock leaves every locked point where it was, and is
        # not the line that was locked. One that leaves at either end is outside it.
        offenders.extend(
            f"locked range {lock.start_m:.0f}-{lock.end_m:.0f} m has {new.length_m:.0f} m "
            + (
                f"of another way in place of {new.start_m:.0f}-{new.end_m:.0f} m"
                if new.replaces
                else f"added at {new.start_m:.0f} m"
            )
            for new in diff.added
            if new.start_m < lock.end_m - SAME_LINE_M and new.end_m > lock.start_m + SAME_LINE_M
        )
        # On the same streets is not the same run: a lap fewer, or the way back gone, leaves
        # every locked point on the line.
        lost = None if len(offenders) > before else _lost_at(original, route, lock, SAME_LINE_M)
        if lost is not None:
            offenders.append(
                f"locked range {lock.start_m:.0f}-{lock.end_m:.0f} m is on the same streets and "
                f"is not run the same way from {lost:.0f} m on"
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
    # Said of a point added since, and not of an end: those are where the supplied line has them.
    # A repair that looked for a way there puts what came of it here instead (`by_point`).
    kept = request.mode == "repair" and any("misses via" in said for said in offenders)
    how = "`longrun repair` of this plan takes the line by it where there is a way"
    if request.start is not None and request.end is not None:
        how += ", and `longrun edit reroute` draws all of it again through the point"
    else:
        how += ", as Repair on the page does"
    return _result(11, "passes_through", offenders, how if kept else None)


def check_12_no_weather_warning(warnings: list[str], unheard: str | None) -> CheckResult:
    """No flood or red-flag warning in force while the runner is out (scope 8.3, ADR 0011).

    Not one of scope 7.9's ten. The only failure here that no other line puts right, which is
    why each warning says to pick another day or place. A warning found fails whoever else was
    silent, and nobody answering is a skip: NWS says nothing yet of a run three weeks out.
    """
    if warnings:
        return _result(12, "no_weather_warning", warnings)
    if unheard:
        return _skip(12, "no_weather_warning", unheard)
    return _result(12, "no_weather_warning", [])


def check_13_off_avoided_ground(found: list[str], unread: str | None) -> CheckResult:
    """The line is off the ways and areas it was asked to stay off (scope 6.4, ADR 0134).

    Not one of scope 7.9's ten. Scope 6.4 has a place to pass and a place to avoid in one list of
    hard constraints, and check 11 fails for the first. `unread` is why a name could not be looked
    for, which clears nothing.
    """
    if found:
        return _result(13, "off_avoided_ground", found)
    if unread:
        return _skip(13, "off_avoided_ground", unread)
    return _result(13, "off_avoided_ground", [])


def _inside_any(point: LatLon, areas: list[dict[str, Any]]) -> bool:
    from shapely.geometry import Point

    from longrun.core.routing.avoid import drawn_ground

    return any(drawn_ground(area).covers(Point(point.lon, point.lat)) for area in areas)
