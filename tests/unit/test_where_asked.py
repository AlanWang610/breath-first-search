"""A point asked for on a bridge or in a tunnel is where it was asked (ADR 0139).

The engine here is a small map with GraphHopper's own rule: a point goes to the nearest way that is
none of what the request, or the router's configuration, keeps it off. Metres east and north of a
corner; the bridge runs east from it over water.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.data.cache import SqliteCache
from longrun.core.data.replay import Tape
from longrun.core.geo.gpx import haversine_m
from longrun.core.models.context import Budget
from longrun.core.models.geometry import LatLon, Pin, Route, RoutePoint
from longrun.core.models.plan import Plan
from longrun.core.routing.base import RouterUnavailable
from longrun.core.routing.cached import CachedRouter, route_args
from longrun.core.routing.detour import detour_waypoints
from longrun.core.routing.graphhopper import CAR_PROFILE, NO_FERRY, route_body
from longrun.core.routing.spurs import _Ground

LAT, LON = 37.8, -122.47
M_LAT = 111_195.0
M_LON = M_LAT * math.cos(math.radians(LAT))

#: What it is, and its two ends.
WAYS = [
    ("road", (-3000, 0), (0, 0)),
    ("bridge", (0, 0), (2000, 0)),
    ("road", (2000, 0), (3000, 0)),
    # A street 12 m beside the first of the bridge, and under it.
    ("road", (100, -12), (400, -12)),
    # A long tunnel with a street 5 m to one side over most of it.
    ("tunnel", (-2000, -1000), (-500, -1000)),
    ("road", (-1500, -1005), (-500, -1005)),
]


def at(x: float, y: float, kind: type[LatLon] = LatLon) -> LatLon:
    return kind(lat=LAT + y / M_LAT, lon=LON + x / M_LON)


def off_m(a: Any, b: Any) -> float:
    return haversine_m(a.lat, a.lon, b.lat, b.lon)


class World:
    asked: list[dict[str, Any]] = []
    down_after: int | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def paths(self, body: dict[str, Any], waypoints: Any) -> list[dict[str, Any]]:
        if World.down_after is not None and len(World.asked) >= World.down_after:
            raise RouterUnavailable("gone")
        World.asked.append(body)
        off = body.get("snap_preventions", ["tunnel", "bridge", "ferry"])
        taken = [self._snap(lon, lat, off) for lon, lat in body["points"]]
        line = []
        for (ax, ay), (bx, by) in zip(taken[:-1], taken[1:], strict=True):
            steps = max(1, int(math.hypot(bx - ax, by - ay) // 40))
            line += [
                (ax + (bx - ax) * i / steps, ay + (by - ay) * i / steps) for i in range(steps + 1)
            ]
        places = [at(x, y) for x, y in line]
        path = {
            "points": {"coordinates": [[p.lon, p.lat] for p in places]},
            "distance": 1.0,
            "snapped_waypoints": {
                "coordinates": [[p.lon, p.lat] for p in (at(*each) for each in taken)]
            },
        }
        if "leg_time" in (body.get("details") or []):
            legs = range(len(taken) - 1)
            path["details"] = {"leg_time": [[i, i + 1, 1000] for i in legs]}
            path["details"]["leg_distance"] = [
                [i, i + 1, math.dist(taken[i], taken[i + 1])] for i in legs
            ]
        return [path]

    def _snap(self, lon: float, lat: float, off: list[str]) -> tuple[float, float]:
        x, y = (lon - LON) * M_LON, (lat - LAT) * M_LAT
        reach = [(min(max(x, a[0]), b[0]), float(a[1])) for kind, a, b in WAYS if kind not in off]
        return min(reach, key=lambda p: math.hypot(p[0] - x, p[1] - y))

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        return track, [None] * len(track.points)

    def match_path(self, track: Route) -> dict[str, Any]:
        return {"points": {"coordinates": [[p.lon, p.lat] for p in track.points]}}


@pytest.fixture(autouse=True)
def world(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(World, "asked", [])
    monkeypatch.setattr(World, "down_after", None)


@pytest.fixture
def router(tmp_path: Path) -> Iterator[CachedRouter]:
    with SqliteCache(tmp_path / "c.sqlite", offline=False) as cache:
        yield CachedRouter(World(), cache, Budget(), graph="g")


def _ends(router: CachedRouter, a: LatLon, b: LatLon) -> tuple[float, float]:
    """How far from the two points asked for the line begins and ends."""
    line = router.route([a, b])
    return off_m(a, line.points[0]), off_m(b, line.points[-1])


HOME = at(-1000, 0)


def test_a_run_that_ends_on_a_bridge_ends_there(router: CachedRouter) -> None:
    """909 m short on the Golden Gate Bridge. A click on the middle of the deck is 13 m from the
    walkway, and is on the bridge too."""
    for y in (0, 13):
        _, short_m = _ends(router, HOME, at(1000, y))
        assert short_m == pytest.approx(y, abs=0.5)


def test_a_place_over_a_tunnel_does_not_drop_into_it(router: CachedRouter) -> None:
    line = router.route([at(-1000, -1000), HOME])
    assert off_m(line.points[0], at(-1000, -1005)) < 0.5
    assert len(World.asked) == 1, "the street is right there: nothing to ask again"


def test_nor_does_it_when_the_other_end_is_on_a_bridge(router: CachedRouter) -> None:
    """The router takes one rule for a whole request."""
    line = router.route([at(-1000, -1000), at(1000, 0)])
    assert off_m(line.points[0], at(-1000, -1005)) < 0.5
    assert off_m(line.points[-1], at(1000, 0)) < 0.5


def test_a_place_under_or_well_beside_a_bridge_stays_on_the_ground(router: CachedRouter) -> None:
    for place in (at(200, -12), at(200, -2), at(1000, 40)):
        line = router.route([HOME, place])
        assert off_m(line.points[-1], at(min(400, (place.lon - LON) * M_LON), -12)) < 0.5


def test_far_from_everything_the_line_is_not_asked_for_twice(router: CachedRouter) -> None:
    """A park. The question is about the place alone, and once for however many lines."""
    park = at(-1500, 700)
    router.route([HOME, park])
    router.route([at(-500, 0), park])
    asked = [body["points"] for body in World.asked]
    assert [len({tuple(p) for p in points}) for points in asked] == [2, 1, 2]


@pytest.mark.parametrize(("x", "y"), [(1000, 0), (200, 0), (-1800, -1000)])
def test_a_pin_is_on_the_bridge_or_in_the_tunnel_its_line_is(
    router: CachedRouter, x: float, y: float
) -> None:
    """110 m off on the Longfellow Bridge, and the way round was thrown away for it. Nor is the
    street 12 m below where the runner is."""
    _, off = _ends(router, HOME, at(x, y, Pin))
    assert off < 0.5


def test_a_supplied_line_a_few_metres_out_is_not_dropped_into_a_tunnel(
    router: CachedRouter,
) -> None:
    line = router.route([at(-1000, -996.0, Pin), HOME])
    assert off_m(line.points[0], at(-1000, -1005)) < 0.5


def test_every_place_cut_from_a_line_is_a_pin() -> None:
    line = Route(
        id="r",
        points=[
            RoutePoint(lat=p.lat, lon=p.lon, cum_dist_m=i * 100.0)
            for i, p in enumerate(at(i * 100.0, 0) for i in range(20))
        ],
    )
    assert all(isinstance(p, Pin) for p in detour_waypoints(line, 800.0, 900.0))
    from longrun.core.models.request import LockedRange, PlanRequest
    from longrun.core.plan.edits import redraw_waypoints

    request = PlanRequest(
        mode="generate",
        date="2026-12-29",
        start=at(0, 0),
        end=at(1900, 0),
        via=[at(100, 0)],
        locked=[LockedRange(start_m=600.0, end_m=1200.0)],
    )
    kinds = [type(p) for p in redraw_waypoints(request, line)]
    assert kinds[:2] == [LatLon, LatLon] and kinds[-1] is LatLon
    assert set(kinds[2:-1]) == {Pin}


def test_a_way_between_two_places_on_a_bridge_joins_the_line_on_it(router: CachedRouter) -> None:
    """What a detour is asked for."""
    line = Route(
        id="r",
        points=[
            RoutePoint(lat=p.lat, lon=p.lon, cum_dist_m=i * 100.0)
            for i, p in enumerate(at(500 + i * 100.0, 0) for i in range(8))
        ],
    )
    [way] = router.alternatives(line, k=2)
    assert off_m(way.points[0], line.points[0]) < 0.5
    assert off_m(way.points[-1], line.points[-1]) < 0.5

    assert isinstance(_Ground(line).place(350.0), Pin), "what mends a line that doubles back"


def test_a_crew_meets_on_a_bridge_and_never_in_a_tunnel(router: CachedRouter) -> None:
    [leg] = router.drive_legs([HOME, at(1000, 0)])
    assert leg.metres == pytest.approx(2000, abs=1)
    before = len(World.asked)
    router.drive_legs([HOME, at(-1800, -1000)])
    asked = World.asked[before:]
    assert [body["profile"] for body in asked] == [CAR_PROFILE] * len(asked)
    assert all("tunnel" in body.get("snap_preventions", ["tunnel"]) for body in asked)


def test_a_foot_request_is_still_kept_off_a_boat(router: CachedRouter) -> None:
    router.route([HOME, at(1000, 0)])
    assert all("ferry" in body.get("snap_preventions", ["ferry"]) for body in World.asked)
    assert all(NO_FERRY in body["custom_model"]["priority"] for body in World.asked)


def test_the_first_answer_stands_where_another_cannot_be_had(router: CachedRouter) -> None:
    for answered in (1, 2):
        World.asked, World.down_after = [], answered  # the place alone, then the line
        _, short_m = _ends(router, at(-1000 - 100 * answered, 0), at(1000, 0))
        assert short_m == pytest.approx(600, abs=1)
    World.down_after = None
    router.budget.api_calls_max = router.budget.api_calls_used + 1
    _, short_m = _ends(router, at(-900, 0), at(900, 0))
    assert short_m == pytest.approx(500, abs=1)


def test_each_question_has_its_own_recording_and_a_replay_asks_nothing(tmp_path: Path) -> None:
    ends = [HOME, at(1000, 0)]
    with SqliteCache(tmp_path / "c.sqlite", offline=False) as cache:
        drawn = CachedRouter(World(), cache, Budget(), graph="g").route(ends)
    asked = len(World.asked)
    with SqliteCache(tmp_path / "c.sqlite", offline=True) as cache:
        budget = Budget()
        assert CachedRouter(World(), cache, budget, graph="g").route(ends) == drawn
    assert (asked, len(World.asked), budget.api_calls_used) == (3, 3, 0)


@pytest.mark.parametrize("following", [False, True])
def test_a_recording_from_before_there_was_the_question_still_makes_its_plan(
    tmp_path: Path, following: bool
) -> None:
    """Offline it was a miss, and every plan with a place far from any way could not be made."""
    ends = [HOME, at(1000, 0)]
    with SqliteCache(tmp_path / "c.sqlite", offline=False) as cache:
        asked = CachedRouter(World(), cache, Budget(), graph="g")
        body = route_body(ends, details=("osm_way_id",))
        cache.tape = tape = Tape()
        then = asked._answered(body, ends, wait_s=1.0)
    with SqliteCache(tmp_path / "c.sqlite", offline=True) as cache:
        if following:
            cache.tape = Tape(tape.to_keep())
        replayed = CachedRouter(World(), cache, Budget(), graph="g").route(ends)
        assert cache.tape is None or cache.tape.missing is None
    drawn = then[0]["points"]["coordinates"]
    assert [replayed.points[-1].lon, replayed.points[-1].lat] == drawn[-1]


def test_what_is_sent_is_in_the_key_only_where_it_is_there() -> None:
    ends = [HOME, at(1000, 0)]
    body = route_body(ends)
    assert "snap_preventions" not in route_args(body, ends, "g")
    off = {**body, "snap_preventions": ["ferry"]}
    assert route_args(off, ends, "g")["snap_preventions"] == ["ferry"]


def test_a_plan_that_ends_on_a_bridge_ends_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole way from the command: `longrun plan --to` the bridge, and check 11."""
    monkeypatch.setattr("longrun.core.routing.graphhopper.GraphHopperRouter", World)
    monkeypatch.setattr("longrun.planning._answers", lambda url: True)
    monkeypatch.setenv("LONGRUN_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LONGRUN_GRAPHHOPPER_URL", "http://router.invalid")
    end, out = at(1000, 0), tmp_path / "out"
    said = CliRunner().invoke(
        app,
        [
            *("plan", "--from", f"{HOME.lat},{HOME.lon}", "--to", f"{end.lat},{end.lon}"),
            *("--date", "2026-03-15", "--utc-offset", "-7", "--rounds", "0"),
            *("--fixtures", str(tmp_path / "empty"), "--out", str(out)),
        ],
    )
    assert said.exit_code == 0, said.output
    plan = Plan.model_validate(json.loads((out / "plan.json").read_text(encoding="utf-8")))
    assert off_m(plan.route.points[-1], end) < 1
    assert plan.verify is not None
    assert not [c for c in plan.verify.results if c.number == 11 and c.status == "failed"]
