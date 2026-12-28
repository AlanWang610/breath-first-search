"""A gate that is shut to the public is told, and one that is not the runner's is not (ADR 0150).

The shapes are those of the map: the Felton Gables gate in the middle of a cycleway, one in Boston
where a drive crosses a path, and the gate of a drive a few metres from a pavement.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from shapely.geometry import LineString, Point
from tests.unit.test_scorers import _close_caches, _codes, _ctx, _write
from tests.unit.test_stops_met import at, line

from longrun.agent.loop import plan_route
from longrun.core.geo.gpx import normalize
from longrun.core.geo.segments import segment_route
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import FlagKind, ScorerResult
from longrun.core.models.request import PlanRequest
from longrun.core.pacing.on_route import pace_route
from longrun.core.plan.unverified import sentences, unverified
from longrun.core.plan.warnings import closed_to_runners, own_gates
from longrun.core.scorers._gates import BARRIERS, closed_by, gates_on_line
from longrun.core.scorers.access_hours import access_hours
from longrun.core.scorers.legality import legality
from longrun.core.scorers.stop_density import stop_density
from longrun.core.verify.runner import gpx_verify

__all__ = ["_close_caches"]

PATH, BEYOND, SIDE, STREET = 1, 2, 3, 4
START = datetime(2026, 9, 4, 7, 0)


class Ground:
    """A runner going a kilometre north at x = 0, and what is mapped about them."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.ways: list[tuple[dict[str, Any], LineString]] = []
        self.nodes: list[tuple[dict[str, Any], Point]] = []

    def way(self, way_id: int, *metres: tuple[float, float], **tags: str) -> None:
        self.ways.append(({"way_id": way_id, "highway": "footway", **tags}, line(*metres)))

    def gate(self, x: float, y: float, barrier: str = "gate", **tags: str) -> None:
        self.nodes.append(({"kind": barrier, "barrier": barrier, **tags}, Point(at(x, y))))

    def around(self) -> None:
        """A public way from one end of the path to the other."""
        self.way(STREET, (0, 0), (60, 0), (60, 1000), (0, 1000), highway="residential")

    def written(self) -> Any:
        _write(self.root / "ways.gpkg", [t for t, _ in self.ways], [g for _, g in self.ways])
        _write(self.root / "nodes.gpkg", [t for t, _ in self.nodes], [g for _, g in self.nodes])
        return _ctx(self.root)

    def run(self, x: float = 0.0, ways: Any = None, step: int = 20) -> tuple[Route, list[Segment]]:
        ys = range(0, 1001, step)
        route = Route(id="r", points=normalize([(*at(x, y)[::-1], None) for y in ys]))
        ids = [ways(y) if ways else PATH for y in ys]
        return route, segment_route(route, way_ids=ids)

    def legality(self, **how: Any) -> tuple[ScorerResult, list[Segment], Route]:
        route, segments = self.run(**how)
        return legality(route, segments, self.written()), segments, route


@pytest.fixture
def ground(tmp_path: Path) -> Ground:
    """A path a kilometre long, with a street that goes round it."""
    found = Ground(tmp_path)
    found.way(PATH, *[(0, y) for y in range(0, 1001, 20)])
    found.around()
    return found


def _verdicts(result: ScorerResult) -> list[Any]:
    return [m.values["gate"] for m in result.measurements if "gate" in m.values]


# --- what the tags say ---------------------------------------------------------


@pytest.mark.parametrize(
    ("tags", "code"),
    [
        ({"locked": "yes"}, "gate_locked"),
        ({"locked": "yes", "foot": "yes"}, None),
        ({"access": "private"}, "gate_access_private"),
        ({"access": "private", "foot": "permissive"}, None),
        ({"access": "no", "foot": "designated"}, None),
        ({"access": "yes", "foot": "no"}, "gate_foot_no"),
        ({"foot": "private"}, "gate_foot_private"),
        ({"access": "customers"}, None),
        ({"foot": "customers", "locked": "yes"}, None),
        ({"access": "permit"}, "gate_not_public"),
        ({"locked": "yes", "opening_hours": "sunrise-sunset"}, None),
        ({"locked": "yes", "opening_hours": "24/7"}, "gate_locked"),
        ({"locked": "no"}, None),
        ({}, None),
    ],
)
def test_foot_is_read_first(tags: dict[str, str], code: str | None) -> None:
    assert closed_by(tags) == code


# --- a gate the line goes through ----------------------------------------------


