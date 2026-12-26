"""`route_diff` and `result_diff` (scope 7.8).

`diff.py` has had no unit test since it was written in M5.7 - it was exercised only through
the `route_diff` MCP tool and one call inside `check_10_locks_intact`. M10 adds `result_diff`
and gives both halves the tests the module never had.
"""

from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path

import pytest

from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.plan import Plan
from longrun.core.models.request import PlanRequest
from longrun.core.plan.diff import (
    SAME_LINE_M,
    not_compared,
    place_along,
    plan_diff,
    result_diff,
    route_diff,
    score_deltas,
)

MEASURED_AT = datetime(2026, 3, 15, 7, 30)


def _route(lat: float = 37.7749, points: int = 11) -> Route:
    return Route(
        id="r",
        points=[
            RoutePoint(lat=lat, lon=-122.4194 + i * 0.00114, cum_dist_m=i * 100.0)
            for i in range(points)
        ],
    )


def _flag(code: str, kind: FlagKind = FlagKind.SOFT, segment: str = "s0") -> Flag:
    return Flag(
        scorer="closures",
        segment_id=segment,
        kind=kind,
        tier=Tier.SAFETY,
        severity=1.0,
        reason_code=code,
    )


def _ran(name: str, *flags: Flag, silent: str | None = None, spoke: str = "City") -> ScorerResult:
    """A scorer that measured something. `silent` names a jurisdiction that did not answer."""
    asked = [CoverageEntry(source=name, kind=name, checked=True, jurisdiction=spoke)]
    if silent:
        asked.append(CoverageEntry(source=name, kind=name, checked=False, jurisdiction=silent))
    return ScorerResult(
        name=name,
        measurements=[SegmentMeasurement(segment_id="s0", values={"found": len(flags)})],
        flags=list(flags),
        coverage=asked,
    )


# --- route_diff, which had no test at all -----------------------------------------------


def test_the_same_line_compared_with_itself_reports_no_difference() -> None:
    diff = route_diff(_route(), _route())
    assert diff.spans == []
    assert diff.length_delta_m == 0.0
    assert diff.shared_fraction == 1.0
    assert diff.summary() == "same line; +0 m"


def test_a_route_that_moves_sideways_reports_a_span() -> None:
    """One degree of latitude is ~111 km, so this is ~111 m north - well over SAME_LINE_M."""
    diff = route_diff(_route(), _route(lat=37.7749 + 0.001))
    assert diff.spans, f"a {0.001 * 111_000:.0f} m offset is more than {SAME_LINE_M} m"
    assert diff.shared_fraction == 0.0


def test_a_sparse_drawing_of_the_same_street_is_the_same_line() -> None:
    """A GPX with a kilometre between points is the street its densified copy is."""
    dense = _route()
    sparse = Route(id="s", points=[dense.points[0], dense.points[-1]])
    assert route_diff(dense, sparse).spans == []
    assert route_diff(sparse, dense).spans == []


# --- plan_diff: the difference, and what each scorer says there --------------------------


def _plan(route: Route, *flags: Flag) -> Plan:
    from longrun.core.geo.segments import segment_route

    return Plan(
        id="p",
        request=PlanRequest(mode="repair", date=MEASURED_AT.date(), start_time=MEASURED_AT.time()),
        route=route,
        segments=segment_route(route, max_len_m=100.0),
        results=[_ran("closures", *flags)],
    )


def _bent(start: int, end: int, points: int = 31) -> Route:
    """The straight line, ~111 m to the north between two points."""
    line = _route(points=points)
    return Route(
        id="b",
        points=[
            p.model_copy(update={"lat": p.lat + 0.001}) if start <= i <= end else p
            for i, p in enumerate(line.points)
        ],
    )


