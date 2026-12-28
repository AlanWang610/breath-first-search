"""Drawing a line that stays off what the runner named, and what that did to it (scope 6.4, 9).

**One way to draw it.** A name is not stored as an area, so whoever draws a plan's line
has to look it up: the loop when the plan is made, and an edit when it is redrawn in another
process. Until this module had both, `longrun edit reroute` drew as if no street had been
named. `policy_for` looks the names up and `draw_staying_off` draws under the answer:

* where the line goes further than the names were looked up, they are looked up along it;
* where a street shuts in a point the run has to pass, that street is opened near it, and
  the others stay closed.

**What the plan says.** Four things a runner who said "avoid El Camino" cannot see on a map
of the result. That the line is on it after all for a stretch; that it had to be opened
for there to be a line; that staying off it is why the line is three kilometres longer than
they expected; and that the name was read as another, because none here is spelled so.
"""

from __future__ import annotations

import math
from itertools import pairwise
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely
from shapely.geometry import shape

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.frames import frame_tags
from longrun.core.geo.gpx import haversine_m, normalize, off_line_m
from longrun.core.geo.projections import local_crs, transformer_to
from longrun.core.geo.segments import corridor, corridor_polygon
from longrun.core.geo.unmoved import joined
from longrun.core.models.context import BudgetExceeded
from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.routing import RoutingPolicy
from longrun.core.plan.attempts import way_on
from longrun.core.routing.avoid import (
    NAME_SEARCH_M,
    READ_AS_SAID,
    closed_streets,
    drawn_ground,
    ground,
    loosened,
    named_area,
    polygons_for_names,
    without_streets,
)
from longrun.core.routing.base import NoRouteError, RoutingError
from longrun.core.routing.hills import CheckedHills
from longrun.core.routing.street_block import RUN_M, steps_beside
from longrun.core.routing.street_match import BESIDE_M, beside_m, own_rows
from longrun.core.verify.checks import MAX_MISS_M, check_13_off_avoided_ground

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable, Collection, Iterable, Mapping, Sequence

    from longrun.core.data.base import LayerStore
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.plan import Alternative, Attempt
    from longrun.core.models.request import PlanRequest
    from longrun.core.models.verification import VerifyReport
    from longrun.core.plan.scratchpad import Scratchpad
    from longrun.core.routing.base import CostingModel, Router

#: Steps along the street less than this apart are one stretch of it: a curb ramp, the kink of
#: a driveway, the crosswalk of a side street that the line follows askew.
JOINED_M = 10.0

#: How the statements about the drawing start, which is how a refresh, which draws nothing,
#: knows the ones it carries over.
COST_SAID = "Staying off "
OPENED_SAID = "No line stays off "
AVOID_SAID = "avoid "

#: How the statement begins that two things the runner asked for of the line cannot both be had.
GAVE_WAY_SAID = "Not both could be kept: "

#: And that a lock was lost to ground closed since, or to another way.
LOST_LOCK_SAID = "The lock on "

#: How it is said of ground in a drawn area, and how what is said of a street to avoid ends.
THROUGH_SAID = "through an area you asked to avoid"
NAMED_SAID = ", which you asked to avoid"

#: How near a point the run has to pass a street that shuts it in is opened.
OPENED_NEAR_M = 500.0

#: How far inside the ground that was looked over a line has to stay for its detours to be
#: inside it as well.
EDGE_M = 1000.0

#: How many times the names are looked up again along a line that went further.
LOOKS = 2


def reach_m(request: PlanRequest) -> float:
    """How far past its own points a run can go: half of the length it has to spare.

    Without an asked-for length nothing says, and `draw_staying_off` looks at the line.
    """
    if not request.target_distance_km or request.start is None or request.end is None:
        return NAME_SEARCH_M
    longest = request.target_distance_km * 1000.0 * (1 + request.distance_tolerance_pct / 100.0)
    apart = haversine_m(request.start.lat, request.start.lon, request.end.lat, request.end.lon)
    return max(NAME_SEARCH_M, (longest - apart) / 2)


def policy_for(
    request: PlanRequest,
    custom_model: CostingModel | None,
    ctx: ScorerContext | None,
    line: Route | None = None,
) -> RoutingPolicy:
    """What every line drawn for this request must carry: its model and its areas (scope 6.4).

    A name becomes an area here, because that needs a map and a geocoder and so a context. It
    is looked for around the run's points and around `line`, where there is one already.
    """
    areas, notes = _named(request, ctx, _around(request, line))
    notes, read_as = _parted(notes)
    return RoutingPolicy(
        custom_model=dict(custom_model) if custom_model else None,
        avoid_polygons=[*request.avoid_polygons, *areas],
        notes=notes,
        read_as=read_as,
    )


