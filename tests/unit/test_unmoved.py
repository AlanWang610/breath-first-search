"""Which of an old line's ground a new line still runs over (`geo.unmoved`, ADR 0092)."""

from __future__ import annotations

import time

import pytest

from longrun.core.geo import unmoved
from longrun.core.geo.gpx import normalize
from longrun.core.geo.unmoved import Piece, joined, unmoved_pieces, within
from longrun.core.models.geometry import Route

LAT, LON = 37.77, -122.42
#: Ten metres east, and ten north, at this latitude.
EAST, NORTH = 0.00011371, 0.00008993

Places = list[tuple[float, float]]


def _line(places: Places) -> Route:
    """A route through places given as (metres east, metres north) of one corner."""
    raw = [(LAT + y / 10 * NORTH, LON + x / 10 * EAST, None) for x, y in places]
    return Route(id="r", points=normalize(raw))


def _street(start: float, end: float, y: float = 0.0, step: float = 50.0) -> Places:
    count = round(abs(end - start) / step)
    return [(start + (end - start) * i / count, y) for i in range(count + 1)]


def _kept(pieces: tuple[Piece, ...]) -> list[tuple[float, float]]:
    return [
        (pytest.approx(a, abs=6.0), pytest.approx(b, abs=6.0))  # type: ignore[misc]
        for a, b in joined([(p.old_start_m, p.old_end_m) for p in pieces])
    ]


STREET = _line(_street(0, 2000))


def test_the_same_line_is_all_of_it_where_it_was() -> None:
    (piece,) = unmoved_pieces(STREET, STREET)
    assert (piece.old_start_m, piece.new_start_m) == (0.0, 0.0)
    assert piece.old_end_m == piece.new_end_m == STREET.length_m


@pytest.mark.parametrize(
    ("start", "end"), [(0, 400), (800, 1200), (1600, 2000)], ids=["start", "middle", "end"]
)
def test_only_the_replaced_stretch_goes(start: float, end: float) -> None:
    inside = [(x, 100.0) for x, _ in _street(start, end)]
    places = _street(0, start) if start else []
    places += inside + (_street(end, 2000) if end < 2000 else [])
    new = _line(places)
    pieces = unmoved_pieces(STREET, new)
    assert _kept(pieces) == [(a, b) for a, b in ((0, start), (end, 2000)) if b > a]
    assert within(pieces, (start + 50.0, end - 50.0)) == []
    # A place after the edit is further along by what the edit added.
    if end < 2000:
        ((there, _),) = within(pieces, (1900.0, 1900.0))
        assert there == pytest.approx(1900.0 + new.length_m - STREET.length_m, abs=1.0)


def test_an_excursion_added_at_a_point_moves_no_ground() -> None:
    out_and_back = [(1000.0, 60.0), (1000.0, 120.0), (1000.0, 60.0)]
    new = _line(_street(0, 1000) + out_and_back + _street(1000, 2000))
    pieces = unmoved_pieces(STREET, new)
    assert _kept(pieces) == [(0, 2000)]
    assert within(pieces, (1500.0, 1500.0))[0][0] == pytest.approx(1740.0, abs=2.0)


def test_a_line_drawn_with_other_points_has_not_moved() -> None:
    assert _kept(unmoved_pieces(STREET, _line(_street(0, 2000, step=7.0)))) == [(0, 2000)]
    assert _kept(unmoved_pieces(STREET, _line(_street(0, 2000, y=1.0, step=20.0)))) == [(0, 2000)]


def test_the_other_side_of_the_road_is_other_ground() -> None:
    assert unmoved_pieces(STREET, _line(_street(0, 2000, y=10.0))) == ()


def test_the_same_street_the_other_way_is_not_the_same_ground() -> None:
    """The traffic is behind the runner and not in front, and the hours are swapped."""
    assert unmoved_pieces(STREET, _line(_street(2000, 0))) == ()


def test_a_street_run_out_and_back_is_two_stretches() -> None:
    """Dropping the way back leaves the way out, and does not hand it the way back's flags."""
    both = _line(_street(0, 1000) + _street(950, 0))
    pieces = unmoved_pieces(both, _line(_street(0, 1000)))
    assert _kept(pieces) == [(0, 1000)]
    assert within(pieces, (1500.0, 1500.0)) == []


def test_a_lap_keeps_to_its_own_lap() -> None:
    """Three laps of a block, the second widened. The third is still the third."""
    lap = [(0.0, 0.0), (100.0, 0.0), (100.0, 100.0), (0.0, 100.0)]
    wide = [(0.0, 0.0), (100.0, 0.0), (100.0, 140.0), (0.0, 140.0)]
    old, new = _line(lap * 3 + [(0.0, 0.0)]), _line(lap + wide + lap + [(0.0, 0.0)])
    pieces = unmoved_pieces(old, new)
    ((first, _),) = within(pieces, (50.0, 50.0))
    ((third, _),) = within(pieces, (850.0, 850.0))
    assert first == pytest.approx(50.0, abs=1.0)
    assert third == pytest.approx(850.0 + new.length_m - old.length_m, abs=1.0)


