"""An avoided street is closed to running along it and open to crossing it (scope 6.4).

Every scene is in metres round a street that runs east. What is asked is the router's own
question: an edge, which is a way between two junctions, is dropped when a closed area
touches it anywhere.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString

from longrun.core.routing.street_block import CORNER_COST, RUN_M, Block, block

PAD_M = 20.0


def _line(*points: tuple[float, float]) -> LineString:
    return LineString(points)


def _street(*junctions: float, y: float = 0.0, end: float = 600.0) -> LineString:
    return _line((0, y), *((x, y) for x in junctions), (end, y))


def _state(found: Block, *points: tuple[float, float]) -> str:
    edge = _line(*points)
    if shapely.intersects(found.closed, edge):
        return "closed"
    if dear := [cost for cost, area in found.partly.items() if shapely.intersects(area, edge)]:
        return f"{max(dear):.1f} times"
    return "corner" if shapely.intersects(found.corners, edge) else "open"


def _found(street: list[Any], ways: list[Any]) -> Block:
    return block(street, ways, pad_m=PAD_M)


def test_a_side_street_crosses_and_the_street_itself_stays_closed() -> None:
    found = _found([_street(300)], [_line((300, -200), (300, 0), (300, 200))])

    assert _state(found, (300, -200), (300, 0)) == "open"
    assert _state(found, (300, 0), (300, 200)) == "open"
    assert _state(found, (0, 0), (300, 0)) == "closed"
    assert _state(found, (300, 0), (600, 0)) == "closed"


def test_a_sidewalk_is_closed_and_the_corner_that_reaches_a_crosswalk_costs() -> None:
    """The side street's sidewalk is at 285 and the crosswalk at 300: fifteen metres of the
    avoided street's sidewalk are the only way from one to the other."""
    sidewalk = _line((0, 12), (285, 12), (300, 12), (600, 12))
    crosswalk = _line((300, 12), (300, 0), (300, -12))
    found = _found(
        [_street(300)],
        [sidewalk, crosswalk, _line((285, 200), (285, 12)), _line((300, -12), (300, -200))],
    )

    assert _state(found, (0, 12), (285, 12)) == "closed"
    assert _state(found, (285, 12), (300, 12)) == "corner"
    assert _state(found, (300, 12), (600, 12)) == "closed"
    assert _state(found, (300, 12), (300, 0)) == "open"
    assert _state(found, (300, 0), (300, -12)) == "open"
    assert CORNER_COST > 1


def test_a_sidewalk_cut_up_by_driveways_is_no_way_down_the_street() -> None:
    """Every piece is shorter than a run, and none of them is beside a crossing."""
    xs = [float(x) for x in range(0, 600, 20)]
    sidewalk = _line(*((x, 10) for x in xs))
    driveways = [_line((x, 0), (x, 10), (x, 60)) for x in xs[1:-1]]
    found = _found([_street(*xs[1:])], [sidewalk, *driveways])

    assert {_state(found, (a, 10), (b, 10)) for a, b in zip(xs, xs[1:], strict=False)} == {"closed"}
    assert _state(found, (100, 0), (100, 10)) == "open"


def test_junctions_every_twenty_metres_can_be_crossed_and_cost_to_follow() -> None:
    xs = [float(x) for x in range(20, 600, 20)]
    found = _found([_street(*xs)], [_line((x, -100), (x, 0), (x, 100)) for x in xs])

    assert {_state(found, (x, -100), (x, 0)) for x in xs} == {"open"}
    assert {_state(found, (a, 0), (b, 0)) for a, b in zip(xs, xs[1:], strict=False)} == {"corner"}


def test_a_bridge_over_it_and_a_path_under_it_are_open() -> None:
    """Neither shares a node with the street, so the street is one piece from end to end."""
    over = _line((200, -200), (200, 200))
    under = _line((400, -200), (410, 200))
    found = _found([_street()], [over, under])

    assert _state(found, *over.coords) == "open"
    assert _state(found, *under.coords) == "open"
    assert _state(found, (0, 0), (600, 0)) == "closed"


