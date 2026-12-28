"""Editing a plan that already exists (scope 7.8, 10.3).

Scope 10.3's direct manipulation is five gestures - lock, unlock, choose an alternative,
add a via point, draw an avoid polygon - and every one of them is a write to a stored plan
rather than a new one. These tests are the CLI-shaped half of that: `ui/README.md` claims
"what is missing is the endpoints and the map interactions, not the capability", and this
file is where that claim is either true or gets fixed.
"""

from __future__ import annotations

import math
from datetime import date
from itertools import pairwise

import pytest
from pydantic import ValidationError

from longrun.core.geo.gpx import densify, haversine_m, joined
from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.models.request import LockedRange, PlanRequest, TimeWindow
from longrun.core.plan.edits import rejoin
from longrun.core.plan.scratchpad import Scratchpad


def _request() -> PlanRequest:
    return PlanRequest(
        date=date(2026, 3, 15),
        start=LatLon(lat=37.77, lon=-122.42),
        end=LatLon(lat=37.79, lon=-122.40),
    )


def _pad() -> Scratchpad:
    return Scratchpad(plan_id="p", request=_request())


def _straight_route(points: int = 12, step_m: float = 100.0) -> Route:
    """A line due east, spaced so `segment_route` makes more than one segment of it."""
    return Route(
        id="edit",
        points=[
            RoutePoint(lat=37.77, lon=-122.42 + index * 0.00114, cum_dist_m=index * step_m)
            for index in range(points)
        ],
    )


# --- M11.1: a lock says who wrote it -----------------------------------------


def test_a_lock_a_runner_set_and_one_the_loop_set_are_different_locks() -> None:
    """The discriminator "unlock what I locked" needs, and did not have.

    Both used to be a `LockedRange` with prose in `reason`, so the only way to tell them
    apart was to parse `"round 3: rerouted"` - a string the sheet is free to rephrase.
    """
    pad = _pad()
    pad.lock(0.0, 100.0, reason="I always run this bit")
    pad.lock(200.0, 300.0, reason="round 1: rerouted", source="loop")

    assert [lock.source for lock in pad.locked] == ["user", "loop"]


def test_a_lock_that_came_in_on_the_request_is_the_runners() -> None:
    """`PlanRequest.locked` is the request, so nobody but the runner put it there."""
    request = _request().model_copy(update={"locked": [LockedRange(start_m=0.0, end_m=50.0)]})
    assert request.locked[0].source == "user"


def test_a_lock_source_outside_the_two_that_exist_is_refused() -> None:
    """A third author would silently widen what `unlock(source=...)` leaves behind."""
    with pytest.raises(ValidationError):
        LockedRange(start_m=0.0, end_m=10.0, source="api")  # type: ignore[arg-type]


# --- M11.2: and a lock can be taken off again ---------------------------------


def _spans(pad: Scratchpad) -> list[tuple[float, float]]:
    return [(lock.start_m, lock.end_m) for lock in pad.locked]


def test_unlocking_a_whole_lock_removes_it() -> None:
    pad = _pad()
    pad.lock(1000.0, 2000.0)
    freed = pad.unlock(900.0, 2100.0)

    assert _spans(pad) == []
    assert [(f.start_m, f.end_m) for f in freed] == [(1000.0, 2000.0)]


def test_unlocking_the_middle_of_a_lock_leaves_the_ends_locked() -> None:
    """A runner who frees 2-3 km of a 0-10 km lock has said nothing about the other nine.

    Dropping the whole entry would reopen them to the next round's reroute, which is the
    failure scope 8.4's auto-lock exists to prevent, arriving through the undo button.
    """
    pad = _pad()
    pad.lock(0.0, 10_000.0, reason="my usual out-and-back")
    pad.unlock(2000.0, 3000.0)

    assert _spans(pad) == [(0.0, 2000.0), (3000.0, 10_000.0)]
    assert {lock.reason for lock in pad.locked} == {"my usual out-and-back"}


def test_a_trimmed_lock_keeps_the_author_it_had() -> None:
    """Still that lock: narrowing a range the loop wrote does not make it the runner's."""
    pad = _pad()
    pad.lock(0.0, 1000.0, reason="round 1: rerouted", source="loop")
    pad.unlock(500.0, 2000.0)

    assert _spans(pad) == [(0.0, 500.0)]
    assert pad.locked[0].source == "loop"


