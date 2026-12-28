"""What a history says beyond pace: habits, sensitivities, and two more file formats (6.2).

The runs are built here, so every number asserted is one the construction put there: a runner
who walks every climb of 8%, stands 30 s at one light, or loses heart-rate economy at a known
rate. The Garmin archive is a zip in the shape people describe; nobody has given this project
a real one, and `garmin.py` says so.
"""

from __future__ import annotations

import io
import math
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from shapely.geometry import Point
from tests.unit.test_scorers import _close_caches, _ctx, _route, _segments, _write_points
from tests.unit.test_strava_export import gpx_track

from longrun.core.geo.gpx import normalize
from longrun.core.models.geometry import Route
from longrun.core.models.profile import PreferenceEntry
from longrun.core.pacing.curves import PacingCurves, RunHabits
from longrun.core.pacing.garmin import is_garmin_export, read_garmin
from longrun.core.pacing.history import (
    Activity,
    TrackPoint,
    derive,
    ingest,
    read_activity,
)
from longrun.core.pacing.on_route import GATE_WAIT_S, SIGNAL_WAIT_S, pace_route, stop_waits
from longrun.core.pacing.population import MAX_DRIFT_PCT_PER_10KM
from longrun.core.preferences.store import load_defaults
from longrun.core.routing.tuning import WayClass
from longrun.core.scorers._common import RouteFrame
from longrun.core.scorers.stop_density import stops_on_route

__all__ = ["_close_caches"]

#: 07:02 in Kansas City on a summer morning, as a device records it.
START = datetime(2026, 6, 14, 12, 2, tzinfo=UTC)


def _run(
    activity_id: str = "r",
    *,
    metres: float = 4000.0,
    speed: Any = lambda d: 3.0,
    elevation: Any = lambda d: 100.0,
    heart_rate: Any = lambda d: None,
    stop_at: float | None = None,
    stop_s: float = 0.0,
    at: datetime = START,
    name: str | None = None,
) -> Activity:
    points: list[TrackPoint] = []
    distance = 0.0
    seconds = 0.0
    while distance <= metres:
        for _ in range(2 if stop_at is not None and distance == stop_at else 1):
            points.append(
                TrackPoint(
                    lat=39.0 + distance * 9e-6,
                    lon=-94.58,
                    cum_dist_m=distance,
                    at=at + timedelta(seconds=seconds),
                    ele_m=elevation(distance),
                    heart_rate=heart_rate(distance),
                )
            )
            if stop_at is not None and distance == stop_at and len(points) == distance / 10 + 1:
                seconds += stop_s
        distance += 10.0
        seconds += 10.0 / speed(distance)
    return Activity(activity_id=activity_id, points=points, sport="running", name=name)


# --- habits -----------------------------------------------------------------------


def test_the_usual_start_is_the_local_time_of_day_not_the_devices_utc() -> None:
    runs = [_run(str(i), at=START + timedelta(days=i, minutes=10 * (i % 3))) for i in range(6)]

    habits = derive(runs).curves.habits

    assert habits.typical_start == "07:10"
    assert habits.usual_starts == ("07:05", "07:20")


def test_four_runs_are_not_a_habit() -> None:
    habits = derive([_run(str(i)) for i in range(4)]).curves.habits
    assert habits.typical_start is None
    assert habits.stopped_s_per_km is None


def test_walk_breaks_are_read_off_the_climbs_that_were_walked() -> None:
    """Runs everything at 3 m/s, except the 8% climb, which it walks at 1.4."""

    def climbs(d: float) -> float:
        return 100.0 + 0.05 * min(d, 2000.0) + 0.09 * max(0.0, d - 2000.0)

    habits = derive([_run(speed=lambda d: 1.4 if d > 2000 else 3.0, elevation=climbs)]).curves

    assert habits.habits.walks_from_pct == 8.0
    assert habits.habits.walk_speed_ms == pytest.approx(1.4, rel=0.01)
    # An unmeasured 15% climb is walked at least as slowly as the one that was measured.
    assert habits.speed_ms(0.15, 0.0) <= 1.4


def test_standing_time_is_seconds_per_kilometre_and_one_cafe_does_not_set_it() -> None:
    runs = [_run(str(i), stop_at=2000.0, stop_s=30.0) for i in range(5)]
    # 4 km less 500 m at each end is 3 km, with one 30 s stand in it.
    assert derive(runs).curves.habits.stopped_s_per_km == pytest.approx(10.0, rel=0.02)

    cafe = [_run(str(i), stop_at=2000.0, stop_s=3600.0) for i in range(5)]
    assert derive(cafe).curves.habits.stopped_s_per_km == pytest.approx(100.0, rel=0.02)


