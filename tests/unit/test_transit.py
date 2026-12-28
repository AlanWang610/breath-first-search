"""GTFS summarising, and the two scorers that read it (scope 7.7).

Three layers, tested where each actually decides something.

`core.data.gtfs` collapses a feed into one row per stop, and the decisions worth pinning
are the ones that would silently over-claim: what counts as a weekday, what happens to a
departure at 25:10, and what a stop with no readable calendar becomes.

`transit` and `bailouts` both turn that summary into "is this stop any use at this
moment", and the case that matters in both is the **third** answer — a feed that cannot
say. Reporting an unreadable calendar as "not served" tells a runner to arrange a lift
they may not need; reporting it as served tells them not to.

The feed here is built with `zipfile` in a tmpdir, so this runs in CI with no network and
no `ingest` extra: GTFS is CSV in a zip and the standard library reads both.
"""

from __future__ import annotations

import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Point

from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.gtfs import (
    BOARDABLE_LOCATION_TYPES,
    parse_time,
    summaries_to_frame,
    summarise_feed,
)
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.models.profile import PreferenceProfile
from longrun.core.routing.base import NoRouteError, RouterUnavailable
from longrun.core.routing.cached import CachedRouter
from longrun.core.scorers import bailouts as bailouts_mod
from longrun.core.scorers import transit as transit_mod
from longrun.core.scorers._common import ROUTE_SUMMARY_ID

LAT, LON, STEP = 37.7955, -122.4000, 0.0005

#: 2026-09-14 is a Monday, 2026-09-12 a Saturday, 2026-09-13 a Sunday.
MONDAY = datetime(2026, 9, 14, 9, 0)
SATURDAY = datetime(2026, 9, 12, 9, 0)
SUNDAY = datetime(2026, 9, 13, 9, 0)


def _feed(tmp_path: Path, **override: str) -> Path:
    """A one-route, two-stop feed, small enough to reason about entirely."""
    files = {
        "stops.txt": (
            "stop_id,stop_name,stop_lat,stop_lon,location_type\n"
            f"S1,Near Stop,{LAT},{LON},0\n"
            f"S2,Far Stop,{LAT + 0.05},{LON},0\n"
            f"STN,A Station,{LAT},{LON},1\n"
        ),
        "routes.txt": "route_id,route_short_name,route_type\nR1,Line 1,1\n",
        "trips.txt": "trip_id,route_id,service_id\nT1,R1,WEEK\nT2,R1,WEEK\nT3,R1,WEEK\n",
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday\n"
            "WEEK,1,1,1,1,1,0,0\n"
        ),
        # Every trip runs on to another stop, because a trip's last stop is where everyone
        # gets off and is not a departure (M26.15); T3 is the way back, so S2 boards too.
        "stop_times.txt": (
            "trip_id,stop_id,arrival_time,departure_time,stop_sequence\n"
            "T1,S1,06:00:00,06:00:00,1\n"
            "T1,S2,06:20:00,06:20:00,2\n"
            "T2,S1,25:10:00,25:10:00,1\n"
            "T2,S2,25:30:00,25:30:00,2\n"
            "T3,S2,07:00:00,07:00:00,1\n"
            "T3,S1,07:20:00,07:20:00,2\n"
        ),
    }
    files.update(override)
    path = tmp_path / "feed.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for member, body in files.items():
            archive.writestr(member, body)
    return path


# --- summarising ------------------------------------------------------------


def test_a_feed_becomes_one_row_per_boardable_stop(tmp_path: Path) -> None:
    """A `location_type=1` station is a parent whose platforms carry the times; counting it
    would put a phantom stop at the same coordinates as the real one."""
    summaries = {s.stop_id: s for s in summarise_feed(_feed(tmp_path), "t")}
    assert set(summaries) == {"S1", "S2"}
    assert "1" not in BOARDABLE_LOCATION_TYPES


def test_departures_are_counted_per_day_type(tmp_path: Path) -> None:
    summaries = {s.stop_id: s for s in summarise_feed(_feed(tmp_path), "t")}
    assert summaries["S1"].departures["weekday"] == 2
    assert summaries["S1"].departures.get("saturday", 0) == 0


def test_a_departure_after_midnight_keeps_its_hour(tmp_path: Path) -> None:
    """25:10 is the 01:10 service of the same service day. Wrapping it to 3,600 s would
    make it the *first* departure of the morning and shrink the span to nothing."""
    assert parse_time("25:10:00") == 25 * 3600 + 600
    summaries = {s.stop_id: s for s in summarise_feed(_feed(tmp_path), "t")}
    first, last = summaries["S1"].span["weekday"]
    assert first == 6 * 3600
    assert last == 25 * 3600 + 600


def test_a_stop_with_no_readable_calendar_is_dropped(tmp_path: Path) -> None:
    """Not summarised as never served: a confident zero from an unreadable feed is worse
    than an absent stop, because `bailouts` would count it as a checked non-exit."""
    path = _feed(tmp_path, **{"calendar.txt": "service_id,monday\n"})
    assert summarise_feed(path, "t") == []


# --- calendar_dates.txt (M16.4) ---------------------------------------------


def _dates_only_feed(tmp_path: Path, exceptions: str) -> Path:
    """A feed with **no `calendar.txt` at all**, which GTFS permits and the wild contains."""
    path = tmp_path / "dates-only.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("stops.txt", f"stop_id,stop_name,stop_lat,stop_lon\nS1,Stop,{LAT},{LON}\n")
        archive.writestr("routes.txt", "route_id,route_short_name,route_type\nR1,Line 1,3\n")
        archive.writestr("trips.txt", "trip_id,route_id,service_id\nT1,R1,HOL\n")
        archive.writestr("calendar_dates.txt", exceptions)
        archive.writestr(
            "stop_times.txt",
            "trip_id,stop_id,arrival_time,departure_time,stop_sequence\n"
            "T1,S1,06:00:00,06:00:00,1\n"
            "T1,X,06:20:00,06:20:00,2\n",
        )
    return path


def test_a_calendar_dates_only_feed_is_summarised_rather_than_dropped(tmp_path: Path) -> None:
    """The bug M16.4 fixed, and it was silent two layers below where it showed.

    `calendar.txt` is the optional file. Against a feed that enumerates its service days in
    `calendar_dates.txt` the old reader built an empty service map, so every stop's span
    stayed empty, `served` was False for all of them, and `summarise_feed` returned nothing
    at all - and `bailouts` then reported "no stop within reach" for a station with a bus.
    `in_service`'s tri-state cannot catch that, because a dropped stop is not an unknown one.
    """
    feed = _dates_only_feed(
        tmp_path,
        "service_id,date,exception_type\nHOL,20260914,1\nHOL,20260915,1\n",  # two weekdays
    )
    summaries = {s.stop_id: s for s in summarise_feed(feed, "t")}

    assert set(summaries) == {"S1"}, "the whole feed used to vanish here"
    assert summaries["S1"].departures["weekday"] == 1
    assert summaries["S1"].span["weekday"] == (6 * 3600, 6 * 3600)


def test_a_saturday_added_by_exception_is_a_saturday(tmp_path: Path) -> None:
    """The dates are resolved to the same three buckets `calendar.txt` names directly."""
    feed = _dates_only_feed(tmp_path, "service_id,date,exception_type\nHOL,20260912,1\n")
    summaries = {s.stop_id: s for s in summarise_feed(feed, "t")}
    assert summaries["S1"].departures["saturday"] == 1
    assert summaries["S1"].departures.get("weekday", 0) == 0


def test_a_removal_defines_no_service_on_its_own(tmp_path: Path) -> None:
    """A feed of nothing but removals adds nothing,
    so the stop stays unreadable rather than becoming a confident zero."""
    feed = _dates_only_feed(tmp_path, "service_id,date,exception_type\nHOL,20260914,2\n")
    assert summarise_feed(feed, "t") == []


def test_an_added_date_does_not_widen_a_service_the_calendar_describes(tmp_path: Path) -> None:
    """The asymmetry, and the over-claim it prevents.

    One added Saturday for a street fair must not make a weekday-only line report hundreds
    of Saturday departures - a runner finishing on an ordinary Saturday would be told the
    stop is served, which is the exact failure the per-day-type schema exists to avoid.
    """
    path = _feed(
        tmp_path,
        **{"calendar_dates.txt": "service_id,date,exception_type\nWEEK,20260912,1\n"},
    )
    summaries = {s.stop_id: s for s in summarise_feed(path, "t")}
    assert summaries["S1"].departures["weekday"] == 2
    assert summaries["S1"].departures.get("saturday", 0) == 0


def test_a_calendar_row_that_names_no_day_leaves_its_dates_to_say(tmp_path: Path) -> None:
    """C-TRAN writes seven zeros for every service and runs them all by date. The row was taken
    for a pattern, so the feed had 182,040 departures and not one stop, and a sheet sent a runner
    1.9 km past a stop 35 m away."""
    never = (
        "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday\nWEEK,0,0,0,0,0,0,0\n"
    )
    dates = "service_id,date,exception_type\nWEEK,20260914,1\nWEEK,20260912,1\n"
    path = _feed(tmp_path, **{"calendar.txt": never, "calendar_dates.txt": dates})
    summaries = {s.stop_id: s for s in summarise_feed(path, "t")}
    assert set(summaries) == {"S1", "S2"}
    assert summaries["S1"].departures["weekday"] == 2
    assert summaries["S1"].departures["saturday"] == 2
    assert summaries["S1"].departures.get("sunday", 0) == 0

    assert summarise_feed(_feed(tmp_path, **{"calendar.txt": never}), "t") == [], "and with none"


