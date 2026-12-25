"""Where a departure reaches the runner: the sheet, the GPX and the FIT course (M26.11).

Scope 9 asks for "bailout and crew points with times". The sheet listed the segments with
no exit and never the exits themselves; these are the places a board now shows up, each
checked on a plan built by hand so the assertion is about the rendering, not a pipeline.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.export.sheet_html import render_html
from longrun.core.export.sheet_md import render_markdown
from longrun.core.geo.gpx import gpx_string
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.models.measurement import ScorerResult, SegmentMeasurement
from longrun.core.models.plan import Plan
from longrun.core.models.request import PlanRequest
from longrun.core.models.transit import BoardLine, DepartureBoard
from longrun.core.models.waypoint import PlanWaypoint

ARRIVE = datetime(2026, 9, 12, 18, 9)


def _board(**override: object) -> DepartureBoard:
    values: dict[str, object] = {
        "stop_key": "t:P1",
        "station": "Embarcadero",
        "arrive_at": ARRIVE,
        "checked": True,
        "lines": [
            BoardLine(
                route="Blue-S",
                mode="subway",
                headsign="Daly City",
                next=[datetime(2026, 9, 12, 18, 12), datetime(2026, 9, 12, 18, 32)],
                last=datetime(2026, 9, 13, 0, 57),
            )
        ],
        "caveat": "outside the window gtfs-t@72 declares, 2026-01-12 to 2026-08-30",
        "vintage": "gtfs-t@72",
        "licence": "An Agency Developer Licence",
        "attribution": "Schedule data provided by An Agency",
    }
    values.update(override)
    return DepartureBoard.model_validate(values)


def _plan(*, unread: bool = False) -> Plan:
    route = Route(
        id="r",
        points=[
            RoutePoint(lat=37.79, lon=-122.40 + i * 0.001, cum_dist_m=i * 88.0, ele_m=5.0)
            for i in range(20)
        ],
    )
    bailout = PlanWaypoint(
        position=LatLon(lat=37.7935, lon=-122.395),
        kind="bailout",
        label="Embarcadero",
        cum_dist_m=1200.0,
        scorer="bailouts",
        offset_m=240.0,
        eta=datetime(2026, 9, 12, 17, 50),
        detail="Blue-S to Daly City 17:55, 18:12",
    )
    coverage = CoverageManifest(
        entries=[
            CoverageEntry(
                source="transit_timetable",
                kind="transit_departures",
                checked=not unread,
                reason="1 of 1 stop(s): no timetable was frozen for this corridor"
                if unread
                else None,
            )
        ]
    )
    return Plan(
        id="p",
        request=PlanRequest(mode="repair", date=date(2026, 9, 12)),
        route=route,
        results=[
            ScorerResult(name="transit", departures=[] if unread else [_board()]),
            ScorerResult(name="bailouts", waypoints=[bailout]),
        ],
        waypoints=[bailout],
        coverage=coverage,
    )


def test_the_markdown_sheet_says_when_the_next_train_leaves_the_finish() -> None:
    sheet = render_markdown(_plan())

    assert "**At the finish:** Embarcadero, reached ~18:09 on foot." in sheet
    assert "- Blue-S to Daly City: 18:12, 18:32; last tonight 00:57" in sheet
    assert "outside the window gtfs-t@72 declares" in sheet


def test_the_markdown_sheet_lists_every_bailout_with_its_time_and_walk() -> None:
    """At the stop = the waypoint's ETA plus the walk: 240 m at 1.2 m/s is 3 min 20 s."""
    sheet = render_markdown(_plan())

    assert "| km | at the stop | station | walk | next departures |" in sheet
    assert "| 1.2 | 17:53 | Embarcadero | 240 m | Blue-S to Daly City 17:55, 18:12 |" in sheet


def test_the_sheet_names_the_nearest_urgent_care_with_its_distance() -> None:
    """Boston's plan found eighteen within 2 km and the text sheet named none (results/90)."""
    from longrun.core.scorers._common import ROUTE_SUMMARY_ID

    def sheet(count: int | None, *places: tuple[str, float]) -> str:
        plan = _plan()
        values = {} if count is None else {"medical_count": count}
        summary = SegmentMeasurement(segment_id=ROUTE_SUMMARY_ID, values=values)
        plan.results.append(ScorerResult(name="services_along", measurements=[summary]))
        plan.waypoints += [
            PlanWaypoint(
                position=LatLon(lat=37.79, lon=-122.4),
                kind="medical",
                label=label,
                cum_dist_m=900.0,
                scorer="services_along",
                offset_m=away,
            )
            for label, away in places
        ]
        return render_markdown(plan)

    said = sheet(18, ("Further", 700.0), ("Mass General", 412.4))
    assert (
        "**Nearest urgent care:** Mass General, 412 m from the route at 0.9 km; "
        "17 more within 2 km of the route." in said
    )
    assert "No urgent care was found within 2 km of the route." in sheet(0)
    assert "Urgent care: not established." in sheet(None)


def test_a_board_nobody_could_read_is_said_rather_than_left_out() -> None:
    sheet = render_markdown(_plan(unread=True))
    assert "Departures transit departures: not read - 1 of 1 stop(s): no timetable" in sheet


def test_the_feeds_credit_and_terms_are_printed_from_the_board() -> None:
    """MassDOT's terms require the credit to be printed; nothing in `core/` names the agency."""
    sheet = render_markdown(_plan())
    assert (
        "- Transit schedule gtfs-t@72: Schedule data provided by An Agency; "
        "An Agency Developer Licence" in sheet
    )
    assert "LICENCE NOT RECORDED" not in sheet


def test_the_html_sheet_has_the_same_getting_out_section() -> None:
    html = render_html(_plan())

    assert "<h2>Getting out" in html
    assert "Blue-S to Daly City: 18:12, 18:32; last tonight 00:57" in html
    assert "<td>17:53</td>" in html and "<td>240 m</td>" in html
    assert "Schedule data provided by An Agency" in html


def test_a_gpx_waypoint_carries_its_departures_as_a_description() -> None:
    plan = _plan()
    text = gpx_string(plan.route, [(w.position, w.label, w.kind, w.detail) for w in plan.waypoints])

    assert "<desc>Blue-S to Daly City 17:55, 18:12</desc>" in text
    assert "<desc>" not in gpx_string(
        plan.route, [(w.position, w.label, w.kind) for w in plan.waypoints]
    )


def test_a_fit_course_says_it_cannot_carry_departures(tmp_path: Path) -> None:
    plan_path = tmp_path / "plan.json"
    from datetime import timedelta

    plan = _plan()
    start = datetime(2026, 9, 12, 17, 30)
    etas = [start + timedelta(seconds=30 * i) for i in range(len(plan.route.points))]
    plan_path.write_text(plan.model_copy(update={"etas": etas}).model_dump_json(), encoding="utf-8")

    result = CliRunner().invoke(
        app, ["export", str(plan_path), "--fit", "--out", str(tmp_path / "course.fit")]
    )

    assert result.exit_code == 0, result.output
    assert "departures are not carried on a FIT course point" in result.output