# --- sensitivities ----------------------------------------------------------------


def test_a_cautious_descender_is_not_handed_the_population_bonus() -> None:
    def rolling(d: float) -> float:
        return 200.0 if d < 2000 else 200.0 - 0.05 * (d - 2000)

    cautious = derive([_run(speed=lambda d: 2.4 if d > 2000 else 3.0, elevation=rolling)]).curves

    assert cautious.descent_factor < 0.8
    plain = PacingCurves(flat_speed_ms=cautious.flat_speed_ms)
    # -13%, which no bin measured.
    assert cautious.speed_ms(-0.13, 0.0) == pytest.approx(
        plain.speed_ms(-0.13, 0.0) * cautious.descent_factor
    )


def test_heart_rate_drift_slows_only_the_distance_never_run() -> None:
    """One pace held while the heart rate climbs: no pace drift, and a real cost beyond."""
    history = derive([_run(metres=20_000.0, heart_rate=lambda d: 140.0 + d / 1000.0)])
    curves = history.curves

    assert curves.fatigue_drift_pct_per_10km == 0.0
    assert curves.hr_drift_pct_per_10km is not None and curves.hr_drift_pct_per_10km > 2.0
    assert curves.speed_ms(0.0, 19_000.0) == pytest.approx(curves.speed_ms(0.0, 0.0))
    assert curves.speed_ms(0.0, 40_000.0) < 0.97 * curves.speed_ms(0.0, 0.0)


def test_short_runs_say_nothing_of_how_somebody_tires() -> None:
    """Five runs of 5 km that ended in a cool-down said 45% per 10 km, and a 44 km plan took
    twelve hours (results/154)."""
    easy_end = [
        _run(str(i), metres=5000.0, speed=lambda d: 2.3 if d > 3700 else 3.0) for i in "abc"
    ]
    curves = derive(easy_end).curves
    assert curves.fatigue_drift_pct_per_10km == PacingCurves().fatigue_drift_pct_per_10km

    # And no long run is believed past a limit: this one stopped running.
    walked = [_run(metres=16_000.0, speed=lambda d: 1.2 if d > 11_000 else 3.0)]
    assert derive(walked).curves.fatigue_drift_pct_per_10km == MAX_DRIFT_PCT_PER_10KM


def test_a_profile_that_kept_such_a_drift_is_not_paced_by_it() -> None:
    kept = PacingCurves(
        provenance="history",
        fatigue_drift_pct_per_10km=45.08,
        hr_drift_pct_per_10km=30.0,
        longest_effort_m=5000.0,
    )
    assert kept.speed_ms(0.0, 44_000.0) == PacingCurves().speed_ms(0.0, 44_000.0)
    long = kept.model_copy(update={"longest_effort_m": 30_000.0})
    most = PacingCurves(fatigue_drift_pct_per_10km=MAX_DRIFT_PCT_PER_10KM)
    assert long.speed_ms(0.0, 44_000.0) == most.speed_ms(0.0, 44_000.0)


def test_a_steady_long_run_does_not_promise_a_steady_marathon() -> None:
    """One 16 km run at an even pace: no fatigue as far as that, and most people's beyond."""
    curves = derive([_run(metres=16_000.0)]).curves
    assert curves.fatigue_drift_pct_per_10km == 0.0
    assert curves.speed_ms(0.0, 15_000.0) == pytest.approx(curves.speed_ms(0.0, 0.0))
    tired = curves.speed_ms(0.0, 42_000.0) / curves.speed_ms(0.0, 0.0)
    assert tired == pytest.approx(0.896, rel=0.01)


class _Graph:
    """A router that lays every track on way 7, the second half of it dirt."""

    def matched_classes(self, track: Route) -> tuple[Route, list[int | None], list[WayClass]]:
        half = track.length_m / 2
        return (
            track,
            [7] * len(track.points),
            [WayClass(unpaved=p.cum_dist_m > half) for p in track.points],
        )


def test_surface_sensitivity_and_mix_come_from_the_matched_surfaces() -> None:
    history = ingest(
        [_run(str(i), speed=lambda d: 2.4 if d > 2000 else 3.0) for i in range(2)],
        router=_Graph(),  # type: ignore[arg-type]
    )
    assert history.curves.unpaved_factor == pytest.approx(0.8, abs=0.02)
    assert history.surface_m["unpaved"] == pytest.approx(3000.0, rel=0.02)
    assert history.way_runs == {7: 2}


# --- races ------------------------------------------------------------------------