def test_each_difference_carries_the_scores_of_its_own_ground() -> None:
    """Scope 7.8: "geometry plus per-difference score deltas". The flag at the start is on
    ground both plans run, so it belongs to neither difference."""
    plan = _plan(
        _route(points=31), _flag("closed", FlagKind.HARD, "s00008"), _flag("far", segment="s00000")
    )
    other = _plan(_bent(6, 12), _flag("muddy", segment="s00009"), _flag("far", segment="s00000"))

    (span,) = plan_diff(plan, other).spans
    assert span.start_m == 500.0 and span.end_m == 1300.0
    assert (span.b_start_m, span.b_end_m) == (500.0, 1300.0)
    (delta,) = span.scores
    assert (delta.scorer, delta.hard, delta.soft) == ("closures", -1, 1)
    assert "closures -1 hard, +1 soft" in span.line()


def test_a_spur_only_the_second_plan_runs_is_a_difference() -> None:
    """Every point of the first line is on the second, so reading one way finds nothing."""
    line = _route(points=31)
    out = [
        RoutePoint(lat=37.7749 + 0.001 * i, lon=line.points[15].lon, cum_dist_m=0.0)
        for i in (1, 2, 1)
    ]
    points = [*line.points[:16], *out, *line.points[15:]]
    spur = Route(
        id="spur",
        points=[p.model_copy(update={"cum_dist_m": i * 100.0}) for i, p in enumerate(points)],
    )
    diff = route_diff(line, spur)
    assert diff.spans == []
    (added,) = diff.added
    assert (added.start_m, added.end_m, added.length_m) == (1500.0, 1500.0, 400.0)
    assert diff.summary() == "1 stretch(es) added, 0.40 km; +400 m overall"
    (span,) = plan_diff(_plan(line), _plan(spur)).spans
    assert span.start_m == span.end_m == 1500.0
    assert (span.b_start_m, span.b_end_m) == (1500.0, 1900.0)
    assert span.length_delta_m == 400.0


def _along(*places: tuple[float, float]) -> Route:
    """A line through these places, metres east and north, with no point between them."""
    lat, lon = 42.0, -71.0
    east = 111_195.0 * math.cos(math.radians(lat))
    at, points = 0.0, []
    for i, (x, y) in enumerate(places):
        at += math.dist(places[i - 1], (x, y)) if i else 0.0
        points.append(RoutePoint(lat=lat + y / 111_195.0, lon=lon + x / east, cum_dist_m=at))
    return Route(id="r", points=points)


def test_a_spur_in_the_middle_of_a_long_straight_edge_is_where_it_is() -> None:
    """It was said to be at 0.00 km: the first line has no point within reach of it."""
    straight = [(400.0 * i, 0.0) for i in range(11)]
    out = [(1800.0, 0.0), (1800.0, 100.0), (1800.0, 0.0)]
    (added,) = route_diff(_along(*straight), _along(*straight[:5], *out, *straight[5:])).added
    assert (added.start_m, added.end_m) == pytest.approx((1800.0, 1800.0), abs=1.0)
    assert added.length_m == pytest.approx(200.0, abs=1.0)


def test_a_place_an_out_and_back_passes_twice_is_the_one_expected() -> None:
    line = _along((0.0, 0.0), (1000.0, 0.0), (0.0, 0.0))
    for x in (400.0, 995.0):
        spot = _along((x, 3.0), (x, 99.0)).points[0]
        assert place_along(line, spot.lat, spot.lon, 0.0) == pytest.approx(x, abs=1.0)
        assert place_along(line, spot.lat, spot.lon, 2000.0) == pytest.approx(2000 - x, abs=1.0)
    off = _along((400.0, 30.0), (400.0, 99.0)).points[0]
    assert place_along(line, off.lat, off.lon, 0.0) is None


