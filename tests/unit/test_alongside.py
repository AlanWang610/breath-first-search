"""Whether a run goes along a shut street or crosses it, piece by piece (ADR 0013, gate 2).

A run 138 m up North 12th Street in Kansas City, Kansas, shut from 30 November to 11 January, that
then turned off it was told that check 6 had passed: the two lines cross at the corner, and it was
the next street's direction that was compared (results/114).
"""

from __future__ import annotations

import json
import tracemalloc
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from longrun.core.data.file_store import FileLayerStore
from longrun.core.geo.gpx import haversine_m
from longrun.core.geo.segments import segment_route
from longrun.core.models.features import Feature
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.scorers._closed_road import Roads
from longrun.core.scorers.closures import RouteFrame, is_hard, runs_along

#: Metres east and north of one corner in Kansas City, Kansas, as degrees.
LAT, LON = 39.104, -94.640
XY = tuple[float, float]


def _at(x: float, y: float) -> tuple[float, float]:
    return LON + x / 86_290.0, LAT + y / 111_195.0


def _run(*corners: XY, every_m: float = 20.0) -> Route:
    points: list[RoutePoint] = []
    along = 0.0
    for a, b in zip(corners, [*corners[1:], corners[-1]], strict=True):
        steps = max(1, int(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5 / every_m))
        for i in range(steps):
            lon, lat = _at(a[0] + (b[0] - a[0]) * i / steps, a[1] + (b[1] - a[1]) * i / steps)
            if points:
                along += haversine_m(points[-1].lat, points[-1].lon, lat, lon)
            points.append(RoutePoint(lat=lat, lon=lon, cum_dist_m=along))
    return Route(id="r", points=points)


def _shut(*corners: XY, kind: str = "LineString") -> Feature:
    drawn: Any = [list(_at(*c)) for c in corners]
    return Feature(
        kind="closures",
        category="all-lanes-closed",
        geometry={"type": kind, "coordinates": [drawn] if kind == "Polygon" else drawn},
        tier=1,
        confidence=0.95,
        start=datetime(2026, 11, 30, 6),
        end=datetime(2027, 1, 11, 6),
    )


def _along(run: Route, shut: Feature) -> float:
    stretches, _, _ = runs_along(shut, RouteFrame(run))
    return sum(b - a for a, b in stretches)


@pytest.mark.parametrize("aside_m", [-2.0, 0.0, 2.0])
@pytest.mark.parametrize("up_m", [176.0, 440.0, 880.0])
def test_a_run_up_a_shut_street_that_turns_off_it_was_on_it(up_m: float, aside_m: float) -> None:
    """The street is shut past the corner too, and drawn a little to one side of the run."""
    run = _run((0, 0), (0, up_m), (600, up_m))
    shut = _shut((aside_m, -50), (aside_m, up_m + 300))
    assert _along(run, shut) == pytest.approx(up_m, abs=8)
    stretches, _, cum_m = runs_along(shut, RouteFrame(run))
    assert cum_m == stretches[0][0] == pytest.approx(0, abs=2), "met where it begins"
    assert is_hard(shut, bool(stretches), datetime(2026, 12, 28, 14))


def _strip(kind: str = "Polygon") -> Feature:
    """The carriageway of a street, 16 m wide and 400 m long, as an area."""
    return _shut((-8, -200), (8, -200), (8, 200), (-8, 200), (-8, -200), kind=kind)


@pytest.mark.parametrize(
    ("run", "shut", "along_m"),
    [
        (_run((0, 0), (0, 300), (300, 300)), _shut((0, 0), (0, 300), (300, 300)), 600),
        (_run((0, 0), (600, 0)), _shut((400, 3), (100, 3)), 300),
        (_run((0, 0), (600, 0)), _shut((100, 15), (400, 15)), 300),
        (_run((0, 0), (600, 0)), _shut((200, 0), (215, 0)), 15),
        (_run((0, 0), (2000, 0)), _shut((100, 0), (1900, 0), kind="MultiPoint"), 1800),
        (_run((0, -300), (0, 0), (60, 0), (60, 300)), _shut((-300, 0), (300, 0)), 68),
        (_run((0, -300), (0, 300)), _strip(), 385),
        (
            _run((-1000, 0), (1000, 0)),
            _shut((-500, -700), (500, -700), (500, 300), (-500, 300), (-500, -700), kind="Polygon"),
            960,
        ),
    ],
    ids=[
        "both turn one corner",
        "drawn the other way",
        "the pavement beside it",
        "shorter than a crossing and all of it on the line",
        "given as its two ends",
        "a block of it between two streets",
        "an area as long as the street",
        "a closed park gone through",
    ],
)
def test_what_is_run_along(run: Route, shut: Feature, along_m: float) -> None:
    assert _along(run, shut) == pytest.approx(along_m, abs=10)


