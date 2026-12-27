"""Verification, plan sheet, attribution and scratchpad (scope 3.6, 7.9, 9, 14).

The recurring theme: a missing input must never read as a pass. Check 6 skipping because
no closure adapter exists, and a coverage section that leads with what was *not* checked,
are the same idea applied twice.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from longrun.core.export import attribution
from longrun.core.export.sheet_md import render_markdown
from longrun.core.geo.dem import ElevationProfile, SustainedRun
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, Tier
from longrun.core.models.plan import Plan, TradeOff
from longrun.core.models.request import LockedRange, PlanRequest, TimeConstraints
from longrun.core.plan.scratchpad import Scratchpad
from longrun.core.verify.runner import gpx_verify

START = datetime(2026, 3, 15, 7, 30)


def _route(n: int = 21, step_deg: float = 0.0005) -> Route:
    """Points ~55 m apart, comfortably inside the 100 m gap check."""
    return Route(
        id="r",
        points=[
            RoutePoint(lat=37.77 + i * step_deg, lon=-122.4, cum_dist_m=i * 55.6) for i in range(n)
        ],
        name="Test route",
    )


def _request(**kwargs: object) -> PlanRequest:
    return PlanRequest(mode="repair", date=date(2026, 3, 15), **kwargs)  # type: ignore[arg-type]


def _flag(scorer: str, segment_id: str = "s00000", kind: FlagKind = FlagKind.HARD) -> Flag:
    return Flag(
        scorer=scorer,
        segment_id=segment_id,
        kind=kind,
        tier=Tier.SAFETY,
        severity=0.9,
        reason_code="rc",
    )


def _check(report: object, number: int) -> object:
    return next(c for c in report.results if c.number == number)  # type: ignore[attr-defined]


# --- verify: skips are not passes -------------------------------------------


def test_a_bare_route_skips_rather_than_passes_what_it_cannot_check() -> None:
    report = gpx_verify(_route(), _request())
    skipped = {c.number for c in report.skipped}
    assert {2, 4, 5, 6, 8, 10} <= skipped
    assert not any(c.status == "passed" for c in report.results if c.number in skipped)


def test_check_one_reads_back_what_would_be_written(monkeypatch: pytest.MonkeyPatch) -> None:
    """Scope 7.9: "valid GPX 1.1 XML". Counting points was all this did until M34."""
    assert _check(gpx_verify(_route(), _request()), 1).status == "passed"  # type: ignore[attr-defined]

    from longrun.core.verify import checks

    monkeypatch.setattr(checks, "gpx_string", lambda route: "<gpx><trk></gpx>")
    broken = _check(gpx_verify(_route(), _request()), 1)
    assert broken.status == "failed"  # type: ignore[attr-defined]
    assert "does not parse as XML" in broken.offenders[0]  # type: ignore[attr-defined]


def test_a_control_character_in_a_name_does_not_break_a_course() -> None:
    """XML 1.0 cannot hold one even escaped, and a route is named by whoever made the file."""
    from xml.etree import ElementTree

    from longrun.core.export.tcx import tcx_course
    from longrun.core.geo.gpx import gpx_string

    route = _route().model_copy(update={"name": "River\x0b loop"})
    etas = [START + timedelta(seconds=20 * i) for i in range(len(route.points))]
    assert "River loop" in gpx_string(route)
    ElementTree.fromstring(gpx_string(route))
    ElementTree.fromstring(tcx_course(route, [], etas=etas)[0].encode())
    assert _check(gpx_verify(route, _request()), 1).status == "passed"  # type: ignore[attr-defined]


def test_a_lock_the_reroute_respected_passes_check_ten() -> None:
    """Check 10 had never run: `gpx_verify` takes `original` and the pipeline never passed
    one, so every plan in this project's history reported it skipped."""
    original = _route()
    kept = original.model_copy(update={"id": "same"})
    request = _request(locked=[LockedRange(start_m=200.0, end_m=600.0, reason="chose B")])

    check = _check(gpx_verify(kept, request, original=original), 10)

    assert check.status == "passed"


def test_a_lock_the_reroute_drove_through_fails_check_ten_and_says_how_far() -> None:
    """The check used to search the *original* route for the lock, which is true by
    construction. What scope 7.9 asks is whether the line inside the lock moved."""
    original = _route()
    moved = original.model_copy(
        update={
            "points": [
                point.model_copy(
                    update={"lon": point.lon + (0.004 if 200 <= i * 55.6 <= 600 else 0)}
                )
                for i, point in enumerate(original.points)
            ]
        }
    )
    request = _request(locked=[LockedRange(start_m=200.0, end_m=600.0)])

    check = _check(gpx_verify(moved, request, original=original), 10)

    assert check.status == "failed"
    assert "moved by up to" in check.offenders[0]


