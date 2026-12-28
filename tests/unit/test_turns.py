"""How often a line turns, and what that is worth between two of them (scope 8.4, ADR 0136)."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from longrun.core.geo.gpx import normalize
from longrun.core.geo.segments import segment_route
from longrun.core.models.geometry import Route
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, SegmentMeasurement, Tier
from longrun.core.plan.arbitrate import (
    TURNS_APART,
    Candidate,
    Distance,
    best_of,
    compare,
    gains,
    in_numbers,
    score_candidate,
)
from longrun.core.plan.turns import Turns, turns_of

M = 1 / 111_195.0


def _line(corners: Sequence[tuple[float, float]], ways: Sequence[int | None]) -> Route:
    """A line by metres north and east of the equator, with the way each leg is on."""
    points = normalize([(north * M, east * M, None) for north, east in corners])
    ids = [*ways, ways[-1]]
    return Route(
        id="r",
        points=[p.model_copy(update={"way_id": w}) for p, w in zip(points, ids, strict=True)],
    )


def _stairs(turns: int, *, step_m: float = 100.0, drawn: bool = True) -> Route:
    """A line that goes north and east by turns, each leg on a street of its own."""
    corners = [(0.0, 0.0)]
    for leg in range(turns + 1):
        north, east = corners[-1]
        corners.append((north + step_m, east) if leg % 2 else (north, east + step_m))
    return _line(corners, [leg + 1 if drawn else None for leg in range(turns + 1)])


def test_a_turn_is_a_bend_onto_another_way() -> None:
    assert turns_of(_stairs(6)) == Turns(6, 0.0)
    bend = [(0.0, 0.0), (0.0, 100.0), (100.0, 100.0)]
    assert turns_of(_line(bend, [1, 1])).places == 0, "the road bends, and there is one way to go"
    assert turns_of(_line([(0, 0), (0, 100), (0, 200)], [1, 2])).places == 0, "straight on"


def test_a_jog_across_a_street_is_one_place_to_look() -> None:
    jog = [(0.0, 0.0), (0.0, 100.0), (12.0, 100.0), (12.0, 200.0)]
    assert turns_of(_line(jog, [1, 2, 3])).places == 1


def test_ground_no_router_drew_is_not_read() -> None:
    turns = turns_of(_stairs(6, drawn=False))
    assert turns.places == 0 and turns.unread_m == pytest.approx(700, rel=0.01)


def _scored(route: Route, *flags: Flag, against: Candidate | None = None) -> Candidate:
    segments = segment_route(route)
    results = [
        ScorerResult(
            name=name,
            flags=[flag for flag in flags if flag.scorer == name],
            measurements=[SegmentMeasurement(segment_id=segments[0].id, values={"seen": 1})],
        )
        for name in ("segment_hostility", "heat_stress", "stop_density", "scenery", "crossings")
    ]
    label = "way" if against else "original"
    return score_candidate(label, results, segments, 5000.0, route, against)


def _flag(scorer: str, tier: Tier, severity: float) -> Flag:
    return Flag(
        scorer=scorer,
        segment_id="s00000",
        kind=FlagKind.SOFT,
        tier=tier,
        severity=severity,
        reason_code="x",
    )


def test_a_way_with_many_more_turns_is_the_worse_for_it() -> None:
    line = _scored(_stairs(2))
    way = _scored(_stairs(12), against=line)
    assert not gains(way, line) and way.tier_key() > line.tier_key()
    assert compare(line, way, "s00000").winner == "original"
    assert "about +10 turns" in in_numbers(line, way)
    assert gains(_scored(_stairs(2), against=way), way), "and the other way about"


def test_a_shorter_way_is_not_taken_for_its_length_through_many_more_turns() -> None:
    line = _scored(_stairs(2))
    way = _scored(_stairs(12), against=line).model_copy(update={"length_m": 4000.0})
    assert not gains(way, line, Distance())
    few = _scored(_stairs(3), against=line).model_copy(update={"length_m": 4000.0})
    assert gains(few, line, Distance())


def test_a_turn_or_two_tell_nothing_apart() -> None:
    line = _scored(_stairs(2))
    way = _scored(_stairs(2 + TURNS_APART - 1), against=line)
    assert way.tier_key() == line.tier_key()
    assert in_numbers(line, way).endswith("the same flags, at other places on the line")


@pytest.mark.parametrize(
    ("scorer", "tier"),
    [("segment_hostility", Tier.SAFETY), ("heat_stress", Tier.PHYSIOLOGICAL)],
)
def test_no_number_of_turns_outweighs_safety_or_heat(scorer: str, tier: Tier) -> None:
    line = _scored(_stairs(2), _flag(scorer, tier, 0.1))
    assert gains(_scored(_stairs(60), against=line), line)


def test_turns_are_summed_with_the_rest_of_comfort() -> None:
    line = _scored(_stairs(2), _flag("stop_density", Tier.COMFORT, 0.15))
    assert gains(_scored(_stairs(4), against=line), line), "two turns are less than the stops"
    assert not gains(_scored(_stairs(14), against=line), line)


def test_no_number_of_turns_saved_is_worth_a_crossing() -> None:
    """A straight way was taken over one of many corners though it crossed a busy road."""
    line = _scored(_stairs(40), _flag("scenery", Tier.COMFORT, 0.1))
    way = _scored(_stairs(2), _flag("crossings", Tier.COMFORT, 0.5), against=line)
    assert not gains(way, line)


def test_turns_nobody_can_count_on_one_line_count_on_neither() -> None:
    line = _scored(_stairs(2, drawn=False))
    way = _scored(_stairs(30), against=line)
    assert way.tier_key() == line.tier_key() and "turns" not in in_numbers(line, way)


def test_of_two_ways_that_gain_the_one_with_fewer_turns_is_taken() -> None:
    line = _scored(_stairs(9), _flag("segment_hostility", Tier.SAFETY, 0.5))
    ways = [
        _scored(_stairs(turns), against=line).model_copy(update={"label": label, "drawn": label})
        for label, turns in (("a", 14), ("b", 3))
    ]
    assert best_of(ways, Distance()).label == "b"
    assert best_of(ways[::-1], Distance()).label == "b"


def test_two_ways_a_turn_apart_are_a_close_call_whatever_the_line_makes() -> None:
    """One is three turns from the line and one two: a step in the weight there made them far
    apart, and the sheet no longer said that the choice was close."""
    line = _scored(_stairs(2))
    three = _scored(_stairs(2 + TURNS_APART), against=line)
    two = _scored(_stairs(2 + TURNS_APART - 1), against=line).model_copy(update={"label": "two"})
    assert compare(three, two, "s00000", settled=True).close