def test_a_locked_gate_fails_check_5_and_is_said_everywhere(ground: Ground) -> None:
    ground.gate(0, 500, locked="yes", name="Class of 1870 Gate")
    result, segments, route = ground.legality()

    [flag] = result.flags
    assert (flag.kind, flag.reason_code) == (FlagKind.HARD, "gate_locked")
    assert "Class of 1870 Gate" in (flag.detail or "") and "locked=yes" in (flag.detail or "")
    [(start_m, end_m)] = flag.ground_m
    assert start_m < 500 < end_m and end_m - start_m < 10

    [place] = result.waypoints
    assert (place.kind, round(place.cum_dist_m), place.detail) == ("gate", 500, "gate_locked")

    [said] = closed_to_runners([result], segments)
    assert "a gate at km 0.50" in said and "locked=yes" in said

    request = PlanRequest(mode="repair", date=START.date(), start_time=START.time())
    check = gpx_verify(route, request, segments, [result]).results[4]
    assert (check.status, check.offenders) == ("failed", [flag.segment_id])


@pytest.mark.parametrize(
    "way",
    [{"highway": "cycleway", "foot": "designated"}, {"access": "permissive"}, {"highway": "track"}],
)
def test_a_lock_on_a_way_for_walkers_or_for_cars_is_said_and_has_its_waypoint(
    tmp_path: Path, way: dict[str, str]
) -> None:
    """A trail open on foot was "DO NOT RUN" for the lock on its car gate, and led round (#313)."""
    ground = Ground(tmp_path)
    ground.way(PATH, *[(0, y) for y in range(0, 501, 20)], **way)
    ground.way(BEYOND, *[(0, y) for y in range(500, 1001, 20)], **way)
    ground.around()
    ground.gate(0, 500, locked="yes", access="private", note="For members  only")
    result, segments, _ = ground.legality(ways=lambda y: PATH if y < 500 else BEYOND)
    assert not result.flags and _verdicts(result) == ["doubt"]
    assert [w.label for w in result.waypoints] == ["gate, may be shut"]
    [said] = sentences(unverified([result], segments))
    assert "km 0.50" in said and "locked=yes" in said
    assert 'a note on the map says "For members only"' in said


def test_nobody_on_foot_is_shut_on_a_road_too(tmp_path: Path) -> None:
    ground = Ground(tmp_path)
    ground.way(PATH, *[(0, y) for y in range(0, 1001, 20)], highway="track", foot="yes")
    ground.around()
    ground.gate(0, 500, locked="yes", foot="no")
    assert _codes(ground.legality()[0]) == ["gate_foot_no"]


def test_a_gate_run_through_twice_is_flagged_both_times(ground: Ground) -> None:
    ground.gate(0, 300, locked="yes")
    there = [*range(0, 1001, 20), *range(980, -1, -20)]
    route = Route(id="r", points=normalize([(*at(0, y)[::-1], None) for y in there]))
    segments = segment_route(route, way_ids=[PATH] * len(there))
    result = legality(route, segments, ground.written())
    assert [round(w.cum_dist_m, -1) for w in result.waypoints] == [300, 1700]


# --- a gate it does not ----------------------------------------------------------


@pytest.mark.parametrize("off_m", [2.0, 4.0, 9.0])
def test_a_drives_gate_beside_the_pavement_is_never_told(ground: Ground, off_m: float) -> None:
    ground.way(SIDE, (30, 500), (off_m, 500), (0, 500), highway="service")
    ground.gate(off_m, 500, locked="yes", access="private")
    result, *_ = ground.legality()
    assert not result.flags and not result.waypoints and not _verdicts(result)


def test_a_line_that_ends_or_turns_round_at_a_gate_does_not_go_through_it(ground: Ground) -> None:
    ground.gate(0, 1000, locked="yes")
    ground.way(BEYOND, (0, 1000), (0, 1200))
    result, *_ = ground.legality()
    assert not _verdicts(result)

    there = [*range(0, 1001, 20), *range(980, -1, -20)]
    route = Route(id="r", points=normalize([(*at(0, y)[::-1], None) for y in there]))
    segments = segment_route(route, way_ids=[PATH] * len(there))
    assert gates_on_line(route, segments, ground.written()) == []


def test_a_gate_at_a_corner_is_the_one_of_the_way_that_leads_off(ground: Ground) -> None:
    """Straight on past it is in doubt; in through it is not."""
    ground.way(SIDE, (0, 500), (20, 500), (40, 500))
    ground.way(BEYOND, (40, 500), (40, 300), (0, 300))
    ground.gate(0, 500, access="private")
    result, *_ = ground.legality()
    assert _verdicts(result) == ["doubt"] and not result.flags

    turns = [*((0, y) for y in range(0, 501, 20)), (20, 500), (40, 500)]
    route = Route(id="r", points=normalize([(*at(x, y)[::-1], None) for x, y in turns]))
    segments = segment_route(route, way_ids=[*[PATH] * 25, SIDE, SIDE, SIDE])
    [gate] = gates_on_line(route, segments, ground.written())
    assert gate.verdict == "shut"


# --- in doubt: said, and not failed ----------------------------------------------


