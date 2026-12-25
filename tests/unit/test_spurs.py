"""Dead ends a router draws and nobody asked for (ADR 0090)."""

from __future__ import annotations

import pytest

from longrun.core.geo.gpx import densify, normalize, off_line_m
from longrun.core.models.geometry import LatLon, Route
from longrun.core.routing.spurs import without_spurs

M = 1 / 111_195.0


def _line(*places: tuple[float, float], ways: tuple[int, ...] = ()) -> Route:
    """A line through places given in metres north and east of a point on the equator, each
    point knowing the way it enters, as a router's do. The ways are the streets of the grid
    unless they are named, one for each leg."""
    points = densify(normalize([(n * M, e * M, None) for n, e in places]))
    named = []
    for p, q in zip(points, [*points[1:], points[-1]], strict=True):
        north = abs(q.lat - p.lat) > abs(q.lon - p.lon)
        street = round((p.lon if north else p.lat) / M) * 2 + north
        named.append(p.model_copy(update={"way_id": 10_000 + street}))
    if ways:
        ends = [0.0]
        for (n0, e0), (n1, e1) in zip(places[:-1], places[1:], strict=True):
            ends.append(ends[-1] + ((n1 - n0) ** 2 + (e1 - e0) ** 2) ** 0.5)
        legs = [
            max(i for i, at in enumerate(ends[:-1]) if at <= p.cum_dist_m + 0.5) for p in points
        ]
        named = [
            p.model_copy(update={"way_id": ways[i]}) for p, i in zip(points, legs, strict=True)
        ]
    return Route(id="r", source="generated", points=named)


def test_a_dead_end_is_cut_at_its_mouth() -> None:
    line = _line((0, 0), (0, 1000), (900, 1000), (0, 1000), (0, 2000))
    cut = without_spurs(line)
    assert cut.length_m == pytest.approx(2000, abs=10)
    assert max(p.lat for p in cut.points) < 10 * M
    assert (cut.points[0].lon, cut.points[-1].lon) == (line.points[0].lon, line.points[-1].lon)
    steps = zip(cut.points[:-1], cut.points[1:], strict=True)
    assert max(b.cum_dist_m - a.cum_dist_m for a, b in steps) <= 51


def test_out_on_one_sidewalk_and_back_on_the_other_is_two_ways() -> None:
    line = _line((0, 0), (0, 1000), (900, 1000), (900, 1012), (0, 1012), (0, 2000))
    assert without_spurs(line) is line


@pytest.mark.parametrize("apart_m", [2, 6, 10, 14])
def test_a_switchback_is_not_a_dead_end(apart_m: float) -> None:
    """Legs of 200 m a few metres apart: 1,860 m of climb came out as 960 (ADR 0090)."""
    places, north = [(0.0, 0.0)], 0.0
    for leg in range(8):
        places.append((north, 200.0 if leg % 2 == 0 else 0.0))
        north += apart_m
        places.append((north, places[-1][1]))
    for ways in ((), tuple([7] * (len(places) - 1))):
        line = _line(*places, ways=ways)
        assert without_spurs(line) is line


def test_two_ways_drawn_on_one_spot_are_two_ways() -> None:
    """A footway mapped along the middle of its road is still somewhere else to run."""
    places = ((0, 0), (0, 1000), (900, 1000), (0, 1000), (0, 2000))
    assert without_spurs(_line(*places, ways=(1, 2, 3, 1))).length_m == pytest.approx(3800, abs=5)
    assert without_spurs(_line(*places, ways=(1, 2, 2, 1))).length_m == pytest.approx(2000, abs=5)


def test_what_is_left_is_all_on_the_line_there_was() -> None:
    """Where the spur meets the line at a narrow angle, and where it starts part way up one."""
    fork = _line((0, 0), (0, 1000), (900, 1200), (0, 1000), (100, 2000), ways=(1, 2, 2, 1))
    started_on_it = _line((300, 1000), (900, 1000), (0, 1000), (0, 2000))
    for line, length_m in ((fork, 2005), (started_on_it, 1300)):
        cut = without_spurs(line)
        assert cut.length_m == pytest.approx(length_m, abs=5)
        for p, q in zip(cut.points[:-1], cut.points[1:], strict=True):
            middle = ((p.lat + q.lat) / 2, (p.lon + q.lon) / 2)
            assert off_line_m(line.points, *middle) < 0.5


def test_a_dead_end_with_a_turning_circle_goes_with_it() -> None:
    circle = ((900, 1000), (930, 1020), (930, 980), (900, 1000))
    line = _line((0, 0), (0, 1000), *circle, (0, 1000), (0, 2000), ways=(1, 2, 3, 3, 3, 2, 1))
    assert without_spurs(line).length_m == pytest.approx(2000, abs=5)


def test_a_dead_end_off_a_dead_end_goes_too() -> None:
    line = _line((0, 0), (0, 1000), (900, 1000), (900, 1400), (900, 1000), (0, 1000), (0, 2000))
    assert without_spurs(line).length_m == pytest.approx(2000, abs=20)


def test_a_dead_end_somebody_asked_for_stays() -> None:
    line = _line((0, 0), (0, 1000), (900, 1000), (0, 1000), (0, 2000))
    assert without_spurs(line, [LatLon(lat=900 * M, lon=1000 * M)]) is line
    part_way = LatLon(lat=25 * M, lon=1000 * M)
    assert without_spurs(line, [part_way]) is line
    on_the_way = LatLon(lat=0.0, lon=1000 * M)
    assert without_spurs(line, [on_the_way]).length_m == pytest.approx(2000, abs=10)


@pytest.mark.parametrize(
    "places",
    [
        [(0, 0), (0, 1000), (30, 1000), (0, 1000), (0, 2000)],  # a corner
        [(0, 0), (0, 1000), (500, 1000), (500, 0), (0, 0)],  # a loop
        [(0, 0), (0, 1000), (500, 1000), (500, 1100), (0, 1100), (0, 2000)],  # round a block
    ],
)
def test_what_is_not_a_dead_end_is_left_alone(places: list[tuple[float, float]]) -> None:
    line = _line(*places)
    assert without_spurs(line) is line
