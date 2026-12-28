"""Where a departure reaches the runner: the sheet, the GPX and the FIT course (M26.11).

Scope 9 asks for "bailout and crew points with times". The sheet listed the segments with
no exit and never the exits themselves; these are the places a board now shows up, each
checked on a plan built by hand so the assertion is about the rendering, not a pipeline.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree

import pytest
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
from longrun.core.models.transit import BoardLine, DepartureBoard, bound_for
from longrun.core.models.waypoint import PlanWaypoint
from longrun.core.plan.metrics import PLAN_DETOUR_REASON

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

    assert "**At the finish:** Embarcadero, reached ~18:09 at the soonest." in sheet
    assert "- Blue-S to Daly City: 18:12, 18:32; last tonight 00:57" in sheet
    assert "outside the window gtfs-t@72 declares" in sheet


def test_the_markdown_sheet_lists_every_bailout_with_its_time_and_walk() -> None:
    """At the stop = the waypoint's ETA plus the walk: 240 m at 1.2 m/s is 3 min 20 s."""
    sheet = render_markdown(_plan())

    assert "| km | at the stop | station | straight line | next departures |" in sheet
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
    # OSM has clinics nobody has named, and the kind of place is not what one is called.
    assert "urgent care:** one with no name on the map, 26 m" in sheet(1, ("medical", 26.0))
    assert "No urgent care was found within 2 km of the route." in sheet(0)
    assert "Urgent care: not established." in sheet(None)


@pytest.mark.parametrize(
    ("name", "whom"),
    [
        ("San Francisco VA Medical Center", " (veterans; anybody in an emergency)"),
        ("Veterans Memorial Hospital", ""),
        ("UCSF Benioff Children's Hospital", " (children; anybody in an emergency)"),
        ("Nevada Regional Medical Center", ""),
    ],
)
def test_a_veterans_hospital_says_whom_it_is_for(name: str, whom: str) -> None:
    from longrun.core.scorers.services import who_for

    assert who_for(name) == whom


def test_a_board_nobody_could_read_is_said_rather_than_left_out() -> None:
    sheet = render_markdown(_plan(unread=True))
    assert "Departures at the finish were not read: 1 of 1 stop(s): no timetable" in sheet


def test_the_sheet_says_once_that_no_detour_was_measured() -> None:
    plan = _plan()
    unmeasured = {"detour_ratio": None, "shortest_legal_m": None}
    plan.metrics = {**unmeasured, "reasons": [PLAN_DETOUR_REASON]}
    sheet = render_markdown(plan)
    assert PLAN_DETOUR_REASON in sheet and "legal route: not measured" not in sheet
    plan.metrics = unmeasured
    assert "legal route: not measured" in render_markdown(plan)


def test_why_the_finish_was_not_read_is_said_once() -> None:
    """Lenexa's sheet gave the end of one timetable three times in twenty lines."""
    why = "gtfs-t's services at this stop ended 2026-12-31, before 2027-01-04"
    plan = _plan(unread=True)
    board = _board(checked=False, lines=[], caveat=None, reason=why)
    board = board.model_copy(update={"reason_code": "date_outside_calendar"})
    plan.results[0] = ScorerResult(name="transit", departures=[board])
    entry = plan.coverage.entries[0].model_copy(update={"reason": f"1 of 1 stop(s): {why}"})
    plan.coverage.entries[0] = entry
    out = render_markdown(plan).split("## Getting out")[1].split("\n## ")[0]
    assert out.count(why) == 1 and f"- no departures read: {why}" in out


@pytest.mark.parametrize(
    ("route", "headsign", "said"),
    [
        ("27", "27 - 27th Street/ TO VAN BRUNT", "27 to 27th Street/ TO VAN BRUNT"),
        ("11", "11-NORTHEAST-WESTSIDE/TO MCC", "11 to NORTHEAST-WESTSIDE/TO MCC"),
        ("27", "27th Street", "27 to 27th Street"),
        ("1", "1", "1 to 1"),
        ("Red Line", "Alewife", "Red Line to Alewife"),
    ],
)
def test_a_line_says_its_number_once(route: str, headsign: str, said: str) -> None:
    assert bound_for(route, headsign) == said


def test_the_feeds_credit_and_terms_are_printed_from_the_board() -> None:
    """MassDOT's terms require the credit to be printed; nothing in `core/` names the agency."""
    sheet = render_markdown(_plan())
    assert (
        "- Transit schedule gtfs-t@72: Schedule data provided by An Agency; "
        "An Agency Developer Licence" in sheet
    )
    assert "LICENCE NOT RECORDED" not in sheet


@pytest.mark.parametrize(
    ("terms", "said"),
    [
        ({"licence_url": "https://a.example/terms"}, "terms at https://a.example/terms"),
        ({"licence": "The Terms", "licence_url": "https://a.example/terms"}, "The Terms"),
        (
            {"licence": "the agency publishes no terms; looked for on 2026-12-26 at a.example"},
            "the agency publishes no terms; looked for on 2026-12-26 at a.example",
        ),
        ({"licence": "The Terms", "attribution": "By leave of A."}, "By leave of A. The Terms"),
        ({}, "terms not recorded"),
    ],
)
def test_a_feeds_terms_are_said_wherever_its_departures_are(
    terms: dict[str, str], said: str, tmp_path: Path
) -> None:
    """ADR 0135: nine feeds had a link to their terms and the sheet printed "terms not recorded",
    and a GPX and a TCX carried an agency's times without its credit."""
    from longrun.core.export.formats import export_plan

    plan = _plan()
    bare = {"licence": None, "licence_url": None, "attribution": None}
    board = _board().model_copy(update={**bare, **terms})
    plan.results[0] = ScorerResult(name="transit", departures=[board])
    start = datetime(2026, 9, 12, 17, 30)
    plan.etas = [start + timedelta(seconds=30 * i) for i in range(len(plan.route.points))]
    line = f"Transit schedule gtfs-t@72: {said}"
    for fmt in ("md", "html", "gpx", "tcx"):
        written = export_plan(plan, fmt).body.decode("utf-8")  # type: ignore[arg-type]
        assert line in written, fmt
    path = tmp_path / "plan.json"
    path.write_text(plan.model_dump_json(), encoding="utf-8")
    from longrun.api.library import _attribution

    assert _attribution(path)["credits"] == [line]


def test_a_tcx_puts_the_credit_between_its_track_and_its_points() -> None:
    """`Course_t` is a sequence, and a file with `Notes` anywhere else is refused by a device."""
    from longrun.core.export.formats import export_plan

    plan = _plan()
    start = datetime(2026, 9, 12, 17, 30)
    plan.etas = [start + timedelta(seconds=30 * i) for i in range(len(plan.route.points))]
    [course] = ElementTree.fromstring(export_plan(plan, "tcx").body)[0]
    order = [child.tag.rpartition("}")[2] for child in course]
    assert order[:5] == ["Name", "Lap", "Track", "Notes", "CoursePoint"]
    assert order.count("Notes") == 1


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

    plan = _plan()
    start = datetime(2026, 9, 12, 17, 30)
    etas = [start + timedelta(seconds=30 * i) for i in range(len(plan.route.points))]
    plan_path.write_text(plan.model_copy(update={"etas": etas}).model_dump_json(), encoding="utf-8")

    result = CliRunner().invoke(
        app, ["export", str(plan_path), "--fit", "--out", str(tmp_path / "course.fit")]
    )

    assert result.exit_code == 0, result.output
    assert "departures are not carried on a FIT course point" in result.output