def test_unlocking_what_i_locked_leaves_the_loops_own_reroute_standing() -> None:
    """The gesture M11.1 exists for, and the whole reason `source` is on the model."""
    pad = _pad()
    pad.lock(0.0, 1000.0, reason="I always run this bit")
    pad.lock(500.0, 1500.0, reason="round 1: rerouted", source="loop")

    freed = pad.unlock(0.0, 2000.0, source="user")

    assert _spans(pad) == [(500.0, 1500.0)]
    assert [f.source for f in freed] == ["user"]


def test_a_lock_that_does_not_overlap_is_left_alone() -> None:
    pad = _pad()
    pad.lock(0.0, 1000.0)
    assert pad.unlock(1000.0, 2000.0) == []
    assert _spans(pad) == [(0.0, 1000.0)]


def test_unlocking_nothing_is_an_error_rather_than_a_silent_no_op() -> None:
    """The same rule `LockedRange` applies to a lock: a zero-length range is a mistake."""
    pad = _pad()
    with pytest.raises(ValueError, match="positive length"):
        pad.unlock(1000.0, 1000.0)


def test_an_unlocked_range_stops_excluding_its_segments() -> None:
    """The point of all of it: `locked_ids` is what keeps a span out of the worst-N."""
    from longrun.core.geo.segments import segment_route

    pad = _pad()
    route = _straight_route()
    pad.route = route
    pad.segments = segment_route(route)
    pad.lock(0.0, route.length_m)
    assert pad.locked_ids(), "the lock covers the route"

    pad.unlock(0.0, route.length_m)
    assert pad.locked_ids() == frozenset()


# --- M11.4: a stored request gets an owner ------------------------------------


def test_a_via_point_lands_on_the_request_the_loop_actually_reads() -> None:
    """`agent.loop` builds `[request.start, *request.via, request.end]`, so a via anywhere
    else is a via the next round will not route through. That is why the owner is the
    scratchpad's request and not a caller's copy of it."""
    pad = _pad()
    pad.route = _straight_route()
    pad.add_via(LatLon(lat=37.77, lon=-122.4155))

    assert [(p.lat, p.lon) for p in pad.request.via] == [(37.77, -122.4155)]


def test_a_via_is_inserted_where_it_falls_along_the_line_not_appended() -> None:
    """`via` is ordered and the router draws through it in order, so appending a point that
    belongs at 300 m to a list whose last entry is at 900 m asks for an out-and-back."""
    pad = _pad()
    route = _straight_route()
    pad.route = route
    far = LatLon(lat=37.77, lon=route.points[9].lon)
    near = LatLon(lat=37.77, lon=route.points[3].lon)

    pad.add_via(far)
    index = pad.add_via(near)

    assert index == 0
    assert [p.lon for p in pad.request.via] == [near.lon, far.lon]


def test_a_via_added_before_there_is_a_line_is_appended_in_the_order_given() -> None:
    """Generate mode: the runner is still naming points, and the order they name them in is
    the order they meant. There is nothing to project onto and nothing to guess."""
    pad = _pad()
    pad.add_via(LatLon(lat=37.79, lon=-122.40))
    pad.add_via(LatLon(lat=37.78, lon=-122.41))

    assert [p.lat for p in pad.request.via] == [37.79, 37.78]


def test_adding_a_via_does_not_quietly_throw_away_the_line() -> None:
    """A line that no longer passes through every via is exactly what `gpx_verify` is for.
    Blanking the route here would destroy the geometry the edit is meant to refine, before
    anything has been drawn to replace it."""
    pad = _pad()
    route = _straight_route()
    pad.route = route
    pad.add_via(LatLon(lat=37.78, lon=-122.415))

    assert pad.route is route


def test_a_via_can_be_placed_at_a_distance_the_caller_names() -> None:
    """The map gesture gives a position; a CLI gives a kilometre mark. Both are answers."""
    pad = _pad()
    route = _straight_route()
    pad.route = route
    pad.add_via(LatLon(lat=37.77, lon=route.points[9].lon))
    index = pad.add_via(LatLon(lat=37.80, lon=-122.30), at_m=50.0)

    assert index == 0, "placed by the distance given, not by where the point itself is"


