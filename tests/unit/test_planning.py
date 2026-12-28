"""`longrun.planning`: what may be asked for, and that every door reaches the same planner.

The engine here is a stand-in for GraphHopper at `paths`, the one method the cached router
calls, so everything above the socket is the real code: the cache, the shaping, the loop, the
scorers and the writers. It draws straight lines between the points it is given and a bowed
one when it is told to keep out of an area.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, suppress
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.export.sheet_md import render_markdown
from longrun.core.geo.gpx import gpx_write, haversine_m, normalize
from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.models.plan import Plan
from longrun.core.models.request import LockedRange, PlanRequest
from longrun.core.plan.scratchpad import Scratchpad
from longrun.core.routing.base import NoRouteError
from longrun.planning import BadRequest, _places_wanted, best_stop, build_request, parse_overrides

DAY = "2026-03-15"
FERRY, PARK = "37.7955,-122.3937", "37.7825,-122.4200"
runner = CliRunner()


def _ask(**fields: Any) -> Any:
    ends = {"from": FERRY, "to": PARK, "date": DAY}
    return build_request({**ends, **{k: v for k, v in fields.items()}})


# --- reading a request -----------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "km", "pct"),
    [
        ("30", 30.0, 10.0),
        (30, 30.0, 10.0),
        ("28-32", 30.0, 6.667),
        ("28-32 km", 30.0, 6.667),
        ("20mi", 32.187, 10.0),
    ],
)
def test_a_distance_is_a_number_or_a_range(said: Any, km: float, pct: float) -> None:
    request = _ask(target_km=said).request
    assert request.target_distance_km == pytest.approx(km, abs=0.01)
    assert request.distance_tolerance_pct == pytest.approx(pct, abs=0.01)


def test_the_three_time_limits_reach_the_request() -> None:
    limits = _ask(
        start="06:00", arrive_by="11:30", earliest_start="05:45", total_budget="5:15"
    ).request.time_constraints
    assert limits.arrive_by == datetime(2026, 3, 15, 11, 30)
    assert limits.earliest_start == datetime(2026, 3, 15, 5, 45)
    assert limits.total_budget == timedelta(hours=5, minutes=15)


def test_an_arrival_earlier_than_the_start_is_the_next_morning() -> None:
    limits = _ask(start="20:00", arrive_by="02:00").request.time_constraints
    assert limits.arrive_by == datetime(2026, 3, 16, 2, 0)


def test_only_an_arrive_by_time_means_find_me_a_start() -> None:
    asked = _ask(arrive_by="11:00")
    assert asked.request.start_time is None
    assert asked.request.start_window.latest == time(11)
    assert any("no start given" in note for note in asked.notes)


def test_an_earliest_start_moves_the_default_and_never_a_time_somebody_gave() -> None:
    assert _ask(earliest_start="09:00").start_at == datetime(2026, 3, 15, 9)
    assert _ask(earliest_start="09:00", start="08:00").start_at == datetime(2026, 3, 15, 8)


def test_a_window_is_a_string_or_a_mapping() -> None:
    for said in ("06:00-09:30", {"earliest": "06:00", "latest": "09:30"}):
        window = _ask(start_window=said).request.start_window
        assert (window.earliest, window.latest) == (time(6), time(9, 30))


def test_a_loop_needs_a_length_or_somewhere_to_go() -> None:
    with pytest.raises(BadRequest, match="target distance"):
        build_request({"from": FERRY, "loop": True, "date": DAY})
    loop = build_request({"from": FERRY, "loop": True, "date": DAY, "target_km": 12}).request
    assert loop.loop and loop.start == loop.end


@pytest.mark.parametrize(
    ("fields", "says"),
    [
        ({"target_km": "far"}, "target_km"),
        ({"target_km": "32-28"}, "backwards"),
        ({"start": "half seven"}, "HH:MM"),
        ({"start_window": "09:00"}, "HH:MM-HH:MM"),
        ({"start_window": "09:00-06:00"}, "before it begins"),
        ({"arrive_by": "2026-03-15T11:00+01:00"}, "local time"),
        ({"total_budget": "ages"}, "total_budget"),
        ({"overrides": {"shade_please": 1}}, "no preference named shade_please"),
        ({"overrides": {"routing": 1}}, "no preference named routing"),
        ({"loop": True}, "ends where it starts"),
        ({"pace": 5}, "unknown field"),
    ],
)
def test_what_cannot_be_read_is_refused_by_name(fields: dict[str, Any], says: str) -> None:
    with pytest.raises(BadRequest, match=says):
        _ask(**fields)


def test_an_override_reads_its_value_as_yaml() -> None:
    assert parse_overrides(["sun.hot=-1", "darkness_tolerance=true", "surface=dirt"]) == {
        "sun.hot": -1,
        "darkness_tolerance": True,
        "surface": "dirt",
    }


def test_a_stop_is_its_whole_name_before_a_part_of_one() -> None:
    here, there = LatLon(lat=37.1, lon=-122.0), LatLon(lat=37.9, lon=-122.0)
    stops = [("San Jose Diridon Station", here), ("Diridon", there), ("Diridon Annex", here)]
    assert best_stop("diridon", stops) == ("Diridon", there)
    # Two that fit equally: the one near where the run already goes.
    pair = [("Civic Center A", there), ("Civic Center B", here)]
    assert best_stop("civic center", pair, near=[here]) == ("Civic Center B", here)
    assert best_stop("nowhere", stops) is None


# --- through each door -------------------------------------------------------------


class Engine:
    """Straight lines between the points asked for, a block wide of any area to avoid."""

    asked: list[dict[str, Any]] = []
    #: Pairs further apart than this have no route, which is how a river behaves.
    longest_hop_m = math.inf

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def paths(self, body: dict[str, Any], waypoints: list[LatLon]) -> list[dict[str, Any]]:
        Engine.asked.append(body)
        areas = (body.get("custom_model") or {}).get("areas")
        coords: list[list[float]] = []
        total = 0.0
        for a, b in zip(waypoints[:-1], waypoints[1:], strict=True):
            hop = haversine_m(a.lat, a.lon, b.lat, b.lon)
            if hop > Engine.longest_hop_m:
                raise NoRouteError(a, b, detail="Connection between locations not found")
            total += hop
            steps = max(2, int(hop // 50))
            for i in range(steps + 1):
                f = i / steps
                bow = 0.0006 * math.sin(math.pi * f) if areas else 0.0
                coords.append([a.lon + (b.lon - a.lon) * f, a.lat + (b.lat - a.lat) * f + bow])
        path = {
            "points": {"type": "LineString", "coordinates": coords},
            "points_encoded": False,
            "distance": total,
            "time": int(total * 360),
            "details": {},
        }
        return [path]

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        return track, [None] * len(track.points)

    def match_path(self, track: Route) -> dict[str, Any]:
        return {"points": {"coordinates": [[p.lon, p.lat] for p in track.points]}}


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[type[Engine]]:
    monkeypatch.setattr("longrun.core.routing.graphhopper.GraphHopperRouter", Engine)
    monkeypatch.setattr("longrun.planning._answers", lambda url: True)
    monkeypatch.setattr(Engine, "asked", [])
    monkeypatch.setattr(Engine, "longest_hop_m", math.inf)
    monkeypatch.setenv("LONGRUN_FIXTURES", str(tmp_path / "empty"))
    monkeypatch.setenv("LONGRUN_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LONGRUN_GRAPHHOPPER_URL", "http://router.invalid")
    yield Engine


def _plan(tmp_path: Path, *args: str, code: int = 0) -> tuple[Plan | None, str]:
    out = tmp_path / "out"
    fixed = ["--date", DAY, "--fixtures", str(tmp_path / "empty"), "--out", str(out)]
    result = runner.invoke(app, ["plan", *fixed, "--utc-offset", "-7", *args])
    assert result.exit_code == code, result.output
    if code:
        return None, result.output
    return Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8")), result.output


def test_a_loop_of_a_length_from_one_point(engine: Any, tmp_path: Path) -> None:
    """Scope 6.1's "30 km loop from X", which was a check that reported the shortfall."""
    plan, _ = _plan(tmp_path, "--from", FERRY, "--loop", "--target-km", "5", "--rounds", "0")
    assert plan is not None
    assert plan.route.length_m == pytest.approx(5_000, rel=0.1)
    assert plan.request.loop and plan.request.shape_via and plan.request.via == []
    assert plan.verify is not None
    seven = next(c for c in plan.verify.results if c.number == 7)
    assert seven.status == "passed", seven


def test_a_point_to_point_run_is_drawn_out_to_its_target(engine: Any, tmp_path: Path) -> None:
    plan, _ = _plan(tmp_path, "--from", FERRY, "--to", PARK, "--target-km", "4-4.5")
    assert plan is not None
    assert 4_000 <= plan.route.length_m <= 4_500


def test_the_limits_and_the_overrides_reach_the_plan_and_not_the_profile(
    engine: Any, tmp_path: Path
) -> None:
    plan, _ = _plan(
        tmp_path,
        *("--from", FERRY, "--to", PARK, "--start", "08:00", "--rounds", "0"),
        *("--arrive-by", "08:10", "--total-budget", "0:15", "--set", "detour_tolerance_pct=25"),
    )
    assert plan is not None
    codes = {f.reason_code for f in plan.residual_flags if f.scorer == "time_constraints"}
    assert codes == {"arrives_late", "over_time_budget"}
    assert plan.profile.detour_tolerance_pct.value == 25
    from longrun.core.preferences.store import load_profile

    assert load_profile().detour_tolerance_pct.value == 10
    manifest = plan.manifest
    assert (manifest.caps["api_calls"], manifest.caps["imagery_tiles"]) == (200, 10)
    assert manifest.caps["seconds"] == 180 and manifest.elapsed_s is not None


def test_a_window_is_settled_on_an_hour_the_sheet_explains(engine: Any, tmp_path: Path) -> None:
    """05:00 in March is dark in San Francisco, and until M34 a window was scored at it."""
    plan, said = _plan(
        tmp_path,
        *("--from", FERRY, "--to", PARK, "--start-window", "05:00-10:00", "--rounds", "0"),
    )
    assert plan is not None and plan.start_choice is not None
    assert plan.etas[0] == plan.start_choice.start > datetime(2026, 3, 15, 6)
    assert f"start {plan.start_choice.start:%H:%M}" in said
    sheet = (tmp_path / "out" / "sheet.md").read_text(encoding="utf-8")
    assert plan.start_choice.reason in sheet


def test_a_window_past_midnight_is_planned_from_end_to_end(engine: Any, tmp_path: Path) -> None:
    """22:00-02:00 was refused as ending before it began."""
    plan, said = _plan(
        tmp_path,
        *("--from", FERRY, "--to", PARK, "--start-window", "22:00-02:00", "--rounds", "0"),
        *("--earliest-start", "00:15"),
    )
    assert plan is not None and plan.start_choice is not None
    assert plan.request.date == date(2026, 3, 15)
    assert plan.etas[0] == plan.start_choice.start == datetime(2026, 3, 16, 0, 30)
    assert plan.start_choice.considered == 9, "the whole night, on every pass"
    assert "start 2026-03-16 00:30" in said
    sheet = (tmp_path / "out" / "sheet.md").read_text(encoding="utf-8")
    assert "This plan starts at 00:30 on 2026-03-16" in sheet


def test_the_limits_of_a_night_are_on_the_right_side_of_midnight() -> None:
    asked = _ask(start_window="22:00-02:00", arrive_by="04:00", earliest_start="23:00")
    assert asked.start_at == datetime(2026, 3, 15, 23)
    assert asked.request.time_constraints.arrive_by == datetime(2026, 3, 16, 4)
    late = _ask(start_window="22:00-02:00", earliest_start="00:30").request
    assert late.start_window is not None and late.start_window.earliest == time(22)
    assert late.time_constraints.earliest_start == datetime(2026, 3, 16, 0, 30)
    with pytest.raises(BadRequest, match="before the earliest start"):
        _ask(start_window="22:00-02:00", earliest_start="2026-03-16T03:00")
    # Without the date, 03:00 is an hour after that night and 18:00 is four before it.
    with pytest.raises(BadRequest, match="before the earliest start"):
        _ask(start_window="22:00-02:00", earliest_start="03:00")
    assert _ask(start_window="22:00-02:00", earliest_start="18:00").start_at.hour == 22