@pytest.mark.parametrize(
    ("run", "shut"),
    [
        (_run((-300, 0), (300, 0)), _shut((0, -300), (0, 300))),
        (_run((-300, -300), (300, 300)), _shut((0, -300), (0, 300))),
        (_run((0, -300), (0, 0), (15, 0), (15, 300)), _shut((-300, 0), (300, 0))),
        (
            _run((0, -300), (0, 0), (12, 0), (12, 300), (12, 0), (0, 0), (0, -300)),
            _shut((-300, 0), (300, 0)),
        ),
        (_run((0, -300), (0, 0), (12, 0), (12, 300)), _shut((-14, 0), (26, 0))),
        (_run((-300, 0), (300, 0)), _strip()),
        (_run((-300, 0), (0, 0)), _shut((0, 0), (300, 0))),
        (_run((0, 0), (300, 0)), _shut((-300, 0), (0, 0))),
        (_run((0, -300), (0, 0), (-300, 0)), _shut((0, 0), (0, 300))),
        (_run((0, 0), (600, 0)), _shut((100, 25), (400, 25))),
        (_run((0, 0), (600, 0)), _shut((300, 0), kind="Point")),
    ],
    ids=[
        "at right angles",
        "at an angle",
        "over a staggered crossroads",
        "over it there and back",
        "over it where 40 m of the street are shut",
        "from side to side of an area",
        "it begins where the run ends",
        "it ends where the run begins",
        "the run turns off where it begins",
        "a street 25 m away",
        "one point",
    ],
)
def test_what_is_crossed_or_only_met(run: Route, shut: Feature) -> None:
    assert _along(run, shut) == 0


def test_a_trace_that_shakes_is_still_on_the_street_and_still_crosses_one() -> None:
    """A watch puts a runner 3 m to either side of where they are, every few metres."""
    shaken = [(x, 3.0 if i % 2 else -3.0) for i, x in enumerate(range(0, 600, 12))]
    run = _run(*shaken, every_m=50)
    assert _along(run, _shut((100, 0), (400, 0))) == pytest.approx(300, abs=40)
    assert _along(run, _shut((300, -300), (300, 300))) == 0


def test_a_kink_in_the_line_does_not_make_two_crossings_of_one_stretch() -> None:
    """Forty metres of a shut street with a step from one side of it to the other half way."""
    run = _run((50, 300), (50, 0), (64, 0), (64, 12), (78, 12), (78, 300), every_m=5)
    assert _along(run, _shut((0, 0), (200, 0))) == pytest.approx(48, abs=4)


# --- which road it is that is shut -------------------------------------------

#: One way of a map: its id, its tags, its line.
Way = tuple[int, dict[str, str], tuple[XY, ...]]

RAMP: Way = (1, {"highway": "motorway_link"}, ((-300, 0), (300, 0)))
STREET: Way = (1, {"highway": "secondary"}, ((-300, 0), (300, 0)))
BRIDGE = {"bridge": "yes", "layer": "1"}
TUNNEL = {"tunnel": "yes", "layer": "-1"}
#: Two real trunk roads with `foot=no` that people walk along, on the pavement (results/130).
ARMOUR_ROAD = {"highway": "trunk", "foot": "no", "sidewalk:right": "separate"}
ROSS_ISLAND = {"highway": "trunk", "foot": "no", "sidewalk": "left", **BRIDGE}
#: Forty metres beside the road, and over or under it.
OVER = ((0, 14), (60, 14), (60, -200))
BESIDE = ((-200, 14), (200, 14))


def _along_by_the_map(
    tmp_path: Path,
    ways: list[Way],
    run: tuple[XY, ...],
    on: int | None,
    closed: tuple[XY, ...] = ((-300, 0), (300, 0)),
) -> bool:
    """Whether a run on one way of a map is along the road that is shut, from -300 to 300."""
    rows = [
        {
            "type": "Feature",
            "properties": {"way_id": way_id, **tags},
            "geometry": {"type": "LineString", "coordinates": [list(_at(*c)) for c in line]},
        }
        for way_id, tags, line in ways
    ]
    if rows:
        layer = {"type": "FeatureCollection", "features": rows}
        (tmp_path / "ways.geojson").write_text(json.dumps(layer), encoding="utf-8")
    route = _run(*run)
    frame = RouteFrame(route)
    ctx: Any = SimpleNamespace(layers=FileLayerStore(tmp_path))
    roads = Roads(route, frame, segment_route(route, [on] * len(route.points)), ctx)
    shut = _shut(*closed)
    assert runs_along(shut, frame)[0], "the lines alone say that it is"
    return bool(runs_along(shut, frame, roads)[0])


