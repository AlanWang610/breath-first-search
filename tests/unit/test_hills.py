"""A hills preference never buys traffic: the check after routing (ADR 0072).

A stand-in graph answers a request that names a slope with one line and any other with a
second, and says what each is made of the way GraphHopper does, in path details. Everything
from the decoder up is the real thing.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.geo.gpx import normalize
from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.plan import Plan
from longrun.core.models.profile import PreferenceProfile
from longrun.core.preferences.store import load_defaults, save_profile, state_entry
from longrun.core.routing.custom_model import DrawnWith, costing, drawn_with, with_hills
from longrun.core.routing.graphhopper import GraphHopperRouter
from longrun.core.routing.hills import CheckedHills

ENDS = [LatLon(lat=39.0, lon=-94.60), LatLon(lat=39.0, lon=-94.59)]


class _Graph(GraphHopperRouter):
    """`usual` and `hilly` are the LTS of each line's halves; `hilly` answers a slope model."""

    usual: tuple[int, int] = (1, 1)
    hilly: tuple[int, int] = (1, 1)
    #: What answers one that also holds busy roads dear. `None`: the same as `hilly`.
    strict: tuple[int, int] | None = None
    #: A second alternative to the hills line, when alternatives are asked for.
    second: tuple[int, int] | None = None
    asked: list[dict[str, Any]] = []  # noqa: RUF012 - shared by every instance, on purpose

    def encoded_values(self) -> frozenset[str]:
        return frozenset({"lts", "average_slope"})

    def paths(self, body: dict[str, Any], waypoints: Any) -> list[dict[str, Any]]:
        self.asked.append(body)
        model = str(body.get("custom_model"))
        on_hills = "average_slope" in model
        lines = [self.hilly if on_hills else self.usual]
        if on_hills and self.strict and "lts ==" in model:
            lines = [self.strict]
        if on_hills and self.second and body.get("algorithm"):
            lines.append(self.second)
        north = 39.001 if on_hills else 39.0
        middle = [-94.595, north]
        return [
            {
                "points": {"coordinates": [[-94.60, 39.0], middle, [-94.59, 39.0]]},
                "details": {"lts": [[0, 1, a], [1, 2, b]]},
            }
            for a, b in lines
        ]

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        return track, [None] * len(track.points)


@pytest.fixture(autouse=True)
def _fresh_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    fresh = {"usual": (1, 1), "hilly": (1, 1), "strict": None, "second": None, "asked": []}
    for name, value in fresh.items():
        monkeypatch.setattr(_Graph, name, value)


def _profile(hills: float = -1.0, tolerance: int = 2) -> PreferenceProfile:
    stated = state_entry(load_defaults(), "grade", {"hills": hills})
    return state_entry(stated, "traffic_tolerance", tolerance)


def _checked(profile: PreferenceProfile) -> tuple[CheckedHills, DrawnWith, Any]:
    drawn = with_hills(drawn_with(profile), profile, _Graph())
    return CheckedHills(_Graph(), drawn, profile), drawn, costing(drawn, profile)


def _went_on_hills(route: Route) -> bool:
    return max(p.lat for p in route.points) > 39.0005


@pytest.mark.parametrize("hills", [-1.0, 1.0])
@pytest.mark.parametrize(
    ("usual", "hilly", "tolerance", "kept"),
    [
        ((1, 1), (1, 2), 2, True),
        ((1, 1), (1, 3), 2, False),
        ((1, 1), (1, 3), 3, True),
        ((1, 1), (1, 4), 3, False),
        # No longer above the tolerance, and one half of it is now a highway.
        ((3, 3), (3, 4), 2, False),
        ((4, 4), (1, 4), 2, True),
        ((1, 1), (1, 2), 1, False),
    ],
)
def test_a_line_drawn_on_hills_has_no_more_traffic_than_the_one_without(
    monkeypatch: pytest.MonkeyPatch,
    hills: float,
    usual: tuple[int, int],
    hilly: tuple[int, int],
    tolerance: int,
    kept: bool,
) -> None:
    monkeypatch.setattr(_Graph, "usual", usual)
    monkeypatch.setattr(_Graph, "hilly", hilly)
    checked, drawn, model = _checked(_profile(hills, tolerance))

    assert _went_on_hills(checked.route(ENDS, custom_model=model)) is kept
    settled = checked.settled(drawn)
    assert settled.hills == ("routed" if kept else "busier-roads")
    assert ("scored but not routed: it put the line on" in settled.text) is not kept
    assert ("; routed on your hills preference" in settled.text) is kept