def with_places(request: PlanRequest, policy: RoutingPolicy) -> tuple[PlanRequest, RoutingPolicy]:
    """The two of them with each name that is a place's, and no street's, kept as its ground.

    By name only a street is looked for on a line, so a repair left one in the park it was to stay
    out of and check 13 passed it. The ground is what a line can be held to, and it is there for
    the next repair and the next refresh, when nobody looks the name up again.
    """
    found = [(area, area.get("properties") or {}) for area in policy.avoid_polygons]
    places = [
        (area, of)
        for area, of in found[len(request.avoid_polygons) :]
        if "asked" in of and "street" not in of
    ]
    if not places:
        return request, policy
    named = {of["asked"] for _, of in places}
    areas = list(request.avoid_polygons)
    shapes = [area.get("geometry", area) for area in areas]
    for area, _ in places:
        if area["geometry"] not in shapes:
            areas.append({**area, "id": f"avoid-{len(areas)}"})
    streets = [area for area, of in found if "street" in of]
    asked = {
        "avoid_names": [name for name in request.avoid_names if name not in named],
        "avoid_polygons": areas,
    }
    return (
        request.model_copy(update=asked),
        policy.model_copy(update={"avoid_polygons": [*areas, *streets]}),
    )


def _parted(notes: Sequence[str]) -> tuple[list[str], list[str]]:
    """What became of each name, and which of them were read as another."""
    return (
        [note for note in notes if not note.startswith(READ_AS_SAID)],
        [note for note in notes if note.startswith(READ_AS_SAID)],
    )


def readings(policy: RoutingPolicy) -> dict[str, str]:
    """What each name that no street has was read as, by the name the runner typed.

    The request keeps what they typed, so that the next line asks for that again: a name read as
    another beside one run may be a street of its own beside the next (ADR 0117).
    """
    said = [area.get("properties") or {} for area in policy.avoid_polygons]
    return {each["asked"]: each["read_as"] for each in said if "read_as" in each}


def _shown(name: str, read: Mapping[str, str]) -> str:
    """A street to avoid as the plan speaks of it: what it was read as, and what was typed."""
    return f"{read[name]} (your {name!r})" if name in read else name


def _named(
    request: PlanRequest, ctx: ScorerContext | None, near: Sequence[LatLon]
) -> tuple[list[dict[str, Any]], list[str]]:
    # A place is ground on the plan by now, and nothing else would go on saying whose it is.
    kept = [
        f"{AVOID_SAID}{name!r}: closed whole, as a place and not a street"
        for name in dict.fromkeys(filter(None, map(named_area, request.avoid_polygons)))
        if name not in request.avoid_names
    ]
    if not request.avoid_names:
        return [], kept
    if ctx is None:
        return [], kept + [
            f"{AVOID_SAID}{name!r} was not honoured: there was no map to look it up on"
            for name in request.avoid_names
        ]
    areas, notes = polygons_for_names(
        request.avoid_names,
        ctx,
        near=near,
        reach_m=reach_m(request),
        home=_around(request, None),
    )
    return areas, kept + notes


def _around(request: PlanRequest, line: Route | None) -> list[LatLon]:
    """The points a run is around: its own, and the corners of a line's box."""
    points = [p for p in (request.start, *request.via, request.end) if p is not None]
    return points if line is None else [*points, *_corners(line)]


def _corners(line: Route) -> list[LatLon]:
    lats, lons = [p.lat for p in line.points], [p.lon for p in line.points]
    return [LatLon(lat=min(lats), lon=min(lons)), LatLon(lat=max(lats), lon=max(lons))]


