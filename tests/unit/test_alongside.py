"""Whether a run goes along a shut street or crosses it, piece by piece (ADR 0013, gate 2).

A run 138 m up North 12th Street in Kansas City, Kansas, shut from 30 November to 11 January, that
then turned off it was told that check 6 had passed: the two lines cross at the corner, and it was
the next street's direction that was compared (results/114).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from longrun.core.geo.gpx import haversine_m
from longrun.core.models.features import Feature
from longrun.core.models.geometry import Route, RoutePoint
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