def _runs(first: date, last: date, days: str = "1111100") -> tuple[str, date | None, date | None]:
    return days, first, last


def _added(service: str, *days: date) -> dict[tuple[str, date], bool]:
    return {(service, day): True for day in days}


def test_a_holiday_with_a_service_of_its_own_says_nothing_of_an_ordinary_day() -> None:
    """New Year's Eve's runs into the small hours, and 205 of C-TRAN's stops were served at 01:30
    on any weekday; its Sunday service, run on Christmas, was weekday service too (results/92)."""
    from longrun.core.data.gtfs import service_day_types

    first = date(2026, 10, 1)
    days = [first + timedelta(days=n) for n in range(120)]
    eve, christmas = date(2026, 12, 31), date(2026, 12, 25)
    never = ("0000000", None, None)
    added = (
        _added("WEEK", *({d for d in days if d.weekday() < 5} - {eve, christmas}))
        | _added("SUN", *({d for d in days if d.weekday() == 6} | {christmas}))
        | _added("NYE", eve)
    )
    assert service_day_types({"NYE": never}, added) == {
        "WEEK": {"weekday"},
        "SUN": {"sunday"},
        "NYE": set(),
    }
    # What nothing else covers is still said: a feed with a service for each date, and one day's.
    each = {(f"{d}", d): True for d in days}
    assert all(service_day_types({}, each)[f"{d}"] for d in days)
    week = {"W": _runs(days[0], days[-1])}
    assert service_day_types(week, _added("FAIR", date(2026, 10, 3))) == {
        "W": {"weekday"},
        "FAIR": {"saturday"},
    }


def test_a_calendar_row_of_one_day_is_a_holiday_too() -> None:
    """VTA writes New Year's Eve as a `calendar.txt` row for Thursdays that starts and ends on it,
    and 91 stops were served at 00:20 on any weekday (results/90). Both files count alike."""
    from longrun.core.data.gtfs import service_day_types

    first, last, eve = date(2026, 10, 26), date(2027, 1, 10), date(2026, 12, 31)
    week = {"W": _runs(first, last)}
    assert service_day_types(week | {"NYE": _runs(eve, eve, "0001000")}, {}) == {
        "W": {"weekday"},
        "NYE": set(),
    }
    # A Friday service every week of it is on a fifth of the weekdays, and is an ordinary one.
    fridays = service_day_types(week | {"FRI": _runs(first, last, "0000100")}, {})
    assert fridays["FRI"] == {"weekday"}
    # The dates taken away count as well: all but one of those Fridays are cancelled.
    gone = {("FRI", first + timedelta(days=4 + 7 * n)): False for n in range(1, 11)}
    assert service_day_types(week | {"FRI": _runs(first, last, "0000100")}, gone)["FRI"] == set()
    # And the ones put in: a weekday line that runs on every Saturday of the calendar by date.
    saturdays = _added("W", *(first + timedelta(days=5 + 7 * n) for n in range(11)))
    assert service_day_types(week, saturdays)["W"] == {"weekday", "saturday"}


def test_a_calendar_to_2099_does_not_make_every_service_a_rare_one() -> None:
    from longrun.core.data.gtfs import service_day_types

    endless = {"W": _runs(date(2026, 1, 1), date(2099, 12, 31))}
    winter = {"WINTER": _runs(date(2026, 10, 1), date(2027, 1, 28))}
    assert service_day_types(endless | winter, {}) == {"W": {"weekday"}, "WINTER": {"weekday"}}


def test_a_service_whose_every_day_is_cancelled_is_no_service() -> None:
    from longrun.core.data.gtfs import service_day_types

    day = date(2026, 9, 14)
    assert service_day_types({"W": _runs(day, day)}, {("W", day): False}) == {}


def test_a_stop_only_a_holiday_calls_at_is_kept_with_no_ordinary_service(tmp_path: Path) -> None:
    """Its date's timetable has a departure there, and a plan finds a stop in this table."""
    path = _feed(
        tmp_path,
        **{
            "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
            "start_date,end_date\nWEEK,1,1,1,1,1,0,0,20261001,20270128\n"
            "NYE,0,0,0,1,0,0,0,20261231,20261231\n",
            "stops.txt": f"stop_id,stop_name,stop_lat,stop_lon\nS1,One,{LAT},{LON}\n"
            f"S9,Fireworks,{LAT},{LON}\nX,End,{LAT},{LON}\n",
            "trips.txt": "trip_id,route_id,service_id\nT1,R1,WEEK\nT9,R1,NYE\n",
            "stop_times.txt": "trip_id,stop_id,arrival_time,departure_time,stop_sequence\n"
            "T1,S1,06:00:00,06:00:00,1\nT1,X,06:20:00,06:20:00,2\n"
            "T9,S9,24:25:00,24:25:00,1\nT9,X,24:40:00,24:40:00,2\n",
        },
    )
    summaries = {s.stop_id: s for s in summarise_feed(path, "t")}
    assert set(summaries) == {"S1", "S9"}
    assert not summaries["S9"].departures and not summaries["S9"].span


def test_a_removal_does_not_narrow_a_day_type(tmp_path: Path) -> None:
    """A summary keyed on day type cannot say "not this one Tuesday", and dropping weekday for it
    would under-claim the other 260."""
    path = _feed(
        tmp_path,
        **{"calendar_dates.txt": "service_id,date,exception_type\nWEEK,20260914,2\n"},
    )
    summaries = {s.stop_id: s for s in summarise_feed(path, "t")}
    assert summaries["S1"].departures["weekday"] == 2


def test_a_malformed_exception_row_is_skipped_rather_than_fatal(tmp_path: Path) -> None:
    """One bad row must not take a feed's whole service calendar down - `parse_time`'s rule."""
    from longrun.core.data.gtfs import added_service_days, parse_service_date

    assert parse_service_date("2026-09-14") is None
    assert parse_service_date("20261332") is None
    added = added_service_days(
        iter(
            [
                {"service_id": "A", "date": "not-a-date", "exception_type": "1"},
                {"service_id": "A", "date": "20260914", "exception_type": "1"},
            ]
        )
    )
    assert added == {"A": {date(2026, 9, 14)}}


def test_a_date_resolves_to_the_bucket_the_schema_stores() -> None:
    from longrun.core.data.gtfs import day_types_for

    assert day_types_for(date(2026, 9, 14)) == {"weekday"}
    assert day_types_for(date(2026, 9, 12)) == {"saturday"}
    assert day_types_for(date(2026, 9, 13)) == {"sunday"}


def test_a_byte_order_mark_does_not_hide_the_first_column(tmp_path: Path) -> None:
    """GTFS files in the wild routinely carry one, and without `utf-8-sig` every lookup of
    `stop_id` misses and the feed summarises to nothing."""
    path = tmp_path / "bom.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "stops.txt",
            f"﻿stop_id,stop_name,stop_lat,stop_lon\nS1,Stop,{LAT},{LON}\n",
        )
        archive.writestr("calendar.txt", "service_id,monday\nW,1\n")
        archive.writestr("trips.txt", "trip_id,route_id,service_id\nT,R,W\n")
        archive.writestr(
            "stop_times.txt",
            "trip_id,stop_id,departure_time,stop_sequence\nT,S1,06:00:00,1\nT,X,06:20:00,2\n",
        )
    assert [s.stop_id for s in summarise_feed(path, "t")] == ["S1"]


def test_weekday_means_any_weekday_not_all_five() -> None:
    """A Monday-to-Thursday commute service is weekday service, and a runner asking about
    a Tuesday is not helped by an all-five test. A row with no dates is taken at its word."""
    from longrun.core.data.gtfs import service_day_types

    assert service_day_types({"W": ("1111000", None, None)}, {}) == {"W": {"weekday"}}


def test_a_missing_optional_member_is_an_empty_table_not_an_error(tmp_path: Path) -> None:
    path = tmp_path / "bare.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("stops.txt", f"stop_id,stop_name,stop_lat,stop_lon\nS1,S,{LAT},{LON}\n")
    assert summarise_feed(path, "t") == []


def test_the_frame_carries_the_columns_the_loader_declares(tmp_path: Path) -> None:
    """A column the summary forgets loads as NULL and reads back as "no calendar"."""
    from longrun.core.data.gtfs import GTFS_STOPS

    frame = summaries_to_frame(summarise_feed(_feed(tmp_path), "t"), "t")
    for column in (GTFS_STOPS.key, *GTFS_STOPS.columns):
        assert column in frame.columns, column


# --- the service test both scorers share ------------------------------------


def _stop(**values: Any) -> dict[str, Any]:
    base = {
        "name": "Stop",
        "routes": "Line 1",
        "modes": "subway",
        "weekday_departures": 100,
        "saturday_departures": 0,
        "sunday_departures": 0,
        "weekday_first_s": 6 * 3600,
        "weekday_last_s": 23 * 3600,
        "saturday_first_s": None,
        "saturday_last_s": None,
        "sunday_first_s": None,
        "sunday_last_s": None,
    }
    return base | values


def test_a_stop_is_in_service_inside_its_span_on_the_right_day() -> None:
    assert transit_mod.in_service(_stop(), MONDAY) is True


def test_a_weekday_only_stop_is_not_in_service_on_a_saturday() -> None:
    """The over-claim a single combined span would produce, and the reason the schema
    stores six columns instead of two."""
    assert transit_mod.in_service(_stop(), SATURDAY) is False


