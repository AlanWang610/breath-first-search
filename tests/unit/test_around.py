"""The ground a plan is asked about holds all of the line, whatever the line does (ADR 0126).

GEOS leaves stretches out of the buffer of a line that comes back over itself. Every scorer read
through such a strip, so a closure on the way back could be on no map the plan ever looked at.
"""

from __future__ import annotations

import itertools
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import shapely
from pyproj import CRS, Geod
from shapely.geometry import LineString, shape

from longrun.core.data.live import FETCH_MARGIN_DEG, WAYS_MARGIN_DEG, _ground
from longrun.core.export.render import Stroke, _stroke
from longrun.core.geo.around import around, is_whole
from longrun.core.geo.followed import runs_along
from longrun.core.geo.gpx import gpx_read
from longrun.core.geo.projections import local_crs, transformer_from, transformer_to
from longrun.core.geo.segments import _box, corridor, corridor_polygon
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.routing.detour import detour_area
from longrun.core.scorers._common import RouteFrame

BENCH = Path(__file__).parents[1] / "bench" / "lines"
GEOD = Geod(ellps="WGS84")

#: Out along a highway and back: 21 of its 199 points were outside its strip.
HIGHWAY = BENCH / "ozarks-highway-out-back.gpx"


def _route(lonlat: Any) -> Route:
    steps = np.atleast_1d(GEOD.line_lengths(*np.transpose(lonlat)))
    cum = np.r_[0.0, np.cumsum(steps)]
    return Route(
        id="r",
        points=[
            RoutePoint(lat=lat, lon=lon, cum_dist_m=m)
            for (lon, lat), m in zip(lonlat, cum, strict=True)
        ],
    )


def _lonlat(route: Route) -> Any:
    return np.array([(p.lon, p.lat) for p in route.points])


def _metres(route: Route) -> Any:
    to = transformer_to(local_crs(route)).transform
    return np.column_stack(to([p.lon for p in route.points], [p.lat for p in route.points]))


def _missed(ground: Any, route: Route, within_m: float, rng: Any) -> int:
    """How many places on the line and round it, out to `within_m` on the ground, are not in."""
    at = _lonlat(route)
    step = rng.integers(0, len(at) - 1, 1500)
    share = rng.random((1500, 1))
    here = at[step] * (1 - share) + at[step + 1] * share
    away = within_m * np.where(rng.random(1500) < 0.5, 0.9999, rng.random(1500))
    lon, lat, _ = GEOD.fwd(here[:, 0], here[:, 1], rng.uniform(0, 360, 1500), away)
    places = np.r_[shapely.points(lon, lat), shapely.points(here), shapely.points(at)]
    shapely.prepare(ground)
    return int((~shapely.covers(ground, places)).sum())


# --- lines of every shape, in metres --------------------------------------------------------


