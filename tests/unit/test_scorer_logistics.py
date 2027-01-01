"""`crew_points` and `start_time_optimizer` (scope 7.7).

The two scorers that do not describe a segment. `crew_points` describes places beside the
route and `start_time_optimizer` describes the whole route at a dozen different hours, so
both put something other than an `s00007` in `segment_id` — following the precedent
`ROUTE_SUMMARY_ID` set, and with the same obligation: **the ids have to be unique and
stable**, because a duplicate is a measurement silently overwritten in the sheet and in
the golden content hash.

The sweep's cost is the other thing worth pinning. Risk R5 named this scorer as the one
that could break the ~3-minute budget, and the reason it does not is ADR 0003's choice of
a full horizon profile over a single ray: the skyline does not change when you leave an
hour later. `test_the_sweep_builds_the_horizons_once` is what holds that.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any

import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import LineString, Point

from longrun.core.data.cache import CacheMiss, SqliteCache
from longrun.core.data.file_store import LayerNotFound
from longrun.core.models.context import Budget, BudgetExceeded, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.profile import PreferenceProfile
from longrun.core.models.request import TimeWindow
from longrun.core.scorers import crew_points as crew
from longrun.core.scorers import start_time_optimizer as sweep
from longrun.core.scorers._common import ROUTE_SUMMARY_ID

LAT, LON, STEP = 37.7955, -122.4000, 0.0005
START = datetime(2026, 9, 12, 12, 0)


def _route(points: int = 21) -> Route:
    return Route(
        id="r",
        points=[
            RoutePoint(lat=LAT, lon=LON + i * STEP, cum_dist_m=i * 44.0, ele_m=10.0)
            for i in range(points)
        ],
    )


def _segments(route: Route) -> list[Any]:
    from longrun.core.geo.segments import segment_route

    return segment_route(route, way_ids=[1] * len(route.points))


def _etas(route: Route) -> list[datetime]:
    return [START + timedelta(seconds=i * 30) for i in range(len(route.points))]


class _Layers:
    def __init__(self, *, vintage: str | None = None, **frames: Any) -> None:
        self._frames = frames
        self._vintage = vintage

    def _get(self, layer: str) -> Any:
        if layer not in self._frames:
            raise LayerNotFound(f"no {layer!r} layer")
        return self._frames[layer]

    def ways_in_corridor(self, corridor: Any) -> Any:
        return self._get("ways")

    def points_in_corridor(self, corridor: Any, kinds: list[str], layer: str = "amenities") -> Any:
        return self._get(layer)

    def polygons_intersecting(self, corridor: Any, layer: str) -> Any:
        return self._get(layer)

    def lines_crossing(self, route: Any, layer: str) -> Any:
        return self._get(layer)

    def has_layer(self, layer: str) -> bool:
        return layer in self._frames

    def is_loaded(self, layer: str) -> bool:
        return self._vintage is not None

    def vintage(self, layer: str) -> str | None:
        return self._vintage


class _Rasters:
    """A store with nothing in it, satisfying the whole `RasterStore` protocol.

    `read_window_meta` is separate from `read_window` because "no canopy layer", "the
    canopy read failed" and "canopy has no coverage here" are three different scope 3.6
    claims, and a stub that answers only `read_window` collapses them back into an
    AttributeError halfway down the DSM builder.
    """

    def has_layer(self, name: str) -> bool:
        return False

    def read_window(self, *args: Any, **kwargs: Any) -> None:
        return None

    def read_window_meta(self, *args: Any, **kwargs: Any) -> None:
        return None


def _ctx(layers: Any, start_window: TimeWindow | None = None) -> ScorerContext:
    return ScorerContext(
        layers=layers,
        rasters=_Rasters(),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(START),
        coverage=CoverageManifest(),
        profile=PreferenceProfile(),
        budget=Budget(),
        utc_offset_hours=-7.0,
        start_window=start_window,
    )


def _frame(records: list[dict], geometries: list[Any]) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(records, geometry=geometries, crs="EPSG:4326")


def _road() -> gpd.GeoDataFrame:
    return _frame(
        [{"way_id": 1, "highway": "residential"}],
        [LineString([(LON, LAT + 0.0003), (LON + 0.02, LAT + 0.0003)])],
    )


def _run_crew(layers: Any) -> Any:
    route = _route()
    return crew.crew_points(route, _segments(route), _ctx(layers), _etas(route))


def _summary(result: Any) -> dict[str, Any]:
    return next(m for m in result.measurements if m.segment_id == ROUTE_SUMMARY_ID).values


# --- crew points ------------------------------------------------------------


def test_crew_points_is_unavailable_with_no_amenities_layer() -> None:
    result = _run_crew(_Layers())
    assert not result.coverage[0].checked


def test_a_car_park_beside_a_road_is_a_meet_point() -> None:
    parking = _frame(
        [{"kind": "parking", "name": "Trailhead"}], [Point(LON + 5 * STEP, LAT + 0.0002)]
    )
    result = _run_crew(_Layers(amenities=parking, ways=_road()))
    assert _summary(result)["meet_points"] == 1
    row = next(m for m in result.measurements if m.segment_id.startswith(crew.MEET_PREFIX))
    assert row.values["name"] == "Trailhead"
    assert row.values["runner_eta"] is not None


def test_a_car_park_with_no_road_near_it_is_not_a_meet_point() -> None:
    """OSM has plenty of mapped parking an ordinary car cannot reach, and putting a crew on
    one is worse than telling them there is nowhere to wait."""
    parking = _frame([{"kind": "parking"}], [Point(LON + 5 * STEP, LAT + 0.0002)])
    far_road = _frame(
        [{"way_id": 1, "highway": "residential"}],
        [LineString([(LON, LAT + 0.02), (LON + 0.02, LAT + 0.02)])],
    )
    assert _summary(_run_crew(_Layers(amenities=parking, ways=far_road)))["meet_points"] == 0


def test_a_private_car_park_is_not_a_meet_point() -> None:
    assert not crew.is_parking({"kind": "parking", "access": "private"})
    assert not crew.is_parking({"kind": "parking", "access": "customers"})
    assert crew.is_parking({"kind": "parking"})


def test_meet_point_ids_are_unique_when_several_project_to_the_same_distance() -> None:
    """The bug the first real corridor produced: three car parks beside a city start all
    project to 0.0 km along the route, and an id built from the distance was `meet@0.0km`
    three times - two measurements silently lost."""
    parking = _frame(
        [{"kind": "parking", "name": f"P{i}"} for i in range(3)],
        [Point(LON - 0.0002, LAT + 0.0001 * i) for i in range(3)],
    )
    result = _run_crew(_Layers(amenities=parking, ways=_road()))
    ids = [m.segment_id for m in result.measurements]
    assert len(ids) == len(set(ids)), ids


def test_meet_point_order_is_stable_across_runs() -> None:
    """A golden diff is only reviewable if the ids do not shuffle between runs."""
    parking = _frame(
        [{"kind": "parking", "name": f"P{i}"} for i in range(3)],
        [Point(LON - 0.0002, LAT + 0.0001 * i) for i in range(3)],
    )
    first = [m.segment_id for m in _run_crew(_Layers(amenities=parking, ways=_road())).measurements]
    second = [
        m.segment_id for m in _run_crew(_Layers(amenities=parking, ways=_road())).measurements
    ]
    assert first == second


def test_one_car_park_a_stretch_is_offered_and_the_gap_is_over_all_of_them() -> None:
    """82 km past 5,996 car parks was a tour of 5,996 stops and a course as long."""
    names = [None, "Oak Street Lot", "Library Garage"]
    parking = _frame(
        [{"kind": "parking", "name": name} for name in names],
        [
            Point(LON + 5 * STEP, LAT + 0.0001),
            Point(LON + 5 * STEP, LAT + 0.0009),
            Point(LON + 5 * STEP, LAT + 0.0005),
        ],
    )
    result = _run_crew(_Layers(amenities=parking, ways=_road()))
    # One a driver can look up, though an unnamed one is nearer; then the nearest of those.
    assert [w.label for w in result.waypoints] == ["Library Garage"]
    assert _summary(result)["meet_points"] == 1
    assert _summary(result)["car_parks_in_reach"] == 3


def test_drive_time_is_reported_as_unknown_on_every_run() -> None:
    """Scope 7.7 asks for drive time and repair mode has no router. A crew table with a
    made-up drive time is worse than one that says the drive was not computed."""
    parking = _frame([{"kind": "parking"}], [Point(LON + 5 * STEP, LAT + 0.0002)])
    result = _run_crew(_Layers(amenities=parking, ways=_road()))
    entry = next(c for c in result.coverage if c.source == "router")
    assert not entry.checked
    assert "no router" in (entry.reason or "")


def test_road_access_unchecked_lowers_confidence_rather_than_dropping_the_point() -> None:
    parking = _frame([{"kind": "parking"}], [Point(LON + 5 * STEP, LAT + 0.0002)])
    result = _run_crew(_Layers(amenities=parking))
    rows = [m for m in result.measurements if m.segment_id.startswith(crew.MEET_PREFIX)]
    assert rows and all(m.confidence == crew.NO_ROADS_CONFIDENCE for m in rows)
    assert _summary(result)["road_access_checked"] is False


def test_a_route_with_no_parking_is_not_flagged() -> None:
    """Most runs are unsupported. Flagging every one of them for having no crew parking
    would put a soft finding on the whole system."""
    result = _run_crew(_Layers(amenities=_frame([], []), ways=_road()))
    assert not result.flags


# --- the start-time sweep ---------------------------------------------------


def _fake_horizons() -> Any:
    """A stand-in skyline, so a sweep test measures the sweep and not the ray-caster."""

    class _Coverage:
        answered = True

        @staticmethod
        def entries() -> list[Any]:
            return []

    class _Horizons:
        horizons = np.zeros((21, 8))
        svf = np.ones(21)
        uncast = np.zeros(21, dtype=bool)
        coverage = _Coverage()

    def build(route: Any, ctx: Any) -> Any:
        return _Horizons()

    return build


def test_the_window_stays_on_the_calendar_day() -> None:
    """A forecast is fetched per day; a candidate that crossed midnight would compare one
    day's weather against another's without saying so."""
    late = datetime(2026, 9, 12, 23, 0)
    starts = sweep.candidate_starts(late)
    assert all(s.date() == late.date() for s in starts)
    assert late in starts


def test_the_window_is_symmetric_around_the_request_when_the_day_allows() -> None:
    starts = sweep.candidate_starts(datetime(2026, 9, 12, 12, 0))
    assert len(starts) == int(2 * sweep.WINDOW_HOURS * 60 / sweep.STEP_MINUTES) + 1
    assert starts[0].hour == 9
    assert starts[-1].hour == 15


def test_a_zero_window_is_the_requested_start_alone() -> None:
    assert sweep.candidate_starts(START, window_hours=0.0) == [START]


# --- M11.6: the request's own window, when it gave one -----------------------


def test_a_supplied_window_is_swept_end_to_end_and_never_outside_itself() -> None:
    """A recommendation to start at 05:30 is worth nothing to somebody who said they
    cannot leave before seven, so the sweep must not reach outside what it was given."""
    window = TimeWindow(earliest=time(7), latest=time(10))
    starts = sweep.candidate_starts(START, window=window)

    assert starts[0].time() == time(7)
    assert starts[-1].time() == time(10)
    assert all(window.earliest <= s.time() <= window.latest for s in starts)
    assert len(starts) == 7, "three hours at half-hour steps, both ends included"


def test_the_latest_time_a_runner_named_is_always_a_candidate() -> None:
    """Even when it does not land on a step. It is a time they said they could leave, and
    a sweep that quietly stopped twenty minutes short of it would answer a question nobody
    asked."""
    starts = sweep.candidate_starts(START, window=TimeWindow(earliest=time(7), latest=time(8, 10)))
    assert starts[-1].time() == time(8, 10)


def test_a_window_past_midnight_is_swept_through_it_from_either_side() -> None:
    """Swept again from the 00:30 it was settled on, it is the same night and not the next."""
    night = TimeWindow(earliest=time(22), latest=time(2))
    starts = sweep.candidate_starts(datetime(2026, 9, 12, 22), window=night)
    assert starts[0] == datetime(2026, 9, 12, 22)
    assert starts[-1] == datetime(2026, 9, 13, 2)
    assert len(starts) == 9
    assert sweep.candidate_starts(datetime(2026, 9, 13, 0, 30), window=night) == starts


def test_a_supplied_window_replaces_the_default_span_rather_than_adding_to_it() -> None:
    """The two are different questions. Without a window the sweep asks "would earlier be
    better"; with one it asks "when, within the hours I can actually leave"."""
    default = sweep.candidate_starts(START)
    windowed = sweep.candidate_starts(START, window=TimeWindow(earliest=time(16), latest=time(18)))

    assert START in default and START not in windowed, "the requested hour is not added back"
    assert windowed[-1].time() == time(18) and windowed[-1] not in default, (
        "and the window reaches well past where the default span stops"
    )