def test_a_busier_line_is_asked_for_again_with_busy_roads_held_dear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checked, drawn, model = _checked(_profile())
    checked.route(ENDS, custom_model=model)
    assert len(_Graph.asked) == 2, "a line that is no busier needs no third request"

    monkeypatch.setattr(_Graph, "hilly", (1, 4))
    monkeypatch.setattr(_Graph, "strict", (1, 2))
    assert _went_on_hills(checked.route(ENDS, custom_model=model))
    assert checked.settled(drawn) == drawn and len(_Graph.asked) == 5

    # That way round is 3% longer, which is more than this runner will go.
    checked, drawn, model = _checked(state_entry(_profile(), "detour_tolerance_pct", 1))
    assert not _went_on_hills(checked.route(ENDS, custom_model=model))
    assert "a calmer way was 3% longer" in checked.settled(drawn).text


def test_a_request_with_no_hills_in_it_is_asked_once_and_as_it_came() -> None:
    checked, _, _ = _checked(_profile())
    checked.route(ENDS)
    assert len(_Graph.asked) == 1 and _Graph.asked[0]["details"] == ["osm_way_id"]


def test_alternatives_and_detours_are_held_to_the_same_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    line = Route(id="r", points=normalize([(39.0, -94.60 + i * 0.001, None) for i in range(11)]))
    monkeypatch.setattr(_Graph, "second", (1, 4))
    checked, _, model = _checked(_profile())
    found = checked.alternatives(line, None, k=2, custom_model=model)
    assert [r.id for r in found] == ["alt-0"] and _went_on_hills(found[0])

    monkeypatch.setattr(_Graph, "hilly", (1, 4))
    for around in (None, (400.0, 500.0)):
        found = checked.alternatives(line, around, k=2, custom_model=model)
        assert found and not any(_went_on_hills(r) for r in found)
        assert checked.held
    assert "detour" in str(_Graph.asked[-1]["custom_model"]["areas"])