def test_a_stop_before_its_first_departure_is_not_in_service() -> None:
    assert transit_mod.in_service(_stop(), MONDAY.replace(hour=4)) is False


def test_a_stop_whose_feed_has_no_calendar_is_unknown_not_unserved() -> None:
    """Three states. "Not served" would tell a runner to arrange a lift they may not need."""
    assert transit_mod.in_service(_stop(weekday_first_s=None, weekday_last_s=None), MONDAY) is None


def test_a_service_running_past_midnight_still_covers_the_early_hours() -> None:
    """A 25:10 last departure is reachable at 01:10 on the same service day."""
    late = _stop(weekday_last_s=25 * 3600 + 600)
    assert transit_mod.in_service(late, MONDAY.replace(hour=1, minute=5)) is True


# --- the scorers ------------------------------------------------------------


def _route(points: int = 61) -> Route:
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


class _Layers:
    def __init__(self, **frames: Any) -> None:
        self._frames = frames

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

    def vintage(self, layer: str) -> str | None:
        return None


class _Rasters:
    def has_layer(self, name: str) -> bool:
        return False

    def read_window(self, *args: Any, **kwargs: Any) -> None:
        return None


def _ctx(layers: Any) -> ScorerContext:
    return ScorerContext(
        layers=layers,
        rasters=_Rasters(),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(MONDAY),
        coverage=CoverageManifest(),
        profile=PreferenceProfile(),
        budget=Budget(),
    )


def _stops_frame(records: list[dict], points: list[Point]) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(records, geometry=points, crs="EPSG:4326")


def _summary(result: Any) -> dict[str, Any]:
    return next(m for m in result.measurements if m.segment_id == ROUTE_SUMMARY_ID).values


def _run_transit(layers: Any, when: datetime = MONDAY) -> Any:
    route = _route()
    return transit_mod.transit(route, _segments(route), _ctx(layers), [when] * len(route.points))


def test_transit_is_unavailable_with_no_stop_layer() -> None:
    result = _run_transit(_Layers())
    assert not result.coverage[0].checked
    assert "not established" in (result.coverage[0].reason or "")


def test_a_station_beside_the_start_serves_it() -> None:
    frame = _stops_frame([_stop() | {"stop_id": "S1"}], [Point(LON, LAT)])
    values = _summary(_run_transit(_Layers(transit_stops=frame)))
    assert values["start_served"] is True
    assert values["start_stop_m"] < 5.0


def test_a_finish_far_from_any_stop_is_flagged_with_the_real_distance() -> None:
    """ "The closest station is 5.2 km away" is information; "none found" is not."""
    frame = _stops_frame([_stop() | {"stop_id": "S1"}], [Point(LON, LAT)])
    result = _run_transit(_Layers(transit_stops=frame))
    codes = [f.reason_code for f in result.flags]
    assert "finish_unserved" in codes
    assert _summary(result)["finish_stop_m"] > transit_mod.ENDPOINT_REACH_M


def test_a_finish_at_a_closed_station_is_a_different_flag_from_a_distant_one() -> None:
    """The two failures need different fixes - one is a lift home, the other a later start."""
    at_finish = Point(LON + 60 * STEP, LAT)
    frame = _stops_frame([_stop() | {"stop_id": "S1"}], [at_finish])
    result = _run_transit(_Layers(transit_stops=frame), when=SATURDAY)
    codes = [f.reason_code for f in result.flags]
    # The start is 2.6 km from the same single stop, so it is flagged too. Asserting
    # membership rather than the whole list: the point is which flag the *finish* gets,
    # and pinning the exact set would make this test fail for the other end's reasons.
    assert "finish_after_last_departure" in codes
    assert "finish_unserved" not in codes


def test_transit_flags_are_recorded_against_the_route() -> None:
    frame = _stops_frame([_stop() | {"stop_id": "S1"}], [Point(LON, LAT)])
    result = _run_transit(_Layers(transit_stops=frame))
    assert all(f.segment_id == ROUTE_SUMMARY_ID for f in result.flags)


# --- bailouts ---------------------------------------------------------------


def _run_bailouts(layers: Any, when: datetime = MONDAY) -> Any:
    route = _route()
    return bailouts_mod.bailouts(route, _segments(route), _ctx(layers), [when] * len(route.points))


def _ways(records: list[dict], geometries: list[Any]) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(records, geometry=geometries, crs="EPSG:4326")


def test_bailouts_is_unavailable_with_neither_source() -> None:
    result = _run_bailouts(_Layers())
    assert not result.coverage[0].checked


def test_a_road_beside_the_route_is_an_exit() -> None:
    road = LineString([(LON, LAT + 0.0002), (LON + 0.04, LAT + 0.0002)])
    result = _run_bailouts(_Layers(ways=_ways([{"way_id": 1, "highway": "residential"}], [road])))
    assert _summary(result)["segments_out_of_reach"] == 0
    assert _summary(result)["worst_exit_m"] < 50.0


def test_a_route_far_from_any_road_or_stop_is_flagged() -> None:
    road = LineString([(LON, LAT + 0.2), (LON + 0.01, LAT + 0.2)])
    result = _run_bailouts(_Layers(ways=_ways([{"way_id": 1, "highway": "residential"}], [road])))
    assert _summary(result)["segments_out_of_reach"] > 0
    assert {f.reason_code for f in result.flags} == {"no_bailout_in_reach"}


def test_a_track_is_not_a_pickup_point() -> None:
    """Routinely a farm or fire road behind a locked gate. A bailout you cannot be met on
    is worse than one you know you do not have."""
    assert not bailouts_mod.is_drivable({"highway": "track"})
    assert bailouts_mod.is_drivable({"highway": "residential"})


def test_a_private_road_is_not_a_pickup_point() -> None:
    assert not bailouts_mod.is_drivable({"highway": "service", "access": "private"})


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        ({"highway": "residential"}, "likely"),
        ({"highway": "secondary", "surface": "asphalt"}, "likely"),
        ({"highway": "unclassified", "surface": "gravel"}, "possible"),
        ({"highway": "service", "service": "parking_aisle"}, "possible"),
        ({"highway": "trunk"}, "possible"),
        ({"highway": "service", "service": "driveway"}, None),
        ({"highway": "residential", "motor_vehicle": "permit"}, None),
        ({"highway": "residential", "access": "private"}, None),
        ({"highway": "motorway"}, None),
        ({"highway": "footway"}, None),
    ],
)
def test_a_pickup_is_only_as_plausible_as_the_road(tags: dict, expected: str | None) -> None:
    assert bailouts_mod.pickup_plausibility(tags) == expected


def test_a_motorway_beside_the_route_is_not_an_exit() -> None:
    """It was: any drivable way counted, and a runner beside a freeway was told they could
    be collected from it."""
    road = LineString([(LON, LAT + 0.0002), (LON + 0.04, LAT + 0.0002)])
    result = _run_bailouts(_Layers(ways=_ways([{"way_id": 1, "highway": "motorway"}], [road])))
    assert {f.reason_code for f in result.flags} == {"no_bailout_in_reach"}
    assert result.measurements[0].values["drivable_road_m"] < 50.0
    assert result.measurements[0].values["nearest_exit_m"] is None


def test_a_named_street_is_preferred_to_a_nearer_car_park_aisle() -> None:
    ways = _ways(
        [
            {"way_id": 1, "highway": "service", "service": "parking_aisle", "name": None},
            {"way_id": 2, "highway": "residential", "service": None, "name": "Oak Street"},
        ],
        [
            LineString([(LON, LAT + 0.002), (LON + 0.04, LAT + 0.002)]),
            LineString([(LON, LAT + 0.006), (LON + 0.04, LAT + 0.006)]),
        ],
    )
    result = _run_bailouts(_Layers(ways=ways))
    assert result.measurements[0].values["pickup_plausibility"] == "likely"
    assert 600 < result.measurements[0].values["pickup_m"] < 720
    # One marker for the street, not one per segment, on the street and not on the route.
    assert [(w.label, w.kind) for w in result.waypoints] == [("Oak Street", "bailout")]
    assert abs(result.waypoints[0].position.lat - (LAT + 0.006)) < 1e-4


def test_roads_are_read_no_further_out_than_the_answer_needs() -> None:
    """8 km either side of an 85 km line was 138,000 ways, to find the street beside it."""
    asked: list[float] = []

    class _Counting(_Layers):
        def ways_in_corridor(self, corridor: Any) -> Any:
            asked.append(corridor.buffer_m)
            return super().ways_in_corridor(corridor)

    def road(offset: float) -> Any:
        line = LineString([(LON, LAT + offset), (LON + 0.04, LAT + offset)])
        return _ways([{"way_id": 1, "highway": "residential"}], [line])

    _run_bailouts(_Counting(ways=road(0.0002)))
    assert asked == [bailouts_mod.ROAD_STRIPS_M[0]]
    asked.clear()
    # 5.5 km off: past the reach, and still reported as how far the nearest exit is.
    far = _run_bailouts(_Counting(ways=road(0.05)))
    assert asked == list(bailouts_mod.ROAD_STRIPS_M)
    assert 5000 < _summary(far)["worst_exit_m"] < 6000


def test_a_segment_whose_only_exit_is_doubtful_says_so() -> None:
    road = LineString([(LON, LAT + 0.0002), (LON + 0.04, LAT + 0.0002)])
    result = _run_bailouts(_Layers(ways=_ways([{"way_id": 1, "highway": "service"}], [road])))
    assert {f.reason_code for f in result.flags} == {"pickup_doubtful"}
    assert _summary(result)["segments_out_of_reach"] == 0
    assert _summary(result)["segments_pickup_doubtful"] > 0


