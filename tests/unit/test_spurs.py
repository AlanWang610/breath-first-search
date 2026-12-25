"""Dead ends a router draws and nobody asked for (ADR 0090)."""

from __future__ import annotations

import pytest

from longrun.core.geo.gpx import densify, normalize, off_line_m
from longrun.core.models.geometry import LatLon, Route
from longrun.core.routing.base import NoRouteError
from longrun.core.routing.spurs import joiner, without_doubling, without_spurs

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


#: 900 m up the road that is way 2, over it, and 900 m back down its sidewalk, way 4.
UP_AND_BACK = _line(
    (0, 0), (0, 1000), (900, 1000), (900, 1012), (0, 1012), (0, 3000), ways=(1, 2, 3, 4, 5)
)


def _across(a: LatLon, b: LatLon, *, ways: tuple[int, int] = (1, 5)) -> Route:
    """The router's way past the foot of it: along the street and nothing else."""
    corner = (0.0, 1006.0)
    places = ((a.lat / M, a.lon / M), corner, (b.lat / M, b.lon / M))
    return _line(*places, ways=ways)


def test_up_a_road_and_back_on_its_sidewalk_is_one_needless_dead_end() -> None:
    assert without_spurs(UP_AND_BACK) is UP_AND_BACK, "they are two ways"
    cut = without_doubling(UP_AND_BACK, _across)
    assert cut.length_m == pytest.approx(3000, abs=15)
    assert max(p.lat for p in cut.points) < 10 * M
    assert (cut.points[0].lon, cut.points[-1].lon) == (
        UP_AND_BACK.points[0].lon,
        UP_AND_BACK.points[-1].lon,
    )


def test_a_switchback_has_no_shorter_way_and_stays() -> None:
    """Its legs are as near as a road and its sidewalk. The router has only the climb itself."""

    def the_same(a: LatLon, b: LatLon) -> Route:
        def near(at: LatLon) -> int:
            return min(
                range(len(UP_AND_BACK.points)),
                key=lambda i: (
                    abs(UP_AND_BACK.points[i].lat - at.lat)
                    + abs(UP_AND_BACK.points[i].lon - at.lon)
                ),
            )

        some = UP_AND_BACK.points[near(a) : near(b) + 1]
        first = some[0].cum_dist_m
        return Route(
            id="w",
            points=[p.model_copy(update={"cum_dist_m": p.cum_dist_m - first}) for p in some],
        )

    assert without_doubling(UP_AND_BACK, the_same) is UP_AND_BACK
    assert without_doubling(UP_AND_BACK, lambda a, b: None) is UP_AND_BACK


def test_a_way_that_begins_on_the_bridge_overhead_is_not_taken() -> None:
    """The router starts from the nearest way, and under a bridge there are two."""
    for ways in ((99, 5), (1, 99)):
        cut = without_doubling(UP_AND_BACK, lambda a, b, w=ways: _across(a, b, ways=w))
        assert cut is UP_AND_BACK


def test_an_out_and_back_somebody_wants_stays() -> None:
    def never(a: LatLon, b: LatLon) -> Route:
        raise AssertionError("there is nothing to ask")

    fountain = LatLon(lat=895 * M, lon=1004 * M)
    assert without_doubling(UP_AND_BACK, never, [fountain]) is UP_AND_BACK
    # All of the run: 5 km up the road and home along the path beside it.
    run = _line((0, 0), (5000, 0), (5000, 12), (0, 12), ways=(1, 2, 3))
    assert without_doubling(run, never) is run
    # On the way up, and not at the top: cutting it off would miss it.
    part = LatLon(lat=400 * M, lon=1000 * M)
    assert without_doubling(UP_AND_BACK, _across, [part]) is UP_AND_BACK


def test_what_the_router_is_asked_with_and_what_it_cannot_say() -> None:
    asked = []

    class Router:
        held = "hills"

        def route(self, waypoints: list[LatLon], **how: object) -> Route:
            asked.append(how)
            self.held = None  # type: ignore[assignment]
            raise NoRouteError(*waypoints)

    router = Router()
    join = joiner(router, [{"id": "a"}], {"speed": 1})  # type: ignore[arg-type]
    assert join(LatLon(lat=0, lon=0), LatLon(lat=0, lon=1)) is None
    assert asked == [{"avoid_polygons": [{"id": "a"}], "custom_model": {"speed": 1}}]
    assert router.held == "hills", "that is about the line, and not about this"