def test_a_spur_added_inside_a_lock_fails_check_ten_and_one_at_its_end_does_not() -> None:
    """Every locked point is still on the line, so only the second route shows the change."""
    original = _route()
    at = 6
    corner = original.points[at]
    out = [corner.model_copy(update={"lon": corner.lon + 0.001 * i}) for i in (1, 2, 1)]
    points = [*original.points[: at + 1], *out, *original.points[at:]]
    spur = original.model_copy(
        update={
            "points": [p.model_copy(update={"cum_dist_m": i * 55.6}) for i, p in enumerate(points)]
        }
    )
    inside = _request(locked=[LockedRange(start_m=200.0, end_m=600.0)])
    ending = _request(locked=[LockedRange(start_m=100.0, end_m=corner.cum_dist_m)])

    check = _check(gpx_verify(spur, inside, original=original), 10)
    assert check.status == "failed"
    assert "added" in check.offenders[0]
    assert _check(gpx_verify(spur, ending, original=original), 10).status == "passed"


def _run(*lats: int) -> Route:
    """A line along one street through these points, numbered by their hundredth of a degree."""
    points = [RoutePoint(lat=37.77 + lats[0] * 0.01, lon=-122.4, cum_dist_m=0.0)]
    for start, stop in pairwise(lats):
        for step in range(1, 21):
            lat = 37.77 + (start + (stop - start) * step / 20) * 0.01
            gone = abs(lat - points[-1].lat) * 111_195.0
            points.append(RoutePoint(lat=lat, lon=-122.4, cum_dist_m=points[-1].cum_dist_m + gone))
    return Route(id="run", points=points)


@pytest.mark.parametrize(
    ("was", "now"),
    [
        ((0, 1, 0, 1), (0, 1)),
        ((0, 1), (0, 1, 0, 1)),
        ((1, 0, 1), (0, 1, 0, 1)),
        ((0, 1, 0, 1, 0), (0, 1, 0)),
        ((0, 1, 2), (2, 1, 0)),
    ],
    ids=[
        "out-and-back removed",
        "out-and-back added",
        "a leg added before",
        "a lap fewer",
        "the other way round",
    ],
)
def test_a_lock_on_the_same_streets_run_differently_fails_check_ten(
    was: tuple[int, ...], now: tuple[int, ...]
) -> None:
    """Every locked point is still on the line, so where it lies says nothing."""
    original = _run(*was)
    request = _request(locked=[LockedRange(start_m=0.0, end_m=original.length_m)])
    check = _check(gpx_verify(_run(*now), request, original=original), 10)
    assert check.status == "failed"
    assert "not run the same way" in check.offenders[0]


def test_a_lock_run_as_it_was_passes_whatever_is_added_around_it() -> None:
    original = _run(0, 1, 0, 1)
    length = original.length_m
    request = _request(locked=[LockedRange(start_m=length * 0.4, end_m=length * 0.9)])
    # The same points drawn more sparsely, with a lap before them.
    longer = _run(0, 1, 0, 1, 0, 1)
    sparse = longer.model_copy(update={"points": [*longer.points[::2]]})
    for route in (original.model_copy(update={"id": "x"}), sparse):
        assert _check(gpx_verify(route, request, original=original), 10).status == "passed"


# --- check 1, asked of a file --------------------------------------------------------------

_GPX = (
    '<gpx version="{version}" creator="t" xmlns="http://www.topografix.com/GPX/1/{minor}">'
    "{extra}<trk><trkseg>"
    '<trkpt lat="37.7700" lon="-122.4"><ele>1</ele><extensions><x xmlns="u"/></extensions></trkpt>'
    '<trkpt lat="37.7705" lon="-122.4"/></trkseg></trk>{more}</gpx>'
)


def _gpx(**change: str) -> str:
    return _GPX.format(**{"version": "1.1", "minor": "1", "extra": "", "more": "", **change})