def test_a_race_like_name_is_flagged_and_only_the_runner_excludes_it() -> None:
    runs = [_run("a", speed=lambda d: 4.5, name="Plaza Half Marathon"), _run("b")]

    flagged = derive(runs)
    assert flagged.races_excluded == 0
    assert any("--race" in r and "(a)" in r for r in flagged.reasons)

    excluded = derive(runs, races={"a"})
    assert excluded.races_excluded == 1
    assert excluded.curves.flat_speed_ms == pytest.approx(3.0, rel=0.01)


# --- formats ----------------------------------------------------------------------

TCX = """<?xml version="1.0" encoding="UTF-8"?>
<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">
 <Activities><Activity Sport="Running"><Id>x</Id><Lap><Track>
  <Trackpoint><Time>2026-06-14T12:02:00Z</Time>
   <Position><LatitudeDegrees>39.0</LatitudeDegrees>
    <LongitudeDegrees>-94.58</LongitudeDegrees></Position>
   <AltitudeMeters>250.5</AltitudeMeters><DistanceMeters>0</DistanceMeters>
   <HeartRateBpm><Value>132</Value></HeartRateBpm></Trackpoint>
  <Trackpoint><Time>2026-06-14T12:02:30Z</Time>
   <HeartRateBpm><Value>133</Value></HeartRateBpm></Trackpoint>
  <Trackpoint><Time>2026-06-14T12:03:00Z</Time>
   <Position><LatitudeDegrees>39.001</LatitudeDegrees>
    <LongitudeDegrees>-94.58</LongitudeDegrees></Position>
   <DistanceMeters>112.5</DistanceMeters></Trackpoint>
 </Track></Lap></Activity></Activities></TrainingCenterDatabase>"""


def test_a_tcx_file_gives_position_distance_altitude_and_heart_rate() -> None:
    # Some exporters indent the declaration, which XML forbids.
    activity = read_activity("9.tcx", ("   " + TCX).encode())

    assert activity is not None
    assert (activity.activity_id, activity.sport) == ("9", "running")
    assert [p.cum_dist_m for p in activity.points] == [0.0, 112.5]
    assert activity.points[0].ele_m == 250.5
    assert [p.heart_rate for p in activity.points] == [132.0, None]


def test_a_gpx_heart_rate_is_read_whatever_its_prefix() -> None:
    text = gpx_track().decode()
    extension = (
        '<extensions><x:TrackPointExtension xmlns:x="http://www.garmin.com/xmlschemas/'
        'TrackPointExtension/v1"><x:hr>151</x:hr></x:TrackPointExtension></extensions></trkpt>'
    )
    activity = read_activity("1.gpx", text.replace("</trkpt>", extension).encode())
    assert activity is not None
    assert {p.heart_rate for p in activity.points} == {151.0}


def _zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_a_garmin_export_is_read_without_naming_its_owner(tmp_path: Path) -> None:
    inner = _zip(
        {
            "runner@example.com_101.gpx": gpx_track(),
            "runner@example.com_102.tcx": b"<not xml",
            "runner@example.com_103.tcx": b"<TrainingCenterDatabase/>",
            "runner@example.com_104.txt": b"steps",
        }
    )
    uploads = "DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part1.zip"
    export = tmp_path / "export.zip"
    export.write_bytes(_zip({uploads: inner, "DI_CONNECT/other.json": b"{}"}))
    folder = tmp_path / "unzipped"
    (folder / uploads).parent.mkdir(parents=True)
    (folder / uploads).write_bytes(inner)

    for source in (export, folder, folder / "DI_CONNECT"):
        assert is_garmin_export(source), source
        read = read_garmin(source)
        assert (read.files, len(read.activities), read.no_track) == (3, 1, 1)
        assert len(read.unreadable) == 1
        assert "@" not in repr(read)


def test_one_activitys_export_original_zip_is_read(tmp_path: Path) -> None:
    path = tmp_path / "12345.zip"
    path.write_bytes(_zip({"12345_ACTIVITY.gpx": gpx_track()}))
    assert is_garmin_export(path)
    assert len(read_garmin(path).activities) == 1

    path.write_bytes(_zip({"notes.txt": b"hello"}))
    assert not is_garmin_export(path)


# --- ETAs on the ground --------------------------------------------------------------


def test_a_signal_is_waited_at_for_longer_than_a_gate() -> None:
    assert stop_waits([(500.0, "signal"), (900.0, "gate")]) == [
        (500.0, SIGNAL_WAIT_S),
        (900.0, GATE_WAIT_S),
    ]


