"""Which roads a route has crossed, by where it is and not by what way it is matched to.

`crossings` used to leave out every crossing of a road any part of the route was matched to, so
a route that ran a block of a primary, or had one point snapped to it, was never told it crossed
that primary (check 8). Each road here is a primary posted at 80 with no signal on it, so each
crossing found is a hard flag, and one missed is a hazard nobody is told of.
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Point

from longrun.core.geo.gpx import normalize
from longrun.core.geo.segments import segment_route
from longrun.core.models.geometry import Route
from longrun.core.models.measurement import FlagKind, ScorerResult
from longrun.core.preferences.standing import NOTHING_STANDING
from longrun.core.scorers._common import RouteFrame
from longrun.core.scorers.crossings import crossings

LAT, LON = 39.0, -94.5
KY = 111_195.0
KX = KY * math.cos(math.radians(LAT))

Place = tuple[float, float]
PRIMARY = {"highway": "primary", "maxspeed": "80"}
STREET = {"highway": "residential"}
A, B, C, SIDE = 1, 2, 3, 9


def _at(x: float, y: float) -> Place:
    """Metres east and north of a place in Kansas City, as longitude and latitude."""
    return LON + x / KX, LAT + y / KY


def _run(
    *legs: tuple[int | None, list[Place]],
    ways: list[tuple[int | None, dict[str, Any], list[Place]]],
    signals: list[Place] | None = None,
    every_m: float = 10.0,
) -> ScorerResult:
    """The scorer's word on a route of `legs`, each some places and the way it is matched to."""
    at: list[Place] = []
    on: list[int | None] = []
    for way, places in legs:
        for a, b in zip(places, places[1:], strict=False):
            steps = max(1, round(math.dist(a, b) / every_m))
            for step in range(steps):
                part = step / steps
                at.append((a[0] + (b[0] - a[0]) * part, a[1] + (b[1] - a[1]) * part))
                on.append(way)
    at.append(legs[-1][1][-1])
    on.append(legs[-1][0])
    points = normalize([(lat, lon, None) for lon, lat in (_at(x, y) for x, y in at)])
    assert len(points) == len(on)
    route = Route(id="r", points=points)
    frame = gpd.GeoDataFrame(
        [{"way_id": way_id, **tags} for way_id, tags, _ in ways],
        geometry=[LineString([_at(x, y) for x, y in line]) for *_, line in ways],
        crs="EPSG:4326",
    )
    if all(way_id is None for way_id, *_ in ways):
        frame = frame.drop(columns="way_id")
    nodes = gpd.GeoDataFrame(
        {"kind": ["traffic_signals"] * len(signals or [])},
        geometry=[Point(*_at(x, y)) for x, y in signals or []],
        crs="EPSG:4326",
    )
    layers = SimpleNamespace(
        ways_in_corridor=lambda corridor: frame,
        points_in_corridor=lambda corridor, kinds, layer: nodes,
        vintage=lambda layer: "2026-01-01",
    )
    segments = segment_route(route, way_ids=on)
    ctx = SimpleNamespace(layers=layers, standing=NOTHING_STANDING)
    return crossings(route, segments, ctx)  # type: ignore[arg-type]


def _km(result: ScorerResult) -> list[float]:
    """Where the hard flags are, in metres along to the nearest ten."""
    assert all(flag.kind is FlagKind.HARD for flag in result.flags)
    return [round(sum(flag.ground_m[0]) / 2, -1) for flag in result.flags]


def _count(result: ScorerResult) -> int:
    values = result.measurements[-1].values
    assert values["crossings"] == sum(m.values["crossings"] for m in result.measurements[:-1])
    return int(values["crossings"])


#: An east-west primary a kilometre long.
ROAD = (A, PRIMARY, [(0.0, 0.0), (1000.0, 0.0)])


def test_a_road_run_along_and_then_crossed_is_crossed() -> None:
    result = _run(
        (A, [(0, 0), (400, 0)]),
        (SIDE, [(400, 0), (400, 200), (700, 200), (700, -200)]),
        ways=[ROAD, (SIDE, STREET, [(400, 0), (400, 200), (700, 200), (700, -200)])],
    )

    assert _km(result) == [1100]


def test_one_point_snapped_to_the_road_it_crosses_does_not_hide_the_crossing() -> None:
    """The repair path: the nearest way to a point in the middle of a junction is either road."""
    street = (SIDE, STREET, [(500, -300), (500, 300)])

    result = _run(
        (SIDE, [(500, -300), (500, 0)]),
        (A, [(500, 0), (500, 10)]),
        (SIDE, [(500, 10), (500, 300)]),
        ways=[ROAD, street],
    )

    assert _km(result) == [300]