# --- M11.6: the start window reaches the sweep --------------------------------


def test_a_start_window_is_read_off_the_command_line() -> None:
    from datetime import time

    from longrun.planning import read_window

    assert read_window("05:30-09:00") == TimeWindow(earliest=time(5, 30), latest=time(9))


def test_no_start_window_is_not_an_all_day_one() -> None:
    """ "I have not fixed an hour" and "any hour" are different requests, and a scorer that
    could not tell them apart would sweep forty-eight candidates for a runner who simply
    named a time."""
    from longrun.planning import read_window

    assert read_window(None) is None
    assert read_window("") is None


def test_an_unreadable_start_window_is_refused_rather_than_being_ignored() -> None:
    """The failure of ignoring it is silent: the plan is scored at the default hour and the
    sweep answers a question about a window nobody gave."""
    from longrun.planning import BadRequest, read_window

    with pytest.raises(BadRequest):
        read_window("half past five until nine")
    with pytest.raises(BadRequest):
        read_window("09:00-05:00")


def test_a_request_may_not_carry_a_start_time_and_a_window_at_once() -> None:
    """Scope 6.1 offers one or the other. `PlanRequest` has refused both since M1, which is
    why `longrun plan` drops the start time when a window is given rather than keeping the
    default 07:00 and quietly contradicting it."""
    from datetime import time

    with pytest.raises(ValidationError, match="not both"):
        PlanRequest(
            date=date(2026, 3, 15),
            start=LatLon(lat=37.77, lon=-122.42),
            end=LatLon(lat=37.79, lon=-122.40),
            start_time=time(7),
            start_window=TimeWindow(earliest=time(5), latest=time(9)),
        )


# --- M34: a line shaped to a distance keeps its length when it is drawn again ------------


def test_a_redraw_passes_the_points_that_gave_the_line_its_length() -> None:
    from typing import Any

    from longrun.core.models.geometry import LatLon
    from longrun.core.plan.edits import redraw
    from longrun.core.routing.base import NoRouteError

    pad = _pad()
    line = _straight_route(80)
    pad.route = line
    ends = (line.points[0], line.points[-1])
    shape, theirs = line.points[20], line.points[60]
    pad.request = pad.request.model_copy(
        update={
            "start": LatLon(lat=ends[0].lat, lon=ends[0].lon),
            "end": LatLon(lat=ends[1].lat, lon=ends[1].lon),
            "via": [LatLon(lat=theirs.lat, lon=theirs.lon)],
            "shape_via": [LatLon(lat=shape.lat, lon=shape.lon)],
        }
    )

    class Asked:
        def __init__(self, closed: bool) -> None:
            self.calls: list[list[LatLon]] = []
            self.closed = closed

        def route(self, points: list[LatLon], **_: Any) -> Route:
            self.calls.append(points)
            if self.closed and len(points) == 4:
                raise NoRouteError(points[0], points[1])
            return line

    drawn = Asked(closed=False)
    redraw(pad, drawn)  # type: ignore[arg-type]
    assert [p.lat for p in drawn.calls[0]] == [ends[0].lat, shape.lat, theirs.lat, ends[1].lat]

    # The runner closed the street a shaping point is on: ours gives way, theirs does not.
    closed = Asked(closed=True)
    redraw(pad, closed)  # type: ignore[arg-type]
    assert [p.lat for p in closed.calls[-1]] == [ends[0].lat, theirs.lat, ends[1].lat]


# --- a detour knows its way ids too (ADR 0090) --------------------------------


def _on(route: Route, way: int | None) -> Route:
    return route.model_copy(
        update={"points": [p.model_copy(update={"way_id": way}) for p in route.points]}
    )


