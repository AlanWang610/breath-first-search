"""A pass over a long line does its work once, and says what it said before (ADR 0125).

An improvement round is a whole scoring pass, and at 100 km the first pass left no time for one.
Each test holds one of the things that were cut to two promises: the answer is the one the long
way gives, and the long way is not taken.
"""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import pvlib
import pytest
import shapely

from longrun.core.data import file_store, postgis, timetable
from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore, LayerNotFound
from longrun.core.data.forecast import ForecastSite, HourlyPoint, RouteForecast, SiteForecast
from longrun.core.data.postgis import PostGISLayerStore
from longrun.core.data.timetable import SliceFeed, SliceStop, TimetableSlice
from longrun.core.geo import dsm, solar
from longrun.core.geo.projections import local_crs
from longrun.core.geo.segments import corridor_polygon, segment_route
from longrun.core.models.context import Budget, FrozenClock, ScorerContext, WorkedOut, once_a_pass
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.features import Feature
from longrun.core.models.geometry import BBox, LatLon, Route, RoutePoint
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.profile import PreferenceProfile
from longrun.core.scorers import _common, bailouts, closures, registry, services
from longrun.core.scorers._common import PASS_GAP_M, RouteFrame
from longrun.core.scorers.base import unavailable
from longrun.core.scorers.heat import segment_means
from longrun.core.scorers.kept import keep, nothing_kept

LAT, LON = 39.0, -94.5


def _winding(points: int = 400, seed: int = 4) -> Route:
    """A line that wanders and comes back over itself, as a long loop does."""
    rng = random.Random(seed)
    lat, lon, cum, out = LAT, LON, 0.0, []
    for index in range(points):
        if index:
            north, east = rng.uniform(-60, 60), rng.uniform(-60, 60)
            lat, lon = lat + north / 111_195, lon + east / 86_400
            cum += float(np.hypot(north, east))
        out.append(RoutePoint(lat=lat, lon=lon, cum_dist_m=cum))
    return Route(id="winding", points=out)


# --- the line ---------------------------------------------------------------------------


def _measured_whole(
    frame: RouteFrame, lon: float, lat: float, within_m: float
) -> list[tuple[float, float]]:
    """`RouteFrame.passes`, measuring every edge of the line."""
    here = np.array(frame._to_local.transform(lon, lat))
    along = np.clip(
        np.einsum("ij,ij->i", here - frame._from, frame._step) / frame._step_sq, 0.0, 1.0
    )
    offsets = np.hypot(*(frame._from + along[:, None] * frame._step - here).T)
    near = np.nonzero(offsets <= within_m)[0]
    if near.size == 0:
        return []
    marks = (frame._marks[near] + along[near] * frame._lengths[near]) * frame._scale
    found = []
    for run in np.split(np.arange(near.size), np.nonzero(np.diff(marks) > PASS_GAP_M)[0] + 1):
        best = run[np.argmin(offsets[near[run]])]
        found.append((float(marks[best]), float(offsets[near[best]])))
    return found


def test_a_place_is_measured_against_the_edges_near_it_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    route = _winding()
    frame = RouteFrame(route)
    rng = random.Random(1)
    asked = [
        (p.lon + rng.uniform(-0.004, 0.004), p.lat + rng.uniform(-0.004, 0.004), reach)
        for p in route.points[::4]
        for reach in (0.0, 15.0, 50.0, 400.0)
    ]
    expected = [_measured_whole(frame, *one) for one in asked]
    assert sum(len(one) for one in expected) > 100, "most of the places are passed"

    edges: list[int] = []
    einsum = np.einsum
    monkeypatch.setattr(
        _common.np, "einsum", lambda how, a, b: (edges.append(len(a)), einsum(how, a, b))[1]
    )
    assert [frame.passes(*one) for one in asked] == expected
    assert np.mean(edges) < len(route.points) / 4


def test_many_places_are_passed_as_each_of_them_is() -> None:
    route = _winding()
    frame = RouteFrame(route)
    rng = random.Random(2)
    lons = [p.lon + rng.uniform(-0.004, 0.004) for p in route.points[::3]] + [LON + 1.0]
    lats = [p.lat + rng.uniform(-0.004, 0.004) for p in route.points[::3]] + [LAT]
    for reach in (15.0, 400.0):
        each = [_measured_whole(frame, *at, reach) for at in zip(lons, lats, strict=True)]
        assert frame.all_passes(lons, lats, reach) == each
        assert each[-1] == [] and any(len(one) > 1 for one in each)
    assert frame.all_passes([], [], 15.0) == []


