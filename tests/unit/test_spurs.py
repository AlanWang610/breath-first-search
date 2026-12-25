"""Dead ends a router draws and nobody asked for (ADR 0090)."""

from __future__ import annotations

import pytest

from longrun.core.geo.gpx import densify, normalize
from longrun.core.models.geometry import LatLon, Route
from longrun.core.routing.spurs import without_spurs

M = 1 / 111_195.0


def _line(*places: tuple[float, float]) -> Route:
    """A line through places given in metres north and east of a point on the equator."""
    points = densify(normalize([(n * M, e * M, None) for n, e in places]))
    ways = [p.model_copy(update={"way_id": 1 if p.lat < 1 * M else 2}) for p in points]
    return Route(id="r", source="generated", points=ways)


def test_a_dead_end_is_cut_at_its_mouth() -> None:
    line = _line((0, 0), (0, 1000), (900, 1000), (0, 1000), (0, 2000))
    cut = without_spurs(line)
    assert cut.length_m == pytest.approx(2000, abs=10)
    assert max(p.lat for p in cut.points) < 10 * M
    assert (cut.points[0].lon, cut.points[-1].lon) == (line.points[0].lon, line.points[-1].lon)
    steps = zip(cut.points[:-1], cut.points[1:], strict=True)
    assert max(b.cum_dist_m - a.cum_dist_m for a, b in steps) <= 51


def test_out_on_one_sidewalk_and_back_on_the_other_is_a_dead_end() -> None:
    line = _line((0, 0), (0, 1000), (900, 1000), (900, 1012), (0, 1012), (0, 2000))
    assert without_spurs(line).length_m == pytest.approx(2000, abs=30)


def test_a_dead_end_off_a_dead_end_goes_too() -> None:
    line = _line((0, 0), (0, 1000), (900, 1000), (900, 1400), (900, 1000), (0, 1000), (0, 2000))
    assert without_spurs(line).length_m == pytest.approx(2000, abs=20)


def test_a_dead_end_somebody_asked_for_stays() -> None:
    line = _line((0, 0), (0, 1000), (900, 1000), (0, 1000), (0, 2000))
    assert without_spurs(line, [LatLon(lat=900 * M, lon=1000 * M)]) is line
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