def test_the_sheet_is_told_which_window_was_actually_swept(monkeypatch: pytest.MonkeyPatch) -> None:
    """A summary printing `window_hours: 3.0` beside a 09:00-11:00 request would be
    describing a sweep nobody ran."""
    monkeypatch.setattr(sweep, "corridor_horizons", _fake_horizons())
    route = _route()
    window = TimeWindow(earliest=time(9), latest=time(11))
    result = sweep.start_time_optimizer(
        route, _segments(route), _ctx(_Layers(), start_window=window), _etas(route)
    )

    summary = _summary(result)
    assert summary["window_from"] == "request"
    assert summary["window_earliest"] == "09:00"
    assert summary["window_latest"] == "11:00"
    assert "window_hours" not in summary, "the default span was not what was swept"


def test_with_no_window_the_summary_is_exactly_the_keys_it_always_had(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A key added unconditionally moves `measurements_sha256` on every golden route.

    M11.6 added three of them, `null` on a plan with no window, and the golden suite failed
    all six routes on a milestone that measured nothing new. The window keys are conditional
    for that reason, following the rule `expectation._summary` already states for waypoint
    kinds: "no key" and "zero" should read differently.
    """
    monkeypatch.setattr(sweep, "corridor_horizons", _fake_horizons())
    route = _route()
    result = sweep.start_time_optimizer(route, _segments(route), _ctx(_Layers()), _etas(route))

    summary = _summary(result)
    assert summary["window_hours"] == sweep.WINDOW_HOURS
    assert "window_from" not in summary
    assert "window_earliest" not in summary
    assert "window_latest" not in summary


def test_the_sweep_is_unavailable_without_a_surface_model() -> None:
    route = _route()
    result = sweep.start_time_optimizer(route, _segments(route), _ctx(_Layers()), _etas(route))
    assert not result.coverage[0].checked
    assert "surface model" in (result.coverage[0].reason or "")


def test_the_sweep_is_unavailable_without_etas() -> None:
    route = _route()
    result = sweep.start_time_optimizer(route, _segments(route), _ctx(_Layers()), None)
    assert not result.coverage[0].checked
    assert "pacing model" in (result.coverage[0].reason or "")


def test_the_sweep_builds_the_horizons_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The property that makes thirteen candidates cost what one does, and the one risk R5
    named this scorer for. ADR 0003 chose a horizon *profile* over a single ray partly
    because it is reusable across start times; if a refactor moved the call inside the
    loop, the sweep would cost thirteen ray-casts and nothing else would look different.
    """
    calls = {"n": 0}

    class _Horizons:
        horizons = np.zeros((21, 8))
        svf = np.ones(21)
        uncast = np.zeros(21, dtype=bool)

        class coverage:  # noqa: N801 - a stand-in for the real manifest
            @staticmethod
            def answered() -> bool:  # pragma: no cover - replaced below
                return True

            @staticmethod
            def entries() -> list[Any]:
                return []

    horizons = _Horizons()
    horizons.coverage.answered = True  # type: ignore[attr-defined]

    def fake(route: Any, ctx: Any) -> Any:
        calls["n"] += 1
        return horizons

    monkeypatch.setattr(sweep, "corridor_horizons", fake)
    route = _route()
    result = sweep.start_time_optimizer(route, _segments(route), _ctx(_Layers()), _etas(route))

    assert calls["n"] == 1, f"the sweep built the horizons {calls['n']} times"
    rows = [m for m in result.measurements if m.segment_id.startswith(sweep.CANDIDATE_PREFIX)]
    assert len(rows) == len(sweep.candidate_starts(START))


def test_every_candidate_gets_its_own_row_and_the_ids_are_unique(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_horizons(monkeypatch)
    route = _route()
    result = sweep.start_time_optimizer(route, _segments(route), _ctx(_Layers()), _etas(route))
    ids = [m.segment_id for m in result.measurements]
    assert len(ids) == len(set(ids)), ids


def test_a_later_start_in_the_afternoon_is_shadier(monkeypatch: pytest.MonkeyPatch) -> None:
    """The sweep has to actually vary with the hour, or it is a table of one number.

    A flat horizon and a midday start: the sun is highest at noon, so the clear-sky
    irradiance a candidate sees must fall away from it in both directions.
    """
    _patch_horizons(monkeypatch)
    route = _route()
    result = sweep.start_time_optimizer(route, _segments(route), _ctx(_Layers()), _etas(route))
    rows = {
        m.segment_id: m.values
        for m in result.measurements
        if m.segment_id.startswith(sweep.CANDIDATE_PREFIX)
    }
    noon = rows[f"{sweep.CANDIDATE_PREFIX}12:00"]["mean_clear_sky_w_m2"]
    evening = rows[f"{sweep.CANDIDATE_PREFIX}15:00"]["mean_clear_sky_w_m2"]
    morning = rows[f"{sweep.CANDIDATE_PREFIX}09:00"]["mean_clear_sky_w_m2"]
    assert noon > evening and noon > morning


def test_the_sweep_names_what_it_could_not_compare(monkeypatch: pytest.MonkeyPatch) -> None:
    """Five columns, five sources, and an absent one has to reach the manifest."""
    _patch_horizons(monkeypatch)
    route = _route()
    result = sweep.start_time_optimizer(route, _segments(route), _ctx(_Layers()), _etas(route))
    missing = {c.kind for c in result.coverage if not c.checked}
    assert {"start_time_services", "start_time_transit"} <= missing, missing


def _patch_horizons(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Coverage:
        answered = True

        @staticmethod
        def entries() -> list[Any]:
            return []

    class _Horizons:
        horizons = np.zeros((21, 8))
        svf = np.ones(21)
        uncast = np.zeros(21, dtype=bool)
        coverage = _Coverage()

    monkeypatch.setattr(sweep, "corridor_horizons", lambda route, ctx: _Horizons())


# --- cell coverage ----------------------------------------------------------


def _run_cell(layers: Any, points: int = 41) -> Any:
    from longrun.core.scorers import cell_coverage as cells

    route = _route(points)
    return cells.cell_coverage(route, _segments(route), _ctx(layers), _etas(route))


def test_cell_coverage_names_both_sources_when_neither_answers() -> None:
    """The download nobody has made and the map that did not answer are two things to fix,
    and the first is a browser errand rather than a credential (ADR 0076)."""
    result = _run_cell(_Layers())
    entry = result.coverage[0]
    assert not entry.checked
    assert "browser download" in (entry.reason or "")
    assert "not in the cassette" in (entry.reason or "")


def test_a_table_another_region_loaded_is_not_a_dead_zone_here() -> None:
    """The table exists in every region's database the moment one region loads a file. An
    empty answer with nothing recorded as loaded here used to read as dark end to end."""
    result = _run_cell(_Layers(cell_coverage=_frame([], [])), points=121)
    assert not result.flags and not result.coverage[0].checked


def test_a_route_inside_coverage_reports_no_gap() -> None:
    from shapely.geometry import box

    covered = _frame([{"provider": "Carrier A"}], [box(LON - 1, LAT - 1, LON + 1, LAT + 1)])
    result = _run_cell(_Layers(cell_coverage=covered))
    summary = _summary(result)
    assert summary["dark_fraction"] == 0.0
    assert summary["carriers"] == "Carrier A"
    assert not result.flags


def test_coverage_is_reported_as_a_claim_not_a_measurement() -> None:
    """Carrier self-report. A route inside a filed polygon has not been shown to have
    signal, so no measurement here may carry full confidence."""
    from shapely.geometry import box

    from longrun.core.scorers import cell_coverage as cells

    covered = _frame([{"provider": "A"}], [box(LON - 1, LAT - 1, LON + 1, LAT + 1)])
    result = _run_cell(_Layers(cell_coverage=covered))
    assert all(m.confidence == cells.SELF_REPORT_CONFIDENCE for m in result.measurements)
    assert any("filed by carriers" in (c.reason or "") for c in result.coverage)


def test_a_long_dark_stretch_is_flagged_and_a_short_one_is_not() -> None:
    """The route is 40 steps of ~44 m, so an uncovered half is ~880 m - well under the
    3 km threshold. A route with no coverage at all is 1.76 km and also under it, which is
    why the flag needs a route long enough to exceed the threshold to fire at all."""

    from longrun.core.scorers import cell_coverage as cells

    nothing = _frame([], [])
    short = _run_cell(_Layers(cell_coverage=nothing, vintage="fcc-bdc-2025-06-30"), points=21)
    assert _summary(short)["dark_fraction"] == 1.0
    assert not short.flags, "880 m is under the gap threshold"
    length = _route(21).length_m
    assert _summary(short)["longest_gap_m"] == pytest.approx(length, abs=1), "and is measured whole"

    long_route = _run_cell(_Layers(cell_coverage=nothing, vintage="fcc-bdc-2025-06-30"), points=121)
    assert long_route.flags
    assert {f.reason_code for f in long_route.flags} == {"no_signal_gap"}
    assert _summary(long_route)["longest_gap_m"] >= cells.GAP_FLAG_M


def test_a_gap_is_measured_across_segment_boundaries() -> None:
    """Two adjacent segments each half-dark are one gap, not two shorter ones - and
    measuring per segment would report two and flag neither."""
    from shapely.geometry import box

    from longrun.core.scorers import cell_coverage as cells

    # Covered only at the very start, so everything after it is one continuous dark run.
    covered = _frame([{"provider": "A"}], [box(LON - 0.001, LAT - 0.001, LON + 0.001, LAT + 0.001)])
    result = _run_cell(_Layers(cell_coverage=covered), points=121)
    gaps = [f for f in result.flags if f.reason_code == "no_signal_gap"]
    assert len(gaps) == 1, [f.detail for f in gaps]
    assert _summary(result)["longest_gap_m"] > cells.GAP_FLAG_M


def test_the_worst_of_the_national_carriers_is_known_only_where_all_three_were_read() -> None:
    """UScellular has no network in most cities, so the worst of all four is nearly every route."""
    from shapely.geometry import box

    here = box(LON - 1, LAT - 1, LON + 1, LAT + 1)
    start = box(LON - 0.001, LAT - 0.001, LON + 0.001, LAT + 0.001)
    filed = {"AT&T Mobility": here, "T-Mobile USA": here, "Verizon Wireless": here, "US": start}

    def worst(**changed: Any) -> Any:
        each = filed | changed
        frame = _frame([{"provider": carrier} for carrier in each], list(each.values()))
        return _summary(_run_cell(_Layers(cell_coverage=frame), points=121))["one_carrier_gap_m"]

    assert worst() == 0.0
    assert worst(**{"T-Mobile USA": start}) > 3000
    del filed["Verizon Wireless"]
    assert worst() is None


# --- drive times between meet points (scope 7.7) ----------------------------


class _Drives:
    """A router that knows the car profile, and one car park it cannot reach."""

    def __init__(self, unreachable: float | None = None, error: Exception | None = None) -> None:
        self.unreachable, self.error, self.asked = unreachable, error, []

    def drive_legs(self, waypoints: list[Any]) -> list[Any]:
        from longrun.core.routing.base import NoRouteError
        from longrun.core.routing.graphhopper import DriveLeg

        self.asked.append(len(waypoints))
        if self.error is not None:
            raise self.error
        if any(self.unreachable == p.lon for p in waypoints):
            raise NoRouteError(waypoints[0], waypoints[-1], detail="no connection")
        return [DriveLeg(seconds=240.0, metres=1800.0)] * (len(waypoints) - 1)


def _three_car_parks() -> tuple[_Layers, list[float]]:
    route = _route()
    points = [route.points[i] for i in (0, len(route.points) // 2, -1)]
    parks = [{"kind": "parking", "tags": {"amenity": "parking"}} for _ in points]
    frame = _frame(parks, [Point(p.lon, p.lat) for p in points])
    return _Layers(amenities=frame), [p.lon for p in points]


def _crew_with(router: Any) -> Any:
    layers, _ = _three_car_parks()
    route, ctx = _route(), _ctx(layers)
    ctx.router = router
    return crew.crew_points(route, _segments(route), ctx, _etas(route))


def _meets(result: Any) -> list[dict[str, Any]]:
    return [m.values for m in result.measurements if m.segment_id.startswith(crew.MEET_PREFIX)]


def _drive_coverage(result: Any) -> Any:
    return next(c for c in result.coverage if c.kind == "crew_drive_time")


def test_a_router_gives_the_drive_from_the_meet_point_before() -> None:
    router = _Drives()
    result = _crew_with(router)
    first, second, third = _meets(result)
    assert "drive_min" not in first, "nothing to drive from"
    assert (
        (second["drive_min"], second["drive_m"])
        == (4.0, 1800.0)
        == (
            third["drive_min"],
            third["drive_m"],
        )
    )
    assert router.asked == [3], "one request for the whole tour"
    assert "4 min drive from the last meet point" in result.waypoints[1].detail
    assert _drive_coverage(result).checked


def test_one_unreachable_car_park_costs_its_own_drives_and_no_others() -> None:
    _, lons = _three_car_parks()
    result = _crew_with(_Drives(unreachable=lons[2]))
    _, second, third = _meets(result)
    assert second["drive_min"] == 4.0 and "drive_min" not in third
    entry = _drive_coverage(result)
    assert not entry.checked and "1 of 2 gaps" in entry.reason


def test_a_router_that_is_down_and_no_router_are_different_reasons() -> None:
    from longrun.core.routing.base import RouterUnavailable

    down = _drive_coverage(_crew_with(_Drives(error=RouterUnavailable("no GraphHopper here"))))
    assert not down.checked and "no GraphHopper here" in down.reason
    none = _drive_coverage(_crew_with(None))
    assert not none.checked and "no router in repair mode" in none.reason


# --- the drives of a table that has no room for every point (ADR 0134) --------


def _many_car_parks(router: Any) -> tuple[Any, Any, Any]:
    """An 18 km run with a car park every kilometre, as a scoring pass leaves it."""
    from longrun.core.geo.gpx import normalize

    raw = [(LAT, LON + i * 0.00114, None) for i in range(181)]
    route = Route(id="long", points=normalize(raw))
    at = [Point(LON + i * 0.00114, LAT) for i in range(3, 180, 10)]
    parks = [{"kind": "parking", "tags": {"amenity": "parking"}} for _ in at]
    ctx = _ctx(_Layers(amenities=_frame(parks, at)))
    ctx.router = router
    return crew.crew_points(route, _segments(route), ctx, _etas(route)), route, ctx


def _table(result: Any, route: Any) -> str:
    from longrun.core.export.sheet_md import _logistics_section
    from longrun.core.models.plan import Plan

    plan = Plan.model_construct(results=[result], route=route, request=None, segments=[])
    return "\n".join(_logistics_section(plan))


def test_a_thinned_table_has_the_drive_between_the_points_it_shows() -> None:
    router = _Drives()
    result, route, ctx = _many_car_parks(router)
    assert len(_meets(result)) > crew.MEET_ROWS
    assert "Drive" not in _table(result, route), "past the points between is another drive"

    plans = CoverageManifest(entries=list(result.coverage))
    [again] = crew.with_shown_drives([result], route.length_m, ctx, plans)
    assert _drive_coverage(again).checked and plans.entries == result.coverage
    shown = crew.shown_of(again, route.length_m)
    assert router.asked == [len(_meets(result)), len(shown)], "one more request, for those shown"
    assert "| Drive |" in _table(again, route)
    assert _table(again, route).count("4 min") == len(shown) - 1
    assert "Drive is from the row above" in _table(again, route)


@pytest.mark.parametrize(
    ("error", "why"),
    [
        (CacheMiss("graphhopper.route", "k", "2026-03-15"), "this plan is offline"),
        (BudgetExceeded("external API budget exhausted (200 calls)"), "exhausted (200 calls)"),
    ],
)
def test_a_thinned_table_with_no_answer_says_why(error: Exception, why: str) -> None:
    """The column was gone without a word, and coverage said that the drives were read: an 80 km
    plan of Boston had spent its calls (ADR 0154)."""
    result, route, ctx = _many_car_parks(_Drives())
    ctx.router = _Drives(error=error)
    plans = CoverageManifest(entries=list(result.coverage))
    [again] = crew.with_shown_drives([result], route.length_m, ctx, plans)
    assert again.measurements == result.measurements
    [entry] = [each for each in plans.entries if each.kind == "crew_drive_time"]
    assert entry == _drive_coverage(again) and not entry.checked and why in entry.reason
    table = _table(again, route)
    assert "| Drive |" not in table and f"No drive times: {entry.reason}." in table
    assert len(ctx.router.asked) <= crew.MEET_ROWS


def test_a_table_says_why_a_drive_is_missing_and_not_where_none_is() -> None:
    from longrun.core.routing.base import RouterUnavailable

    _, lons = _three_car_parks()
    assert "No drive time" not in _table(_crew_with(_Drives()), _route())
    some = _table(_crew_with(_Drives(unreachable=lons[2])), _route())
    assert (
        "| Drive |" in some
        and "No drive time where there is a dash below the first row: a drive was found" in some
    )
    down = _table(_crew_with(_Drives(error=RouterUnavailable("no GraphHopper here"))), _route())
    assert "No drive times: " in down and "no GraphHopper here" in down
    assert "No drive times: no router" in _table(_crew_with(None), _route())
    # A plan stored before the reason was kept says that the drives were read.
    old, route, _ = _many_car_parks(_Drives())
    assert "No drive times: this plan did not record why." in _table(old, route)


def test_a_short_table_asks_for_nothing_more() -> None:
    router = _Drives()
    result = _crew_with(router)
    ctx = _ctx(_three_car_parks()[0])
    ctx.router = router
    plans = CoverageManifest(entries=list(result.coverage))
    assert crew.with_shown_drives([result], _route().length_m, ctx, plans) == [result]
    assert router.asked == [3]