@pytest.mark.parametrize(
    ("window", "starts"),
    [
        ("01:00-03:30", ["01:00", "01:30", "03:00", "03:30"]),
        ("02:15-02:45", ["03:15", "03:45"]),
    ],
)
def test_nobody_starts_in_the_hour_the_clocks_jump_over(
    engine: Any, tmp_path: Path, window: str, starts: list[str]
) -> None:
    plan, _ = _plan(
        tmp_path,
        *("--from", FERRY, "--to", PARK, "--start-window", window, "--rounds", "0"),
        *("--date", "2027-03-14"),
    )
    assert plan is not None and plan.start_choice is not None
    swept = next(r for r in plan.results if r.name == "start_time_optimizer")
    rows = [str(m.values["start"]) for m in swept.measurements if "@" in m.segment_id]
    assert [row[-5:] for row in rows] == starts
    assert f"{plan.etas[0]:%H:%M}" in starts


def test_no_route_names_the_two_points_that_do_not_join(engine: Any, tmp_path: Path) -> None:
    Engine.longest_hop_m = 5_000.0
    _, said = _plan(
        tmp_path,
        *("--from", FERRY, "--via", "37.7900,-122.4000", "--to", "37.7000,-122.4686"),
        code=4,
    )
    assert "via point 1 could not be joined to the finish" in said


def test_an_avoided_area_holds_on_the_opening_line(engine: Any, tmp_path: Path) -> None:
    ring = [[-122.43, 37.78], [-122.425, 37.78], [-122.425, 37.785], [-122.43, 37.78]]
    area = tmp_path / "keep-out.json"
    area.write_text(json.dumps({"type": "Polygon", "coordinates": [ring]}), encoding="utf-8")
    _plan(tmp_path, "--from", FERRY, "--to", PARK, "--avoid-polygon", str(area), "--rounds", "0")
    assert "avoid_0" in json.dumps(Engine.asked[0]["custom_model"]["areas"])


def _gpx(tmp_path: Path) -> Path:
    raw = [(37.7749, -122.4194 + i * 0.0005, None) for i in range(121)]
    path = tmp_path / "mine.gpx"
    gpx_write(Route(id="mine", points=normalize(raw)), path)
    return path


def _flag_the_middle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every scorer as it is, and one more complaint about the street `_gpx` runs along."""
    from longrun.core.models.measurement import (
        Flag,
        FlagKind,
        ScorerResult,
        SegmentMeasurement,
        Tier,
    )
    from longrun.core.plan import pipeline

    real = pipeline.run_scorers

    def flagged(route: Any, segments: Any, *args: Any, **kwargs: Any) -> Any:
        results = real(route, segments, *args, **kwargs)
        on_it = [
            s
            for s in segments
            if 2000 < s.cum_start_m < 2500
            and all(abs(p.lat - 37.7749) < 1e-6 for p in route.points[s.start_idx : s.end_idx + 1])
        ]
        flags = [
            Flag(
                scorer="street",
                segment_id=s.id,
                kind=FlagKind.HARD,
                tier=Tier.SAFETY,
                severity=1.0,
                reason_code="bad_street",
            )
            for s in on_it
        ]
        # It looked at all of it, so a line it has nothing to say of is a clean one (ADR 0090).
        rows = [SegmentMeasurement(segment_id=s.id, values={"on_it": s in on_it}) for s in segments]
        return [*results, ScorerResult(name="street", flags=flags, measurements=rows)]

    monkeypatch.setattr(pipeline, "run_scorers", flagged)


def test_repair_improves_the_flagged_stretch_and_nothing_else(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scope 6.1: "same scoring and improvement loop, applied to a user-supplied GPX". It
    scored the line once and stopped."""
    _flag_the_middle(monkeypatch)
    gpx, out = _gpx(tmp_path), tmp_path / "out"
    base = ["repair", str(gpx), "--date", DAY, "--fixtures", str(tmp_path / "empty")]
    result = runner.invoke(app, [*base, "--out", str(out)])
    assert result.exit_code == 0, result.output
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))

    assert [a.outcome for a in plan.attempts] == ["rerouted"]
    assert not [f for f in plan.residual_flags if f.scorer == "street"]
    mine = {
        (round(p.lat, 6), round(p.lon, 6))
        for p in Plan.model_validate_json((out / "plan.json").read_text("utf-8")).route.points
    }
    ends = [(37.7749, round(-122.4194 + i * 0.0005, 6)) for i in (0, 1, 2, 110, 120)]
    assert all(end in mine for end in ends), "the runner's own points outside the detour stay"

    for keep in (["--score-only"], ["--lock", "1500-3500"]):
        kept = tmp_path / keep[0].strip("-")
        result = runner.invoke(app, [*base, *keep, "--out", str(kept)])
        assert result.exit_code == 0, result.output
        again = Plan.model_validate_json((kept / "plan.json").read_text(encoding="utf-8"))
        assert len(again.route.points) == 121, f"{keep} moved the line"