def draw_staying_off(
    pad: Scratchpad,
    draw: Callable[[list[dict[str, Any]] | None], Route],
    ctx: ScorerContext | None,
) -> Route:
    """`draw` under the plan's areas, which are left on `pad.policy` as they had to be.

    `draw` is given the areas and raises `NoRouteError` where they leave no way through. For
    a request that names nothing this is one call of it, with the areas the runner drew.
    """
    request = pad.request
    looked = _around(request, pad.route)
    line = _draw_or_open(pad, draw)
    if not request.avoid_names or ctx is None:
        return line
    for _ in range(LOOKS):
        if _holds(looked, reach_m(request) - EDGE_M, line):
            return line
        looked += _corners(line)
        areas, notes = _named(request, ctx, looked)
        notes, read_as = _parted(notes)
        found = [*request.avoid_polygons, *areas]
        was = pad.policy
        if found == was.avoid_polygons:
            return line
        pad.policy = was.model_copy(
            update={
                "avoid_polygons": found,
                "notes": notes,
                "opened": None,
                "read_as": read_as,
            }
        )
        if was.opened is None and _touched(line, found) == _touched(line, was.avoid_polygons):
            continue  # Nothing new is in its way, so it is still the line under these areas.
        line = _draw_or_open(pad, draw)
    if not _holds(looked, reach_m(request), line):
        said = f"{AVOID_SAID}by name: the line goes further than the names were looked up"
        pad.policy = pad.policy.model_copy(update={"notes": [*pad.policy.notes, said]})
    return line


def _holds(points: Sequence[LatLon], reach: float, line: Route) -> bool:
    """Whether the box `reach` metres around `points` has the whole line in it."""
    up = reach / 111_320
    across = up / math.cos(math.radians(max(abs(p.lat) for p in points)))
    low, high = _corners(line)
    return (
        min(p.lat for p in points) - up <= low.lat
        and high.lat <= max(p.lat for p in points) + up
        and min(p.lon for p in points) - across <= low.lon
        and high.lon <= max(p.lon for p in points) + across
    )


def _touched(line: Route, areas: Sequence[dict[str, Any]]) -> tuple[int, int]:
    """How many shapes in these areas the line touches: of the closed ones, and of the dear."""
    path = shapely.linestrings([(p.lon, p.lat) for p in line.points])
    counts = [0, 0]
    for area in areas:
        dots = shapely.get_parts(shape(area.get("geometry", area)))
        dear = "multiply_by" in (area.get("properties") or {})
        counts[dear] += int(shapely.intersects(dots, path).sum())
    return counts[0], counts[1]


def _draw_or_open(pad: Scratchpad, draw: Callable[[list[dict[str, Any]] | None], Route]) -> Route:
    line, pad.policy = open_if_shut(pad.policy, _around(pad.request, None), draw)
    return line


def open_if_shut[T](
    kept: RoutingPolicy,
    points: Sequence[LatLon],
    draw: Callable[[list[dict[str, Any]] | None], T],
    *,
    all_along: bool = True,
) -> tuple[T, RoutingPolicy]:
    """What `draw` gives with every named street closed, or with the ones in the way opened,
    and the policy it was drawn under. `draw` raises `NoRouteError` where there is no line.

    A street is in the way when there is no line with it alone closed. It is opened near the
    run's own `points` first, and `all_along` only when that is not enough: a run has to have a
    line, and another way past part of one does not.
    """
    try:
        return draw(kept.areas), kept
    except NoRouteError as exc:
        failed = exc
    names = closed_streets(kept.avoid_polygons)
    if not names:
        raise failed

    def shuts(name: str) -> bool:
        others = [other for other in names if other != name]
        try:
            draw(without_streets(kept.avoid_polygons, others) or None)
        except NoRouteError:
            return True
        return False

    shut = names if len(names) == 1 else [name for name in names if shuts(name)] or names
    ways: list[tuple[list[str], float | None]] = [(shut, OPENED_NEAR_M), (shut, None)]
    if shut != names:
        ways.append((names, None))
    for opened, within in ways if all_along else ways[:1]:
        areas = loosened(kept.avoid_polygons, opened, near=points, within_m=within)
        if areas == kept.avoid_polygons:
            continue
        try:
            line = draw(areas)
        except NoRouteError:
            continue
        read = readings(kept)
        said = _opened_said([_shown(name, read) for name in opened], within)
        return line, kept.model_copy(update={"avoid_polygons": areas, "opened": said})
    raise failed


def _opened_said(names: Sequence[str], within: float | None) -> str:
    streets, them = " and ".join(names), "it" if len(names) == 1 else "them"
    if within is None:
        text = f"{OPENED_SAID}{streets}: this one runs along as little of {them} as it can."
    else:
        text = (
            f"{OPENED_SAID}{streets} the whole way, because a point of this run is reached only "
            f"along {them}. It may use {them} within {within:.0f} m of the run's own points, as "
            "little as it can, and not beyond."
        )
    return f"{text} A stretch of {RUN_M:.0f} m or more is listed with its length."


