"""What a plan tells the runner, and what it only writes down (ADR 0117, 0118, 0119)."""

from __future__ import annotations

import math
import random
import re
from datetime import date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import LineString

from longrun.core.export.render import sheet_segments
from longrun.core.export.sheet_html import render_html
from longrun.core.export.sheet_md import render_markdown
from longrun.core.export.worst import worst_stretches
from longrun.core.geo.gpx import joined, normalize
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.geometry import LatLon, Route, RoutePoint, Segment
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.plan import Attempt, LooseStretch, Plan
from longrun.core.models.request import LockedRange, PlanRequest
from longrun.core.models.routing import Cue, CueSheet
from longrun.core.models.transit import DepartureBoard
from longrun.core.models.verification import CheckResult, VerifyReport
from longrun.core.plan.avoided import GAVE_WAY_SAID
from longrun.core.plan.edits import _stretch_points, unlock_range, with_chosen
from longrun.core.plan.jumps import _run, moved, now_at, said_of, still_loose
from longrun.core.plan.refresh import checked_for_request
from longrun.core.plan.warnings import (
    CHECK_SAID,
    CLOSED_SAID,
    HEAT_SAID,
    HOT_SAID,
    NO_BOARD_SAID,
    OFFLINE_SAID,
    SHUT_SAID,
    SKIPPED_SAID,
    STOPPED_SAID,
    TRAFFIC_SAID,
    WATER_SAID,
    by_ferry,
    closed_first,
    explicit_warnings,
    failed_checks,
    not_by_ferry,
    of_the_checks,
    runner_must_know,
    still_told,
    told_apart,
    with_failed_checks,
)
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.verify.runner import gpx_verify
from longrun.regions.placing import Choice, Match, Named

START = datetime(2026, 3, 15, 5, 30)
SEGMENTS = [
    Segment(
        id=f"s{i:05d}",
        index=i,
        start_idx=i * 5,
        end_idx=i * 5 + 5,
        cum_start_m=i * 500.0,
        length_m=500.0,
    )
    for i in range(4)
]


def _plan(**update: Any) -> Plan:
    points = [
        RoutePoint(lat=37.77 + i * 0.0009, lon=-122.4, cum_dist_m=i * 100.0) for i in range(21)
    ]
    ends = [LatLon(lat=p.lat, lon=p.lon) for p in (points[0], points[-1])]
    fields: dict[str, Any] = {
        "id": "p1",
        "request": PlanRequest(date=date(2026, 3, 15), start=ends[0], end=ends[1]),
        "route": Route(id="r", points=points),
        "segments": SEGMENTS,
        "etas": [START + timedelta(seconds=36 * i) for i in range(21)],
        **update,
    }
    return Plan(**fields)


# --- which notes are warnings -----------------------------------------------


@pytest.mark.parametrize(
    "note",
    [
        "a preference for this run was refused: sun.hot = 5. Input should be at most 1",
        "avoid 'Ward Parkwy' was not honoured: no street called Ward Parkwy was found near this "
        "route, so it was not avoided",
        "nothing longer than 9.1 km was found",
        "scored as given, not improved: no router is running",
        "the way round km 1.0 to 2.0 was taken for the ground it leaves, and less is known of it",
        "a start at 07:00 scores better, but there was no time left to score it",
        "your floor dry_gap_hard_min is 60 min, and the plan was held to it",
        "a way round km 3.0 was drawn without your hills preference: the router has no elevation",
    ],
)
def test_what_was_asked_for_and_not_had_is_a_warning(note: str) -> None:
    told, rest = told_apart([note])
    assert runner_must_know(note) and rest == []
    assert told[0][0].isupper() and told[0].endswith(".") and not told[0].endswith("..")


@pytest.mark.parametrize(
    "note",
    [
        "step 8 skipped: no model is available to look at imagery",
        "avoid 'Main Street': closed to running along it, not to crossing it (1 piece)",
        "stopped improving after 3 round(s): nothing left to try",
        "a way round km 1.0 to 2.0 was found and not taken, because it could not be checked",
    ],
)
def test_how_a_plan_came_about_stays_a_note(note: str) -> None:
    assert told_apart([note]) == ([], [note])


def test_what_was_asked_outlives_an_edit_and_what_the_line_was_does_not() -> None:
    asked = "Avoid 'Nowhere Lane' was not honoured: no street called Nowhere Lane was found."
    line = "Nothing longer than 9.1 km was found."
    assert still_told([asked, line], [], edited=False) == [asked, line]
    # As plans stored before it was a warning have it.
    old = "per-run override refused: sun.hot = 5. Input should be at most 1"
    [kept] = still_told([], [old], edited=True)
    assert "sun.hot = 5" in kept
    assert still_told([asked, line], [], edited=True) == [asked]


def test_a_name_several_regions_have_is_said_after_a_refresh_and_an_edit() -> None:
    """The run stays where the name was taken to be, so what was settled is still so."""
    here, there = LatLon(lat=42.37, lon=-71.12), LatLon(lat=37.73, lon=-122.43)
    named = Named("stop:Civic", {"boston": Match("A", here, 0), "bayarea": Match("B", there, 0)})
    doubt = Choice("boston", ["bayarea"]).doubt(named, named.by_region["boston"])
    assert doubt is not None and "There is also B in bayarea" in doubt
    assert still_told([doubt], [], edited=False) == [doubt]
    assert still_told([doubt], [], edited=True) == [doubt]