def test_a_road_with_no_name_is_not_called_nan() -> None:
    """A live Ozarks sheet said "the only exit within 2 km at 7.4 km is nan"."""
    roads = [
        LineString([(LON, LAT + 0.0002), (LON + 0.04, LAT + 0.0002)]),
        LineString([(LON, LAT + 0.1), (LON + 0.04, LAT + 0.1)]),
    ]
    rows = [{"way_id": 1, "highway": "service", "name": float("nan")}]
    rows += [{"way_id": 2, "highway": "service", "name": "Mill Road"}]
    result = _run_bailouts(_Layers(ways=_ways(rows, roads)))
    assert result.flags
    assert all("an unnamed road" in (f.detail or "") for f in result.flags)


def test_a_stop_out_of_service_at_the_eta_is_not_an_exit() -> None:
    """The plausibility scope 7.7 asks for: a station 40 m away with no Saturday service
    is not somewhere a runner can leave from on a Saturday."""
    frame = _stops_frame([_stop() | {"stop_id": "S1"}], [Point(LON + 30 * STEP, LAT + 0.0002)])
    weekday = _summary(_run_bailouts(_Layers(transit_stops=frame), when=MONDAY))
    saturday = _summary(_run_bailouts(_Layers(transit_stops=frame), when=SATURDAY))
    assert weekday["segments_out_of_reach"] < saturday["segments_out_of_reach"]


def test_an_unreadable_calendar_is_reported_rather_than_counted_either_way() -> None:
    """Counting it as an exit is the failure this scorer exists to avoid; counting it as no
    exit is the opposite one. So it is skipped, and the manifest says it happened."""
    blind = _stop(weekday_first_s=None, weekday_last_s=None, weekday_departures=None)
    frame = _stops_frame([blind | {"stop_id": "S1"}], [Point(LON + 30 * STEP, LAT)])
    result = _run_bailouts(_Layers(transit_stops=frame))
    entry = next(c for c in result.coverage if c.source == transit_mod.STOPS_LAYER)
    assert not entry.checked
    assert "no calendar" in (entry.reason or "")


def test_confidence_drops_when_only_one_source_answered() -> None:
    road = LineString([(LON, LAT + 0.0002), (LON + 0.04, LAT + 0.0002)])
    result = _run_bailouts(_Layers(ways=_ways([{"way_id": 1, "highway": "residential"}], [road])))
    per_segment = [m for m in result.measurements if m.segment_id != ROUTE_SUMMARY_ID]
    assert per_segment
    assert all(m.confidence == bailouts_mod.ONE_SOURCE_CONFIDENCE for m in per_segment)


@pytest.mark.parametrize("source", ["transit_stops", "ways"])
def test_each_missing_source_is_named_separately(source: str) -> None:
    """Two sources, two entries: one absence must not be hidden by the other's presence."""
    road = LineString([(LON, LAT + 0.0002), (LON + 0.04, LAT + 0.0002)])
    frame = _stops_frame([_stop() | {"stop_id": "S1"}], [Point(LON, LAT)])
    both = {
        "ways": _ways([{"way_id": 1, "highway": "residential"}], [road]),
        "transit_stops": frame,
    }
    del both[source]
    result = _run_bailouts(_Layers(**both))
    entry = next(c for c in result.coverage if c.source == source)
    assert not entry.checked


@pytest.mark.parametrize("road", ["nothing", "gravel"])
def test_a_flag_does_not_say_there_is_no_exit_where_a_stop_could_not_be_judged(road: str) -> None:
    """Kansas City's feed began on 3 January. Until then its flags said "nothing within 2 km"
    of a stop that the route runs past, and only the coverage said it was unknown."""
    unknown = _stop(weekday_first_s=None, weekday_last_s=None) | {"stop_id": "S1", "name": "Main"}
    layers: dict[str, Any] = {"transit_stops": _stops_frame([unknown], [Point(LON, LAT)])}
    if road == "gravel":
        track = LineString([(LON, LAT + 0.0002), (LON + 0.04, LAT + 0.0002)])
        layers["ways"] = _ways(
            [{"way_id": 1, "highway": "unclassified", "surface": "gravel"}], [track]
        )
    flags = _run_bailouts(_Layers(**layers)).flags
    code = "no_bailout_in_reach" if road == "nothing" else "pickup_doubtful"
    said = next(f.detail or "" for f in flags if f.reason_code == code)
    assert "known within 2 km" in said and "nothing within" not in said
    assert "whether anything leaves the stop" in said and "is not known" in said


# --- a feed that is not a feed (M26.1) ----------------------------------------


def test_a_web_page_saved_as_a_feed_is_refused_by_name(tmp_path: Path) -> None:
    """`data/gtfs/caltrain.zip` was the agency's developer page. `zipfile` would have said
    "File is not a zip file"; the useful sentence is what the file is instead."""
    from longrun.core.data.gtfs import FeedNotAZip

    page = tmp_path / "caltrain.zip"
    page.write_text('<!DOCTYPE html>\n<html lang="en">', encoding="utf-8")

    with pytest.raises(FeedNotAZip, match="an HTML page, not a GTFS zip"):
        summarise_feed(page, "caltrain")


def test_a_bad_feed_is_named_and_the_good_ones_still_load(tmp_path: Path) -> None:
    """A region build met one broken file and would have stopped with every other feed
    unloaded behind it. A missing file is still skipped silently, as it always was."""
    from longrun.core.data.gtfs import usable_feeds

    good = _feed(tmp_path)
    page = tmp_path / "page.zip"
    page.write_bytes(b"\x00\x01 not a zip")

    usable, refused = usable_feeds({"good": good, "page": page, "absent": tmp_path / "absent.zip"})

    assert usable == {"good": good}
    assert len(refused) == 1 and refused[0].startswith("gtfs page: page.zip is not a zip archive")


def test_load_gtfs_refuses_a_web_page_before_connecting(tmp_path: Path) -> None:
    """Exit 2 with the reason, and no database needed to say it."""
    from typer.testing import CliRunner

    from longrun.cli.main import app

    page = tmp_path / "caltrain.zip"
    page.write_text("<!DOCTYPE html><html>", encoding="utf-8")
    result = CliRunner().invoke(
        app,
        [
            "load-gtfs",
            "--region",
            "bayarea",
            "--feeds",
            f"caltrain={page}",
            "--dsn",
            "postgresql://nowhere/x",
        ],
    )

    assert result.exit_code == 2
    assert "an HTML page" in result.output


# --- what a feed is (M26.2) -----------------------------------------------------


def _described(tmp_path: Path, **override: str) -> Any:
    from longrun.core.data.gtfs import describe_feed

    files = {
        "feed_info.txt": (
            "feed_publisher_name,feed_publisher_url,feed_lang,feed_start_date,feed_end_date,"
            "feed_version\nAn Agency,https://example.org,en,20260112,20260830,72\n"
        ),
        "agency.txt": (
            "agency_id,agency_name,agency_url,agency_timezone\n"
            "A,An Agency,https://example.org,America/Los_Angeles\n"
        ),
        "calendar_dates.txt": "service_id,date,exception_type\nWEEK,20270110,1\n",
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
            "start_date,end_date\nWEEK,1,1,1,1,1,0,0,20260810,20270108\n"
        ),
    }
    files.update(override)
    return describe_feed(_feed(tmp_path, **files), "t")


def test_a_feed_records_both_its_declared_window_and_its_calendars(tmp_path: Path) -> None:
    """BART v72 declares 2026-01-12 to 2026-08-30 and runs calendar rows to 2027-01-10. The
    calendar is widened by an added date, because that date is service the feed runs."""
    record = _described(tmp_path)

    assert record.vintage == "gtfs-t@72"
    assert (record.declared_start, record.declared_end) == (date(2026, 1, 12), date(2026, 8, 30))
    assert (record.calendar_start, record.calendar_end) == (date(2026, 8, 10), date(2027, 1, 10))
    assert record.timezone == "America/Los_Angeles"
    assert record.uses_frequencies is False


def test_a_feed_with_no_version_is_named_by_its_bytes(tmp_path: Path) -> None:
    """A vintage that cannot change when the feed does is not a vintage."""
    record = _described(tmp_path, **{"feed_info.txt": ""})

    assert record.version == record.sha256[:12]
    assert record.declared_end is None


def test_agencies_that_disagree_about_the_clock_are_recorded_as_mixed(tmp_path: Path) -> None:
    record = _described(
        tmp_path,
        **{
            "agency.txt": (
                "agency_id,agency_name,agency_url,agency_timezone\n"
                "A,A,https://a.example,America/New_York\nB,B,https://b.example,America/Chicago\n"
            ),
            "frequencies.txt": (
                "trip_id,start_time,end_time,headway_secs\nT1,06:00:00,09:00:00,0\n"
            ),
        },
    )

    assert record.timezone == "mixed"
    assert record.uses_frequencies is True, "a headway of zero cannot be expanded"


HEADWAYS = "trip_id,start_time,end_time,headway_secs,exact_times\n"