@pytest.mark.parametrize(("off", "expected"), [(-300.0, [500]), (300.0, [])])
def test_turning_off_a_road_crosses_it_when_it_is_to_the_other_side(
    off: float, expected: list[float]
) -> None:
    """On from the north and off at the next street: to the south is over it, to the north not."""
    result = _run(
        (SIDE, [(300, 300), (300, 0)]),
        (A, [(300, 0), (500, 0)]),
        (C, [(500, 0), (500, off)]),
        ways=[
            ROAD,
            (SIDE, STREET, [(300, 0), (300, 300)]),
            (C, STREET, [(500, 0), (500, off)]),
        ],
    )

    assert _km(result) == expected


def test_a_road_that_changes_way_mid_block_is_one_road() -> None:
    """On to it at one way and off it at another. Neither way alone is crossed."""
    result = _run(
        (SIDE, [(300, 300), (300, 0)]),
        (A, [(300, 0), (400, 0)]),
        (B, [(400, 0), (500, 0)]),
        (C, [(500, 0), (500, -300)]),
        ways=[
            (A, PRIMARY, [(0, 0), (400, 0)]),
            (B, PRIMARY, [(1000, 0), (400, 0)]),  # drawn the other way
            (SIDE, STREET, [(300, 0), (300, 300)]),
            (C, STREET, [(500, 0), (500, -300)]),
        ],
    )

    assert _km(result) == [500]


def test_a_road_split_where_it_is_crossed_is_crossed_once() -> None:
    result = _run(
        (SIDE, [(400, -300), (400, 300)]),
        ways=[
            (A, PRIMARY, [(0, 0), (400, 0)]),
            (B, PRIMARY, [(400, 0), (1000, 0)]),
            (SIDE, STREET, [(400, -300), (400, 300)]),
        ],
    )

    assert _km(result) == [300]
    assert _count(result) == 1


@pytest.mark.parametrize("snapped", [SIDE, A])
def test_both_carriageways_of_a_road_are_crossed(snapped: int) -> None:
    """Joined where the median ends, and still not one road that is left on the side it was
    come to: with the points between snapped to them as much as without."""
    result = _run(
        (SIDE, [(500, -300), (500, 0)]),
        (snapped, [(500, 0), (500, 10)]),
        (SIDE, [(500, 10), (500, 300)]),
        ways=[
            (A, PRIMARY, [(0, 0), (1000, 0)]),
            (B, PRIMARY, [(1000, 0), (1000, 10), (0, 10)]),
            (SIDE, STREET, [(500, -300), (500, 300)]),
        ],
    )

    assert _km(result) == [300, 310]


def test_running_along_one_carriageway_still_crosses_the_other() -> None:
    result = _run(
        (A, [(0, 0), (400, 0)]),
        (SIDE, [(400, 0), (400, 300)]),
        ways=[
            ROAD,
            (B, PRIMARY, [(1000, 16), (0, 16)]),
            (SIDE, STREET, [(400, -300), (400, 300)]),
        ],
    )

    assert _km(result) == [420]


SPLIT = [
    (A, PRIMARY, [(0, 0), (500, 0)]),
    (B, PRIMARY, [(500, 0), (520, 8), (1000, 8)]),
]


@pytest.mark.parametrize("fast", [B, C])
def test_a_road_crossed_where_its_median_begins_is_crossed_once(fast: int) -> None:
    """One of three pieces is left with its end there, and it is no second road to cross. It is
    still a piece of this one, and the crossing is as bad as the worst of them."""
    pieces = [*SPLIT, (C, PRIMARY, [(1000, -8), (520, -8), (500, 0)])]
    slow = {"highway": "primary", "maxspeed": "20"}
    line = [(500, 200), (500, -200)]
    result = _run(
        (SIDE, line),
        ways=[
            *((way, tags if way == fast else slow, at) for way, tags, at in pieces),
            (SIDE, STREET, line),
        ],
    )

    assert _count(result) == 1
    assert _km(result) == [200]


def test_two_roads_crossed_at_the_corner_where_they_cross_are_two() -> None:
    line = [(300, 200), (700, -200)]
    result = _run(
        (SIDE, line),
        ways=[ROAD, (B, PRIMARY, [(500, -500), (500, 500)]), (SIDE, STREET, line)],
    )

    assert _count(result) == 2