def test_a_place_gone_by_once_needs_no_circle_drawn_round_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    route = _winding()
    frame = RouteFrame(route)
    rng = random.Random(3)
    drawn: list[Any] = []
    beside = frame.beside_local
    monkeypatch.setattr(frame, "beside_local", lambda *a: (drawn.append(a), beside(*a))[1])
    several = 0
    for point in route.points[::2]:
        lon, lat = (at + rng.uniform(-0.0004, 0.0004) for at in (point.lon, point.lat))
        for reach in (15.0, 40.0):
            place = shapely.Point(*frame._to_local.transform(lon, lat))
            at = frame._edges_within(place, reach)
            marks = shapely.line_locate_point(frame._edges[at], place, normalized=True)
            away = shapely.distance(frame._edges[at], place)
            near = list(zip(away.tolist(), frame._cum_on(at, marks).tolist(), strict=True))
            each = [
                [one for one in near if a - 0.1 <= one[1] <= b + 0.1]
                for a, b in beside(place, reach * 1.02)
            ]
            expected = [min(found)[1] for found in each if found]
            assert frame.going_by(lon, lat, reach) == expected
            several += len(expected) > 1
    assert several > 10 and 0 < len(drawn) < len(route.points) - 100


def test_a_closure_out_of_reach_is_not_measured_corner_by_corner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    route = _winding()
    frame = RouteFrame(route)

    def shut(north_deg: float) -> Feature:
        along = [[LON + i * 1e-4, LAT + north_deg] for i in range(5)]
        return Feature(
            kind="closures",
            category="full-closure",
            geometry={"type": "LineString", "coordinates": along},
            tier=1,
            confidence=0.9,
        )

    measured: list[Any] = []
    along = closures.along
    monkeypatch.setattr(closures, "along", lambda *a: (measured.append(a), along(*a))[1])
    assert closures.runs_along(shut(0.4), frame)[0] == ()
    assert not measured
    closures.runs_along(shut(0.0), frame)
    assert len(measured) == 1


def test_a_segments_mean_is_numpys_own() -> None:
    values = np.random.default_rng(3).normal(20.0, 9.0, 900)
    spans = [(0, 0), (0, 7), (7, 160), (160, 899)]
    segments: Any = [type("S", (), {"start_idx": a, "end_idx": b}) for a, b in spans]
    assert segment_means(values, segments).tolist() == [
        float(np.mean(values[a : b + 1])) for a, b in spans
    ]


# --- the stops --------------------------------------------------------------------------


@pytest.mark.parametrize("size", [1, 5, 12, 60, 61, 100])
def test_the_nearest_stops_are_the_sorted_ones_and_a_tie_keeps_the_layers_order(size: int) -> None:
    rng = random.Random(2)
    # Twelve places, five stops at each: a station's platforms are as far off as each other.
    places = [(LON + rng.uniform(-0.01, 0.01), LAT + rng.uniform(-0.01, 0.01)) for _ in range(12)]
    at = [places[i % 12] for i in range(60)]
    frame = gpd.GeoDataFrame(
        {"stop_key": [f"k{i}" for i in range(61)]},
        geometry=[*map(shapely.Point, at[:30]), shapely.Point(), *map(shapely.Point, at[30:])],
        crs="EPSG:4326",
    )
    route = _winding(20)
    line = RouteFrame(route)
    stops = bailouts._Stops(frame, line._to_local)
    assert stops._keys == [f"k{i}" for i in range(61) if i != 30], "one with no place is no stop"
    assert [LatLon(lat=y, lon=x) for x, y in at] == [
        LatLon(lat=float(y), lon=float(x)) for x, y in zip(stops._lon, stops._lat, strict=True)
    ]

    where = shapely.Point(line.xy[7])
    found, away = stops._nearest(where, size)

    each = [
        np.hypot(*(np.array(line._to_local.transform(*one)) - (where.x, where.y))) for one in at
    ]
    assert away.tolist() == pytest.approx(each, abs=1e-6)
    assert found == sorted(range(60), key=lambda n: (away[n], n))[:size]


def test_stops_a_timetable_cannot_speak_for_are_passed_over_once() -> None:
    """A run before the city's calendar begins comes past every stop of it at every segment."""
    line = RouteFrame(_winding(40))
    n = 300
    rng = random.Random(6)
    frame = gpd.GeoDataFrame(
        {"stop_key": [f"k{i}" for i in range(n)]},
        geometry=[
            shapely.Point(LON + rng.uniform(-0.05, 0.05), LAT + rng.uniform(-0.05, 0.05))
            for _ in range(n)
        ],
        crs="EPSG:4326",
    )
    at = datetime(2026, 8, 1, 9)
    # One stop in a hundred has a departure; of the others nothing is known, or nothing leaves.
    boards = {
        f"k{i}": timetable.StopTimes([at + timedelta(hours=1)])
        if i % 100 == 7
        else timetable.StopTimes([], unread={} if i % 9 == 0 else {at.date(): f"why {i}"})
        for i in range(n)
    }

    class Counted(bailouts._Stops):
        asked = 0

        def _served(self, *a: Any) -> Any:
            self.asked += 1
            return super()._served(*a)

    class LongWay(Counted):
        def _ask(self, *a: Any) -> None:
            super()._ask(*a)
            self._mute.clear()

    wheres, reached = list(line.xy[::2]), [at] * len(line.xy[::2])
    wheres = [shapely.Point(*each) if not hasattr(each, "x") else each for each in wheres]
    asking = lambda keys: {key: boards[key] for key in keys}  # noqa: E731
    short, long = (kind(frame, line._to_local) for kind in (Counted, LongWay))
    assert short.nearest_served(wheres, reached, asking) == long.nearest_served(
        wheres, reached, asking
    )
    assert short.asked * 10 < long.asked