def test_a_trip_run_by_headway_becomes_its_departures(tmp_path: Path) -> None:
    """Phoenix's Sky Train is four rows of `frequencies.txt`, and refusing the whole feed for
    them cost every bus in the valley its board (ADR 0079)."""
    import zipfile

    from longrun.core.data.gtfs import departures, read_timetable

    override = {
        "frequencies.txt": HEADWAYS + "T1,05:00:00,05:20:00,600,0\nT1,06:00:00,06:10:00,300,0\n"
    }
    assert _described(tmp_path, **override).uses_frequencies is False
    path = _feed(tmp_path, **override)
    with zipfile.ZipFile(path) as archive:
        rows = list(departures(archive, read_timetable(archive, "t")))
    runs = [row for row in rows if "about every" in row.headsign]
    first = min(row.seconds for row in runs)
    assert first == 5 * 3600, "the window's start, not the time stop_times.txt wrote"
    at_first_stop = sorted(r.seconds - first for r in runs if r.stop_key == runs[0].stop_key)
    assert at_first_stop == [0, 600, 3600, 3900]
    assert runs[0].headsign.endswith("(about every 5-10 min)")
    assert {row.trip_id for row in runs} == {""}, "one id for every run amends none of them"

    exact = _feed(tmp_path, **{"frequencies.txt": HEADWAYS + "T1,05:00:00,05:20:00,600,1\n"})
    with zipfile.ZipFile(exact) as archive:
        named = [r.headsign for r in departures(archive, read_timetable(archive, "t"))]
    assert not any("about every" in headsign for headsign in named)
    summary = {s.stop_id: s for s in summarise_feed(exact, "t")}
    assert max(s.departures["weekday"] for s in summary.values()) >= 2


def test_a_lagging_declared_window_and_an_ending_calendar_are_both_warned_about(
    tmp_path: Path,
) -> None:
    record = _described(tmp_path)

    lagging, *rest = record.warnings(date(2026, 12, 2))
    assert "before its own calendar does (2027-01-10)" in lagging
    assert rest == [], "the calendar runs past the next 30 days"

    ending = record.warnings(date(2026, 12, 20))[-1]
    assert ending == "its calendar ends 2027-01-10; download a newer feed"
    ended = record.warnings(date(2027, 2, 1))[-1]
    assert ended.startswith("its calendar ended 2027-01-10")


def test_a_feed_whose_calendar_has_not_begun_says_so(tmp_path: Path) -> None:
    """BART's file of 25 December runs from 11 January: new, and nothing of today in it."""
    record = _described(tmp_path)
    (early,) = [w for w in record.warnings(date(2026, 8, 1)) if "begins" in w]
    assert early == "its calendar begins 2026-08-10; a plan before that has no times from it"
    assert record.not_running(date(2026, 8, 1)) == "its calendar begins 2026-08-10"
    assert record.not_running(date(2026, 8, 10)) is None
    assert record.not_running(date(2027, 1, 10)) is None
    assert record.not_running(date(2027, 1, 11)) == "its calendar ended 2027-01-10"


def test_a_feed_most_of_whose_routes_end_before_its_calendar_says_when(tmp_path: Path) -> None:
    """Johnson County's buses: one route of nine kept the calendar to 15 January, and the report
    warned of that day and not of the 31 December the other eight end on."""
    files = {
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
            "start_date,end_date\nWEEK,1,1,1,1,1,0,0,20260810,20261231\n"
            "LONG,1,1,1,1,1,0,0,20260810,20270115\n"
        ),
        "calendar_dates.txt": "service_id,date,exception_type\n",
        "trips.txt": "trip_id,route_id,service_id\nT1,R1,WEEK\nT2,R2,WEEK\nT3,R3,LONG\n",
    }
    record = _described(tmp_path, **files)
    assert record.routes_end == date(2026, 12, 31)
    said = "most of its routes end 2026-12-31"
    assert record.routes_ending(date(2026, 12, 25)) == said
    assert f"{said}; a plan after that has no times from them" in record.warnings(
        date(2026, 12, 25)
    )
    assert record.routes_ending(date(2027, 1, 4)) == "most of its routes ended 2026-12-31"
    assert record.routes_ending(date(2026, 11, 2)) is None, "two months off is not news"
    assert record.routes_ending(date(2027, 1, 16)) is None, "by then the whole calendar has ended"

    one_of_three = {"trips.txt": files["trips.txt"].replace("T2,R2,WEEK", "T2,R2,LONG")}
    assert _described(tmp_path, **files | one_of_three).routes_ending(date(2026, 12, 25)) is None


def test_the_coverage_report_shows_the_calendar_and_its_warnings(tmp_path: Path) -> None:
    from longrun.regions.build import feed_lines

    lines = feed_lines([_described(tmp_path)], date(2026, 12, 2))

    assert lines[0] == (
        "gtfs feed t: version 72, calendar 2026-08-10 to 2027-01-10, clock America/Los_Angeles"
    )
    assert lines[1].startswith("  warning: t its declared window ends 2026-08-30")


# --- the timetable, by service (M26.5) ------------------------------------------


def _timetable_feed(tmp_path: Path) -> Path:
    """Two platforms under one station, a trip that ends there, a drop-off-only stop."""
    return _feed(
        tmp_path,
        **{
            "stops.txt": (
                "stop_id,stop_name,stop_lat,stop_lon,location_type,parent_station\n"
                f"STN,Embarcadero,{LAT},{LON},1,\n"
                f"P1,Embarcadero Platform 1,{LAT},{LON},0,STN\n"
                f"P2,Embarcadero Platform 2,{LAT},{LON + 0.0002},0,STN\n"
                f"S2,Far Stop,{LAT + 0.05},{LON},0,\n"
                f"S3,Drop Only,{LAT + 0.06},{LON},0,\n"
            ),
            "routes.txt": (
                "route_id,route_short_name,route_long_name,route_type\n"
                "R1,Red-S,Richmond - Millbrae,1\n"
            ),
            "trips.txt": (
                "trip_id,route_id,service_id,trip_headsign\nT1,R1,WEEK,Millbrae\nT2,R1,WEEK,\n"
            ),
            "calendar_dates.txt": "service_id,date,exception_type\nWEEK,20260907,2\n",
            "stop_times.txt": (
                "trip_id,stop_id,arrival_time,departure_time,stop_sequence,pickup_type\n"
                "T1,P1,18:28:00,18:28:00,1,0\n"
                "T1,S3,18:40:00,18:40:00,2,1\n"
                "T1,S2,18:50:00,18:50:00,3,0\n"
                "T2,P2,24:57:00,24:57:00,1,0\n"
                "T2,S2,25:10:00,25:10:00,2,0\n"
            ),
        },
    )


def test_a_timetable_keeps_only_the_stop_times_a_passenger_can_board(tmp_path: Path) -> None:
    """A trip's last stop is where everyone gets off, and `pickup_type=1` is drop-off only.
    Both were counted as departures by the summary; neither belongs on a board."""
    import zipfile as zf

    from longrun.core.data.gtfs import departures, read_timetable

    with zf.ZipFile(_timetable_feed(tmp_path)) as archive:
        table = read_timetable(archive, "t")
        rows = list(departures(archive, table))

    assert [(r.stop_key, r.seconds) for r in rows] == [("t:P1", 66480), ("t:P2", 89820)]
    assert (table.trips, table.no_pickup, table.untimed) == (2, 1, 0)


def test_a_departure_after_midnight_and_its_headsign_survive(tmp_path: Path) -> None:
    import zipfile as zf

    from longrun.core.data.gtfs import departures, read_timetable

    with zf.ZipFile(_timetable_feed(tmp_path)) as archive:
        table = read_timetable(archive, "t")
        late = [r for r in departures(archive, table) if r.stop_key == "t:P2"]

    assert late[0].seconds == 24 * 3600 + 57 * 60, "00:57 of the next morning, kept as 24:57"
    # No trip headsign: the route's long name stands in, as a board would print it.
    assert (late[0].route, late[0].mode, late[0].headsign) == (
        "Red-S",
        "subway",
        "Richmond - Millbrae",
    )


def test_platforms_board_under_their_station_and_a_removal_is_kept(tmp_path: Path) -> None:
    """A board is about one date, so "not Labor Day" is information it can use - unlike the
    per-stop summary, which has to drop it."""
    import zipfile as zf

    from longrun.core.data.gtfs import read_timetable

    with zf.ZipFile(_timetable_feed(tmp_path)) as archive:
        table = read_timetable(archive, "t")

    assert table.stations["t:P1"][:2] == ("t:STN", "Embarcadero")
    assert table.stations["t:P2"][:2] == ("t:STN", "Embarcadero")
    assert table.stations["t:S2"][:2] == ("t:S2", "Far Stop")
    assert "t:STN" not in table.stations, "a station is a parent, not a place to board"
    assert table.exceptions == {("WEEK", date(2026, 9, 7)): False}
    assert table.services["WEEK"][0] == "1111100"


def test_a_trip_whose_rows_are_scattered_is_counted(tmp_path: Path) -> None:
    import zipfile as zf

    from longrun.core.data.gtfs import departures, read_timetable

    path = _feed(
        tmp_path,
        **{
            "stop_times.txt": (
                "trip_id,stop_id,arrival_time,departure_time,stop_sequence\n"
                "T1,S1,06:00:00,06:00:00,1\nT2,S1,07:00:00,07:00:00,1\n"
                "T1,S2,06:20:00,06:20:00,2\nT2,S2,07:20:00,07:20:00,2\n"
            )
        },
    )
    with zf.ZipFile(path) as archive:
        table = read_timetable(archive, "t")
        list(departures(archive, table))

    assert table.scattered_trips == 2


# --- departures at the stop, at the time the runner gets there (M26.9) ----------


