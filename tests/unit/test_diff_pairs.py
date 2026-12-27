"""Each difference between two lines is a stretch of one and the stretch of the other that
stands in for it (scope 7.8, ADR 0147).

Asked as properties of many pairs of lines, because each of the faults was a pair nobody had
thought to try: a boundary 24.9996 m away, a way home changed on an out-and-back.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Iterator, Sequence
from datetime import date, time
from itertools import pairwise
from pathlib import Path

import numpy as np
import pytest
import shapely

from longrun.core.geo.gpx import gpx_read
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.plan import Plan
from longrun.core.models.request import PlanRequest
from longrun.core.plan.diff import SAME_LINE_M, RouteDiff, _compared, place_along, route_diff

XY = tuple[float, float]
LAT, LON = 42.0, -71.0
NORTH = 111_195.0
EAST = NORTH * math.cos(math.radians(LAT))
ROUTES = Path(__file__).parents[1] / "golden" / "routes"


def _line(places: Sequence[XY], every_m: float = 0.0) -> Route:
    """A line through these places, metres east and north, with a point at least `every_m`."""
    dense = [places[0]]
    for p, q in pairwise(places):
        parts = max(1, math.ceil(math.dist(p, q) / every_m)) if every_m else 1
        dense += [
            (p[0] + (q[0] - p[0]) * k / parts, p[1] + (q[1] - p[1]) * k / parts)
            for k in range(1, parts + 1)
        ]
    at, points = 0.0, []
    for i, (x, y) in enumerate(dense):
        at += math.dist(dense[i - 1], (x, y)) if i else 0.0
        points.append(RoutePoint(lat=LAT + y / NORTH, lon=LON + x / EAST, cum_dist_m=at))
    return Route(id="r", points=points)


def _xy(route: Route) -> list[XY]:
    return [((p.lon - LON) * EAST, (p.lat - LAT) * NORTH) for p in route.points]


def _at(route: Route, at_m: float) -> XY:
    """The place `at_m` along a line."""
    along = [p.cum_dist_m for p in route.points]
    x, y = zip(*_xy(route), strict=True)
    return float(np.interp(at_m, along, x)), float(np.interp(at_m, along, y))


def _holds(a: Route, b: Route, *, rest_m: float | None = None) -> RouteDiff:
    """What is so of any two lines. `rest_m` is how far the rest of them may differ in length."""
    diff, pairs = _compared(a, b, SAME_LINE_M)
    turned = diff.order == "other way"
    where = f"{diff.summary()} {pairs}"

    for start, end, b_start, b_end, offset, _ in pairs:
        assert 0 <= start <= end <= a.length_m + 0.01, where
        assert -0.01 <= b_start <= b_end <= b.length_m + 0.01, where
        assert offset > SAME_LINE_M, where
        # Begin and end near each other, unless that is where a line begins or ends.
        for at, there in zip(
            (start, end), (b_end, b_start) if turned else (b_start, b_end), strict=True
        ):
            ends = (at in (0.0, a.length_m)) and min(there, b.length_m - there) < 0.01
            apart = math.dist(_at(a, at), _at(b, there))
            assert ends or apart <= SAME_LINE_M * 1.02, f"{apart:.1f} m apart; {where}"

    # In the order they are run, and no piece twice.
    for p, q in pairwise(pairs):
        assert p[1] <= q[0], where
        assert (q[3] <= p[2] + 0.01) if turned else (p[3] <= q[2] + 0.01), where

    # Every stretch the first is off the second in is in one of them.
    for span in diff.spans:
        assert any(p[0] <= span.start_m and span.end_m <= p[1] for p in pairs), where
    # And every part of the second that is well off the first.
    off_m = shapely.distance(shapely.points(_xy(b)), shapely.linestrings(_xy(a)))
    for point, off in zip(b.points, off_m, strict=True):
        if off > SAME_LINE_M * 1.02:
            at = point.cum_dist_m
            near = min((max(p[2] - at, at - p[3], 0.0) for p in pairs), default=math.inf)
            assert near <= 2 * SAME_LINE_M, f"{at:.0f} m of the second is in none: {where}"

    # What is left between them is the same ground, so the parts and the rest make the whole.
    if rest_m is not None:
        theirs = [(b.length_m - p[3], b.length_m - p[2]) if turned else p[2:4] for p in pairs]
        left = [(0.0, 0.0), *((p[1], q[1]) for p, q in zip(pairs, theirs, strict=True))]
        joins = [(p[0], q[0]) for p, q in zip(pairs, theirs, strict=True)]
        joins.append((a.length_m, b.length_m))
        for (x, y), (u, v) in zip(left, joins, strict=True):
            assert v - y == pytest.approx(u - x, abs=rest_m), f"after {x:.0f} m: {where}"
    return diff


def _moved(places: Sequence[XY], first: int, last: int, by: XY) -> list[XY]:
    """The line, leaving at one corner for a way beside it and back at another."""
    beside = [(x + by[0], y + by[1]) for x, y in places[first : last + 1]]
    return [*places[: first + 1], *beside, *places[last:]]


STREET: list[XY] = [(400.0 * i, 0.0) for i in range(11)]
LOOP: list[XY] = [(0, 0), (1500, 0), (3000, 0), (3000, 1500), (3000, 3000), (1500, 3000)]
LOOP += [(0, 3000), (0, 1500), (0, 0)]
OUT_AND_BACK = [*STREET, *STREET[-2::-1]]
EIGHT: list[XY] = [(0, 0), (1000, 1000), (2000, 2000), (3000, 1000), (2000, 0), (1000, 1000)]
EIGHT += [(0, 2000), (-1000, 1000), (0, 0)]


def _turned(a: Route) -> Route:
    return _line(_xy(a)[::-1])


# --- the two faults ----------------------------------------------------------------------


def test_another_way_home_stands_in_for_the_way_home() -> None:
    """The way out covers the way home that was left, so only the second line shows it. It was
    paired with nothing at the turn: +4555 m where the truth is +600 m (results/273)."""
    a = _line(OUT_AND_BACK, 40)
    b = _line([*STREET, *_moved(STREET[::-1], 0, 10, (0.0, 300.0))[1:]], 40)
    diff = _holds(a, b, rest_m=5)
    ((start, end, b_start, b_end, _, only_b),) = _compared(a, b, SAME_LINE_M)[1]
    assert (start, end) == pytest.approx((4000, 8000), abs=30)
    assert (b_start, b_end) == pytest.approx((4000, 8600), abs=30)
    assert only_b and diff.length_delta_m == pytest.approx(600)
    (added,) = diff.added
    assert added.length_delta_m == pytest.approx(600, abs=5)


@pytest.mark.parametrize("south_m", [0.0, 3000.0, 20_000.0])
def test_a_boundary_a_hair_from_the_limit_is_at_one_place_for_every_question(
    south_m: float,
) -> None:
    """24.9996 m from the line was on it for one function and nowhere along it for the other,
    which then put it at the start: +3245 m on 590 m (gap 7)."""
    for hair in (-1e-2, -4e-4, -1e-7, 0.0, 1e-7, 4e-4, 1e-2):
        for scaled in (1.0, math.cos(math.radians(LAT - south_m / NORTH)) * NORTH / EAST):
            aside = (SAME_LINE_M + hair) * scaled
            down = [(0.0, -500.0 * i - south_m * (i > 0)) for i in range(12)]
            other = [*down[:6], (aside, down[6][1]), (400.0, down[7][1]), *down[8:]]
            a, b = _line(down), _line(other)
            for one, two in ((a, b), (b, a)):
                diff = _holds(one, two, rest_m=30)
                spans = {s.start_m for s in diff.spans} | {s.end_m for s in diff.spans}
                for p in one.points:
                    if p.cum_dist_m in spans:
                        assert place_along(two, p.lat, p.lon, p.cum_dist_m) is not None


# --- lines run in each way ----------------------------------------------------------------

SHAPES = {"street": STREET, "loop": LOOP, "out and back": OUT_AND_BACK, "eight": EIGHT}
SHAPES["laps"] = [*LOOP, *LOOP[1:]]


@pytest.mark.parametrize("every_m", [0.0, 35.0])
@pytest.mark.parametrize("shape", SHAPES)
def test_each_stretch_moved_is_one_difference_where_it_was_moved(
    shape: str, every_m: float
) -> None:
    places = SHAPES[shape]
    a = _line(places, every_m)
    metres = [0.0]
    for p, q in pairwise(places):
        metres.append(metres[-1] + math.dist(p, q))
    for first in range(len(places) - 1):
        last = first + 1
        for by in ((130.0, 210.0), (-170.0, 90.0)):
            b = _line(_moved(places, first, last, by), every_m)
            # A way that leaves backwards is 60 m gone before it is 25 m off.
            diff = _holds(a, b, rest_m=4 * SAME_LINE_M)
            pairs = _compared(a, b, SAME_LINE_M)[1]
            assert len(pairs) == 1, (first, by, diff, pairs)
            assert pairs[0][0] == pytest.approx(metres[first], abs=120)
            assert pairs[0][1] == pytest.approx(metres[last], abs=120)
            _holds(b, a, rest_m=4 * SAME_LINE_M)


def test_a_loop_run_the_other_way_is_said_to_be() -> None:
    a = _line(LOOP, 50)
    same = route_diff(a, _turned(a))
    assert same.order == "other way" and not same.same_line
    assert same.summary() == "same streets, run the other way; +0 m"
    # A part of it moved is set against that part, and not against the start of the other.
    b = _turned(_line(_moved(LOOP, 2, 3, (300.0, 0.0)), 50))
    diff = _holds(a, b, rest_m=5)
    assert diff.summary().startswith("run the other way; 1 difference(s)")
    ((start, end, b_start, b_end, *_),) = _compared(a, b, SAME_LINE_M)[1]
    assert (start, end) == pytest.approx((3000, 4500), abs=5)
    assert (b.length_m - b_end, b.length_m - b_start) == pytest.approx((3000, 5100), abs=5)


def test_one_loop_of_two_the_other_way_is_not_the_same_line() -> None:
    west = [(-x, -y) for x, y in LOOP]
    a = _line([*LOOP, *west[1:]], 50)
    b = _line([*LOOP, *west[-2::-1]], 50)
    diff = _holds(a, b, rest_m=1)
    assert diff.summary() == "same streets, not run in the same order; +0 m"
    assert not diff.same_line


def test_a_lap_more_is_on_the_rest_and_not_in_a_difference() -> None:
    a, b = _line(LOOP, 50), _line([*LOOP, *LOOP[1:]], 50)
    assert _holds(a, b).summary() == "same streets; +12000 m"
    assert _holds(b, a).summary() == "same streets; -12000 m"


def test_ends_that_moved_run_to_the_ends_of_both() -> None:
    a = _line(STREET, 40)
    b = _line([(0.0, 700.0), (800.0, 0.0), *STREET[3:8], (3200.0, -900.0)], 40)
    _holds(a, b, rest_m=2 * SAME_LINE_M)
    pairs = _compared(a, b, SAME_LINE_M)[1]
    assert [p[0] for p in pairs][0] == 0.0 and pairs[0][2] == 0.0
    assert (pairs[-1][1], pairs[-1][3]) == pytest.approx((a.length_m, b.length_m))
    # A start further on, and one further back, is nothing beside something.
    short = _line(STREET[3:], 40)
    ((start, end, b_start, b_end, *_),) = _compared(a, short, SAME_LINE_M)[1]
    assert (start, b_start, b_end) == (0.0, 0.0, pytest.approx(0.0, abs=40))
    assert end == pytest.approx(1200, abs=40)
    _holds(short, a, rest_m=2 * SAME_LINE_M)


def test_lines_with_nothing_in_common_are_one_difference() -> None:
    a, b = _line(STREET, 40), _line([(x, y + 5000) for x, y in LOOP], 40)
    ((start, end, b_start, b_end, *_),) = _compared(a, b, SAME_LINE_M)[1]
    assert (start, end, b_start, b_end) == (0.0, a.length_m, 0.0, b.length_m)


# --- any edit of any line -----------------------------------------------------------------


def _edits(route: Route, rng: random.Random) -> Iterator[tuple[str, Route]]:
    """What the edits of a plan and a reroute do to a line."""
    places = _xy(route)
    n = len(places)

    def detour(line: list[XY]) -> list[XY]:
        first = rng.randrange(0, len(line) - 2)
        last = min(len(line) - 1, first + rng.randrange(1, max(2, len(line) // 5)))
        turn, far = rng.uniform(0, 2 * math.pi), rng.uniform(60, 500)
        return _moved(line, first, last, (far * math.cos(turn), far * math.sin(turn)))

    def spur(line: list[XY]) -> list[XY]:
        at = rng.randrange(1, len(line) - 1)
        turn, far = rng.uniform(0, 2 * math.pi), rng.uniform(60, 600)
        tip = (line[at][0] + far * math.cos(turn), line[at][1] + far * math.sin(turn))
        return [*line[: at + 1], tip, *line[at:]]

    kinds: dict[str, Callable[[], list[XY]]] = {
        "detour": lambda: detour(places),
        "three": lambda: detour(detour(spur(places))),
        "short": lambda: places[rng.randrange(1, n // 4 + 2) : n - rng.randrange(1, n // 4 + 2)],
        "other way": lambda: detour(places)[::-1],
        "lap": lambda: [*detour(places), *places[1:]],
        "way home": lambda: detour([*places, *places[-2::-1]]),
    }
    for kind, make in kinds.items():
        # Drawn by another hand: a few metres off, with other points.
        off = (rng.uniform(-6, 6), rng.uniform(-6, 6))
        yield kind, _line([(x + off[0], y + off[1]) for x, y in make()], rng.choice([0, 20, 90]))


@pytest.mark.parametrize("seed", range(6))
def test_any_edit_of_a_made_up_line(seed: int) -> None:
    rng = random.Random(seed)
    for shape, places in SHAPES.items():
        a = _line(places, rng.choice([0.0, 15.0, 80.0]))
        for kind, b in _edits(a, rng):
            try:
                _holds(a, b)
                _holds(b, a)
            except AssertionError as exc:
                raise AssertionError(f"{shape}, {kind}: {exc}") from exc


@pytest.mark.parametrize("golden", sorted(p.parent.name for p in ROUTES.glob("*/route.gpx")))
def test_any_edit_of_a_recorded_line(golden: str) -> None:
    global LAT, LON, EAST
    line = gpx_read(ROUTES / golden / "route.gpx", route_id=golden)
    LAT, LON = line.points[0].lat, line.points[0].lon
    EAST = NORTH * math.cos(math.radians(LAT))
    try:
        a = _line(_xy(line))
        rng = random.Random(golden)
        for kind, b in _edits(a, rng):
            try:
                _holds(a, b)
                _holds(b, a)
            except AssertionError as exc:
                raise AssertionError(f"{golden}, {kind}: {exc}") from exc
    finally:
        LAT, LON = 42.0, -71.0
        EAST = NORTH * math.cos(math.radians(LAT))


# --- said on each surface -----------------------------------------------------------------


def _files(tmp_path: Path, a: Route, b: Route) -> list[str]:
    from longrun.core.geo.gpx import gpx_write

    paths = [tmp_path / "a.gpx", tmp_path / "b.gpx"]
    for path, line in zip(paths, (a, b), strict=True):
        gpx_write(line, path)
    return [str(path) for path in paths]


def test_the_command_says_a_way_home_was_replaced_and_not_added(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from longrun.cli.main import app

    a = _line(OUT_AND_BACK, 40)
    b = _line([*STREET, *_moved(STREET[::-1], 0, 10, (0.0, 300.0))[1:]], 40)
    said = CliRunner().invoke(app, ["diff", *_files(tmp_path, a, b)]).output
    assert "4.00-8.00 km: 4.60 km another way (+600 m)" in said.replace("+599", "+600")
    assert "added at" not in said


def test_the_rest_of_the_line_says_how_much_longer_it_is() -> None:
    """A lap more is in no difference, and the differences alone did not make the whole."""
    from longrun.core.plan.diff import plan_diff

    west = [(x - 4000.0, y) for x, y in STREET]
    a = _line([*west, *LOOP[1:]], 50)
    b = _line([*_moved(west, 3, 5, (0.0, 300.0)), *LOOP[1:], *LOOP[1:]], 50)
    found = plan_diff(_plan(a), _plan(b))
    assert found.elsewhere_m == pytest.approx(12_000, abs=5)
    assert sum(s.length_delta_m for s in found.spans) + found.elsewhere_m == pytest.approx(
        b.length_m - a.length_m
    )
    assert any(line.startswith("on the rest of the line: +1") for line in found.lines())


def test_a_line_run_the_other_way_gets_its_own_turns() -> None:
    """Every point of it is on the old line, so the old turns were kept for it."""
    from types import SimpleNamespace
    from typing import Any, cast

    from longrun.core.models.routing import REROUTED
    from longrun.core.plan.refresh import _cues

    line, kept = _line(LOOP, 50), object()
    stored = cast(Any, SimpleNamespace(route=line, cues=kept))
    ctx = cast(Any, None)
    assert _cues(stored, line, None, ctx) is kept
    assert _cues(stored, _turned(line), None, ctx).reason == REROUTED
    assert _cues(stored, _line([*LOOP, *LOOP[1:]], 50), None, ctx).reason == REROUTED


def test_a_lock_on_a_way_home_that_was_left_is_said_to_be_left() -> None:
    from longrun.core.models.request import LockedRange
    from longrun.core.verify.checks import check_10_locks_intact

    a = _line(OUT_AND_BACK, 40)
    b = _line([*STREET, *_moved(STREET[::-1], 0, 10, (0.0, 300.0))[1:]], 40)
    home = LockedRange(start_m=5000, end_m=6000)
    (said,) = check_10_locks_intact(b, [home], a).offenders
    assert "of another way in place of 40" in said
    out = LockedRange(start_m=1000, end_m=2000)
    assert check_10_locks_intact(b, [out], a).offenders == []


def _plan(route: Route) -> Plan:
    from longrun.core.geo.segments import segment_route

    return Plan(
        id="p",
        request=PlanRequest(mode="repair", date=date(2026, 3, 15), start_time=time(7, 30)),
        route=route,
        segments=segment_route(route, max_len_m=100.0),
        results=[],
    )