def test_a_detour_cut_into_a_drawn_line_keeps_the_way_every_point_is_on() -> None:
    """A line that lost its way ids at a splice is matched to the map again, and that was two
    of a candidate's ten seconds on a 23 km loop."""
    line, ends = _on(_straight_route(), 10), _straight_route().points[3:7]
    aside = [
        ends[0],
        *(p.model_copy(update={"lat": p.lat + 0.001}) for p in ends[1:3]),
        ends[3],
    ]
    detour = _on(Route(id="d", points=aside), 20)

    out, start_m, end_m = rejoin(line, 3, 6, detour)
    assert (start_m, end_m) == (line.points[3].cum_dist_m, line.points[6].cum_dist_m)

    # Where the lines meet, the point is on the way being entered.
    assert [p.way_id for p in out.points] == [10, 10, 10, 20, 20, 20, 10, 10, 10, 10, 10, 10]
    marks = [p.cum_dist_m for p in out.points]
    assert marks == sorted(marks) and out.length_m > line.length_m


def test_a_detour_nobody_matched_leaves_the_line_to_be_matched() -> None:
    line = _on(_straight_route(), 10)
    detour = _on(Route(id="d", points=_straight_route().points[3:7]), None)
    assert None in {p.way_id for p in rejoin(line, 3, 6, detour)[0].points}


# --- a detour that starts by going back (review #10) ----------------------------


def _street(*corners: tuple[float, float], way: int) -> list[tuple[float, float, int]]:
    """Points every 20 m or so between corners given in metres east and north."""
    out: list[tuple[float, float, int]] = []
    for (x0, y0), (x1, y1) in zip(corners[:-1], corners[1:], strict=True):
        steps = max(1, round(max(abs(x1 - x0), abs(y1 - y0)) / 20))
        out += [(x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps, way) for i in range(steps)]
    return [*out, (*corners[-1], way)]


def _drawn(points: list[tuple[float, float, int]]) -> Route:
    """A line from metres east and north of a corner in Kansas City."""
    per_lon = 111_195.0 * math.cos(math.radians(39.0))
    placed = [
        RoutePoint(lat=39.0 + y / 111_195.0, lon=-94.6 + x / per_lon, way_id=way)
        for x, y, way in points
    ]
    return Route(id="r", points=joined(placed))


def _index(route: Route, at_m: float) -> int:
    return next(i for i, p in enumerate(route.points) if p.cum_dist_m >= at_m - 1)


def _passes(route: Route, x: float, y: float) -> int:
    """How many separate times a line comes within 3 m of a place."""
    spot = _drawn([(x, y, 0), (x + 1000, y, 0)]).points[0]
    near = [haversine_m(p.lat, p.lon, spot.lat, spot.lon) < 3 for p in densify(route.points, 4.0)]
    return sum(now and not before for before, now in zip([False, *near[:-1]], near, strict=True))


def test_a_detour_leaves_and_rejoins_at_the_last_corner_it_shares() -> None:
    """The line runs 2 km east. The detour asked for between 1000 and 1200 m goes back 200 m,
    round by the next street, and overshoots 100 m before it comes back."""
    line = _drawn(_street((0, 0), (2000, 0), way=1))
    a, b = (_index(line, m) for m in (1000, 1200))
    detour = _drawn(
        _street((1000, 0), (800, 0), way=1)
        + _street((800, 0), (800, 150), (1300, 150), (1300, 0), way=2)
        + _street((1300, 0), (1200, 0), way=1)
    )

    out, start_m, end_m = rejoin(line, a, b, detour)

    assert (start_m, end_m) == pytest.approx((800, 1300), abs=6)
    assert out.length_m == pytest.approx(2000 + 300, abs=10)
    assert _passes(out, 900, 0) == 0 and _passes(out, 1250, 0) == 0
    assert _passes(out, 700, 0) == 1 and _passes(out, 1400, 0) == 1
    # Every point still knows its way, so the line is not matched to the map again.
    detoured = [p.way_id for p in out.points if 805 < p.cum_dist_m < 1595]
    kept = [p.way_id for p in out.points if not 795 < p.cum_dist_m < 1605]
    assert set(detoured) == {2} and set(kept) == {1}