class _Timetable:
    """Answers every board with what the test hands it, and records what was asked."""

    def __init__(self, checked: bool = True, reason_code: Any = None) -> None:
        self.asked: list[tuple[str, datetime, float | None]] = []
        self.checked = checked
        self.reason_code = reason_code

    def has_timetable(self) -> bool:
        return True

    def hold(self, stop_keys: Any) -> None:
        self.held = sorted(set(stop_keys))

    def leaving(self, stop_keys: Any, *_: Any, **__: Any) -> dict[str, Any]:
        """No stop's times are at hand, so the layer's summary says which are served."""
        return {}

    def vintage(self) -> str | None:
        return "gtfs-t@1"

    def board(self, stop_key: str, arrive_at: datetime, *, utc_offset_hours: float | None) -> Any:
        from longrun.core.models.transit import BoardLine, DepartureBoard

        self.asked.append((stop_key, arrive_at, utc_offset_hours))
        lines = (
            [
                BoardLine(
                    route="1", mode="subway", headsign="Home", next=[arrive_at.replace(second=0)]
                )
            ]
            if self.checked and self.reason_code is None
            else []
        )
        return DepartureBoard(
            stop_key=stop_key,
            station="A Station",
            arrive_at=arrive_at,
            checked=self.checked,
            reason_code=self.reason_code,
            reason=None if self.checked else "no timetable was frozen for this corridor",
            lines=lines,
            vintage="gtfs-t@1",
        )


def _ctx_with(layers: Any, timetable: Any) -> ScorerContext:
    ctx = _ctx(layers)
    ctx.timetable = timetable
    return ctx


def test_the_finish_board_is_read_at_the_finish_eta_plus_the_walk() -> None:
    """2 km at 1.2 m/s is 27.8 minutes: the train a runner can catch, not the one at the ETA."""
    frame = _stops_frame([_stop() | {"stop_id": "S1", "stop_key": "t:S1"}], [Point(LON, LAT)])
    route = _route()
    finish_at = datetime(2026, 9, 14, 17, 40)
    timetable = _Timetable()
    result = transit_mod.transit(
        route,
        _segments(route),
        _ctx_with(_Layers(transit_stops=frame), timetable),
        [finish_at] * len(route.points),
    )

    (stop_key, arrive, offset), *_ = timetable.asked
    distance = _summary(result)["finish_stop_m"]
    assert stop_key == "t:S1"
    assert (
        abs((arrive - finish_at).total_seconds() - distance / transit_mod.WALK_TO_STOP_M_PER_S) < 1
    )
    assert offset == -7.0, "San Francisco in September, looked up for the stop's own time"
    assert len(result.departures) == 1
    (entry,) = [c for c in result.coverage if c.source == "transit_timetable"]
    assert (entry.kind, entry.checked, entry.vintage) == ("transit_departures", True, "gtfs-t@1")


def test_a_board_moves_no_measurement() -> None:
    """A sibling list, as waypoints are: `measurements_hash` cannot see it."""
    frame = _stops_frame([_stop() | {"stop_id": "S1", "stop_key": "t:S1"}], [Point(LON, LAT)])
    route = _route()
    etas = [MONDAY] * len(route.points)
    without = transit_mod.transit(route, _segments(route), _ctx(_Layers(transit_stops=frame)), etas)
    with_board = transit_mod.transit(
        route, _segments(route), _ctx_with(_Layers(transit_stops=frame), _Timetable()), etas
    )

    assert with_board.measurements == without.measurements
    assert with_board.flags == without.flags
    assert without.departures == [] and not any(
        c.source == "transit_timetable" for c in without.coverage
    ), "no timetable configured: no board and no coverage line"


def test_a_bailout_waypoint_says_when_the_next_train_leaves() -> None:
    near = Point(LON + 30 * STEP, LAT + 0.0002)
    frame = _stops_frame([_stop() | {"stop_id": "S1", "stop_key": "t:S1"}], [near])
    route = _route()
    timetable = _Timetable()
    result = bailouts_mod.bailouts(
        route,
        _segments(route),
        _ctx_with(_Layers(transit_stops=frame), timetable),
        [MONDAY] * len(route.points),
    )
    assert timetable.held == [key for key, *_ in timetable.asked] == ["t:S1"]

    (waypoint,) = result.waypoints
    assert waypoint.detail is not None and waypoint.detail.startswith("1 to Home ")
    assert len(result.departures) == 1
    (entry,) = [c for c in result.coverage if c.source == "transit_timetable"]
    assert (entry.kind, entry.checked) == ("bailout_departures", True)


def test_a_bailout_with_no_frozen_timetable_keeps_its_old_line_and_says_why() -> None:
    near = Point(LON + 30 * STEP, LAT + 0.0002)
    frame = _stops_frame([_stop() | {"stop_id": "S1", "stop_key": "t:S1"}], [near])
    route = _route()
    result = bailouts_mod.bailouts(
        route,
        _segments(route),
        _ctx_with(_Layers(transit_stops=frame), _Timetable(False, "no_timetable")),
        [MONDAY] * len(route.points),
    )

    (waypoint,) = result.waypoints
    assert waypoint.detail == f"in service at {MONDAY:%H:%M}"
    (entry,) = [c for c in result.coverage if c.source == "transit_timetable"]
    assert entry.checked is False
    assert entry.reason == "1 of 1 stop(s): no timetable was frozen for this corridor"


# --- the summary counts what a passenger can board (M26.15) -------------------------


def test_the_summary_does_not_count_drop_offs_or_a_trips_last_stop(tmp_path: Path) -> None:
    """MBTA has 154,446 drop-off-only rows, and every trip ends somewhere nobody boards.
    The board never counted either; the summary now agrees with it."""
    path = _feed(
        tmp_path,
        **{
            "stop_times.txt": (
                "trip_id,stop_id,arrival_time,departure_time,stop_sequence,pickup_type\n"
                "T1,S1,06:00:00,06:00:00,1,0\n"
                "T1,S2,06:20:00,06:20:00,2,1\n"
                "T1,S1,06:40:00,06:40:00,3,0\n"
            )
        },
    )
    summaries = {s.stop_id: s for s in summarise_feed(path, "t")}

    assert summaries["S1"].departures["weekday"] == 1, "06:40 is T1's last stop"
    assert "S2" not in summaries, "drop-off only, so never a departure"


def test_a_no_service_alert_at_the_finish_is_a_flag() -> None:
    from longrun.core.models.transit import DepartureBoard, ServiceAlert

    class _Closed:
        def has_timetable(self) -> bool:
            return True

        def leaving(self, *_: object, **__: object) -> dict[str, object]:
            return {}

        def vintage(self) -> str | None:
            return None

        def board(self, stop_key: str, arrive_at: datetime, **_: object) -> DepartureBoard:
            return DepartureBoard(
                stop_key=stop_key,
                arrive_at=arrive_at,
                checked=True,
                alerts=[ServiceAlert(header="Station closed Saturday", effect="no service")],
            )

    route = _route()
    end = route.points[-1]
    frame = _stops_frame(
        [_stop() | {"stop_id": "S1", "stop_key": "t:S1"}], [Point(end.lon, end.lat)]
    )
    result = transit_mod.transit(
        route,
        _segments(route),
        _ctx_with(_Layers(transit_stops=frame), _Closed()),
        [MONDAY] * len(route.points),
    )
    assert "finish_no_service_alert" in [flag.reason_code for flag in result.flags]


# --- what is said of a stop on a date comes from that date (ADR 0113) ------------------


def _christmas(tmp_path: Path, *, begins: date = date(2026, 12, 21)) -> Any:
    """Valley Metro's shape: one stop by the finish on a weekday line that has Christmas off, and
    one a little further on whose own line runs every day."""
    from longrun.core.data.timetable import (
        SLICE_FILE,
        FileTimetable,
        SliceFeed,
        SliceService,
        SliceStop,
        TimetableSlice,
        write_slice,
    )

    ends = date(2027, 4, 25)
    feeds = {
        name: SliceFeed(
            feed=name,
            version="1",
            calendar_start=begins if name == "v" else date(2026, 1, 1),
            calendar_end=ends,
            timezone="America/Los_Angeles",
            untimed_rows=0,
        )
        for name in ("v", "w")
    }
    place = {"lat": LAT, "lon": LON}
    hours = [h * 3600 for h in range(6, 22)]
    slice_ = TimetableSlice(
        feeds=feeds,
        stops={
            "v:NEAR": SliceStop(station="v:NEAR", name="McDowell Rd", **place),
            # 176 m on, as in `_near_and_far`: too far to share a board.
            "w:FAR": SliceStop(station="w:FAR", name="The Other", lat=LAT, lon=LON + 0.002),
        },
        services={
            "v:WK": SliceService(days="1111100", start=begins, end=ends),
            "w:ALL": SliceService(days="1111111", start=date(2026, 1, 1), end=ends),
        },
        exceptions=[("v:WK", date(2026, 12, 25), False)],
        patterns=[("17", "bus", "East")],
        departures=[("v:NEAR", "v:WK", s, 0) for s in hours]
        + [("w:FAR", "w:ALL", s, 0) for s in hours],
    )
    write_slice(slice_, tmp_path / SLICE_FILE)
    return FileTimetable(tmp_path)