def _timetable() -> TimetableSlice:
    feed = SliceFeed(
        feed="t",
        version="1",
        calendar_start=date(2026, 8, 10),
        calendar_end=date(2027, 1, 10),
        timezone="America/Chicago",
        untimed_rows=0,
    )
    return TimetableSlice.model_validate(
        {
            "feeds": {"t": feed},
            "stops": {
                "t:A": SliceStop(station="t:S", name="Main", lat=LAT, lon=LON),
                "t:B": SliceStop(station="t:S", name="Main", lat=LAT, lon=LON + 0.0001),
            },
            "services": {
                "t:D": {"days": "1111111", "start": "2026-08-10", "end": "2027-01-10"},
            },
            "exceptions": [],
            "patterns": [("1", "bus", "North")],
            "departures": [("t:A", "t:D", 18 * 3600 + m * 60, 0) for m in range(0, 60, 10)]
            + [("t:B", "t:D", 18 * 3600 + m * 60, 0) for m in range(5, 60, 10)],
        }
    )


def test_a_stops_board_is_put_together_once_and_read_at_every_minute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index = timetable._Index(_timetable())
    asked: list[Any] = []
    candidates = timetable._candidates
    monkeypatch.setattr(
        timetable, "_candidates", lambda *a: (asked.append(a[2:]), candidates(*a))[1]
    )
    read = [
        timetable.board(index, "t:A", datetime(2026, 9, 12, 18, m), utc_offset_hours=-5.0)
        for m in (1, 24, 41, 24)
    ]
    assert [f"{b.lines[0].next[0]:%H:%M}" for b in read] == ["18:05", "18:25", "18:45", "18:25"]
    assert read[1] == read[3], "reading a board leaves it as it was"
    assert len(asked) == 1


def test_places_kilometres_apart_are_not_measured_to_be_told_apart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def tap(north_m: float, name: str = "Tap") -> services.Service:
        return services.Service(
            category="water",
            lat=LAT + north_m / 111_195,
            lon=LON,
            cum_m=0.0,
            offset_m=0.0,
            tags={"name": name},
        )

    measured: list[float] = []
    haversine = services.haversine_m
    monkeypatch.setattr(
        services, "haversine_m", lambda *a: (measured.append(d := haversine(*a)), d)[1]
    )
    reach = services.SAME_NAME_M
    assert services._same_place(tap(0), tap(reach - 1)) is True
    assert services._same_place(tap(0), tap(reach + 1)) is False
    assert len(measured) == 2
    assert services._same_place(tap(0), tap(9000)) is False
    assert len(measured) == 2


def test_a_park_asked_about_at_every_tap_is_prepared_for_it(tmp_path: Path) -> None:
    route = _winding(60)
    around = shapely.Point(LON, LAT).buffer(0.0012, quad_segs=400)
    gpd.GeoDataFrame({"name": ["Green"]}, geometry=[around], crs="EPSG:4326").to_file(
        tmp_path / "parks.geojson", driver="GeoJSON"
    )
    context: Any = type("C", (), {"layers": FileLayerStore(tmp_path)})
    parks = services._parks(route, context, 400.0)
    assert parks is not None and [name for _, name in parks] == ["Green"]
    shapes = [shape for shape, _ in parks]
    assert shapely.is_prepared(shapes).all()
    tree = shapely.STRtree(shapes)
    segments = segment_route(route)
    inside = [services._in_park(route, segment, tree) for segment in segments]
    middles = [
        min(route.points, key=lambda p, s=s: abs(p.cum_dist_m - (s.cum_start_m + s.length_m / 2)))
        for s in segments
    ]
    assert inside == [shapes[0].intersects(shapely.Point(p.lon, p.lat)) for p in middles]
    assert any(inside) and not all(inside)


def _calls(trip: str, stop: str, hour: int, minute: int) -> timetable._Departure:
    return timetable._Departure(
        when=datetime(2026, 9, 12, hour, minute),
        pattern=0,
        trip=trip,
        service_day=date(2026, 9, 12),
        stop_key=stop,
    )


def test_a_trip_is_told_from_the_stop_it_was_asked_at_if_it_calls_there() -> None:
    both = [_calls("T1", "A", 18, 0), _calls("T1", "B", 18, 2)]
    alone = [_calls("T2", "B", 18, 9), _calls("", "B", 18, 11), _calls("", "A", 18, 12)]
    arrive = datetime(2026, 9, 12, 17, 50)
    assert timetable._each_trip_once([*both, *alone], "A", arrive) == [both[0], *alone]
    assert timetable._each_trip_once([*both, *alone], "B", arrive) == [both[1], *alone]
    assert timetable._each_trip_once(alone, "A", arrive) == alone


# --- the sky ----------------------------------------------------------------------------