def _beside(line: Route, start_m: float, end_m: float, off_deg: float) -> Route:
    on = [p for p in line.points if start_m <= p.cum_dist_m <= end_m]
    return Route(
        id="b",
        points=[
            RoutePoint(lat=p.lat, lon=p.lon + off_deg, cum_dist_m=i * 100.0)
            for i, p in enumerate(on)
        ],
    )


def test_a_stretch_that_joins_the_line_says_nothing_and_one_that_does_not_says_where() -> None:
    plan = _plan()
    near = _beside(plan.route, 500.0, 900.0, 0.0002)  # 18 m: the other side of the street
    assert with_chosen(plan, 500.0, 900.0, near, "mine")[0].loose == []

    half = _beside(plan.route, 500.0, 900.0, 0.0)
    last = half.points[-1].model_copy(update={"lon": half.points[-1].lon + 0.001})
    half = half.model_copy(update={"points": [*half.points[:-1], last]})
    stored, line = with_chosen(plan, 500.0, 900.0, half, "mine")
    [said] = said_of(still_loose(stored.loose, line, None), line)
    [lock] = stored.request.locked
    assert lock.end_m == pytest.approx(900.0 + line.length_m - plan.route.length_m)
    assert said.startswith(f"The line jumps 88 m at km {lock.end_m / 1000:.2f}: ")
    assert f"Replace 500 to {lock.end_m:.0f} m" in said


def _loose() -> tuple[Any, Route, LooseStretch]:
    """A stretch 88 m east of the line, from 500 to 900 m of it, which jumps at both ends."""
    plan = _plan()
    stored, line = with_chosen(plan, 500.0, 900.0, _beside(plan.route, 500.0, 900.0, 0.001), "x")
    [loose] = stored.loose
    assert [jump.gap_m for jump in loose.jumps] == [pytest.approx(88, abs=1)] * 2
    return stored.model_copy(update={"route": line}), line, loose


def test_a_jump_is_said_until_the_line_no_longer_makes_it() -> None:
    """It was said until the next edit, wherever that was, and the jump stayed in the line."""
    plan, line, loose = _loose()
    [before] = said_of(still_loose([loose], line, None), line)

    # Another stretch is replaced, by a longer one, before it: the jump has other metres.
    round_it = _beside(plan.route, 90.0, 310.0, 0.0)
    wide = [p.model_copy(update={"lon": p.lon + 0.0004}) for p in round_it.points[1:-1]]
    round_it = round_it.model_copy(
        update={"points": [round_it.points[0], *wide, round_it.points[-1]]}
    )
    after, longer = with_chosen(plan, 100.0, 300.0, round_it, "y")
    grew = longer.length_m - line.length_m
    assert after.loose == moved([loose], lambda at_m: at_m + grew) and grew > 10
    [said] = said_of(still_loose(after.loose, longer, None), longer)
    assert f"at km {(500 + grew) / 1000:.2f} and " in said and "at km 0.50 and " in before

    # A redraw comes to the stretch another way and puts it back from where the lock begins.
    [begins] = [p for p in _stretch_points(line, 500.0, 501.0) if p.cum_dist_m == 500.0]
    kept = [p for p in line.points if p.cum_dist_m > 500.0]
    west = [begins.model_copy(update={"lon": begins.lon - d, "cum_dist_m": 0.0}) for d in (3e-3,)]
    redrawn = line.model_copy(update={"points": joined([*west, begins, *kept])})
    assert len(still_loose([loose], redrawn, None)[0].jumps) == 2


def test_a_jump_that_was_mended_is_not_said() -> None:
    plan, line, loose = _loose()
    # The line as it was before, and one jump of the two: what is left is said alone.
    assert still_loose([loose], _plan().route, None) == []
    end = loose.jumps[1]
    half = [p for p in line.points if p.lon == line.points[0].lon or p.cum_dist_m > 700.0]
    [left] = still_loose([loose], line.model_copy(update={"points": joined(half)}), None)
    assert [jump.line for jump in left.jumps] == [end.line]

    # Replaced by what the runner drew over the jumps: that is theirs to be told of afresh.
    ends = loose.jumps[1].line
    last = next(p.cum_dist_m for p in line.points if p.cum_dist_m > 900 and p.lat >= ends.lat)
    again, _ = with_chosen(plan, 400.0, last + 100, _beside(_plan().route, 400, 1000, 0.0), "z")
    assert loose not in again.loose


def test_a_jump_along_a_street_is_none() -> None:
    """Joined by a straight street, it was mended, and the line runs there as it did."""
    _, line, loose = _loose()
    first = loose.jumps[0]

    class _Streets:
        def ways_in_corridor(self, corridor: object) -> Any:
            street = [(p.lon, p.lat) for p in (first.line, first.stretch)]
            return gpd.GeoDataFrame({"way_id": [1]}, geometry=[LineString(street)], crs=4326)

    streets: Any = _Streets()
    [left] = still_loose([loose], line, streets)
    assert [jump.line for jump in left.jumps] == [loose.jumps[1].line]