def _near_and_far(route: Route) -> Any:
    """Both stops by the finish, the nearer the one with a holiday, both served any weekday."""
    end = route.points[-1]
    weekday = {"weekday_departures": 16, "weekday_first_s": 21600, "weekday_last_s": 75600}
    return _stops_frame(
        [
            _stop(**weekday) | {"stop_id": "NEAR", "stop_key": "v:NEAR", "name": "McDowell Rd"},
            _stop(**weekday) | {"stop_id": "FAR", "stop_key": "w:FAR", "name": "The Other"},
        ],
        [Point(end.lon, end.lat), Point(end.lon + 0.002, end.lat)],
    )


def _near_alone(route: Route) -> Any:
    return _near_and_far(route).iloc[:1]


def test_a_finish_on_christmas_day_is_what_its_board_says(tmp_path: Path) -> None:
    """Phoenix, 25 December: "nothing runs at McDowell Rd", and `finish_served` was true with no
    flag, because a Friday is a weekday (results/90)."""
    route = _route()
    ctx = _ctx_with(_Layers(transit_stops=_near_alone(route)), _christmas(tmp_path))
    christmas = datetime(2026, 12, 25, 17, 0)
    result = transit_mod.transit(route, _segments(route), ctx, [christmas] * len(route.points))

    assert _summary(result)["finish_served"] is False
    (flag,) = [f for f in result.flags if f.reason_code == "finish_after_last_departure"]
    said = "nothing runs at McDowell Rd on Fri 2026-12-25"
    assert (flag.detail or "").endswith(said) and result.departures[0].nothing() == said

    monday = [datetime(2026, 12, 28, 17, 0)] * len(route.points)
    ordinary = transit_mod.transit(route, _segments(route), ctx, monday)
    assert _summary(ordinary)["finish_served"] is True
    assert "finish_after_last_departure" not in [f.reason_code for f in ordinary.flags]


def test_a_finish_before_the_feeds_calendar_is_not_known_and_says_why(tmp_path: Path) -> None:
    """Kansas City, 28 December: a feed that begins on 3 January, and a finish called served."""
    route = _route()
    timetable = _christmas(tmp_path, begins=date(2027, 1, 3))
    ctx = _ctx_with(_Layers(transit_stops=_near_alone(route)), timetable)
    when = [datetime(2026, 12, 28, 17, 0)] * len(route.points)
    result = transit_mod.transit(route, _segments(route), ctx, when)

    assert _summary(result)["finish_served"] is None
    assert "finish_after_last_departure" not in [f.reason_code for f in result.flags]
    (entry,) = [e for e in result.coverage if e.kind == "transit_service"]
    assert not entry.checked and "2026-12-28 is outside it" in (entry.reason or "")


# --- a stop with nothing hides no other (ADR 0146) --------------------------------------


@pytest.mark.parametrize(
    ("begins", "said"),
    [
        (
            date(2026, 12, 21),
            "the nearest stop, McDowell Rd (0 m in a straight line), has nothing leaving then",
        ),
        (
            date(2027, 1, 3),
            "whether anything leaves the nearest stop, McDowell Rd (0 m in a straight line), then "
            "is not known: "
            "gtfs-v's calendar runs 2027-01-03 to 2027-04-25, and 2026-12-25 is outside it",
        ),
    ],
)
def test_a_finish_goes_by_the_nearest_stop_that_something_leaves(
    tmp_path: Path, begins: date, said: str
) -> None:
    """Downtown Vancouver on a Tuesday had "nothing leaves" and a flag of 0.80, for a stop with no
    service 194 m from the finish. Six lines called 73 m further on."""
    route = _route()
    ctx = _ctx_with(
        _Layers(transit_stops=_near_and_far(route)), _christmas(tmp_path, begins=begins)
    )
    christmas = [datetime(2026, 12, 25, 17, 0)] * len(route.points)
    result = transit_mod.transit(route, _segments(route), ctx, christmas)

    values = _summary(result)
    assert values["finish_served"] is True and not [
        f for f in result.flags if f.reason_code.startswith("finish")
    ]
    assert values["finish_stop"] == "The Other (Line 1)"
    assert values["finish_stop_m"] == pytest.approx(176.0, abs=3.0)
    [board] = result.departures
    assert board.station == "The Other" and board.lines
    # Read for when the runner is there and not at the finish.
    walk_s = (board.arrive_at - christmas[-1]).total_seconds()
    assert walk_s == pytest.approx(values["finish_stop_m"] / 1.2, abs=0.2)
    assert board.notes()[0] == said
    [entry] = [e for e in result.coverage if e.kind == "transit_service"]
    assert entry.checked


def test_nothing_is_said_of_every_stop_in_reach_and_not_known_where_one_is_not(
    tmp_path: Path,
) -> None:
    route, night = _route(), datetime(2026, 12, 28, 23, 0)
    when = [night] * len(route.points)
    layers = _Layers(transit_stops=_near_and_far(route))
    (tmp_path / "all").mkdir()
    silent = transit_mod.transit(
        route, _segments(route), _ctx_with(layers, _christmas(tmp_path / "all")), when
    )
    assert _summary(silent)["finish_served"] is False
    (flag,) = [f for f in silent.flags if f.reason_code == "finish_after_last_departure"]
    beside = "nothing leaves the other stop within 1 km either"
    assert (flag.detail or "").endswith(f", and {beside}")
    assert beside in silent.departures[0].notes()

    # The nearer has nothing, and the other's calendar has not begun: nobody can say "nothing".
    (tmp_path / "part").mkdir()
    swapped = _near_and_far(route).assign(
        stop_key=["w:FAR", "v:NEAR"], name=["The Other", "McDowell Rd"]
    )
    timetable = _christmas(tmp_path / "part", begins=date(2027, 1, 3))
    ctx = _ctx_with(_Layers(transit_stops=swapped), timetable)
    unknown = transit_mod.transit(route, _segments(route), ctx, when)
    assert _summary(unknown)["finish_served"] is None
    assert not [f for f in unknown.flags if f.reason_code == "finish_after_last_departure"]
    [board] = unknown.departures
    assert not board.checked and "2026-12-28 is outside it" in (board.reason or "")


def test_a_stop_past_the_reach_does_not_serve_the_finish(tmp_path: Path) -> None:
    route = _route()
    end = route.points[-1]
    frame = _near_and_far(route)
    frame.loc[1, "geometry"] = Point(end.lon + 0.02, end.lat)  # 1.76 km
    ctx = _ctx_with(_Layers(transit_stops=frame), _christmas(tmp_path))
    christmas = [datetime(2026, 12, 25, 17, 0)] * len(route.points)
    result = transit_mod.transit(route, _segments(route), ctx, christmas)
    assert _summary(result)["finish_served"] is False
    assert _summary(result)["finish_stop"].startswith("McDowell Rd")
    assert "other stop" not in " ".join(result.departures[0].notes())


def test_a_stop_whose_departures_are_all_cancelled_is_passed_by() -> None:
    """The schedule serves both. The agency's feed has taken every departure off the nearer."""
    from longrun.core.models.transit import BoardLine, DepartureBoard

    class _Cancelled(_Timetable):
        def board(self, stop_key: str, arrive_at: datetime, **_: Any) -> DepartureBoard:
            line = BoardLine(route="1", mode="bus", headsign="Home", next=[arrive_at])
            gone = stop_key == "v:NEAR"
            return DepartureBoard(
                stop_key=stop_key,
                arrive_at=arrive_at,
                checked=True,
                lines=[] if gone else [line],
                cancelled=["17:05 17 to East"] if gone else [],
            )

    route = _route()
    ctx = _ctx_with(_Layers(transit_stops=_near_and_far(route)), _Cancelled())
    result = transit_mod.transit(route, _segments(route), ctx, [MONDAY] * len(route.points))
    assert _summary(result)["finish_served"] is True
    [board] = result.departures
    assert board.stop_key == "w:FAR"
    near = "the nearest stop, McDowell Rd (0 m in a straight line)"
    assert board.others == f"what leaves {near}, then is cancelled"


# --- how far a stop is on foot (ADR 0146) ------------------------------------------------


class _Feet:
    """A router by how far each stop is on foot, which `None` has no way to."""

    def __init__(self, **metres: float | None) -> None:
        self.metres, self.asked = metres, 0

    def walks_m(self, here: LatLon, places: list[LatLon], *, back: bool = False) -> list[float]:
        self.asked += 1
        by_step = {"near": 0.0, "far": 0.002}
        found = [
            self.metres[min(by_step, key=lambda name: abs(place.lon - here.lon - by_step[name]))]
            for place in places
        ]
        if None in found:
            raise NoRouteError(here, places[0], detail="no way there")
        return found  # type: ignore[return-value]


def _finish_with(router: Any, tmp_path: Path, when: datetime) -> Any:
    route = _route()
    ctx = _ctx_with(_Layers(transit_stops=_near_and_far(route)), _christmas(tmp_path))
    ctx.router = router
    return transit_mod.transit(route, _segments(route), ctx, [when] * len(route.points))


CHRISTMAS = datetime(2026, 12, 25, 17, 0)


def test_a_stop_up_a_bluff_does_not_serve_the_finish_below_it(tmp_path: Path) -> None:
    """Swan Island at 00:38: "365 m away, reached ~00:43 on foot", and it is four kilometres."""
    result = _finish_with(_Feet(near=120.0, far=4011.0), tmp_path, CHRISTMAS)
    values = _summary(result)
    assert values["finish_served"] is False
    assert (values["finish_stop_m"], values["finish_stop_walked"]) == (120.0, True)
    (flag,) = [f for f in result.flags if f.reason_code == "finish_after_last_departure"]
    assert "McDowell Rd (Line 1) is 120 m on foot from the finish but" in (flag.detail or "")
    far = "The Other, 176 m off in a straight line, is 4.0 km on foot"
    assert (flag.detail or "").endswith(f", and {far}")
    assert result.departures[0].notes()[0] == far