def test_a_detour_is_not_cut_back_past_somewhere_the_line_must_go() -> None:
    """A lock ends at 900 m, or the runner's own point is there: the line still goes to it."""
    line = _drawn(_street((0, 0), (2000, 0), way=1))
    a, b = (_index(line, m) for m in (1000, 1200))
    detour = _drawn(
        _street((1000, 0), (800, 0), way=1)
        + _street((800, 0), (800, 150), (1200, 150), (1200, 0), way=2)
    )

    out, start_m, _ = rejoin(line, a, b, detour, low_m=900.0)

    assert start_m == pytest.approx(900, abs=6)
    assert _passes(out, 895, 0) >= 1 and _passes(out, 950, 0) == 0
    # The 100 m between the lock and the corner is run twice, and the 100 m after is not.
    assert out.length_m == pytest.approx(900 + 100 + 150 + 400 + 150 + 800, abs=10)


def test_a_detour_that_only_crosses_the_line_again_is_left_as_it_was_drawn() -> None:
    """It passes over the line at 600 m, which may be a bridge, and never runs along it."""
    line = _drawn(_street((0, 0), (2000, 0), way=1))
    a, b = (_index(line, m) for m in (1000, 1200))
    detour = _drawn(
        _street((1000, 0), (1000, 100), (600, 100), (600, -100), (1200, -100), (1200, 0), way=2)
    )
    _, start_m, end_m = rejoin(line, a, b, detour)
    assert (start_m, end_m) == pytest.approx((1000, 1200), abs=6)


def test_a_detour_that_ends_short_of_its_pin_is_joined_where_it_ends() -> None:
    """With the street closed at the pin the router ended 40 m on, and the line went to the
    pin and back over the same 40 m."""
    line = _drawn(_street((0, 0), (2000, 0), way=1))
    a, b = (_index(line, m) for m in (1000, 1200))
    detour = _drawn(_street((1000, 0), (1000, 150), (1240, 150), (1240, 0), way=2))

    out, start_m, end_m = rejoin(line, a, b, detour)

    assert (start_m, end_m) == pytest.approx((1000, 1240), abs=6)
    assert out.length_m == pytest.approx(2000 + 300, abs=10)
    assert _passes(out, 1220, 0) == 0


def test_a_detour_that_runs_back_at_both_ends_still_turns_at_the_corner() -> None:
    """Points as far apart as a straight street leaves them. The corner is a place on the old
    line, and trimming the far end took it for a distance along the detour and dropped it: the
    line then went across the block."""
    line = _drawn([(float(x), 0.0, 1) for x in (0, 500, 1000, 1500, 2000, 2500, 3000, 3200, 5000)])
    a, b = (_index(line, m) for m in (3000, 3200))
    detour = _drawn(
        [(3000, 0, 1), (2801, 0, 2), (2801, 150, 2), (3400, 150, 2), (3400, 0, 1), (3200, 0, 1)]
    )

    out, start_m, end_m = rejoin(line, a, b, detour)

    assert (start_m, end_m) == pytest.approx((2801, 3400), abs=6)
    assert out.length_m == pytest.approx(5000 + 300, abs=10)
    assert _passes(out, 2700, 0) == 1 and _passes(out, 2801, 75) == 1


def test_a_detour_that_only_joins_the_two_ways_past_a_turn_leaves_no_spur() -> None:
    """The line runs out to 1400 m and back. Asked from 1000 m on the way out to 1100 m on the way
    home, the router goes straight from one to the other, and the line went those 100 m out and
    back for nothing: 93 m each way in the Ozarks, where a gap was at the turn."""
    line = _drawn(_street((0, 0), (1400, 0), (0, 0), way=1))
    joins = _drawn(_street((1000, 0), (1100, 0), way=1))

    out, start_m, end_m = rejoin(line, _index(line, 1000), _index(line, 1700), joins)
    assert (start_m, end_m) == pytest.approx((1000, 1800), abs=1)
    assert out.length_m == pytest.approx(2000, abs=1)
    assert _passes(out, 950, 0) == 2 and _passes(out, 1050, 0) == 0

    # The same from the far side of it: 1100 m going out, and 1000 m coming home.
    joins = _drawn(_street((1100, 0), (1000, 0), way=1))
    out, start_m, end_m = rejoin(line, _index(line, 1100), _index(line, 1800), joins)
    assert (start_m, end_m) == pytest.approx((1000, 1800), abs=1)
    assert out.length_m == pytest.approx(2000, abs=1)

    # And as far as somewhere the line has to go, which it still goes to and back from.
    joins = _drawn(_street((1000, 0), (1100, 0), way=1))
    out, _, end_m = rejoin(line, _index(line, 1000), _index(line, 1700), joins, high_m=1740.0)
    assert end_m <= 1740.0 and out.length_m == pytest.approx(2120, abs=12)