def test_both_carriageways_and_the_path_between_them_are_closed_and_crossed() -> None:
    median = _line((0, 8), (300, 8), (600, 8))
    side = _line((300, -200), (300, 0), (300, 8), (300, 16), (300, 200))
    found = _found([_street(300), _street(300, y=16)], [median, side])

    for y in (0, 8, 16):
        assert _state(found, (0, y), (300, y)) == "closed"
    for a, b in ((-200, 0), (0, 8), (8, 16), (16, 200)):
        assert _state(found, (300, a), (300, b)) == "open"


def test_a_street_a_block_over_and_one_that_only_starts_here_are_open() -> None:
    found = _found(
        [_street(300)],
        [_line((0, 90), (600, 90)), _line((300, 0), (300, 40), (600, 40))],
    )

    assert _state(found, (0, 90), (600, 90)) == "open"
    assert _state(found, (300, 0), (300, 40), (600, 40)) == "open"


def test_the_street_that_goes_on_under_another_name_is_open() -> None:
    assert _state(_found([_street()], [_line((600, 0), (1200, 0))]), (600, 0), (1200, 0)) == "open"


def test_a_trail_that_comes_near_for_a_few_metres_is_open() -> None:
    trail = _line((200, 300), (200, 15), (215, 15), (215, 300))

    assert _state(_found([_street()], [trail]), *trail.coords) == "open"


def test_a_path_that_follows_the_street_for_part_of_its_length_costs_for_that_part() -> None:
    """An edge has one price from end to end. 41 m beside Broadway shut 3.3 km of trail: the
    metres beside the street cost twenty times their length and the rest what they are."""
    path = _line((100, 300), (100, 15), (100 + 2 * RUN_M, 15), (100 + 2 * RUN_M, 300))
    found = _found([_street()], [path])

    # 60 m of 630, to the nearest halving: one part in eight.
    assert _state(found, *path.coords) == "3.4 times"
    mostly = _line((100, 40), (100, 15), (100 + 3 * RUN_M, 15), (100 + 3 * RUN_M, 40))
    assert _state(_found([_street()], [mostly]), *mostly.coords) == "closed"


def test_a_long_way_with_a_few_metres_by_a_crossing_is_not_twenty_times_dear() -> None:
    """589 m of service road, never nearer than 17 m to Camelback Road, cost 11.8 km for the 8 m
    of it that ran with the street, and a 589 m trip went 1,532 m round."""
    road = _line((320, 500), (320, 17), (328, 17), (328, 120))
    found = _found([_street(300)], [_line((300, -200), (300, 0), (300, 200)), road])

    assert _state(found, *road.coords) == "1.3 times"
    assert _state(found, (300, -200), (300, 0)) == "open"


@pytest.mark.parametrize("ways", [[], [_line((300, 0), (300, 0.0))]])
def test_a_street_with_nothing_beside_it_is_closed(ways: list[Any]) -> None:
    found = _found([_street()], ways)

    assert _state(found, (0, 0), (600, 0)) == "closed"
    assert found.corners.is_empty


def test_the_last_bits_of_a_coordinate_do_not_move_what_is_closed() -> None:
    """A path follows a stretch of the street four metres off, so no place on it has more room
    than another. Which had was the machine's rounding, and the router was asked for another area
    on Windows than on Linux."""
    street = _line((0, 0), (97, 0), (201, 0), (303, 0))
    path = _line((88, 4), (212, 4), (212, 400))
    sides = [_line((x, -50), (x, 0)) for x in (97, 201)]

    def somewhere(line: LineString, seed: int) -> Any:
        """On the ground, in UTM metres and at a slant, each number an ulp or two off."""
        x, y = shapely.get_coordinates(line).T
        at = np.stack([360_000 + 0.8 * x - 0.6 * y, 4_320_000 + 0.6 * x + 0.8 * y], axis=1)
        off = np.random.default_rng(seed).integers(-2, 3, at.shape) if seed else 0
        return shapely.linestrings(at + np.spacing(at) * off)

    def closed(seed: int) -> Any:
        found = _found([somewhere(street, seed)], [somewhere(w, seed) for w in (path, *sides)])
        return shapely.get_coordinates(shapely.centroid(shapely.get_parts(found.closed)))

    assert len(closed(0)) == 3
    for seed in range(1, 9):
        np.testing.assert_allclose(closed(seed), closed(0), rtol=0, atol=0.001)
