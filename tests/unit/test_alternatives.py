"""Other ways past a stretch, scored (scope 8.4, 10.3): core, CLI, tool and endpoint.

The router is a stub that answers with fixed parallels of whatever stretch it is handed. That
a real GraphHopper returns more than one line for a two-point stretch is the contract tier's
to say (`tests/contract/test_reroute_live.py`).
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from longrun.cli.main import app as cli
from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.geo.gpx import gpx_write, normalize
from longrun.core.models.context import (
    DEADLINE_REASON,
    Budget,
    DeadlineExceeded,
    FrozenClock,
    ScorerContext,
)
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.plan import Manifest, Plan, SnapshotPins
from longrun.core.models.request import PlanRequest
from longrun.core.plan.alternatives import NEVER_FLAG, propose, score_alternatives
from longrun.core.plan.pipeline import build_plan, router_coverage, score_once
from longrun.core.plan.refresh import rescore_plan
from longrun.core.plan.versions import OutOfTime, store_rescored
from longrun.core.preferences.store import load_defaults
from longrun.core.routing.base import NoRouteError
from longrun.core.scorers import registry
from longrun.core.scorers.base import unavailable

LAT, LON, STEP = 37.7749, -122.4194, 0.00114
MADE_AT = datetime(2026, 3, 15, 7, 30)


def _ctx(root: Path, budget: Budget | None = None) -> ScorerContext:
    return ScorerContext(
        layers=FileLayerStore(root),
        rasters=FileRasterStore(root),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(MADE_AT),
        coverage=CoverageManifest(),
        profile=load_defaults(),
        budget=budget or Budget(),
    )


@pytest.fixture
def stored(tmp_path: Path) -> Plan:
    """A 2 km line due east, scored."""
    route = Route(
        id="line", points=normalize([(LAT, LON + i * STEP, 100.0 + i) for i in range(21)])
    )
    request = PlanRequest(mode="repair", date=MADE_AT.date(), start_time=MADE_AT.time())
    manifest = Manifest(snapshot=SnapshotPins(osm_extract_date="2026-03-01"))
    scored = score_once(route, request, _ctx(tmp_path), start_at=MADE_AT, manifest=manifest)
    return build_plan(
        scored, request, profile=load_defaults(), coverage=scored.coverage, manifest=manifest
    )


class _Parallels:
    """Leaves the stretch a fifth of the way in, runs beside it, and comes back."""

    name = "stub"
    asked: list[dict[str, Any]] = []
    offsets: tuple[float, ...] = (0.002, 0.004)
    down = False

    def __init__(self, url: str = "") -> None:
        self.url = url

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kwargs: Any) -> Any:
        _Parallels.asked.append({"gpx": gpx, "around": around, "k": k, **kwargs})
        if _Parallels.down:
            return []
        n = len(gpx.points)
        return [
            Route(
                id="alt",
                points=normalize(
                    [
                        (p.lat + (off if n // 5 <= i < n - n // 5 else 0.0), p.lon, None)
                        for i, p in enumerate(gpx.points)
                    ]
                ),
                source="generated",
            )
            for off in _Parallels.offsets[:k]
        ]

    def route(self, waypoints: Any, **kwargs: Any) -> Route:
        from longrun.core.routing.base import RouterUnavailable

        if _Parallels.down:
            raise RouterUnavailable(f"no router at {self.url}")
        return Route(id="r", points=normalize([(p.lat, p.lon, None) for p in waypoints]))


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    _Parallels.asked = []
    _Parallels.offsets = (0.002, 0.004)
    _Parallels.down = False
    yield


def test_only_the_stretch_reaches_the_router(stored: Plan) -> None:
    """Two points and no pins between, which is what lets GraphHopper answer more than once,
    and nothing outside the cut is re-asked."""
    from longrun.core.routing.detour import detour_waypoints

    propose(stored, 900.0, 1100.0, _Parallels())  # type: ignore[arg-type]
    (asked,) = _Parallels.asked
    assert asked["gpx"].length_m < 900, "the cut, not the 2 km route"
    assert len(detour_waypoints(asked["gpx"], *asked["around"])) == 2


def test_a_line_is_trimmed_to_where_it_differs(stored: Plan) -> None:
    lines = propose(stored, 900.0, 1100.0, _Parallels())  # type: ignore[arg-type]
    assert len(lines) == 2
    for line in lines:
        assert 600 < line.start_m <= 900
        assert 1100 <= line.end_m < 1500
        assert line.points[0][0] == pytest.approx(LAT, abs=1e-6), "it starts on the stored line"
        assert line.points[-1][0] == pytest.approx(LAT, abs=1e-6), "and comes back to it"


def test_the_stored_line_handed_back_is_not_an_alternative(stored: Plan) -> None:
    _Parallels.offsets = (0.0, 0.002, 0.002)
    lines = propose(stored, 900.0, 1100.0, _Parallels())  # type: ignore[arg-type]
    assert len(lines) == 1, "the same line and a repeat are both dropped"


def test_an_avoid_area_and_the_plans_own_vector_still_hold(stored: Plan) -> None:
    from longrun.core.routing.custom_model import CustomModelParams, DrawnWith

    area = {"type": "Feature", "id": "avoid-0", "geometry": {"type": "Polygon"}, "properties": {}}
    drawn = DrawnWith(params=CustomModelParams(lts3=0.25), source="fitted", text="fitted")
    plan = stored.model_copy(
        update={
            "request": stored.request.model_copy(update={"avoid_polygons": [area]}),
            "manifest": stored.manifest.model_copy(update={"drawn_with": drawn}),
        }
    )
    propose(plan, 900.0, 1100.0, _Parallels())  # type: ignore[arg-type]
    (asked,) = _Parallels.asked
    assert asked["avoid_polygons"] == [area]
    assert asked["custom_model"]


def test_a_stretch_at_the_start_can_still_be_spliced(stored: Plan, tmp_path: Path) -> None:
    from longrun.core.plan.edits import splice

    (line, *_) = propose(stored, 0.0, 200.0, _Parallels())  # type: ignore[arg-type]
    other = Route(id="b", points=normalize([(*p, None) for p in line.points]))
    out = splice(stored.route, line.start_m, line.end_m, other)
    assert out.points[0].lon == stored.route.points[0].lon


def test_a_delta_is_against_the_stored_line_scored_the_same_way(
    stored: Plan, tmp_path: Path
) -> None:
    """Flags put on the stored results by hand must not leak into the delta: both sides are
    measured in this call."""
    from longrun.core.models.measurement import Flag, FlagKind, Tier

    ghost = Flag(
        scorer="legality",
        segment_id=stored.segments[3].id,
        kind=FlagKind.HARD,
        tier=Tier.SAFETY,
        severity=1.0,
        reason_code="ghost",
    )
    results = [
        r.model_copy(update={"flags": [ghost]}) if i == 0 else r
        for i, r in enumerate(stored.results)
    ]
    stored = stored.model_copy(update={"results": results})

    @contextmanager
    def context(_line: Route) -> Iterator[ScorerContext]:
        yield _ctx(tmp_path)

    lines = propose(stored, 900.0, 1100.0, _Parallels())  # type: ignore[arg-type]
    found = score_alternatives(stored, 900.0, 1100.0, lines, context)

    assert [o.option for o in found.options] == ["B", "C"]
    b, c = found.options
    assert 0 < b.length_delta_m < c.length_delta_m
    assert all(delta.hard == 0 for option in found.options for delta in option.tiers)
    assert not any("ghost" in change for option in found.options for change in option.changes)


def test_a_line_that_leaves_out_a_via_says_so_and_is_not_called_better(
    stored: Plan, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two of three read "Scores better" and the runner heard of the via once it was gone
    (results/187)."""

    @contextmanager
    def context(_line: Route) -> Iterator[ScorerContext]:
        yield _ctx(tmp_path)

    monkeypatch.setattr("longrun.core.plan.alternatives.gains", lambda *_: True)
    on_it = stored.route.points[10]
    far = LatLon(lat=on_it.lat + 0.02, lon=on_it.lon)  # Missed already: no line's doing.
    via = [far, LatLon(lat=on_it.lat, lon=on_it.lon)]
    asked = stored.model_copy(update={"request": stored.request.model_copy(update={"via": via})})
    for plan, said in ((stored, None), (asked, "it goes past via point 2 (37.77490, ")):
        lines = propose(plan, 900.0, 1100.0, _Parallels())  # type: ignore[arg-type]
        options = score_alternatives(plan, 900.0, 1100.0, lines, context).options
        assert len(options) == 2
        for option in options:
            assert option.better is (said is None)
            assert option.against is None if said is None else said in (option.against or "")
            assert option.verdict.startswith("scores better" if said is None else "goes against")
            late = option.model_copy(update={"without": ["closures"]})
            assert late.verdict.endswith("was compared without closures")