@pytest.mark.parametrize("altitude_m", [0.0, 1600.0])
@pytest.mark.parametrize("start", [datetime(2026, 12, 31, 22, 0), datetime(2026, 6, 20, 4, 30)])
def test_the_clear_sky_is_the_one_pvlib_works_out_from_nothing(
    altitude_m: float, start: datetime
) -> None:
    """Bit for bit: its sun is bent by the air at the place, which is not the standard air."""
    times = [start + timedelta(minutes=7 * i) for i in range(150)]
    utc = pd.DatetimeIndex([t + timedelta(hours=6) for t in times], tz="UTC")
    place = pvlib.location.Location(LAT, LON, tz="UTC", altitude=altitude_m)
    whole = place.get_clearsky(utc, model="ineichen")

    ours = solar.clear_sky(times, LAT, LON, altitude_m=altitude_m, utc_offset_hours=-6.0)

    assert max(ours.ghi) > 50.0
    for name in ("ghi", "dni", "dhi"):
        assert getattr(ours, name).tolist() == whole[name].tolist(), name


def test_the_sun_of_one_run_is_worked_out_once(monkeypatch: pytest.MonkeyPatch) -> None:
    sums: list[int] = []
    get = pvlib.solarposition.get_solarposition
    monkeypatch.setattr(
        pvlib.solarposition,
        "get_solarposition",
        lambda when, *a, **k: (sums.append(len(when)), get(when, *a, **k))[1],
    )
    times = [datetime(2026, 5, 3, 7, 0, 1) + timedelta(minutes=i) for i in range(30)]
    first = solar.solar_positions(times, LAT, LON, -5.0)
    again = solar.solar_positions(list(times), LAT, LON, -5.0)
    solar.clear_sky(times, LAT, LON, altitude_m=0.0, utc_offset_hours=-5.0)
    assert sums == [30]
    assert first.elevation.tolist() == again.elevation.tolist()


def test_several_fields_of_a_forecast_read_as_one_at_a_time_would() -> None:
    start = datetime(2026, 9, 12, 12, 0)

    def site(cum: float, base: float) -> SiteForecast:
        return SiteForecast(
            site=ForecastSite(index=0, route_index=0, lat=LAT, lon=LON, cum_dist_m=cum),
            hours=[
                HourlyPoint(
                    time=start + timedelta(hours=h),
                    temp_c=base + h,
                    relative_humidity_pct=None if h == 2 else 40.0 + 3 * h,
                    wind_speed_ms=1.0 + h / 7,
                )
                for h in range(5)
            ],
        )

    forecast = RouteForecast(sites=[site(0.0, 10.0), site(9000.0, 20.0)], utc_offset_hours=-5.0)
    cum = [i * 500.0 for i in range(20)]
    etas = [datetime(2026, 9, 12, 6, 40) + timedelta(minutes=17 * i) for i in range(20)]
    fields = ("temp_c", "relative_humidity_pct", "wind_speed_ms")
    together = forecast.all_along(fields, cum, np.asarray(etas, dtype="datetime64[us]"))
    for field in fields:
        single = [forecast.at_distance(d, eta) for d, eta in zip(cum, etas, strict=True)]
        expected = [np.nan if r is None else getattr(r, field) for r in single]
        expected = [np.nan if v is None else v for v in expected]
        np.testing.assert_allclose(together[field], expected, rtol=1e-12)
        np.testing.assert_array_equal(together[field], forecast.along(field, cum, etas))
    assert np.isnan(together["temp_c"]).any() and not np.isnan(together["temp_c"]).all()


# --- the ground -------------------------------------------------------------------------


def test_footprints_are_handed_over_as_each_would_say_itself() -> None:
    square = shapely.box(0, 0, 9, 9)
    holed = shapely.Polygon(square.exterior.coords, [shapely.box(2, 2, 4, 4).exterior.coords])
    two = shapely.MultiPolygon([holed, shapely.box(20, 20, 21, 21)])
    one_of = shapely.MultiPolygon([square])
    raised = shapely.Polygon([(0, 0, 5), (1, 0, 5), (1, 1, 5)])
    line = shapely.LineString([(0, 0), (1, 1)])
    shapes = np.array([square, two, line, holed, raised, one_of], dtype=object)

    said = dsm._as_geojson(shapes)

    def told(shape: Any) -> Any:
        return shape if isinstance(shape, dict) else shape.__geo_interface__

    def listed(value: Any) -> Any:
        return [listed(v) for v in value] if isinstance(value, (tuple, list)) else value

    for shape, mine in zip(shapes, map(told, said), strict=True):
        theirs = shape.__geo_interface__
        assert mine["type"] == theirs["type"]
        assert listed(mine["coordinates"]) == listed(theirs["coordinates"])
    assert [isinstance(one, dict) for one in said] == [True, True, False, True, False, True]
    assert dsm._as_geojson(np.array([], dtype=object)) == []