@pytest.mark.parametrize(
    ("text", "said"),
    [
        (_gpx(version="9.9"), 'version is "9.9"'),
        (_gpx(minor="0", version="1.0"), "not a GPX 1.1 gpx"),
        (_gpx(extra="<bogus/>"), "bogus is not an element GPX 1.1 allows in gpx"),
        (_gpx(extra="<trkpt lat='1' lon='1'/>"), "trkpt is not an element"),
        (_gpx(extra='<wpt lat="91" lon="1"/>'), 'a wpt has lat "91"'),
        (_gpx()[:-40], "does not parse as XML"),
    ],
    ids=["version", "namespace", "made-up element", "misplaced", "off the globe", "cut short"],
)
def test_check_one_reads_the_file_it_was_given(tmp_path: Path, text: str, said: str) -> None:
    from longrun.core.verify.checks import check_1_gpx_file

    path = tmp_path / "in.gpx"
    path.write_text(text, encoding="utf-8")
    check = check_1_gpx_file(path)
    assert check.status == "failed" and said in " ".join(check.offenders)


def test_check_one_passes_a_good_file_and_names_a_track_it_did_not_check(tmp_path: Path) -> None:
    from longrun.core.verify.checks import check_1_gpx_file

    path = tmp_path / "in.gpx"
    path.write_text(_gpx(extra="<metadata><name>n</name></metadata>"), encoding="utf-8")
    good = check_1_gpx_file(path)
    assert (good.status, good.detail, good.offenders) == ("passed", None, [])

    path.write_text(_gpx(more="<trk><trkseg/></trk>"), encoding="utf-8")
    assert check_1_gpx_file(path).detail == (
        "the file has 2 tracks, and only the first was checked"
    )


def test_what_this_project_writes_is_valid_gpx_by_its_own_check(tmp_path: Path) -> None:
    from longrun.core.geo.gpx import gpx_write
    from longrun.core.models.geometry import LatLon
    from longrun.core.verify.checks import check_1_gpx_file

    tap = (LatLon(lat=37.77, lon=-122.4), "Tap", "water", "open")
    path = gpx_write(_route(), tmp_path / "out.gpx", [tap], copyright="OSM")  # type: ignore[list-item]
    assert check_1_gpx_file(path).status == "passed"


def test_a_lock_elsewhere_is_not_disturbed_by_a_reroute() -> None:
    """A reroute renumbers every distance after the span it changed, so a check comparing
    point to point by index would report every later lock as broken."""
    original = _route()
    moved = original.model_copy(
        update={
            "points": [
                point.model_copy(update={"lon": point.lon + (0.004 if i * 55.6 > 800 else 0)})
                for i, point in enumerate(original.points)
            ]
        }
    )
    request = _request(locked=[LockedRange(start_m=100.0, end_m=400.0)])

    assert _check(gpx_verify(moved, request, original=original), 10).status == "passed"


def test_summary_counts_all_three_states() -> None:
    summary = gpx_verify(_route(), _request()).summary()
    assert "passed" in summary and "failed" in summary and "skipped" in summary


def test_skips_do_not_block() -> None:
    """A partially-built plan is incomplete, not invalid."""
    assert gpx_verify(_route(), _request()).passed is True


def test_a_gap_fails_check_three_and_names_the_points() -> None:
    route = Route(
        id="g",
        points=[
            RoutePoint(lat=37.77, lon=-122.4, cum_dist_m=0.0),
            RoutePoint(lat=37.7727, lon=-122.4, cum_dist_m=300.0),
        ],
    )
    report = gpx_verify(route, _request())
    assert report.passed is False
    failure = next(c for c in report.results if c.number == 3)
    assert failure.status == "failed"
    assert "gap between points 0 and 1" in failure.offenders[0]


def _jumps() -> Route:
    """1 km, a gap of 300 m, and 1 km more."""
    at = [i * 50.0 for i in range(21)] + [1300.0 + i * 50.0 for i in range(21)]
    return Route(
        id="g",
        points=[RoutePoint(lat=37.77 + m / 111_195, lon=-122.4, cum_dist_m=m) for m in at],
    )


def test_a_gap_is_in_the_segment_that_holds_it_and_not_in_the_one_after() -> None:
    """The round after a failed check 3 asked about the road past the gap, and the sheet said that
    the router had no other."""
    from longrun.core.geo.segments import segment_route

    route = _jumps()
    segments = segment_route(route)
    check = _check(gpx_verify(route, _request(), segments), 3)
    [held] = [s for s in segments if s.id in check.segment_ids]
    assert (held.cum_start_m, held.cum_end_m) == (1000.0, 1300.0)

    # A point off the network is in both of the segments that share it.
    off = [0.0] * len(route.points)
    off[held.end_idx] = 40.0
    check = _check(gpx_verify(route, _request(), segments, snapped_distances_m=off), 2)
    assert check.segment_ids == [held.id, segments[held.index + 1].id]