# --- locks when the line under them moves ------------------------------------


def _line(lats: list[float], step: float = 0.001) -> Route:
    from longrun.core.geo.gpx import normalize

    return Route(
        id="r", points=normalize([(lat, -94.6 + i * step, None) for i, lat in enumerate(lats)])
    )


def test_an_unlock_in_the_figures_shown_leaves_nothing_locked() -> None:
    """Every message gives a lock in whole metres. Unlocked by them, 0.4 m of it stayed, and the
    sheet said that a gap was left open "because you locked 9140-9140 m"."""
    from longrun.core.plan.edits import unlock_range

    for start, end in ((9139.6, 9339.6), (1000.4, 2000.4), (999.5, 2000.5), (10.0, 20.0)):
        lock = LockedRange(start_m=start, end_m=end)
        shown = [float(each) for each in f"{start:.0f}-{end:.0f}".split("-")]
        assert unlock_range([lock], *shown) == ([], [lock]), (start, end)
    # What is really left of one is still locked.
    kept, _ = unlock_range([LockedRange(start_m=1000.0, end_m=2000.0)], 1002.0, 1998.0)
    assert [(k.start_m, k.end_m) for k in kept] == [(1000.0, 1002.0), (1998.0, 2000.0)]


def test_a_lock_after_a_splice_moves_with_its_ground() -> None:
    from longrun.core.plan.edits import locks_after_splice

    locks = [
        LockedRange(start_m=0, end_m=500),
        LockedRange(start_m=2000, end_m=2400, reason="the bridge", source="loop"),
        LockedRange(start_m=900, end_m=1500),
    ]
    moved = locks_after_splice(locks, 1000, 1200, 300.0)

    assert [(k.start_m, k.end_m) for k in moved] == [(0, 500), (2300, 2700), (900, 1800)]
    assert (moved[1].reason, moved[1].source) == ("the bridge", "loop")


def test_a_lock_wholly_inside_a_replaced_stretch_is_gone_or_the_new_stretch() -> None:
    """Its ground is not on the line any more, so nothing may still claim to hold it still."""
    from longrun.core.plan.edits import locks_after_splice

    inside = [LockedRange(start_m=1010, end_m=1020)]
    assert locks_after_splice(inside, 1000, 1200, 300.0) == []


def test_a_redraw_is_pinned_to_a_locked_stretch() -> None:
    """Scope 6.4: a locked range is excluded from rerouting, by a redraw as by the loop."""
    from longrun.core.plan.edits import redraw_waypoints

    line = _line([39.0] * 41)
    first, last = line.points[0], line.points[-1]
    request = PlanRequest(
        date=date(2026, 9, 1),
        start=LatLon(lat=first.lat, lon=first.lon),
        end=LatLon(lat=last.lat, lon=last.lon),
        via=[LatLon(lat=39.0, lon=line.points[30].lon)],
    )
    assert redraw_waypoints(request, line) == [request.start, *request.via, request.end]

    held = request.model_copy(update={"locked": [LockedRange(start_m=800, end_m=1400)]})
    pinned = redraw_waypoints(held, line)
    assert len(pinned) > 4
    assert pinned[-2] == request.via[0], "the lock comes before the via, as the line runs"
    lons = [p.lon for p in pinned]
    assert lons == sorted(lons)