def _raster(root: Path) -> np.ndarray:
    import rasterio
    from rasterio.transform import from_origin

    band = np.random.default_rng(5).normal(200.0, 30.0, (300, 300)).astype("float32")
    band[40:60, 100:140] = -9999.0
    with rasterio.open(
        root / "dem.tif",
        "w",
        driver="GTiff",
        height=300,
        width=300,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_origin(LON, LAT, 0.0001, 0.0001),
        nodata=-9999.0,
    ) as out:
        out.write(band, 1)
    return band


def test_a_window_inside_the_file_is_read_from_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rasterio

    band = _raster(tmp_path)
    source = str(tmp_path / "dem.tif")
    virtual: list[bool] = []
    opened = rasterio.open

    class _Watched:
        def __init__(self, source: Any) -> None:
            self._source = source

        def __getattr__(self, name: str) -> Any:
            return getattr(self._source, name)

        def __enter__(self) -> Any:
            self._source.__enter__()
            return self

        def __exit__(self, *why: Any) -> None:
            self._source.__exit__(*why)

        def read(self, *a: Any, **k: Any) -> Any:
            virtual.append(bool(k.get("boundless")))
            return self._source.read(*a, **k)

    monkeypatch.setattr(rasterio, "open", lambda *a, **k: _Watched(opened(*a, **k)))

    def box(west: int, south: int, east: int, north: int) -> BBox:
        return BBox(
            min_lon=LON + west * 0.0001 + 3e-5,
            min_lat=LAT - south * 0.0001 + 3e-5,
            max_lon=LON + east * 0.0001 - 3e-5,
            max_lat=LAT - north * 0.0001 - 3e-5,
        )

    inside = file_store._window(source, box(90, 70, 150, 30), clip=True)
    assert virtual == [False]
    rows, cols = inside.array.shape
    top, left = round((LAT - inside.transform.f) / 1e-4), round((inside.transform.c - LON) / 1e-4)
    np.testing.assert_array_equal(inside.array, band[top : top + rows, left : left + cols])
    assert (inside.array == -9999.0).any(), "ground nobody measured is still nobody's"

    past = file_store._window(source, box(280, 70, 320, 30), clip=False)
    assert virtual == [False, True]
    assert (past.array[:, -10:] == -9999.0).all()


# --- the database -----------------------------------------------------------------------


class _Rows(PostGISLayerStore):
    """The store with its server played by a frame, and every question kept."""

    def __init__(self, rows: gpd.GeoDataFrame) -> None:
        super().__init__(connection=None)
        self.rows, self.asked = rows, []  # type: ignore[var-annotated]

    def _intersecting(self, layer: str, geometry_wkt: str, *_: Any, **how: Any) -> Any:
        area = shapely.from_wkt(geometry_wkt)
        self.asked.append((area, bool(how.get("scattered"))))
        near = self.rows.intersects(area)
        if how.get("scattered"):  # what the index alone says: the boxes meet
            near = self.rows.intersects(shapely.union_all([p.envelope for p in _parts(area)]))
        return self.rows[near].reset_index(drop=True)


def _parts(area: Any) -> list[Any]:
    return list(getattr(area, "geoms", [area]))


def test_only_the_ground_not_held_is_asked_about_and_the_rows_are_the_same() -> None:
    rng = random.Random(6)
    at = [(LON + rng.uniform(-0.02, 1.02), LAT + rng.uniform(-0.03, 0.03)) for _ in range(3000)]
    rows = gpd.GeoDataFrame(
        {"way_id": range(3000)},
        geometry=[
            shapely.LineString([(x, y), (x + rng.uniform(-0.01, 0.01), y + 0.004)]) for x, y in at
        ],
        crs="EPSG:4326",
    )
    held = shapely.box(LON, LAT - 0.01, LON + 1.0, LAT + 0.01)
    area = held.union(shapely.Point(LON + 0.4, LAT + 0.012).buffer(0.008))
    store = _Rows(rows)

    found = store.fetch("ways", area, held=held)

    expected = rows[rows.intersects(area) & ~rows.intersects(held)]
    assert len(expected) > 3
    assert found["way_id"].tolist() == expected["way_id"].tolist()
    ((asked, scattered),) = store.asked
    assert scattered and asked.area < 0.02 * area.area

    # Mostly new ground, or no ground held: one plain question about all of it.
    store.asked.clear()
    store.fetch("ways", area)
    store.fetch("ways", area, held=shapely.box(LON, LAT - 0.01, LON + 0.2, LAT + 0.01))
    assert [(a.equals(area), pieces) for a, pieces in store.asked] == [(True, False)] * 2


@pytest.mark.parametrize("scattered", [False, True])
def test_where_a_piece_of_the_missing_ground_is_lost_all_of_it_is_asked_about(
    monkeypatch: pytest.MonkeyPatch, scattered: bool
) -> None:
    """GEOS leaves parts out of a buffer and does not say so. The rows there would be missed for the
    whole plan, because the ground is then held as read."""
    held = shapely.box(LON, LAT - 0.01, LON + 1.0, LAT + 0.01)
    bulges = [shapely.Point(LON + x, LAT + 0.012).buffer(0.004) for x in (0.3, 0.7)]
    area = shapely.union_all([held, *bulges])
    rows = gpd.GeoDataFrame(
        {"way_id": [1, 2]},
        geometry=[shapely.Point(LON + x, LAT + 0.014) for x in (0.3, 0.7)],
        crs="EPSG:4326",
    )
    whole = shapely.buffer
    monkeypatch.setattr(postgis.shapely, "buffer", lambda *a, **k: _parts(whole(*a, **k))[0])
    store = _Rows(rows)

    found = store.fetch("ways", area, held=held, scattered=scattered)

    assert found["way_id"].tolist() == [1, 2]
    assert [(asked.equals(area), pieces) for asked, pieces in store.asked] == [(True, False)]