def test_a_gap_in_a_lock_says_whose_it_is() -> None:
    def said(**lock: Any) -> str:
        locked = [LockedRange.model_validate(lock)]
        return _check(gpx_verify(_jumps(), _request(locked=locked)), 3).offenders[0]

    assert "because you locked 1100-1200 m" in said(start_m=1100, end_m=1200)
    # Beside it is not on it, and the loop's own lock is not the runner's.
    for lock in (
        {"start_m": 500, "end_m": 1000.0000001},
        {"start_m": 1299.9999999, "end_m": 1500},
        {"start_m": 1100, "end_m": 1200, "source": "loop"},
    ):
        assert "locked" not in said(**lock), lock


def test_a_lock_holds_what_it_is_on_and_not_what_it_touches() -> None:
    from longrun.core.geo.segments import locked_segment_ids, segment_route
    from longrun.core.plan.edits import unlock_range

    segments = segment_route(_route(n=60))
    first, second, third = segments[:3]
    for off in (-5e-12, 0.0, 5e-12, 0.05):
        lock = LockedRange(start_m=second.cum_start_m - off, end_m=second.cum_end_m + off)
        assert locked_segment_ids(segments, [lock]) == {second.id}, off
        # Released to where it ends, give or take the same, there is nothing left of it.
        kept, freed = unlock_range([lock], second.cum_start_m, second.cum_end_m)
        assert (kept, freed) == ([], [lock]), off
        assert unlock_range([lock], first.cum_start_m, first.cum_end_m) == ([lock], []), off
    part = LockedRange(start_m=second.cum_end_m - 1.0, end_m=third.cum_start_m + 1.0)
    assert locked_segment_ids(segments, [part]) == {second.id, third.id}
    # A step shorter than the tolerance is still inside a lock it is inside.
    assert LockedRange(start_m=0, end_m=100).holds(50.0, 50.05)


def test_elevation_spike_fails_check_four() -> None:
    elevations: list[float | None] = [100.0] * 10
    elevations[5] = 900.0
    report = gpx_verify(_route(n=10), _request(), elevations=elevations)
    assert next(c for c in report.results if c.number == 4).status == "failed"


@pytest.mark.parametrize("bad", [(4, 5), (0,), (9,)])
def test_a_wide_spike_or_one_at_an_end_fails_check_four_too(bad: tuple[int, ...]) -> None:
    elevations: list[float | None] = [100.0] * 10
    for index in bad:
        elevations[index] = 900.0
    report = gpx_verify(_route(n=10), _request(), elevations=elevations)
    assert _check(report, 4).status == "failed"  # type: ignore[attr-defined]


def test_a_route_off_the_terrain_is_not_told_its_elevation_is_sane() -> None:
    """A 110 km line with no elevation at any of its 3,756 points passed this check."""
    report = gpx_verify(_route(n=10), _request(), elevations=[None] * 10)
    assert _check(report, 4).status == "skipped"  # type: ignore[attr-defined]


@pytest.mark.parametrize("blank", [range(2, 6), [9], range(10)], ids=["some", "one", "all"])
def test_ground_with_no_heights_is_not_checked_and_a_spike_beside_it_still_fails(blank) -> None:
    """New ground nobody has read the height of: not checked, and so not clear."""
    heights: list[float | None] = [None if i in blank else 100.0 for i in range(10)]
    check = _check(gpx_verify(_route(n=10), _request(), elevations=heights), 4)
    assert check.status == "skipped"
    if len(blank) == 4:
        heights[8] = 900.0
        check = _check(gpx_verify(_route(n=10), _request(), elevations=heights), 4)
        assert check.status == "failed"


def test_clean_elevation_passes_check_four() -> None:
    report = gpx_verify(_route(n=10), _request(), elevations=[float(i) for i in range(10)])
    assert next(c for c in report.results if c.number == 4).status == "passed"


def test_distance_tolerance_is_checked_when_a_target_was_given() -> None:
    route = _route()
    ok = gpx_verify(route, _request(target_distance_km=route.length_m / 1000))
    assert next(c for c in ok.results if c.number == 7).status == "passed"
    bad = gpx_verify(route, _request(target_distance_km=50.0))
    assert next(c for c in bad.results if c.number == 7).status == "failed"


def test_arrive_by_violation_is_a_hard_failure() -> None:
    etas = [START + timedelta(minutes=i * 5) for i in range(21)]
    request = _request(time_constraints=TimeConstraints(arrive_by=datetime(2026, 3, 15, 8, 0)))
    report = gpx_verify(_route(), request, etas=etas)
    check = next(c for c in report.results if c.number == 9)
    assert check.status == "failed"
    assert "after arrive-by" in check.offenders[0]


