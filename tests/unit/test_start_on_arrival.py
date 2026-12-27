"""A start is judged by what is shut when the runner gets there, and a shut gate says when it opens
(ADR 0152, scope 7.6, 7.7, 8.1 step 7)."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import Point
from tests.unit.test_gates import Ground, ground
from tests.unit.test_scorer_access import (
    HIGH_WATER,
    START,
    _along,
    _feature,
    _gate,
    _record_tide,
    _route,
    _tide_ctx,
    _tide_route,
    _write_boundaries,
    _write_parks,
    _write_tide_ways,
    ctx_factory,
)
from tests.unit.test_scorers import _close_caches
from tests.unit.test_start_choice import ETAS, _pick, _row
from typer.testing import CliRunner

from longrun.agent.loop import plan_route
from longrun.cli.main import app
from longrun.core.data import tides
from longrun.core.data.cache import SqliteCache
from longrun.core.geo.gpx import densify, gpx_write, normalize
from longrun.core.geo.segments import segment_route
from longrun.core.models.context import WorkedOut
from longrun.core.models.geometry import Route
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, SegmentMeasurement, Tier
from longrun.core.models.plan import Plan
from longrun.core.models.request import PlanRequest, TimeConstraints, TimeWindow
from longrun.core.plan.opening import when_open
from longrun.core.scorers._hours import last_open
from longrun.core.scorers._on_arrival import place_of
from longrun.core.scorers.access_hours import access_hours
from longrun.core.scorers.start_time_optimizer import start_time_optimizer

__all__ = ["_close_caches", "ctx_factory", "ground"]


def _repaired(ground: Ground, *how: str) -> tuple[Plan, str]:
    """`longrun repair` of a kilometre with the gates of `ground` on it, and its sheet."""
    ground.written()
    route, _ = ground.run()
    line, out = ground.root / "line.gpx", ground.root / "out"
    gpx_write(route, line)
    made = CliRunner().invoke(
        app,
        [
            *("repair", str(line), "--date", "2026-09-04", "--score-only", "--offline"),
            *("--fixtures", str(ground.root), "--cache", str(ground.root / "cache.sqlite")),
            *("--out", str(out), *how),
        ],
    )
    assert made.exit_code == 0, made.output
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    return plan, (out / "sheet.md").read_text(encoding="utf-8")


def _said(plan: Plan) -> list[str]:
    return [text for text in plan.warnings if "AT YOUR HOUR" in text]


def _rows(result: ScorerResult) -> dict[str, dict[str, Any]]:
    return {
        str(m.values["start"]): m.values
        for m in result.measurements
        if m.segment_id.startswith("start@")
    }


def test_a_window_is_given_a_start_that_finds_the_gate_open(ground: Ground) -> None:
    ground.gate(0, 500, opening_hours="Mo-Su 08:00-17:00")
    plan, sheet = _repaired(ground, "--start-window", "06:00-09:30")

    assert plan.etas[0].time() == time(8)
    assert plan.start_choice is not None
    assert "clear of what a start at 06:" in plan.start_choice.reason
    assert "would meet: gate shut at km 0.5" in plan.start_choice.reason
    access = plan.result("access_hours")
    assert access is not None and not access.flags and not _said(plan)
    [head] = [each for each in sheet.splitlines() if each.startswith("| Start |")]
    assert "Water, food, toilets not shut" in head and "Shut when you get there" in head
    table = [each for each in sheet.splitlines() if each.startswith(("| 07:30", "| 08:00"))]
    assert ["gate shut at km 0.5" in each for each in table] == [True, False]


def test_a_window_with_no_such_start_says_when_it_opens_and_offers_none(ground: Ground) -> None:
    ground.gate(0, 500, opening_hours="Mo-Su 08:00-17:00")
    plan, sheet = _repaired(ground, "--start-window", "06:00-07:30")

    assert plan.start_choice is not None
    assert "every start in the window meets something shut" in plan.start_choice.reason
    [said] = _said(plan)
    assert "km 0.5" in said and "it opens at 08:00" in said
    assert "No start you can take finds it open: one at 07:5" in said
    assert "is outside the hours you gave, 06:00 to 07:30" in said
    assert said in sheet


def test_a_time_limit_comes_before_a_gate(ground: Ground) -> None:
    ground.gate(0, 500, opening_hours="Mo-Su 08:00-17:00")
    plan, _ = _repaired(ground, "--start-window", "06:00-09:30", "--arrive-by", "07:00")

    assert plan.etas[-1].time() <= time(7) and plan.start_choice is not None
    assert "Every start that is clear breaks a time limit" in plan.start_choice.reason
    [said] = _said(plan)
    assert "after the arrive-by time" in said and "A start at" not in said


def test_two_gates_that_are_never_open_together_are_not_said_to_be(ground: Ground) -> None:
    ground.gate(0, 300, opening_hours="Mo-Su 07:30-18:00")
    ground.gate(0, 700, opening_hours="Mo-Su 05:00-07:15")
    plan, _ = _repaired(ground, "--start-window", "06:00-09:00")

    assert plan.start_choice is not None and "every start" in plan.start_choice.reason
    [said] = _said(plan)
    # The first opens for a later start, and that one finds the other shut.
    assert "but meets this: gate shut at km 0.7" in said


def test_a_plan_that_meets_nothing_shut_has_no_new_key(ground: Ground) -> None:
    ground.gate(0, 500, opening_hours="Mo-Su 05:00-22:00")
    plan, sheet = _repaired(ground, "--start-window", "06:00-09:30")
    result = plan.result("start_time_optimizer")
    assert result is not None
    keys = {key for m in result.measurements for key in m.values}
    assert not keys & {"on_arrival", "closed_roads", "tidal_severity", "shut_severity"}
    assert "dry_past_limit_min" not in keys
    assert "Shut when you get there" not in sheet


def test_a_fixed_start_is_told_of_the_earlier_one(ground: Ground) -> None:
    """Shut for the night. The hours open it tomorrow, and an earlier start finds it open today."""
    ground.gate(0, 500, opening_hours="Mo-Su 07:00-21:00")
    route, segments = ground.run()
    etas = [START.replace(hour=22) + timedelta(minutes=p.cum_dist_m / 200) for p in route.points]
    # What a sweep needs of a surface model has nothing to do with this.
    ctx = ground.written()
    ctx.start_window = TimeWindow(earliest=time(19), latest=time(23))
    swept = start_time_optimizer(route, segments, ctx, etas)
    results = [access_hours(route, segments, ctx, etas), swept]
    [said] = when_open(results, etas, PlanRequest(mode="repair", date=START.date()))
    assert "it opens at 07:00 the next day" in said
    assert said.endswith("A start at 20:57 finds it open.")


def test_a_closure_that_lifts_in_the_window_is_waited_for(ctx_factory: Any, tmp_path: Any) -> None:
    """It failed check 6 at 07:00 with three clear hours to choose from."""
    _write_boundaries(tmp_path)
    # 08:00 at the place. A record's own times are UTC.
    lifts = START.replace(hour=15)
    ctx = ctx_factory([_feature(geometry=_along(), end=lifts)])
    ctx.start_window = TimeWindow(earliest=time(7), latest=time(11))
    request = PlanRequest(mode="repair", date=START.date(), start_window=ctx.start_window)
    with SqliteCache() as ctx.cache:
        plan = plan_route(request, ctx, start_at=START, route=_route(), max_rounds=0).plan
    assert plan is not None and plan.start_choice is not None
    assert plan.etas[0] > START.replace(hour=8) - timedelta(minutes=30)
    assert "road closed at km" in plan.start_choice.reason
    closures = plan.result("closures")
    assert closures is not None and not any(f.kind is FlagKind.HARD for f in closures.flags)


def test_a_park_gate_says_when_it_opens(ctx_factory: Any, tmp_path: Any) -> None:
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    route = _route()
    segments = segment_route(route)
    etas = [START] * len(route.points)

    def detail(*rules: Any) -> tuple[str, Any]:
        [flag] = access_hours(route, segments, ctx_factory(list(rules)), etas).flags
        return flag.detail or "", flag.holds

    said, holds = detail(_gate("09:00-17:00"))
    assert said.endswith("shut when you get there, at 07:00; it opens at 09:00")
    assert holds == (START.replace(day=14, hour=17), START.replace(hour=9))
    # A notice for the one day shuts what the standing hours would open at nine.
    day = {"start": START.replace(hour=7), "end": START.replace(hour=7) + timedelta(days=1)}
    said, _ = detail(_gate("09:00-17:00"), _gate("off", **day))
    assert said.endswith("at 07:00, and not open again within a day by its hours")


@pytest.mark.parametrize("tag", [{"tidal": "yes"}, {"natural": "beach"}])
def test_a_window_is_given_a_start_that_is_clear_of_the_tide(
    tmp_path: Any, tag: dict[str, str]
) -> None:
    route = _tide_route()
    ways: list[int | None] = [1, 1, 1, 2, 2, 2, 3, 3, 3, 1, 1, 1]
    ground = {"highway": "path", **tag}
    _write_tide_ways(
        tmp_path, route, [w or 0 for w in ways], {1: {"highway": "path"}, 2: ground, 3: ground}
    )
    segments = segment_route(route, way_ids=ways, max_len_m=10_000.0)
    _record_tide(tmp_path / "tide.sqlite")
    etas = [START.replace(hour=9) + timedelta(minutes=i) for i in range(len(route.points))]
    with SqliteCache(tmp_path / "tide.sqlite", offline=True) as cache:
        ctx = _tide_ctx(tmp_path, cache)
        ctx.start_window = TimeWindow(earliest=time(9), latest=time(13))
        swept = start_time_optimizer(route, segments, ctx, etas)
        found = access_hours(route, segments, ctx, etas)
    rows = _rows(swept)
    # High water at 10:02, and an hour and a half either side.
    clear = [start for start, row in rows.items() if row["on_arrival"] is None]
    assert clear == ["11:30", "12:00", "12:30", "13:00"], "11:30 gets there at 11:33"
    assert ("tidal_severity" in rows["09:00"]) is ("tidal" in tag)
    assert _pick(list(rows.values())).start.time() == time(11, 30)
    [flag] = found.flags
    assert flag.holds == (HIGH_WATER - timedelta(minutes=90), HIGH_WATER + timedelta(minutes=90))
    # Of a beach nobody knows which part is under water, nor from when it is not (ADR 0156).
    tidal = "tidal" in tag
    assert ("taken to be clear from 11:32" in (flag.detail or "")) is tidal
    assert ("does not say how far up the beach the tide comes" in (flag.detail or "")) is not tidal
    request = PlanRequest(mode="repair", date=START.date(), start_window=ctx.start_window)
    [said] = when_open([found, swept], etas, request)
    assert said.startswith("HIGH WATER AT YOUR HOUR")
    then = "is clear of it" if tidal else "gets there away from high water"
    assert f"A start at 11:30 {then}." in said, (
        "to the minute, and not the wait to the low at 16:55"
    )


def test_a_gauge_that_does_not_answer_is_asked_once_for_the_whole_sweep(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    route = _tide_route()
    ways: list[int | None] = [1, 1, 1, 2, 2, 2, 3, 3, 3, 1, 1, 1]
    tidal = {"highway": "path", "tidal": "yes"}
    _write_tide_ways(
        tmp_path, route, [w or 0 for w in ways], {1: {"highway": "path"}, 2: tidal, 3: tidal}
    )
    segments = segment_route(route, way_ids=ways, max_len_m=10_000.0)
    asked: list[str] = []

    def silent(url: str, params: Any) -> Any:
        asked.append(url)
        raise OSError("no answer")

    monkeypatch.setattr(tides, "_get_json", silent)
    etas = [START.replace(hour=9) + timedelta(minutes=i) for i in range(len(route.points))]
    with SqliteCache() as cache:
        ctx = _tide_ctx(tmp_path, cache)
        ctx.start_window = TimeWindow(earliest=time(9), latest=time(13))
        ctx.worked_out = WorkedOut(route)
        access_hours(route, segments, ctx, etas)
        once = len(asked)
        swept = start_time_optimizer(route, segments, ctx, etas)
    assert len(asked) == once > 0
    assert "on_arrival" not in _rows(swept)["09:00"], "nobody could tell of any start"


# --- the order -------------------------------------------------------------------------


GATE = {"on_arrival": "gate shut at km 0.4", "shut_severity": 0.9}
TIDE = {"on_arrival": "high water on tidal ground at km 0.4", "tidal_severity": 0.855}
ROAD = {"on_arrival": "road closed at km 0.4", "closed_roads": 1}


@pytest.mark.parametrize(
    ("worse", "better"),
    [
        (ROAD, TIDE),
        (TIDE, {"peak_wbgt_c": 31.0}),
        ({"peak_wbgt_c": 31.0}, GATE),
        ({"dry_past_limit_min": 60.0}, GATE),
        ({"peak_wbgt_c": 31.0, "dry_past_limit_min": 60.0}, {"peak_wbgt_c": 31.0}),
        ({"dry_past_limit_min": 5.0}, GATE),
        # Heat past its floor by itself, however long the other is without water.
        ({"peak_wbgt_c": 32.5}, {"dry_past_limit_min": 60.0}),
        ({"dry_past_limit_min": 186.0}, {"dry_past_limit_min": 36.0, "dark_minutes": 90.0}),
        (GATE, {"peak_wbgt_c": 29.0}),
        (GATE, {"dark_minutes": 60.0}),
        # A rule somebody read off a page weighs half a gate on the map.
        (GATE, GATE | {"shut_severity": 0.45}),
    ],
)
def test_what_is_shut_stands_where_its_tier_does(
    worse: dict[str, Any], better: dict[str, Any]
) -> None:
    """The earlier hour wins a draw, so the better one is the later."""
    assert _pick([_row("07:00", **worse), _row("08:00", **better)]).start.hour == 8


def test_a_start_that_loses_the_only_tap_is_not_taken_for_having_one_dry_stretch(
    tmp_path: Path,
) -> None:
    """Two stretches past the limit with a tap between them, or one of both together."""
    north = 1 / 111_195.0
    gpd.GeoDataFrame(
        {"kind": ["drinking_water"], "opening_hours": ["Mo-Su 08:00-20:00"], "name": ["tap"]},
        geometry=[Point(-94.5, 38.0 + 26_000 * north)],
        crs="EPSG:4326",
    ).to_file(tmp_path / "amenities.gpkg", driver="GPKG")
    ends = [(38.0, -94.5, None), (38.0 + 52_000 * north, -94.5, None)]
    line, out = tmp_path / "line.gpx", tmp_path / "out"
    gpx_write(Route(id="r", points=densify(normalize(ends), 50), source="imported"), line)
    asked = ["repair", str(line), "--date", "2027-03-15", "--score-only", "--offline"]
    asked += ["--fixtures", str(tmp_path), "--start-window", "04:00-09:30", "--out", str(out)]
    made = CliRunner().invoke(app, asked)
    assert made.exit_code == 0, made.output
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    assert plan.start_choice is not None
    assert plan.etas[0].time() == time(7, 30), plan.start_choice.reason
    sweep = plan.result("start_time_optimizer")
    assert sweep is not None
    rows = _rows(sweep)
    assert rows["05:00"]["dry_past_limit_min"] > 3 * rows["07:30"]["dry_past_limit_min"] > 0


def test_the_reason_says_when_water_settled_it() -> None:
    said = _pick([_row("07:00", dry_past_limit_min=186.0), _row("08:00", dry_past_limit_min=36.0)])
    assert said.start.hour == 8
    assert (
        "36 min in all past the safe time between water, where a start at 07:00 has 186 min"
        in said.reason
    )


def test_a_time_limit_comes_before_a_closed_road() -> None:
    limits = TimeConstraints(arrive_by=ETAS[0].replace(hour=10))
    choice = _pick([_row("07:00", **ROAD), _row("08:00")], limits)
    assert choice.start.hour == 7
    assert "though it meets this: road closed at km 0.4" in choice.reason
    assert "Every start that is clear breaks a time limit" in choice.reason


def test_a_clear_hour_with_no_forecast_is_not_set_aside_for_one_on_a_closed_road() -> None:
    choice = _pick([_row("07:00", **ROAD), _row("12:00", peak_wbgt_c=None)])
    assert choice.start.hour == 12 and "clear of what a start at 07:00 would meet" in choice.reason


def test_nothing_is_said_of_a_gate_that_settled_nothing() -> None:
    assert "gate" not in _pick([_row("07:00"), _row("08:00", **GATE)]).reason


# --- the hours ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("spec", "at", "shut"),
    [
        ("Mo-Su 07:00-22:00", "2026-09-04T22:30", "2026-09-04T22:00"),
        ("Mo-Su 07:00-22:00", "2026-09-05T05:30", "2026-09-04T22:00"),
        ("Mo-Su 18:00-02:00", "2026-09-05T03:00", "2026-09-05T02:00"),
        ("Mo-Su 08:00-18:00; We 12:00-13:00 off", "2026-09-04T19:00", "2026-09-04T18:00"),
        ("Fr 07:00-12:00", "2026-09-04T06:00", None),
    ],
)
def test_when_a_place_that_is_shut_did_shut(spec: str, at: str, shut: str | None) -> None:
    found = last_open(spec, datetime.fromisoformat(at))
    assert found == (datetime.fromisoformat(shut) if shut else None)


def _gate_and_sweep(*rows: SegmentMeasurement) -> list[ScorerResult]:
    """A gate at 400 m that a start at 06:00 finds shut and one at 07:58 finds open."""
    flag = Flag(
        scorer="access_hours",
        segment_id="s00000",
        kind=FlagKind.SOFT,
        tier=Tier.COMFORT,
        severity=0.9,
        reason_code="gate_shut_at_eta",
        detail="gate",
        ground_m=((400.0, 400.0),),
    )
    later = SegmentMeasurement(
        segment_id=f"shut@{place_of(flag)}", values={"later": "2026-09-04T07:58"}
    )
    return [
        ScorerResult(name="access_hours", flags=[flag]),
        ScorerResult(name="start_time_optimizer", measurements=[later, *rows]),
    ]


def test_a_start_out_in_a_weather_warning_is_not_offered() -> None:
    now = datetime(2026, 9, 4, 6)
    etas = [now, now + timedelta(minutes=6)]
    request = PlanRequest(mode="repair", date=now.date())
    flood = Flag(
        scorer="hazards",
        segment_id="route",
        kind=FlagKind.SOFT,
        tier=Tier.COMFORT,
        severity=0.9,
        reason_code="flood_warning",
        holds=(now.replace(hour=8), now.replace(hour=12)),
    )
    results = [*_gate_and_sweep(), ScorerResult(name="hazards", flags=[flood])]
    [said] = when_open(results, etas, request)
    assert "No start you can take finds it open: one at 07:58 is out in the weather warning" in said
    ended = flood.model_copy(update={"holds": (None, now.replace(hour=7))})
    results[-1] = ScorerResult(name="hazards", flags=[ended])
    assert when_open(results, etas, request)[0].endswith("A start at 07:58 finds it open.")


def test_a_start_in_dangerous_heat_is_offered_with_those_words() -> None:
    now = datetime(2026, 9, 4, 6)
    rows = [
        SegmentMeasurement(segment_id=f"start@{at}", values={"start": at, "peak_wbgt_c": peak})
        for at, peak in (("06:00", 27.0), ("08:00", 31.0))
    ]
    request = PlanRequest(mode="repair", date=now.date())
    [said] = when_open(_gate_and_sweep(*rows), [now, now + timedelta(hours=1)], request)
    assert said.endswith("A start at 07:58 finds it open, but is in dangerous heat.")
    [said] = when_open(_gate_and_sweep(rows[0]), [now, now + timedelta(hours=1)], request)
    assert said.endswith("A start at 07:58 finds it open. Its heat was not looked at.")


def test_a_flag_kept_from_another_start_is_given_no_advice() -> None:
    now = datetime(2026, 9, 4, 6)
    flag = Flag(
        scorer="access_hours",
        segment_id="s00000",
        kind=FlagKind.SOFT,
        tier=Tier.COMFORT,
        severity=0.9,
        reason_code="gate_shut_at_eta",
        detail="gate",
        ground_m=((400.0, 400.0),),
    )
    row = SegmentMeasurement(
        segment_id=f"shut@{place_of(flag)}", values={"later": "2026-09-04T07:58"}
    )
    swept = ScorerResult(name="start_time_optimizer", measurements=[row])
    request = PlanRequest(mode="repair", date=now.date())

    def said(flag: Flag) -> list[str]:
        result = ScorerResult(name="access_hours", flags=[flag])
        return when_open([result, swept], [now, now + timedelta(hours=1)], request)

    assert said(flag) == ["SHUT AT YOUR HOUR, km 0.4: gate. A start at 07:58 finds it open."]
    assert said(flag.model_copy(update={"measured_for": now - timedelta(days=1)})) == []