def _way(tags: dict[str, str], line: tuple[XY, ...], way_id: int = 2) -> Way:
    return way_id, tags, line


@pytest.mark.parametrize(
    ("closed", "mine"),
    [
        (RAMP[1], _way({"highway": "footway"} | BRIDGE, OVER)),
        (RAMP[1], _way({"highway": "footway"}, BESIDE)),
        ({"highway": "motorway"}, _way({"highway": "tertiary"}, BESIDE)),
        (
            {"highway": "construction", "construction": "motorway"},
            _way({"highway": "path"}, BESIDE),
        ),
        ({"highway": "motorway"} | BRIDGE, _way({"highway": "tertiary"} | BRIDGE, BESIDE)),
        ({"highway": "motorway"} | BRIDGE, _way({"highway": "cycleway"}, BESIDE)),
        (RAMP[1] | BRIDGE, _way({"highway": "footway"} | BRIDGE, OVER)),
        ({"highway": "trunk", "motorroad": "yes"}, _way({"highway": "footway"}, BESIDE)),
        (STREET[1], _way({"highway": "footway"} | BRIDGE, OVER)),
        (STREET[1], _way({"highway": "footway"} | TUNNEL, OVER)),
        (STREET[1] | BRIDGE, _way({"highway": "residential"}, OVER)),
    ],
    ids=[
        "a footbridge over a ramp",
        "a footway beside a ramp",
        "a street beside a motorway",
        "a motorway that is being rebuilt",
        "a street's bridge beside a motorway's",
        "a cycleway on the ground beside a motorway's bridge",
        "a footbridge over a ramp that is on a bridge",
        "a motorroad",
        "a footbridge over a street",
        "a subway under a street",
        "a street under a street's bridge",
    ],
)
def test_a_road_the_run_is_not_on_closes_nothing(
    tmp_path: Path, closed: dict[str, str], mine: Way
) -> None:
    """Highland Avenue's on-ramp in Phoenix was shut, and a run over its footbridge went 2 km round;
    a 48 km line failed for 32 m of footway beside the mouth of another (results/121)."""
    assert not _along_by_the_map(tmp_path, [(1, closed, STREET[2]), mine], mine[2], mine[0])


@pytest.mark.parametrize(
    ("ways", "run", "on"),
    [
        ([STREET, _way({"highway": "footway"}, BESIDE)], BESIDE, 2),
        ([STREET, _way({"highway": "cycleway"}, BESIDE)], BESIDE, 2),
        ([(1, {"highway": "trunk"}, STREET[2]), _way({"highway": "footway"}, BESIDE)], BESIDE, 2),
        (
            [
                (
                    1,
                    {"highway": "construction", "construction": "trunk", "access": "no"},
                    STREET[2],
                ),
                _way({"highway": "footway"}, BESIDE),
            ],
            BESIDE,
            2,
        ),
        ([(1, ARMOUR_ROAD, STREET[2]), _way({"highway": "footway"}, BESIDE)], BESIDE, 2),
        ([(1, ROSS_ISLAND, STREET[2]), _way({"highway": "footway"} | BRIDGE, BESIDE)], BESIDE, 2),
        (
            [
                (1, {"highway": "motorway"} | BRIDGE, STREET[2]),
                _way({"highway": "cycleway"} | BRIDGE, BESIDE),
            ],
            BESIDE,
            2,
        ),
        ([(1, STREET[1] | BRIDGE, STREET[2]), _way({"highway": "footway"}, BESIDE)], BESIDE, 2),
        ([STREET, _way({"highway": "footway"} | BRIDGE, BESIDE)], BESIDE, 2),
        ([RAMP], RAMP[2], 1),
        ([RAMP, _way({"highway": "motorway_link"}, BESIDE)], BESIDE, 2),
        ([RAMP, _way({"highway": "footway"}, BESIDE)], BESIDE, None),
        (
            [
                RAMP,
                _way({"highway": "residential"}, ((-300, 3), (300, 3)), 3),
                _way({"highway": "footway"}, BESIDE),
            ],
            BESIDE,
            2,
        ),
        ([_way({"highway": "footway"}, BESIDE)], BESIDE, 2),
        ([_way({"railway": "rail"}, BESIDE)], BESIDE, 2),
        ([], BESIDE, 2),
    ],
    ids=[
        "the pavement of a street",
        "a cycleway beside a street",
        "the pavement of a trunk road people may walk along",
        "the pavement of a trunk road that is being rebuilt",
        "Armour Road's pavement in North Kansas City",
        "the walkway of the Ross Island Bridge in Portland",
        "a cycleway on a motorway's bridge",
        "a bridge's pavement that is not said to be on it",
        "a footbridge over a creek beside a street",
        "on the ramp itself",
        "on another ramp",
        "nobody knows what way the run is on",
        "a ramp and a street, and it may be either",
        "only the run's own way is on the map",
        "only a railway is on the map",
        "no map",
    ],
)
def test_a_road_the_run_may_be_on_is_closed_as_before(
    tmp_path: Path, ways: list[Way], run: tuple[XY, ...], on: int | None
) -> None:
    assert _along_by_the_map(tmp_path, ways, run, on)