def _wander(rng: Any, km: float, step_m: float) -> Any:
    n = max(2, int(km * 1000 / step_m))
    heading = np.cumsum(rng.normal(0, 0.12, n))
    if rng.random() < 0.5:  # The blocks of a town.
        heading = np.repeat(rng.integers(0, 4, n // 6 + 1) * np.pi / 2, 6)[:n]
    long = rng.uniform(0.5, 1.5, n) * step_m
    steps = np.column_stack([np.cos(heading) * long, np.sin(heading) * long])
    return np.vstack([[0.0, 0.0], np.cumsum(steps, axis=0)])


def _loop(rng: Any, km: float, step_m: float) -> Any:
    turn = np.linspace(0, 2 * np.pi, max(8, int(km * 1000 / step_m)) + 1)
    out = km * 1000 / 2 / np.pi * (1 + 0.25 * np.sin(3 * turn + rng.uniform(0, 6)))
    at = np.column_stack([out * np.cos(turn), out * np.sin(turn)])
    at[-1] = at[0]
    return at - at[0]


def _back(rng: Any, out: Any, off_m: float) -> Any:
    return np.vstack([out, out[-2::-1] + rng.normal(0, off_m, (len(out) - 1, 2))])


def _hairpins(rng: Any, km: float, step_m: float) -> Any:
    wide, long = rng.uniform(20, 900), rng.uniform(100, 2000)
    rows = range(max(2, int(km * 1000 / (long + wide))))
    return np.array([(i * wide, long * ((i + j) % 2)) for i in rows for j in (0, 1)])


def _lollipop(rng: Any, km: float, step_m: float) -> Any:
    stick = _wander(rng, km / 4, step_m)
    return np.vstack([stick, stick[-1] + _loop(rng, km / 2, step_m)[1:], stick[-2::-1]])


def _laps(rng: Any, km: float, step_m: float) -> Any:
    lap = _loop(rng, km / 6, min(step_m, km * 20))
    return np.vstack([lap + rng.normal(0, off, lap.shape) for off in (0, 0, 2, 0, 5, 2)])


def _eight(rng: Any, km: float, step_m: float) -> Any:
    ring = _loop(rng, km / 2, step_m)
    return np.vstack([ring, -ring[1:]])


SHAPES = {
    "one way": _wander,
    "out and back": lambda r, km, step: _back(r, _wander(r, km / 2, step), 0.0),
    "back beside it": lambda r, km, step: _back(r, _wander(r, km / 2, step), 3.0),
    "lollipop": _lollipop,
    "laps": _laps,
    "figure eight": _eight,
    "hairpins": _hairpins,
}


@pytest.mark.parametrize("kind", SHAPES)
def test_all_ground_near_a_line_is_in_its_strip(kind: str) -> None:
    """Against distances on the ellipsoid, which no part of the strip was made with."""
    rng = np.random.default_rng(sorted(SHAPES).index(kind))
    places = itertools.cycle([(-94.6, 39.0), (-122.4, 37.8), (-71.1, 42.4), (-90.05, 37.2)])
    for (km, step_m), (lon, lat), wide in zip(
        [(5, 10), (5, 300), (12, 25), (30, 80), (100, 60), (100, 2500)],
        places,
        itertools.cycle([400.0, 60.0, 1200.0]),
        strict=False,
    ):
        crs = CRS.from_proj4(f"+proj=aeqd +lat_0={lat} +lon_0={lon} +units=m")
        at = SHAPES[kind](rng, km, step_m)
        route = _route(np.column_stack(transformer_from(crs).transform(at[:, 0], at[:, 1])))
        ground = corridor_polygon(corridor(route, buffer_m=wide))
        assert _missed(ground, route, wide, rng) == 0, (km, step_m, wide)


@pytest.mark.parametrize("path", sorted(BENCH.glob("*.gpx")), ids=lambda p: p.stem)
def test_all_ground_near_a_real_line_is_in_its_strip_there_and_back(path: Path) -> None:
    given = gpx_read(path)
    rng = np.random.default_rng(1)
    at = _lonlat(given)
    thin = np.array(LineString(at).simplify(3e-5).coords)
    for line in (at, thin, np.vstack([at, at[-2::-1]]), np.vstack([at, at[-2::-1]] * 3)):
        route = _route(line)
        for wide in (60.0, 400.0):
            assert _missed(corridor_polygon(corridor(route, wide)), route, wide, rng) == 0


@pytest.mark.parametrize("points", [2, 5])
def test_a_line_that_goes_nowhere_has_its_ground(points: int) -> None:
    route = _route(np.array([(-94.6, 39.0)] * points))
    ground = corridor_polygon(corridor(route))
    assert _missed(ground, route, 400.0, np.random.default_rng(6)) == 0


def test_a_strip_is_still_a_strip() -> None:
    """Whole, and not made so by reading half the county."""
    route = gpx_read(HIGHWAY)
    to = transformer_to(local_crs(route)).transform
    strip = shapely.transform(corridor_polygon(corridor(route)), to, interleaved=False)
    edge = shapely.points(shapely.get_coordinates(strip))
    away = shapely.distance(edge, LineString(_metres(route)))
    assert away.min() > 400.0
    assert away.max() < 415.0


def test_where_geos_leaves_ground_out_it_is_put_back() -> None:
    line = LineString(_metres(gpx_read(HIGHWAY))).simplify(5)
    ends = shapely.points(shapely.get_coordinates(line))
    plain = line.buffer(405, quad_segs=4)
    assert not shapely.covers(plain, ends).all(), "GEOS is sound here now; this proves nothing"
    assert is_whole(around(line, 405, quad_segs=4), line, 390.0)


def test_what_is_whole_is_told_from_what_is_not() -> None:
    line = LineString([(0, 0), (1000, 0), (1000, 1000)])
    ground = line.buffer(100)
    assert is_whole(ground, line, 98.0)
    assert not is_whole(ground, line, 102.0), "the edge is nearer than that"
    assert not is_whole(ground.difference(shapely.box(400, -5, 420, 5)), line, 0.0), "a hole"
    assert not is_whole(LineString([(0, 0), (1000, 0)]).buffer(100), line, 50.0), "half of it"


def test_if_no_buffer_holds_the_line_a_box_does(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever GEOS does next, the answer is too much ground and never too little."""
    line = LineString([(0, 0), (3000, 0), (3000, 10), (5, 10), (5, 500)])
    nothing = shapely.box(0, 0, 1, 1)
    real = shapely.union_all
    monkeypatch.setattr(shapely, "buffer", lambda s, *_, **__: _all_of(s, nothing))
    monkeypatch.setattr(shapely, "union_all", lambda *_, **__: nothing)
    assert is_whole(around(line, 100.0), line, 100.0 - 1e-6)

    route = gpx_read(HIGHWAY)
    window = corridor(route, buffer_m=399.0)
    ground = corridor_polygon(window)
    monkeypatch.setattr(shapely, "union_all", real)
    assert _missed(ground, route, 399.0, np.random.default_rng(2)) == 0


def _all_of(shapes: Any, answer: Any) -> Any:
    return np.array([answer] * len(shapes)) if np.ndim(shapes) else answer


def test_the_box_holds_the_line_too() -> None:
    route = gpx_read(HIGHWAY)
    assert _missed(_box(corridor(route)), route, 400.0, np.random.default_rng(3)) == 0


# --- the others that buffer a line of the run -----------------------------------------------


def _doubled(within: float) -> Any:
    """The highway there and back, of such a size that GEOS leaves part of it out at `within`."""
    at = shapely.get_coordinates(LineString(_metres(gpx_read(HIGHWAY))).simplify(5))
    at = (at - at.mean(axis=0)) / 405 * within
    ends = shapely.points(at)
    assert not shapely.covers(LineString(at).buffer(within), ends).all(), "it proves nothing"
    return at


def _on_the_map(at: Any) -> Route:
    crs = CRS.from_epsg(32615)  # The one the plan takes for this place, so the size is kept.
    lon, lat = transformer_from(crs).transform(at[:, 0] + 500_000, at[:, 1] + 4_300_000)
    return _route(np.column_stack([lon, lat]))


@pytest.mark.parametrize("margin", [FETCH_MARGIN_DEG, WAYS_MARGIN_DEG])
def test_what_a_region_store_fetches_holds_the_line_it_was_asked_about(margin: float) -> None:
    """Kept as ground that was read: what is not in it would never be asked for again."""
    line = LineString(_doubled(margin) + [-94.6, 39.0])
    assert _ground(line, margin).covers(line)


def test_the_ground_a_detour_stays_off_holds_all_of_the_stretch() -> None:
    route = _on_the_map(_doubled(60.0))
    area = shape(detour_area(route, 0.0, route.length_m, pad_m=60.0)["geometry"])
    assert _missed(area, route, 58.0, np.random.default_rng(4)) == 0


def test_a_closure_drawn_there_and_back_is_beside_all_of_the_run_along_it() -> None:
    route = _on_the_map(_doubled(25.0))
    works = {"type": "LineString", "coordinates": [(p.lon, p.lat) for p in route.points]}
    beside = RouteFrame(route).beside(works, 25.0)
    assert sum(end - start for start, end in beside) == pytest.approx(route.length_m, rel=1e-3)


def test_a_way_there_and_back_is_followed_all_along() -> None:
    line = LineString(_doubled(8.0))
    ways = np.array([line])
    [(begins, ends)] = runs_along(line, ways, shapely.STRtree(ways), 8.0)
    assert begins == 0.0
    assert ends > 0.98 * line.length, "the finish is beside a place a little before it"


def test_a_line_there_and_back_is_drawn_whole_on_the_picture() -> None:
    at = _doubled(4.0)
    at = at - at.min(axis=0) + 10
    canvas = np.zeros((*(int(m) + 20 for m in at.max(axis=0)[::-1]), 3), dtype=np.uint8)
    _stroke(canvas, [LineString(at)], Stroke(points=[], colour="#ffffff"), casing=False)
    assert canvas[at[:, 1].astype(int), at[:, 0].astype(int)].all()


def test_a_step_far_along_a_parallel_is_where_the_map_has_it() -> None:
    """Straight in degrees is not straight in metres: 40 km of it is 25 m off in the middle."""
    route = _route(np.array([(-95.0, 45.0), (-94.5, 45.0)]))
    ground = corridor_polygon(corridor(route, buffer_m=20.0))
    assert _missed(ground, route, 20.0, np.random.default_rng(5)) == 0
    assert math.isclose(route.length_m, 39_400, rel_tol=0.01)