def test_a_layer_and_a_route_with_no_way_ids() -> None:
    """Along the road and over its centre line as a drawn line is, off it, and then across."""
    along: list[Place] = [(x, -4.0 if x % 80 else 4.0) for x in range(0, 401, 40)]

    result = _run(
        (None, [*along, (400, 200), (700, 200), (700, -200)]),
        ways=[(None, *ROAD[1:]), (None, STREET, [(400, 0), (400, 200), (700, 200), (700, -200)])],
    )

    assert len(result.flags) == 1
    assert 1090 <= _km(result)[0] <= 1120


def test_a_route_that_begins_on_a_road_has_not_crossed_it_by_leaving() -> None:
    result = _run(
        (A, [(0, 0), (400, 0)]),
        (SIDE, [(400, 0), (400, 300)]),
        ways=[ROAD, (SIDE, STREET, [(400, 0), (400, 300)])],
    )

    assert result.flags == []


def test_the_mouth_of_a_road_is_crossed_and_its_far_end_is_not() -> None:
    """By the end of one that stops at the route; off the end of one that carries on as a lane."""
    by = _run(
        (SIDE, [(0, -300), (0, 300)]),
        ways=[ROAD, (SIDE, STREET, [(0, -300), (0, 300)])],
    )
    off = _run(
        (A, [(500, 0), (1000, 0)]),
        (SIDE, [(1000, 0), (1300, 0)]),
        ways=[ROAD, (SIDE, STREET, [(1000, 0), (1300, 0)])],
    )
    whole = _run(
        (SIDE, [(0, 0), (300, 0)]),
        (A, [(300, 0), (310, 0)]),
        (C, [(310, 0), (600, 0)]),
        ways=[
            (SIDE, STREET, [(0, 0), (300, 0)]),
            (A, PRIMARY, [(300, 0), (310, 0)]),
            (C, STREET, [(310, 0), (600, 0)]),
        ],
    )

    assert _km(by) == [300]
    assert _count(off) == _count(whole) == 0


@pytest.mark.parametrize(("signal", "flagged"), [((400.0, 0.0), 0), ((700.0, 0.0), 1)])
def test_a_road_run_along_can_be_crossed_at_a_signal_on_the_way(
    signal: Place, flagged: int
) -> None:
    """And counts as signalized by the line that names the signal, or not at all."""
    result = _run(
        (SIDE, [(300, 300), (300, 0)]),
        (A, [(300, 0), (500, 0)]),
        (C, [(500, 0), (500, -300)]),
        ways=[
            ROAD,
            (SIDE, STREET, [(300, 0), (300, 300)]),
            (C, STREET, [(500, 0), (500, -300)]),
        ],
        signals=[signal],
    )

    assert _count(result) == 1
    assert len(result.flags) == flagged
    assert [(w.kind, w.label) for w in result.waypoints] == (
        [] if flagged else [("crossing", "cross the primary road at the signal")]
    )
    for waypoint in result.waypoints:
        # Three hundred metres down the side street, and a hundred along the primary.
        assert waypoint.cum_dist_m == pytest.approx(400, abs=2)
        assert (waypoint.position.lon, waypoint.position.lat) == pytest.approx(_at(*signal))


@pytest.mark.parametrize(
    ("tags", "said"),
    [
        ({"highway": "motorway_link"}, "the slip road"),
        ({"highway": "secondary_link"}, "the slip road"),
        ({"highway": "motorway"}, "the motorway"),
        ({"highway": "trunk"}, "the trunk road"),
        ({"highway": "primary_link", "ref": "US 71"}, "US 71"),
    ],
)
def test_a_road_with_no_name_is_called_what_a_runner_would_call_it(
    tags: dict[str, Any], said: str
) -> None:
    """The turn list said "cross the motorway_link road at the signal"."""
    result = _run(
        (SIDE, [(300, 300), (300, 0)]),
        (A, [(300, 0), (500, 0)]),
        (C, [(500, 0), (500, -300)]),
        ways=[
            (A, {"maxspeed": "80", **tags}, ROAD[2]),
            (SIDE, STREET, [(300, 0), (300, 300)]),
            (C, STREET, [(500, 0), (500, -300)]),
        ],
        signals=[(400.0, 0.0)],
    )
    assert [w.label for w in result.waypoints] == [f"cross {said} at the signal"]