def test_a_jump_where_the_line_comes_by_again_keeps_its_own_metres() -> None:
    """The runner was told to replace 443 to 2136 m of a 2 km loop, for a stretch of 5 to 443 m."""
    side, off = 500.0, 90.0
    around = [(0.0, 0.0), (0.0, side), (side, side), (side, 0.0), (0.0, 0.0)]
    square = [(a, b) for a, b in zip(around[:-1], around[1:], strict=True)]
    north, east = 1 / 111_195, 1 / (111_195 * math.cos(math.radians(37.78)))

    def route(metres: list[tuple[float, float]]) -> Route:
        places = [(37.78 + y * north, -122.4 + x * east, None) for x, y in metres]
        return Route(id="square", points=normalize(places))

    steps = [i / 25 for i in range(25)]
    loop = [(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t) for a, b in square for t in steps]
    plan = _plan().model_copy(update={"route": route([*loop, (0.0, 0.0)])})
    # Its way in lies on the last side, which the line comes home along.
    inside = route([(off, y) for y in range(0, 301, 20)])
    stored, line = with_chosen(plan, 5.0, 300.0, inside, "x")
    for _ in range(2):  # As each pass leaves it for the next.
        stored = stored.model_copy(update={"loose": still_loose(stored.loose, line, None)})
    [said] = said_of(stored.loose, line)
    assert "The line jumps 90 m at km 0.00 and 90 m at km 0.4" in said
    begins, ends = (int(m) for m in re.findall(r"Replace (\d+) to (\d+) m", said)[0])
    assert (begins, ends) == (5, pytest.approx(485, abs=15))


def test_a_jump_on_the_way_home_is_not_looked_for_on_the_way_out() -> None:
    """Review #136: told to replace 4240 to 4800 m, across the turn, with the jump at 5122."""
    north, east = 1 / 111_195, 1 / (111_195 * math.cos(math.radians(37.78)))

    def route(metres: list[tuple[float, float]]) -> Route:
        places = [(37.78 + y * north, -122.4 + x * east, None) for x, y in metres]
        return Route(id="back", points=normalize(places))

    out = [(0.0, float(y)) for y in range(0, 4001, 20)]
    plan = _plan().model_copy(update={"route": route([*out, *out[-2::-1]])})
    # 90 m beside the way home, just past the turn, and then a longer way at the start.
    beside = route([(90.0, float(y)) for y in range(3800, 3639, -20)])
    stored, line = with_chosen(plan, 4200.0, 4360.0, beside, "x")
    stored = stored.model_copy(
        update={"route": line, "loose": still_loose(stored.loose, line, None)}
    )
    round_it = route([(0.0, 500.0), (300.0, 500.0), (300.0, 700.0), (0.0, 700.0)])
    after, longer = with_chosen(stored, 500.0, 700.0, round_it, "y")
    grew = longer.length_m - line.length_m
    ends = 4360.0 + line.length_m - plan.route.length_m
    assert grew == pytest.approx(600, abs=5)

    def replaces(loose: list[LooseStretch]) -> list[int]:
        [said] = said_of(still_loose(loose, longer, None), longer)
        return [int(m) for m in re.findall(r"Replace (\d+) to (\d+) m", said)[0]]

    there = [pytest.approx(4200 + grew, abs=2), pytest.approx(ends + grew, abs=2)]
    assert replaces(after.loose) == there
    # An edit over one end of it: what is left begins where the new ground ends, on the way home.
    beyond = route([(0.0, 3900.0), (400.0, 3900.0), (400.0, 3790.0), (90.0, 3790.0)])
    over, line2 = with_chosen(stored, 4100.0, 4300.0, beyond, "z")
    [said] = said_of(still_loose(over.loose, line2, None), line2)
    begins, last = (int(m) for m in re.findall(r"Replace (\d+) to (\d+) m", said)[0])
    new_ends = 4300 + line2.length_m - line.length_m
    assert begins == pytest.approx(new_ends, abs=2) and begins < last < new_ends + 400, said
    # One over the middle of the jump at its end: what is left of that is on the way home too.
    last = stored.loose[0].ends_m
    assert last is not None
    near = [(float(x), 3640.0) for x in (0, 20)]
    cut, line3 = with_chosen(stored, last - 1, last + 60, route([*near[::-1], (0.0, 3580.0)]), "w")
    for each in still_loose(cut.loose, line3, None):
        assert each.begins_m is not None and each.begins_m > 4100, cut.loose
    # And where a round of `repair` made the line longer, which no edit measured.
    assert replaces(moved(stored.loose, now_at(line, longer))) == there


def _straight() -> Any:
    """3 km north with 560 to 860 m of it 90 m to the west, which comes back by a street."""

    def route(metres: list[tuple[float, float]]) -> Route:
        north, east = 1 / 111_195, 1 / (111_195 * math.cos(math.radians(37.78)))
        places = [(37.78 + y * north, -122.4 + x * east, None) for x, y in metres]
        return Route(id="straight", points=normalize(places))

    plan = _plan().model_copy(
        update={"route": route([(0.0, float(y)) for y in range(0, 3001, 20)])}
    )
    west = [(-90.0, float(y)) for y in range(560, 861, 20)]
    back = [(float(x), 860.0) for x in range(-75, 1, 15)]
    stored, line = with_chosen(plan, 560.0, 860.0, route([*west, *back]), "x")
    return stored.model_copy(update={"route": line}), route