def test_a_lock_set_on_a_stored_plan_holds_when_it_is_repaired_again(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scope 7.8's `lock_segment` and `import_route`, through the MCP door and the CLI's."""
    from longrun.tools.server import build_server

    _flag_the_middle(monkeypatch)
    tools = {t.name: t.fn for t in build_server()._tool_manager.list_tools()}
    first = tools["repair"](
        gpx_path=str(_gpx(tmp_path)), date=DAY, out_dir=str(tmp_path / "a"), score_only=True
    )
    assert first["checked"], first
    past = tools["lock_segment"](first["plan_path"], 100_000.0, 200_000.0)
    assert "locked" not in past and "m long" in str(past), "a lock past the finish holds nothing"
    tools["lock_segment"](first["plan_path"], 1500.0, 3500.0, reason="my favourite street")
    tools["pin_waypoint"](first["plan_path"], 37.7749, -122.4094)

    again = tools["repair"](gpx_path=first["plan_path"], out_dir=str(tmp_path / "b"))
    plan = Plan.model_validate_json(Path(again["plan_path"]).read_text(encoding="utf-8"))
    assert again["rounds"] == 0 and len(plan.route.points) == 121
    assert [lock.reason for lock in plan.request.locked] == ["my favourite street"]
    assert len(plan.request.via) == 1


def _ask_tool(name: str, **given: Any) -> dict[str, Any]:
    """A tool asked as a chat client asks it, through the server."""
    import asyncio

    from longrun.tools.server import build_server

    answer = asyncio.run(build_server().call_tool(name, given))
    assert not answer.is_error, answer
    found = answer.structured_content
    return found.get("result", found)


@pytest.fixture
def folder(tmp_path: Path) -> dict[str, Any]:
    """What the `repair` tool leaves: a plan.json with its scratchpad.json beside it."""
    made = _ask_tool(
        "repair",
        gpx_path=str(_gpx(tmp_path)),
        date=DAY,
        out_dir=str(tmp_path / "a"),
        score_only=True,
    )
    assert made["checked"], made
    return made


@pytest.mark.parametrize("argument", ["plan_path", "scratchpad_path"])
@pytest.mark.parametrize("given", ["plan_path", "scratchpad_path"])
def test_a_lock_and_a_pin_reach_the_plan_whichever_file_they_are_given(
    folder: dict[str, Any], tmp_path: Path, argument: str, given: str
) -> None:
    """`plan` returns both paths. Given the scratchpad the two answered success, and nothing ever
    read what they wrote there (ADR 0149)."""
    stored, pad = Path(folder["plan_path"]), Path(folder["scratchpad_path"])
    (stored.with_name("sheet.md")).write_text("before", encoding="utf-8")
    record = pad.read_bytes()
    file = {argument: folder[given]}

    locked = _ask_tool("lock_segment", **file, start_m=1500, end_m=3500, reason="my street")
    pinned = _ask_tool("pin_waypoint", **file, lat=37.7749, lon=-122.4094)
    assert locked["checked"] and pinned["checked"]
    assert locked["written"] == pinned["written"] == str(stored)

    request = Plan.model_validate_json(stored.read_text(encoding="utf-8")).request
    assert [lock.reason for lock in request.locked] == ["my street"] and len(request.via) == 1
    assert pad.read_bytes() == record, "the scratchpad is the loop's record and not an edit's"
    assert stored.with_name("sheet.md").read_text(encoding="utf-8") != "before"
    assert len(_ask_tool("plan_versions", plan_path=str(stored))["versions"]) == 3

    past = _ask_tool("lock_segment", **file, start_m=90_000, end_m=91_000)
    assert past["checked"] is False and "m long" in past["reason"]
    if given == "scratchpad_path":
        assert str(pad) not in pinned["reason"], "a repair of the scratchpad is refused"


def test_a_scratchpad_with_no_plan_of_its_own_beside_it_is_refused(
    folder: dict[str, Any], tmp_path: Path
) -> None:
    """A repair that only scores leaves the scratchpad of the plan that was there before."""
    pad, stored = Path(folder["scratchpad_path"]), Path(folder["plan_path"])
    text = stored.read_text(encoding="utf-8")
    other = json.loads(text) | {"id": "another"}
    stored.write_text(json.dumps(other), encoding="utf-8")
    for because in ("is another plan", "no plan.json is beside it"):
        lock = _ask_tool("lock_segment", plan_path=str(pad), start_m=100, end_m=900)
        pin = _ask_tool("pin_waypoint", plan_path=str(pad), lat=37.7749, lon=-122.4094)
        for answer in (lock, pin):
            assert answer["checked"] is False and because in answer["reason"], answer
            assert "plan.json" in answer["reason"]
        if stored.exists():
            assert json.loads(stored.read_text(encoding="utf-8")) == other
            stored.unlink()
    stored.write_text("{", encoding="utf-8")
    broken = _ask_tool("lock_segment", plan_path=str(pad), start_m=100, end_m=900)
    assert "the plan.json beside it cannot be read" in broken["reason"]


def test_a_pin_with_its_numbers_the_wrong_way_round_is_answered_with_a_reason(
    folder: dict[str, Any],
) -> None:
    stored = Path(folder["plan_path"])
    before = stored.read_bytes()
    answer = _ask_tool("pin_waypoint", plan_path=str(stored), lat=-122.4, lon=37.77)
    assert answer["checked"] is False and "latitude comes first" in answer["reason"]
    assert stored.read_bytes() == before


@pytest.mark.parametrize("name", ["lock_segment", "pin_waypoint"])
def test_a_lock_or_a_pin_on_what_is_no_plan_is_answered_with_a_reason(
    tmp_path: Path, name: str
) -> None:
    """Scope 7.8 writes `lock_segment(gpx, range)`, and a GPX was "Expecting value: line 1"."""
    where = {"start_m": 1, "end_m": 2} if name == "lock_segment" else {"lat": 37.77, "lon": -122.4}
    (tmp_path / "list.json").write_text("5", encoding="utf-8")
    for path, because in (
        (_gpx(tmp_path), "give `repair` the `locks` and `via`"),
        (tmp_path / "list.json", "is not a stored plan"),
        (tmp_path / "none.json", "could not read"),
    ):
        answer = _ask_tool(name, plan_path=str(path), **where)
        assert answer["checked"] is False and because in answer["reason"], answer


def test_a_lock_that_ends_before_it_starts_is_answered_with_a_reason(
    folder: dict[str, Any],
) -> None:
    stored = folder["plan_path"]
    for start_m, end_m in ((900, 400), (400, 400), (-5, 400)):
        answer = _ask_tool("lock_segment", plan_path=stored, start_m=start_m, end_m=end_m)
        assert answer["checked"] is False and "from its start on to its end" in answer["reason"]
        ends = ["--from-m", str(start_m), "--to-m", str(end_m)]
        shell = runner.invoke(app, ["edit", "lock", stored, *ends])
        assert shell.exit_code == 2 and "from its start on to its end" in shell.output


def test_every_other_tool_says_what_a_scratchpad_is_and_names_the_plan(
    folder: dict[str, Any],
) -> None:
    files = {"PAD": folder["scratchpad_path"], "PLAN": folder["plan_path"]}
    for name, given in (
        ("explain_plan", {"plan_path": "PAD"}),
        ("edit_plan", {"plan_path": "PAD", "operation": "reroute"}),
        ("refresh_plan", {"plan_path": "PAD"}),
        ("plan_versions", {"plan_path": "PAD"}),
        ("metrics", {"plan_path": "PAD"}),
        ("export", {"plan_path": "PAD", "format": "md", "destination": "sheet.md"}),
        ("repair", {"gpx_path": "PAD", "out_dir": "b"}),
        ("route_diff", {"a": "PLAN", "b": "PAD"}),
        ("render", {"path": "PAD"}),
        ("profile_keep", {"plan_path": "PAD"}),
    ):
        answer = _ask_tool(name, **{key: files.get(value, value) for key, value in given.items()})
        assert answer["checked"] is False
        assert "is the working record of a plan" in answer["reason"], (name, answer)
        assert answer["reason"].endswith(folder["plan_path"])


# --- where an answer is to be written, asked before the work ----------------------


def test_a_tool_refuses_a_folder_for_a_file_and_a_file_for_a_folder_before_the_work(
    folder: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def worked(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("it worked first")

    for each in ("longrun.planning.run_repair", "longrun.core.export.formats.export_plan"):
        monkeypatch.setattr(each, worked)
    gpx, there, file = str(tmp_path / "mine.gpx"), str(tmp_path), str(tmp_path / "file")
    Path(file).write_text("mine", encoding="utf-8")
    for name, given in (
        ("export", {"plan_path": folder["plan_path"], "format": "md", "destination": there}),
        ("gpx_write", {"gpx_path": gpx, "destination": there}),
        ("render", {"path": gpx, "destination": there}),
        ("route", {"points": [[37.77, -122.41], [37.78, -122.41]], "destination": there}),
        ("map_match", {"gpx_path": gpx, "destination": there}),
    ):
        answer = _ask_tool(name, **given)
        assert answer["checked"] is False and "is a folder" in answer["reason"], (name, answer)
    for out in (file, f"{file}/in/it"):
        answer = _ask_tool("repair", gpx_path=gpx, date=DAY, out_dir=out)
        assert answer["checked"] is False and f"{file} is a file" in answer["reason"]
    assert Path(file).read_text(encoding="utf-8") == "mine"


def test_a_command_refuses_a_folder_for_a_file_and_a_file_for_a_folder_before_the_work(
    folder: dict[str, Any], tmp_path: Path
) -> None:
    """Each ended in a traceback, most of them after the work."""
    stored, gpx = folder["plan_path"], str(tmp_path / "mine.gpx")
    there, file = str(tmp_path), str(tmp_path / "file")
    Path(file).write_text("mine", encoding="utf-8")
    ends = ["--from-m", "500", "--to-m", "900"]
    for args, because in (
        (["export", stored, "--md", "--out", there], "is a folder"),
        (["export", stored, "--gpx", "--out", there], "is a folder"),
        (["render", stored, "--out", file], "is a file"),
        (["repair", gpx, "--date", DAY, "--out", file], "is a file"),
        (["plan", "--from", FERRY, "--to", PARK, "--date", DAY, "--out", file], "is a file"),
        (["edit", "alternatives", stored, *ends, "--out", file], "is a file"),
        (["edit", "choose", stored, *ends, "--alternative", gpx, "--out", f"{file}/p"], "a file"),
        (["edit", "reroute", stored, "--out", f"{file}/plan.json"], "is a file"),
        (["refresh", stored, "--out", f"{file}/plan.json"], "is a file"),
    ):
        said = runner.invoke(app, args)
        assert said.exit_code == 2 and "error: --out" in said.output, (args, said.output)
        assert because in " ".join(said.output.split()), said.output
    assert Path(file).read_text(encoding="utf-8") == "mine"


def test_a_repair_nobody_can_reroute_says_so_on_the_sheet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("longrun.planning._answers", lambda url: False)
    out = tmp_path / "out"
    result = runner.invoke(
        app,
        ["repair", str(_gpx(tmp_path)), "--date", DAY, "--out", str(out)]
        + ["--fixtures", str(tmp_path / "empty")],
    )
    assert result.exit_code == 0, result.output
    assert "Scored as given, not improved" in (out / "sheet.md").read_text(encoding="utf-8")


def test_a_plan_that_fails_a_check_is_not_only_complete(tmp_path: Path) -> None:
    """The terminal's word for a plan two checks had failed was "status complete"."""
    args = ["repair", str(_gpx(tmp_path)), "--date", DAY, "--fixtures", str(tmp_path / "empty")]
    fine = runner.invoke(app, [*args, "--out", str(tmp_path / "a")])
    late = runner.invoke(app, [*args, "--total-budget", "0:01", "--out", str(tmp_path / "b")])
    assert "status complete\n" in fine.output, fine.output
    assert "status complete, with 1 failed check(s)\n" in late.output, late.output


def test_the_mcp_plan_tool_makes_a_plan(engine: Any, tmp_path: Path) -> None:
    from longrun.tools.server import build_server

    tools = {t.name: t.fn for t in build_server()._tool_manager.list_tools()}
    made = tools["plan"](
        start=FERRY, date=DAY, out_dir=str(tmp_path / "p"), loop=True, target_km="5", rounds=0
    )
    assert made["checked"], made
    assert made["length_m"] == pytest.approx(5_000, rel=0.1)
    refused = tools["plan"](start=FERRY, date=DAY, out_dir=str(tmp_path / "q"))
    assert refused["checked"] is False and "give an end" in refused["reason"]


def test_the_api_takes_the_same_request(engine: Any, tmp_path: Path) -> None:
    from pydantic import ValidationError

    from longrun.api.app import PlanSubmission, _run_plan

    submission = PlanSubmission(
        start=FERRY,
        loop=True,
        target_km="4.5-5.5",
        date=date(2026, 3, 15),
        start_window="05:00-10:00",
        arrive_by="11:30",
        total_budget_min=240,
        overrides={"sun.hot": -1},
        rounds=0,
    )
    _run_plan(submission, tmp_path / "plans", lambda *message: None)
    (stored,) = (tmp_path / "plans").glob("*/plan.json")
    plan = Plan.model_validate_json(stored.read_text(encoding="utf-8"))
    assert plan.start_choice is not None
    assert plan.request.time_constraints.total_budget == timedelta(hours=4)
    assert (plan.profile.sun.value.hot, plan.profile.sun.value.pivot_c) == (-1, 22.0)

    with pytest.raises(ValidationError, match="target distance"):
        PlanSubmission(start=FERRY, loop=True, date=date(2026, 3, 15))


def test_a_start_at_a_transit_stop(engine: Any, tmp_path: Path) -> None:
    """Scope 6.1: "start/end can be a transit stop"."""
    import geopandas
    from shapely.geometry import Point

    root = tmp_path / "empty"
    root.mkdir()
    frame = geopandas.GeoDataFrame(
        {"name": ["Embarcadero Station", "Embarcadero & Folsom"]},
        geometry=[Point(-122.3970, 37.7929), Point(-122.3900, 37.7900)],
        crs="EPSG:4326",
    )
    frame.to_file(root / "transit_stops.gpkg", driver="GPKG")

    plan, said = _plan(
        tmp_path, "--from", "stop:embarcadero station", "--to", PARK, "--rounds", "0"
    )
    assert plan is not None and "Embarcadero Station" in said
    assert plan.request.start == LatLon(lat=37.7929, lon=-122.3970)


def test_a_stop_that_is_not_found_is_said_to_be_outside_what_was_searched(tmp_path: Path) -> None:
    """Two stops in three of Portland's feed are beyond the region's outline, and "not in the
    loaded feeds" was not true of them (results/83)."""
    _, said = _plan(tmp_path, "--from", "stop:nowhere", "--to", PARK, code=2)
    assert "no transit stop named 'nowhere' inside bayarea" in " ".join(said.split())


def _car_parks(root: Path) -> None:
    import geopandas
    from shapely.geometry import Point

    root.mkdir(exist_ok=True)
    at = [Point(-122.3937, 37.7955), Point(-122.4068, 37.7890), Point(-122.4200, 37.7825)]
    frame = geopandas.GeoDataFrame({"kind": ["parking"] * 3}, geometry=at, crs="EPSG:4326")
    frame.to_file(root / "amenities.gpkg", driver="GPKG")


def _drives(plan: Plan) -> tuple[list[float | None], bool]:
    (crew,) = [r for r in plan.results if r.name == "crew_points"]
    meets = [m.values for m in crew.measurements if m.segment_id.startswith("meet#")]
    (asked,) = [c.checked for c in crew.coverage if c.kind == "crew_drive_time"]
    return [m.get("drive_min") for m in meets][1:], asked


def _driving(monkeypatch: pytest.MonkeyPatch) -> None:
    """A router that has a car's time for each leg as well: four minutes."""
    drawn_as = Engine.paths

    def driving(self: Engine, body: dict[str, Any], waypoints: list[LatLon]) -> list[Any]:
        (path,) = drawn_as(self, body, waypoints)
        if "leg_time" in (body.get("details") or []):
            gaps = range(len(waypoints) - 1)
            path["details"] = {
                "leg_time": [[i, i + 1, 240_000] for i in gaps],
                "leg_distance": [[i, i + 1, 1800.0] for i in gaps],
            }
        return [path]

    monkeypatch.setattr(Engine, "paths", driving)


@pytest.mark.parametrize("door", ["shell", "mcp"])
@pytest.mark.parametrize("line", ["gpx", "plan"])
def test_a_repair_has_its_crews_drives_from_the_router_it_reroutes_on(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str, door: str
) -> None:
    """The loop asked the region's router for its detours and told the crew there was none: a drawn
    plan lost its Drive column to `repair plan.json` (ADR 0134)."""
    _driving(monkeypatch)
    monkeypatch.delenv("LONGRUN_GRAPHHOPPER_URL")
    _car_parks(tmp_path / "empty")
    plan, _ = _plan(tmp_path, "--from", FERRY, "--to", PARK, "--start", "08:00", "--rounds", "0")
    assert plan is not None
    given = tmp_path / "out" / ("course.gpx" if line == "gpx" else "plan.json")
    out = tmp_path / "again"
    if door == "shell":
        args = ["repair", str(given), "--date", DAY, "--rounds", "1", "--out", str(out)]
        said = runner.invoke(app, [*args, "--fixtures", str(tmp_path / "empty")])
        assert said.exit_code == 0, said.output
    else:
        pytest.importorskip("mcp.server.mcpserver", reason="the `tools` extra is not installed")
        from longrun.tools.server import build_server

        tools = {t.name: t.fn for t in build_server()._tool_manager.list_tools()}
        made = tools["repair"](gpx_path=str(given), date=DAY, out_dir=str(out), rounds=1)
        assert made["checked"], made
    again = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    assert _drives(again) == ([4.0, 4.0], True)
    assert "| Drive |" in render_markdown(again)


def _eighteen_car_parks(tmp_path: Path) -> list[str]:
    """More than a table shows, and the ends of a run past them."""
    import geopandas
    from shapely.geometry import Point

    root = tmp_path / "empty"
    root.mkdir(exist_ok=True)
    at = [Point(-122.4000 + i * 0.0114, 37.7000) for i in range(18)]
    frame = geopandas.GeoDataFrame({"kind": ["parking"] * 18}, geometry=at, crs="EPSG:4326")
    frame.to_file(root / "amenities.gpkg", driver="GPKG")
    return ["--from", "37.7000,-122.4000", "--to", "37.7000,-122.2062"]


def test_a_plan_with_more_meet_points_than_a_table_shows_has_its_drives(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The table is thinned past twelve, and dropped the column: a drive is from the point before,
    which it may not show (ADR 0134)."""
    _driving(monkeypatch)
    plan, _ = _plan(tmp_path, *_eighteen_car_parks(tmp_path), "--start", "08:00", "--rounds", "0")
    assert plan is not None and len(_drives(plan)[0]) + 1 > 12

    sheet = (tmp_path / "out" / "sheet.md").read_text(encoding="utf-8")
    table = sheet[sheet.index("meet point(s)**") :].split("## ")[0]
    rows = [row for row in table.splitlines() if row.startswith("| ") and "unnamed" in row]
    assert 1 < len(rows) <= 12
    assert all("| 4 min |" in row for row in rows[1:]), "asked for, and not a sum of the legs"
    assert "Drive is from the row above" in table


def test_a_plan_whose_calls_ran_out_says_why_its_crew_has_no_drives(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The drives between those a table shows are asked for last (ADR 0154)."""
    from longrun.core.export.sheet_html import render_html
    from longrun.core.models.context import BudgetExceeded

    _driving(monkeypatch)
    answers = Engine.paths

    def spent(self: Engine, body: dict[str, Any], waypoints: list[LatLon]) -> list[Any]:
        if "leg_time" in (body.get("details") or []) and len(waypoints) <= 12:
            raise BudgetExceeded("external API budget exhausted (200 calls)")
        return answers(self, body, waypoints)

    monkeypatch.setattr(Engine, "paths", spent)
    plan, _ = _plan(tmp_path, *_eighteen_car_parks(tmp_path), "--start", "08:00", "--rounds", "0")
    assert plan is not None
    drives, asked = _drives(plan)
    assert set(drives) == {4.0} and not asked, "between all of them, and not those shown"
    [entry] = [e for e in plan.coverage.entries if e.kind == "crew_drive_time"]
    assert not entry.checked and "exhausted (200 calls)" in str(entry.reason)
    said = f"No drive times: {entry.reason}."
    assert said in (tmp_path / "out" / "sheet.md").read_text(encoding="utf-8")
    assert "No drive times: drives between meet points not computed" in render_html(plan)


def test_the_crew_tool_asks_the_router_of_the_region(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.tools.base import ToolSettings, score_with

    _driving(monkeypatch)
    monkeypatch.delenv("LONGRUN_GRAPHHOPPER_URL")
    _car_parks(tmp_path / "empty")
    plan, _ = _plan(tmp_path, "--from", FERRY, "--to", PARK, "--rounds", "0")
    line = str(tmp_path / "out" / "course.gpx")
    settings = ToolSettings(root=tmp_path / "empty")
    answer = score_with(settings, "crew_points", line, DAY, "08:00")
    meets = [m["values"] for m in answer["measurements"] if m["segment_id"].startswith("meet#")]
    assert [m.get("drive_min") for m in meets] == [None, 4.0, 4.0]


@pytest.mark.parametrize("door", ["shell", "mcp", "chat", "slider", "edit"])
def test_a_drawn_plan_keeps_its_crews_drives_through_every_re_score(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, door: str
) -> None:
    """Only the planner's own pass had a router, so the first refresh lost every driving time."""

    _driving(monkeypatch)
    monkeypatch.delenv("LONGRUN_GRAPHHOPPER_URL")
    _car_parks(tmp_path / "empty")
    plan, _ = _plan(tmp_path, "--from", FERRY, "--to", PARK, "--start", "08:00", "--rounds", "0")
    assert plan is not None and _drives(plan) == ([4.0, 4.0], True)

    path = tmp_path / "out" / "plan.json"
    where = ["--fixtures", str(tmp_path / "empty")]
    if door == "shell":
        said = runner.invoke(app, ["refresh", str(path), "--date", DAY, "--start", "09:00", *where])
        assert said.exit_code == 0, said.output
    elif door == "mcp":
        pytest.importorskip("mcp.server.mcpserver", reason="the `tools` extra is not installed")
        from longrun.tools.server import build_server

        tools = {t.name: t.fn for t in build_server()._tool_manager.list_tools()}
        tools["refresh_plan"](plan_path=str(path), date=DAY, start="09:00", write=True)
    elif door == "chat":
        from longrun.agent import edits
        from longrun.tools.base import ToolSettings

        at = datetime(2026, 3, 15, 9)
        edits.refresh(path, at, ToolSettings.from_env(), lambda said: None)
    elif door == "slider":
        from longrun.api.planning import _move_start

        _move_start(path, plan.id, time(9), lambda *said: None)
    else:
        ring = [[-122.43, 37.78], [-122.425, 37.78], [-122.425, 37.785], [-122.43, 37.78]]
        area = tmp_path / "keep-out.json"
        area.write_text(json.dumps({"type": "Polygon", "coordinates": [ring]}), encoding="utf-8")
        avoid = runner.invoke(app, ["edit", "avoid", str(path), "--polygon", str(area)])
        assert avoid.exit_code == 0, avoid.output
        said = runner.invoke(app, ["edit", "reroute", str(path), *where])
        assert said.exit_code == 0, said.output
    again = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    assert door == "edit" or again.etas[0] == datetime(2026, 3, 15, 9)
    assert door != "edit" or again.route.points != plan.route.points, "the line moved"
    assert _drives(again) == ([4.0, 4.0], True)


def test_a_line_the_runner_brought_asks_no_router_on_a_refresh_either(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Which router happens to be running must not change a plan no router drew."""
    monkeypatch.delenv("LONGRUN_GRAPHHOPPER_URL")
    _car_parks(tmp_path / "empty")
    out, where = tmp_path / "own", ["--fixtures", str(tmp_path / "empty")]
    own = ["repair", str(_gpx(tmp_path)), "--score-only", "--date", DAY, "--out", str(out)]
    assert runner.invoke(app, [*own, *where]).exit_code == 0
    Engine.asked.clear()
    said = runner.invoke(app, ["refresh", str(out / "plan.json"), "--date", DAY, *where])
    assert said.exit_code == 0, said.output
    assert Engine.asked == []


def test_a_sentence_carries_its_limits_and_its_overrides(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.agent.intent import Intent
    from longrun.agent.sentence import INTENT_TOOL, Resolved, intent_args
    from longrun.core.data.cache import SqliteCache, args_hash

    text = "A 5 to 6 km loop from the Ferry Building, home by 11, in the shade"
    read = Intent.model_validate(
        {
            "start_name": "Ferry Building",
            "loop": True,
            "date": DAY,
            "min_km": 5,
            "max_km": 6,
            "arrive_by": "11:00",
            "start_time": "half seven",
            "overrides": [{"axis": "sun.hot", "value": -1}],
        }
    )
    store = tmp_path / "said.sqlite"
    today = date(2026, 3, 14)
    with SqliteCache(store) as cache:
        cache.put(
            INTENT_TOOL,
            args_hash(intent_args(text, today)),
            today.isoformat(),
            {"intent": read.model_dump(mode="json"), "model": "m", "prompt_version": "4"},
        )
    monkeypatch.setattr(
        "longrun.agent.sentence.resolve_names",
        lambda names, *a, **k: (
            [Resolved(name=n, point=LatLon(lat=37.7955, lon=-122.3937), place=n) for n in names],
            None,
        ),
    )
    out = tmp_path / "out"
    result = runner.invoke(
        app,
        ["plan", "--say", text, "--today", "2026-03-14", "--cache", str(store), "--rounds", "0"]
        + ["--fixtures", str(tmp_path / "empty"), "--out", str(out)],
    )
    assert result.exit_code == 0, result.output
    assert "not acted on: could not read start 'half seven'" in result.output
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    assert 5_000 <= plan.route.length_m <= 6_000
    assert plan.request.time_constraints.arrive_by == datetime(2026, 3, 15, 11)
    assert plan.start_choice is not None and plan.etas[-1] <= datetime(2026, 3, 15, 11)
    assert plan.profile.sun.value.hot == -1


def test_a_stored_request_stands_until_something_replaces_it() -> None:
    stored = PlanRequest(
        mode="repair",
        date=date(2026, 3, 15),
        start_time=time(8),
        target_distance_km=20,
        avoid_names=["Main Street"],
    )
    line = Route(id="r", points=normalize([(37.0, -122.0, None), (37.01, -122.0, None)]))
    kept = build_request({}, route=line, stored=stored).request
    assert (kept.date, kept.start_time, kept.target_distance_km) == (stored.date, time(8), 20)
    moved = build_request(
        {"start": "09:00", "avoid_names": ["Broadway"]}, route=line, stored=stored
    ).request
    assert moved.start_time == time(9) and moved.avoid_names == ["Main Street", "Broadway"]


def test_a_stored_field_can_be_told_to_hold_no_longer() -> None:
    stored = PlanRequest(
        mode="repair",
        date=date(2026, 3, 15),
        start_time=time(8),
        target_distance_km=20,
        avoid_names=["Main Street"],
        overrides={"traffic_tolerance": 2},
    )
    line = Route(id="r", points=normalize([(37.0, -122.0, None), (37.01, -122.0, None)]))
    asked = build_request(
        {"avoid_names": ["Broadway"]},
        route=line,
        stored=stored,
        forget=["avoid_names", "overrides"],
    ).request
    assert asked.avoid_names == ["Broadway"] and asked.overrides == {}
    assert asked.target_distance_km == 20
    with pytest.raises(BadRequest, match="cannot forget pace"):
        build_request({}, route=line, stored=stored, forget=["pace"])
    with pytest.raises(BadRequest, match="no stored plan"):
        build_request({"date": DAY}, route=line, forget=["overrides"])


# --- what review #10 found ---------------------------------------------------------


STREET = ("--from", "37.7749,-122.4194", "--to", "37.7749,-122.3594")


def _capped(monkeypatch: pytest.MonkeyPatch, calls: int) -> None:
    from longrun.core.models.context import Budget

    monkeypatch.setattr(
        "longrun.planning.Budget", lambda **kw: Budget(**{**kw, "api_calls_max": calls})
    )


def test_a_spent_call_cap_stops_the_improving_and_keeps_the_plan(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The opening line was drawn and scored, and asking for its first detour lost it all."""
    _flag_the_middle(monkeypatch)
    _capped(monkeypatch, 1)
    plan, _ = _plan(tmp_path, *STREET)
    assert plan is not None and plan.route.length_m > 5_000
    assert [f for f in plan.residual_flags if f.scorer == "street"], "the flag is still said"
    sheet = (tmp_path / "out" / "sheet.md").read_text(encoding="utf-8")
    stopped = "stopped improving after 0 stretch(es) tried, 0 rerouted: external API budget"
    assert f"{stopped} exhausted (1 calls)" in sheet


def test_a_router_on_this_machine_does_not_spend_the_outside_calls(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An 80 km loop of Boston used all 200 at a clock of 82 s, 89 of them on the router beside it,
    and tried one stretch (ADR 0154)."""
    from longrun.core.models.context import Budget

    _flag_the_middle(monkeypatch)
    _capped(monkeypatch, 1)
    monkeypatch.setattr(Engine, "here", True, raising=False)
    plan, _ = _plan(tmp_path, *STREET)
    assert plan is not None and plan.attempts, "it was looked at"
    asked, manifest = len(Engine.asked), plan.manifest
    assert manifest.api_calls_used <= 1 < asked <= manifest.router_calls_used
    assert manifest.caps["router_calls"] == 1000
    said = f"external API call(s), {manifest.router_calls_used} of 1000 to this machine's router, "
    assert said in (tmp_path / "out" / "sheet.md").read_text(encoding="utf-8")
    assert not [n for n in manifest.degradation if n.startswith("stopped improving")]

    monkeypatch.setattr(
        "longrun.planning.Budget", lambda **kw: Budget(**{**kw, "router_calls_max": 1})
    )
    plan, _ = _plan(tmp_path, *STREET, "--cache", "none")
    assert plan is not None and plan.route.length_m > 5_000
    sheet = (tmp_path / "out" / "sheet.md").read_text(encoding="utf-8")
    assert "0 rerouted: budget for this machine's router exhausted (1 calls)" in sheet


def _caps(plan: Plan | None) -> tuple[float, float]:
    assert plan is not None
    return plan.manifest.caps["seconds"], plan.manifest.caps["api_calls"]


def test_a_runner_who_will_wait_gets_a_longer_search_by_every_door(
    engine: Any, tmp_path: Path
) -> None:
    """Scope 6.4's three minutes end most searches of 80 km and more before they are through."""
    from longrun.api.app import PlanSubmission, _run_plan
    from longrun.tools.server import build_server

    asked = ("--from", FERRY, "--to", PARK, "--rounds", "0")
    assert _caps(_plan(tmp_path, *asked)[0]) == (180.0, 200)
    assert _caps(_plan(tmp_path, *asked, "--minutes", "6")[0]) == (360.0, 400)
    assert _caps(_plan(tmp_path, *asked, "--minutes", "1")[0]) == (60.0, 200)
    filed = tmp_path / "run.yaml"
    filed.write_text(f"from: '{FERRY}'\nto: '{PARK}'\nrounds: 0\nminutes: 4.5\n", encoding="utf-8")
    assert _caps(_plan(tmp_path, str(filed))[0]) == (270.0, 300)
    assert _caps(_plan(tmp_path, str(filed), "--minutes", "3")[0]) == (180.0, 200)

    out = tmp_path / "repaired"
    line = ["repair", str(_gpx(tmp_path)), "--date", DAY, "--fixtures", str(tmp_path / "empty")]
    done = runner.invoke(app, [*line, "--score-only", "--minutes", "5", "--out", str(out)])
    assert done.exit_code == 0, done.output
    assert _caps(Plan.model_validate_json((out / "plan.json").read_text("utf-8")))[0] == 300.0

    tools = {t.name: t.fn for t in build_server()._tool_manager.list_tools()}
    for name, fields in {
        "plan": {"start": FERRY, "end": PARK, "rounds": 0},
        "repair": {"gpx_path": str(_gpx(tmp_path)), "score_only": True},
    }.items():
        made = tools[name](**fields, date=DAY, out_dir=str(tmp_path / name), minutes=10)
        kept = Path(made["plan_path"]).read_text(encoding="utf-8")
        assert _caps(Plan.model_validate_json(kept)) == (600.0, 667)

    submission = PlanSubmission(start=FERRY, end=PARK, date=date(2026, 3, 15), rounds=0, minutes=6)
    _run_plan(submission, tmp_path / "plans", lambda *message: None)
    (stored,) = (tmp_path / "plans").glob("*/plan.json")
    kept_plan = Plan.model_validate_json(stored.read_text(encoding="utf-8"))
    assert _caps(kept_plan) == (360.0, 400)
    assert kept_plan.manifest.caps["router_calls"] == 2000


@pytest.mark.parametrize("minutes", ["0.5", "0", "-3", "11", "nan", "inf"])
def test_a_search_too_short_or_too_long_is_refused_by_every_door(
    engine: Any, tmp_path: Path, minutes: str
) -> None:
    from pydantic import ValidationError

    from longrun.api.app import PlanSubmission
    from longrun.tools.server import build_server

    why = "a plan may search for 1 to 10 minutes, not "
    _, said = _plan(tmp_path, "--from", FERRY, "--to", PARK, "--minutes", minutes, code=2)
    assert why in " ".join(said.split())
    line = ["repair", str(_gpx(tmp_path)), "--date", DAY, "--minutes", minutes]
    done = runner.invoke(app, line)
    assert done.exit_code == 2 and why in " ".join(done.output.split())
    tools = {t.name: t.fn for t in build_server()._tool_manager.list_tools()}
    fields = {"start": FERRY, "end": PARK, "date": DAY, "out_dir": str(tmp_path / "p")}
    assert why in tools["plan"](**fields, minutes=float(minutes))["reason"]
    with pytest.raises(ValidationError, match=why):
        PlanSubmission(start=FERRY, end=PARK, date=date(2026, 3, 15), minutes=float(minutes))


@pytest.mark.parametrize("minutes", ["'long'", "true", "[6]"])
def test_a_request_files_minutes_are_a_number(engine: Any, tmp_path: Path, minutes: str) -> None:
    filed = tmp_path / "run.yaml"
    filed.write_text(f"from: '{FERRY}'\nto: '{PARK}'\nminutes: {minutes}\n", encoding="utf-8")
    _, said = _plan(tmp_path, str(filed), code=2)
    assert "a plan may search for 1 to 10 minutes" in " ".join(said.split())


@pytest.mark.parametrize(
    ("minutes", "says"),
    [
        (None, '(`--minutes 6` gives it longer, or "Minutes to search" under More on the page)'),
        ("8", '(`--minutes 10` gives it longer, or "Minutes to search" under More on the page)'),
        ("10", None),
    ],
)
def test_a_search_that_was_cut_short_says_how_to_give_it_longer(
    engine: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minutes: str | None,
    says: str | None,
) -> None:
    from longrun.agent import loop

    _flag_the_middle(monkeypatch)
    monkeypatch.setattr(loop._Search, "passes_left", lambda self, budget: 0)
    plan, _ = _plan(tmp_path, *STREET, *(("--minutes", minutes) if minutes else ()))
    assert plan is not None
    [note] = [n for n in plan.manifest.degradation if n.startswith("stopped improving")]
    begins, _, longer = note.partition("the time left would not score another candidate")
    assert begins and longer.strip() == (says or "")
    if says:
        assert says in (tmp_path / "out" / "sheet.md").read_text(encoding="utf-8")


def _with_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    def match_path(self: Engine, track: Route) -> dict[str, Any]:
        coords = [[p.lon, p.lat] for p in track.points]
        last = len(coords) - 1
        there = {"sign": 0, "text": "", "distance": track.length_m, "interval": [0, last]}
        here = {"sign": 4, "text": "", "distance": 0.0, "interval": [last, last]}
        turns = [there | {"street_name": "Market Street"}, here]
        return {"points": {"coordinates": coords}, "instructions": turns}

    monkeypatch.setattr(Engine, "match_path", match_path)


@pytest.mark.parametrize("cap", [2, 3, 4])
def test_the_rounds_leave_a_call_for_the_turns(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cap: int
) -> None:
    """ADR 0114. The turns are asked for last, and the looking spent whatever there was."""
    _flag_the_middle(monkeypatch)
    _with_turns(monkeypatch)
    _capped(monkeypatch, cap)
    plan, said = _plan(tmp_path, *STREET)
    assert plan is not None and plan.manifest.api_calls_used <= cap
    assert plan.cues.checked and plan.cues.cues, plan.cues.reason
    assert "NO TURN LIST" not in said


def test_a_plan_with_no_turns_says_so_first_on_every_surface(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capped(monkeypatch, 1)
    plan, said = _plan(tmp_path, *STREET, "--rounds", "0")
    assert plan is not None
    [warning] = [w for w in plan.warnings if w.startswith("NO TURN LIST")]
    assert "external API budget exhausted (1 calls)" in warning
    assert warning in said
    sheet = (tmp_path / "out" / "sheet.md").read_text(encoding="utf-8")
    assert warning in sheet.partition("## Warnings")[2]


def test_a_day_that_is_over_is_said(engine: Any, tmp_path: Path) -> None:
    plan, said = _plan(tmp_path, *STREET, "--rounds", "0")
    assert plan is not None
    assert any(
        w.startswith("THIS DATE HAS PASSED: the plan is for 2026-03-15") for w in plan.warnings
    )
    assert "warning: THIS DATE HAS PASSED" in said
    ahead = (date.today() + timedelta(days=60)).isoformat()
    plan, said = _plan(tmp_path, *STREET, "--rounds", "0", "--date", ahead)
    assert plan is not None and "HAS PASSED" not in said + str(plan.warnings)


def test_a_start_window_nobody_has_forecast_is_settled_by_the_sun(
    engine: Any, tmp_path: Path
) -> None:
    summer = date(date.today().year + 1, 7, 24).isoformat()
    window = ("--start-window", "05:00-10:00", "--rounds", "0", "--date", summer)
    plan, said = _plan(tmp_path, *STREET, *window)
    assert plan is not None and plan.start_choice is not None
    assert "chosen without a heat forecast, 0 min in the dark, 0 min with the sun over 45" in said
    assert plan.start_choice.start.hour < 8
    [heat] = [w for w in plan.warnings if w.startswith("HEAT WAS NOT CHECKED")]
    assert "Open-Meteo does not reach" in heat and "refresh this plan on or after" in heat


# --- offline, from a runner's own cache (ADR 0116) -----------------------------------


def _offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *args: str, code: int = 0) -> Any:
    def refuse(*_: Any, **__: Any) -> Any:
        raise AssertionError("an offline plan asked the router")

    with monkeypatch.context() as patch:
        for ask in ("paths", "map_match", "match_path"):
            patch.setattr(Engine, ask, refuse)
        return _plan(tmp_path, *args, "--offline", code=code)


def test_the_same_command_offline_makes_the_same_plan(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flag_the_middle(monkeypatch)
    _with_turns(monkeypatch)
    asked = (*STREET, "--cache", str(tmp_path / "mine.sqlite"))
    made, _ = _plan(tmp_path, *asked)
    again, _ = _offline(tmp_path, monkeypatch, *asked)
    assert made is not None and again is not None and made.attempts
    assert again.route.points == made.route.points
    assert again.cues == made.cues and len(again.attempts) == len(made.attempts)
    assert again.manifest.api_calls_used == 0


def _until(monkeypatch: pytest.MonkeyPatch, asked: int) -> None:
    """A clock that runs out once the router was asked that many questions."""
    from longrun.core.models.context import Budget

    left = property(lambda self: math.inf if len(Engine.asked) < asked else 0.0)
    monkeypatch.setattr(Budget, "time_left_s", left)
    out_of_it = property(lambda self: None if len(Engine.asked) < asked else -1.0)
    monkeypatch.setattr(Budget, "remaining_s", out_of_it)


def _told(plan: Plan) -> list[str]:
    """What the plan says of itself, less what is said of when it was made."""
    said = [*plan.manifest.degradation, *plan.warnings]
    return sorted(
        each for each in said if not each.startswith(("MADE OFFLINE:", "THIS DATE HAS PASSED:"))
    )


@pytest.mark.parametrize("asked", [1, 2, 3, 4])
def test_offline_a_plan_that_ran_out_of_time_ends_where_it_did(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: int
) -> None:
    """A 30 km loop in Portland came back as another line, with no turns and exit 0. Offline it had
    all the time there is, and looked where the first plan never had (ADR 0116)."""
    _flag_the_middle(monkeypatch)
    _with_turns(monkeypatch)
    with monkeypatch.context() as patch:
        _until(patch, asked)
        made, said = _plan(tmp_path, *STREET)
    again, repeated = _offline(tmp_path, monkeypatch, *STREET)
    assert made is not None and again is not None
    assert again.route.points == made.route.points and again.cues == made.cues
    assert again.attempts == made.attempts and again.etas == made.etas
    assert _told(again) == _told(made)
    [tried] = [line for line in said.splitlines() if line.startswith("loop:")]
    assert tried in repeated.splitlines()


@pytest.mark.parametrize("calls", [1, 2, 3])
def test_offline_a_plan_that_ran_out_of_calls_ends_where_it_did(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: int
) -> None:
    """An answer that is kept costs nothing, so offline the calls never ran out."""
    _flag_the_middle(monkeypatch)
    _with_turns(monkeypatch)
    _capped(monkeypatch, calls)
    made, _ = _plan(tmp_path, *STREET)
    again, _ = _offline(tmp_path, monkeypatch, *STREET)
    assert made is not None and again is not None
    assert again.route.points == made.route.points and again.cues == made.cues
    assert _told(again) == _told(made)


def test_offline_a_router_that_was_down_is_down_again(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.core.routing.base import RouterUnavailable

    def down(*_: Any) -> Any:
        raise RouterUnavailable("no answer in 30 s")

    monkeypatch.setattr(Engine, "match_path", down)
    made, _ = _plan(tmp_path, *STREET, "--rounds", "0")
    again, _ = _offline(tmp_path, monkeypatch, *STREET, "--rounds", "0")
    assert made is not None and again is not None
    assert "no answer in 30 s" in str(made.cues.reason) and again.cues == made.cues


def _rows(tmp_path: Path, sql: str, *values: Any) -> list[Any]:
    with closing(sqlite3.connect(tmp_path / "cache" / "cache.sqlite")) as held, held:
        return held.execute(sql, values).fetchall()


def test_offline_an_answer_that_is_gone_fails_the_command_and_is_named(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turns are asked for last and their absence is a reason on the sheet: it came out with
    exit 0 and no turn list."""
    _with_turns(monkeypatch)
    _plan(tmp_path, *STREET)
    _rows(tmp_path, "DELETE FROM cache WHERE tool = 'graphhopper.map_match'")
    _, said = _offline(tmp_path, monkeypatch, *STREET, code=5)
    assert "graphhopper.map_match" in said and "Plan it once without --offline" in said
    _rows(tmp_path, "DELETE FROM cache WHERE tool = 'graphhopper.route'")
    _, said = _offline(tmp_path, monkeypatch, *STREET, code=5)
    assert "the answer from graphhopper.route that this plan was made with is not in it" in said


def _nothing_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The engine's runner has named a cache. This one has not (ADR 0145)."""
    monkeypatch.delenv("LONGRUN_CACHE_DIR")
    monkeypatch.setattr("longrun.core.data.cache.USER_CACHE_DIR", tmp_path / "cache")
    return tmp_path / "cache" / "cache.sqlite"


def test_with_no_cache_named_the_second_plan_asks_nobody_and_offline_works(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = _nothing_set(tmp_path, monkeypatch)
    _with_turns(monkeypatch)
    _, said = _offline(tmp_path, monkeypatch, *STREET, code=5)
    assert "no plan between these points was made with this cache in the last 30 days" in said
    assert "Plan it once without --offline" in said and "--cache" not in said
    # A graph with no name may be another by now, and its router is asked again on purpose.
    pins = tmp_path / "pins.json"
    pins.write_text('{"graph": "kcmetro@2026-12-20"}', encoding="utf-8")
    asked = (*STREET, "--snapshot", str(pins))
    first, _ = _plan(tmp_path, *asked)
    assert first is not None and first.manifest.api_calls_used > 0 and kept.exists()
    Engine.asked.clear()
    second, _ = _plan(tmp_path, *asked)
    assert second is not None and Engine.asked == []
    assert second.route.points == first.route.points
    again, _ = _offline(tmp_path, monkeypatch, *asked)
    assert again.route.points == first.route.points and again.manifest.api_calls_used == 0


@pytest.mark.parametrize("by", ["flag", "variable"])
def test_a_runner_can_have_no_cache_and_offline_says_so(
    by: str, engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = _nothing_set(tmp_path, monkeypatch)
    asked = STREET
    if by == "flag":
        asked = (*STREET, "--cache", "none")
    else:
        monkeypatch.setenv("LONGRUN_CACHE_DIR", "none")
    _plan(tmp_path, *asked)
    assert not kept.parent.exists() and not Path("none").exists()
    _, said = _offline(tmp_path, monkeypatch, *asked, code=5)
    assert "Nothing is kept between runs here (the cache is `none`)" in said


def test_a_plan_is_made_without_a_cache_that_cannot_be_used_and_says_so_once(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = _nothing_set(tmp_path, monkeypatch)
    kept.parent.mkdir()
    kept.write_bytes(b"this is no database " * 400)
    plan, said = _plan(tmp_path, *STREET)
    assert plan is not None and said.count("the cache could not be used") == 1
    assert sum("the cache could not be used" in note for note in plan.manifest.degradation) == 1
    _, said = _offline(tmp_path, monkeypatch, *STREET, code=5)
    assert "the cache could not be used" in said and "no plan between" not in said


def test_offline_a_plan_that_used_an_answer_nobody_may_keep_says_that(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without it the plan is another one, and planning it again online would not help."""
    from longrun.core.data.cache import CacheMiss, fetch
    from longrun.core.plan import pipeline

    real = pipeline.run_scorers

    def closures(route: Any, segments: Any, ctx: Any, *args: Any, **kwargs: Any) -> Any:
        with suppress(CacheMiss):  # as an adapter does: a reason on the sheet
            fetch(ctx.cache, "adapter.a_state", {}, DAY, lambda: ["a closure"], kept=False)
        return real(route, segments, ctx, *args, **kwargs)

    monkeypatch.setattr(pipeline, "run_scorers", closures)
    _plan(tmp_path, *STREET)
    assert _rows(tmp_path, "SELECT * FROM cache WHERE tool = 'adapter.a_state'") == []
    _, said = _offline(tmp_path, monkeypatch, *STREET, code=5)
    assert "made with the answer from adapter.a_state" in said
    assert "not kept between runs" in said and "can only be planned online" in said


def _record(tmp_path: Path) -> dict[str, Any]:
    [(value,)] = _rows(tmp_path, "SELECT value FROM cache WHERE tool = 'longrun.plan'")
    kept: dict[str, Any] = json.loads(value)
    return kept


def test_offline_a_plan_that_comes_out_another_is_not_given(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With every answer what it was: the scorers, or a layer in the database, are not."""
    _plan(tmp_path, *STREET)
    kept = _record(tmp_path)
    assert kept["came_out"]["hard flags"] == 0
    kept["came_out"]["hard flags"] = 1
    _rows(tmp_path, "UPDATE cache SET value = ? WHERE tool = 'longrun.plan'", json.dumps(kept))
    _, said = _offline(tmp_path, monkeypatch, *STREET, code=5)
    assert f"no longer makes the plan of {kept['made_at'][:16].replace('T', ' ')} UTC again" in said
    assert "(not the same: hard flags)" in said and "longrun itself has changed" in said


@pytest.mark.parametrize("tool", ["graphhopper.map_match", "graphhopper.route"])
def test_offline_an_answer_that_was_renewed_is_named_though_the_line_is_the_same(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    """A forecast 8 C warmer left the line, the start and the counts as they were, and its heat
    was on the sheet of the plan made with the other (ADR 0116)."""
    _with_turns(monkeypatch)
    _plan(tmp_path, *STREET)
    for args_hash, value in _rows(
        tmp_path, "SELECT args_hash, value FROM cache WHERE tool = ?", tool
    ):
        other = json.dumps({**json.loads(value), "nobody_reads": 1})
        _rows(
            tmp_path,
            "UPDATE cache SET value = ? WHERE tool = ? AND args_hash = ?",
            *(other, tool, args_hash),
        )
    _, said = _offline(tmp_path, monkeypatch, *STREET, code=5)
    assert f"answers that a later plan has renewed since ({tool})" in said


def _layer_files(root: Path) -> dict[str, Path]:
    """One of each kind a plan reads off a disk, and one that no plan does."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    from longrun.core.data.timetable import SLICE_FILE, TimetableSlice, write_slice

    root.mkdir(exist_ok=True)
    point = {"type": "Point", "coordinates": [-122.39, 37.775]}
    about = {"kind": "drinking_water", "name": "A", "stop_key": "muni:1", "feed": "muni"}
    said = {"type": "Feature", "properties": about, "geometry": point}
    for layer in ("amenities", "transit_stops", "nobody_reads"):
        text = json.dumps({"type": "FeatureCollection", "features": [said]})
        (root / f"{layer}.geojson").write_text(text, encoding="utf-8")
    shape = {"height": 100, "width": 100, "count": 1, "dtype": "float32", "nodata": -9999.0}
    at = {"crs": "EPSG:4326", "transform": from_origin(-122.43, 37.80, 0.001, 0.001)}
    with rasterio.open(root / "dem.tif", "w", driver="GTiff", **shape, **at) as dem:
        dem.write(np.full((100, 100), 5.0, dtype="float32"), 1)
    write_slice(TimetableSlice(), root / SLICE_FILE)
    return {
        "amenities": root / "amenities.geojson",
        "transit_stops": root / "transit_stops.geojson",
        "dem": root / "dem.tif",
        "transit_timetable": root / SLICE_FILE,
        "nobody_reads": root / "nobody_reads.geojson",
    }


def test_offline_a_layer_loaded_again_since_is_named_and_nothing_else_is(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every other shop gone from the map gave the same line, start and turns, and six places to
    drink fewer, with exit 0 (ADR 0116)."""
    files = _layer_files(tmp_path / "empty")
    _plan(tmp_path, *STREET, "--rounds", "0")
    _offline(tmp_path, monkeypatch, *STREET, "--rounds", "0")

    def moved(path: Path, by_s: int) -> None:
        held = path.stat()
        os.utime(path, ns=(held.st_atime_ns, held.st_mtime_ns + by_s * 1_000_000_000))

    moved(files.pop("nobody_reads"), 60)
    _offline(tmp_path, monkeypatch, *STREET, "--rounds", "0")
    for layer, path in files.items():
        moved(path, 60)
        _, said = _offline(tmp_path, monkeypatch, *STREET, "--rounds", "0", code=5)
        assert f"are not the ones on this machine now ({layer} was loaded again since)" in said
        assert "Plan it once without --offline" in said
        moved(path, -60)
    _offline(tmp_path, monkeypatch, *STREET, "--rounds", "0")
    parks = tmp_path / "empty" / "parks.geojson"
    parks.write_bytes(files["amenities"].read_bytes())
    _, said = _offline(tmp_path, monkeypatch, *STREET, "--rounds", "0", code=5)
    assert "(parks was not here then)" in said
    parks.unlink()
    files["amenities"].unlink()
    _, said = _offline(tmp_path, monkeypatch, *STREET, "--rounds", "0", code=5)
    assert "(amenities is not here now)" in said
    # Which layer it was says more than which answer that led to is not kept.
    _rows(tmp_path, "DELETE FROM cache WHERE tool = 'graphhopper.route'")
    _, said = _offline(tmp_path, monkeypatch, *STREET, "--rounds", "0", code=5)
    assert "(amenities is not here now)" in said and "graphhopper.route" not in said


def test_offline_a_layer_loaded_while_the_plan_is_made_again_is_named(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It was the same when the first question was asked."""
    from longrun import planning

    layer = _layer_files(tmp_path / "empty")["amenities"]
    _plan(tmp_path, *STREET, "--rounds", "0")
    looked: list[int] = []
    real = planning._check_map

    def checked(*args: Any) -> None:
        real(*args)
        looked.append(1)
        os.utime(layer, ns=(0, 0))

    monkeypatch.setattr(planning, "_check_map", checked)
    _, said = _offline(tmp_path, monkeypatch, *STREET, "--rounds", "0", code=5)
    assert looked == [1] and "(amenities was loaded again since)" in said


@pytest.mark.parametrize(("code", "calls"), [(4, 200), (3, 200), (6, 0)])
def test_offline_what_stopped_the_plan_stops_it_again(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int, calls: int
) -> None:
    """No way across the river was exit 4 online, and offline "plan it once without --offline"."""
    from longrun.core.routing.base import RouterUnavailable

    def down(*_: Any) -> Any:
        raise RouterUnavailable("no answer in 30 s")

    if code == 4:
        Engine.longest_hop_m = 100.0
    if code == 3:
        monkeypatch.setattr(Engine, "paths", down)
    _capped(monkeypatch, calls)

    def error(said: str) -> list[str]:
        return [line for line in said.splitlines() if line.startswith("error")]

    _, said = _plan(tmp_path, *STREET, code=code)
    _capped(monkeypatch, 200)
    _, again = _offline(tmp_path, monkeypatch, *STREET, code=code)
    assert error(said) and error(again) == error(said)
    # Another request is another matter.
    _offline(tmp_path, monkeypatch, *STREET, "--date", "2026-03-16", code=5)


def test_a_failure_is_not_kept_over_a_plan_and_a_plan_is_over_a_failure(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capped(monkeypatch, 0)
    _plan(tmp_path, *STREET, code=6)
    assert "failed" in _record(tmp_path)
    _capped(monkeypatch, 200)
    _plan(tmp_path, *STREET)
    kept = _record(tmp_path)
    assert "came_out" in kept and "failed" not in kept
    _rows(tmp_path, "DELETE FROM cache WHERE tool = 'graphhopper.route'")
    _capped(monkeypatch, 0)
    _plan(tmp_path, *STREET, code=6)
    assert _record(tmp_path) == kept


def test_offline_a_place_nobody_looked_up_is_said_in_a_runners_words(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LONGRUN_NOMINATIM_USER_AGENT", "a test")
    asked = ("--from", "Laurelhurst Park, Portland", "--loop", "--target-km", "8")
    result = runner.invoke(app, ["plan", *asked, "--date", DAY, "--offline"])
    assert result.exit_code != 0
    assert "cassette" not in result.output
    assert "no earlier plan on this machine was given an answer" in result.output


def test_offline_what_a_later_version_would_have_kept_is_said_to_be_missing(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cache filled before the decisions were kept cannot say where the looking stopped."""
    _plan(tmp_path, *STREET)
    _rows(tmp_path, "DELETE FROM cache WHERE tool = 'longrun.plan'")
    old = json.dumps({"map": "one with no name (no region database)"})
    _rows(tmp_path, "UPDATE cache SET value = ? WHERE tool = 'longrun.drawn_on'", old)
    _, said = _offline(tmp_path, monkeypatch, *STREET, code=5)
    assert "an earlier version of longrun, which did not keep how far it had looked" in said


def test_offline_what_is_missing_is_said_and_why(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = ("--cache", str(tmp_path / "mine.sqlite"), "--rounds", "0")
    _, said = _offline(tmp_path, monkeypatch, *STREET, *asked, code=5)
    assert "no plan between these points was made with this cache" in said
    assert "Plan it once without --offline" in said and "cassette" not in said
    _plan(tmp_path, *STREET, *asked)
    for other in (("--neutral", "--target-km", "9"), ("--date", "2026-03-16"), ("--rounds", "5")):
        _, said = _offline(tmp_path, monkeypatch, *STREET, *asked, *other, code=5)
        assert "this request is not the same one" in said
    pins = tmp_path / "pins.json"
    pins.write_text('{"graph": "kcmetro@2026-12-20"}', encoding="utf-8")
    _, said = _offline(tmp_path, monkeypatch, *STREET, *asked, "--snapshot", str(pins), code=5)
    assert "another build of the map" in said and "kcmetro@2026-12-20" in said
    profile = tmp_path / "other.yaml"
    profile.write_text("traffic_tolerance:\n  value: 3\n", encoding="utf-8")
    monkeypatch.setenv("LONGRUN_PROFILE_PATH", str(profile))
    _, said = _offline(tmp_path, monkeypatch, *STREET, *asked, code=5)
    assert "your profile, or the floors, notes and known roads beside it" in said


def test_offline_the_first_warning_is_that_it_was_made_offline(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.core.export.sheet_html import render_html

    made, said = _plan(tmp_path, *STREET, "--rounds", "0")
    assert made is not None and "MADE OFFLINE" not in said + str(made.warnings)
    again, said = _offline(tmp_path, monkeypatch, *STREET, "--rounds", "0")
    assert again is not None and again.warnings[0].startswith(
        "MADE OFFLINE: from what this machine was told"
    )
    warned = [line for line in said.splitlines() if line.startswith("warning: ")]
    assert warned[0] == f"warning: {again.warnings[0]}"
    sheet = (tmp_path / "out" / "sheet.md").read_text(encoding="utf-8")
    listed = sheet.partition("## Warnings")[2].strip().splitlines()
    assert listed[0] == f"- {again.warnings[0]}"
    assert "MADE OFFLINE" in render_html(again)


def test_offline_a_plan_given_longer_is_found_by_its_minutes(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    longer = (*STREET, "--rounds", "0", "--minutes", "6")
    made, _ = _plan(tmp_path, *longer)
    again, _ = _offline(tmp_path, monkeypatch, *longer)
    assert made is not None and again is not None
    assert again.route.points == made.route.points and _caps(again) == (360.0, 400)
    _, said = _offline(tmp_path, monkeypatch, *STREET, "--rounds", "0", code=5)
    assert "how long it may search all have to match" in " ".join(said.split())


def test_offline_a_line_nobody_planned_here_is_scored_as_given(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flag_the_middle(monkeypatch)
    line, out = _gpx(tmp_path), tmp_path / "fixed"
    at = ("--date", DAY, "--fixtures", str(tmp_path / "empty"), "--out", str(out))
    repair = ["repair", str(line), *at, "--utc-offset", "-7"]
    result = runner.invoke(app, [*repair, "--offline"])
    assert result.exit_code == 0, result.output
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    assert plan.route.source != "generated" and plan.attempts == []
    assert any("cored as given, not improved: offline" in each for each in _told(plan))
    assert plan.warnings[0].startswith("MADE OFFLINE")

    made = runner.invoke(app, repair)
    first = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    assert made.exit_code == 0 and [a.outcome for a in first.attempts] == ["rerouted"]
    assert runner.invoke(app, [*repair, "--offline"]).exit_code == 0
    again = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    assert again.route.points == first.route.points


@pytest.mark.parametrize("lost", ["another request", "no record", "no note either", "profile"])
def test_offline_a_line_that_was_improved_here_is_not_given_back_as_it_came(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    """The runner has the better one on their watch, and was told of this one that nobody had
    improved it (ADR 0116)."""
    _flag_the_middle(monkeypatch)
    line, out = _gpx(tmp_path), tmp_path / "fixed"
    at = ("--date", DAY, "--fixtures", str(tmp_path / "empty"), "--out", str(out))
    repair = ["repair", str(line), *at, "--utc-offset", "-7"]
    assert runner.invoke(app, repair).exit_code == 0
    first = (out / "plan.json").read_text(encoding="utf-8")
    if lost == "another request":
        repair += ["--set", "sun.hot=1"]
    if lost.startswith("no "):
        _rows(tmp_path, "DELETE FROM cache WHERE tool = 'longrun.plan'")
    if lost == "no note either":
        _rows(tmp_path, "DELETE FROM cache WHERE tool = 'longrun.drawn_on'")
    if lost == "profile":
        other = tmp_path / "other.yaml"
        other.write_text("traffic_tolerance:\n  value: 3\n", encoding="utf-8")
        monkeypatch.setenv("LONGRUN_PROFILE_PATH", str(other))
    result = runner.invoke(app, [*repair, "--offline"])
    assert result.exit_code == 5, result.output
    assert "this cache cannot make this plan" in result.output
    assert (out / "plan.json").read_text(encoding="utf-8") == first


def test_a_cap_reached_before_the_first_line_is_named_as_the_reason(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capped(monkeypatch, 0)
    for ends in (STREET, ("--from", FERRY, "--loop", "--target-km", "5")):
        _, said = _plan(tmp_path, *ends, code=6)
        assert "external API budget exhausted (0 calls)" in said
        assert "no pedestrian route" not in said


def test_a_cap_reached_at_the_alternatives_keeps_the_plan(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capped(monkeypatch, 1)
    plan, _ = _plan(tmp_path, *STREET, "--alternatives", "2", "--rounds", "0")
    assert plan is not None
    assert any("No alternatives were drawn" in line for line in plan.warnings)


def test_an_alternative_with_less_known_of_it_says_so_in_its_warnings(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Written after that plan was made, it was one more note, and no warning (ADR 0117)."""
    one = engine.paths

    def paths(self: Any, body: dict[str, Any], waypoints: list[LatLon]) -> list[dict[str, Any]]:
        found = one(self, body, waypoints)
        if body.get("algorithm") != "alternative_route":
            return found
        middle = LatLon(lat=waypoints[0].lat + 0.002, lon=waypoints[0].lon)
        return [*found, *one(self, body, [waypoints[0], middle, waypoints[-1]])]

    monkeypatch.setattr(engine, "paths", paths)
    monkeypatch.setattr("longrun.planning.unanswered", lambda main, other: ["closures"])
    plan, _ = _plan(tmp_path, *STREET, "--alternatives", "1", "--rounds", "0")
    assert plan is not None
    stored = tmp_path / "out" / "alt-0" / "plan.json"
    other = Plan.model_validate_json(stored.read_text(encoding="utf-8"))
    assert any(text.startswith("Not to be compared with the main") for text in other.warnings)


@pytest.mark.parametrize(
    ("asked", "why"),
    [
        (("--from", FERRY, "--loop", "--target-km", "5"), "a loop has one"),
        ((*STREET, "--via", "37.7749,-122.3994"), "would miss the via points"),
    ],
)
def test_alternatives_of_a_run_with_more_than_two_ends_do_not_cost_the_plan(
    engine: Any, tmp_path: Path, asked: tuple[str, ...], why: str
) -> None:
    """Asked for a loop's, the router gave a path of no length and the whole plan was lost."""
    plan, said = _plan(tmp_path, *asked, "--alternatives", "2", "--rounds", "0")
    assert plan is not None and why in said
    assert any(why in line for line in plan.warnings)


def test_one_thing_where_a_list_is_wanted_is_a_list_of_one() -> None:
    """`avoid_names: Ward Parkway` was eight lookups, for 'W' and 'a' and 'r'."""
    asked = _ask(avoid_names="Ward Parkway", via="37.7900,-122.4000", locked="0-1000").request
    assert asked.avoid_names == ["Ward Parkway"]
    assert asked.via == [LatLon(lat=37.79, lon=-122.4)]
    assert [(lock.start_m, lock.end_m) for lock in asked.locked] == [(0, 1000)]
    area = {"type": "Polygon", "coordinates": []}
    assert _ask(avoid_polygons=area).request.avoid_polygons == [area]
    with pytest.raises(BadRequest, match="avoid_names"):
        _ask(avoid_names=[None])


@pytest.mark.parametrize("inside", [False, True])
def test_a_via_the_line_never_reaches_is_a_failed_check_naming_the_miss(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inside: bool
) -> None:
    """The router takes a point to the nearest path it can use, 342 m off, and said nothing."""
    real = Engine.paths

    def past_it(self: Engine, body: dict[str, Any], waypoints: list[LatLon]) -> Any:
        return real(self, body, [waypoints[0], waypoints[-1]])

    monkeypatch.setattr(Engine, "paths", past_it)
    lat, lon = 37.7780, -122.3900
    args: list[str] = []
    if inside:
        ring = [[lon + x, lat + y] for x, y in ((-0.001, -0.001), (0.001, -0.001), (0, 0.001))]
        area = tmp_path / "keep-out.json"
        polygon = {"type": "Polygon", "coordinates": [[*ring, ring[0]]]}
        area.write_text(json.dumps(polygon), encoding="utf-8")
        args = ["--avoid-polygon", str(area)]
    plan, _ = _plan(tmp_path, *STREET, "--via", f"{lat},{lon}", *args, "--rounds", "0")

    assert plan is not None and plan.verify is not None
    (check,) = [c for c in plan.verify.results if c.name == "passes_through"]
    assert check.status == "failed"
    sheet = (tmp_path / "out" / "sheet.md").read_text(encoding="utf-8")
    miss = 278 if inside else 345
    assert f"the line misses via point 1 (37.77800, -122.39000) by {miss} m" in sheet
    assert ("inside an area to avoid" in sheet) is inside


def test_a_via_the_line_passes_is_a_check_that_passed(engine: Any, tmp_path: Path) -> None:
    plan, _ = _plan(tmp_path, *STREET, "--via", "37.7780,-122.3900", "--rounds", "0")
    assert plan is not None and plan.verify is not None
    assert [c.status for c in plan.verify.results if c.name == "passes_through"] == ["passed"]


@pytest.mark.parametrize(
    "said",
    [
        {"start": "07:00", "arrive_by": "06:00"},
        {"start": "07:00", "arrive_by": "07:00"},
        {"start_window": "07:00-09:00", "arrive_by": "06:00"},
    ],
)
def test_an_arrival_read_as_tomorrow_is_said_to_be(said: dict[str, str]) -> None:
    asked = _ask(**said)
    assert asked.request.time_constraints.arrive_by.date() == date(2026, 3, 16)
    assert any("taken as 2026-03-16" in note for note in asked.notes)
    assert _ask(start="07:00", arrive_by="09:00").notes == []


def test_the_sheet_says_an_arrival_was_read_as_tomorrow(engine: Any, tmp_path: Path) -> None:
    _plan(tmp_path, *STREET, "--start", "07:00", "--arrive-by", "06:00", "--rounds", "0")
    assert "taken as 2026-03-16" in (tmp_path / "out" / "sheet.md").read_text(encoding="utf-8")


def _file(tmp_path: Path, text: str) -> str:
    path = tmp_path / "request.yaml"
    ends = 'from: "37.7749,-122.4194"\nto: "37.7749,-122.3594"\n'
    path.write_text(ends + text, encoding="utf-8")
    return str(path)


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("overrides: [darkness_tolerance]\n", "overrides"),
        ("overrides: darkness_tolerance\n", "overrides"),
        ("pace: 5\n", "pace"),
        ("avoid_name:\n", "avoid_name"),
        ("rounds: some\n", "rounds"),
        ("rounds: -1\n", "rounds"),
        ("avoid_polygons: 3\n", "avoid_polygons"),
        ("via: [\n", "not YAML"),
    ],
)
def test_a_request_file_nobody_can_read_is_refused_by_the_key(
    engine: Any, tmp_path: Path, text: str, names: str
) -> None:
    _, said = _plan(tmp_path, _file(tmp_path, text), code=2)
    assert "error:" in said and names in said


def test_a_request_file_says_how_many_rounds(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flag_the_middle(monkeypatch)
    asked = _file(tmp_path, "rounds: 0\n")
    held, _ = _plan(tmp_path, asked)
    assert held is not None and held.attempts == []
    moved, _ = _plan(tmp_path, asked, "--rounds", "1")
    assert moved is not None and [a.outcome for a in moved.attempts] == ["rerouted"]


def test_the_mcp_tools_take_an_offset_and_the_stock_vector(engine: Any, tmp_path: Path) -> None:
    from longrun.tools.server import build_server

    tools = {t.name: t.fn for t in build_server()._tool_manager.list_tools()}
    made = tools["plan"](
        start=FERRY, end=PARK, date=DAY, out_dir=str(tmp_path / "p"), rounds=0, utc_offset_hours=-7
    )
    plan = Plan.model_validate_json(Path(made["plan_path"]).read_text(encoding="utf-8"))
    assert plan.request.utc_offset_hours == -7
    again = tools["repair"](
        gpx_path=made["plan_path"],
        out_dir=str(tmp_path / "r"),
        score_only=True,
        neutral=True,
        utc_offset_hours=-8,
    )
    assert (
        Plan.model_validate_json(
            Path(again["plan_path"]).read_text(encoding="utf-8")
        ).request.utc_offset_hours
        == -8
    )


@pytest.mark.parametrize(
    ("day", "start", "says"),
    [
        ("2027-03-14", "01:30", "go forward during this run"),
        ("2027-11-07", "00:45", "go back during this run"),
        ("2027-03-14", "07:00", None),
        ("2027-03-13", "01:30", None),
    ],
)
def test_a_run_the_clocks_change_on_says_so(
    engine: Any, tmp_path: Path, day: str, start: str, says: str | None
) -> None:
    out = tmp_path / "out"
    result = runner.invoke(
        app,
        ["plan", "--from", "37.7749,-122.4194", "--to", "37.7749,-122.2694", "--rounds", "0"]
        + ["--date", day, "--start", start, "--out", str(out)]
        + ["--fixtures", str(tmp_path / "empty")],
    )
    assert result.exit_code == 0, result.output
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    said = [line for line in plan.warnings if line.startswith("The clocks go")]
    assert (len(said) == 1 and says in said[0]) if says else said == []


def test_the_eleventh_tile_is_refused_and_the_plan_is_not(tmp_path: Path) -> None:
    """Scope 7.9's ten calls a plan, spent through the budget the looker is handed."""
    from longrun.agent.loop import CallSites
    from longrun.core.data.cache import SqliteCache
    from longrun.core.models.context import Budget
    from longrun.core.preferences.store import load_defaults
    from longrun.planning import Where, run_plan

    looked: list[int] = []

    def looker(route: Any, segments: Any, results: Any, ctx: Any) -> list[Any]:
        for _ in range(25):
            ctx.budget.spend_imagery_tile()
            looked.append(1)
        return []

    raw = [(37.7749, -122.4194 + i * 0.0005, None) for i in range(121)]
    line = Route(id="mine", points=normalize(raw))
    with SqliteCache(tmp_path / "c.sqlite") as cache:
        plan = run_plan(
            build_request({"date": DAY}, route=line),
            Where(root=tmp_path / "empty"),
            cache=cache,
            budget=Budget(),
            profile=load_defaults(),
            route=line,
            rounds=0,
            sites=CallSites(spot_check=looker),
        ).outcome.plan
    assert plan is not None and len(looked) == 10
    assert plan.manifest.imagery_tiles_used == 10
    assert "step 8 stopped: imagery budget exhausted (10 tiles)" in plan.manifest.degradation


def test_a_place_in_no_region_is_told_how_to_have_one(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scope 13 stands regions up on demand; the refusal named another city's bounds instead."""

    def refused(self: Engine, body: dict[str, Any], waypoints: list[LatLon]) -> list[Any]:
        raise NoRouteError(waypoints[0], waypoints[-1], detail="Point 0 is out of bounds")

    monkeypatch.setattr(Engine, "paths", refused)

    _, said = _plan(tmp_path, "--from", "39.7392,-104.9903", "--to", "39.75,-105.0", code=4)
    _, near = _plan(tmp_path, "--from", FERRY, "--to", PARK, code=4)

    assert "longrun build-region" in said
    assert "build-region" not in near


def test_a_place_just_outside_a_region_is_told_that_and_not_another_citys_bounds(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The point is a kilometre past Boston's polygon, and the refusal gave the Bay Area's."""
    monkeypatch.delenv("LONGRUN_GRAPHHOPPER_URL")
    _, said = _plan(tmp_path, "--from", "42.36,-71.06", "--to", "42.63,-71.06", code=4)

    assert "42.6300,-71.0600 is outside boston" in said
    assert "build-region" not in said
    assert Engine.asked == [], "no router here has that ground, so none was asked"


def test_away_from_the_repository_a_built_city_is_not_said_to_need_building(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(self: Engine, body: dict[str, Any], waypoints: list[LatLon]) -> list[Any]:
        raise NoRouteError(waypoints[0], waypoints[-1], detail="Point 0 is out of bounds")

    monkeypatch.setattr(Engine, "paths", refused)
    monkeypatch.delenv("LONGRUN_GRAPHHOPPER_URL")
    monkeypatch.chdir(tmp_path)
    _, said = _plan(tmp_path, "--from", "42.36,-71.06", "--to", "42.35,-71.07", code=4)

    assert "regions are read from" in said.lower() and "build-region" not in said


def test_an_alternative_keeps_a_dead_end_the_runner_asked_for() -> None:
    """By a point to pass, or by locking the stretch. What the loop locked is its own."""
    points = [RoutePoint(lat=39.0 + i * 0.001, lon=-94.6, cum_dist_m=i * 111.2) for i in range(20)]
    start, via, end = (LatLon(lat=lat, lon=-94.6) for lat in (39.0, 39.0155, 39.019))
    pad = Scratchpad(
        plan_id="p",
        request=PlanRequest(start=start, end=end, via=[via], date=date(2026, 9, 5)),
        route=Route(id="r", points=points),
        locked=[
            LockedRange(start_m=400, end_m=600),
            LockedRange(start_m=1_000, end_m=1_200, source="loop"),
        ],
    )
    assert _places_wanted(pad) == [via, *(LatLon(lat=p.lat, lon=p.lon) for p in points[4:6])]


def _tools() -> dict[str, Any]:
    from longrun.tools.server import build_server

    return {t.name: t.fn for t in build_server()._tool_manager.list_tools()}


def test_the_mcp_plan_tool_keeps_off_busy_roads_when_asked(engine: Any, tmp_path: Path) -> None:
    """The form and the command could, and no tool (scope 3.9)."""
    ends = {"start": FERRY, "end": PARK, "date": DAY, "rounds": 0}
    made = _tools()["plan"](**ends, out_dir=str(tmp_path / "p"), avoid_high_stress=True)
    plan = Plan.model_validate_json(Path(made["plan_path"]).read_text(encoding="utf-8"))
    assert plan.manifest.drawn_with is not None
    assert plan.manifest.drawn_with.source == "avoid-high-stress"
    assert "alternatives" not in made


def test_two_vectors_are_refused_in_the_same_words_by_every_door(
    engine: Any, tmp_path: Path
) -> None:
    from pydantic import ValidationError

    from longrun.api.app import PlanSubmission

    why = "neutral and avoid-high-stress ask for two vectors; give one"
    ends = {"start": FERRY, "end": PARK, "date": DAY}
    both = {"neutral": True, "avoid_high_stress": True}
    refused = _tools()["plan"](**ends, **both, out_dir=str(tmp_path / "p"))
    assert refused["checked"] is False and refused["reason"] == why
    _, said = _plan(tmp_path, *STREET, "--neutral", "--avoid-high-stress", code=2)
    assert why in " ".join(said.split())
    with pytest.raises(ValidationError, match=why):
        PlanSubmission(**ends, **both)
    assert engine.asked == []


def test_the_mcp_plan_tool_scores_the_routers_other_lines(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What `--alternatives` writes, with enough of each to choose which to open."""
    one = engine.paths

    def paths(self: Any, body: dict[str, Any], waypoints: list[LatLon]) -> list[dict[str, Any]]:
        found = one(self, body, waypoints)
        if body.get("algorithm") != "alternative_route":
            return found
        middle = LatLon(lat=waypoints[0].lat + 0.002, lon=waypoints[0].lon)
        return [*found, *one(self, body, [waypoints[0], middle, waypoints[-1]])]

    monkeypatch.setattr(engine, "paths", paths)
    ends = {"start": FERRY, "end": PARK, "date": DAY, "rounds": 0}
    made = _tools()["plan"](**ends, out_dir=str(tmp_path / "p"), alternatives=1)
    (other,) = made["alternatives"]
    assert Path(other["plan_path"]) == tmp_path / "p" / "alt-0" / "plan.json"
    stored = Plan.model_validate_json(Path(other["plan_path"]).read_text(encoding="utf-8"))
    assert other["length_m"] == pytest.approx(stored.route.length_m, abs=0.1)
    assert other["length_m"] > made["length_m"]
    assert other["hard_flags"] + other["soft_flags"] == len(stored.residual_flags)


def test_the_mcp_repair_tool_takes_the_tolerance_the_command_does(
    engine: Any, tmp_path: Path
) -> None:
    given = {"gpx_path": str(_gpx(tmp_path)), "date": DAY, "score_only": True}
    made = _tools()["repair"](**given, out_dir=str(tmp_path / "r"), target_km="5", tolerance_pct=3)
    plan = Plan.model_validate_json(Path(made["plan_path"]).read_text(encoding="utf-8"))
    assert plan.request.distance_tolerance_pct == 3


def test_every_stop_a_run_was_asked_for_by_name_is_on_its_sheet(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`stop:Palo Alto` was a hospital 5 km from the station, and no sheet or plan named it."""
    from shapely.geometry import box

    from longrun.core.export.sheet_html import render_html
    from longrun.planning import Places
    from longrun.regions.stops import NamedStop

    class Bay:
        def shape(self) -> Any:
            return box(-122.6, 37.6, -122.2, 37.9)

    rail = frozenset({"subway"})
    stops = [
        NamedStop("Embarcadero", LatLon(lat=37.7955, lon=-122.3937), modes=rail),
        NamedStop("Civic Center", LatLon(lat=37.7825, lon=-122.4200), modes=rail),
        NamedStop("Civic Drive & 1st St", LatLon(lat=37.7950, lon=-122.3950)),
        NamedStop("Powell", LatLon(lat=37.7890, lon=-122.4070), modes=rail),
    ]
    monkeypatch.setattr("longrun.regions.routers.region_specs", lambda *a: {"sf": Bay()})
    monkeypatch.setattr(Places, "_stops_near", lambda self, area: stops)
    names = {"--from": "stop:Embarcadero", "--via": "stop:Powell", "--to": "stop:Civic"}
    plan, _ = _plan(tmp_path, *(x for pair in names.items() for x in pair), "--rounds", "0")
    assert plan is not None
    told = {n: said for e in plan.coverage.entries for n, said in e.looked_up.items()}
    assert set(told) == {"Embarcadero", "Powell", "Civic"}
    assert told["Civic"].startswith("the stop 'Civic' is Civic Center (37.78250,-122.42000)")
    for sheet in ((tmp_path / "out" / "sheet.md").read_text(encoding="utf-8"), render_html(plan)):
        for full in ("Embarcadero (37.79550", "Powell (37.78900", "Civic Center (37.78250"):
            assert full in sheet, full

    made = _tools()["plan"](
        start="stop:Embarcadero", end="stop:Civic", date=DAY, out_dir=str(tmp_path / "p"), rounds=0
    )
    kept = Plan.model_validate_json(Path(made["plan_path"]).read_text(encoding="utf-8"))
    assert {n for e in kept.coverage.entries for n in e.looked_up} == {"Embarcadero", "Civic"}