def test_a_comparison_made_with_less_than_the_plan_had_says_so(
    stored: Plan, tmp_path: Path
) -> None:
    """A server with no layers flags nothing on either line, and "scores the same" alone would
    read as a measurement."""
    from longrun.core.models.coverage import CoverageEntry

    seen = CoverageEntry(source="a_layer_this_store_lacks", kind="layer", checked=True)
    coverage = CoverageManifest(entries=[*stored.coverage.entries, seen])

    @contextmanager
    def context(_line: Route) -> Iterator[ScorerContext]:
        yield _ctx(tmp_path)

    lines = propose(stored, 900.0, 1100.0, _Parallels())  # type: ignore[arg-type]
    assert not score_alternatives(stored, 900.0, 1100.0, lines, context).notes
    fuller = stored.model_copy(update={"coverage": coverage})
    (note,) = score_alternatives(fuller, 900.0, 1100.0, lines, context).notes
    assert note.startswith("compared without a_layer_this_store_lacks")


def _timed(root: Path, *outcomes: Budget | None) -> Any:
    """A context factory whose nth context gets the nth budget."""
    budgets = iter(outcomes)

    @contextmanager
    def context(_line: Route) -> Iterator[ScorerContext]:
        yield _ctx(root, next(budgets))

    return context


class _StopsAfter(Budget):
    """Runs out before the scorer after `asks`, whatever the clock says."""

    asks = 0

    def check_deadline(self, what: str | None = None) -> None:
        self.asks += 1
        if self.asks > 8:
            raise DeadlineExceeded(f"{DEADLINE_REASON} (0 s); 0 s elapsed")