@pytest.mark.parametrize(("from_m", "to_m"), [(420.0, 610.0), (420.0, 580.0), (300.0, 555.0)])
def test_an_edit_over_a_jump_that_changes_nothing_leaves_it_in_the_range(
    from_m: float, to_m: float
) -> None:
    """Review #145, M1: "jumps 90 m at km 0.56. Replace 610 to 1022 m", which leaves the jump."""
    stored, _ = _straight()
    own = Route(id="own", points=_stretch_points(stored.route, from_m, to_m))
    after, line = with_chosen(stored, from_m, to_m, own, "y")
    assert line.length_m == pytest.approx(stored.route.length_m, abs=1)
    [left] = still_loose(after.loose, line, None)
    assert left.begins_m == pytest.approx(560, abs=21) and [j.gap_m for j in left.jumps] == [90.0]
    [said] = said_of([left], line)
    begins, ends = (int(m) for m in re.findall(r"Replace (\d+) to (\d+) m", said)[0])
    assert begins <= 561 and ends == pytest.approx(1022, abs=25)


@pytest.mark.parametrize(("from_m", "to_m"), [(300.0, 590.0), (420.0, 580.0), (420.0, 610.0)])
def test_a_jump_is_said_when_an_edit_ends_beside_it(from_m: float, to_m: float) -> None:
    """Review #145, M2: the new end was measured against the old jump, and nothing was said."""
    stored, route = _straight()
    street = route([(0.0, float(y)) for y in range(int(from_m), 561, 20)])
    after, line = with_chosen(stored, from_m, to_m, street, "y")
    jumps = [jump for each in still_loose(after.loose, line, None) for jump in each.jumps]
    assert [jump.gap_m for jump in jumps] == [pytest.approx(90, abs=6)]
    # And by doing what it says, it goes.
    assert after.loose != []
    then = after.model_copy(update={"route": line})
    whole = route([(0.0, float(y)) for y in range(280, 861, 20)])
    end_m = line.length_m - (3000.0 - 860.0)
    done, mended = with_chosen(then, 280.0, end_m, whole, "z")
    assert still_loose(done.loose, mended, None) == []


def _undrawn(line: Route) -> list[tuple[float, float]]:
    """The steps of the line that are longer than a jump."""
    metres = [p.cum_dist_m for p in line.points]
    return [(a, b) for a, b in pairwise(metres) if b - a > 52]


def _edited(stored: Plan, from_m: float, to_m: float, by: Route | None = None) -> Plan:
    own = Route(id="own", points=_stretch_points(stored.route, from_m, to_m))
    after, line = with_chosen(stored, from_m, to_m, by or own, "y")
    left = still_loose(after.loose, line, None)
    return after.model_copy(update={"route": line, "loose": left})


@pytest.mark.parametrize("out_m", [90.0, 200.0, 565.0])
@pytest.mark.parametrize("cut_m", [590.0, 610.0])
def test_what_an_edit_leaves_of_a_jump_is_said(out_m: float, cut_m: float) -> None:
    """Review #148: a point left part way along a jump, and both steps to it went unsaid."""
    stored, route = _straight()
    plan = stored.model_copy(
        update={"route": route([(0.0, float(y)) for y in range(0, 3001, 20)]), "loose": []}
    )
    out = route([(-out_m, 560.0), (-out_m, 860.0), (0.0, 860.0)])
    plan = _edited(_edited(plan, 560.0, 860.0, out), 400.0, cut_m)
    east = route([(60.0, 540.0), (60.0, 900.0), (0.0, 900.0)])
    plan = _edited(plan, cut_m + 10.0, 1000.0 + out_m, east)
    jumps = [(each, *_run(plan.route, j)) for each in plan.loose for j in each.jumps]
    # The runner drew the 360 m and the way back from them.
    steps = [step for step in _undrawn(plan.route) if step[1] < 850]
    assert len(steps) == (1 if cut_m == 590.0 else 2)
    for a, b in steps:
        assert any(first <= a + 1 and last >= b - 1 for _, first, last in jumps), (a, b)
    for each, first, last in jumps:
        assert each.begins_m is not None and each.ends_m is not None
        assert each.begins_m <= first + 1 and each.ends_m >= last - 1
    said = sorted(j.gap_m for each in plan.loose for j in each.jumps)
    for a, b in steps:
        assert any(gap_m == pytest.approx(b - a, abs=2) for gap_m in said), (a, b, said)


def test_an_edit_from_the_very_end_of_a_jump_still_says_it() -> None:
    """Review #149: the point a jump ends at goes with the edit, and the step is a longer one."""
    stored, route = _straight()
    plan = stored.model_copy(
        update={"route": route([(0.0, float(y)) for y in range(0, 3001, 20)]), "loose": []}
    )
    plan = _edited(plan, 500.0, 900.0, route([(-80.0, float(y)) for y in range(500, 901, 20)]))
    [(_, from_m), (to_m, _)] = _undrawn(plan.route)
    plan = _edited(plan, from_m, to_m, route([(-110.0, float(y)) for y in range(500, 901, 20)]))
    said = sorted(_run(plan.route, jump) for each in plan.loose for jump in each.jumps)
    steps = _undrawn(plan.route)
    assert len(steps) == 2 and [round(b - a) for a, b in steps] == [round(b - a) for a, b in said]


