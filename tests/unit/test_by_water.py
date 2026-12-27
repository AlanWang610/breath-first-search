"""A run too long without water is tried past some that is near (scope 8.1 step 6; ADR 0137).

Through `longrun repair` with real scorers, over a street due north with nothing on it. The router
is a stub that draws straight lines, so where the line goes is where it was asked to go.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import Point, box, mapping
from typer.testing import CliRunner

from longrun.agent import loop
from longrun.agent.loop import plan_route
from longrun.cli.main import app
from longrun.core.data.cache import CacheMiss, SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.export.sheet_md import render_markdown
from longrun.core.geo.gpx import densify, haversine_m, normalize, off_line_m
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, Tier
from longrun.core.models.plan import Plan
from longrun.core.models.request import PlanRequest
from longrun.core.plan.by_water import NOT_TAKEN_SAID, Stops, drawn_through
from longrun.core.preferences.store import load_defaults

LAT0, LON0 = 38.0, -94.5
#: Metres to degrees here, north and east.
NORTH, EAST = 1 / 111_195.0, 1 / 87_622.0
#: Long enough to be over 150 minutes at the pace of somebody who has said nothing about theirs.
LONG_M = 26_000
START = datetime(2026, 3, 15, 7, 30)


def _street(length_m: float = LONG_M) -> Route:
    ends = [(LAT0, LON0, None), (LAT0 + length_m * NORTH, LON0, None)]
    return Route(id="street", points=densify(normalize(ends), 50), source="imported")


class _Straight:
    """Straight lines between the points it is given, and no way round anything."""

    name = "stub"
    asked: list[dict[str, Any]] = []

    def __init__(self, url: str = "") -> None:
        self.url = url

    def route(self, waypoints: list[LatLon], **kwargs: Any) -> Route:
        self.asked.append({"points": waypoints, **kwargs})
        ends = [(point.lat, point.lon, None) for point in waypoints]
        return Route(id="stub", points=densify(normalize(ends), 50), source="generated")

    def alternatives(self, *args: Any, **kwargs: Any) -> list[Route]:
        return []


@pytest.fixture(autouse=True)
def straight(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_Straight, "asked", [])
    monkeypatch.setattr("longrun.planning._answers", lambda url: True)
    monkeypatch.setattr("longrun.core.routing.graphhopper.GraphHopperRouter", _Straight)
    monkeypatch.setattr("longrun.core.routing.cached.CachedRouter", lambda inner, *_, **__: inner)


def _places(
    root: Path, *places: tuple[str, float, float, str | None], **tags: list[str | None]
) -> None:
    """`(kind, metres along the street, metres off it, opening hours)`, and more tags by name."""
    rows = [*places]
    if not any(kind == "toilets" for kind, *_ in places):
        # On the street itself, so that what is looked for is water and nothing else.
        rows += [("toilets", m, 0.0, None) for m in range(3_000, LONG_M, 3_000)]
    gpd.GeoDataFrame(
        {"kind": [r[0] for r in rows], "opening_hours": [r[3] for r in rows]}
        | {key: [*said, *[None] * (len(rows) - len(said))] for key, said in tags.items()},
        geometry=[Point(LON0 + r[2] * EAST, LAT0 + r[1] * NORTH) for r in rows],
        crs="EPSG:4326",
    ).to_file(root / "amenities.gpkg", driver="GPKG")


def _gpx(path: Path, route: Route) -> Path:
    points = "".join(f'<trkpt lat="{p.lat}" lon="{p.lon}"/>' for p in route.points)
    path.write_text(
        '<gpx version="1.1" creator="t" xmlns="http://www.topografix.com/GPX/1/1">'
        f"<trk><trkseg>{points}</trkseg></trk></gpx>",
        encoding="utf-8",
    )
    return path


def _repair(tmp_path: Path, *extra: str, line: Route | None = None) -> tuple[Plan, str]:
    gpx, out = _gpx(tmp_path / "line.gpx", line or _street()), tmp_path / "out"
    at = ["--date", "2026-03-15", "--start", "07:30", "--router", "http://router.invalid"]
    asked = ["repair", str(gpx), *at, "--fixtures", str(tmp_path), "--out", str(out), *extra]
    result = CliRunner().invoke(app, asked)
    assert result.exit_code == 0, result.output
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    return plan, (out / "sheet.md").read_text(encoding="utf-8")


def _gaps(plan: Plan, kind: str = "dry") -> list[Flag]:
    return [f for r in plan.results for f in r.flags if f.reason_code.startswith(f"{kind}_gap")]


def _off(plan: Plan, along_m: float, off_m: float) -> float:
    return off_line_m(plan.route.points, LAT0 + along_m * NORTH, LON0 + off_m * EAST)


def test_a_long_dry_stretch_goes_by_water_near_its_middle(tmp_path: Path) -> None:
    """40 km in Phoenix kept 160 minutes without water, with taps 262 to 384 m off its line."""
    _places(tmp_path, ("drinking_water", 12_000, 400, None), ("drinking_water", 4_000, 300, None))
    before, _ = _repair(tmp_path, "--score-only")
    [gap] = _gaps(before)
    assert gap.kind is FlagKind.HARD
    assert "the nearest water off the line is 301 m from it, at km 4.0 (hours not on the map)" in (
        gap.detail or ""
    )

    plan, sheet = _repair(tmp_path)

    assert _off(plan, 12_000, 400) < 5 < 250 < _off(plan, 4_000, 300), "the one that splits it"
    assert not _gaps(plan), "both halves are inside the runner's own 90 minutes"
    # A corner cut to it, and not 400 m out and the same 400 m back.
    assert LONG_M < plan.route.length_m < LONG_M + 250
    [tried] = plan.attempts
    assert (tried.outcome, tried.reason_code) == ("rerouted", "dry_gap_above_hard_floor")
    assert tried.past == "water 400 m off the line at km 12.0"
    assert "original" in [o.label for o in tried.options]
    assert "by water 400 m off the line at km 12.0: rerouted" in sheet
    assert plan.request.locked == [] and "A long way without open water" not in sheet


def test_a_gap_over_twice_the_limit_goes_by_two_at_once(tmp_path: Path) -> None:
    """80 km in Kansas City had 309 minutes without water. Neither half would be under 150, so no
    one tap was worth a try, and the longest gaps were the ones nothing was tried on."""
    long_m = 56_000
    toilets = [("toilets", m, 0.0, None) for m in range(3_000, long_m, 3_000)]
    taps = [("drinking_water", m, 300.0, None) for m in (6_000, 19_000, 37_000, 50_000)]
    _places(tmp_path, *taps, *toilets)
    kept = ("--lock", "25000-26000")
    plan, sheet = _repair(tmp_path, *kept, line=_street(long_m))

    first = plan.attempts[0]
    assert first.outcome == "rerouted" and first.reason_code == "dry_gap_above_hard_floor"
    both = "water 300 m off the line at km 19.0 and water 299 m off the line at km 37.0"
    assert first.past == both and f"by {both}: rerouted" in sheet
    assert _off(plan, 19_000, 300) < 5 and _off(plan, 37_000, 300) < 5
    assert not [f for f in _gaps(plan) if f.kind is FlagKind.HARD]
    # What the runner locked between the two is where it was, on a line longer before it.
    [lock] = [k for k in plan.request.locked if k.source != "loop"]
    at = [p for p in plan.route.points if lock.start_m - 1 <= p.cum_dist_m <= lock.end_m + 1]
    assert abs(haversine_m(at[0].lat, at[0].lon, LAT0 + 25_000 * NORTH, LON0)) < 60
    assert lock.end_m - lock.start_m == pytest.approx(1_000, abs=1) and lock.start_m > 25_020


def test_the_one_that_splits_it_best_is_named_where_none_is_enough(tmp_path: Path) -> None:
    """In those 309 minutes the only tap left two hard gaps of 160: worse by the rule, and what a
    runner without water for five hours wants to know. The nearest was at the start of them."""
    long_m = 56_000
    toilets = [("toilets", m, 0.0, None) for m in range(3_000, long_m, 3_000)]
    taps = [("drinking_water", 1_000, 210.0, None), ("drinking_water", 28_000, 490.0, None)]
    _places(tmp_path, *taps, *toilets)
    plan, sheet = _repair(tmp_path, line=_street(long_m))

    assert _Straight.asked == [] and [a.outcome for a in plan.attempts] == ["no_stop"]
    [came_of] = [w for w in plan.warnings if w.startswith(NOT_TAKEN_SAID)]
    named = "the best split is water 489 m off the line at km 28.0, which leaves "
    assert named in came_of and named in sheet.split("## What was tried")[1]


def test_a_toilet_is_gone_by_the_same_way(tmp_path: Path) -> None:
    taps = [("drinking_water", m, 0, None) for m in range(2_000, LONG_M, 2_000)]
    _places(tmp_path, *taps, ("toilets", 13_000, 300, None))
    plan, sheet = _repair(tmp_path, "--set", "toilet_gap_max_min=100")
    assert _off(plan, 13_000, 300) < 5 and not _gaps(plan, "toilet")
    assert "`toilet_gap_above_tolerance` (resupply_schedule), by toilet 300 m off" in sheet


def test_water_that_is_shut_when_the_run_gets_there_is_not_gone_by(tmp_path: Path) -> None:
    _places(
        tmp_path,
        ("drinking_water", 13_000, 300, "Mo-Su 18:00-20:00"),
        ("drinking_water", 10_000, 500, "Mo-Su 06:00-20:00"),
    )
    plan, _ = _repair(tmp_path)
    assert _off(plan, 10_000, 500) < 5 and _off(plan, 13_000, 300) > 250


@pytest.mark.parametrize(
    "tags",
    [
        {"access": "private"},
        {"access": "no"},
        {"access": "customers"},
        {"seasonal": "spring;summer;autumn"},
        {"seasonal": "yes"},
        {"operational_status": "broken"},
        {"wetap:status": "broken"},
    ],
)
def test_nobody_is_sent_to_water_they_may_not_use(tmp_path: Path, tags: dict[str, str]) -> None:
    """In Boston a run was taken 208 m off its line to a tap marked private, and told to carry
    less for it. The run here is in January."""
    near = ("drinking_water", 13_000, 300, None)
    further = ("drinking_water", 10_000, 500, None)
    _places(tmp_path, near, further, **{key: [said] for key, said in tags.items()})
    plan, _ = _repair(tmp_path, "--date", "2026-01-15")
    assert _off(plan, 10_000, 500) < 5 and _off(plan, 13_000, 300) > 250


def test_a_tap_that_is_shut_then_is_no_mark_on_the_course(tmp_path: Path) -> None:
    """A watch announced water at three fountains drained for the winter."""
    _places(
        tmp_path,
        ("drinking_water", 5_000, 0, None),
        ("drinking_water", 9_000, 0, None),
        seasonal=["yes"],
    )

    def water(date: str) -> list[int]:
        plan, _ = _repair(tmp_path, "--score-only", "--date", date)
        return [round(w.cum_dist_m / 1000) for w in plan.waypoints if w.kind == "water"]

    assert water("2026-01-15") == [9] and water("2026-07-15") == [5, 9]


def test_a_broken_tap_is_not_brought_back_by_another_source(tmp_path: Path) -> None:
    """The one at Pier 14 in San Francisco, "detached from base", was open water for the copy of
    it a metre away. One across a yard is another tap."""
    _places(tmp_path, ("drinking_water", 13_000, 0, None), ("drinking_water", 9_000, 0, None))
    (tmp_path / "amenities.gpkg").rename(tmp_path / "places.gpkg")
    broken: list[str | None] = ["broken", "broken"]
    _places(
        tmp_path,
        ("drinking_water", 13_001, 1, None),
        ("drinking_water", 9_030, 5, None),
        **{"wetap:status": broken},
    )
    plan, _ = _repair(tmp_path, "--score-only")
    assert [round(w.cum_dist_m / 1000) for w in plan.waypoints if w.kind == "water"] == [9]


def test_a_tap_for_customers_is_said_to_be_the_only_one(tmp_path: Path) -> None:
    _places(tmp_path, ("drinking_water", 13_000, 300, None), access=["customers"])
    plan, _ = _repair(tmp_path)
    [gap] = _gaps(plan)
    assert (gap.detail or "").endswith("mapped within 2 km of it is for customers")


def test_with_none_near_the_sheet_says_so_and_the_router_is_not_asked(tmp_path: Path) -> None:
    _places(tmp_path, ("drinking_water", 13_000, 1_600, None))
    plan, sheet = _repair(tmp_path)

    assert _Straight.asked == []
    [tried] = plan.attempts
    assert tried.outcome == "no_stop" and tried.options == []
    assert "0 stretch(es) tried, 0 rerouted" in sheet
    assert "no stop within 1 km of the line" in sheet.split("## What was tried")[1]
    [warning] = [w for w in plan.warnings if w.startswith("A long way without open water")]
    assert "the nearest water off the line is 1601 m from it, at km 13.0" in warning
    [came_of] = [w for w in plan.warnings if w.startswith(NOT_TAKEN_SAID)]
    assert "no stop within 1 km" in came_of
    [gap] = _gaps(plan)
    assert f"- `{gap.segment_id}`" in sheet and "(try 1, below)" in sheet


def test_none_mapped_at_all_is_said(tmp_path: Path) -> None:
    _places(tmp_path)
    plan, _ = _repair(tmp_path)
    assert "no open water is mapped within 2 km of it" in (_gaps(plan)[0].detail or "")


def test_water_at_the_very_end_of_a_gap_is_not_worth_a_try(tmp_path: Path) -> None:
    """It would leave a gap as hard as the one there is, so no pass is spent on finding that out."""
    _places(tmp_path, ("drinking_water", 300, 400, None))
    plan, _ = _repair(tmp_path)
    assert _Straight.asked == [] and [a.outcome for a in plan.attempts] == ["no_stop"]


def test_a_toilet_that_leaves_the_gap_nearly_whole_is_not_worth_a_try(tmp_path: Path) -> None:
    """One 1.5 km into 39 in the Ozarks made the gap 3 minutes milder on paper, and took a pass."""
    taps = [("drinking_water", m, 0.0, None) for m in range(2_000, LONG_M, 2_000)]
    _places(tmp_path, *taps, ("toilets", 2_000, 250, None))
    plan, _ = _repair(tmp_path, "--set", "toilet_gap_max_min=80")
    assert _Straight.asked == [] and [a.outcome for a in plan.attempts] == ["no_stop"]


def test_a_locked_stretch_is_not_left_for_water(tmp_path: Path) -> None:
    _places(tmp_path, ("drinking_water", 13_000, 300, None))
    plan, _ = _repair(tmp_path, "--lock", "9000-17000")
    assert _off(plan, 13_000, 300) > 250 and _gaps(plan)
    assert [a.outcome for a in plan.attempts] == ["no_stop"]


def test_beside_a_lock_it_is_left_where_the_lock_ends(tmp_path: Path) -> None:
    _places(tmp_path, ("drinking_water", 13_000, 300, None))
    plan, _ = _repair(tmp_path, "--lock", "12800-14000")
    assert _off(plan, 13_000, 300) < 5 and not _gaps(plan)
    locked = [p for p in plan.route.points if p.lon == pytest.approx(LON0, abs=1e-7)]
    for along_m in range(12_900, 14_000, 100):
        lat = LAT0 + along_m * NORTH
        assert min(haversine_m(p.lat, p.lon, lat, LON0) for p in locked) < 60


def test_water_inside_an_area_to_stay_out_of_is_not_gone_by(tmp_path: Path) -> None:
    _places(tmp_path, ("drinking_water", 13_000, 300, None), ("drinking_water", 11_000, 500, None))
    west, south = LON0 + 200 * EAST, LAT0 + 12_800 * NORTH
    ground = mapping(box(west, south, west + 300 * EAST, south + 400 * NORTH))
    request = PlanRequest(
        mode="repair",
        date=START.date(),
        start_time=START.time(),
        avoid_polygons=[{"type": "Feature", "properties": {}, "geometry": ground}],
    )
    made = {"start_at": START, "route": _street(), "router": _Straight(), "keep_line": True}
    plan = plan_route(request, _ctx(tmp_path), **made).plan  # type: ignore[arg-type]
    assert plan is not None
    assert _off(plan, 13_000, 300) > 250 and _off(plan, 11_000, 500) < 5
    assert all(asked["avoid_polygons"] for asked in _Straight.asked)


def test_a_soft_gap_is_worth_no_more_than_the_runners_detour(tmp_path: Path) -> None:
    """Two kilometres for one tap on a run of 17 is past the 10 percent they allow."""
    line = _street(17_000)
    _places(tmp_path, ("drinking_water", 8_500, 990, None))
    taken, _ = _repair(tmp_path, line=line)
    assert not _gaps(taken)
    plan, _ = _repair(tmp_path, "--set", "detour_tolerance_pct=0", line=line)
    assert plan.route.length_m == pytest.approx(17_000, abs=5) and _gaps(plan)
    [tried] = plan.attempts
    assert tried.past == "water 991 m off the line at km 8.5" and tried.outcome != "rerouted"


# --- under the surface -------------------------------------------------------


def _ctx(tmp_path: Path, **more: Any) -> ScorerContext:
    return ScorerContext(
        layers=FileLayerStore(tmp_path),
        rasters=FileRasterStore(tmp_path),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(START),
        coverage=CoverageManifest(),
        profile=load_defaults(),
        budget=Budget(),
        **more,
    )


class _Unrecorded(_Straight):
    def route(self, waypoints: list[LatLon], **kwargs: Any) -> Route:
        raise CacheMiss("graphhopper.route", "0" * 12, "static")


def test_a_recording_with_no_answer_keeps_its_line_and_a_runners_own_cache_says_so(
    tmp_path: Path,
) -> None:
    """A golden recorded before there was such a question; and ADR 0116's rule for `--offline`."""
    _places(tmp_path, ("drinking_water", 13_000, 300, None))
    request = PlanRequest(mode="repair", date=START.date(), start_time=START.time())
    kept: dict[str, Any] = {"start_at": START, "route": _street(), "router": _Unrecorded()}
    plan = plan_route(request, _ctx(tmp_path), keep_line=True, **kept).plan
    assert plan is not None and [a.outcome for a in plan.attempts] == ["no_alternative"]
    assert "the router had no other" in " ".join(plan.warnings)

    with pytest.raises(CacheMiss):
        plan_route(request, _ctx(tmp_path, made_on=START.date()), keep_line=True, **kept)