def test_time_budget_violation_is_reported() -> None:
    etas = [START + timedelta(minutes=i * 10) for i in range(21)]
    request = _request(time_constraints=TimeConstraints(total_budget=timedelta(hours=1)))
    check = next(c for c in gpx_verify(_route(), request, etas=etas).results if c.number == 9)
    assert check.status == "failed"
    assert "time budget" in check.offenders[0]


def test_a_scorer_that_ran_and_found_nothing_passes_its_check() -> None:
    """Distinct from the scorer never running, which skips."""
    results = [ScorerResult(name="legality", flags=[])]
    results[0].coverage.append(CoverageEntry(source="osm", kind="legality", checked=True))
    check = next(
        c for c in gpx_verify(_route(), _request(), results=results).results if c.number == 5
    )
    assert check.status == "passed"


def test_a_scorer_with_a_hard_flag_fails_its_check() -> None:
    results = [ScorerResult(name="legality", flags=[_flag("legality")])]
    check = next(
        c for c in gpx_verify(_route(), _request(), results=results).results if c.number == 5
    )
    assert check.status == "failed"
    assert check.offenders == ["s00000"]


def test_an_unavailable_scorer_skips_rather_than_passes() -> None:
    """No closure adapter must not read as "no closures on this route"."""
    unavailable = ScorerResult(name="closures")
    unavailable.coverage.append(
        CoverageEntry(source="closures", kind="closures", checked=False, reason="no adapter")
    )
    check = next(
        c for c in gpx_verify(_route(), _request(), results=[unavailable]).results if c.number == 6
    )
    assert check.status == "skipped"


def test_offending_segments_are_collected_for_rerouting() -> None:
    """Scope 8.1 step 9 sends failures back with the failing segment."""
    results = [ScorerResult(name="legality", flags=[_flag("legality", "s00003")])]
    assert "s00003" in gpx_verify(_route(), _request(), results=results).offending_segments()


# --- plan sheet -------------------------------------------------------------


def _plan(**kwargs: object) -> Plan:
    coverage = CoverageManifest()
    coverage.record(
        CoverageEntry(source="osm", kind="hostility", checked=True, vintage="2026-09-04")
    )
    coverage.record(
        CoverageEntry(
            source="WZDx",
            kind="closures",
            checked=False,
            jurisdiction="0600000US",
            reason="no adapter registered",
        )
    )
    defaults: dict[str, object] = {
        "id": "p1",
        "request": _request(),
        "route": _route(),
        "coverage": coverage,
    }
    defaults.update(kwargs)
    return Plan(**defaults)  # type: ignore[arg-type]


def test_sheet_leads_with_what_was_not_checked() -> None:
    """Scope 3.6: the unchecked list is what keeps the rest of the sheet honest."""
    sheet = render_markdown(_plan())
    assert "Not checked" in sheet
    assert "no adapter registered" in sheet
    assert sheet.index("Not checked") < sheet.index("**Checked")


def test_sheet_names_every_unchecked_source() -> None:
    sheet = render_markdown(_plan())
    assert "WZDx" in sheet
    assert "0600000US" in sheet


def test_sheet_reports_worst_segments_with_machine_stable_codes() -> None:
    results = [
        ScorerResult(
            name="segment_hostility",
            flags=[
                Flag(
                    scorer="segment_hostility",
                    segment_id="s00007",
                    kind=FlagKind.HARD,
                    tier=Tier.SAFETY,
                    severity=0.9,
                    reason_code="lts_4",
                    detail="6-lane arterial, no sidewalk",
                )
            ],
        )
    ]
    sheet = render_markdown(_plan(results=results))
    assert "s00007" in sheet
    assert "lts_4" in sheet
    assert "6-lane arterial" in sheet


def test_sheet_says_so_when_nothing_was_flagged() -> None:
    """An absent section is indistinguishable from a route with no problems."""
    sheet = render_markdown(_plan(results=[ScorerResult(name="legality")]))
    assert "No segment was flagged" in sheet


def test_sheet_says_so_when_no_scorer_ran() -> None:
    assert "No scorers were run" in render_markdown(_plan())


def test_sheet_carries_pacing_caveats() -> None:
    """Scope 12: extrapolation is labelled a guess, on the sheet, not just in the model."""
    sheet = render_markdown(_plan(), pacing_caveats=["projected times are a guess"])
    assert "projected times are a guess" in sheet