def price_avoiding(
    pad: Scratchpad, router: Router, line: Route, through: Sequence[LatLon] | None = None
) -> None:
    """Draw the line once more without the named avoids, to say what they cost.

    `through` is what `line` was sent past, where that is more than the request's own points: a
    locked stretch is on both lines or its length is put down to the street.
    A line drawn to a length is as long as it was asked to be, whatever it stays off.
    """
    request = pad.request
    asked = {(a.get("properties") or {}).get("asked") for a in pad.policy.avoid_polygons}
    # A place that was named is an area by now (`with_places`), and one drawn has no name.
    drawn = [a for a in request.avoid_polygons if not named_area(a)]
    places = [name for a in request.avoid_polygons if (name := named_area(a))]
    names = [*(name for name in request.avoid_names if name in asked), *places]
    if not names or request.target_distance_km or request.start is None or request.end is None:
        return
    # Under the wrapper that checks hills: the line this is held against is already drawn.
    plain = router.inner if isinstance(router, CheckedHills) else router
    try:
        without = plain.route(
            list(through or [request.start, *request.via, request.end]),
            avoid_polygons=drawn or None,
            custom_model=pad.policy.costing(),
        )
    except (RoutingError, BudgetExceeded):
        return  # The plan has its line. What another would have measured is not worth it.
    tolerance = pad.profile.detour_tolerance_pct.value
    names = [_shown(name, readings(pad.policy)) for name in names]
    said = cost_of_avoiding(names, line.length_m, without.length_m, tolerance)
    pad.policy = pad.policy.model_copy(update={"avoiding_cost": said})


def said_of_drawing(policy: RoutingPolicy) -> list[str]:
    """What the plan has to say about how its line was drawn, beside where it runs."""
    once = [said for said in (policy.opened, policy.avoiding_cost) if said]
    return [*policy.gave_way, *policy.read_as, *once]


def along_avoided(
    route: Route,
    names: Sequence[str],
    layers: LayerStore | None,
    read: Mapping[str, str] | None = None,
) -> list[str]:
    """One line for each avoided street the route still runs along, and nothing otherwise.

    `read` is what a name was read as, where no street has it (`readings`).
    """
    read = read or {}
    out = []
    for name, runs in _runs_by_name(route, names, layers, read):
        total = sum(length for _, length in runs)
        out.append(
            f"{total:.0f} m of this route run along {_shown(name, read)}, which you asked to "
            f"avoid, from km {_kilometres(runs)}."
        )
    return out


def _kilometres(runs: Sequence[tuple[float, float]]) -> str:
    at = list(dict.fromkeys(f"{start / 1000:.1f}" for start, _ in runs))
    return ", ".join(at[:5]) + (f" and {len(at) - 5} more" if len(at) > 5 else "")


def through_areas(route: Route, areas: Sequence[dict[str, Any]]) -> list[str]:
    """That the route runs through ground the runner drew round to stay out of, and where.

    A line is drawn round it, so this is one they put in by hand or chose, one not drawn again
    since, or their own. It went by with every check passed and not a word (results/186).
    """
    runs = _within(route, areas)
    if not runs:
        return []
    total = max(1.0, sum(length for _, length in runs))
    where = f"{THROUGH_SAID}{_names_on(route, areas)}"
    return [f"{total:.0f} m of this route run {where}, from km {_kilometres(runs)}."]


def _names_on(route: Route, areas: Sequence[dict[str, Any]]) -> str:
    """Which of the areas the line is in, in brackets, where the runner gave any of them by name."""
    on = [named_area(area) or "one you drew" for area in areas if _within(route, [area])]
    named = list(dict.fromkeys(on))
    return f" ({', '.join(named)})" if named and named != ["one you drew"] else ""