def test_a_stop_delays_what_comes_after_it_and_nothing_before(tmp_path: Path) -> None:
    route = _route(31)
    at = route.points[15]
    _write_points(tmp_path, [{"kind": "traffic_signals"}], [Point(at.lon, at.lat)])
    ctx = _ctx(tmp_path)
    segments = _segments(route, [1] * 31)

    vector = pace_route(route, segments, ctx, START, None)
    empty = tmp_path / "none"
    empty.mkdir()
    moving = pace_route(route, segments, _ctx(empty), START, None)

    assert vector.etas[10] == moving.etas[10]
    assert (vector.etas[20] - moving.etas[20]).total_seconds() == pytest.approx(SIGNAL_WAIT_S)
    assert any("standing" in c and "1 signal" in c for c in vector.caveats)
    assert "ETAs include no time standing: no signals or gates are mapped here." in moving.caveats


def test_a_runner_who_stands_longer_than_the_lights_gets_their_own_figure(tmp_path: Path) -> None:
    curves = PacingCurves(provenance="history", habits=RunHabits(stopped_s_per_km=60.0))
    profile = load_defaults().model_copy(update={"pacing": PreferenceEntry(value=curves)})
    route = _route(31)

    vector = pace_route(route, _segments(route, [1] * 31), _ctx(tmp_path, profile), START, None)

    assert vector.stopped_time_s == pytest.approx(60.0 * route.length_m / 1000.0)
    assert any("your history" in c for c in vector.caveats)


def test_a_signal_is_waited_at_each_time_it_is_passed(tmp_path: Path) -> None:
    out = _route(31)
    there = [(p.lat, p.lon, None) for p in out.points]
    back = out.model_copy(update={"points": normalize([*there, *there[-2::-1]])})
    at = out.points[10]
    _write_points(tmp_path, [{"kind": "traffic_signals"}], [Point(at.lon, at.lat)])
    ctx = _ctx(tmp_path)

    vector = pace_route(back, _segments(back, [1] * 61), ctx, START, None)
    assert vector.stopped_time_s == pytest.approx(2 * SIGNAL_WAIT_S)
    met = [
        at_m for at_m, _ in stops_on_route(back, _segments(back, [1] * 61), ctx, RouteFrame(back))
    ]
    assert met == pytest.approx([at.cum_dist_m, back.length_m - at.cum_dist_m], abs=0.5)
    # Turning round beside it is one visit.
    end = out.points[-1]
    assert len(RouteFrame(back).passes(end.lon, end.lat, 15.0)) == 1
    assert RouteFrame(back).passes(end.lon + 1.0, end.lat, 15.0) == []


def test_a_corner_beside_a_signal_is_one_pass_and_a_sparse_out_and_back_is_two() -> None:
    def passes(*metres: tuple[float, float]) -> list[float]:
        north, east = 1 / 111_195.0, 1 / (111_195.0 * math.cos(math.radians(39.0)))
        points = [(39.0 + y * north, -94.6 + x * east, None) for x, y in metres]
        frame = RouteFrame(Route(id="r", points=normalize(points)))
        return [at_m for at_m, _ in frame.passes(-94.6, 39.0, 15.0)]

    # phoenix-heat's shape: within 15 m on both sides of a corner that is 17 m off.
    corner = ((-300, 12), (-5, 12), (-6, 16), (6, 16), (5, 12), (300, 12))
    assert len(passes(*corner)) == 1
    # Three points, the turn 335 m past the signal: no point in between says it left.
    assert passes((-335, 5), (335, 5), (-335, 5)) == pytest.approx([335, 1005], abs=2)
    # Turned round just past it: one wait.
    assert len(passes((-335, 5), (20, 5), (-335, 5))) == 1


def test_the_runner_can_read_which_waits_are_assumed(tmp_path: Path) -> None:
    route = _route(31)
    at = route.points[15]
    _write_points(tmp_path, [{"kind": "traffic_signals"}], [Point(at.lon, at.lat)])
    said = pace_route(route, _segments(route, [1] * 31), _ctx(tmp_path), START, None).caveats[-1]
    assert "assumed 20 s a signal (a 90 s cycle) and 10 s a gate" in said


def test_a_title_in_a_gpx_or_the_notes_of_a_tcx_can_read_like_a_race() -> None:
    titled = gpx_track().replace(b"<trk>", b"<trk><name>City marathon</name>", 1)
    gpx = read_activity("1.gpx", titled)
    assert gpx is not None and gpx.name == "City marathon"
    noted = TCX.replace("</Activity>", "<Notes>10k race</Notes></Activity>", 1)
    activity = read_activity("2.tcx", noted.encode())
    assert activity is not None and activity.name == "10k race"
    assert any("reads like a race" in reason for reason in derive([activity]).reasons)