def test_a_redraw_that_goes_round_a_block_between_two_pins_keeps_the_locked_street() -> None:
    """Phoenix, 28 December: 260 m of a locked street came back as 870, and the lock was dropped."""
    from typing import Any

    from longrun.core.geo.gpx import normalize
    from longrun.core.plan.edits import redraw, relocate_locks
    from longrun.core.plan.scratchpad import Scratchpad

    line = _line([39.0] * 41)
    first, last = line.points[0], line.points[-1]
    lock = LockedRange(start_m=0, end_m=line.points[20].cum_dist_m)
    request = PlanRequest(
        date=date(2026, 9, 1),
        start=LatLon(lat=first.lat, lon=first.lon),
        end=LatLon(lat=last.lat, lon=last.lon),
        locked=[lock],
    )

    class RoundTheBlock:
        def route(self, points: list[LatLon], **_: Any) -> Route:
            on = [(p.lat, p.lon, None) for p in line.points]
            lap = [(39.004, on[12][1], None), (39.004, on[8][1], None), on[8]]
            return Route(id="new", points=normalize([*on[:13], *lap, *on[9:]]))

    def drawn(**asked: Any) -> Route:
        made = request.model_copy(update=asked)
        pad = Scratchpad(plan_id="p", request=made, route=line)
        return redraw(pad, RoundTheBlock())  # type: ignore[arg-type]

    kept = drawn()
    assert kept.length_m == pytest.approx(line.length_m, abs=1.0)
    assert relocate_locks([lock], line, kept)[1] == []

    # An area drawn over the lock is the newer wish: the line is the router's, and it is said.
    west, east = line.points[4].lon, line.points[6].lon
    ring = [[west, 38.9], [east, 38.9], [east, 39.1], [west, 39.1], [west, 38.9]]
    shut = drawn(avoid_polygons=[{"type": "Polygon", "coordinates": [ring]}])
    assert shut.length_m > line.length_m + 500
    assert len(relocate_locks([lock], line, shut)[1]) == 1


def test_locks_follow_a_redrawn_line_and_a_lost_one_is_named() -> None:
    from longrun.core.plan.edits import relocate_locks

    before = _line([39.0] * 21)
    # The first five steps swing north and back, so everything after is further along.
    after = _line([39.0, 39.002, 39.002, 39.002, 39.0, *[39.0] * 16])
    end = before.points[12].cum_dist_m
    held = LockedRange(start_m=before.points[8].cum_dist_m, end_m=end)
    crossed = LockedRange(start_m=before.points[1].cum_dist_m, end_m=before.points[3].cum_dist_m)

    kept, lost = relocate_locks([held, crossed], before, after)

    (lock,) = kept
    assert lock.end_m == pytest.approx(after.points[12].cum_dist_m)
    assert lock.end_m > end
    assert len(lost) == 1 and "could not be kept" in lost[0]


def test_a_lock_keeps_what_the_new_line_still_runs_of_it() -> None:
    """An area of 30 m laid inside a lock of 3 km moved 160 m of the line and freed all of it."""
    from longrun.core.plan.edits import relocate_locks

    before = _line([39.0] * 41)
    after = _line([*[39.0] * 20, 39.002, *[39.0] * 20])
    lock = LockedRange(start_m=1000, end_m=3000, source="user", reason="mine")

    (first, then), (said,) = relocate_locks([lock], before, after)

    grew = after.length_m - before.length_m
    assert (first.start_m, then.end_m) == pytest.approx((1000, 3000 + grew), abs=1)
    west, east = before.points[19].cum_dist_m, before.points[21].cum_dist_m
    assert west - 70 < first.end_m <= west + 30 and east - 30 <= then.start_m - grew < east + 70
    assert {(part.source, part.reason) for part in (first, then)} == {("user", "mine")}
    assert "could not be kept on" in said and "The rest is still locked" in said


def test_the_parts_of_a_lock_on_laps_are_in_order_and_apart() -> None:
    """Three laps cut to two: pieces were found on laps already locked, and lay over each other."""
    from longrun.core.geo.gpx import normalize
    from longrun.core.plan.edits import relocate_locks

    block = [(39.0, -94.6), (39.0, -94.59), (39.008, -94.59), (39.008, -94.6)]

    def laps(count: int) -> Route:
        around = [(a, b, None) for a, b in [*(block * count), block[0]]]
        return Route(id="laps", points=normalize(around))

    before, after = laps(3), laps(2)
    kept, _ = relocate_locks([LockedRange(start_m=2000, end_m=6000)], before, after)
    assert kept and all(part.end_m > part.start_m for part in kept)
    assert all(a.end_m <= b.start_m for a, b in pairwise(kept))
    assert kept[-1].end_m <= after.length_m