def test_a_pass_that_never_started_is_named_and_not_compared(stored: Plan, tmp_path: Path) -> None:
    """Scorers that never ran flag nothing, so a cut-short candidate would look like the best."""
    lines = propose(stored, 900.0, 1100.0, _Parallels())  # type: ignore[arg-type]
    context = _timed(tmp_path, None, Budget(latency_budget_s=0.0), None)
    found = score_alternatives(stored, 900.0, 1100.0, lines, context)
    assert [o.option for o in found.options] == ["C"]
    [said] = [note for note in found.notes if note.startswith("B was not compared")]
    assert ": stopped scoring after 0 of " in said and not said.endswith(".")


@pytest.mark.parametrize("late", ["the stored line", "the alternative"])
def test_a_pass_cut_short_is_compared_on_what_both_lines_were_asked(
    stored: Plan, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, late: str
) -> None:
    """On a long route a pass can run out near its end. The scorers both lines got to are
    still a comparison; the ones either missed are not, and are named."""

    def flags(name: str, on_the_line: int) -> Any:
        def scorer(route: Any, segments: Any, *_: Any, **__: Any) -> ScorerResult:
            detoured = max(p.lat for p in route.points) > LAT + 0.0005
            flag = Flag(
                scorer=name,
                segment_id=segments[0].id,
                kind=FlagKind.HARD,
                tier=Tier.SAFETY,
                severity=0.5,
                reason_code=f"{name}_x",
            )
            return ScorerResult(
                name=name,
                flags=[flag] * (0 if detoured else on_the_line),
                # A scorer that looked and found nothing still leaves these.
                measurements=[
                    SegmentMeasurement(segment_id=s.id, values={"lts": 1}) for s in segments
                ],
            )

        return scorer

    real = registry.load_scorer
    stubs = {
        "segment_hostility": flags("segment_hostility", 1),
        "access_hours": flags("access_hours", 3),
    }
    monkeypatch.setattr(
        registry,
        "load_scorer",
        lambda path: next((s for n, s in stubs.items() if registry.SCORERS[n] == path), real(path)),
    )
    short, full = _StopsAfter(), Budget()
    budgets = (short, full) if late == "the stored line" else (full, short)
    lines = propose(stored, 900.0, 1100.0, _Parallels(), k=1)  # type: ignore[arg-type]
    found = score_alternatives(stored, 900.0, 1100.0, lines, _timed(tmp_path, *budgets))

    (option,) = found.options
    (safety,) = [t for t in option.tiers if t.tier == int(Tier.SAFETY)]
    assert safety.hard == -1, "hostility was asked on both lines"
    assert not any("access_hours" in change for change in option.changes), "access_hours was not"
    assert any("B was compared without" in n and "access_hours" in n for n in found.notes)
    assert "access_hours" in option.without
    assert not option.better, "no line is called better on half the evidence"