def test_a_scattered_question_goes_to_the_index_piece_by_piece(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said: list[str] = []

    class _Cursor:
        description = ()

        def __enter__(self) -> _Cursor:
            return self

        def __exit__(self, *_: Any) -> None: ...

        def execute(self, sql: str, _params: Any = None) -> None:
            said.append(sql)

        def fetchall(self) -> list[Any]:
            return []

    store = PostGISLayerStore(connection=type("C", (), {"cursor": lambda _self: _Cursor()})())
    monkeypatch.setattr(store, "_require_table", lambda _layer: "osm.ways")
    monkeypatch.setattr(store, "_columns", lambda _table: ["way_id", postgis.GEOM_COLUMN])
    monkeypatch.setattr(store, "_exists", lambda _table: False)
    monkeypatch.setattr(postgis, "_to_geodataframe", lambda *_a, **_k: None)
    store._intersecting("ways", "POINT(0 0)", spread=False, scattered=True)
    store._intersecting("ways", "POINT(0 0)", spread=False)
    assert "ST_Subdivide" in said[0] and "&&" in said[0]
    assert "ST_Subdivide" not in said[1] and "ST_Intersects" in said[1]


# --- what an earlier pass said ----------------------------------------------------------


AS_OF = datetime(2026, 3, 1, 6, 0)


def _flag(source: str, code: str = "closure_nearby") -> Flag:
    return Flag(
        scorer="closures",
        segment_id="s00001",
        reason_code=code,
        kind=FlagKind.SOFT,
        tier=Tier.COMFORT,
        severity=0.5,
        sources=(source,),
        ground_m=((250.0, 400.0),),
    )


def _said(checked: bool, where: str) -> CoverageEntry:
    return CoverageEntry(
        source="closures",
        kind="closures",
        checked=checked,
        jurisdiction=where,
        reason="r",
        answered=(where,) if checked else (),
    )


def _result(flags: list[Flag], *entries: CoverageEntry) -> ScorerResult:
    here = [SegmentMeasurement(segment_id="s00001")]
    return ScorerResult(name="closures", flags=flags, measurements=here, coverage=[*entries])


CITY, COUNTY = _said(True, "city"), _said(True, "county")
WAS = _result([_flag("city"), _flag("county")], CITY, COUNTY)
#: The county was asked, and had nothing shut. That it has not been asked again is still said.
CITY_ALONE = _result([_flag("city")], CITY, COUNTY)
#: The old answer, the new one, and whether the old one has to be opened for it.
AGAIN = {
    "both answered and it is still shut": (WAS, _result([_flag("city")], CITY, COUNTY), False),
    "both answered and it is open": (WAS, _result([], CITY, COUNTY), False),
    "one went quiet": (WAS, _result([_flag("city")], CITY, _said(False, "county")), True),
    "one with nothing to say went quiet": (
        CITY_ALONE,
        _result([], CITY, _said(False, "county")),
        True,
    ),
    "nobody answered": (WAS, unavailable("closures", "no network"), True),
    "both answered, and not of the ground it is on": (
        WAS,
        _result([], CITY, COUNTY).model_copy(update={"unread_m": {"closures": [(250.0, 400.0)]}}),
        True,
    ),
}


def test_a_flag_from_somebody_not_heard_now_is_still_waited_for() -> None:
    """On a line that has moved, where a source nobody names is no silence of its own."""
    now = _result([_flag("county")], CITY)
    about: dict[str, Any] = {"segments": [], "etas": [AS_OF], "unmoved": False}
    assert not nothing_kept(CITY_ALONE, [], now, **about)
    old = CITY_ALONE.model_copy(update={"flags": []})
    route: Any = None
    out = keep(CITY_ALONE, old, now, as_of=AS_OF, route=route, **about)
    assert [entry.heard for entry in out.unrenewed] == [("county",)]


@pytest.mark.parametrize("case", AGAIN)
def test_an_old_answer_is_carried_over_only_when_some_of_it_might_stand(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    was, now, opened = AGAIN[case]
    route = Route(
        id="r",
        points=[RoutePoint(lat=LAT, lon=LON + i * 0.00058, cum_dist_m=i * 50.0) for i in range(41)],
    )
    segments = segment_route(route)
    monkeypatch.setattr(
        registry,
        "load_scorer",
        lambda path: (
            lambda *_: (
                now if path == registry.SCORERS["closures"] else unavailable("x", "nothing here")
            )
        ),
    )
    carried: list[str] = []
    carry = registry.carry
    monkeypatch.setattr(
        registry, "carry", lambda old, *a: (carried.append(old.name), carry(old, *a))[1]
    )

    def scored() -> Any:
        with SqliteCache() as cache:
            context = ScorerContext(
                layers=FileLayerStore(tmp_path),
                rasters=FileRasterStore(tmp_path),
                cache=cache,
                clock=FrozenClock(AS_OF),
                coverage=CoverageManifest(),
                profile=PreferenceProfile(),
                budget=Budget(),
            )
            results = registry.run_scorers(
                route,
                segments,
                context,
                [AS_OF + timedelta(seconds=15 * i) for i in range(41)],
                carried=[was],
                carried_as_of=AS_OF,
                carried_route=route,
                carried_segments=segments,
            )
        return next(r for r in results if r.name == "closures")

    short = scored()
    assert carried == (["closures"] if opened else [])
    monkeypatch.setattr(registry, "nothing_kept", lambda *_a, **_k: False)
    assert short.model_dump() == scored().model_dump()


# --- what a pass asks of its line (ADR 0129) ----------------------------------------------


def test_what_a_line_does_not_go_near_is_left_out_and_nothing_it_does() -> None:
    line, rng = RouteFrame(_winding(200, seed=9)), random.Random(5)
    lat, lon = zip(*[(p.lat, p.lon) for p in _winding(200, seed=9).points], strict=True)
    places = [
        shapely.Point(
            rng.uniform(min(lon) - 0.02, max(lon) + 0.02),
            rng.uniform(min(lat) - 0.02, max(lat) + 0.02),
        )
        for _ in range(600)
    ]
    for within in (15.0, 30.0, 400.0):
        near = line.goes_near([*places, None, shapely.Point()], within)
        met = [bool(line.passes(p.x, p.y, within)) for p in places]
        gone_by = [bool(line.going_by(p.x, p.y, within)) for p in places]
        assert not near[-2:].any(), "a row with no place is near nothing"
        assert not any(m and not n for m, n in zip(met, near, strict=False))
        assert not any(g and not n for g, n in zip(gone_by, near, strict=False))
        assert any(met) and near.sum() < len(places)


def test_a_line_is_asked_a_thing_once_a_pass_and_no_other_line_is_answered_for_it() -> None:
    ctx = ScorerContext(
        layers=FileLayerStore(Path("nowhere")),
        rasters=FileRasterStore(Path("nowhere")),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(datetime(2026, 8, 10)),
        coverage=CoverageManifest(),
        profile=PreferenceProfile(),
    )
    one, other = _winding(20), _winding(20)
    asked: list[int] = []

    def work() -> int:
        asked.append(len(asked))
        return asked[-1]

    assert [once_a_pass(ctx, one, "q", work) for _ in range(2)] == [0, 1], "no pass is on"
    ctx.worked_out = WorkedOut(one)
    assert [once_a_pass(ctx, one, "q", work) for _ in range(3)] == [2, 2, 2]
    assert once_a_pass(ctx, one, "another", work) == 3
    assert once_a_pass(ctx, other, "q", work) == 4, "as like it as it is, it is not that line"


class _Hills:
    """A raster store with one model in it, that counts its readings."""

    def __init__(self, box: BBox) -> None:
        from rasterio.transform import from_origin

        rng = np.random.default_rng(3)
        self.array = rng.uniform(200, 300, (3000, 3000)).astype("float32")
        self.array[::7, ::5] = -9999.0
        self.at = from_origin(box.min_lon - 0.05, box.max_lat + 0.05, 1 / 10800, 1 / 10800)
        self.read = 0

    def read_window_meta(self, layer: str, bbox: BBox) -> Any:
        from longrun.core.data.base import RasterWindow

        self.read += 1
        return RasterWindow(
            array=self.array, transform=self.at, crs=None, nodata=-9999.0, res_m=10.0
        )


def test_the_heights_of_a_way_round_come_from_the_ground_already_read() -> None:
    from longrun.core.geo import dem
    from longrun.core.geo.projections import bbox_of

    line = _winding(300, seed=8)
    box = bbox_of(line)
    inner = [
        i
        for i, p in enumerate(line.points)
        if box.min_lat + 2e-4 < p.lat < box.max_lat - 2e-4
        and box.min_lon + 2e-4 < p.lon < box.max_lon - 2e-4
    ][100:120]
    moved = [
        p.model_copy(update={"lat": p.lat + 1e-4, "lon": p.lon - 1e-4}) if i in inner else p
        for i, p in enumerate(line.points)
    ]
    way = Route(id="way", points=moved)
    assert bbox_of(way) == box
    hills = _Hills(box)
    first, second = (dem.sample_elevation(each, hills) for each in (line, way))
    assert hills.read == 1
    assert (first, second) == tuple(
        dem.sample_elevation(each, _Hills(box))
        for each in (line, way)  # type: ignore[arg-type]
    )
    assert None in first and first != second

    far = Route(id="far", points=[p.model_copy(update={"lat": p.lat + 0.03}) for p in line.points])
    assert dem.sample_elevation(far, hills) == dem.sample_elevation(far, _Hills(box))
    assert hills.read == 2, "another box is another reading"


def test_a_car_park_is_as_far_from_a_road_as_the_nearest_of_them_all() -> None:
    from longrun.core.scorers import crew_points

    rng, route = random.Random(12), _winding(60, seed=3)
    line = RouteFrame(route)

    def somewhere() -> tuple[float, float]:
        return LON + rng.uniform(-0.012, 0.012), LAT + rng.uniform(-0.012, 0.012)

    ways = gpd.GeoDataFrame(
        {"highway": [rng.choice(["residential", "footway"]) for _ in range(120)]},
        geometry=[
            shapely.LineString([(x, y), (x + rng.uniform(0, 0.002), y + rng.uniform(0, 0.002))])
            for x, y in (somewhere() for _ in range(120))
        ],
        crs="EPSG:4326",
    )

    class Layers:
        def ways_in_corridor(self, corridor: Any) -> Any:
            return ways

    class Ctx:
        layers = Layers()

    places = [shapely.Point(*somewhere()) for _ in range(80)]
    found = crew_points._drivable(route, Ctx(), line, places)  # type: ignore[arg-type]
    assert found is not None
    roads = [line.local(g) for g in ways.geometry[ways.highway == "residential"]]
    for place, away in zip(places, found, strict=True):
        nearest = min(line.local(place).distance(road) for road in roads)
        if nearest <= crew_points.ROAD_REACH_M:
            assert away == pytest.approx(nearest, abs=1e-6)
        else:
            assert away > crew_points.ROAD_REACH_M
    ways["highway"] = "footway"
    assert crew_points._drivable(route, Ctx(), line, places) is None  # type: ignore[arg-type]


@pytest.mark.parametrize("seed", range(6))
def test_the_way_out_is_the_one_all_the_roads_have_and_few_are_read(seed: int) -> None:
    """As if the widest strip had been read for every segment, as it was for one with none."""
    rng = random.Random(seed)
    points = [
        RoutePoint(lat=LAT, lon=LON + i * 200 / 86_400, cum_dist_m=200.0 * i) for i in range(200)
    ]
    route = Route(id="straight", points=points)
    line = RouteFrame(route)
    crs = local_crs(route)
    # Streets thick at one end of the line, a few beside the middle, and none by the other end.
    starts = [(rng.uniform(0, 12), rng.uniform(-0.5, 0.5)) for _ in range(60)]
    starts += [(rng.uniform(12, 25), rng.uniform(-7, 7)) for _ in range(12)]
    at = [(LON + 1000 * x / 86_400, LAT + 1000 * y / 111_195) for x, y in starts]
    ways = gpd.GeoDataFrame(
        {
            "way_id": range(len(at)),
            "highway": [rng.choice(("residential", "service", "motorway", "path")) for _ in at],
            "name": [f"way {i}" for i in range(len(at))],
        },
        geometry=[shapely.LineString([(x, y), (x + 0.001, y + 0.001)]) for x, y in at],
        crs="EPSG:4326",
    )
    read: list[float] = []

    class Layers:
        def ways_in_corridor(self, corridor: Any) -> Any:
            strip = corridor_polygon(corridor)
            read.append(strip.area)
            return ways[ways.intersects(strip)]

    class Ctx:
        layers = Layers()

    places = list(range(200))
    middles = [shapely.Point(*xy) for xy in line.xy]
    ok, found = bailouts._ways_out(route, Ctx(), crs, places, middles)  # type: ignore[arg-type]
    asked, read[:] = list(read), []
    expected = [bailouts._WayOut()] * len(places)
    assert ok and bailouts._look(
        route,
        Ctx(),  # type: ignore[arg-type]
        crs,
        bailouts.SEARCH_BUFFER_M,
        places,
        middles,
        expected,
    )

    def said(one: Any) -> Any:
        best = one.pickup
        return one.road_m, best and (best.distance_m, best.plausibility, best.label)

    assert [said(one) for one in found] == [said(one) for one in expected]
    assert max(one.pickup.distance_m for one in found if one.pickup) > bailouts.SEARCH_BUFFER_M
    assert min(one.pickup.distance_m for one in found if one.pickup) < 400
    assert len(asked) > 2


def test_ways_that_are_lost_midway_are_not_said_to_have_been_read() -> None:
    route = _winding(50)
    answers = [gpd.GeoDataFrame({"highway": []}, geometry=[], crs="EPSG:4326")]

    class Layers:
        def ways_in_corridor(self, corridor: Any) -> Any:
            if not answers:
                raise LayerNotFound("the database stopped answering")
            return answers.pop()

    class Ctx:
        layers = Layers()

    middles = [shapely.Point(*xy) for xy in RouteFrame(route).xy]
    places = list(range(len(middles)))
    ok, found = bailouts._ways_out(route, Ctx(), local_crs(route), places, middles)  # type: ignore[arg-type]
    assert not ok and set(found) == {bailouts._WayOut()}