@pytest.mark.parametrize(
    "signal",
    [
        (400.0, 28.0),  # on a street beside the primary
        (300.0, 29.0),  # up the side street the route came in by
    ],
)
def test_a_signal_on_another_road_is_not_this_roads(signal: Place) -> None:
    """Troost Avenue's signal was named as Gillham Road's, a block away, and the flag cleared."""
    result = _run(
        (SIDE, [(300, 300), (300, 0)]),
        (A, [(300, 0), (500, 0)]),
        (C, [(500, 0), (500, -300)]),
        ways=[
            ROAD,
            (SIDE, STREET, [(300, 0), (300, 300)]),
            (C, STREET, [(500, 0), (500, -300)]),
            (B, {"highway": "secondary", "name": "Next Street"}, [(320, 28), (480, 28)]),
        ],
        signals=[signal],
    )

    assert not result.waypoints
    assert "unsignalized_primary_crossing" in {flag.reason_code for flag in result.flags}


def test_a_road_that_changes_name_is_called_what_it_is_at_the_signal() -> None:
    ways = [
        (A, {**PRIMARY, "name": "Main Street"}, [(0, 0), (450, 0)]),
        (B, {**PRIMARY, "name": "Broadway"}, [(450, 0), (1000, 0)]),
        (SIDE, STREET, [(300, 0), (300, 300)]),
        (C, STREET, [(600, 0), (600, -300)]),
    ]
    legs: list[tuple[int | None, list[Place]]] = [
        (SIDE, [(300, 300), (300, 0)]),
        (A, [(300, 0), (450, 0)]),
        (B, [(450, 0), (600, 0)]),
        (C, [(600, 0), (600, -300)]),
    ]

    result = _run(*legs, ways=ways, signals=[(400.0, 0.0)])

    assert not result.flags
    assert [w.label for w in result.waypoints] == ["cross Main Street at the signal"]
    result = _run(*legs, ways=ways, signals=[(500.0, 0.0)])
    assert [w.label for w in result.waypoints] == ["cross Broadway at the signal"]


def test_a_road_followed_twice_is_crossed_at_a_signal_each_time_or_it_is_not() -> None:
    """On from the north and off to the south, home the same way, and one signal between."""
    there: list[tuple[int | None, list[Place]]] = [
        (SIDE, [(300, 300), (300, 0)]),
        (A, [(300, 0), (500, 0)]),
        (C, [(500, 0), (500, -300)]),
    ]
    back = [(way, places[::-1]) for way, places in reversed(there)]
    ways = [
        (A, {**PRIMARY, "name": "Main Street"}, ROAD[2]),
        (SIDE, STREET, [(300, 0), (300, 300)]),
        (C, STREET, [(500, 0), (500, -300)]),
    ]

    result = _run(*there, *back, ways=ways, signals=[(400.0, 0.0)])

    assert not result.flags
    assert {w.label for w in result.waypoints} == {"cross Main Street at the signal"}
    assert [round(w.cum_dist_m, -1) for w in result.waypoints] == [400, 1200]


def test_a_signal_at_a_crossing_in_one_place_needs_no_telling() -> None:
    street = [(500, -300), (500, 300)]

    result = _run((SIDE, street), ways=[ROAD, (SIDE, STREET, street)], signals=[(500.0, 5.0)])  # type: ignore[list-item]

    assert _count(result) == 1 and not result.flags and not result.waypoints


@pytest.mark.parametrize(
    ("names", "count"),
    [(("Main Street", "Main Street"), 1), (("Main Street", None), 2), ((None, None), 2)],
)
def test_a_divided_road_is_one_crossing_by_the_name_its_two_sides_share(
    names: tuple[str | None, str | None], count: int
) -> None:
    """Two roads with no name may be two roads."""
    street: list[Place] = [(500, -300), (500, 300)]
    north, south = ({**PRIMARY, "name": name} for name in names)

    result = _run(
        (SIDE, street),
        ways=[
            (A, north, [(0, 8), (1000, 8)]),
            (B, south, [(1000, -8), (0, -8)]),
            (SIDE, STREET, street),
        ],
    )

    assert _count(result) == count
    assert len(result.flags) == count


@pytest.mark.parametrize("signals", [[], [(500.0, 5.0)]])
def test_out_and_back_is_one_crossing_with_both_its_passes(signals: list[Place]) -> None:
    """And the signal at it is there on the way back."""
    result = _run(
        (SIDE, [(500, -300), (500, 300), (500, -300)]),
        ways=[ROAD, (SIDE, STREET, [(500, -300), (500, 300)])],
        signals=signals,
    )

    assert _count(result) == 1
    assert [len(flag.ground_m) for flag in result.flags] == ([] if signals else [2])


