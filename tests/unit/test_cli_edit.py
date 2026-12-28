"""`longrun edit` (M11.8) - scope 10.3's five gestures, driven the way a test can drive them.

Scope 3.9 says a capability exists as a tool and a command before it gets a UI control, and
this is the command half of §10.3. It is also the only way a headless run can exercise any
of it: nothing here can drag on a MapLibre canvas, so a milestone whose only door was a
browser would ship unverified.

`reroute` is driven against a stub where the GraphHopper client would be: that a real one draws
round an area is the contract tier's, and what is under test here is what the command asks for.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.geo.gpx import densify, gpx_string, gpx_write, normalize
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, Tier
from longrun.core.models.plan import Manifest, Plan, SnapshotPins
from longrun.core.models.request import LockedRange, PlanRequest
from longrun.core.plan.pipeline import build_plan, score_once
from longrun.core.preferences.store import load_defaults

runner = CliRunner()

MADE_AT = datetime(2026, 3, 15, 7, 30)
BASE_LAT = 37.7749
BASE_LON = -122.4194
STEP_DEG = 0.00114
POINTS = 21


@pytest.fixture
def plan_file(tmp_path: Path) -> Path:
    """A scored plan on disk, the way `longrun repair --out` leaves one."""
    route = Route(
        id="editable",
        points=normalize(
            [(BASE_LAT, BASE_LON + index * STEP_DEG, 100.0 + index) for index in range(POINTS)]
        ),
    )
    request = PlanRequest(mode="repair", date=MADE_AT.date(), start_time=MADE_AT.time())
    manifest = Manifest(snapshot=SnapshotPins(osm_extract_date="2026-03-01"))
    ctx = ScorerContext(
        layers=FileLayerStore(tmp_path),
        rasters=FileRasterStore(tmp_path),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(MADE_AT),
        coverage=CoverageManifest(),
        profile=load_defaults(),
        budget=Budget(),
    )
    scored = score_once(
        route,
        request,
        ctx,
        start_at=MADE_AT,
        manifest=manifest,
        elevations=[100.0 + index for index in range(POINTS)],
    )
    plan = build_plan(
        scored, request, profile=load_defaults(), coverage=scored.coverage, manifest=manifest
    )
    path = tmp_path / "plan.json"
    path.write_text(plan.model_dump_json(indent=2), encoding="utf-8")
    return path


def _plan(path: Path) -> Plan:
    return Plan.model_validate_json(path.read_text(encoding="utf-8"))


def _run(*args: str) -> object:
    result = runner.invoke(app, ["edit", *args])
    assert result.exit_code == 0, result.output
    return result


# --- lock and unlock ---------------------------------------------------------


def test_locking_a_range_writes_it_where_the_loop_will_read_it(plan_file: Path) -> None:
    """`_fresh` seeds the scratchpad from `PlanRequest.locked`, so that is where a lock has
    to land for the next round to honour it."""
    _run("lock", str(plan_file), "--from-m", "400", "--to-m", "900", "--reason", "my bit")

    locked = _plan(plan_file).request.locked
    assert [(r.start_m, r.end_m, r.source) for r in locked] == [(400.0, 900.0, "user")]
    assert locked[0].reason == "my bit"


def test_unlocking_the_middle_of_a_lock_leaves_its_ends_locked(plan_file: Path) -> None:
    _run("lock", str(plan_file), "--from-m", "0", "--to-m", "2000")
    _run("unlock", str(plan_file), "--from-m", "800", "--to-m", "1200")

    locked = _plan(plan_file).request.locked
    assert [(r.start_m, r.end_m) for r in locked] == [(0.0, 800.0), (1200.0, 2000.0)]


def test_unlock_mine_leaves_the_loops_own_reroute_locks_standing(plan_file: Path) -> None:
    """The gesture `LockedRange.source` exists for."""
    plan = _plan(plan_file)
    seeded = plan.model_copy(
        update={
            "request": plan.request.model_copy(
                update={
                    "locked": [
                        LockedRange(start_m=0.0, end_m=500.0, reason="mine"),
                        LockedRange(
                            start_m=500.0, end_m=900.0, reason="round 2: rerouted", source="loop"
                        ),
                    ]
                }
            )
        }
    )
    plan_file.write_text(seeded.model_dump_json(indent=2), encoding="utf-8")

    result = _run("unlock", str(plan_file), "--from-m", "0", "--to-m", "2000", "--mine")

    locked = _plan(plan_file).request.locked
    assert [(r.start_m, r.end_m, r.source) for r in locked] == [(500.0, 900.0, "loop")]
    assert "released" in result.output  # type: ignore[attr-defined]


def test_unlock_says_which_part_of_a_lock_it_released(plan_file: Path) -> None:
    _run("lock", str(plan_file), "--from-m", "500", "--to-m", "900", "--reason", "mine")

    result = _run("unlock", str(plan_file), "--from-m", "600", "--to-m", "700")

    assert [(r.start_m, r.end_m) for r in _plan(plan_file).request.locked] == [
        (500.0, 600.0),
        (700.0, 900.0),
    ]
    assert "released 600-700 m of 500-900 (user: mine)" in result.output  # type: ignore[attr-defined]


def test_unlocking_where_nothing_is_locked_says_so_rather_than_failing(plan_file: Path) -> None:
    result = _run("unlock", str(plan_file), "--from-m", "0", "--to-m", "100")
    assert "nothing locked" in result.output  # type: ignore[attr-defined]


def test_a_zero_length_unlock_exits_rather_than_writing_the_plan_back(plan_file: Path) -> None:
    result = runner.invoke(app, ["edit", "unlock", str(plan_file), "--from-m", "5", "--to-m", "5"])
    assert result.exit_code == 2
    assert "positive length" in result.output


# --- via ----------------------------------------------------------------------


def test_a_via_point_reaches_the_request_and_the_line_is_left_alone(plan_file: Path) -> None:
    """Drawing a line through it is a routing call, not a side effect of pinning it."""
    before = _plan(plan_file).route
    result = _run("via", str(plan_file), "--at", f"{BASE_LAT},{BASE_LON + 5 * STEP_DEG}")

    after = _plan(plan_file)
    assert [(p.lat, p.lon) for p in after.request.via] == [(BASE_LAT, BASE_LON + 5 * STEP_DEG)]
    assert after.route.points == before.points
    assert "still runs where it did" in result.output  # type: ignore[attr-defined]


def _with_ends(plan_file: Path) -> None:
    plan = _plan(plan_file)
    first, last = plan.route.points[0], plan.route.points[-1]
    ends = {
        "start": LatLon(lat=first.lat, lon=first.lon),
        "end": LatLon(lat=last.lat, lon=last.lon),
    }
    asked = plan.request.model_copy(update=ends)
    stored = plan.model_copy(update={"request": asked})
    plan_file.write_text(stored.model_dump_json(), encoding="utf-8")


def test_what_to_do_after_a_point_or_an_area_is_something_that_works_on_that_plan(
    plan_file: Path, tmp_path: Path
) -> None:
    """A repaired plan was told to `edit reroute`, which answered that it has no start and end."""
    at = f"{BASE_LAT},{BASE_LON + 5 * STEP_DEG}"
    area = str(_polygon(tmp_path / "a.json", 0.002))

    point = _run("via", str(plan_file), "--at", at).output  # type: ignore[attr-defined]
    shut = _run("avoid", str(plan_file), "--polygon", area).output  # type: ignore[attr-defined]
    assert "reroute" not in point + shut and "re-route" not in point + shut
    assert f"longrun repair {plan_file} --out DIR" in point
    assert f"longrun edit alternatives {plan_file} " in shut

    refused = runner.invoke(app, ["edit", "reroute", str(plan_file)])
    assert refused.exit_code == 2
    assert "your own line, with no start and end" in refused.output
    assert f"longrun edit choose {plan_file} " in refused.output

    _with_ends(plan_file)
    for args in (("via", "--at", at), ("avoid", "--polygon", area)):
        said = _run(args[0], str(plan_file), *args[1:]).output  # type: ignore[attr-defined]
        assert f"longrun edit reroute {plan_file}" in said


def test_a_point_the_line_misses_is_told_what_will_put_it_on(
    plan_file: Path, tmp_path: Path
) -> None:
    """Check 11 sent a supplied line to `edit reroute`, which refuses every one (ADR 0134). A
    repair takes it there (`test_via_in_repair.py`), and so does a line put in by hand."""
    lat = BASE_LAT + 0.002

    def passes() -> Any:
        verify = _plan(plan_file).verify
        assert verify is not None
        [check] = [c for c in verify.results if c.name == "passes_through"]
        return check

    _run("via", str(plan_file), "--at", f"{lat},{BASE_LON + 5 * STEP_DEG}")
    assert passes().status == "failed"
    assert "`longrun repair` of this plan" in passes().detail
    assert "edit reroute" not in passes().detail

    points = _plan(plan_file).route.points
    a, b = points[3], points[7]
    way = [(a.lat, a.lon, None), (lat, BASE_LON + 5 * STEP_DEG, None), (b.lat, b.lon, None)]
    gpx_write(Route(id="by", points=normalize(way)), tmp_path / "by.gpx")
    ends = ("--from-m", str(a.cum_dist_m), "--to-m", str(b.cum_dist_m))
    _run("choose", str(plan_file), *ends, "--alternative", str(tmp_path / "by.gpx"))
    assert passes().status == "passed"


def test_a_drawn_line_that_misses_a_point_is_told_to_draw_it_again(plan_file: Path) -> None:
    _with_ends(plan_file)
    _run("via", str(plan_file), "--at", f"{BASE_LAT + 0.002},{BASE_LON + 5 * STEP_DEG}")
    verify = _plan(plan_file).verify
    assert verify is not None
    [check] = [c for c in verify.results if c.name == "passes_through"]
    assert "longrun edit reroute" in (check.detail or "")


def test_vias_are_kept_in_route_order_however_they_arrive(plan_file: Path) -> None:
    _run("via", str(plan_file), "--at", f"{BASE_LAT},{BASE_LON + 15 * STEP_DEG}")
    _run("via", str(plan_file), "--at", f"{BASE_LAT},{BASE_LON + 5 * STEP_DEG}")

    lons = [point.lon for point in _plan(plan_file).request.via]
    assert lons == sorted(lons), "the router draws through `via` in order"


# --- avoid --------------------------------------------------------------------


def _polygon(path: Path, half_deg: float) -> Path:
    lat, lon = BASE_LAT + 0.004, BASE_LON + 0.004
    ring = [
        [lon - half_deg, lat - half_deg],
        [lon + half_deg, lat - half_deg],
        [lon + half_deg, lat + half_deg],
        [lon - half_deg, lat + half_deg],
        [lon - half_deg, lat - half_deg],
    ]
    path.write_text(json.dumps({"type": "Polygon", "coordinates": [ring]}), encoding="utf-8")
    return path


def test_an_avoid_polygon_is_stored_rounded_and_the_stale_line_is_admitted(
    plan_file: Path, tmp_path: Path
) -> None:
    """M5.13's lesson: an avoid area travels inside `custom_model`, which `CachedRouter`
    hashes into its key, so an unrounded coordinate from a browser poisons it."""
    result = _run("avoid", str(plan_file), "--polygon", str(_polygon(tmp_path / "a.json", 0.002)))

    areas = _plan(plan_file).request.avoid_polygons
    assert len(areas) == 1
    ring = areas[0]["geometry"]["coordinates"][0]
    assert all(value == round(value, 6) for point in ring for value in point)
    assert "drawn without it" in result.output  # type: ignore[attr-defined]


def test_an_over_cap_avoid_polygon_is_refused_by_name_with_its_size(
    plan_file: Path, tmp_path: Path
) -> None:
    """Closing four square kilometres takes the parallel streets a detour was going to use.
    A runner told "not honoured, that is 24 km2" can draw a smaller one; one told nothing
    gets a route through the area they asked to stay out of."""
    result = runner.invoke(
        app,
        ["edit", "avoid", str(plan_file), "--polygon", str(_polygon(tmp_path / "b.json", 0.03))],
    )
    assert result.exit_code == 2
    assert "km2" in result.output
    assert not _plan(plan_file).request.avoid_polygons


# --- choose -------------------------------------------------------------------


def _alternative(path: Path) -> Path:
    detour = Route(
        id="alt",
        points=normalize(
            [(BASE_LAT + 0.0018, BASE_LON + (8 + index) * STEP_DEG, None) for index in range(6)]
        ),
    )
    return gpx_write(detour, path)


def test_choosing_an_alternative_splices_locks_and_rescores_in_one_command(
    plan_file: Path, tmp_path: Path
) -> None:
    """The three are one command on purpose. A plan carrying an edited line and measurements
    of the old one is exactly the state M11 exists to prevent, and separate steps would make
    it reachable by stopping halfway."""
    before = _plan(plan_file)
    result = _run(
        "choose",
        str(plan_file),
        "--from-m",
        "800",
        "--to-m",
        "1300",
        "--alternative",
        str(_alternative(tmp_path / "alt.gpx")),
        "--fixtures",
        str(tmp_path),
    )

    after = _plan(plan_file)
    assert after.route.source == "edited"
    assert after.route.length_m != before.route.length_m
    assert after.id == before.id, "the same plan with a different line"
    # The alternative runs 200 m north of the line, and nothing leads to it.
    said = result.output  # type: ignore[attr-defined]
    [jumps] = [text for text in after.warnings if text.startswith("The line jumps ")]
    assert said.count(jumps) == 1, "with the other warnings, and once"
    begins = after.request.locked[0].end_m
    assert f"at km 0.80 and 200 m at km {begins / 1000:.2f}" in jumps
    assert f"Replace 800 to {begins:.0f} m" in jumps, "in the metres of the line it now is"
    (lock,) = after.request.locked
    assert (lock.start_m, lock.source) == (800.0, "user")
    grew = after.route.length_m - before.route.length_m
    assert lock.end_m == pytest.approx(1300.0 + grew), "the lock covers the line that was chosen"
    assert "line:" in result.output, "where the line moved is reported"  # type: ignore[attr-defined]


def test_a_choice_written_beside_a_plan_leaves_that_plan_its_sheet(
    plan_file: Path, tmp_path: Path
) -> None:
    """The sheet beside a plan.json is that plan's. In a folder of its own the new one has both."""
    stored = plan_file.with_name("plan.json")
    stored.write_bytes(plan_file.read_bytes())
    sheet = stored.with_name("sheet.md")
    sheet.write_text("the plan's own", encoding="utf-8")
    (apart := tmp_path / "apart").mkdir()
    ends = ["--from-m", "800", "--to-m", "1300", "--fixtures", str(tmp_path)]
    ends += ["--alternative", str(_alternative(tmp_path / "alt.gpx"))]

    _run("choose", str(stored), *ends, "--out", str(stored.with_name("plan_b.json")))
    assert sheet.read_text(encoding="utf-8") == "the plan's own"
    _run("choose", str(stored), *ends, "--out", str(apart))
    assert _plan(apart / "plan.json").route.source == "edited"
    assert (apart / "sheet.md").is_file()