@pytest.mark.parametrize(
    ("barrier", "tags", "way"),
    [
        ("lift_gate", {"access": "private"}, {}),
        ("swing_gate", {"access": "no"}, {}),
        ("bollard", {"access": "no"}, {}),
        ("cycle_barrier", {"access": "private"}, {}),
        ("gate", {"access": "private"}, {"highway": "service"}),
        ("gate", {"access": "no"}, {"highway": "path", "foot": "yes"}),
        ("gate", {"access": "permit"}, {}),
        ("gate", {"access": "permissive", "locked": "yes"}, {}),
        ("gate", {"locked": "yes", "opening_hours": "24/7"}, {}),
    ],
)
def test_what_may_be_open_on_foot_is_said_and_flags_nothing(
    tmp_path: Path, barrier: str, tags: dict[str, str], way: dict[str, str]
) -> None:
    ground = Ground(tmp_path)
    ground.way(PATH, *[(0, y) for y in range(0, 1001, 20)], **way)
    ground.around()
    ground.gate(0, 500, barrier, **tags)
    result, segments, route = ground.legality()

    # What is locked is worth looking out for on the way.
    shown = barrier == "gate" and "locked" in tags
    assert not result.flags and len(result.waypoints) == shown
    [said] = sentences(unverified([result], segments))
    assert "km 0.50" in said and next(iter(tags)) in said and "Look before you run" in said

    request = PlanRequest(mode="repair", date=START.date(), start_time=START.time())
    check = gpx_verify(route, request, segments, [result]).results[4]
    assert check.status == "skipped" and check.undecided and "km 0.50" in (check.detail or "")


def test_a_private_gate_among_footways_is_shut(ground: Ground) -> None:
    ground.gate(0, 500, access="private")
    assert _codes(ground.legality()[0]) == ["gate_access_private"]


def test_a_watch_that_is_metres_out_is_told_and_not_failed(ground: Ground) -> None:
    ground.gate(0, 500, locked="yes")
    result, *_ = ground.legality(x=4.0)
    assert _verdicts(result) == ["doubt"] and not result.flags


# --- the runner's own ------------------------------------------------------------


@pytest.mark.parametrize("way_back", [False, True])
def test_the_only_gate_out_of_where_a_run_begins_or_ends_does_not_fail_it(
    tmp_path: Path, way_back: bool
) -> None:
    ground = Ground(tmp_path)
    ground.way(PATH, *[(0, y) for y in range(0, 1001, 20)])
    ground.way(SIDE, (0, 40), (30, 40), (30, 80))
    ground.way(STREET, (0, 100), (300, 100), (900, 100), highway="residential")
    y = 900 if way_back else 80
    if way_back:
        ground.way(BEYOND, (0, 940), (30, 940))
    ground.gate(0, y, locked="yes")
    result, segments, _ = ground.legality()
    assert _verdicts(result) == ["own"] and not result.flags and not result.waypoints
    [said] = own_gates([result], segments)
    assert ("ends" if way_back else "starts") in said and f"km {y / 1000:.2f}" in said


def test_a_gate_with_an_open_way_beside_it_is_nobodys_own(tmp_path: Path) -> None:
    ground = Ground(tmp_path)
    ground.way(PATH, *[(0, y) for y in range(0, 1001, 20)])
    ground.way(STREET, (0, 40), (100, 40), (900, 40), highway="residential")
    ground.gate(0, 80, locked="yes")
    assert _codes(ground.legality()[0]) == ["gate_locked"]


# --- the way past ------------------------------------------------------------------


class _Junction:
    """A router that goes through the gate as if it were not there, and has a way past it that
    is ten metres off: closing sixty about the gate closes both."""

    name = "stub"

    def __init__(self) -> None:
        self.closed: list[list[str]] = []

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kw: Any) -> list[Route]:
        areas = [str(each["id"]) for each in kw["avoid_polygons"]]
        self.closed.append(areas)
        if any(each.startswith("detour") for each in areas):
            return []
        off = 10.0 if any(each.startswith("gate") for each in areas) else 0.0
        ends = {0, len(gpx.points) - 1}
        shift = at(off, 0)[0] - at(0, 0)[0]
        points = [
            (p.lat, p.lon + (0.0 if i in ends else shift), None) for i, p in enumerate(gpx.points)
        ]
        return [Route(id=f"alt-{len(self.closed)}", points=normalize(points))]

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        return track, [None] * len(track.points)


def _repaired(ground: Ground, router: _Junction) -> Any:
    route, _ = ground.run()
    request = PlanRequest(mode="repair", date=START.date(), start_time=START.time())
    return plan_route(request, ground.written(), start_at=START, route=route, router=router)