def test_sheet_says_which_side_of_a_close_call_was_kept() -> None:
    """ADR 0067: the planner settles a close call and the sheet says how, so the runner
    can disagree with it by editing the stretch rather than by answering a question."""
    trade = TradeOff(
        segment_id="s00014",
        option_a="A",
        option_b="B",
        comparison="A adds 0.8 km; B lacks sidewalk at mile 41",
        chosen="A",
    )
    sheet = render_markdown(_plan(trade_offs=[trade]))
    assert "Close calls the planner settled" in sheet
    assert "kept A over B" in sheet
    assert "lacks sidewalk at mile 41" in sheet
    assert "Choices left to you" not in sheet


def test_sheet_includes_elevation_when_available() -> None:
    profile = ElevationProfile(
        gain_m=250.0,
        loss_m=180.0,
        min_ele_m=5.0,
        max_ele_m=180.0,
        longest_climb=SustainedRun(start_m=0.0, end_m=1500.0, gain_m=90.0, mean_grade_pct=6.0),
    )
    sheet = render_markdown(_plan(), elevation=profile)
    assert "250 m" in sheet
    assert "Longest climb" in sheet


def test_sheet_admits_when_elevation_is_absent() -> None:
    assert "No elevation data" in render_markdown(_plan())


def test_sheet_reports_verification_including_skips() -> None:
    sheet = render_markdown(_plan(), verify=gpx_verify(_route(), _request()))
    assert "Verification" in sheet
    assert "skipped" in sheet


def test_sheet_is_valid_utf8_markdown(tmp_path: Path) -> None:
    """It is written to disk and read by other tools; encoding must not surprise."""
    path = tmp_path / "sheet.md"
    path.write_text(render_markdown(_plan()), encoding="utf-8")
    assert path.read_text(encoding="utf-8").startswith("# Plan: ")


# --- attribution (scope 14) -------------------------------------------------


def test_osm_attribution_is_rendered_with_share_alike_notice() -> None:
    text = attribution.render(["osm"])
    assert "OpenStreetMap contributors" in text
    assert "ODbL" in text


def test_public_domain_sources_need_no_attribution_text() -> None:
    assert "public domain" in attribution.render(["3dep"])


def test_sources_are_deduplicated() -> None:
    assert attribution.render(["osm", "osm"]).count("OpenStreetMap") == 1


def test_qualified_source_names_resolve() -> None:
    assert attribution.licence_for("osm_ways") is not None


def test_every_layer_a_scorer_can_read_has_a_licence() -> None:
    """Scope 14 is a licence obligation, and a scorer reports the *layer* it read.

    A scorer's coverage entry says `ways`, not `osm` — that is what it asked the store for.
    Until the M3 loader existed no real plan had an OSM layer in its coverage, so every
    sheet's attribution block was accidentally complete; the first corridor with ways in it
    printed three `LICENCE NOT RECORDED` lines for data that is ODbL and share-alike.

    This walks the store's own table map, so a layer added there without a licence entry
    fails here rather than on someone's sheet.
    """
    from longrun.core.data.postgis import DEFAULT_LAYER_TABLES

    missing = [layer for layer in DEFAULT_LAYER_TABLES if attribution.licence_for(layer) is None]
    assert not missing, f"layers with no licence entry: {missing}"


def _recorded_sources() -> tuple[dict[str, str], list[str]]:
    """Every source the code can record as read: name -> where, and the places that compute one.

    Read off the calls themselves, so that a scorer nobody has a golden for is here too.
    """
    import ast
    import importlib

    import longrun

    root = Path(longrun.__file__).parent
    named: dict[str, str] = {}
    computed: list[str] = []
    for path in sorted(
        p for part in ("core", "adapters", "agent") for p in (root / part).rglob("*.py")
    ):
        parts = path.relative_to(root.parent).with_suffix("").parts
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            called = getattr(node.func, "id", getattr(node.func, "attr", None))
            if called not in ("CoverageEntry", "record_coverage"):
                continue
            given = {each.arg: each.value for each in node.keywords}
            looked = given.get("checked")
            if isinstance(looked, ast.Constant) and looked.value is False:
                continue  # Nothing of it is on the sheet, so nothing is owed for it.
            source = given["source"]
            where = f"{'/'.join(parts[1:])}: {ast.unparse(source)}"
            value: Any = None
            if isinstance(source, ast.Constant):
                value = source.value
            elif isinstance(source, ast.Name):
                value = getattr(importlib.import_module(".".join(parts)), source.id, None)
            if isinstance(value, str):
                named[value] = where
            else:
                computed.append(where)
    return named, computed