def test_only_scorers_that_can_flag_are_run_for_a_comparison(
    stored: Plan, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start-time sweep and the crew search are a quarter of a 20 km pass, and a delta of
    flags cannot hear either of them."""
    ran: list[str] = []
    real = registry._call
    monkeypatch.setattr(
        registry,
        "_call",
        lambda func, *a, **k: ran.append(func.__module__) or real(func, *a, **k),
    )
    lines = propose(stored, 900.0, 1100.0, _Parallels(), k=1)  # type: ignore[arg-type]
    score_alternatives(stored, 900.0, 1100.0, lines, _timed(tmp_path, None, None))
    assert registry.SCORERS["legality"] in ran
    assert not {registry.SCORERS[name] for name in NEVER_FLAG} & set(ran)


def test_the_scorers_left_out_of_a_comparison_make_no_flags() -> None:
    """If one of them starts to flag, it has to be put back or a delta will miss it."""
    for name in NEVER_FLAG:
        module = importlib.import_module(registry.SCORERS[name])
        source = Path(str(module.__file__)).read_text(encoding="utf-8")
        assert "Flag(" not in source and "import Flag" not in source, name


# --- the surfaces -------------------------------------------------------------


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("longrun.core.routing.graphhopper.GraphHopperRouter", _Parallels)
    monkeypatch.setattr("longrun.core.routing.cached.CachedRouter", lambda router, *a, **k: router)
    monkeypatch.setenv("LONGRUN_GRAPHHOPPER_URL", "http://router.test:8989")
    monkeypatch.setenv("LONGRUN_FIXTURES", str(tmp_path))
    monkeypatch.setenv("LONGRUN_OFFLINE", "1")


def test_the_cli_writes_lines_that_choose_takes(wired: None, stored: Plan, tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    path.write_text(stored.model_dump_json(), encoding="utf-8")
    (tmp_path / "course.gpx").write_text("the old line", encoding="utf-8")
    args = ["edit", "alternatives", str(path), "--from-m", "900", "--to-m", "1100", "--k", "1"]
    ran = CliRunner().invoke(cli, [*args, "--fixtures", str(tmp_path), "--out", str(tmp_path)])
    assert ran.exit_code == 0, ran.output
    assert "B: +" in ran.output and "scores " in ran.output
    assert "+0 hard" not in ran.output and "+0.00" not in ran.output, (
        "what does not move is left out"
    )
    assert path.read_text(encoding="utf-8") == stored.model_dump_json(), "looking changes nothing"

    command = next(line for line in ran.output.splitlines() if "edit choose" in line).split()
    start, end = command[command.index("--from-m") + 1], command[command.index("--to-m") + 1]
    chosen = CliRunner().invoke(
        cli,
        ["edit", "choose", str(path), "--from-m", start, "--to-m", end]
        + ["--alternative", str(tmp_path / "alternative-B.gpx"), "--fixtures", str(tmp_path)],
    )
    assert chosen.exit_code == 0, chosen.output
    after = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    assert after.route.length_m > stored.route.length_m
    assert after.request.locked, "a choice locks itself"
    course = (tmp_path / "course.gpx").read_text(encoding="utf-8")
    assert course.count("<trkpt") == len(after.route.points), "not the line it replaced"


def test_a_router_that_is_down_is_not_reported_as_no_other_way(
    wired: None, stored: Plan, tmp_path: Path
) -> None:
    _Parallels.down = True
    path = tmp_path / "plan.json"
    path.write_text(stored.model_dump_json(), encoding="utf-8")
    ran = CliRunner().invoke(
        cli,
        ["edit", "alternatives", str(path), "--from-m", "900", "--to-m", "1100"]
        + ["--router", "http://router.test:8989"],
    )
    assert ran.exit_code == 3
    assert "router.test" in ran.output


def test_a_router_for_another_city_is_not_reported_as_no_other_way(
    wired: None, stored: Plan, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It answers, and the answer is that these points are off its map."""

    def off_the_map(self: Any, waypoints: Any, **kwargs: Any) -> Route:
        raise NoRouteError(waypoints[0], waypoints[-1], detail="Point 0 is out of bounds")

    monkeypatch.setattr(_Parallels, "route", off_the_map)
    _Parallels.down = True
    path = tmp_path / "plan.json"
    path.write_text(stored.model_dump_json(), encoding="utf-8")
    ran = CliRunner().invoke(
        cli, ["edit", "alternatives", str(path), "--from-m", "900", "--to-m", "1100"]
    )
    assert ran.exit_code == 3
    assert "out of bounds" in ran.output and "no other way" not in ran.output


def test_the_tool_answers_with_the_same_options(wired: None, stored: Plan, tmp_path: Path) -> None:
    from longrun.tools.base import ToolSettings
    from longrun.tools.server import build_server

    path = tmp_path / "plan.json"
    path.write_text(stored.model_dump_json(), encoding="utf-8")
    server = build_server(ToolSettings(root=tmp_path, offline=True, router_url="http://r.test"))
    tool = server._tool_manager.get_tool("plan_alternatives")
    out = tool.fn(plan_path=str(path), start_m=900.0, end_m=1100.0, k=1)
    assert out["checked"] is True
    assert [o["option"] for o in out["options"]] == ["B"]

    refused = tool.fn(plan_path=str(path), start_m=9000.0, end_m=9100.0)
    assert refused["checked"] is False and "9000 m" in refused["reason"]


@pytest.fixture
def served(wired: None, stored: Plan, tmp_path: Path) -> Iterator[tuple[Any, Any, Path]]:
    from fastapi.testclient import TestClient

    from longrun.api.app import create_app
    from longrun.jobs.runner import JobRunner, JobStore

    plans = tmp_path / "plans"
    (plans / "p1").mkdir(parents=True)
    path = plans / "p1" / "plan.json"
    path.write_text(stored.model_dump_json(), encoding="utf-8")
    with JobRunner(JobStore(plans / "jobs"), max_workers=1) as runner:
        yield TestClient(create_app(runner, plans_dir=plans)), runner, path


def _done(runner: Any, response: Any) -> list[str]:
    assert response.status_code == 202, response.text
    job_id = response.json()["job_id"]
    runner.wait(job_id, timeout=120)
    return [event.message for event in runner.events(job_id)]


def test_the_map_reads_back_what_the_job_found_until_the_line_moves(served: Any) -> None:
    client, runner, path = served
    url = "/api/plans/p1/alternatives"
    assert client.get(url).json()["found"] is None

    before = path.read_bytes()
    _done(runner, client.post(url, json={"start_m": 900, "end_m": 1100, "k": 1}))
    assert path.read_bytes() == before, "looking at alternatives is not an edit"
    found = client.get(url).json()["found"]
    (option,) = found["options"]
    assert {"start_m", "end_m", "points", "length_delta_m", "tiers"} <= set(option)
    assert [p["plan_id"] for p in client.get("/api/plans").json()] == ["p1"]

    choose = {
        "start_m": option["start_m"],
        "end_m": option["end_m"],
        "alternative": [f"{lat},{lon}" for lat, lon in option["points"]],
    }
    _done(runner, client.post("/api/plans/p1/choose", json=choose))
    stale = client.get(url).json()
    assert stale["found"] is None and "changed" in stale["reason"]


def test_moving_the_start_re_scores_only_what_reads_the_clock(served: Any) -> None:
    from longrun.core.scorers.freshness import TIME_INDEPENDENT

    client, runner, path = served
    events = _done(runner, client.post("/api/plans/p1/start", json={"at": "06:00"}))
    after = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    assert after.etas[0] == datetime(2026, 3, 15, 6, 0), "the plan's own date, another hour"
    assert {r.name for r in after.results if r.carried} == set(TIME_INDEPENDENT)
    assert any("read the clock" in event for event in events)

    settled = path.read_bytes()
    events = _done(runner, client.post("/api/plans/p1/start", json={"at": "06:00"}))
    assert path.read_bytes() == settled
    assert any("already starts at 06:00" in event for event in events)


def test_alternatives_scored_at_another_hour_are_put_away(served: Any) -> None:
    """The deltas are of that hour's light and heat, and "Use B" is still beside them."""
    client, runner, _ = served
    url = "/api/plans/p1/alternatives"
    _done(runner, client.post(url, json={"start_m": 900, "end_m": 1100, "k": 1}))
    assert client.get(url).json()["found"]["options"]

    _done(runner, client.post("/api/plans/p1/start", json={"at": "06:00"}))
    late = client.get(url).json()
    assert late["found"] is None and "start has moved" in late["reason"]

    # Moved back, they are about this plan again.
    _done(runner, client.post("/api/plans/p1/start", json={"at": f"{MADE_AT:%H:%M}"}))
    assert client.get(url).json()["found"]["options"]


def test_the_lock_on_a_choice_is_as_long_as_the_line_chosen(served: Any) -> None:
    """The option is longer than what it replaces, and a lock further on moves with its ground."""
    client, runner, path = served
    lock = {"start_m": 1700, "end_m": 1900}
    _done(runner, client.post("/api/plans/p1/lock", json=lock))
    before = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    _done(
        runner,
        client.post("/api/plans/p1/alternatives", json={"start_m": 900, "end_m": 1100, "k": 1}),
    )
    (option,) = client.get("/api/plans/p1/alternatives").json()["found"]["options"]
    choose = {
        "start_m": option["start_m"],
        "end_m": option["end_m"],
        "alternative": [f"{lat},{lon}" for lat, lon in option["points"]],
    }
    _done(runner, client.post("/api/plans/p1/choose", json=choose))

    after = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    longer = after.route.length_m - before.route.length_m
    assert longer > 100
    chosen, further = sorted(after.request.locked, key=lambda each: each.start_m)
    assert (chosen.start_m, chosen.end_m) == pytest.approx(
        (option["start_m"], option["end_m"] + longer), abs=1.0
    )
    assert (further.start_m, further.end_m) == pytest.approx(
        (1700 + longer, 1900 + longer), abs=1.0
    )


def test_what_the_plan_still_holds_against_the_old_line_is_not_a_point_for_the_new_one(
    stored: Plan, tmp_path: Path
) -> None:
    """The motorway is kept on the stored line, and nobody looked for one on the way past it."""
    segment = next(s for s in stored.segments if s.cum_start_m >= 900)
    motorway = Flag(
        scorer="legality",
        segment_id=segment.id,
        kind=FlagKind.HARD,
        tier=Tier.SAFETY,
        severity=1.0,
        reason_code="motorway",
    )
    legality = ScorerResult(
        name="legality",
        flags=[motorway],
        measurements=[SegmentMeasurement(segment_id=s.id) for s in stored.segments],
    )
    others = [r for r in stored.results if r.name != "legality"]
    plan = stored.model_copy(update={"results": [legality, *others]})
    lines = propose(plan, 900.0, 1100.0, _Parallels(), k=1)  # type: ignore[arg-type]
    found = score_alternatives(plan, 900.0, 1100.0, lines, _timed(tmp_path, None, None))
    (option,) = found.options
    assert "legality" in option.without and not option.better
    assert "compared without" in option.verdict and "no better" not in option.verdict
    assert all(tier.hard == 0 for tier in option.tiers)
    assert any("legality" in n and "could not be scored again here" in n for n in found.notes)


def test_a_scorer_with_nothing_to_read_on_the_way_past_is_not_a_point_for_it(
    stored: Plan, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Closures answered for the stored line and not for the other: nothing was found clear."""

    def closures(route: Any, segments: Any, *_: Any, **__: Any) -> ScorerResult:
        if max(p.lat for p in route.points) > LAT + 0.0005:
            return unavailable("closures", "no answer")
        shut = Flag(
            scorer="closures",
            segment_id=segments[0].id,
            kind=FlagKind.HARD,
            tier=Tier.SAFETY,
            severity=1.0,
            reason_code="closed_to_pedestrians",
        )
        return ScorerResult(
            name="closures",
            flags=[shut],
            measurements=[SegmentMeasurement(segment_id=s.id) for s in segments],
        )

    real = registry.load_scorer
    monkeypatch.setattr(
        registry,
        "load_scorer",
        lambda path: closures if path == registry.SCORERS["closures"] else real(path),
    )
    lines = propose(stored, 900.0, 1100.0, _Parallels(), k=1)  # type: ignore[arg-type]
    found = score_alternatives(stored, 900.0, 1100.0, lines, _timed(tmp_path, None, None))
    (option,) = found.options
    assert "closures" in option.without and not option.better
    assert all(tier.hard == 0 for tier in option.tiers)


# --- a pass the clock cut short -----------------------------------------------


@pytest.fixture
def no_time(monkeypatch: pytest.MonkeyPatch) -> None:
    for where in ("longrun.runtime", "longrun.cli.edit", "longrun.cli.refresh"):
        monkeypatch.setattr(f"{where}.RESCORE_LATENCY_BUDGET_S", 0.0)


@pytest.mark.parametrize(
    "gesture,body",
    [
        ("start", {"at": "06:00"}),
        ("refresh", {"date": "2026-03-16"}),
        (
            "choose",
            {
                "start_m": 900,
                "end_m": 1100,
                "alternative": [f"{LAT + 0.002},{LON + i * STEP}" for i in range(9, 12)],
            },
        ),
    ],
)
def test_a_pass_out_of_time_is_not_written_over_the_plan(
    served: Any, no_time: None, gesture: str, body: Any
) -> None:
    client, runner, path = served
    before = path.read_bytes()
    response = client.post(f"/api/plans/p1/{gesture}", json=body)
    with pytest.raises(OutOfTime):
        _done(runner, response)
    assert path.read_bytes() == before
    assert not path.with_suffix(".versions").exists()
    job = client.get(f"/api/jobs/{response.json()['job_id']}").json()
    assert job["status"] == "failed"
    said = job["events"][-1]["message"]
    assert "start_time_optimizer" in said and "left as it was" in said


@pytest.mark.parametrize("command", ["refresh", "choose"])
def test_the_shell_does_not_write_one_either(
    wired: None, no_time: None, stored: Plan, tmp_path: Path, command: str
) -> None:
    path = tmp_path / "plan.json"
    path.write_text(stored.model_dump_json(), encoding="utf-8")
    other = tmp_path / "other.gpx"
    gpx_write(
        Route(
            id="o", points=normalize([(LAT + 0.002, LON + i * STEP, None) for i in range(9, 12)])
        ),
        other,
    )
    args = {
        "refresh": ["refresh", str(path), "--date", "2026-03-16"],
        "choose": ["edit", "choose", str(path), "--from-m", "900", "--to-m", "1100"]
        + ["--alternative", str(other)],
    }[command]
    ran = CliRunner().invoke(cli, [*args, "--fixtures", str(tmp_path)])
    assert ran.exit_code == 1, ran.output
    assert "left as it was" in ran.output
    # The changes are of the plan that was not kept, so they are not listed at all.
    assert "re-scored" not in ran.output
    assert path.read_text(encoding="utf-8") == stored.model_dump_json()
    if command == "refresh":
        ran = CliRunner().invoke(cli, [*args, "--fixtures", str(tmp_path), "--replace"])
        assert ran.exit_code == 0, ran.output
        written = Plan.model_validate_json(path.read_text(encoding="utf-8"))
        assert written.etas[0].date().isoformat() == "2026-03-16"


def test_the_refresh_tool_keeps_the_same_clock_and_does_not_write_one_either(
    no_time: None, stored: Plan, tmp_path: Path
) -> None:
    from longrun.tools.base import ToolSettings
    from longrun.tools.server import build_server

    path = tmp_path / "plan.json"
    path.write_text(stored.model_dump_json(), encoding="utf-8")
    server = build_server(ToolSettings(root=tmp_path, cache_path=tmp_path / "c.sqlite"))
    refresh = server._tool_manager.get_tool("refresh_plan").fn
    said = refresh(plan_path=str(path), date="2026-03-16", write=True)
    assert said["checked"] is False and "left as it was" in str(said)
    assert path.read_text(encoding="utf-8") == stored.model_dump_json()


def test_a_plan_cut_short_itself_can_be_replaced_by_one_that_got_as_far(
    stored: Plan, tmp_path: Path
) -> None:
    """Otherwise a plan made on a slow morning could never be moved on a slow afternoon."""
    path = tmp_path / "plan.json"
    out = rescore_plan(stored, _ctx(tmp_path, Budget(latency_budget_s=0.0)), start_at=MADE_AT)
    assert "start_time_optimizer" in out.cut_short
    path.write_text(out.plan.model_dump_json(), encoding="utf-8")

    later = MADE_AT.replace(hour=14)
    again = rescore_plan(out.plan, _ctx(tmp_path, Budget(latency_budget_s=0.0)), start_at=later)
    assert again.cut_short == ()
    store_rescored(again, path)
    assert Plan.model_validate_json(path.read_text(encoding="utf-8")).etas[0] == later


@pytest.mark.parametrize(
    "gesture,body",
    [("alternatives", {"start_m": 0, "end_m": 100}), ("start", {"at": "06:00"})],
)
def test_these_too_take_an_id_and_never_a_path(served: Any, gesture: str, body: Any) -> None:
    client, _, _ = served
    for bad in ("..", "C:plan", "nope"):
        assert client.post(f"/api/plans/{bad}/{gesture}", json=body).status_code in (404, 405)


def test_a_backwards_stretch_and_an_unreadable_hour_are_refused(served: Any) -> None:
    client, _, _ = served
    body = {"start_m": 500, "end_m": 100}
    assert client.post("/api/plans/p1/alternatives", json=body).status_code == 422
    assert client.post("/api/plans/p1/start", json={"at": "teatime"}).status_code == 422
    assert json.loads(client.get("/api/plans/p1").text)["id"]


def test_a_longer_way_with_the_same_flags_is_not_called_better(
    stored: Plan, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Metres near the finish make every flag before them weigh less, and that is nothing a runner
    would choose the way for (ADR 0128)."""

    def hostile(route: Any, segments: Any, *_: Any, **__: Any) -> ScorerResult:
        flag = Flag(
            scorer="segment_hostility",
            segment_id=[s for s in segments if s.cum_end_m <= 1500][-1].id,
            kind=FlagKind.HARD,
            tier=Tier.SAFETY,
            severity=0.5,
            reason_code="lts_4",
        )
        read = [SegmentMeasurement(segment_id=s.id, values={"lts": 4}) for s in segments]
        return ScorerResult(name="segment_hostility", flags=[flag], measurements=read)

    real = registry.load_scorer
    path = registry.SCORERS["segment_hostility"]
    monkeypatch.setattr(registry, "load_scorer", lambda p: hostile if p == path else real(p))
    heavier: list[bool] = []
    alternatives = importlib.import_module("longrun.core.plan.alternatives")
    judged = alternatives.gains

    def spied(way: Any, line: Any) -> bool:
        heavier.append(way.tier_key() < line.tier_key())
        return judged(way, line)

    monkeypatch.setattr(alternatives, "gains", spied)
    lines = propose(stored, 1500.0, 1700.0, _Parallels(), k=1)  # type: ignore[arg-type]
    found = score_alternatives(stored, 1500.0, 1700.0, lines, _timed(tmp_path, Budget(), Budget()))

    (option,) = found.options
    assert option.length_delta_m > 0 and heavier == [True], "or this test is about nothing"
    assert not option.better and option.verdict == "scores no better"


@pytest.mark.parametrize(("spares_m", "better"), [(900.0, True), (90.0, False)])
def test_a_way_that_spares_dangerous_road_scores_better_and_says_so(
    stored: Plan, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spares_m: float, better: bool
) -> None:
    """As in the rounds of a plan: worth as many metres as the road is long (ADR 0128)."""

    def hostile(route: Any, segments: Any, *_: Any, **__: Any) -> ScorerResult:
        # After the detour, so that a longer way weighs it more.
        ground_m = 1000.0 - (spares_m if route.length_m > stored.route.length_m + 1 else 0.0)
        flag = Flag(
            scorer="segment_hostility",
            segment_id=segments[-1].id,
            kind=FlagKind.HARD,
            tier=Tier.SAFETY,
            severity=0.5,
            reason_code="lts_4",
            ground_m=[(0.0, ground_m)],
        )
        read = [SegmentMeasurement(segment_id=s.id, values={"lts": 4}) for s in segments]
        return ScorerResult(name="segment_hostility", flags=[flag], measurements=read)

    real, path = registry.load_scorer, registry.SCORERS["segment_hostility"]
    monkeypatch.setattr(registry, "load_scorer", lambda p: hostile if p == path else real(p))
    lines = propose(stored, 900.0, 1100.0, _Parallels(), k=1)  # type: ignore[arg-type]
    found = score_alternatives(stored, 900.0, 1100.0, lines, _timed(tmp_path, Budget(), Budget()))
    (option,) = found.options
    assert 90.0 < option.length_delta_m < 900.0
    assert option.hard_ground_delta_m == pytest.approx(-spares_m, abs=1.0)
    assert option.better is better


@pytest.mark.parametrize(("weight", "says"), [(0.0, "scores no better"), (1.0, "scores better")])
def test_other_ways_are_compared_by_the_weights_the_runner_gave(
    wired: None,
    stored: Plan,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    weight: float,
    says: str,
) -> None:
    """Scope 8.4's third factor (ADR 0132): the line has a stretch of stops, the way past it a
    busy road, a little worse. `--weight 1` on stops was saved and changed nothing."""
    from longrun.core.preferences.store import state_entry

    def flags(name: str, reason: str, severity: float, on_the_line: bool) -> Any:
        def scorer(route: Any, segments: Any, *_: Any, **__: Any) -> ScorerResult:
            on_it = max(p.lat for p in route.points) <= LAT + 0.0005
            flag = Flag(
                scorer=name,
                segment_id=segments[0].id,
                kind=FlagKind.SOFT,
                tier=Tier.COMFORT,
                severity=severity,
                reason_code=reason,
            )
            ran = [SegmentMeasurement(segment_id=s.id, values={"x": 1}) for s in segments]
            return ScorerResult(
                name=name, flags=[flag] if on_it is on_the_line else [], measurements=ran
            )

        return scorer

    real = registry.load_scorer
    stubs = {
        "stop_density": flags("stop_density", "stops_per_km_above_tolerance", 0.5, True),
        "segment_hostility": flags("segment_hostility", "lts_3", 0.7, False),
    }
    monkeypatch.setattr(
        registry,
        "load_scorer",
        lambda path: next((s for n, s in stubs.items() if registry.SCORERS[n] == path), real(path)),
    )
    profile = state_entry(stored.profile, "stops_tolerance", 3, weight)
    path = tmp_path / "plan.json"
    path.write_text(
        stored.model_copy(update={"profile": profile}).model_dump_json(), encoding="utf-8"
    )
    args = ["edit", "alternatives", str(path), "--from-m", "900", "--to-m", "1100", "--k", "1"]
    ran = CliRunner().invoke(cli, [*args, "--fixtures", str(tmp_path), "--out", str(tmp_path)])
    assert ran.exit_code == 0, ran.output
    assert says in ran.output
    weighed = "flags for these counted so in the choice: stops tolerance 2 times"
    assert (weighed in ran.output) is bool(weight)


class _Zigzags(_Parallels):
    """A block north and back at every other point, and a match that says each leg is a street."""

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kwargs: Any) -> Any:
        last = len(gpx.points) - 1
        points = [
            (p.lat + (0.002 if 0 < i < last and i % 4 in (1, 2) else 0.0), p.lon, None)
            for i, p in enumerate(gpx.points)
        ]
        return [Route(id="alt", points=normalize(points), source="generated")]

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        north = [p.lat > LAT + 1e-6 for p in track.points]
        on_street = [not a and not b for a, b in zip(north, [*north[1:], False], strict=True)]
        return track, [1 if on else 2 + i for i, on in enumerate(on_street)]


@pytest.mark.parametrize("drawn", [True, False])
def test_a_way_with_many_more_turns_says_so_and_is_worse_in_comfort(
    wired: None, stored: Plan, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drawn: bool
) -> None:
    """Scope 8.4 has turns in the comfort tier (ADR 0136). A line nobody drew on the map has none
    that can be counted, and neither line is then told by them."""
    monkeypatch.setattr("longrun.core.routing.graphhopper.GraphHopperRouter", _Zigzags)
    plan = stored.model_copy(
        update={
            "drawn_on_ways": drawn,
            "coverage": CoverageManifest(entries=[router_coverage([1] * len(stored.route.points))]),
            "segments": [s.model_copy(update={"way_id": 1}) for s in stored.segments],
        }
    )
    path = tmp_path / "plan.json"
    path.write_text(plan.model_dump_json(), encoding="utf-8")
    ran = CliRunner().invoke(
        cli,
        ["edit", "alternatives", str(path), "--from-m", "700", "--to-m", "1300"]
        + ["--fixtures", str(tmp_path)],
    )
    assert ran.exit_code == 0, ran.output
    assert ("comfort +" in ran.output) is drawn, ran.output
    assert (" turns" in ran.output) is drawn, ran.output