def test_a_reroute_finds_the_public_way_past_a_gate(ground: Ground) -> None:
    ground.way(BEYOND, (0, 0), *[(10, y) for y in range(0, 1001, 20)], (0, 1000))
    ground.gate(0, 500, locked="yes")
    router = _Junction()
    plan = _repaired(ground, router).plan

    assert ["gate_0"] in router.closed
    assert not plan.result("legality").flags
    assert plan.verify.results[4].status == "passed"


def test_a_run_from_behind_its_own_gate_is_left_as_it_is_and_fails_nothing(tmp_path: Path) -> None:
    ground = Ground(tmp_path)
    ground.way(PATH, *[(0, y) for y in range(0, 1001, 20)])
    ground.way(STREET, (0, 100), (900, 100), highway="residential")
    ground.gate(0, 80, locked="yes")
    router = _Junction()
    plan = _repaired(ground, router).plan

    assert plan.route.length_m == pytest.approx(1000, abs=1)
    assert plan.verify.results[4].status == "passed"
    assert not any(each for each in router.closed if each[0].startswith("gate"))
    assert any("starts behind a gate" in each for each in plan.warnings)


# --- the clock ---------------------------------------------------------------------


def _hours(ground: Ground, spec: str, start: datetime = START) -> ScorerResult:
    ground.gate(0, 500, opening_hours=spec)
    route, segments = ground.run()
    etas = [start + timedelta(minutes=p.cum_dist_m / 200) for p in route.points]
    return access_hours(route, segments, ground.written(), etas)


def test_a_gate_is_asked_for_its_hours_when_the_runner_gets_there(ground: Ground) -> None:
    result = _hours(ground, "Mo-Su 07:30-18:00")
    [flag] = result.flags
    assert (flag.kind, flag.reason_code) == (FlagKind.SOFT, "gate_shut_at_eta")
    assert "at 07:02" in (flag.detail or "") and "07:30-18:00" in (flag.detail or "")
    assert [w.kind for w in result.waypoints] == ["gate"]
    total = next(m.values for m in result.measurements if m.segment_id == "route")
    assert total["earliest_feasible_start_shift_min"] == pytest.approx(27.5, abs=0.1)


def test_a_gate_that_is_open_then_is_not_told(ground: Ground) -> None:
    result = _hours(ground, "sunrise-sunset", START.replace(hour=12))
    assert not result.flags and not result.waypoints
    assert any(entry.kind == "gate_hours" and entry.checked for entry in result.coverage)


def test_hours_nobody_can_read_are_said_to_be_unread(ground: Ground) -> None:
    result = _hours(ground, "week 1-20 08:00+")
    assert set(_codes(result)) == {"gate_hours_unread"}


def test_a_line_with_no_such_gate_has_no_row_for_one(ground: Ground) -> None:
    ground.gate(0, 500)
    route, segments = ground.run()
    result = access_hours(route, segments, ground.written(), None)
    assert not any(entry.kind == "gate_hours" for entry in result.coverage)


# --- what was not read -----------------------------------------------------------


def test_with_no_layer_of_nodes_the_gates_are_not_checked(ground: Ground) -> None:
    route, segments = ground.run()
    _write(ground.root / "ways.gpkg", [t for t, _ in ground.ways], [g for _, g in ground.ways])
    result = legality(route, segments, _ctx(ground.root))
    [entry] = [e for e in result.coverage if e.kind == "osm_gate_tags"]
    assert not entry.checked and "not established" in (entry.reason or "") and not result.flags


def test_a_layer_with_gates_and_no_tags_is_not_checked(ground: Ground) -> None:
    ground.nodes.append(({"kind": "gate"}, Point(at(0, 500))))
    result, *_ = ground.legality()
    assert [e.checked for e in result.coverage if e.kind == "osm_gate_tags"] == [False]


# --- the time it stands, and the course ------------------------------------------


def test_a_shut_gate_is_not_ten_seconds_without_a_word(ground: Ground) -> None:
    ground.gate(0, 500, locked="yes")
    route, segments = ground.run()
    ctx = ground.written()
    total = stop_density(route, segments, ctx).measurements[-1].values
    assert (total["gates"], total["gates_shut"]) == (1, 1)
    caveats = pace_route(route, segments, ctx, START, None).caveats
    assert any("1 of those gates is shut" in each for each in caveats)


def test_only_what_is_shut_takes_a_place_on_the_watch(ground: Ground) -> None:
    ground.gate(0, 300, "bollard", access="no")
    ground.gate(0, 500, locked="yes")
    ground.gate(0, 700, foot="yes", access="private")
    result, *_ = ground.legality()
    assert [round(w.cum_dist_m) for w in result.waypoints] == [500]


def test_the_barriers_asked_for_are_ones_the_loader_keeps() -> None:
    from longrun.core.data.osm import NODE_KINDS

    assert set(BARRIERS) <= NODE_KINDS["barrier"]