def _crossing(segment_id: str) -> Flag:
    return Flag(
        scorer="crossings",
        segment_id=segment_id,
        kind=FlagKind.HARD,
        tier=Tier.SAFETY,
        severity=1.0,
        reason_code="unsignalized_primary_crossing",
    )


def test_a_hard_dry_gap_has_a_try_though_safety_uses_up_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Six tries that led nowhere end the looking, and a long line has more dangerous places."""
    _places(tmp_path, ("drinking_water", 13_000, 300, None))
    real = loop.score_once

    def dangerous(route: Route, *args: Any, **kwargs: Any) -> Any:
        scored = real(route, *args, **kwargs)
        flags = [_crossing(s.id) for s in scored.segments[::6]]
        for name, each in (("crossings", flags[::2]), ("segment_hostility", flags[1::2])):
            result = ScorerResult(
                name=name, flags=[f.model_copy(update={"scorer": name}) for f in each]
            )
            scored.results[:] = [r for r in scored.results if r.name != name] + [result]
        return scored

    class Useless(_Straight):
        """Finds a way round everything that is no better."""

        def alternatives(self, gpx: Route, *args: Any, **kwargs: Any) -> list[Route]:
            points = [
                (p.lat, p.lon + 0.0005 * (0 < i < len(gpx.points) - 1), None)
                for i, p in enumerate(gpx.points)
            ]
            return [Route(id="over", points=normalize(points))]

    monkeypatch.setattr(loop, "score_once", dangerous)
    request = PlanRequest(mode="repair", date=START.date(), start_time=START.time())
    outcome = plan_route(
        request,
        _ctx(tmp_path),
        start_at=START,
        route=_street(),
        router=Useless(),
        keep_line=True,
    )
    assert outcome.plan is not None
    assert [a.past for a in outcome.plan.attempts if a.past] == [
        "water 300 m off the line at km 13.0"
    ]
    sheet = render_markdown(outcome.plan)
    crossed = [line for line in sheet.splitlines() if "unsignalized_primary_crossing" in line]
    at = 1 + next(i for i, a in enumerate(outcome.plan.attempts) if a.past)
    assert crossed and not any(f"try {at}," in line for line in crossed), "it was for the water"


def test_a_stop_is_drawn_to_with_the_runners_costs_and_not_past_a_fence(tmp_path: Path) -> None:
    class Fenced(_Straight):
        def route(self, waypoints: list[LatLon], **kwargs: Any) -> Route:
            return super().route([waypoints[0], waypoints[-1]], **kwargs)

    _places(tmp_path, ("drinking_water", 13_000, 300, None))
    ctx = _ctx(tmp_path)
    request = PlanRequest(mode="repair", date=START.date(), start_time=START.time())
    outcome = plan_route(
        request, ctx, start_at=START, route=_street(), router=Fenced(), keep_line=True
    )
    pad = outcome.scratchpad
    assert [a.outcome for a in pad.attempts] == ["no_alternative"], "the tap was never reached"
    [flag] = _gaps(outcome.plan) if outcome.plan else []
    stops = Stops(ctx)
    [stop] = stops.next_for(flag, pad)
    stops.ask([stop])
    assert stops.next_for(flag, pad) == (), "and is not asked for again"
    assert pad.route is not None
    model = {"priority": [{"if": "true", "multiply_by": 0.5}]}
    [way] = drawn_through(_Straight(), pad.route, stop, [{"id": "a"}], model, ctx)  # type: ignore[arg-type]
    assert _Straight.asked[-1]["custom_model"] == model
    assert _Straight.asked[-1]["avoid_polygons"] == [{"id": "a"}]
    assert off_line_m(way.points, stop.position.lat, stop.position.lon) < 1