def test_the_board_is_read_for_the_walk_there_is(tmp_path: Path) -> None:
    result = _finish_with(_Feet(near=120.0, far=600.0), tmp_path, CHRISTMAS)
    [board] = result.departures
    assert _summary(result)["finish_stop_m"] == 600.0 and board.station == "The Other"
    assert board.arrive_at == CHRISTMAS + timedelta(seconds=500)
    assert board.notes()[0] == (
        "the nearest stop, McDowell Rd (120 m on foot), has nothing leaving then"
    )


def test_the_nearest_is_the_nearest_on_foot(tmp_path: Path) -> None:
    ordinary = datetime(2026, 12, 28, 17, 0)
    feet = _Feet(near=900.0, far=200.0)
    result = _finish_with(feet, tmp_path, ordinary)
    assert _summary(result)["finish_stop_m"] == 200.0
    # Both ends of the line, and every stop of an end in one request.
    assert feet.asked == 2


def test_a_finish_no_stop_can_be_walked_from_is_unserved_and_says_how_far(tmp_path: Path) -> None:
    result = _finish_with(_Feet(near=3200.0, far=2900.0), tmp_path, CHRISTMAS)
    (flag,) = [f for f in result.flags if f.reason_code == "finish_unserved"]
    assert (flag.detail or "").endswith("is The Other (Line 1), 2.9 km on foot")
    assert _summary(result)["finish_served"] is False


def test_one_stop_with_no_way_to_it_does_not_hide_the_walk_to_the_other(tmp_path: Path) -> None:
    result = _finish_with(_Feet(near=None, far=300.0), tmp_path, CHRISTMAS)
    assert _summary(result)["finish_stop_m"] == 300.0
    assert _summary(result)["finish_served"] is True


def test_a_stop_the_router_says_has_no_way_near_it_is_left_out_at_once(tmp_path: Path) -> None:
    class _Says(_Feet):
        def walks_m(self, here: LatLon, places: list[LatLon], *, back: bool = False) -> list[float]:
            self.asked += 1
            if len(places) == 2:
                raise NoRouteError(here, places[0], point=1)
            return [300.0]

    router = _Says()
    result = _finish_with(router, tmp_path, CHRISTMAS)
    assert _summary(result)["finish_stop_m"] == 300.0
    assert router.asked == 3  # one for the start, which has one stop to ask of


class _Down:
    def walks_m(self, *_: Any, **__: Any) -> list[float]:
        raise RouterUnavailable("gone")


@pytest.mark.parametrize("router", [_Down(), _Feet(near=None, far=None), object(), None])
def test_with_no_walk_to_go_by_it_is_the_straight_line_and_says_so(
    tmp_path: Path, router: Any
) -> None:
    result = _finish_with(router, tmp_path, CHRISTMAS)
    values = _summary(result)
    assert values["finish_served"] is True and "finish_stop_walked" not in values
    assert values["finish_stop_m"] == pytest.approx(176.0, abs=3.0)
    assert "(0 m in a straight line)" in result.departures[0].notes()[0]


def test_every_walk_is_asked_in_one_request_and_an_older_recording_has_none() -> None:
    """Out and back to each, so that a start is walked to and a finish from. The router's own
    distance from a point to its nearest way is walked too."""
    here = LatLon(lat=LAT, lon=LON)
    places = [LatLon(lat=LAT, lon=LON + 0.001), LatLon(lat=LAT, lon=LON + 0.002)]

    class _Inner:
        asked = 0

        def paths(self, body: dict[str, Any], waypoints: Any) -> list[dict[str, Any]]:
            _Inner.asked += 1
            there = [list(point) for point in body["points"]]
            there[1][1] += 0.0001  # 11 m from its way
            legs = [100.0, 110.0, 200.0, 220.0]
            return [
                {
                    "points": {"coordinates": body["points"]},
                    "snapped_waypoints": {"coordinates": there},
                    "details": {"leg_distance": [[i, i + 1, m] for i, m in enumerate(legs)]},
                }
            ]

    cache = SqliteCache()
    router = CachedRouter(_Inner(), cache, Budget(), graph="g")  # type: ignore[arg-type]
    assert router.walks_m(here, places) == pytest.approx([111.1, 200.0], abs=0.1)
    assert router.walks_m(here, places, back=True) == pytest.approx([121.1, 220.0], abs=0.1)
    assert _Inner.asked == 1
    offline = CachedRouter(_Inner(), SqliteCache(offline=True), Budget(), graph="g")  # type: ignore[arg-type]
    with pytest.raises(RouterUnavailable):
        offline.walks_m(here, places)


def test_a_start_is_served_by_any_stop_in_reach_in_time_to_walk_from_it(tmp_path: Path) -> None:
    route = _route()
    begin = route.points[0]
    frame = _near_and_far(route)
    frame["geometry"] = [Point(begin.lon, begin.lat), Point(begin.lon + 0.002, begin.lat)]
    ctx = _ctx_with(_Layers(transit_stops=frame), _christmas(tmp_path))

    def served(at: datetime) -> tuple[Any, str]:
        found = transit_mod.transit(route, _segments(route), ctx, [at] * len(route.points))
        values = _summary(found)
        return values["start_served"], values["start_stop"].partition(" (")[0]

    assert served(datetime(2026, 12, 25, 9, 0)) == (True, "The Other")
    # The first call of the day is 06:00, and the stop is two and a half minutes away.
    assert served(datetime(2026, 12, 25, 6, 1)) == (False, "McDowell Rd")
    assert served(datetime(2026, 12, 25, 6, 4)) == (True, "The Other")


@pytest.mark.parametrize(
    ("begins", "why"), [(date(2026, 12, 21), None), (date(2027, 1, 3), "2026-12-25 is outside it")]
)
def test_a_bailout_on_christmas_day_is_the_stop_that_runs(
    tmp_path: Path, begins: date, why: str | None
) -> None:
    """The nearer stop is passed over, as shut or as not known, and never marked as an exit."""
    route = _route()
    ctx = _ctx_with(
        _Layers(transit_stops=_near_and_far(route)), _christmas(tmp_path, begins=begins)
    )
    when = [datetime(2026, 12, 25, 17, 0)] * len(route.points)
    result = bailouts_mod.bailouts(route, _segments(route), ctx, when)

    assert [w.label for w in result.waypoints if w.kind == "bailout"] == ["The Other"]
    assert all(board.lines for board in result.departures)
    (entry,) = [e for e in result.coverage if e.kind == "bailout_transit"]
    assert entry.checked is (why is None) and (why or "") in (entry.reason or "")


def test_the_start_time_sweep_asks_what_the_sheet_will_say(tmp_path: Path) -> None:
    """Each hour is the sheet's own answer, of every stop in reach, and the stops are asked once."""
    from longrun.core.scorers.start_time_optimizer import _finish_served, _finish_stops

    route = _route()
    timetable = _christmas(tmp_path)
    questions: list[list[str]] = []
    leaving = timetable.leaving

    def counted(keys: Any, *hours: Any, **clock: Any) -> Any:
        questions.append(sorted(keys))
        return leaving(keys, *hours, **clock)

    timetable.leaving = counted
    ctx = _ctx_with(_Layers(transit_stops=_near_and_far(route)), timetable)
    christmas = [datetime(2026, 12, 25, 12) + timedelta(minutes=30 * n) for n in range(24)]
    stops = _finish_stops(route, ctx, christmas[0], christmas[-1])
    swept = [_finish_served(stops, at)[0] for at in christmas]
    assert len(questions) == 1 and set(questions[0]) == {"v:NEAR", "w:FAR"}
    # The last leaves the further one at 21:00.
    assert swept == [at.hour < 21 for at in christmas]
    for at, said in zip(christmas[::6], swept[::6], strict=True):
        sheet = transit_mod.transit(route, _segments(route), ctx, [at] * len(route.points))
        assert _summary(sheet)["finish_served"] is said
    none = _finish_stops(route, _ctx(_Layers()), christmas[0], christmas[-1])
    assert none is None and _finish_served(none, christmas[0]) == (None, None)


def test_a_night_run_reads_every_stop_once_and_finds_none(tmp_path: Path) -> None:
    """More stops than are asked about first, and nothing leaves any of them."""
    route = _route()
    end = route.points[-1]
    asked: list[list[str]] = []

    class _Night(_Timetable):
        def leaving(self, stop_keys: Any, *_: Any, **__: Any) -> dict[str, Any]:
            from longrun.core.data.timetable import StopTimes

            asked.append(list(stop_keys))
            return {key: StopTimes(()) for key in stop_keys}

    frame = _stops_frame(
        [_stop() | {"stop_id": f"{n}", "stop_key": f"t:{n}"} for n in range(50)],
        [Point(end.lon + n * 1e-4, end.lat) for n in range(50)],
    )
    when = [datetime(2026, 9, 14, 3, 0)] * len(route.points)
    ctx = _ctx_with(_Layers(transit_stops=frame), _Night())
    result = bailouts_mod.bailouts(route, _segments(route), ctx, when)
    assert [m.values["transit_stop_m"] for m in result.measurements[:-1]] == [None] * (
        len(result.measurements) - 1
    )
    assert sorted(key for keys in asked for key in keys) == sorted(f"t:{n}" for n in range(50))