def _within(route: Route, areas: Sequence[dict[str, Any]]) -> list[tuple[float, float]]:
    """Where the line is inside any of these areas: (from metre, metres)."""
    if not areas or len(route.points) < 2:
        return []
    ground = shapely.union_all([drawn_ground(area) for area in areas])
    xy = np.array([(p.lon, p.lat) for p in route.points])
    steps = shapely.linestrings(np.stack([xy[:-1], xy[1:]], axis=1))
    shapely.prepare(ground)
    crossed = np.flatnonzero(shapely.intersects(ground, steps))
    runs: list[tuple[float, float]] = []
    ended = -1
    for i in crossed:
        whole = shapely.length(steps[i])
        inside = shapely.length(shapely.intersection(ground, steps[i])) / whole if whole else 0.0
        if inside <= 0:
            continue  # It touches the edge, as a line drawn round the area may.
        begins = route.points[i].cum_dist_m
        length = float(inside) * (route.points[i + 1].cum_dist_m - begins)
        if i == ended + 1 and runs:
            runs[-1] = (runs[-1][0], runs[-1][1] + length)
        else:
            runs.append((begins, length))
        ended = int(i)
    return runs


def avoided_spans(
    route: Route,
    request: PlanRequest,
    layers: LayerStore | None,
    read: Mapping[str, str] | None = None,
) -> list[tuple[float, float]]:
    """Where the route is on ground it was asked to stay off, by name or by area: from metre to
    metre, in order, and none that overlap."""
    streets = _runs_by_name(route, request.avoid_names, layers, read or {})
    spans = [(at, at + length) for _, runs in streets for at, length in runs]
    return joined([*spans, *_inside(route, request.avoid_polygons)])


def _inside(route: Route, areas: Sequence[dict[str, Any]]) -> list[tuple[float, float]]:
    """The metres between which the line is inside an area. `_within` says how many there are of a
    step that is partly in, and not which."""
    if not areas:
        return []
    ground = shapely.union_all([drawn_ground(area) for area in areas])
    shapely.prepare(ground)
    out: list[tuple[float, float]] = []
    for a, b in pairwise(route.points):
        step = shapely.linestrings([(a.lon, a.lat), (b.lon, b.lat)])
        if not shapely.length(step) or not shapely.intersects(ground, step):
            continue
        for part in shapely.get_parts(shapely.intersection(ground, step)):
            if not shapely.length(part):
                continue  # It touches the edge.
            ends = shapely.line_locate_point(step, shapely.points(part.coords), normalized=True)
            metres = b.cum_dist_m - a.cum_dist_m
            out.append(
                (a.cum_dist_m + min(ends) * metres, a.cum_dist_m + max(ends) * metres),
            )
    return joined(out)


#: How the statement begins that a repair left the line on avoided ground, and why.
STILL_THERE_SAID = "Still on ground you asked to avoid: "


def still_there(left: Sequence[tuple[tuple[float, float], str]]) -> list[str]:
    """What became of the search for a way round, for each stretch the line still has: by reason,
    with its kilometres and metres."""
    by_reason: dict[str, list[str]] = {}
    for (start, end), why in left:
        place = f"km {start / 1000:.1f} to {end / 1000:.1f} ({end - start:.0f} m)"
        by_reason.setdefault(why, []).append(place)
    if not by_reason:
        return []
    said = []
    for why, places in by_reason.items():
        more = f" and {len(places) - 5} more" if len(places) > 5 else ""
        said.append(f"{', '.join(places[:5])}{more}: {why}")
    return [f"{STILL_THERE_SAID}{'; '.join(said)}."]


def with_avoided_check(
    report: VerifyReport | None,
    route: Route,
    request: PlanRequest,
    layers: LayerStore | None,
    read: Mapping[str, str] | None = None,
    unread: Sequence[str] = (),
    looked_for: Collection[str] = (),
) -> VerifyReport | None:
    """`report` with check 13: whether the line is off what the runner asked it to stay off.

    Of the line the plan ends with, drawn or supplied. `unread` is why a name closed nothing.
    Without `layers` no street can be looked for, and what an earlier check found of them stands:
    of those in `looked_for`, and no other name is passed by it.
    """
    if report is None:
        return None
    was = next((check for check in report.results if check.number == 13), None)
    rest = [check for check in report.results if check.number != 13]
    if not (request.avoid_names or request.avoid_polygons):
        return report if was is None else report.model_copy(update={"results": rest})
    found: list[str] = []
    unread = list(unread)
    if layers is not None:
        read = read or {}
        for name, runs in _runs_by_name(route, request.avoid_names, layers, read):
            found.append(f"{sum(m for _, m in runs):.0f} m along {_shown(name, read)}")
        if request.avoid_names and not _has_ways(route, layers):
            unread.append("there is no map here to look for the streets to avoid on")
    else:
        before = was.detail or "" if was is not None and was.status == "skipped" else ""
        if was is not None:
            found += [each for each in was.offenders if _IN_AN_AREA not in each]
        unread += [before] if before else []
        new = [name for name in request.avoid_names if was is None or name not in looked_for]
        said = [f"nobody has looked for {name} on this line" for name in new]
        unread += [each for each in said if each not in before]
    if runs := _within(route, request.avoid_polygons):
        metres = max(1.0, sum(m for _, m in runs))
        named = _names_on(route, request.avoid_polygons)
        found.append(f"{metres:.0f} m{_IN_AN_AREA}{named}")
    made = check_13_off_avoided_ground(found, "; ".join(dict.fromkeys(unread)) or None)
    return report.model_copy(
        update={"results": sorted([*rest, made], key=lambda check: check.number)}
    )