def _there_and_back(steps: int = 20) -> Route:
    """2 km out along one street and home along it: every place on it is passed twice."""
    from longrun.core.geo.gpx import normalize

    lons = [*range(steps + 1), *range(steps - 1, -1, -1)]
    return Route(id="oab", points=normalize([(39.0, -94.6 + i * 0.00116, None) for i in lons]))


@pytest.mark.parametrize(
    ("start_m", "end_m"), [(500, 900), (2600, 3100), (1800, 2200), (10, 60), (3950, 3990)]
)
def test_a_lock_on_an_out_and_back_stays_on_its_own_leg(start_m: float, end_m: float) -> None:
    """Out, home, across the turn and at both ends. The nearest point alone put marks on
    either leg, so the way home and the turn were lost: "runs up to 0 m from it"."""
    from longrun.core.plan.edits import relocate_locks

    line = _there_and_back()
    kept, lost = relocate_locks([LockedRange(start_m=start_m, end_m=end_m)], line, line)

    assert lost == []
    assert (kept[0].start_m, kept[0].end_m) == pytest.approx((start_m, end_m), abs=1)


def test_a_lock_on_the_way_home_follows_a_line_that_grew_before_it() -> None:
    from longrun.core.geo.gpx import normalize
    from longrun.core.plan.edits import relocate_locks

    before = _there_and_back()
    # The same line with a 1 km spur on the way out, so the way home is that much later.
    out = [(p.lat, p.lon, None) for p in before.points]
    spur = [(39.0 + i * 0.0009, -94.6 + 5 * 0.00116, None) for i in (1, 2, 3, 4, 5, 4, 3, 2, 1, 0)]
    after = Route(id="oab", points=normalize([*out[:6], *spur, *out[6:]]))
    grew = after.length_m - before.length_m

    (lock,), lost = relocate_locks([LockedRange(start_m=2600, end_m=3100)], before, after)
    assert lost == []
    assert (lock.start_m, lock.end_m) == pytest.approx((2600 + grew, 3100 + grew), abs=1)


def test_a_second_lap_keeps_its_lock_on_the_second_lap() -> None:
    from longrun.core.geo.gpx import normalize
    from longrun.core.plan.edits import relocate_locks

    block = [(39.0, -94.6), (39.0, -94.59), (39.008, -94.59), (39.008, -94.6)]
    laps = Route(id="laps", points=normalize([(a, b, None) for a, b in [*block, *block, block[0]]]))
    held = LockedRange(start_m=laps.length_m * 0.6, end_m=laps.length_m * 0.7)

    (lock,), _ = relocate_locks([held], laps, laps)
    assert (lock.start_m, lock.end_m) == pytest.approx((held.start_m, held.end_m), abs=1)


def test_a_street_run_the_other_way_is_not_the_locked_one() -> None:
    from longrun.core.plan.edits import relocate_locks

    before = _line([39.0] * 21)
    turned = Route(
        id="r",
        points=[
            p.model_copy(update={"cum_dist_m": before.length_m - p.cum_dist_m})
            for p in reversed(before.points)
        ],
    )
    kept, lost = relocate_locks([LockedRange(start_m=400, end_m=900)], before, turned)
    assert kept == [] and len(lost) == 1


def test_a_via_on_the_way_home_is_pinned_after_the_turn() -> None:
    """Nearest-point put it on the way out, and the redraw was asked to double back."""
    from longrun.core.plan.edits import redraw_waypoints

    line = _there_and_back()

    def at(index: int) -> LatLon:
        return LatLon(lat=line.points[index].lat, lon=line.points[index].lon)

    request = PlanRequest(
        date=date(2026, 9, 1),
        start=at(0),
        end=at(40),
        via=[at(20), at(35)],
        locked=[LockedRange(start_m=2400, end_m=2600)],
    )
    points = redraw_waypoints(request, line)
    turn, home = points.index(request.via[0]), points.index(request.via[1])
    assert turn < home
    assert home == len(points) - 2, "the lock lies between the turn and the via on the way home"


def test_a_stretch_past_the_finish_cannot_be_locked() -> None:
    from longrun.core.plan.edits import NotAnEdit, on_line

    line = _line([39.0] * 21)
    assert on_line(line, 100, 99_999) == (100, line.length_m)
    with pytest.raises(NotAnEdit, match="m long"):
        on_line(line, 100_000, 200_000)