@pytest.mark.parametrize("command", ["choose", "refresh"])
def test_a_command_that_scores_a_line_again_says_it_is_on_closed_ground(
    plan_file: Path, tmp_path: Path, command: str
) -> None:
    """`refresh` is what is run on the day, and on 4 km of motorway it said only when the run
    would finish."""
    before = _plan(plan_file)
    shut = Flag(
        scorer="legality",
        segment_id=before.segments[1].id,
        kind=FlagKind.HARD,
        tier=Tier.SAFETY,
        severity=1.0,
        reason_code="motorway",
        detail="motorway",
        ground_m=((300.0, 700.0),),
    )
    results = [r for r in before.results if r.name != "legality"]
    closed = before.model_copy(
        update={"results": [*results, ScorerResult(name="legality", flags=[shut])]}
    )
    plan_file.write_text(closed.model_dump_json(), encoding="utf-8")

    extra = ["--only", "lighting", "--fixtures", str(tmp_path), "--offline"]
    if command == "choose":
        alt = str(_alternative(tmp_path / "alt.gpx"))
        args = ["edit", "choose", str(plan_file), "--from-m", "800", "--to-m", "1300"]
        extra = ["--alternative", alt, *extra]
    else:
        args = ["refresh", str(plan_file)]
    ran = runner.invoke(app, [*args, *extra])
    assert ran.exit_code == 0, ran.output
    assert "warning: DO NOT RUN THIS LINE AS IT IS." in ran.output
    first, second, *_ = _plan(plan_file).warnings
    assert first.startswith("MADE OFFLINE") and second.startswith("DO NOT RUN")