@pytest.mark.parametrize("seed", range(24))
def test_no_step_an_edit_left_goes_unsaid(seed: int) -> None:
    """Five edits at random, most of them begun or ended on a jump that is there. What they put in
    has a point every 20 m, so whatever longer step the line has is a jump of it."""
    draw = random.Random(seed)
    stored, route = _straight()
    plan = stored.model_copy(
        update={"route": route([(0.0, float(y)) for y in range(0, 3001, 20)]), "loose": []}
    )
    for _ in range(5):
        jumps = [_run(plan.route, jump) for each in plan.loose for jump in each.jumps]
        at_m = draw.uniform(200, 2500)
        if jumps and draw.random() < 0.7:
            first, last = draw.choice(jumps)
            at_m = draw.uniform(first - 40, last + 40)
        far_m = draw.uniform(30, 300)
        from_m, to_m = (at_m, at_m + far_m) if draw.random() < 0.5 else (at_m - far_m, at_m)
        if from_m < 30 or to_m > plan.route.length_m - 30:
            continue
        out_m, first_y = draw.choice([-300, -90, 70, 200]), draw.uniform(from_m - 60, from_m + 60)
        street = [(float(out_m), first_y + y) for y in range(0, int(far_m) + 21, 20)]
        plan = _edited(plan, from_m, to_m, None if draw.random() < 0.3 else route(street))
        said = [(each, *_run(plan.route, jump)) for each in plan.loose for jump in each.jumps]
        for a, b in _undrawn(plan.route):
            if b - a > 72:  # A jump, and as far as the last point before it.
                assert any(first < b + 1 and last > a - 1 for _, first, last in said), (a, b)
        for each, first, last in said:
            assert each.begins_m is not None and each.ends_m is not None
            assert each.begins_m <= first + 1 and each.ends_m >= last - 1


def test_a_stretch_cut_out_of_a_long_jump_is_still_locked() -> None:
    """The line had fewer metres than the place it was cut at, and the lock had no length."""
    stored, route = _straight()
    plan = stored.model_copy(
        update={"route": route([(0.0, float(y)) for y in range(0, 3001, 20)]), "loose": []}
    )
    plan = _edited(plan, 560.0, 860.0, route([(-500.0, 560.0), (-500.0, 860.0), (0.0, 860.0)]))
    after = _edited(plan, 1000.0, 1800.0, route([(0.0, 560.0), (0.0, 700.0), (0.0, 840.0)]))
    assert after.route.length_m == pytest.approx(3000, abs=1)
    lock = after.request.locked[-1]
    assert lock.start_m == pytest.approx(540, abs=1) and lock.end_m > lock.start_m
    assert after.loose == []


# --- failed checks ----------------------------------------------------------


def _report(*failed: CheckResult) -> VerifyReport:
    return VerifyReport(results=list(failed))