def test_the_parts_of_a_comparison_make_the_whole() -> None:
    """A reroute that added a crossing was said to have taken one away at another place: the first
    plan's stretch reached into the difference from ground that both run (results/161)."""
    shared = _flag("crossing", FlagKind.HARD, "s00004")
    before = _plan(_route(points=31), shared)
    after = _plan(_bent(6, 12), shared, _flag("crossing", FlagKind.HARD, "s00009"))
    found = plan_diff(before, after)
    assert [(d.hard, d.soft) for span in found.spans for d in span.scores] == [(1, 0)]
    assert found.elsewhere == ()

    # A flag on the road both run is said to be there, and not left for the reader to add up.
    late = _plan(_bent(6, 12), shared, _flag("late", segment="s00025"))
    found = plan_diff(before, late)
    assert found.spans[0].scores == ()
    assert "on the rest of the line: closures +1 soft" in found.lines()


def test_the_same_streets_run_twice_are_not_called_the_same_line() -> None:
    line = _route()
    back = [p.model_copy(update={"cum_dist_m": 2000.0 - p.cum_dist_m}) for p in line.points]
    there_and_back = Route(id="back", points=[*line.points, *back[-2::-1]])
    diff = route_diff(line, there_and_back)
    assert (diff.spans, diff.added) == ([], [])
    assert diff.summary() == "same streets; +1000 m"


