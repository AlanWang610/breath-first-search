"""The shared course machinery (scope 9, 10.1).

Tests 1 and 2 are the design, and they only work as a pair: a course point belongs on the
route, a GPX waypoint belongs where the thing actually is. If only one existed, the wrong
one could pass.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

from longrun.core.export.course import (
    CULVERT,
    DEVICE_COURSE_POINT_MAX,
    NAME_PREFIX,
    CoursePoint,
    ExportError,
    Selection,
    at_distance,
    choose,
    course_points,
    require_etas,
    select_for_device,
    short_name,
)
from longrun.core.export.fit import (
    COURSE_POINT_TYPE,
    FIT_EPOCH,
    TURN_POINT_TYPE,
    crc16,
    fit_course,
)
from longrun.core.export.formats import FORMATS, export_parts, export_plan
from longrun.core.export.markers import Interval, distance_markers, parse_interval
from longrun.core.export.sheet_html import render_html
from longrun.core.export.sheet_md import render_markdown
from longrun.core.export.tcx import TCX_NAME_MAX, TCX_POINT_TYPES, tcx_course
from longrun.core.geo.gpx import gpx_string
from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.models.plan import Plan
from longrun.core.models.request import PlanRequest
from longrun.core.models.routing import Cue, CueSheet
from longrun.core.models.waypoint import PlanWaypoint
from longrun.core.scorers.services import NO_HOURS, OPEN_IN_PASSING, UNREAD_HOURS, who_for

START = datetime(2026, 3, 15, 7, 0)


def _route(points: int = 101, spacing_m: float = 100.0) -> Route:
    """A straight line east, 10 km at 100 m spacing."""
    return Route(
        id="course",
        points=[
            RoutePoint(lat=37.7749, lon=-122.4194 + i * 0.00114, cum_dist_m=i * spacing_m)
            for i in range(points)
        ],
    )


def _etas(route: Route) -> list[datetime]:
    return [START + timedelta(seconds=30 * i) for i in range(len(route.points))]


def _far_waypoint(route: Route) -> PlanWaypoint:
    """A bailout 6 km north of the line, at 5 km along it - the case the rule exists for."""
    return PlanWaypoint(
        position=LatLon(lat=37.7749 + 0.054, lon=-122.4194 + 50 * 0.00114),
        kind="bailout",
        label="Distant Station",
        cum_dist_m=5000.0,
        scorer="bailouts",
        offset_m=6000.0,
    )


def test_a_course_point_sits_on_the_route_and_not_where_the_thing_is() -> None:
    """A bailout 6 km off the line must not put a course point 6 km off the track."""
    route = _route()
    waypoint = _far_waypoint(route)
    position, arrival, cum_m = at_distance(route, _etas(route), waypoint.cum_dist_m)

    assert cum_m == pytest.approx(5000.0, abs=100.0)
    assert position.lat == pytest.approx(37.7749, abs=1e-6), "the course point left the line"
    assert abs(position.lat - waypoint.position.lat) > 0.05
    assert arrival is not None


def test_the_gpx_keeps_the_true_position() -> None:
    """The other half. The two together are the design; either alone permits the bug."""
    route = _route()
    waypoint = _far_waypoint(route)
    text = gpx_string(route, waypoints=[(waypoint.position, waypoint.label, waypoint.kind)])

    assert f'lat="{waypoint.position.lat}"' in text
    assert "Distant Station" in text


def test_a_course_point_name_is_short_and_unique() -> None:
    """TCX caps `CoursePoint/Name` at ten characters; a longer value fails XSD validation
    and Garmin Connect rejects the upload rather than truncating it."""
    names = [short_name("water", n) for n in range(1, 40)]
    assert all(len(name) <= 10 for name in names)
    assert len(set(names)) == len(names)
    assert short_name("water", 3) == "H2O3"
    assert short_name("toilet", 2) == "WC2"


def test_the_device_cap_thins_by_spacing_rather_than_truncating() -> None:
    """Truncation is the tempting implementation and it produces a course with every café
    in the first 3 km and nothing after - which looks like it worked."""
    crowded = [
        PlanWaypoint(
            position=LatLon(lat=37.7749, lon=-122.4194 + i * 0.0001),
            kind="food",
            label=f"cafe {i}",
            cum_dist_m=i * 20.0,
            scorer="services_along",
        )
        for i in range(500)
    ]
    kept, notes = select_for_device(crowded)

    assert len(kept) <= DEVICE_COURSE_POINT_MAX
    assert notes and "Left out: " in notes[0] and "food" in notes[0]
    spread = kept[-1].cum_dist_m - kept[0].cum_dist_m
    total = crowded[-1].cum_dist_m - crowded[0].cum_dist_m
    assert spread > 0.8 * total, "the survivors bunched at one end of the route"


def test_the_cap_never_drops_a_hazard_or_a_gate() -> None:
    """One is a safety finding and the other a locked gate; both matter at the moment you
    reach them, and neither is negotiable against a café."""
    many = [
        PlanWaypoint(
            position=LatLon(lat=37.7749, lon=-122.4194 + i * 0.0001),
            kind="food",
            label=f"cafe {i}",
            cum_dist_m=i * 20.0,
            scorer="services_along",
        )
        for i in range(400)
    ]
    many.append(
        PlanWaypoint(
            position=LatLon(lat=37.7749, lon=-122.35),
            kind="hazard",
            label="rail_at_grade",
            cum_dist_m=9000.0,
            scorer="hazards",
        )
    )
    kept, _ = select_for_device(many)
    assert any(w.kind == "hazard" for w in kept)


def test_a_short_list_is_kept_whole_and_says_nothing() -> None:
    few = [
        PlanWaypoint(
            position=LatLon(lat=37.7749, lon=-122.41),
            kind="water",
            label="tap",
            cum_dist_m=1000.0,
            scorer="services_along",
        )
    ]
    kept, notes = select_for_device(few)
    assert kept == few
    assert notes == []


def test_a_plan_with_no_etas_refuses_rather_than_inventing_timestamps() -> None:
    """A FIT record and a TCX CoursePoint both require a time. Fabricating one would put a
    course on a watch claiming a schedule nobody computed."""
    route = _route()
    with pytest.raises(ExportError, match="ETA"):
        require_etas(route, [])
    with pytest.raises(ExportError, match="same line"):
        require_etas(route, _etas(route)[:5])


# --- FIT, checked against the profile fitdecode already ships ----------------------------


def _fit_plan() -> tuple[Route, list[PlanWaypoint], list[datetime]]:
    route = _route()
    etas = _etas(route)
    waypoints = [
        PlanWaypoint(
            position=LatLon(lat=37.7749, lon=-122.41),
            kind=kind,
            label=f"a {kind}",
            cum_dist_m=500.0 * (index + 1),
            scorer="test",
        )
        for index, kind in enumerate(COURSE_POINT_TYPE)
    ]
    return route, waypoints, etas


def test_the_fit_epoch_is_the_one_fitdecode_uses() -> None:
    """The constant most likely to be silently wrong: a course off by 19 years still
    decodes, still validates, and puts every point in 2007."""
    fitdecode = pytest.importorskip("fitdecode")
    assert FIT_EPOCH == fitdecode.FIT_UTC_REFERENCE


def test_our_crc_agrees_with_fitdecodes() -> None:
    """Checked with no file involved, so a CRC bug is distinguishable from a layout bug.

    The empty payload is not compared: `fitdecode.utils.compute_crc` hits a bare `assert 0`
    on `start >= end` rather than returning the seed. Ours returns 0, which is right, and
    the round-trip test is what matters for real files anyway.
    """
    fitdecode = pytest.importorskip("fitdecode")
    assert crc16(b"") == 0
    for payload in (b"\x00", b".FIT", bytes(range(256)), bytes(range(256)) * 7):
        assert crc16(payload) == fitdecode.utils.compute_crc(payload)


def test_every_course_point_type_is_one_fit_defines() -> None:
    """Catches a transposed digit, which would otherwise put a water stop on a summit."""
    fitdecode = pytest.importorskip("fitdecode")
    enum = fitdecode.profile.FIELD_TYPES["course_point"].enum
    assert set(COURSE_POINT_TYPE.values()) <= set(enum)
    assert enum[COURSE_POINT_TYPE["water"]] == "water"
    assert enum[COURSE_POINT_TYPE["hazard"]] == "danger"
    assert enum[COURSE_POINT_TYPE["bailout"]] == "transport"


def test_nothing_degrades_in_fit() -> None:
    """Every WaypointKind has a native member, so the generic fallback is a TCX rule only."""
    assert set(COURSE_POINT_TYPE) == set(NAME_PREFIX) - {"turn"}


def test_a_written_course_decodes_with_crc_checking_on() -> None:
    """The round trip that makes a hand-written encoder safe rather than brave."""
    fitdecode = pytest.importorskip("fitdecode")
    route, waypoints, etas = _fit_plan()
    data, _ = fit_course(route, waypoints, etas=etas)

    frames = [
        f
        for f in fitdecode.FitReader(BytesIO(data), check_crc=fitdecode.CrcCheck.RAISE)
        if isinstance(f, fitdecode.FitDataMessage)
    ]
    names = Counter(f.name for f in frames)
    assert names["file_id"] == 1
    assert names["record"] == len(route.points), "a track point was lost"
    assert names["course_point"] == len(waypoints)

    file_id = next(f for f in frames if f.name == "file_id")
    assert file_id.get_value("type") == "course", "written as an activity, not a course"


def test_a_fit_course_point_lands_on_the_route_not_at_the_waypoint() -> None:
    """The positioning rule, asserted against what a device would actually read back."""
    fitdecode = pytest.importorskip("fitdecode")
    route = _route()
    etas = _etas(route)
    far = _far_waypoint(route)
    data, _ = fit_course(route, [far], etas=etas)

    point = next(
        f
        for f in fitdecode.FitReader(BytesIO(data), check_crc=fitdecode.CrcCheck.RAISE)
        if isinstance(f, fitdecode.FitDataMessage) and f.name == "course_point"
    )
    lat = point.get_value("position_lat") * 180.0 / 2**31
    assert lat == pytest.approx(37.7749, abs=1e-4), "the course point left the track"
    assert abs(lat - far.position.lat) > 0.05


# --- TCX, where both degradation rules live ----------------------------------------------


def test_a_tcx_course_point_name_fits_and_is_unique() -> None:
    """Token_t maxLength 10. A longer value is rejected by Garmin Connect, not truncated."""
    route, waypoints, etas = _fit_plan()
    body, _ = tcx_course(route, waypoints * 3, etas=etas)
    names = re.findall(r"<Name>([^<]*)</Name>", body)[1:]  # [0] is the course's own name
    assert names and all(len(n) <= TCX_NAME_MAX for n in names)
    assert len(set(names)) == len(names)


def test_every_tcx_point_type_is_in_the_closed_enumeration() -> None:
    route, waypoints, etas = _fit_plan()
    body, _ = tcx_course(route, waypoints, etas=etas)
    assert set(re.findall(r"<PointType>([^<]*)</PointType>", body)) <= TCX_POINT_TYPES


def test_a_kind_tcx_cannot_carry_degrades_and_keeps_its_name() -> None:
    """The rule, stated once and applied in both writers: a waypoint is never dropped for
    want of a type, only for the cap, and then it is reported."""
    route = _route()
    etas = _etas(route)
    toilet = PlanWaypoint(
        position=LatLon(lat=37.7749, lon=-122.41),
        kind="toilet",
        label="Park toilets",
        cum_dist_m=1000.0,
        scorer="services_along",
    )
    body, notes = tcx_course(route, [toilet], etas=etas)

    assert "<PointType>Generic</PointType>" in body
    assert "<Name>WC1</Name>" in body, "the kind did not survive in the name"
    assert "Park toilets" in body, "the human label was lost"
    assert any("toilet" in note for note in notes), "the degradation was not reported"


def test_a_tcx_course_point_keeps_the_xsd_child_order() -> None:
    """CoursePoint_t is a sequence: Name, Time, Position, AltitudeMeters?, PointType, Notes?.

    A builder that got this wrong produces a file every validator rejects and most readers
    accept, which is the worst of both. Time and Position are required, which is why
    plan.etas is load-bearing for TCX as well as FIT.
    """
    route, waypoints, etas = _fit_plan()
    body, _ = tcx_course(route, waypoints[:1], etas=etas)
    root = ET.fromstring(body)
    ns = {"t": "http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2"}
    point = root.find(".//t:CoursePoint", ns)
    assert point is not None
    order = [child.tag.split("}")[1] for child in point]
    assert order == ["Name", "Time", "Position", "PointType", "Notes"]


def test_both_writers_refuse_a_plan_with_no_etas() -> None:
    route, waypoints, _ = _fit_plan()
    with pytest.raises(ExportError):
        fit_course(route, waypoints, etas=[])
    with pytest.raises(ExportError):
        tcx_course(route, waypoints, etas=[])


# --- turns, on both courses (scope 7.8: "course points (turns, water, markers)") ----------


def _cue(at: float, manoeuvre: str, street: str | None = None) -> Cue:
    return Cue(
        cum_dist_m=at,
        manoeuvre=manoeuvre,
        text=f"Turn {manoeuvre}" + (f" onto {street}" if street else ""),
        street_name=street,
    )


CUES = [
    _cue(0.0, "straight", "Start Street"),
    _cue(1200.0, "left", "Oak St"),
    _cue(3000.0, "slight right", "A Very Long Boulevard Name"),
    _cue(5000.0, "u-turn"),
    _cue(10_000.0, "arrive"),
]


def _course_points(data: bytes) -> list[tuple[str, str]]:
    fitdecode = pytest.importorskip("fitdecode")
    return [
        (f.get_value("type"), f.get_value("name"))
        for f in fitdecode.FitReader(BytesIO(data), check_crc=fitdecode.CrcCheck.RAISE)
        if isinstance(f, fitdecode.FitDataMessage) and f.name == "course_point"
    ]


def test_a_fit_course_carries_the_turns_a_garmin_announces() -> None:
    """Setting off and arriving are not turns; everything between keeps its direction."""
    route = _route()
    data, _ = fit_course(route, [], etas=_etas(route), cues=CUES)
    assert _course_points(data) == [
        ("left", "Oak St"),
        ("slight_right", "SLIGHT R"),
        ("u_turn", "U-TURN"),
    ]


def test_every_turn_type_is_one_fit_defines() -> None:
    fitdecode = pytest.importorskip("fitdecode")
    enum = fitdecode.profile.FIELD_TYPES["course_point"].enum
    assert enum[TURN_POINT_TYPE["left"]] == "left"
    assert enum[TURN_POINT_TYPE["sharp right"]] == "sharp_right"
    assert enum[TURN_POINT_TYPE["keep left"]] == "left_fork"
    assert enum[TURN_POINT_TYPE["u-turn"]] == "u_turn"


def test_a_tcx_course_carries_the_turns_in_the_three_directions_it_has() -> None:
    route = _route()
    body, _ = tcx_course(route, [], etas=_etas(route), cues=CUES)
    assert re.findall(r"<PointType>([^<]*)</PointType>", body) == ["Left", "Right", "Generic"]
    assert "Turn slight right onto A Very Long Boulevard Name</Notes>" in body


def test_the_cap_drops_turns_before_water_and_says_how_many() -> None:
    route = _route()
    water = [
        PlanWaypoint(
            position=LatLon(lat=37.7749, lon=-122.41),
            kind="water",
            label="tap",
            cum_dist_m=i * 1000.0,
            scorer="services_along",
        )
        for i in range(10)
    ]
    cues = [_cue(i * 40.0, "left") for i in range(250)]
    data, notes = fit_course(route, water, etas=_etas(route), cues=cues)
    kinds = Counter(kind for kind, _ in _course_points(data))
    assert kinds == {"water": 10, "left": DEVICE_COURSE_POINT_MAX - 10}
    assert "every turn from 7.6 km on (60); before that none is missing" in notes[0]


def test_a_course_with_no_room_for_a_turn_says_every_turn_is_missing() -> None:
    """It said "every turn from 0.0 km on (445); before that none is missing" (results/158)."""
    turns = [CoursePoint("turn", i * 40.0, "Main", None, "left") for i in range(3)]
    water = CoursePoint("water", 10.0, "tap", None, None)
    assert Selection(kept=[water], dropped=turns).lines() == ["every turn (3)"]


def _along(kind: str, count: int, length_m: float) -> list[PlanWaypoint]:
    return [
        PlanWaypoint(
            position=LatLon(lat=37.7749, lon=-122.41),
            kind=kind,  # type: ignore[arg-type]
            label=f"{kind} {i}",
            cum_dist_m=(i + 0.5) * length_m / count,
            scorer="services_along",
        )
        for i in range(count)
    ]


def _long_plan() -> Plan:
    """47 km with more on it than a watch shows: the lengths scope 9 is about."""
    route = _route(points=471)
    counts = (("water", 30), ("toilet", 28), ("bailout", 12), ("hazard", 3), ("food", 140))
    places = [w for kind, n in counts for w in _along(kind, n, route.length_m)]
    return Plan(
        id="long",
        request=PlanRequest(
            mode="repair", date=START.date(), start_time=START.time(), utc_offset_hours=-7
        ),
        route=route,
        etas=_etas(route),
        waypoints=sorted(places, key=lambda w: w.cum_dist_m),
        cues=CueSheet(cues=[_cue(i * 199.0, "left") for i in range(1, 237)], checked=True),
    )


def test_a_long_course_keeps_its_toilets_and_markers_and_stops_its_turns_at_one_place() -> None:
    """47 km kept 158 of 236 turns, no toilet and no marker. A turn missing here and there is
    an alert nobody knows not to expect, so the ones kept are all of the first ones. The bailouts
    are what gives way to them (ADR 0142)."""
    written = export_plan(_long_plan(), "fit")
    kinds = Counter(kind for kind, _ in _course_points(written.body))
    assert {k: n for k, n in kinds.items() if k != "left"} == {
        "water": 30,
        "toilet": 28,
        "danger": 3,
        "mile_marker": 9,
    }
    assert sum(kinds.values()) == written.points == DEVICE_COURSE_POINT_MAX

    plan = _long_plan()
    places = [*plan.waypoints, *distance_markers(plan.route)]
    chosen = choose(course_points(places, plan.cues.cues))
    turns = [p.cum_dist_m for p in chosen.kept if p.kind == "turn"]
    assert chosen.turns_until_m is not None and max(turns) < chosen.turns_until_m
    assert turns == [i * 199.0 for i in range(1, len(turns) + 1)]
    assert f"every turn from {chosen.turns_until_m / 1000:.1f} km on" in " ".join(written.notes)
    assert "The plan sheet keeps all" not in " ".join(written.notes)


def test_markers_that_do_not_all_fit_stay_at_round_distances() -> None:
    route = _route(points=471)
    markers = distance_markers(route, [], Interval(1, "km"))
    cues = [_cue(i * 100.0, "left") for i in range(1, 400)]
    kept = [p.label for p in choose(course_points(markers, cues)).kept if p.kind == "marker"]
    assert kept == ["3 km", "6 km", "9 km", *(f"{n} km" for n in range(12, 46, 3))]


def test_a_course_split_into_parts_loses_no_turn_and_no_tap() -> None:
    plan = _long_plan()
    parts = export_parts(plan, "tcx", "auto")
    assert len(parts) == 2
    assert [p.filename for p in parts] == ["long-1of2.tcx", "long-2of2.tcx"]
    bodies = [p.body.decode() for p in parts]
    types = Counter(t for body in bodies for t in re.findall(r"<PointType>([^<]*)<", body))
    assert (types["Left"], types["Water"], types["Danger"]) == (236, 30, 3)
    assert all(p.points <= DEVICE_COURSE_POINT_MAX for p in parts)
    assert ["<Name>1/2 course</Name>" in bodies[0], "<Name>2/2 course</Name>" in bodies[1]] == [
        True,
        True,
    ]
    # Each starts at zero, on the point the last one ended on, and keeps the run's own markers.
    reached = [re.findall(r"<DistanceMeters>([^<]*)<", body) for body in bodies]
    assert [float(r[1]) for r in reached] == [0.0, 0.0]
    assert float(reached[0][-1]) + float(reached[1][-1]) == pytest.approx(47000.0)
    assert "<Name>45KM</Name>" in bodies[1]
    assert re.findall(r"<Time>([^<]*)<", bodies[1])[0] in bodies[0]


def _city_plan() -> Plan:
    """100 km through a city: a bus stop every 360 m, a stream in a culvert every 3 km, and three
    taps at the start. No turn and no distance marker got a place on it, and `auto` made nine."""
    route = _route(points=1001)
    counts = (("water", 30), ("toilet", 10), ("bailout", 274), ("hazard", 12), ("medical", 5))
    places = [w for kind, n in counts for w in _along(kind, n, route.length_m)]
    places += [
        w.model_copy(update={"label": CULVERT, "scorer": "hazards"})
        for w in _along("hazard", 35, route.length_m)
    ]
    places += [
        w.model_copy(update={"cum_dist_m": 0.0, "label": f"tap {off}", "offset_m": off})
        for w, off in zip(_along("water", 3, 1.0), (108.0, 7.0, 130.0), strict=True)
    ]
    return _long_plan().model_copy(
        update={
            "route": route,
            "etas": _etas(route),
            "waypoints": sorted(places, key=lambda w: w.cum_dist_m),
            "cues": CueSheet(cues=[_cue(i * 240.0, "left") for i in range(1, 415)], checked=True),
        }
    )


def test_a_city_course_has_its_turns_and_markers_before_its_bus_stops() -> None:
    """Scope 7.8 names turns, water and markers. ADR 0142 is the order."""
    plan = _city_plan()
    chosen = choose(course_points([*plan.waypoints, *distance_markers(plan.route)], plan.cues.cues))
    kinds = Counter(p.label if p.label == CULVERT else p.kind for p in chosen.kept)
    assert len(chosen.kept) == DEVICE_COURSE_POINT_MAX
    assert (kinds["hazard"], kinds["water"], kinds["toilet"], kinds["medical"]) == (12, 31, 10, 5)
    assert kinds["marker"] == 9 and kinds["turn"] == 200 - 12 - 31 - 10 - 5 - 9
    assert kinds["bailout"] == kinds[CULVERT] == 0
    # Whole up to where they stop, as before.
    turns = [p.cum_dist_m for p in chosen.kept if p.kind == "turn"]
    assert turns == [i * 240.0 for i in range(1, len(turns) + 1)]
    # One tap for the three at the start: the one that is nearest.
    assert [p.label for p in chosen.kept if p.kind == "water"][0] == "tap 7.0"

    said = chosen.lines()
    assert "2 water within 50 m of one that is there" in said
    assert "every bailout (274)" in said
    assert "35 place(s) where a stream may cross, or be in a culvert" in said
    for surface in (
        render_markdown(plan),
        render_html(plan),
        " ".join(export_plan(plan, "fit").notes),
        " ".join(export_plan(plan, "tcx").notes),
    ):
        assert "every bailout (274)" in surface
        assert "2 water within 50 m of one that is there" in surface


def test_a_city_course_in_parts_loses_no_turn_and_has_a_way_out_every_few_km() -> None:
    plan = _city_plan()
    parts = export_parts(plan, "tcx", "auto")
    assert len(parts) == 3
    bodies = [p.body.decode() for p in parts]
    types = Counter(t for body in bodies for t in re.findall(r"<PointType>([^<]*)<", body))
    assert types["Left"] == 414 and types["Water"] == 31
    assert all(p.points <= DEVICE_COURSE_POINT_MAX for p in parts)
    for body in bodies:
        stops = re.findall(r"<Name>BAIL\d+</Name>.*?<Time>([^<]*)<", body, re.DOTALL)
        assert len(stops) >= 11, "one every 3 km of 33"
    assert "bailouts less than 3 km apart" in " ".join(export_plan(plan, "tcx").notes)


def test_bailouts_are_one_every_few_km_and_a_line_says_so_that_can_be_read() -> None:
    """The bullet printed 179 distances."""
    stops = course_points(_along("bailout", 274, 100_000.0))
    turns = [CoursePoint("turn", i * 700.0, "Main", None, "left") for i in range(140)]
    chosen = choose([*stops, *turns])
    left = [p.cum_dist_m for p in chosen.kept if p.kind == "bailout"]
    # Two short of the limit: 60 places cannot be filled by one spacing, and 58 can.
    assert (len(left), len(chosen.kept)) == (58, 198)
    assert max(b - a for a, b in zip(left, left[1:], strict=False)) < 3400.0
    [line] = chosen.lines()
    assert line == "216 of 274 bailouts; the 58 left are between km 0.2 and 98.7"


def test_dangers_and_water_are_never_thinned_to_make_room() -> None:
    """On a watch that shows 50, they take what there is and the turns do without."""
    plan = _city_plan()
    chosen = choose(course_points(plan.waypoints, plan.cues.cues), 50)
    kinds = Counter(p.label if p.label == CULVERT else p.kind for p in chosen.kept)
    assert (kinds["hazard"], kinds["water"]) == (12, 31)
    assert kinds["turn"] == 0 and "every turn (414)" in chosen.lines()
    assert kinds["medical"] and kinds["toilet"], "and what is left goes to both the others"


@pytest.mark.parametrize(
    ("kind", "near", "far"),
    [
        ("medical", f"urgent care, 18 m from the route{who_for('Mercy Childrens Hospital')}", ""),
        ("toilet", "open at arrival; for customers", "open at arrival"),
        ("water", UNREAD_HOURS, "open at arrival"),
        ("water", "open at arrival; for customers", NO_HOURS),
        ("toilet", NO_HOURS, "open at arrival"),
        ("medical", f"urgent care, 18 m from the route; {NO_HOURS}", OPEN_IN_PASSING),
        # What anybody can use comes first, though the map has hours for the other alone.
        ("toilet", "open at arrival; for customers", NO_HOURS),
        ("medical", f"{who_for('Mercy Childrens Hospital')}; {OPEN_IN_PASSING}", NO_HOURS),
    ],
)
def test_of_two_at_a_spot_the_one_anybody_can_use_is_kept(kind: Any, near: str, far: str) -> None:
    """Kansas City's nearest hospital is 18 m off the line and for children, with one for
    everybody 4 m further on."""
    two = [
        CoursePoint(kind, 1674.0, "near", near, offset_m=18.0),
        CoursePoint(kind, 1678.0, "far", far, offset_m=288.0),
    ]
    turns = [CoursePoint("turn", i * 100.0, "Main", None, "left") for i in range(300)]
    assert [p.label for p in choose([*two, *turns]).kept if p.kind == kind] == ["far"]


def test_the_guess_among_the_hazards_is_the_one_the_scorer_writes() -> None:
    from longrun.core.scorers.hazards import SEVERITY_BY_CODE

    assert CULVERT in SEVERITY_BY_CODE
    # A ford somebody has tagged is no guess, and keeps its place.
    ford = CoursePoint("hazard", 5000.0, "confirmed_ford")
    turns = [CoursePoint("turn", i * 100.0, "Main", None, "left") for i in range(300)]
    assert ford in choose([ford, *turns]).kept


def test_a_split_that_cannot_be_made_says_why() -> None:
    with pytest.raises(ExportError, match="no limit"):
        export_parts(_long_plan(), "gpx", 2)
    with pytest.raises(ExportError, match="1 to 50"):
        export_parts(_long_plan(), "fit", 0)
    with pytest.raises(ExportError, match="too few points"):
        plan = _long_plan()
        short = plan.route.model_copy(update={"points": plan.route.points[:3]})
        export_parts(plan.model_copy(update={"route": short, "etas": plan.etas[:3]}), "fit", 9)


def test_an_older_watch_is_given_the_fifty_it_shows() -> None:
    written = export_plan(_long_plan(), "fit", course_points=50)
    assert written.points == 50 == sum(1 for _ in _course_points(written.body))
    assert "a watch that shows 50" in written.notes[0]


def test_both_sheets_say_what_a_watch_will_not_show() -> None:
    plan = _long_plan()
    for sheet in (render_markdown(plan), render_html(plan)):
        assert "On a watch" in sheet
        assert "every turn from" in sheet and "--parts auto" in sheet
    few = plan.model_copy(update={"waypoints": [], "cues": CueSheet(cues=CUES, checked=True)})
    assert "On a watch" not in render_markdown(few)


def test_both_sheets_say_a_watch_will_cut_the_last_of_too_many_hazards() -> None:
    """No hazard is left out of the file, so nothing was said, and the watch drops the end."""
    long = _long_plan()
    for others in ([], [w for w in long.waypoints if w.kind == "water"]):
        hazards = _along("hazard", 230, long.route.length_m)
        places = sorted([*others, *hazards], key=lambda w: w.cum_dist_m)
        plan = long.model_copy(update={"waypoints": places, "cues": CueSheet()})
        said = f"will not show the last 30, from {hazards[200].cum_dist_m / 1000:.1f} km on"
        assert said in render_markdown(plan) and said in render_html(plan)
        written = export_plan(plan, "fit")
        assert written.points == 230 and any(said in note for note in written.notes)


def test_the_export_command_writes_the_parts_and_counts_what_is_in_each(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from longrun.cli.main import app

    stored = tmp_path / "plan.json"
    stored.write_text(_long_plan().model_dump_json(), "utf-8")
    run = CliRunner().invoke(
        app, ["export", str(stored), "--fit", "--parts", "auto", "--out", str(tmp_path / "r.fit")]
    )
    assert run.exit_code == 0, run.output
    assert sorted(p.name for p in tmp_path.glob("*.fit")) == ["r-1of2.fit", "r-2of2.fit"]

    gpx = CliRunner().invoke(
        app, ["export", str(stored), "--gpx", "--out", str(tmp_path / "r.gpx")]
    )
    count = (tmp_path / "r.gpx").read_text("utf-8").count("<wpt ")
    assert count == 213 + 9 and f"{count} waypoint(s)" in gpx.output


# --- the clock ----------------------------------------------------------------------------


def test_both_courses_store_the_instant_and_not_the_wall_clock() -> None:
    """07:00 in San Francisco on 15 March is 14:00 UTC. A plan's ETAs are naive local, and
    written straight out with a `Z` every arrival landed seven hours early on a watch."""
    fitdecode = pytest.importorskip("fitdecode")
    route = _route()
    body, _ = tcx_course(route, [], etas=_etas(route))
    assert "<Time>2026-03-15T14:00:00Z</Time>" in body

    data, _ = fit_course(route, [], etas=_etas(route), utc_offset_hours=-8.0)
    record = next(
        f
        for f in fitdecode.FitReader(BytesIO(data))
        if isinstance(f, fitdecode.FitDataMessage) and f.name == "record"
    )
    assert record.get_value("timestamp").isoformat() == "2026-03-15T15:00:00+00:00", (
        "a stated offset wins over the one looked up from the coordinate"
    )


def test_a_course_title_is_never_cut_inside_a_character() -> None:
    fitdecode = pytest.importorskip("fitdecode")
    route = _route().model_copy(update={"name": "Kanagawa 神奈川の海岸"})
    data, _ = fit_course(route, [], etas=_etas(route))
    course = next(
        f
        for f in fitdecode.FitReader(BytesIO(data))
        if isinstance(f, fitdecode.FitDataMessage) and f.name == "course"
    )
    assert course.get_value("name") == "Kanagawa 神奈"


# --- distance markers ---------------------------------------------------------------------


def test_a_marker_is_where_the_distance_falls_and_not_at_the_next_point() -> None:
    route = _route(points=11, spacing_m=1000.0)
    etas = [START + timedelta(minutes=6 * i) for i in range(11)]
    miles = distance_markers(route, etas, Interval(1, "mi"))

    assert [m.label for m in miles] == ["1 mi", "2 mi", "3 mi", "4 mi", "5 mi", "6 mi"]
    assert miles[0].cum_dist_m == pytest.approx(1609.344)
    assert miles[0].position.lon == pytest.approx(-122.4194 + 1.609344 * 0.00114)
    assert miles[0].eta == START + timedelta(minutes=6 * 1.609344)


def test_no_marker_stands_on_the_finish() -> None:
    route = _route()
    assert [m.cum_dist_m for m in distance_markers(route, (), Interval(5))] == [5000.0]


def test_an_interval_says_its_unit_or_is_refused() -> None:
    assert parse_interval("5km") == Interval(5, "km")
    assert parse_interval("0.5 MI") == Interval(0.5, "mi")
    assert parse_interval("none") is None
    for text in ("5", "0km", "km", "-1km"):
        with pytest.raises(ValueError, match="not an interval"):
            parse_interval(text)


def test_a_marker_is_named_by_its_distance_on_the_watch() -> None:
    """The third marker on a course with one every 5 km is at 15, not at `KM3`."""
    route = _route(points=201)
    markers = distance_markers(route, _etas(route), Interval(5))
    data, _ = fit_course(route, markers, etas=_etas(route))
    assert _course_points(data) == [("mile_marker", n) for n in ("5KM", "10KM", "15KM")]


# --- one function for every door ----------------------------------------------------------


def _plan() -> Plan:
    route = _route()
    return Plan(
        id="p1",
        request=PlanRequest(mode="repair", date=START.date(), start_time=START.time()),
        route=route.model_copy(update={"name": "Bay / loop", "source": "generated"}),
        etas=_etas(route),
        waypoints=[_far_waypoint(route)],
        cues=CueSheet(cues=CUES, checked=True),
    )


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_plan_exports_in_every_format(fmt: str) -> None:
    out = export_plan(_plan(), fmt)  # type: ignore[arg-type]
    assert out.body
    assert out.filename == f"Bay-loop.{fmt}", "a name a filesystem and a header both take"


def test_the_exported_gpx_has_the_markers_and_the_map_credit() -> None:
    text = export_plan(_plan(), "gpx").body.decode("utf-8")
    assert "<name>5 km</name>" in text and "<type>marker</type>" in text
    assert "<type>bailout</type>" in text
    assert "OpenStreetMap contributors" in text, "scope 14, on a file that travels alone"
    assert "5 km" not in export_plan(_plan(), "gpx", markers=None).body.decode("utf-8")


def test_a_runners_own_line_carries_no_credit_for_a_map_nobody_read() -> None:
    plan = _plan()
    own = plan.model_copy(update={"route": plan.route.model_copy(update={"source": "imported"})})
    assert "copyright" not in export_plan(own, "gpx").body.decode("utf-8")


def test_a_course_with_no_turns_says_why() -> None:
    plan = _plan().model_copy(update={"cues": CueSheet(reason="nobody asked")})
    assert any("no turns: nobody asked" in note for note in export_plan(plan, "fit").notes)


def _tool(name: str) -> Any:
    pytest.importorskip("mcp.server.mcpserver", reason="the `tools` extra is not installed")
    from longrun.tools.server import build_server

    return next(t for t in build_server()._tool_manager.list_tools() if t.name == name)


def test_the_command_and_the_tool_write_the_same_file(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from longrun.cli.main import app

    stored = tmp_path / "plan.json"
    stored.write_text(_plan().model_dump_json(), encoding="utf-8")
    ran = CliRunner().invoke(
        app, ["export", str(stored), "--tcx", "--markers", "1mi", "--out", str(tmp_path / "a.tcx")]
    )
    assert ran.exit_code == 0, ran.output
    answer = _tool("export").fn(
        plan_path=str(stored), format="tcx", destination=str(tmp_path / "b.tcx"), markers="1mi"
    )
    assert answer["checked"] is True
    written = (tmp_path / "a.tcx").read_bytes()
    assert written == (tmp_path / "b.tcx").read_bytes()
    assert b"<Name>1MI</Name>" in written and b"<PointType>Left</PointType>" in written

    refused = _tool("export").fn(plan_path=str(stored), format="kml", destination="x")
    assert refused["checked"] is False and "kml" in refused["reason"]


def test_the_marker_tool_has_the_plans_own_arrivals(tmp_path: Path) -> None:
    stored = tmp_path / "plan.json"
    stored.write_text(_plan().model_dump_json(), encoding="utf-8")
    (marker,) = _tool("distance_markers").fn(path=str(stored), interval="5km")["markers"]
    assert (marker["label"], marker["at_m"]) == ("5 km", 5000.0)
    assert marker["eta"] == "2026-03-15T07:25:00"


# --- a signal to cross at ------------------------------------------------------------------


def _with_a_signal() -> Plan:
    route = _route()
    signal = PlanWaypoint(
        position=LatLon(lat=37.7750, lon=-122.4194 + 23 * 0.00114),
        kind="crossing",
        label="cross Main Street at the signal at km 2.31",
        cum_dist_m=2310.0,
        scorer="crossings",
    )
    return _plan_of(route, [signal])


def _plan_of(route: Route, waypoints: list[PlanWaypoint], cues: CueSheet | None = None) -> Plan:
    return Plan(
        id="p",
        request=PlanRequest(mode="repair", date=START.date()),
        route=route,
        segments=[],
        etas=_etas(route),
        waypoints=waypoints,
        cues=cues or CueSheet(checked=False, reason="nobody asked"),
    )


SAID = "cross Main Street at the signal at km 2.31"


@pytest.mark.parametrize("fmt", sorted(FORMATS))
def test_every_file_a_runner_is_handed_says_where_to_cross(fmt: str) -> None:
    """The crossing counts as signalized only because they are told (ADR 0002, addendum)."""
    out = export_plan(_with_a_signal(), fmt).body
    text = out.decode("latin-1") if isinstance(out, bytes) else out

    # A watch shows the name of a point, in some ten characters. The prefix is what tells it
    # from a turn, and the whole of it is in the notes where the format has any.
    assert (short_name("crossing", 1) if fmt == "fit" else SAID) in text
    assert fmt != "tcx" or f"<Name>{short_name('crossing', 1)}</Name>" in text


def test_the_turn_list_has_the_signals_among_the_turns() -> None:
    cues = CueSheet(
        checked=True,
        cues=[
            Cue(cum_dist_m=1000.0, manoeuvre="left", street_name="First Avenue"),
            Cue(cum_dist_m=5000.0, manoeuvre="right", street_name="Second Avenue"),
        ],
    )
    plan = _plan_of(_route(), _with_a_signal().waypoints, cues)

    for sheet in (render_markdown(plan), render_html(plan)):
        listed = sheet[sheet.index("First Avenue") :]
        assert listed.index(SAID) < listed.index("Second Avenue")


def test_a_signal_to_cross_at_is_never_what_is_dropped_for_room() -> None:
    taps = [
        PlanWaypoint(
            position=LatLon(lat=37.7749, lon=-122.4194),
            kind="water",
            label=f"tap {i}",
            cum_dist_m=i * 30.0,
            scorer="services",
        )
        for i in range(DEVICE_COURSE_POINT_MAX + 50)
    ]
    points = course_points([*taps, *_with_a_signal().waypoints])

    chosen = choose(points)

    assert len(chosen.kept) <= DEVICE_COURSE_POINT_MAX
    assert "crossing" in {p.kind for p in chosen.kept}