def test_the_terminal_says_that_a_road_of_the_line_is_shut(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`plan` and `repair` printed how long a line was and what they wrote, and nothing of a street
    on it that is shut (results/121). They write by one function, and the others that leave a plan
    print its warnings by the same one."""
    from longrun.agent.loop import LoopOutcome, Scratchpad
    from longrun.cli.repair import write_outputs

    said = [
        "This run got longer: 2.0 km.",
        f"{HEAT_SAID}: no weather was read.",
        f"{SHUT_SAID} while you are on it: km 0.4, Construction: North 12th Street, by a portal.",
        f"{CLOSED_SAID} Part of it is closed to people on foot: km 0.0 to 0.3. Why: x.",
    ]
    plan = _plan(warnings=said)
    pad = Scratchpad(plan_id=plan.id, request=plan.request)
    outcome = LoopOutcome(plan=plan, scratchpad=pad)
    for out in (tmp_path / "out", None):
        write_outputs(outcome, out, rounds=0)
        lines = [x for x in capsys.readouterr().err.splitlines() if x.startswith("warning: ")]
        assert lines == [f"warning: {said[i]}" for i in (3, 2, 1, 0)]


def test_a_failed_check_is_a_warning_by_what_it_is_for_and_where() -> None:
    check = CheckResult(
        number=8, name="no_dangerous_crossing", status="failed", offenders=["s00002", "s00001"]
    )
    assert failed_checks(_report(check), SEGMENTS) == [
        "Failed check 8, no dangerous crossing: at km 0.5, 1.0."
    ]


def test_the_failed_checks_named_are_the_ones_that_failed_last() -> None:
    old = f"{CHECK_SAID}9, the time limits: 15 min over."
    plan = _plan(warnings=["Something else.", f"{CLOSED_SAID} Motorway.", old])
    seven = CheckResult(number=7, name="distance", status="failed", detail="2 km short")
    again = with_failed_checks(plan.model_copy(update={"verify": _report(seven)}))
    assert again.warnings == [
        f"{CLOSED_SAID} Motorway.",
        "Failed check 7, the distance asked for: 2 km short.",
        "Something else.",
    ]
    for sheet in (render_markdown(again), render_html(again)):
        assert "Failed check 7, the distance asked for" in sheet


def _closed(number: int) -> CheckResult:
    return CheckResult(number=number, name="closed", status="failed", offenders=["s00001"])


def test_closed_ground_is_said_once_with_the_places() -> None:
    """By DO NOT RUN, and by checks 5 and 6 again at the same kilometres."""
    seven = CheckResult(number=7, name="distance", status="failed", detail="2 km short")
    report = _report(_closed(5), _closed(6), seven)
    short = "Failed check 7, the distance asked for: 2 km short."
    assert of_the_checks(report, SEGMENTS, [f"{CLOSED_SAID} Motorway."]) == [short]
    assert len(of_the_checks(report, SEGMENTS, ["Something else."])) == 3
    plan = _plan(warnings=[f"{CLOSED_SAID} Motorway."], verify=report)
    assert with_failed_checks(plan).warnings == [f"{CLOSED_SAID} Motorway.", short]


def test_a_run_from_the_runners_own_drive_has_not_failed_in_bold() -> None:
    """The note about a private way at an end was under Warnings, and "Failed check 5, no ground
    closed to people on foot" above the distance (results/150)."""
    drive = "This run starts with 35 m on a private way (why). That is fine if it is yours."
    seven = CheckResult(number=7, name="distance", status="failed", detail="2 km short")
    report = _report(_closed(5), seven)
    short = "Failed check 7, the distance asked for: 2 km short."
    assert of_the_checks(report, SEGMENTS, [drive]) == [short]
    assert len(of_the_checks(report, SEGMENTS, [])) == 2


def test_a_line_that_goes_by_boat_says_so_before_anything_else() -> None:
    """A supplied GPX over the East Boston ferry had "sign 9" in its turn list and nothing else:
    0.9 km of harbour, paced as running (ADR 0130)."""
    boat = Cue(
        cum_dist_m=700.0,
        sign=9,
        manoeuvre="sign 9",
        street_name="F3: East Boston",
        distance_m=894.0,
    )
    cues = CueSheet(checked=True, cues=[boat])
    (said,) = by_ferry(cues)
    assert said.startswith(CLOSED_SAID) and "km 0.7-1.6 (F3: East Boston)" in said
    assert by_ferry(None) == by_ferry(CueSheet(checked=True, cues=[])) == []

    # The scorer that reads the ways has no ferries, and passed it.
    five = CheckResult(number=5, name="no_illegal_ways", status="passed")
    report = not_by_ferry(_report(five), cues)
    assert report is not None and not report.passed
    assert report.failures[0].offenders == ["ferry: F3: East Boston"]
    assert not_by_ferry(_report(five), None) == _report(five)

    # A plan stored before this has no such warning, and every sheet says it.
    old = _plan(cues=cues, warnings=[])
    assert said in render_markdown(old).split("## ")[0] + render_markdown(old).split("## ")[1]
    assert "Part of it is a ferry" in render_html(old)


def test_what_changes_whether_to_run_at_all_comes_first_on_every_surface() -> None:
    order = [
        OFFLINE_SAID,
        CLOSED_SAID,
        SHUT_SAID,
        HEAT_SAID,
        TRAFFIC_SAID,
        HOT_SAID,
        WATER_SAID,
        CHECK_SAID,
    ]
    assert closed_first(["Sidewalk data", *reversed(order)]) == [*order, "Sidewalk data"]
    # The page picks them out by the same words.
    page = Path(__file__).parents[2] / "ui" / "src" / "components" / "Panels.tsx"
    text = page.read_text(encoding="utf-8")
    assert all(f'"{said}' in text for said in order)


def test_the_checks_nobody_could_make_are_one_warning() -> None:
    numbers = (2, 4, 5, 6, 7, 8, 9, 12)
    report = _report(*(CheckResult(number=n, name="x", status="skipped") for n in numbers))
    [said] = of_the_checks(report, SEGMENTS, [])
    assert said.startswith(f"{SKIPPED_SAID}2, ") and said.endswith(". The checklist says why.")
    # Nothing was asked for 7 and 9. Of a town where only the state's roads were read, no other
    # warning says that nobody looked at its own streets.
    assert [n for n in numbers if f" {n}, " in said] == [2, 4, 5, 6, 8, 12]
    nobody = "Nobody checked road and path closures or opening hours in Lenexa. Coverage says why."
    [said] = of_the_checks(report, SEGMENTS, [nobody])
    assert [n for n in numbers if f" {n}, " in said] == [2, 4, 5, 8, 12]
    # Nor again what a warning beside it has given the reason of.
    [said] = of_the_checks(report, SEGMENTS, [f"{STOPPED_SAID.capitalize()}3 of 23."])
    assert [n for n in numbers if f" {n}, " in said] == [2, 4, 6]
    again = with_failed_checks(_plan(warnings=[f"{SKIPPED_SAID}1, old."], verify=_report()))
    assert again.warnings == []


# --- a point and a lock -----------------------------------------------------


def test_a_point_added_beside_the_line_fails_the_check_that_looks_for_it() -> None:
    """It was "same line", with the report of a request that had no such point."""
    away = LatLon(lat=37.775, lon=-122.41)
    was = CheckResult(number=11, name="waypoints_passed", status="passed")
    plan = _plan(verify=_report(was))
    asked = plan.request.model_copy(update={"via": [away]})
    again = checked_for_request(plan.model_copy(update={"request": asked}))
    assert again.verify is not None and [c.number for c in again.verify.failures] == [11]
    assert any(w.startswith(f"{CHECK_SAID}11") and "via point 1" in w for w in again.warnings)


def test_a_conflict_is_not_said_once_there_is_no_lock_to_have_it_with() -> None:
    said = f"{GAVE_WAY_SAID}a locked stretch, and via point 1 (37.77500, -122.41000)."
    plan = _plan(warnings=[said])
    point = [LatLon(lat=37.775, lon=-122.41)]
    held = {"via": point, "locked": [LockedRange(start_m=200.0, end_m=600.0)]}
    both = plan.model_copy(update={"request": plan.request.model_copy(update=held)})
    assert checked_for_request(both).warnings == [said]
    # Not for a lock that is somewhere else, nor of a point that is not asked for any more.
    elsewhere = LockedRange(start_m=1500.0, end_m=1700.0)
    for left in ({"locked": []}, {"locked": [elsewhere]}, {"via": []}):
        less = both.model_copy(update={"request": both.request.model_copy(update=left)})
        assert checked_for_request(less).warnings == []
    two = both.request.model_copy(update={"locked": [*held["locked"], elsewhere]})
    assert checked_for_request(both.model_copy(update={"request": two})).warnings == [said]


def test_a_lock_a_redraw_moved_by_a_hair_is_released_whole() -> None:
    """Released "200 to 600", it left one from 600 to 600.0000002 that no redraw could keep."""
    lock = LockedRange(start_m=199.99999998, end_m=600.0000001737915)
    kept, freed = unlock_range([lock], 200.0, 600.0)
    assert kept == [] and freed == [lock]


# --- dark ground ------------------------------------------------------------


def _lighting(**values: float) -> ScorerResult:
    summary = {"starts_in_daylight": False, "finishes_in_daylight": False, **values}
    return ScorerResult(
        name="lighting",
        measurements=[SegmentMeasurement(segment_id=ROUTE_SUMMARY_ID, values=summary)],
    )


def _of_light(result: ScorerResult) -> list[str]:
    said = explicit_warnings([result], SEGMENTS, CoverageManifest())
    return [text for text in said if "ighting" in text]


def test_dark_ground_nobody_says_is_lit_is_a_warning_and_a_line() -> None:
    """0.00 km "tagged unlit" of 13 km in the dark, with no tag on 12.9 of them."""
    lighting = _lighting(dark_m=2000.0, unlit_dark_m=100.0, unknown_lit_dark_m=1500.0)
    [warning] = _of_light(lighting)
    assert warning.startswith("Lighting is unknown on 1.5 of the 2.0 km run in the dark (75%)")
    sheet = render_markdown(_plan(results=[lighting]))
    assert (
        "2.00 km is run in darkness: 0.40 km on ways tagged lit, 0.10 km on ways tagged unlit, "
        "and 1.50 km where the map does not say." in sheet
    )


def test_the_three_kinds_of_dark_ground_come_to_the_whole() -> None:
    """Rounded one by one they were 0.06, 0.00 and 2.37 of 2.42 km."""
    lighting = _lighting(dark_m=2424.0, unlit_dark_m=1.0, unknown_lit_dark_m=2367.0)
    assert (
        "2.42 km is run in darkness: 0.05 km on ways tagged lit, 0.00 km on ways tagged unlit, "
        "and 2.37 km where the map does not say." in render_markdown(_plan(results=[lighting]))
    )


def test_dark_ground_that_is_all_tagged_is_no_warning_nor_an_older_plan_a_guess() -> None:
    lit = _lighting(dark_m=2000.0, unlit_dark_m=0.0, unknown_lit_dark_m=0.0)
    assert _of_light(lit) == []
    older = _lighting(dark_m=2000.0, unlit_dark_m=100.0)
    assert _of_light(older) == []
    assert "of which 0.10 km is on ways tagged unlit" in render_markdown(_plan(results=[older]))


# --- the sheet's lists ------------------------------------------------------


def _flag(segment_id: str, severity: float = 0.5, **update: Any) -> Flag:
    fields: dict[str, Any] = {
        "scorer": "stop_density",
        "segment_id": segment_id,
        "kind": FlagKind.SOFT,
        "tier": Tier.COMFORT,
        "severity": severity,
        "reason_code": "stops_per_km_above_tolerance",
        "detail": f"{severity * 20:.0f} stops/km",
        **update,
    }
    return Flag(**fields)


def test_ground_that_runs_on_is_one_line_with_the_worst_of_it() -> None:
    # As the pipeline stores them, with the segment's own ground, and as a scorer makes them.
    busy = [
        _flag("s00000", ground_m=((0.0, 500.0),)),
        _flag("s00001", 0.9, ground_m=((500.0, 1000.0),)),
        _flag("s00003", 0.7),
    ]
    result = ScorerResult(name="stop_density", flags=busy)
    first, second = worst_stretches(result, SEGMENTS, 5)
    assert (first.label, first.worst.severity) == ("s00000 to s00001", 0.9)
    assert second.ids == ("s00003",)
    sheet = render_markdown(_plan(results=[result]))
    assert (
        "`s00000 to s00001` at 0.0 to 1.0 km" in sheet
        and "at its worst 18 stops/km" in sheet
        and "(3 flagged)" in sheet
    )
    # The map and `render --flagged` go to the worst of it and not to where it begins.
    page = render_html(_plan(results=[result], residual_flags=busy))
    assert '<code data-segment="s00001">s00000 to s00001</code>' in page
    assert page.count('"named":true') == 2 and '"text":"s00001: 18 stops/km","named":true' in page
    assert sheet_segments(_plan(results=[result])) == ["s00001", "s00003"]


def test_one_closure_in_two_records_is_one_line() -> None:
    """US 69 is two records, a carriageway each, and its detour two more."""
    twice = [_flag("s00000", reason_code="closure", detail="US 69 closed")] * 2
    other = _flag("s00000", reason_code="closure", detail="US 69 detour")
    flags = [flag.model_copy() for flag in (*twice, other)]
    result = ScorerResult(name="closures", flags=flags)
    listed = [each.detail for each in worst_stretches(result, SEGMENTS)]
    assert listed == ["US 69 closed", "US 69 detour"]


def test_two_things_beside_each_other_stay_two() -> None:
    """A crossing says where it is, a note is about its own place, and a hard flag is not soft."""
    for apart in (
        [_flag(s, ground_m=((1.0, 2.0),)) for s in ("s00000", "s00001")],
        [_flag(s, reason_code="place_note", detail=s) for s in ("s00000", "s00001")],
        [_flag("s00000", kind=FlagKind.HARD), _flag("s00001")],
        [_flag("route"), _flag("s00001")],
    ):
        result = ScorerResult(name="stop_density", flags=apart)
        assert [len(each.ids) for each in worst_stretches(result, SEGMENTS)] == [1, 1]


def test_overlapping_stretches_one_round_found_nothing_for_are_one_line() -> None:
    def tried(start_m: float, end_m: float, round_: int = 1) -> Attempt:
        return Attempt(
            round=round_,
            segment_id="s00001",
            start_m=start_m,
            end_m=end_m,
            scorer="stop_density",
            reason_code="stops",
            outcome="no_alternative",
        )

    windows = [
        tried(0, 900),
        tried(600, 1500),
        tried(1400, 1700),
        tried(1800, 2000),
        tried(0, 9, 2),
    ]
    sheet = render_markdown(_plan(attempts=windows))
    [joined] = [line for line in sheet.splitlines() if "overlapping" in line]
    # By every number a flag may send a reader to it with.
    assert joined.startswith("- **Tries 1, 2, 3**, 0.0-1.7 km")
    assert "(3 overlapping stretches)" in joined
    assert "- **Try 4**, 1.8-2.0 km" in sheet and "- **Try 5**, 0.0-0.0 km" in sheet
    # The other two of the three are in that line and in no other.
    assert "0.6-1.5 km" not in sheet and "1.4-1.7 km" not in sheet


def test_the_carry_with_water_bought_on_the_way_is_said_where_it_is_much_less() -> None:
    def resupply(food: float | None) -> ScorerResult:
        values = {"max_dry_gap_min": 12.0, "suggested_carry_ml": 120.0, "carry_capacity_ml": 500.0}
        each = {"minutes_to_open_water": None, "minutes_to_open_food": food}
        return ScorerResult(
            name="resupply_schedule",
            measurements=[
                *(SegmentMeasurement(segment_id=s.id, values=each) for s in SEGMENTS),
                SegmentMeasurement(segment_id=ROUTE_SUMMARY_ID, values=values),
            ],
        )

    said = "With water bought at the places selling food on the way: about **30 ml**"
    assert said in render_markdown(_plan(results=[resupply(3.0)]))
    assert "With water bought" not in render_markdown(_plan(results=[resupply(None)]))


def test_a_crossing_that_failed_is_said_where_it_is_and_not_where_its_segment_begins() -> None:
    """A crossing at 12.13 km of San Francisco was said to be at 12.0, where its street began, and
    the checklist called it `s00228`."""
    flags = [
        Flag(
            scorer="crossings",
            segment_id=segment.id,
            kind=FlagKind.HARD,
            tier=Tier.SAFETY,
            severity=1.0,
            reason_code="unsignalized_primary_crossing",
            ground_m=ground,
        )
        for segment, ground in ((SEGMENTS[1], ((818.0, 828.0),)), (SEGMENTS[2], ()))
    ]
    crossings = ScorerResult(name="crossings", flags=flags)
    crossings.coverage.append(CoverageEntry(source="nodes", kind="traffic_signals", checked=True))
    plan = _plan()
    report = gpx_verify(plan.route, plan.request, SEGMENTS, [crossings])
    [check] = [each for each in report.results if each.number == 8]

    # The planner reroutes by the id, and a flag stored before flags said has only its segment.
    assert check.segment_ids == [SEGMENTS[1].id, SEGMENTS[2].id]
    assert check.at_m == [823.0, SEGMENTS[2].cum_start_m]
    assert failed_checks(_report(check), SEGMENTS) == [
        f"Failed check 8, no dangerous crossing: at km 0.8, {SEGMENTS[2].cum_start_m / 1000:.1f}."
    ]
    failed = plan.model_copy(update={"verify": _report(check)})
    for sheet in (render_markdown(failed), render_html(failed)):
        assert "at km 0.82" in sheet
        assert SEGMENTS[1].id not in sheet.partition("Verification")[2].partition("##")[0]


def test_a_finish_whose_departures_nobody_could_read_is_a_warning() -> None:
    board = DepartureBoard(
        stop_key="kcata:1",
        station="Main at 45th",
        arrive_at=datetime(2027, 1, 4, 11, 0),
        checked=False,
        reason="its services at this stop ended 2026-12-31, before 2027-01-04",
    )

    def said(board: DepartureBoard, metres: float) -> list[str]:
        walk = SegmentMeasurement(segment_id=ROUTE_SUMMARY_ID, values={"finish_stop_m": metres})
        found = ScorerResult(name="transit", departures=[board], measurements=[walk])
        warnings = explicit_warnings([found], SEGMENTS, CoverageManifest())
        return [each for each in warnings if each.startswith(NO_BOARD_SAID)]

    assert said(board, 300.0) == [
        "Departures at the finish could not be read for that day, from Main at 45th, 300 m in a "
        "straight line: "
        "its services at this stop ended 2026-12-31, before 2027-01-04. Look them up if you mean "
        "to go home by bus or train."
    ]
    # The sheet has the board of the nearest stop however far it is, and so has this.
    assert "from Main at 45th, 1.7 km in a straight line: " in said(board, 1685.6)[0]
    assert said(board.model_copy(update={"checked": True}), 300.0) == []