@pytest.fixture
def surfaces(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Every surface routes on the stand-in, for a runner who avoids hills."""
    monkeypatch.setattr("longrun.core.routing.graphhopper.GraphHopperRouter", _Graph)
    monkeypatch.setattr("longrun.cli.plan.GraphHopperRouter", _Graph, raising=False)
    monkeypatch.setenv("LONGRUN_FIXTURES", str(tmp_path / "empty"))
    monkeypatch.setattr(_Graph, "hilly", (1, 4))
    path = Path(os.environ["LONGRUN_PROFILE_PATH"])
    save_profile(_profile(), path)
    return tmp_path


def _plan(tmp_path: Path, *more: str) -> Plan:
    args = ["plan", "--from", "39.0,-94.60", "--to", "39.0,-94.59", "--date", "2026-09-15"]
    where = ["--fixtures", str(tmp_path / "empty"), "--cache", str(tmp_path / "c.sqlite")]
    out = tmp_path / "out"
    result = CliRunner().invoke(app, [*args, *where, "--out", str(out), *more])
    assert result.exit_code == 0, result.output
    assert "not routed: it put the line on" in (out / "sheet.md").read_text(encoding="utf-8")
    return Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))


def test_a_plan_falls_back_and_its_sheet_says_so(surfaces: Path) -> None:
    plan = _plan(surfaces, "--rounds", "0")
    assert not _went_on_hills(plan.route)
    assert plan.manifest.drawn_with is not None
    assert plan.manifest.drawn_with.hills == "busier-roads"
    assert plan.manifest.drawn_with.text.count("hills preference") == 1


def test_a_redraw_is_checked_again(surfaces: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The line was good on hills. The one its new waypoint asks for is not."""
    from longrun.core.plan.edits import carrier, redraw

    monkeypatch.setattr(_Graph, "hilly", (1, 1))
    out = surfaces / "out"
    args = ["plan", "--from", "39.0,-94.60", "--to", "39.0,-94.59", "--date", "2026-09-15"]
    where = ["--fixtures", str(surfaces / "empty"), "--cache", str(surfaces / "c.sqlite")]
    drew = CliRunner().invoke(app, [*args, *where, "--rounds", "0", "--out", str(out)])
    assert drew.exit_code == 0, drew.output
    stored = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    assert _went_on_hills(stored.route) and stored.manifest.drawn_with is not None
    assert _went_on_hills(redraw(carrier(stored), _Graph()))

    monkeypatch.setattr(_Graph, "hilly", (1, 4))
    again = ["edit", "reroute", str(out / "plan.json"), "--out", str(surfaces / "again.json")]
    fresh = ["--fixtures", str(surfaces / "empty"), "--cache", str(surfaces / "d.sqlite")]
    result = CliRunner().invoke(app, [*again, *fresh])
    assert result.exit_code == 0, result.output
    redrawn = Plan.model_validate_json((surfaces / "again.json").read_text(encoding="utf-8"))
    assert not _went_on_hills(redrawn.route) and redrawn.manifest.drawn_with is not None
    assert redrawn.manifest.drawn_with.hills == "busier-roads"


@pytest.mark.parametrize("door", ["shell", "http"])
def test_a_redraw_after_a_fallback_tries_hills_again(
    surfaces: Path, monkeypatch: pytest.MonkeyPatch, door: str
) -> None:
    """The first line was busier on hills. The next is not, and the old reason goes with it."""
    from longrun.api.app import _reroute

    stored = _plan(surfaces, "--rounds", "0")
    path = surfaces / "out" / "plan.json"
    monkeypatch.setattr(_Graph, "hilly", (1, 1))
    if door == "shell":
        where = ["--fixtures", str(surfaces / "empty"), "--cache", str(surfaces / "d.sqlite")]
        result = CliRunner().invoke(app, ["edit", "reroute", str(path), *where])
        assert result.exit_code == 0, result.output
    else:
        monkeypatch.setenv("LONGRUN_CACHE_DIR", str(surfaces / "cache"))
        _reroute(path, stored.id, None, lambda *said: None)

    redrawn = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    assert _went_on_hills(redrawn.route) and redrawn.manifest.drawn_with is not None
    assert redrawn.manifest.drawn_with.hills == "routed"
    assert "not routed" not in redrawn.manifest.drawn_with.text
    assert redrawn.manifest.drawn_with.text.count("hills preference") == 1


def test_the_http_plan_and_the_chat_tool_fall_back_too(surfaces: Path) -> None:
    from longrun.api.app import PlanSubmission, _run_plan

    submission = PlanSubmission(
        start="39.0,-94.60", end="39.0,-94.59", date=date(2026, 9, 15), rounds=0
    )
    _run_plan(submission, surfaces / "plans", lambda *said: None)
    stored = next((surfaces / "plans").rglob("plan.json"))
    plan = Plan.model_validate_json(stored.read_text(encoding="utf-8"))
    assert plan.manifest.drawn_with is not None
    assert plan.manifest.drawn_with.hills == "busier-roads"

    pytest.importorskip("mcp.server.mcpserver", reason="the `tools` extra is not installed")
    from longrun.tools.server import build_server

    tool = next(t for t in build_server()._tool_manager.list_tools() if t.name == "route")
    answer = tool.fn(points=[[39.0, -94.60], [39.0, -94.59]])
    assert "not routed: it put the line on" in answer["drawn_with"]


def test_a_detour_drawn_without_hills_is_on_the_sheet() -> None:
    from longrun.agent.loop import _propose, _Search, _Span, _Stretch
    from longrun.core.models.measurement import Tier
    from longrun.core.models.request import PlanRequest
    from longrun.core.models.routing import RoutingPolicy
    from longrun.core.plan.scratchpad import Scratchpad

    checked, _, model = _checked(_profile())
    line = checked.route(ENDS, custom_model=model)
    request = PlanRequest(mode="repair", date=date(2026, 9, 15))
    pad = Scratchpad(plan_id="p", request=request, route=line)
    pad.policy = RoutingPolicy(custom_model=dict(model))
    # The way round this graph has joins the ends, so the pins are the ends.
    span = _Span(100.0, 800.0)
    stretch = _Stretch("s1", "surface", True, Tier.COMFORT, [span])
    search = _Search(1.0, line.length_m)
    _propose(pad, checked, stretch, search)
    assert not pad.manifest.degradation

    _Graph.hilly = (1, 4)
    assert _propose(pad, checked, stretch, search)
    assert "km 0.1 was drawn without your hills" in pad.manifest.degradation[0]


def test_a_line_of_an_asked_for_length_is_checked_too(surfaces: Path) -> None:
    """It is drawn by another request than a plain line is, and that one was not checked."""
    plan = _plan(surfaces, "--rounds", "0", "--target-km", "0.87")
    assert not _went_on_hills(plan.route)
    assert plan.manifest.drawn_with is not None
    assert plan.manifest.drawn_with.hills == "busier-roads"


def test_the_reason_kept_is_the_kept_line_s_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """A search draws many lines and keeps one: what the last one ran into is not its story."""
    from longrun.agent import loop
    from longrun.core.models.request import PlanRequest
    from longrun.core.models.routing import RoutingPolicy
    from longrun.core.plan.scratchpad import Scratchpad
    from longrun.core.routing import shape

    checked, _, model = _checked(_profile())

    def search(draw: Any, waypoints: Any, *_: Any) -> shape.Shaped:
        kept, _stress = draw(waypoints)
        monkeypatch.setattr(_Graph, "hilly", (1, 4))
        draw(waypoints)
        assert checked.held is not None
        return shape.Shaped(kept)

    monkeypatch.setattr(shape, "shape_to_distance", search)
    request = PlanRequest(
        mode="generate",
        date=date(2026, 9, 15),
        start=ENDS[0],
        end=ENDS[1],
        target_distance_km=0.9,
    )
    pad = Scratchpad(plan_id="p", request=request)
    pad.policy = RoutingPolicy(custom_model=dict(model))
    line, _notes = loop._shaped(request, checked, pad, ENDS, None)
    assert _went_on_hills(line)
    assert checked.held is None


def test_a_wrapped_router_can_do_all_the_one_inside_can(tmp_path: Path) -> None:
    """Callers look for turns and driving times and go without where a router has none."""
    from longrun.core.data.cache import SqliteCache
    from longrun.core.models.context import Budget
    from longrun.core.plan.cues import CueSource
    from longrun.core.routing.cached import CachedRouter

    with SqliteCache(tmp_path / "c.sqlite") as cache:
        inner = CachedRouter(_Graph(), cache, Budget(), graph="g")
        checked = CheckedHills(inner, drawn_with(None), None)
        can = {n for n in dir(CachedRouter) if not n.startswith("_") and n != "inner_paths"}
        assert {n for n in can if not hasattr(checked, n)} == set()
        assert isinstance(checked, CueSource)
    assert not hasattr(CheckedHills(object(), drawn_with(None), None), "drive_legs")


@pytest.mark.parametrize(("hilly", "offered"), [((1, 1), True), ((1, 4), False)])
def test_other_ways_past_a_stretch_are_asked_for_as_a_redraw_asks(
    surfaces: Path, monkeypatch: pytest.MonkeyPatch, hilly: tuple[int, int], offered: bool
) -> None:
    """The plan fell back. Hills are tried again here too, and still never buy traffic."""
    from longrun.alternatives import lines_past
    from longrun.core.data.cache import SqliteCache
    from longrun.core.models.context import Budget
    from longrun.core.routing.cached import CachedRouter

    stored = _plan(surfaces, "--rounds", "0")
    monkeypatch.setattr(_Graph, "hilly", hilly)
    with SqliteCache(surfaces / "d.sqlite") as cache:
        router = CachedRouter(_Graph(), cache, Budget(), graph="g")
        lines = lines_past(stored, 300.0, 500.0, router)
    assert lines
    assert any(max(lat for lat, _ in line.points) > 39.0005 for line in lines) is offered