def test_a_point_on_a_bridge_snapped_to_the_road_under_it_is_still_on_the_bridge() -> None:
    bridge = {**STREET, "bridge": "yes"}

    def over(tags: dict[str, Any]) -> ScorerResult:
        return _run(
            (SIDE, [(500, -300), (500, 0)]),
            (A, [(500, 0), (500, 10)]),
            (SIDE, [(500, 10), (500, 300)]),
            ways=[ROAD, (SIDE, tags, [(500, -300), (500, 300)])],
        )

    assert over(bridge).flags == []
    assert over(bridge).measurements[-1].values["grade_separated"] == 1
    assert _km(over(STREET)) == [300]


def test_a_road_followed_over_a_bridge_is_on_it_with_the_route() -> None:
    result = _run(
        (SIDE, [(300, 300), (300, 0)]),
        (A, [(300, 0), (500, 0)]),
        (C, [(500, 0), (500, -300)]),
        ways=[
            (A, {**PRIMARY, "bridge": "yes"}, [(0, 0), (1000, 0)]),
            (SIDE, STREET, [(300, 0), (300, 300)]),
            (C, STREET, [(500, 0), (500, -300)]),
        ],
    )

    assert _km(result) == [500]


def test_a_route_goes_by_a_place_as_often_as_it_comes_within_reach() -> None:
    """At every distance up to the reach, which a circle drawn with corners falls short of."""
    out = [_at(0, y) for y in range(0, 1001, 100)]
    route = Route(id="r", points=normalize([(lat, lon, None) for lon, lat in [*out, *out[-2::-1]]]))
    frame = RouteFrame(route)

    for step in range(400):
        x, y = 29.8 + step / 1000, 437.0 + step / 7
        reached = frame.locate(*_at(x, y))[1] <= 30.0
        assert len(frame.going_by(*_at(x, y), 30.0)) == (2 if reached else 0)

    there, back = frame.going_by(*_at(10, 250), 30.0)
    assert there == pytest.approx(250, abs=1)
    assert back == pytest.approx(route.length_m - 250, abs=1)


# --- from the kerb ---------------------------------------------------------------------------


def test_a_road_crossed_at_once_from_the_start_or_just_before_the_finish_is_crossed() -> None:
    """Every point is matched to the road, as the nearest there is, and none is far off it."""
    away = [(500, 10), (500, -10), (550, -10), (550, -200)]
    ways = [ROAD, (SIDE, STREET, [(550, 0), (550, -200)])]

    assert _km(_run((A, away[:3]), (SIDE, away[2:]), ways=ways)) == [10]
    home = _run((SIDE, away[:1:-1]), (A, away[2::-1]), ways=ways)
    assert _km(home) == [250]


@pytest.mark.parametrize("off_m", [9.0, 11.0, 15.0])
def test_there_and_back_over_a_road_mid_block_is_two_crossings(off_m: float) -> None:
    line: list[Place] = [(200, off_m), (400, off_m), (400, -off_m), (600, -off_m)]
    line += [(600, off_m), (800, off_m)]

    result = _run((A, line), ways=[ROAD])

    assert _count(result) == 2
    assert _km(result) == pytest.approx([200 + off_m, 400 + off_m * 3], abs=6)


@pytest.mark.parametrize("drift_m", [4.0, 5.5])
def test_a_line_that_drifts_about_the_middle_of_a_road_does_not_cross_it(drift_m: float) -> None:
    line: list[Place] = [(x, drift_m if x // 50 % 2 else -drift_m) for x in range(100, 900, 50)]

    assert _count(_run((A, line), ways=[ROAD])) == 0


def test_a_line_out_at_the_kerb_for_a_step_has_not_taken_that_side() -> None:
    """One reading eight metres out, on the way along the middle, and off to the other side."""
    line: list[Place] = [(100, 0), (300, 0), (310, 8), (320, 0), (500, 0)]
    off: list[Place] = [(500, 0), (500, -200)]

    result = _run((A, line), (SIDE, off), ways=[ROAD, (SIDE, STREET, off)])

    assert _count(result) == 0


def test_the_state_s_speed_is_read_from_beside_the_tags_as_postgis_gives_it() -> None:
    """A live row has OSM's tags in one column and what a build merged onto the way in others."""
    road = {"tags": {"highway": "primary"}, "hpms_speed_limit_kph": 56.3}
    street = (SIDE, {"tags": STREET}, [(500, -300), (500, 300)])
    result = _run(
        (SIDE, [(500, -300), (500, 300)]), ways=[(A, road, [(0.0, 0.0), (1000.0, 0.0)]), street]
    )

    [flag] = result.flags
    assert flag.kind is FlagKind.SOFT
    assert flag.detail.endswith(", 35 mph (56 km/h) by the state's record (HPMS), no sign in OSM")