#: The sources a call computes, and every value each can have.
_COMPUTED = {
    "core/data/forecast: sources": ("nws", "open_meteo"),
    # `with_lookups`, which joins what each looked up.
    "core/data/geocode: source": ("nominatim", "transit_stops"),
    "core/geo/dsm: sources.get(layer, layer)": ("3dep", "canopy", "overture"),
    # `ScorerScan.coverage`'s, which is the scorer's name, and `record_coverage`'s own argument.
    "core/models/features: source": ("closures", "trail_status", "access_hours"),
    "core/scorers/base: source": (),
    "core/scorers/cell_coverage: source": ("fcc_bdc", "fcc_lte"),
}


def test_every_source_a_scorer_can_record_has_a_licence() -> None:
    """A runner with a note on a place had `place_notes.yaml (LICENCE NOT RECORDED)` on every
    sheet: no golden has a note, so no test that reads a golden's sheet could see it."""
    from longrun.adapters.registry import discover

    named, computed = _recorded_sources()
    assert len(named) > 15 and "place_notes.yaml" in named, "the calls were not found"
    missing = {name: at for name, at in named.items() if attribution.licence_for(name) is None}
    assert not missing, f"sources with no licence row: {missing}"

    assert set(computed) == set(_COMPUTED), "a source is computed somewhere new: name its values"
    values = [value for each in _COMPUTED.values() for value in each]
    adapters, _ = discover()
    assert attribution.unattributed([*values, *(each.source for each in adapters)]) == []


def test_the_osm_layers_are_attributed_to_openstreetmap() -> None:
    """Not merely *a* licence: the right one. `ways` resolving to a public-domain row
    would pass the test above and still be a licence violation."""
    for layer in ("ways", "nodes", "amenities", "railways", "way_matching"):
        licence = attribution.licence_for(layer)
        assert licence is not None and licence.source == "osm", (layer, licence)
    assert "OpenStreetMap" in attribution.render(["ways", "nodes"])
    assert attribution.unattributed(["ways", "nodes", "way_matching"]) == []


def test_an_unknown_source_is_surfaced_not_hidden() -> None:
    """An unattributed source is a licence bug and should be visible immediately."""
    assert attribution.unattributed(["some_new_feed"]) == ["some_new_feed"]
    assert "LICENCE NOT RECORDED" in attribution.render(["some_new_feed"])


def test_no_sources_renders_cleanly() -> None:
    assert "No external sources" in attribution.render([])


# --- scratchpad (scope 4.2, 8.1) --------------------------------------------


def _scratchpad() -> Scratchpad:
    return Scratchpad(plan_id="p1", request=_request(), route=_route())


def test_scratchpad_round_trips_through_disk(tmp_path: Path) -> None:
    """Scope 4.2: an edit reopens the loop's working state from this, so it must persist
    whole - including which side of a close call the loop kept (ADR 0067)."""
    pad = _scratchpad()
    pad.status = "complete"
    pad.round = 3
    pad.trade_offs.append(
        TradeOff(segment_id="s00014", option_a="A", option_b="B", comparison="…", chosen="B")
    )
    restored = Scratchpad.load(pad.save(tmp_path / "pad.json"))
    assert restored.status == "complete"
    assert restored.round == 3
    assert restored.trade_offs[0].segment_id == "s00014"
    assert restored.trade_offs[0].passed_over == "A"


def test_a_job_parked_before_adr_0067_loads_as_failed(tmp_path: Path) -> None:
    """Nothing will resume it, and it never wrote a plan - so not `complete`, whose plan
    id would 404. Its `question` is an unknown key now and is dropped, not refused."""
    raw = json.loads(_scratchpad().model_dump_json())
    raw["status"] = "needs_input"
    raw["question"] = {"id": "q1", "kind": "trade_off", "prompt": "A or B?", "options": ["A"]}
    path = tmp_path / "pad.json"
    path.write_text(json.dumps(raw), encoding="utf-8")

    assert Scratchpad.load(path).status == "failed"


def test_a_plan_stored_before_adr_0067_still_opens() -> None:
    """A stored `needs_input` plan has a whole route and one unanswered close call. It
    reads as complete, and its trade-off says "not recorded" rather than inventing a
    choice nobody made."""
    raw = json.loads(Plan(id="old", request=_request(), route=_route()).model_dump_json())
    raw["status"] = "needs_input"
    raw["trade_offs"] = [
        {"segment_id": "s0", "option_a": "A", "option_b": "B", "comparison": "close"}
    ]

    plan = Plan.model_validate(raw)

    assert plan.status == "complete"
    assert plan.trade_offs[0].chosen is None
    assert plan.trade_offs[0].passed_over is None