_IN_AN_AREA = " in an area to avoid"


def names_noted(names: Sequence[str], said: Iterable[str]) -> set[str]:
    """Which of `names` a plan's notes and warnings, `said`, have an answer for. Each name that is
    looked up leaves one (`polygons_for_names`), so one without was added since."""
    told = [each[:1].lower() + each[1:] for each in said]
    return {name for name in names if any(t.startswith(f"{AVOID_SAID}{name!r}") for t in told)}


def _has_ways(route: Route, layers: LayerStore) -> bool:
    try:
        layers.ways_in_corridor(corridor(route, buffer_m=2 * BESIDE_M))
    except (LayerNotFound, FileNotFoundError, KeyError):
        return False
    return True


def marked_against(
    attempts: Sequence[Attempt],
    route: Route,
    request: PlanRequest,
    layers: LayerStore | None = None,
    read: Mapping[str, str] | None = None,
) -> list[Attempt]:
    """`attempts`, with each way that goes against what is asked of the run now saying so.

    The rounds draw their ways under the request as it was. A runner who then drew an area to
    stay out of was offered, and could put in with one click, the way that ran through it
    (results/186). Without `layers` no street can be looked up, and what was said of one stands.
    """
    if not (request.avoid_polygons or request.avoid_names or request.via):
        return [_said_against(each, [None] * len(each.options)) for each in attempts]
    return [
        _said_against(
            each,
            [_against(option, each, route, request, layers, read or {}) for option in each.options],
        )
        for each in attempts
    ]


def _said_against(tried: Attempt, said: Sequence[str | None]) -> Attempt:
    if all(option.against == why for option, why in zip(tried.options, said, strict=True)):
        return tried
    options = [
        option.model_copy(update={"against": why})
        for option, why in zip(tried.options, said, strict=True)
    ]
    return tried.model_copy(update={"options": options})


def _against(
    option: Alternative,
    tried: Attempt,
    route: Route,
    request: PlanRequest,
    layers: LayerStore | None,
    read: Mapping[str, str],
) -> str | None:
    if len(option.points) < 2 or option.since == "taken":
        return None
    way = Route(id=route.id, points=normalize([(*p, None) for p in option.points]))
    if _within(way, request.avoid_polygons):
        return f"it runs {THROUGH_SAID}"
    if request.avoid_names and layers is None and (option.against or "").endswith(NAMED_SAID):
        return option.against
    for name, _ in _runs_by_name(way, request.avoid_names, layers, read):
        return f"it runs along {_shown(name, read)}{NAMED_SAID}"
    if tried.start_m is None or tried.end_m is None or not request.via:
        return None
    found = way_on(route, option, tried.start_m, tried.end_m)
    if found is None:
        return None
    return past_a_via(route, found[0], found[1], way, request.via)


def past_a_via(
    route: Route, start_m: float, end_m: float, way: Route, vias: Sequence[LatLon]
) -> str | None:
    """The first point asked for that `route` goes by, and would not with `way` put in there."""
    left = [p for p in route.points if p.cum_dist_m < start_m]
    right = [p for p in route.points if p.cum_dist_m > end_m]
    parts = [part for part in (left, way.points, right) if part]
    for number, via in enumerate(vias, 1):
        passed = off_line_m(route.points, via.lat, via.lon) <= MAX_MISS_M
        if passed and all(off_line_m(part, via.lat, via.lon) > MAX_MISS_M for part in parts):
            return f"it goes past via point {number} ({via.lat:.5f}, {via.lon:.5f}) and not by it"
    return None