def test_a_loop_begun_at_another_corner_is_the_same_ground() -> None:
    square = _street(0, 400) + [(400.0, y) for y in (100.0, 200.0, 300.0)]
    square += [(x, 300.0) for x in (300.0, 200.0, 100.0, 0.0)] + [(0.0, 200.0), (0.0, 100.0)]
    again = square[8:] + square[:8]
    pieces = unmoved_pieces(_line([*square, square[0]]), _line([*again, again[0]]))
    held = sum(b - a for a, b in joined([(p.old_start_m, p.old_end_m) for p in pieces]))
    assert held == pytest.approx(1400.0, abs=20.0)


def test_a_sliver_of_a_stretch_is_not_what_is_left_of_it() -> None:
    pieces = (Piece(0.0, 103.0, 0.0, 103.0),)
    assert within(pieces, (100.0, 350.0)) == []
    assert within(pieces, (90.0, 350.0)) == [(90.0, 103.0)]
    assert within(pieces, (100.0, 104.0)) == [(100.0, 103.0)], "most of a short one is left"


def test_a_long_line_is_compared_in_the_time_of_a_pass() -> None:
    """100 km with a point every 10 m, all of it redrawn, so that all of it is searched."""
    old = _line(_street(0, 100_000, step=10.0))
    new = _line(_street(0, 100_000, y=0.5, step=9.0))
    began = time.process_time()
    (held,) = joined([(p.old_start_m, p.old_end_m) for p in unmoved_pieces(old, new)])
    assert held[1] - held[0] == pytest.approx(old.length_m, abs=20.0)
    assert time.process_time() - began < 10.0


def test_a_lap_with_a_block_taken_out_is_still_that_lap() -> None:
    """Out, back and out again, with a block of the first way out rerouted and one of the last.
    What is between the two is searched, and the first way out was taken for the last."""
    laps = _street(0, 1000) + _street(950, 0) + _street(50, 1000)
    round_it = [(x, 100.0) for x, _ in _street(300, 500)]
    late = [(x, 100.0) for x, _ in _street(300, 400)]
    old = _line(laps)
    new = _line(_street(0, 300) + round_it + laps[10:46] + late + laps[48:])
    more = _line(_street(0, 300) + round_it + laps[10:]).length_m - old.length_m
    pieces = unmoved_pieces(old, new)
    assert not any(piece.again for piece in pieces)
    for at in (850.0, 1500.0, 2150.0):
        assert within(pieces, (at, at))[0][0] == pytest.approx(at + more, abs=1.0)
    assert within(pieces, (350.0, 450.0)) == [], "it is not the same block of the third lap"


def test_no_ground_of_either_line_is_in_two_pieces() -> None:
    laps = _street(0, 1000) + _street(950, 0) + _street(50, 1000)
    old = _line(laps)
    for new in (_line(laps[7:]), _line(laps[:9] + laps[14:]), _line([*laps, *laps[1:]])):
        pieces = [p for p in unmoved_pieces(old, new) if not p.again]
        for ends in (
            sorted((p.old_start_m, p.old_end_m) for p in pieces),
            sorted((p.new_start_m, p.new_end_m) for p in pieces),
        ):
            assert all(b[0] >= a[1] - 1.0 for a, b in zip(ends[:-1], ends[1:], strict=True))


def test_a_street_run_once_more_is_said_to_be_there_again() -> None:
    old, new = (
        _line(_street(0, 1000)),
        _line(_street(0, 1000) + _street(950, 0) + _street(50, 1000)),
    )
    pieces = unmoved_pieces(old, new)
    assert [piece.again for piece in pieces] == [False, True]
    assert within(pieces, (400.0, 500.0)) == [
        pytest.approx((400.0, 500.0), abs=1.0),
        pytest.approx((2400.0, 2500.0), abs=6.0),
    ]
    assert len(within(pieces, (450.0, 450.0))) == 2


def test_a_step_looks_for_its_run_near_where_it_would_be_and_not_on_every_lap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every lap against every other was thirteen seconds for 75 laps of a track."""
    follows, asked = unmoved._follows, 0

    def counted(*args: object) -> bool:
        nonlocal asked
        asked += 1
        return follows(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(unmoved, "_follows", counted)
    laps, there = 20, _street(0, 200)
    around = there + _street(200, 0)[1:-1]
    # Drawn again a hand's breadth to the north, so that no end matches point for point.
    again = [(x, y + 0.1) for x, y in around[4:] + around * (laps - 1)]
    old, new = _line(around * laps), _line(again)
    (piece,) = unmoved_pieces(old, new)
    assert piece.old_start_m > 0 and piece.new_end_m == pytest.approx(new.length_m)
    steps = new.length_m / unmoved._STEP_M
    assert steps < asked < 3 * steps * laps, "and not once more for each of the laps"