def test_putting_a_result_twice_does_not_double_count() -> None:
    """A rerun after a reroute must replace, not append."""
    pad = _scratchpad()
    pad.put_result(ScorerResult(name="legality", flags=[_flag("legality")]))
    pad.put_result(ScorerResult(name="legality", flags=[]))
    assert len(pad.results) == 1
    assert pad.result("legality") is not None
    assert pad.result("legality").flags == []  # type: ignore[union-attr]


def test_locking_a_range_is_recorded() -> None:
    pad = _scratchpad()
    pad.lock(100.0, 300.0, reason="user chose alternative B")
    assert pad.locked == [
        LockedRange(start_m=100.0, end_m=300.0, reason="user chose alternative B")
    ]


def test_unknown_scorer_lookup_returns_none() -> None:
    assert _scratchpad().result("nope") is None


# --- check 8 must not pass on missing signalization -------------------------


def _crossings_result(*, signals_checked: bool, with_soft_flag: bool) -> ScorerResult:
    """A crossings scorer that read the ways layer but maybe not the node layer."""
    flags = []
    if with_soft_flag:
        flags.append(
            Flag(
                scorer="crossings",
                segment_id="s00002",
                kind=FlagKind.SOFT,
                tier=Tier.COMFORT,
                severity=0.4,
                reason_code="unsignalized_secondary_crossing",
            )
        )
    result = ScorerResult(name="crossings", flags=flags)
    result.coverage.append(CoverageEntry(source="ways", kind="osm_crossings", checked=True))
    result.coverage.append(
        CoverageEntry(
            source="nodes",
            kind="traffic_signals",
            checked=signals_checked,
            reason=None if signals_checked else "no node layer",
        )
    )
    return result


def test_check_eight_skips_when_signalization_was_never_known() -> None:
    """A safety check cannot pass on data nobody had.

    The crossings scorer can read the ways layer and emit soft flags while having no node
    layer to distinguish signalized from unsignalized. Judging by "did anything get
    flagged" would let check 8 pass on a region where signalization is simply unknown.
    """
    results = [_crossings_result(signals_checked=False, with_soft_flag=True)]
    check = next(
        c for c in gpx_verify(_route(), _request(), results=results).results if c.number == 8
    )
    assert check.status == "skipped"


def test_check_eight_skips_even_with_no_flags_when_signals_are_unknown() -> None:
    results = [_crossings_result(signals_checked=False, with_soft_flag=False)]
    check = next(
        c for c in gpx_verify(_route(), _request(), results=results).results if c.number == 8
    )
    assert check.status == "skipped"


def test_check_eight_passes_once_signalization_is_actually_known() -> None:
    results = [_crossings_result(signals_checked=True, with_soft_flag=True)]
    check = next(
        c for c in gpx_verify(_route(), _request(), results=results).results if c.number == 8
    )
    assert check.status == "passed"


def test_check_eight_fails_on_a_hard_crossing_when_signals_are_known() -> None:
    result = _crossings_result(signals_checked=True, with_soft_flag=False)
    result.flags.append(
        Flag(
            scorer="crossings",
            segment_id="s00004",
            kind=FlagKind.HARD,
            tier=Tier.SAFETY,
            severity=0.95,
            reason_code="unsignalized_primary_crossing",
        )
    )
    check = next(
        c for c in gpx_verify(_route(), _request(), results=[result]).results if c.number == 8
    )
    assert check.status == "failed"
    assert check.offenders == ["s00004"]


def test_the_adapter_that_supplied_a_closure_is_credited() -> None:
    """Scope 14. The footer said "closures (per jurisdiction adapter)" and never named one."""
    from longrun.core.export.sheet_html import render_html
    from longrun.core.models.features import JurisdictionAnswer

    answer = JurisdictionAnswer(
        jurisdiction="tiger:state:06",
        kind="closures",
        checked=True,
        providers=("state511_caltrans",),
    )
    plan = Plan(
        id="p",
        request=_request(),
        route=_route(),
        coverage=CoverageManifest(entries=[answer.coverage("closures")]),
    )
    owed = attribution.LICENCES["state511_caltrans"].line()
    for sheet in (render_markdown(plan), render_html(plan)):
        assert owed in sheet
        assert "per jurisdiction adapter" not in sheet


def test_a_window_nobody_swept_is_said_to_be_not_established() -> None:
    from datetime import time

    from longrun.core.models.request import TimeWindow

    window = TimeWindow(earliest=time(6), latest=time(10))
    asked = Plan(id="p", request=_request(start_window=window), route=_route())
    assert "Not established: you gave 06:00 to 10:00" in render_markdown(asked)
    unasked = asked.model_copy(update={"request": _request()})
    assert "If you started" not in render_markdown(unasked)