def test_a_divided_street_that_is_drawn_down_its_middle(tmp_path: Path) -> None:
    """Fashion Island Boulevard in San Mateo goes under a freeway. Where that is over the middle of
    a street it is nearer to a line drawn there than either side of the street is."""
    freeway = (1, {"highway": "motorway"} | BRIDGE, STREET[2])
    half = {"highway": "primary", "oneway": "yes", "name": "Fashion Island Boulevard"}
    north, south = ((-300, 9), (300, 9)), ((300, -9), (-300, -9))
    ways = [freeway, _way(half, north), _way(half, south, 3)]
    assert _along_by_the_map(tmp_path, ways, north, 2)
    assert _along_by_the_map(tmp_path, ways, south, 3)
    # Two streets, one on each side, are no divided one, and neither is one side by itself.
    ways[2] = _way(half | {"name": "Mariners Island Boulevard"}, south, 3)
    assert not _along_by_the_map(tmp_path, ways, north, 2)
    assert not _along_by_the_map(tmp_path, ways[:2], north, 2)


def test_a_closure_as_long_as_a_long_run(tmp_path: Path) -> None:
    """Every place on the run against every place on the closure was 2 GB for 48 km."""
    line = ((-300.0, 0.0), (40_000.0, 0.0))
    ways = [(1, STREET[1], line), _way({"highway": "footway"}, ((-300, 14), (40_000, 14)))]
    tracemalloc.start()
    assert _along_by_the_map(tmp_path, ways, ((-300, 14), (40_000, 14)), 2, line)
    most = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert most < 300e6


def test_the_mouth_of_a_ramp_is_the_ramps(tmp_path: Path) -> None:
    """At E Bethany Home Road in Phoenix the street goes the ramp's way for its first ten metres,
    3 m from it, and the pavement of the street follows both. What the closure is on is plain 20 m
    further along its own line."""
    street = _way({"highway": "secondary"}, ((-500, 3), (-270, 3), (-200, 103)), 3)
    beside: tuple[XY, ...] = ((-500, 10), (-262, 10), (-262, 200))
    assert not _along_by_the_map(
        tmp_path, [RAMP, street, _way({"highway": "footway"}, beside)], beside, 2
    )
    # The other way round: a street that is shut to where a ramp leaves it, and the ramp is not.
    street = _way({"highway": "secondary"}, ((-300, 3), (300, 3)), 3)
    ramp = (1, {"highway": "motorway_link"}, ((-300, 0), (-270, 0), (-200, -100)))
    ways = [ramp, street, _way({"highway": "footway"}, beside)]
    assert _along_by_the_map(tmp_path, ways, beside, 2)


def test_between_a_closed_ramp_and_a_closed_street_it_may_be_either(tmp_path: Path) -> None:
    """One closure over the end of a ramp and the street it runs into. Where the two lie side by
    side nothing says which it is on. Its own line says a ramp one way and a street the other."""
    ramp = (1, {"highway": "motorway_link"}, ((-300, 0), (40, 0)))
    street = _way({"highway": "secondary"}, ((-40, 3), (300, 3)), 3)
    beside: tuple[XY, ...] = ((-25, 200), (-25, 14), (25, 14), (25, 200))
    ways = [ramp, street, _way({"highway": "footway"}, beside)]
    assert _along_by_the_map(tmp_path, ways, beside, 2)
