"""`longrun refresh` (scope 7.8), and the five bugs the old `refresh_plan` carried.

The MCP tool has existed since M5.7 and none of these could bite, because it never wrote its
result anywhere. M10 makes it write, which is what arms them - so each has a test here and
they land in the same commit as the write-back.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import LineString

from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.export.sheet_md import render_markdown
from longrun.core.geo.gpx import normalize
from longrun.core.geo.segments import segment_route
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.plan import (
    Manifest,
    Observation,
    Plan,
    SnapshotPins,
    StartChoice,
    ToolCall,
    TradeOff,
)
from longrun.core.models.request import PlanRequest, TimeConstraints, TimeWindow
from longrun.core.plan import pipeline
from longrun.core.plan.edits import scored_at
from longrun.core.plan.pipeline import build_plan, score_once
from longrun.core.plan.refresh import affected_scorers, line_moved, rescore_plan
from longrun.core.plan.warnings import next_day
from longrun.core.preferences.store import load_defaults
from longrun.core.routing.custom_model import CustomModelParams, DrawnWith
from longrun.core.scorers.freshness import TIME_INDEPENDENT, rescore_set
from longrun.core.scorers.registry import SCORERS

MADE_AT = datetime(2026, 3, 15, 7, 30)
REFRESHED_AT = datetime(2026, 9, 20, 7, 30)


def _route() -> Route:
    return Route(
        id="refresh",
        points=[
            RoutePoint(
                lat=37.7749,
                lon=-122.4194 + i * 0.00114,
                cum_dist_m=i * 100.0,
                ele_m=100.0 + i,
            )
            for i in range(21)
        ],
    )


def _ctx(root: Path, at: datetime) -> ScorerContext:
    return ScorerContext(
        layers=FileLayerStore(root),
        rasters=FileRasterStore(root),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(at),
        coverage=CoverageManifest(),
        profile=load_defaults(),
        budget=Budget(),
    )


def _stored_plan(tmp_path: Path) -> Plan:
    """A plan made on MADE_AT, the way `repair` would have made one."""
    request = PlanRequest(mode="repair", date=MADE_AT.date(), start_time=MADE_AT.time())
    manifest = Manifest(snapshot=SnapshotPins(osm_extract_date="2026-03-01"))
    ctx = _ctx(tmp_path, MADE_AT)
    scored = score_once(_route(), request, ctx, start_at=MADE_AT, manifest=manifest)
    return build_plan(
        scored,
        request,
        profile=load_defaults(),
        coverage=scored.coverage,
        manifest=manifest,
    )


def test_a_refresh_without_the_ways_keeps_the_flags_it_carries(tmp_path: Path) -> None:
    """The line was cut again without its ways, and "gone: motorway" was said of the same line."""
    stored = _stored_plan(tmp_path)
    cut = segment_route(stored.route, way_ids=[1] * 7 + [2] * 14)
    assert [s.cum_end_m for s in cut] != [s.cum_end_m for s in stored.segments]
    legality = ScorerResult(
        name="legality",
        measurements=[SegmentMeasurement(segment_id=s.id) for s in cut],
        flags=[
            Flag(
                scorer="legality",
                segment_id=s.id,
                kind=FlagKind.HARD,
                tier=Tier.SAFETY,
                severity=1.0,
                reason_code="motorway",
            )
            for s in cut
        ],
    )
    results = [legality if r.name == "legality" else r for r in stored.results]
    out = rescore_plan(
        stored.model_copy(update={"segments": cut, "results": results}),
        _ctx(tmp_path, REFRESHED_AT),
        start_at=REFRESHED_AT,
    )
    kept = out.plan.result("legality")
    assert kept is not None and len(kept.flags) == len(cut)
    assert out.delta.regrounded == ()


def test_a_refreshed_plan_keeps_its_identity(tmp_path: Path) -> None:
    """A refresh restates the same plan as of a new date; it does not mint a new one.

    `build_plan` mints `f"{route.id}-{uuid4hex8}"` when no `plan_id` is passed, and the old
    tool passed none - so a refreshed plan was untraceable to the plan it refreshed.
    """
    stored = _stored_plan(tmp_path)
    out = rescore_plan(stored, _ctx(tmp_path, REFRESHED_AT), start_at=REFRESHED_AT)
    assert out.plan.id == stored.id


def test_a_refreshed_plan_reports_this_passs_cost_and_not_the_last_ones(
    tmp_path: Path,
) -> None:
    """A fresh manifest seeded with the stored pins, not the stored manifest.

    `Manifest.record` is a bare append and `total_elapsed_s` sums, so reusing the stored one
    accumulates forever and makes scope 6.4's latency budget unmeasurable after one refresh.
    """
    stored = _stored_plan(tmp_path)
    before = len(stored.manifest.tool_calls)
    out = rescore_plan(stored, _ctx(tmp_path, REFRESHED_AT), start_at=REFRESHED_AT)

    tools = {c.tool for c in out.plan.manifest.tool_calls}
    assert tools and tools.isdisjoint(TIME_INDEPENDENT), "a carried scorer was timed"
    assert len(out.plan.manifest.tool_calls) < before, "the stored calls were re-used"
    assert out.plan.manifest.snapshot.osm_extract_date == "2026-03-01"


def test_a_refresh_keeps_what_avoiding_a_street_cost_until_the_line_moves(tmp_path: Path) -> None:
    from longrun.core.plan.avoided import cost_of_avoiding

    said = cost_of_avoiding(["El Camino"], 10_900, 2_100, 10.0)
    stored = _stored_plan(tmp_path).model_copy(update={"warnings": [said, "something else"]})

    kept = rescore_plan(stored, _ctx(tmp_path, REFRESHED_AT), start_at=REFRESHED_AT).plan
    # Drawn again, and the router gave the line there was.
    same = rescore_plan(
        stored, _ctx(tmp_path, REFRESHED_AT), start_at=REFRESHED_AT, route=_route()
    ).plan
    elsewhere = _route().model_copy(
        update={"points": [p.model_copy(update={"lat": p.lat + 0.001}) for p in _route().points]}
    )
    moved = rescore_plan(
        stored, _ctx(tmp_path, REFRESHED_AT), start_at=REFRESHED_AT, route=elsewhere
    ).plan

    for plan in (kept, same):
        assert said in plan.warnings and "something else" not in plan.warnings
    assert said not in moved.warnings


def test_a_refresh_keeps_what_became_of_the_streets_the_runner_named(tmp_path: Path) -> None:
    """Which streets were closed, and which had to be opened, is about how the stored line was
    drawn. A refresh draws nothing, so it can neither find that out again nor unsay it."""
    from longrun.core.plan.avoided import OPENED_SAID

    opened, closed = f"{OPENED_SAID}Main Street", "avoid 'Main Street': closed to running along it"
    stored = _stored_plan(tmp_path)
    stored = stored.model_copy(
        update={
            "warnings": [opened],
            "manifest": stored.manifest.model_copy(update={"degradation": [closed, "no key"]}),
        }
    )

    plan = rescore_plan(stored, _ctx(tmp_path, REFRESHED_AT), start_at=REFRESHED_AT).plan

    assert plan.warnings.count(opened) == 1
    assert plan.manifest.degradation.count(closed) == 1
    assert "no key" not in plan.manifest.degradation


def test_a_refresh_keeps_the_close_calls_the_loop_settled(tmp_path: Path) -> None:
    """`build_plan` writes 14 of `Plan`'s 17 fields; the loop patches the other three back.

    Nothing patched them on a refresh, so a refresh discarded the trade-offs and rewrote the
    stored status. Since ADR 0067 a trade-off is a call the loop settled, and the sheet's
    "kept A over B" line has to survive a refresh as much as the route it describes does.
    """
    stored = _stored_plan(tmp_path).model_copy(
        update={
            "trade_offs": [
                TradeOff(
                    segment_id="s0",
                    option_a="A",
                    option_b="B",
                    comparison="A is shadier; B is shorter",
                    chosen="A",
                )
            ],
            "warnings": ["what the last reading could not see"],
        }
    )
    out = rescore_plan(stored, _ctx(tmp_path, REFRESHED_AT), start_at=REFRESHED_AT)

    assert [t.chosen for t in out.plan.trade_offs] == ["A"]
    assert out.plan.trade_offs[0].passed_over == "B"
    # The warnings are about what was read, so a new reading writes its own (M34).
    assert "what the last reading could not see" not in out.plan.warnings
    assert out.plan.status == stored.status


def test_a_refresh_keeps_what_was_measured_about_a_line_that_did_not_move(
    tmp_path: Path,
) -> None:
    """The detour ratio costs a routing call and the photo a model call. Neither is about the
    date, and a refresh dropped both."""
    stored = _stored_plan(tmp_path)
    seen = Observation(
        segment_id="s00000",
        question="Is the marked line paved?",
        answer="Yes.",
        confidence=0.4,
        provider="usgs-naip",
        reason="surface not tagged",
    )
    stored = stored.model_copy(
        update={
            "metrics": {**stored.metrics, "shortest_legal_m": 900.0, "detour_ratio": 1.2},
            "observations": [seen],
        }
    )
    out = rescore_plan(stored, _ctx(tmp_path, REFRESHED_AT), start_at=REFRESHED_AT).plan
    assert (out.metrics["shortest_legal_m"], out.metrics["detour_ratio"]) == (900.0, 1.2)
    assert not any("detour" in reason for reason in out.metrics["reasons"])
    assert out.observations == [seen]


def test_a_refresh_does_not_destroy_the_elevation_profile(tmp_path: Path) -> None:
    """The armed bug: this fixture root has no DEM, and a refresh writes back."""
    stored = _stored_plan(tmp_path)
    stored = stored.model_copy(update={"route": _route()})  # the stored route has elevations

    out = rescore_plan(stored, _ctx(tmp_path, REFRESHED_AT), start_at=REFRESHED_AT)

    assert [p.ele_m for p in out.plan.route.points] == [p.ele_m for p in stored.route.points]


def test_a_refresh_re_runs_the_date_sensitive_scorers_and_carries_the_rest(
    tmp_path: Path,
) -> None:
    """One assertion, and it is the milestone."""
    stored = _stored_plan(tmp_path)
    out = rescore_plan(stored, _ctx(tmp_path, REFRESHED_AT), start_at=REFRESHED_AT)

    assert {r.name for r in out.plan.results if r.carried} == TIME_INDEPENDENT
    assert set(out.delta.carried) == TIME_INDEPENDENT
    assert not set(out.delta.rescored) & TIME_INDEPENDENT


def test_a_plan_from_before_gates_were_read_has_them_read(tmp_path: Path) -> None:
    """Carried, it said "0 failed" and, lower down, that a gate on the line was shut (#313)."""
    from longrun.core.preferences.standing import NOTHING_STANDING
    from longrun.core.scorers.rests_on import out_of_date

    stored = _stored_plan(tmp_path)
    [ways] = [r for r in stored.results if r.name == "legality"]
    read = CoverageEntry(source="ways", kind="osm_access_tags", checked=True)
    ways.coverage[:] = [read, CoverageEntry(source="nodes", kind="osm_gate_tags", checked=True)]
    assert "legality" not in out_of_date(stored, stored.profile, NOTHING_STANDING)
    ways.coverage[:] = [read]
    assert "gates" in out_of_date(stored, stored.profile, NOTHING_STANDING)["legality"]
    out = rescore_plan(stored, _ctx(tmp_path, REFRESHED_AT), start_at=REFRESHED_AT)
    assert "legality" in out.delta.rescored
    assert "legality" in dict(out.delta.judged_again)


def test_an_old_answer_a_refresh_had_to_go_by_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The feed was down, and last week's closures were in the plan as if asked today."""
    stored = _stored_plan(tmp_path)
    ctx = _ctx(tmp_path, REFRESHED_AT)
    scoring = pipeline._score_pass

    def with_the_feed_down(*a: Any, **k: Any) -> Any:
        ctx.cache.calls.append(
            ToolCall(tool="wzdx.modot", elapsed_s=0.0, cached=True, as_of="2026-09-13 06:00:00")
        )
        return scoring(*a, **k)

    monkeypatch.setattr(pipeline, "_score_pass", with_the_feed_down)
    out = rescore_plan(stored, ctx, start_at=REFRESHED_AT)
    said = "did not answer this time; used what it said on 2026-09-13 06:00 UTC"
    assert [w for w in out.plan.warnings if said in w] and said in render_markdown(out.plan)


def test_a_carried_result_says_how_stale_it_is(tmp_path: Path) -> None:
    stored = _stored_plan(tmp_path)
    out = rescore_plan(stored, _ctx(tmp_path, REFRESHED_AT), start_at=REFRESHED_AT)

    legality = next(r for r in out.plan.results if r.name == "legality")
    assert legality.carried_from == MADE_AT


def test_a_refresh_reports_what_it_did_rather_than_what_the_route_looks_like(
    tmp_path: Path,
) -> None:
    """The delta speaks about time, not geometry - `route_diff` on a refresh is vacuous."""
    stored = _stored_plan(tmp_path)
    out = rescore_plan(stored, _ctx(tmp_path, REFRESHED_AT), start_at=REFRESHED_AT)

    lines = out.delta.lines()
    assert any("re-scored" in line and "carried" in line for line in lines)
    assert not any("same line" in line for line in lines)
    assert out.delta.finish_before != out.delta.finish_after


@pytest.mark.parametrize("edit", [False, True], ids=["refresh", "edit"])
def test_a_rescore_keeps_the_vector_the_line_was_drawn_with(tmp_path: Path, edit: bool) -> None:
    """M25.1: neither a refresh nor an edit redraws, so neither forgets what drew the line.

    The fresh manifest was seeded with the pins alone, so choosing an alternative on a plan
    drawn with the runner's own fit stored `drawn_with: null` - the sheet then said nobody
    routed it, and the UI's vector line went blank after the first gesture.
    """
    drawn = DrawnWith(
        params=CustomModelParams(lts3=0.25), source="fitted", text="fitted for runner-1: lts3=0.25"
    )
    stored = _stored_plan(tmp_path)
    stored = stored.model_copy(
        update={"manifest": stored.manifest.model_copy(update={"drawn_with": drawn})}
    )

    out = rescore_plan(
        stored,
        _ctx(tmp_path, REFRESHED_AT),
        start_at=REFRESHED_AT,
        route=stored.route if edit else None,
    )

    assert out.plan.manifest.drawn_with == drawn
    reloaded = Plan.model_validate_json(out.plan.model_dump_json())
    assert reloaded.manifest.drawn_with == drawn


def test_the_refreshed_plan_round_trips_through_json(tmp_path: Path) -> None:
    """`carried_from` has to survive `plan.json`, or the honesty stops at the first write."""
    stored = _stored_plan(tmp_path)
    out = rescore_plan(stored, _ctx(tmp_path, REFRESHED_AT), start_at=REFRESHED_AT)

    reloaded = Plan.model_validate_json(out.plan.model_dump_json())
    assert {r.name for r in reloaded.results if r.carried} == TIME_INDEPENDENT


def test_a_line_drawn_by_its_corners_has_no_gap_along_a_street(tmp_path: Path) -> None:
    """`edit choose` with a GPX of the corners failed check 3 on the streets it ran along, and
    `repair` of the same file did not."""
    stored = _stored_plan(tmp_path)
    up = [(p.lon, p.lat + 0.0018) for p in stored.route.points]
    on = [(p.lon, p.lat) for p in stored.route.points]
    streets = [LineString(on), LineString(up), LineString([on[5], up[5]])]
    streets += [LineString([on[12], up[12]])]
    gpd.GeoDataFrame(
        {"way_id": [1, 2, 3, 4], "highway": ["residential"] * 4}, geometry=streets, crs="EPSG:4326"
    ).to_file(tmp_path / "ways.geojson", driver="GeoJSON")
    corners = [*on[:6], up[5], up[12], *on[12:]]
    line = Route(id="refresh", points=normalize([(lat, lon, None) for lon, lat in corners]))

    out = rescore_plan(stored, _ctx(tmp_path, MADE_AT), start_at=MADE_AT, route=line).plan

    assert out.verify is not None
    [gaps] = [check for check in out.verify.results if check.number == 3]
    assert gaps.status == "passed", gaps.offenders
    assert out.route.length_m == pytest.approx(line.length_m)


def test_a_stretch_put_on_a_street_nobody_found_is_not_said_to_be_far_from_it(
    tmp_path: Path,
) -> None:
    """ "No street called High Street was found near this route", of a line that runs along it. An
    edit that draws nothing looks no name up, but it can see what its own line is on."""
    stored = _stored_plan(tmp_path)
    line = _moved(stored.route)
    gpd.GeoDataFrame(
        {"way_id": [1], "highway": ["primary"], "name": ["High Street"], "ref": [None]},
        geometry=[LineString([(p.lon, p.lat) for p in line.points])],
        crs="EPSG:4326",
    ).to_file(tmp_path / "ways.geojson", driver="GeoJSON")
    names = ["High Street", "Low Street", "High Stret"]
    missed = {
        name: f"Avoid {name!r} was not honoured: no street called {name} was found near this "
        "route, so it was not avoided."
        for name in names[:2]
    }
    request = stored.request.model_copy(update={"avoid_names": names})
    read = {"High Stret": "High Street"}
    told = {"request": request, "warnings": [*missed.values()], "avoid_read": read}
    stored = stored.model_copy(update=told)

    ctx = _ctx(tmp_path, MADE_AT)
    out = rescore_plan(stored, ctx, start_at=MADE_AT, route=line).plan

    assert missed["High Street"] not in out.warnings and missed["Low Street"] in out.warnings
    along = [text for text in out.warnings if " of this route run along " in text]
    assert ["along High Street, " in along[0], "(your 'High Stret'), " in along[1]] == [True] * 2
    assert out.avoid_read == read


def test_a_plan_that_was_not_looked_at_to_the_end_warns_of_it(tmp_path: Path) -> None:
    """It was a note after the last section, and fewer flags read as a better line."""
    ctx = replace(_ctx(tmp_path, MADE_AT), budget=Budget(latency_budget_s=0.0))
    line = _moved(_route())
    out = rescore_plan(_stored_plan(tmp_path), ctx, start_at=MADE_AT, route=line).plan
    [said] = [text for text in out.warnings if text.startswith("Stopped scoring after 0 of ")]
    assert "not looked at this time: legality, " in said and "heat stress" in said
    assert not any("topped scoring" in note for note in out.manifest.degradation)


# --- only the affected scorers (scope 10.3) -----------------------------------


def _moved(route: Route, metres_north: float = 200.0) -> Route:
    points = [
        point.model_copy(
            update={"lat": point.lat + (metres_north / 111_000 if 8 <= i <= 12 else 0)}
        )
        for i, point in enumerate(route.points)
    ]
    return route.model_copy(update={"points": points})


def test_a_moved_line_affects_every_scorer(tmp_path: Path) -> None:
    stored = _stored_plan(tmp_path)
    assert affected_scorers(stored, start_at=MADE_AT, route=_moved(stored.route)) == set(SCORERS)


def test_a_moved_hour_affects_only_what_reads_the_clock(tmp_path: Path) -> None:
    stored = _stored_plan(tmp_path)
    later = MADE_AT.replace(hour=9)
    affected = affected_scorers(stored, start_at=later, route=stored.route)
    assert affected == set(rescore_set())
    assert not affected & TIME_INDEPENDENT


def test_a_redraw_that_came_back_the_same_re_runs_nothing(tmp_path: Path) -> None:
    """The router hands back its own point list for the same line, so the comparison is of
    lines: here every other point is missing and the ground is identical."""
    stored = _stored_plan(tmp_path)
    again = stored.route.model_copy(update={"points": stored.route.points[::2]})
    out = rescore_plan(stored, _ctx(tmp_path, MADE_AT), start_at=MADE_AT, route=again)
    assert out.delta.rescored == ()
    assert out.plan == stored


def test_a_loop_drawn_the_other_way_round_has_moved(tmp_path: Path) -> None:
    route = _route()
    back = [
        p.model_copy(update={"cum_dist_m": route.length_m - p.cum_dist_m})
        for p in reversed(route.points)
    ]
    assert line_moved(route, route.model_copy(update={"points": back}))


def test_re_scoring_a_plan_with_a_start_window_leaves_a_plan_that_still_opens(
    tmp_path: Path,
) -> None:
    """`model_copy` does not validate, so the pass wrote a start time beside the window and
    the stored plan could never be read again."""
    stored = _stored_plan(tmp_path)
    window = TimeWindow(earliest=time(6, 0), latest=time(9, 0))
    request = stored.request.model_copy(update={"start_time": None, "start_window": window})
    stored = stored.model_copy(update={"request": request})
    later = MADE_AT.replace(hour=8)
    out = rescore_plan(stored, _ctx(tmp_path, later), start_at=later)
    back = Plan.model_validate_json(out.plan.model_dump_json())
    assert back.request.start_window == window
    assert back.etas[0] == later, "the hour it was scored at is on the ETAs"


def test_a_plan_settled_on_after_midnight_stays_on_its_night(tmp_path: Path) -> None:
    """Its date is the evening the window opens. Taken from the start instead, every re-score
    moved the plan a day on, and a start move back to 23:00 landed on the wrong evening."""
    evening = MADE_AT.date()
    stored = _stored_plan(tmp_path)
    window = TimeWindow(earliest=time(22), latest=time(2))
    request = stored.request.model_copy(update={"start_time": None, "start_window": window})
    stored = stored.model_copy(update={"request": request})
    late = scored_at(stored, at=time(0, 30))
    assert late == datetime(2026, 3, 16, 0, 30)
    moved = rescore_plan(stored, _ctx(tmp_path, late), start_at=late).plan
    assert (moved.request.date, moved.etas[0]) == (evening, late)
    assert scored_at(moved) == late, "read back, it is the same start"
    assert scored_at(moved, at=time(23)) == datetime(2026, 3, 15, 23)
    assert "(start 00:30 on 2026-03-16, finish" in render_markdown(moved)
    assert " on 2026-03-15" not in render_markdown(stored)


@pytest.mark.parametrize("days", [1, -1])
def test_the_time_limits_go_with_the_run_to_another_day(tmp_path: Path, days: int) -> None:
    """Acceptance #159: "arrive by 09:00" stayed on the old day, so a run that finished 07:34 on
    the next was 1355 minutes late, and one the day before could not have been."""
    stored = _stored_plan(tmp_path)
    by, first = MADE_AT + timedelta(hours=6), MADE_AT - timedelta(minutes=30)
    limits = TimeConstraints(arrive_by=by, earliest_start=first)
    request = stored.request.model_copy(update={"time_constraints": limits})
    stored = stored.model_copy(update={"request": request})
    moved = MADE_AT + timedelta(days=days)
    plan = rescore_plan(stored, _ctx(tmp_path, moved), start_at=moved).plan
    assert plan.request.time_constraints.arrive_by == by + timedelta(days=days)
    assert plan.request.time_constraints.earliest_start == first + timedelta(days=days)
    assert not [f for f in plan.residual_flags if f.reason_code in ("arrives_late", "starts_early")]
    later = MADE_AT + timedelta(minutes=30)
    same = rescore_plan(stored, _ctx(tmp_path, later), start_at=later).plan
    assert same.request.time_constraints == limits, "another hour of the same day"


def test_why_it_starts_when_it_does_is_kept_until_the_start_moves(tmp_path: Path) -> None:
    said = next_day(datetime(2026, 3, 16, 6))
    choice = StartChoice(start=MADE_AT, reason="0 min in the dark", considered=4)
    stored = _stored_plan(tmp_path)
    stored = stored.model_copy(
        update={"start_choice": choice, "warnings": [said, *stored.warnings]}
    )

    def again(at: datetime) -> Plan:
        return rescore_plan(stored, _ctx(tmp_path, at), start_at=at).plan

    same = again(MADE_AT)
    assert same.start_choice == choice and same.warnings.count(said) == 1
    for moved in (MADE_AT.replace(hour=8), REFRESHED_AT):
        assert again(moved).start_choice is None and said not in again(moved).warnings


@pytest.mark.parametrize("edit", [False, True], ids=["refresh", "edit"])
def test_less_of_an_answer_than_before_is_said_and_not_only_fewer_flags(
    tmp_path: Path, edit: bool
) -> None:
    """The map answers and no longer says what three streets are made of. No source is silent, so
    nothing is kept, and the sheet had nothing to say it was less sure of the line."""
    points = [(p.lon, p.lat) for p in _route().points]

    def mapped(untagged: int) -> None:
        streets = {
            "way_id": range(1, 21),
            "highway": ["residential"] * 20,
            "surface": [None if n < untagged else "asphalt" for n in range(20)],
        }
        lines = [LineString(pair) for pair in zip(points, points[1:], strict=False)]
        gpd.GeoDataFrame(streets, geometry=lines, crs="EPSG:4326").to_file(
            tmp_path / "ways.gpkg", driver="GPKG"
        )

    mapped(untagged=0)
    stored = _stored_plan(tmp_path)
    line = None
    if edit:
        moved = [
            p.model_copy(update={"lat": p.lat + 0.001}) if i >= 15 else p
            for i, p in enumerate(stored.route.points)
        ]
        line = stored.route.model_copy(update={"points": moved})
    asked = {"start_at": MADE_AT, "route": line, "only": set(SCORERS)}

    def said(untagged: int) -> list[str]:
        mapped(untagged)
        out = rescore_plan(stored, _ctx(tmp_path, MADE_AT), **asked)
        told = [w for w in out.plan.warnings if w.startswith("Less was checked")]
        assert told == [w for w in out.delta.lines() if w.startswith("Less was checked")]
        return told

    [less] = said(untagged=3)
    assert "surface profile" in less
    assert ("than on the one it replaced" in less) is edit
    if not edit:
        assert said(untagged=0) == []


# --- how old what it says is (ADR 0116) ----------------------------------------------


def _with_an_answer(plan: Plan, given: str | None, *, checked: bool = True) -> Plan:
    """The plan as if somebody had been asked for the closures, at `given`."""
    entry = CoverageEntry(
        source="closures", kind="closures", checked=checked, tier=1, given=given, answered=("a",)
    )
    results = [
        r.model_copy(update={"coverage": [*r.coverage, entry]}) if r.name == "crossings" else r
        for r in plan.results
    ]
    return plan.model_copy(update={"results": results})


def _own(ctx: ScorerContext) -> ScorerContext:
    return replace(ctx, made_on=REFRESHED_AT.date())


def test_a_partial_refresh_online_does_not_make_the_rest_of_the_plan_new(tmp_path: Path) -> None:
    """MADE OFFLINE went, and with it the only sign that the closures were a day old."""
    given = "2026-12-24 08:00:00 UTC"
    plan = _with_an_answer(_stored_plan(tmp_path), given)
    ctx = _ctx(tmp_path, REFRESHED_AT)
    done = rescore_plan(plan, ctx, start_at=REFRESHED_AT, only={"heat_stress"}).plan
    [said] = [w for w in done.warnings if w.startswith("MADE OFFLINE")]
    assert "in part" in said and "crossings" in said and given in said
    assert given in [e.given for e in done.coverage.entries if e.source == "closures"]
    # And again, from what that refresh stored.
    twice = rescore_plan(done, ctx, start_at=REFRESHED_AT, only={"heat_stress"}).plan
    assert [w for w in twice.warnings if w.startswith("MADE OFFLINE")] == [said]


@pytest.mark.parametrize(
    ("given", "checked", "says"),
    [
        ("2026-12-24 08:00:00 UTC", True, "was fetched 2026-12-24 08:00:00 UTC"),
        (None, True, "is from the plan before it, and was not asked for again"),
        (None, False, "It has no answer about closures, weather or alerts for this day"),
    ],
)
def test_a_partial_refresh_offline_says_there_is_no_answer_only_when_there_is_none(
    tmp_path: Path, given: str | None, checked: bool, says: str
) -> None:
    plan = _with_an_answer(_stored_plan(tmp_path), given, checked=checked)
    ctx = _own(_ctx(tmp_path, REFRESHED_AT))
    done = rescore_plan(plan, ctx, start_at=REFRESHED_AT, only={"heat_stress"}).plan
    [said] = [w for w in done.warnings if w.startswith("MADE OFFLINE")]
    assert says in said
    assert ("It has no answer" in said) is says.startswith("It has no answer")