def test_chat_says_that_the_plan_it_wrote_is_on_closed_ground(
    plan_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.agent import chat as reader

    def apply(proposal: Any, path: Path, settings: Any, say: Any) -> None:
        plan = _plan(path)
        shut = Flag(
            scorer="legality",
            segment_id=plan.segments[1].id,
            kind=FlagKind.HARD,
            tier=Tier.SAFETY,
            severity=1.0,
            reason_code="motorway",
        )
        results = [ScorerResult(name="legality", flags=[shut])]
        path.write_text(plan.model_copy(update={"results": results}).model_dump_json())

    monkeypatch.setattr(reader, "apply", apply)
    ran = runner.invoke(app, ["chat", str(plan_file), "refresh", "--yes"])
    assert ran.exit_code == 0, ran.output
    assert "DO NOT RUN THIS LINE AS IT IS." in ran.output


def test_an_alternative_with_a_point_off_the_globe_is_refused(
    plan_file: Path, tmp_path: Path
) -> None:
    alternative, before = _alternative(tmp_path / "alt.gpx"), _plan(plan_file)
    text = alternative.read_text(encoding="utf-8")
    first = text.index('lat="', text.index("<trkpt")) + 5
    alternative.write_text(
        f"{text[:first]}inf{text[text.index(chr(34), first) :]}", encoding="utf-8"
    )
    args = ["edit", "choose", str(plan_file), "--from-m", "800", "--to-m", "1300"]
    ran = CliRunner().invoke(app, [*args, "--alternative", str(alternative), "--offline"])
    assert ran.exit_code == 2 and isinstance(ran.exception, SystemExit), ran.output
    assert "not on the globe" in ran.output
    assert _plan(plan_file) == before


def test_a_partial_choose_carries_what_it_did_not_run_and_says_what_that_cost(
    plan_file: Path, tmp_path: Path
) -> None:
    """Scope 10.3's "each action re-runs only the affected scorers", end to end."""
    result = _run(
        "choose",
        str(plan_file),
        "--from-m",
        "800",
        "--to-m",
        "1300",
        "--alternative",
        str(_alternative(tmp_path / "alt.gpx")),
        "--only",
        "lighting",
        "--fixtures",
        str(tmp_path),
    )

    after = _plan(plan_file)
    carried = [r for r in after.results if r.carried]
    assert carried, "a partial pass carries the scorers it did not run"
    assert any(r.regrounded is not None for r in carried), (
        "and a carry across a moved segmentation records what it lost"
    )
    assert "re-scored 1" in result.output  # type: ignore[attr-defined]


def test_choosing_with_no_line_left_to_join_to_is_refused(plan_file: Path, tmp_path: Path) -> None:
    """Splicing from zero is not a splice: there is no head, and the result would be a
    different route wearing this one's id."""
    result = runner.invoke(
        app,
        [
            "edit",
            "choose",
            str(plan_file),
            "--from-m",
            "0",
            "--to-m",
            "1300",
            "--alternative",
            str(_alternative(tmp_path / "alt.gpx")),
        ],
    )
    assert result.exit_code == 2
    assert "consume one of its ends" in result.output and "re-route" not in result.output


def test_an_edit_does_not_move_the_date_unless_asked(plan_file: Path, tmp_path: Path) -> None:
    """An edit asks "what is this line now", not "what will it be in March". Moving the date
    under cover of a geometry change would change every time-dependent answer silently."""
    _run(
        "choose",
        str(plan_file),
        "--from-m",
        "800",
        "--to-m",
        "1300",
        "--alternative",
        str(_alternative(tmp_path / "alt.gpx")),
        "--fixtures",
        str(tmp_path),
    )
    assert _plan(plan_file).request.date == MADE_AT.date()


# --- reroute -----------------------------------------------------------------


class _Straight:
    """Draws a straight line between what it is asked for, and remembers the asking."""

    name = "stub"
    asked: list[dict[str, Any]] = []

    def __init__(self, url: str) -> None:
        self.url = url

    def route(self, waypoints: list[LatLon], **kwargs: Any) -> Route:
        self.asked.append(kwargs)
        ends = [(point.lat, point.lon, None) for point in waypoints]
        return Route(id="stub", points=densify(normalize(ends), 50), source="generated")


@pytest.fixture
def named_plan(plan_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A plan made to stay off Main Street, on a map where its line runs along it."""
    import geopandas as gpd
    from shapely.geometry import LineString

    corners = [(BASE_LON + index * STEP_DEG, BASE_LAT) for index in range(POINTS)]
    blocks = [LineString(pair) for pair in zip(corners, corners[1:], strict=False)]
    count = len(blocks)
    gpd.GeoDataFrame(
        {"name": ["Main Street"] * count, "ref": [None] * count, "highway": ["primary"] * count},
        geometry=blocks,
        crs="EPSG:4326",
    ).to_file(tmp_path / "ways.gpkg", driver="GPKG")
    plan = _plan(plan_file)
    ends = {"start": plan.route.points[0], "end": plan.route.points[-1]}
    request = plan.request.model_copy(
        update={k: LatLon(lat=p.lat, lon=p.lon) for k, p in ends.items()}
        | {"avoid_names": ["Main Street"]}
    )
    plan_file.write_text(
        plan.model_copy(update={"request": request}).model_dump_json(indent=2), encoding="utf-8"
    )
    monkeypatch.setattr(_Straight, "asked", [])
    monkeypatch.setattr("longrun.core.routing.graphhopper.GraphHopperRouter", _Straight)
    monkeypatch.setattr("longrun.core.routing.cached.CachedRouter", lambda inner, *_, **__: inner)
    return plan_file


def test_a_reroute_stays_off_the_streets_the_plan_was_to_stay_off(
    named_plan: Path, tmp_path: Path
) -> None:
    """It drew as if none had been named, and the sheet still said the plan stayed off it."""
    at = ("--router", "http://router.invalid", "--fixtures", str(tmp_path))
    result = _run("reroute", str(named_plan), *at)

    closed = _Straight.asked[0]["avoid_polygons"]
    assert closed and {area["properties"]["asked"] for area in closed} == {"Main Street"}
    said = "avoid 'Main Street': closed to running along it"
    assert said in result.output  # type: ignore[attr-defined]
    after = _plan(named_plan)
    assert any(said in note for note in after.manifest.degradation)
    assert any("run along Main Street, which you asked" in w for w in after.warnings)


def test_a_reroute_of_a_plan_that_names_no_street_asks_once_and_closes_nothing(
    named_plan: Path, tmp_path: Path
) -> None:
    plan = _plan(named_plan)
    request = plan.request.model_copy(update={"avoid_names": []})
    named_plan.write_text(
        plan.model_copy(update={"request": request}).model_dump_json(indent=2), encoding="utf-8"
    )

    at = ("--router", "http://router.invalid", "--fixtures", str(tmp_path))
    _run("reroute", str(named_plan), *at)

    assert [asked["avoid_polygons"] for asked in _Straight.asked] == [None]


def test_a_reroute_offline_with_no_line_kept_is_an_error_in_words(
    named_plan: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A traceback, and `CacheMiss` with a hash in it."""
    monkeypatch.undo()
    monkeypatch.setenv("LONGRUN_CACHE_DIR", str(tmp_path / "cache"))
    at = ("--router", "http://router.invalid", "--fixtures", str(tmp_path / "none"), "--offline")
    result = runner.invoke(app, ["edit", "reroute", str(named_plan), *at])
    said = result.output
    assert result.exit_code == 5, said
    assert "error: offline, and this cache has no line drawn for this plan" in said
    assert "Traceback" not in said and "graphhopper.route(" not in said


def test_a_jump_is_said_through_every_edit_until_it_is_mended(
    plan_file: Path, tmp_path: Path
) -> None:
    """An edit at the other end of the line took the warning off, and the line still jumped."""
    fixtures = ("--fixtures", str(tmp_path))
    stored = str(plan_file)
    line = _plan(plan_file).route

    def choose(start_m: float, end_m: float, points: list[RoutePoint]) -> None:
        gpx = tmp_path / "chosen.gpx"
        gpx.write_text(gpx_string(line.model_copy(update={"points": points})), encoding="utf-8")
        span = ("--from-m", str(start_m), "--to-m", str(end_m))
        _run("choose", stored, *span, "--alternative", str(gpx), *fixtures)

    def jumps() -> list[str]:
        return [text for text in _plan(plan_file).warnings if text.startswith("The line jumps ")]

    alternative = str(_alternative(tmp_path / "alt.gpx"))
    span = ("--from-m", "800", "--to-m", "1300")
    _run("choose", stored, *span, "--alternative", alternative, *fixtures)
    [first] = jumps()
    on = [p for p in line.points if 200 <= p.cum_dist_m <= 500]
    choose(on[0].cum_dist_m, on[-1].cum_dist_m, on)
    assert jumps() == [first]
    _run("lock", stored, "--from-m", "100", "--to-m", "150")
    _run("unlock", stored, "--from-m", "0", "--to-m", "5000", "--mine")
    assert jumps() == [first]
    refreshed = runner.invoke(app, ["refresh", stored, *fixtures])
    assert refreshed.exit_code == 0, refreshed.output
    assert jumps() == [first], "and once"

    # `repair` reads the plan and writes another, whose line is this one with the locks on it.
    for rounds in (["--score-only"], []):
        out = tmp_path / f"repaired{len(rounds)}"
        done = runner.invoke(app, ["repair", stored, "--out", str(out), *rounds, *fixtures])
        assert done.exit_code == 0, done.output
        again = _plan(out / "plan.json")
        assert [text for text in again.warnings if text.startswith("The line jumps ")] == [first]
        assert len(again.loose) == 1, "for the next pass to look at"

    [loose] = _plan(plan_file).loose
    ends = re.search(r"Replace (\d+) to (\d+) m", first)
    assert ends and len(loose.jumps) == 2
    back = [p for p in line.points if 690 <= p.cum_dist_m <= 1410]
    choose(700, float(ends[2]) + 100, back)
    assert jumps() == [] and _plan(plan_file).loose == []