def metres_along(
    route: Route, names: Sequence[str], layers: LayerStore | None, read: Mapping[str, str]
) -> float:
    """How much of the route runs along the streets it was to stay off."""
    return sum(m for _, runs in _runs_by_name(route, names, layers, read) for _, m in runs)


def on_the_line(route: Route, names: Sequence[str], layers: LayerStore | None) -> set[str]:
    """Which of `names`, as they were typed, the route runs along."""
    return {name for name, _ in _runs_by_name(route, names, layers, {})}


def _runs_by_name(
    route: Route, names: Sequence[str], layers: LayerStore | None, read: Mapping[str, str]
) -> list[tuple[str, list[tuple[float, float]]]]:
    if not names or layers is None or len(route.points) < 2:
        return []
    try:
        ways = layers.ways_in_corridor(corridor(route, buffer_m=2 * BESIDE_M))
    except (LayerNotFound, FileNotFoundError, KeyError):
        return []
    tags = frame_tags(ways, only=("name", "ref", "highway"))
    shapes = ways.geometry.to_numpy()
    # As a name was looked up when the line was drawn: what is near its ends comes first.
    first, last = route.points[0], route.points[-1]
    ends = corridor_polygon(
        ground([LatLon(lat=p.lat, lon=p.lon) for p in (first, last)], NAME_SEARCH_M)
    )
    out = []
    for name in names:
        rows = own_rows(read.get(name, name), tags, shapes, near=ends).rows
        if not rows.any():
            continue
        near_m = beside_m(
            [tag.get("highway") for tag, mine in zip(tags, rows, strict=True) if mine]
        )
        if runs := _runs(route, shapes[rows], near_m):
            out.append((name, runs))
    return out


def _runs(route: Route, street: Any, near_m: float) -> list[tuple[float, float]]:
    """Where the line is on the street or within `near_m` of it for `RUN_M` or more: (from metre,
    metres)."""
    to = transformer_to(local_crs(route)).transform
    line = shapely.linestrings(
        np.stack(to([p.lon for p in route.points], [p.lat for p in route.points]), axis=1)
    )
    steps = steps_beside(
        np.array([line], dtype=object), shapely.transform(street, to, interleaved=False), near_m
    )
    if not len(steps.lines):
        return []
    lengths = shapely.length(steps.lines)
    starts = np.r_[0.0, np.cumsum(lengths)[:-1]]
    # The route's own metres, which the plan's kilometres are.
    starts = starts * route.length_m / max(float(lengths.sum()), 1.0)
    edges = np.flatnonzero(np.diff(np.r_[False, steps.parallel, False].astype(np.int8)))
    runs: list[tuple[float, float]] = []
    ended = -math.inf
    for a, b in zip(edges[::2], edges[1::2], strict=True):
        length = float(lengths[a:b].sum())
        if starts[a] - ended <= JOINED_M:
            at, before = runs.pop()
            runs.append((at, before + float(starts[a] - ended) + length))
        else:
            runs.append((float(starts[a]), length))
        ended = float(starts[a]) + length
    return [(at, length) for at, length in runs if length >= RUN_M]


def cost_of_avoiding(
    names: Sequence[str], with_m: float, without_m: float, tolerance_pct: float
) -> str | None:
    """What staying off cost, when it is more than the runner said a detour may be.

    Both are the router's first line, not the route: the rounds move the route for other
    reasons, and the difference would then be theirs too.
    """
    if without_m <= 0 or with_m <= without_m * (1 + tolerance_pct / 100.0):
        return None
    return (
        f"{COST_SAID}{' and '.join(names)} makes the router's line {with_m / 1000:.1f} km "
        f"instead of {without_m / 1000:.1f} km. That is more than the {tolerance_pct:g}% longer "
        "you accept for a detour."
    )


__all__ = [
    "STILL_THERE_SAID",
    "THROUGH_SAID",
    "avoided_spans",
    "still_there",
    "with_avoided_check",
    "marked_against",
    "through_areas",
    "AVOID_SAID",
    "BESIDE_M",
    "COST_SAID",
    "GAVE_WAY_SAID",
    "LOST_LOCK_SAID",
    "OPENED_NEAR_M",
    "OPENED_SAID",
    "along_avoided",
    "cost_of_avoiding",
    "draw_staying_off",
    "metres_along",
    "names_noted",
    "on_the_line",
    "open_if_shut",
    "policy_for",
    "price_avoiding",
    "with_places",
    "reach_m",
    "readings",
    "said_of_drawing",
]