def test_the_diff_command_reads_plans_and_says_when_it_only_has_lines(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from longrun.cli.main import app
    from longrun.core.geo.gpx import gpx_write

    a, b, line = tmp_path / "a.json", tmp_path / "b.json", tmp_path / "b.gpx"
    a.write_text(
        _plan(_route(points=31), _flag("closed", segment="s00008")).model_dump_json(), "utf-8"
    )
    b.write_text(_plan(_bent(6, 12)).model_dump_json(), "utf-8")
    gpx_write(_bent(6, 12), line)

    plans = CliRunner().invoke(app, ["diff", str(a), str(b)])
    assert plans.exit_code == 0, plans.output
    assert "closures -1 soft" in plans.output

    lines = CliRunner().invoke(app, ["diff", str(a), str(line)])
    assert lines.exit_code == 0, lines.output
    assert "1 difference(s)" in lines.output
    assert "no scores compared" in lines.output


# --- result_diff ------------------------------------------------------------------------


def test_a_closure_that_appeared_since_the_plan_was_made_is_named() -> None:
    """The reason a refresh reports anything at all: ADR 0013 lets closures hard-fail, so a
    new one is the single most important thing a refresh can tell you."""
    before = [_ran("closures")]
    after = [_ran("closures", _flag("road_closed", FlagKind.HARD))]

    delta = result_diff(before, after).scorers[0]
    assert delta.appeared == ("road_closed",)
    assert delta.resolved == ()
    assert (delta.hard_before, delta.hard_after) == (0, 1)
    assert delta.moved
    assert "road_closed" in delta.line()


def test_a_closure_that_has_gone_is_named_too() -> None:
    before = [_ran("closures", _flag("road_closed", FlagKind.HARD))]
    after = [_ran("closures")]

    delta = result_diff(before, after).scorers[0]
    assert delta.resolved == ("road_closed",)
    assert (delta.hard_before, delta.hard_after) == (1, 0)


def test_the_same_flag_on_a_different_segment_is_not_a_change() -> None:
    """Keyed on reason_code alone. Segment ids shift if the ways layer was reloaded, and a
    report that dissolved into every renumbering would be unreadable exactly when it matters.
    The counts still move if the number of flags moves."""
    before = [ScorerResult(name="closures", flags=[_flag("road_closed", segment="s0")])]
    after = [ScorerResult(name="closures", flags=[_flag("road_closed", segment="s7")])]

    delta = result_diff(before, after).scorers[0]
    assert delta.appeared == ()
    assert delta.resolved == ()
    assert not delta.moved


def test_a_carried_scorer_says_so_rather_than_saying_nothing_changed() -> None:
    """ "No change" and "not re-checked" are different claims and must not render alike."""
    before = [ScorerResult(name="legality")]
    after = [ScorerResult(name="legality", carried_from=MEASURED_AT)]

    delta = result_diff(before, after).scorers[0]
    assert delta.carried
    assert not delta.moved


def test_a_scorer_that_stopped_reporting_is_not_dropped_from_the_diff() -> None:
    """A scorer present before and absent after is itself a change worth seeing."""
    before = [ScorerResult(name="closures", flags=[_flag("road_closed")])]
    after: list[ScorerResult] = []

    diff = result_diff(before, after)
    assert [d.name for d in diff.scorers] == ["closures"]
    assert "closures: not scored the second time, so its 1 flag(s) may still be" in diff.summary()


@pytest.mark.parametrize(
    "stopped",
    [
        ScorerResult(name="closures"),
        ScorerResult(
            name="closures",
            measurements=[SegmentMeasurement(segment_id="s0", values={"closures": 0})],
            coverage=[CoverageEntry(source="closures", kind="closures", checked=False)],
        ),
    ],
    ids=["empty", "every source down"],
)
def test_a_scorer_that_did_not_run_has_not_cleared_the_road(stopped: ScorerResult) -> None:
    """An empty result has no flags, and so does a clear road. The diff called both "gone"."""
    closed = _ran("closures", _flag("road_closed", FlagKind.HARD))
    after = result_diff([closed], [stopped])
    assert after.moved == ()
    assert "gone" not in after.summary() and "not scored the second time" in after.summary()

    before = result_diff([stopped], [closed]).summary()
    assert "not scored the first time; now 1 hard, 0 soft (road_closed)" in before
    assert result_diff([stopped], [stopped]).summary().endswith("not scored either time: closures")

    assert score_deltas([closed], [stopped]) == [] == score_deltas([stopped], [closed])
    assert not_compared([closed], [stopped]) == ["closures"]
    assert not_compared([closed], [closed]) == []


def test_a_flag_missing_because_one_source_went_quiet_is_not_called_gone() -> None:
    was = _ran("closures", _flag("road_closed"), spoke="County")
    now = _ran("closures", silent="County")
    line = result_diff([was], [now]).scorers[0].line()
    assert "not seen again: road_closed" in line and "gone" not in line
    assert "no answer this time from County" in line


def test_a_place_in_a_diff_does_not_call_an_unscored_plan_the_same() -> None:
    plan = _plan(_route(points=31), _flag("closed", FlagKind.HARD, "s00008"))
    blank = _plan(_bent(6, 12)).model_copy(update={"results": [ScorerResult(name="closures")]})
    lines = plan_diff(plan, blank).lines()
    assert "no scorer that ran on both differs" in lines[1]
    assert not any("-1 hard" in line for line in lines)


def test_an_unchanged_scoring_says_so_once_rather_than_twenty_one_times() -> None:
    results = [_ran(name) for name in ("legality", "closures", "lighting")]
    diff = result_diff(results, results)
    assert diff.moved == ()
    assert diff.summary() == "no scorer changed its flags"


def test_the_route_diff_tool_scores_plans_and_says_when_it_could_not(tmp_path: Path) -> None:
    pytest.importorskip("mcp.server.mcpserver", reason="the `tools` extra is not installed")
    from longrun.core.geo.gpx import gpx_write
    from longrun.tools.server import build_server

    tool = next(t for t in build_server()._tool_manager.list_tools() if t.name == "route_diff")
    a, b, line = tmp_path / "a.json", tmp_path / "b.json", tmp_path / "b.gpx"
    a.write_text(
        _plan(_route(points=31), _flag("closed", segment="s00008")).model_dump_json(), "utf-8"
    )
    b.write_text(_plan(_bent(6, 12)).model_dump_json(), "utf-8")
    gpx_write(_bent(6, 12), line)

    scored = tool.fn(a=str(a), b=str(b))
    assert scored["scored"] is True
    assert scored["spans"][0]["scores"][0]["soft"] == -1
    assert scored["elsewhere"] == []
    b.write_text(_plan(_bent(6, 12), _flag("late", segment="s00025")).model_dump_json(), "utf-8")
    assert tool.fn(a=str(a), b=str(b))["elsewhere"][0]["soft"] == 1, "as the CLI says it"
    assert tool.fn(a=str(a), b=str(line))["scored"] is False
