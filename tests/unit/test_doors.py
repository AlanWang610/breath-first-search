"""Every door to a plan keeps the same promises.

A plan is made, redrawn, refreshed and offered other lines from a shell, a page, a chat and an
agent's tools. Each of the promises was once kept by some of these doors and not by others:

* it is made with the profile the runner has now, what they said after earlier runs included
  (`profile_in_use`, ADR 0095);
* a line drawn for it stays off the streets it names, looked up again (ADR 0090);
* a flag whose source did not answer this time stays (ADR 0092);
* a line that is less checked than the one before it says so, and is no better for it (ADR 0090);
* a stretch that may be on a way closed to runners or on the one beside it is said, and never
  passes (ADR 0096);
* a place looked up by name is said to have been, with what it was taken for, and the geocoder is
  credited (ADR 0135);
* a line somebody brought is taken off what they ask to avoid, by name or by area (ADR 0134).

A new door goes in the table here.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Point, shape
from typer.testing import CliRunner

from longrun.cli.main import app as cli
from longrun.core.geo.gpx import densify, gpx_write, normalize
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, Tier
from longrun.core.models.plan import Plan
from longrun.core.plan.avoided import through_areas
from longrun.core.plan.unverified import unverified_in
from longrun.core.preferences import remarks
from longrun.core.routing.base import NoRouteError
from longrun.tools.base import ToolSettings
from longrun.tools.server import build_server

fastapi = pytest.importorskip("fastapi", reason="the api extra is not installed")
from fastapi.testclient import TestClient  # noqa: E402

from longrun.api.app import create_app  # noqa: E402
from longrun.jobs.runner import JobRunner, JobStore  # noqa: E402

LAT, LON, STEP, POINTS = 37.7749, -122.4194, 0.00114, 21
ENDS = [LatLon(lat=LAT, lon=LON), LatLon(lat=LAT, lon=LON + STEP * (POINTS - 1))]
DAY = "2026-03-15"
#: A mark only `profile_in_use` puts on a profile here, as feedback after a run would.
SAID = date(2001, 2, 3)
SHUT = "closure_on_route"
#: Where a line drawn again leaves the one there was: far from the closed segment.
FAR = (LON + 13 * STEP, LON + 17 * STEP)


class _Router:
    """A straight line, and one beside it for each other way; remembers what it was to avoid."""

    name = "stub"
    asked: list[list[dict[str, Any]]] = []
    #: How far aside its other way is, in degrees.
    aside = 0.002

    def __init__(self, url: str = "", *_: Any, **__: Any) -> None:
        self.url = url

    def encoded_values(self) -> frozenset[str]:
        return frozenset()

    def route(self, waypoints: list[LatLon], **asked: Any) -> Route:
        self.asked.append(asked.get("avoid_polygons") or [])
        line = densify(normalize([(p.lat, p.lon, None) for p in waypoints]), 50)
        moved = [(p.lat + (0.002 if FAR[0] <= p.lon <= FAR[1] else 0.0), p.lon, None) for p in line]
        return Route(id="drawn", points=normalize(moved), source="generated")

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **asked: Any) -> list[Route]:
        self.asked.append(asked.get("avoid_polygons") or [])
        last = len(gpx.points) - 1
        beside = [
            (p.lat + (self.aside if last // 5 <= i <= last - last // 5 else 0.0), p.lon, None)
            for i, p in enumerate(gpx.points)
        ]
        return [Route(id="beside", points=normalize(beside), source="generated")]

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        return track, [None] * len(track.points)

    def match_cues(self, track: Route) -> Any:
        raise NoRouteError(ENDS[0], ENDS[1])


@dataclass
class House:
    """A machine with one street on its map, one plan, and every door to it."""

    root: Path
    client: Any
    jobs: JobRunner

    @property
    def path(self) -> Path:
        return self.root / "plans" / "one" / "plan.json"

    def plan(self) -> Plan:
        return Plan.model_validate_json(self.path.read_text(encoding="utf-8"))

    def shell(self, *args: str) -> str:
        # `chat` takes its map from the settings, as the tools do; the others are told it.
        told = () if args[0] == "chat" else ("--fixtures", str(self.root))
        ran = CliRunner().invoke(cli, [*args, *told])
        assert ran.exit_code == 0, ran.output or ran.exception
        return ran.output

    def post(self, path: str, body: dict[str, Any]) -> str:
        answered = self.client.post(path, json=body)
        assert answered.status_code == 202, answered.text
        job = answered.json()["job_id"]
        pad = self.jobs.wait(job, timeout=120)
        assert pad.status == "complete", [e.message for e in self.jobs.events(job)]
        return str(pad.plan_id)

    def tool(self, name: str, **args: Any) -> dict[str, Any]:
        settings = ToolSettings.from_env()
        answer = build_server(settings)._tool_manager.get_tool(name).fn(**args)
        assert answer.get("checked", True), answer
        return dict(answer)


@pytest.fixture(scope="module")
def stored(tmp_path_factory: pytest.TempPathFactory) -> str:
    """A plan along Main Street that was to stay off it, with a closure a city's feed gave."""
    from datetime import datetime

    from longrun.core.data.cache import SqliteCache
    from longrun.core.data.file_store import FileLayerStore, FileRasterStore
    from longrun.core.models.context import Budget, FrozenClock, ScorerContext
    from longrun.core.models.coverage import CoverageManifest
    from longrun.core.models.plan import Manifest
    from longrun.core.models.request import PlanRequest
    from longrun.core.plan.pipeline import build_plan, score_once
    from longrun.core.preferences.store import load_defaults

    at = datetime.fromisoformat(f"{DAY}T07:30")
    line = Route(
        id="one", points=normalize([(LAT, LON + i * STEP, 100.0 + i) for i in range(POINTS)])
    )
    request = PlanRequest(
        mode="generate",
        date=at.date(),
        start_time=at.time(),
        start=ENDS[0],
        end=ENDS[1],
        avoid_names=["Main Street"],
    )
    nothing = tmp_path_factory.mktemp("nothing")
    ctx = ScorerContext(
        layers=FileLayerStore(nothing),
        rasters=FileRasterStore(nothing),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(at),
        coverage=CoverageManifest(),
        profile=load_defaults(),
        budget=Budget(),
    )
    scored = score_once(line, request, ctx, start_at=at)
    shut = Flag(
        scorer="closures",
        segment_id=scored.segments[3].id,
        kind=FlagKind.HARD,
        tier=Tier.SAFETY,
        severity=1.0,
        reason_code=SHUT,
        detail="the bridge is out",
        ground_m=((scored.segments[3].cum_start_m, scored.segments[3].cum_end_m),),
    )
    heard = CoverageEntry(source="the city", kind="closures", checked=True)
    scored.results[:] = [
        ScorerResult(name="closures", flags=[shut], coverage=[heard]) if r.name == "closures" else r
        for r in scored.results
    ]
    plan = build_plan(
        scored, request, profile=load_defaults(), coverage=scored.coverage, manifest=Manifest()
    )
    return plan.model_dump_json(indent=2)


@pytest.fixture
def house(stored: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[House]:
    corners = [(LON + i * STEP, LAT) for i in range(POINTS)]
    blocks = [LineString(pair) for pair in zip(corners, corners[1:], strict=False)]
    street = {
        "name": ["Main Street"] * len(blocks),
        "ref": [None] * len(blocks),
        "highway": ["primary"] * len(blocks),
    }
    gpd.GeoDataFrame(street, geometry=blocks, crs="EPSG:4326").to_file(
        tmp_path / "ways.gpkg", driver="GPKG"
    )
    monkeypatch.setenv("LONGRUN_FIXTURES", str(tmp_path))
    monkeypatch.setenv("LONGRUN_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LONGRUN_GRAPHHOPPER_URL_BAYAREA", "http://router.test:8989")
    monkeypatch.setattr("longrun.core.routing.graphhopper.GraphHopperRouter", _Router)
    monkeypatch.setattr("longrun.core.routing.cached.CachedRouter", lambda inner, *_, **__: inner)
    monkeypatch.setattr("longrun.planning._answers", lambda _url: True)
    monkeypatch.setattr(_Router, "asked", [])

    infer = remarks.infer

    def said(profile: Any, kept: Any) -> Any:
        found = infer(profile, kept)
        marked = found.profile.traffic_tolerance.model_copy(update={"updated": SAID})
        return replace(
            found, profile=found.profile.model_copy(update={"traffic_tolerance": marked})
        )

    monkeypatch.setattr(remarks, "infer", said)
    plans = tmp_path / "plans"
    (plans / "one").mkdir(parents=True)
    (plans / "one" / "plan.json").write_text(stored, encoding="utf-8")
    jobs = JobRunner(JobStore(plans / "jobs"))
    with TestClient(create_app(jobs, plans_dir=plans)) as client:
        yield House(tmp_path, client, jobs)
    jobs.shutdown()


def _kept_off(asked: list[list[dict[str, Any]]]) -> bool:
    """Whether the first line, and every line but the one that prices the avoid, was kept off."""
    named = [any((a["properties"] or {}).get("asked") for a in areas) for areas in asked]
    return bool(named) and named[0] and named.count(False) <= 1


def _beside(house: House) -> list[tuple[float, float]]:
    points = house.plan().route.points[8:12]
    return [(p.lat + (0.002 if 0 < i < 3 else 0.0), p.lon) for i, p in enumerate(points)]


def _choose_from_shell(house: House) -> None:
    line = house.root / "beside.gpx"
    gpx_write(
        Route(id="b", points=normalize([(lat, lon, None) for lat, lon in _beside(house)])), line
    )
    house.shell("edit", "choose", str(house.path), "--from-m", "800", "--to-m", "1100",
                "--alternative", str(line))  # fmt: skip


SHELL = "http://router.test:8989"
#: The stretch another way is asked for, clear of the closed segment.
STRETCH = {"start_m": 800, "end_m": 1100}

#: Doors that draw a stored plan again.
REDRAWS: dict[str, Callable[[House], Any]] = {
    "shell: edit reroute": lambda h: h.shell("edit", "reroute", str(h.path), "--router", SHELL),
    "shell: chat, redraw it": lambda h: h.shell("chat", str(h.path), "redraw it", "--yes"),
    "page: reroute": lambda h: h.post("/api/plans/one/reroute", {}),
    "page: a chat button": lambda h: h.post(
        "/api/plans/one/actions", {"operation": "reroute", "summary": ""}
    ),
    "tool: edit_plan reroute": lambda h: h.tool(
        "edit_plan", plan_path=str(h.path), operation="reroute"
    ),
    "tool: edit_plan via": lambda h: h.tool(
        "edit_plan", plan_path=str(h.path), operation="via", place=f"{LAT},{LON + 10 * STEP}"
    ),
}

#: Doors that score a stored plan again on the line it has, or with one stretch of it replaced.
RESCORES: dict[str, Callable[[House], Any]] = {
    "shell: refresh": lambda h: h.shell("refresh", str(h.path), "--date", DAY),
    "shell: edit choose": _choose_from_shell,
    "page: refresh": lambda h: h.post("/api/plans/one/refresh", {"date": DAY, "every": True}),
    "page: start": lambda h: h.post("/api/plans/one/start", {"at": "09:30"}),
    "page: choose": lambda h: h.post(
        "/api/plans/one/choose", {**STRETCH, "alternative": [f"{a},{b}" for a, b in _beside(h)]}
    ),
    "tool: refresh_plan": lambda h: h.tool("refresh_plan", plan_path=str(h.path), write=True),
    "tool: edit_plan refresh": lambda h: h.tool(
        "edit_plan", plan_path=str(h.path), operation="refresh"
    ),
    "tool: edit_plan choose": lambda h: h.tool(
        "edit_plan", plan_path=str(h.path), operation="choose", points=_beside(h), **STRETCH
    ),
}

#: Doors that offer other lines for a stored plan, and change nothing.
OFFERS: dict[str, Callable[[House], Any]] = {
    "shell: edit alternatives": lambda h: h.shell(
        "edit", "alternatives", str(h.path), "--from-m", "800", "--to-m", "1100"
    ),
    "shell: chat, use B": lambda h: h.shell("chat", str(h.path), "use B for segment 8"),
    "page: find other ways": lambda h: h.post("/api/plans/one/alternatives", STRETCH),
    "page: a chat message": lambda h: h.client.post(
        "/api/plans/one/messages", json={"text": "use B for segment 8"}
    ).raise_for_status(),
    "tool: plan_alternatives": lambda h: h.tool(
        "plan_alternatives", plan_path=str(h.path), **STRETCH
    ),
    "tool: read_reply": lambda h: h.tool(
        "read_reply", plan_path=str(h.path), message="use B for segment 8"
    ),
    "tool: alternatives": lambda h: h.tool("alternatives", gpx_path=str(h.path), **STRETCH),
}


def _made(house: House, *args: str) -> Plan:
    house.shell(*args, "--date", DAY, "--avoid-name", "Main Street", "--rounds", "0",
                "--out", str(house.root / "new"))  # fmt: skip
    return Plan.model_validate_json((house.root / "new" / "plan.json").read_text(encoding="utf-8"))


def _line(house: House) -> str:
    path = house.root / "line.gpx"
    gpx_write(house.plan().route, path)
    return str(path)


def _made_by_tool(house: House, name: str, **args: Any) -> Plan:
    out = house.root / "new"
    house.tool(name, date=DAY, out_dir=str(out), avoid_names=["Main Street"], rounds=0, **args)
    return Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))


def _made_on_the_page(house: House) -> Plan:
    body = {"start": FROM, "end": TO, "date": DAY, "avoid_names": ["Main Street"], "rounds": 0}
    name = house.post("/api/plans", body)
    return Plan.model_validate(house.client.get(f"/api/plans/{name}").json())


FROM, TO = (f"{p.lat},{p.lon}" for p in ENDS)

#: Doors that make a plan. A repair has its line, and draws only for what it finds on it.
MAKES: dict[str, Callable[[House], Plan]] = {
    "shell: plan": lambda h: _made(h, "plan", "--from", FROM, "--to", TO),
    "shell: repair": lambda h: _made(h, "repair", _line(h)),
    "page: plan": _made_on_the_page,
    "tool: plan": lambda h: _made_by_tool(h, "plan", start=FROM, end=TO),
    "tool: repair": lambda h: _made_by_tool(h, "repair", gpx_path=_line(h)),
}


@pytest.mark.parametrize("door", MAKES)
def test_a_plan_is_made_with_the_profile_in_use_and_off_the_streets_it_names(
    house: House, door: str
) -> None:
    plan = MAKES[door](house)
    assert plan.profile.traffic_tolerance.updated == SAID
    assert plan.request.avoid_names == ["Main Street"]
    if "repair" not in door:
        assert _kept_off(_Router.asked), _Router.asked
    assert any("avoid 'Main Street': closed" in note for note in plan.manifest.degradation)
    assert any("run along Main Street, which you asked" in w for w in plan.warnings)


def _repaired(house: House, door: str, by: str) -> Plan:
    """The plan of a line along Main Street that is to stay off it, or off an area across it."""
    out, line = house.root / "new", _line(house)
    west, east, low, high = LON + 8 * STEP, LON + 11 * STEP, LAT - 0.0003, LAT + 0.0003
    ring = [[west, low], [east, low], [east, high], [west, high], [west, low]]
    area = {"type": "Polygon", "coordinates": [ring]}
    if door == "tool":
        asked = {"avoid_names": ["Main Street"]} if by == "name" else {"avoid_polygons": [area]}
        house.tool("repair", gpx_path=line, date=DAY, out_dir=str(out), **asked)
    else:
        path = house.root / "area.json"
        path.write_text(json.dumps(area), encoding="utf-8")
        args = ["--avoid-name", "Main Street"] if by == "name" else ["--avoid-polygon", str(path)]
        house.shell("repair", line, "--date", DAY, "--out", str(out), *args)
    return Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("by", ["name", "area"])
@pytest.mark.parametrize("door", ["shell", "tool"])
def test_a_repair_takes_the_line_off_what_it_is_to_avoid(
    house: House, monkeypatch: pytest.MonkeyPatch, door: str, by: str
) -> None:
    monkeypatch.setattr(_Router, "aside", 0.0004)  # the next street, near enough to be no gap
    before = house.plan().route
    plan = _repaired(house, door, by)
    first = plan.attempts[0]
    assert (first.scorer, first.outcome) == ("avoided", "rerouted")
    assert len(plan.request.avoid_polygons) == (by == "area")
    assert plan.verify is not None
    [check] = [c for c in plan.verify.results if c.name == "off_avoided_ground"]
    if by == "area":
        assert check.status == "passed", check
        clear = [p.lat for p in plan.route.points if p.cum_dist_m < 500]
        assert set(clear) == {LAT}, "what is outside it is as it was"
        return
    # The whole street is the run's, its ends as well, and there is no other way to those.
    assert check.status == "failed" and "along Main Street" in check.offenders[0]
    [still] = [w for w in plan.warnings if w.startswith("Still on ground you asked to avoid")]
    assert "none was found" in still
    along = float(check.offenders[0].split(" m ")[0])
    assert along < before.length_m / 2


@pytest.mark.parametrize("door", REDRAWS)
def test_a_redraw_stays_off_the_streets_the_plan_names(house: House, door: str) -> None:
    REDRAWS[door](house)
    assert _kept_off(_Router.asked), _Router.asked
    plan = house.plan()
    assert plan.route.source == "edited"
    assert any("avoid 'Main Street': closed" in note for note in plan.manifest.degradation)


@pytest.mark.parametrize("door", OFFERS)
def test_another_way_offered_stays_off_them_too(house: House, door: str) -> None:
    before = house.path.read_text(encoding="utf-8")
    OFFERS[door](house)
    assert _Router.asked
    assert all(any(a["properties"].get("asked") for a in areas) for areas in _Router.asked)
    assert house.path.read_text(encoding="utf-8") == before, "looking changes nothing"


@pytest.mark.parametrize("door", [*REDRAWS, *RESCORES])
def test_a_closure_whose_feed_did_not_answer_is_still_there(house: House, door: str) -> None:
    (REDRAWS | RESCORES)[door](house)
    plan = house.plan()
    kept = [f for r in plan.results for f in r.flags if f.reason_code == SHUT]
    assert len(kept) == 1 and kept[0].kind is FlagKind.HARD
    assert any(f.reason_code == SHUT for f in plan.residual_flags)
    said = next(r for r in plan.results if r.name == "closures")
    assert not any(e.checked and e.source == "the city" for e in said.coverage) or said.not_renewed


@pytest.mark.parametrize("door", [*REDRAWS, *RESCORES])
def test_a_plan_less_checked_than_it_was_says_so(
    house: House, monkeypatch: pytest.MonkeyPatch, door: str
) -> None:
    """The runner asked for the line or the day, so nothing is refused; `test_evidence` has
    what counts as less."""
    monkeypatch.setattr("longrun.core.plan.refresh.unanswered", lambda _was, _now: ["services"])
    (REDRAWS | RESCORES)[door](house)
    said = [w for w in house.plan().warnings if w.startswith("Less was checked")]
    assert len(said) == 1 and ": services." in said[0]


@pytest.mark.parametrize("door", ["page: find other ways", "tool: plan_alternatives"])
def test_another_way_less_checked_than_the_line_is_not_offered_as_better(
    house: House, monkeypatch: pytest.MonkeyPatch, door: str
) -> None:
    from longrun.core.plan import alternatives

    seen: list[Any] = []
    score = alternatives.score_alternatives

    def scored(*args: Any, **asked: Any) -> Any:
        seen.append(score(*args, **asked))
        return seen[-1]

    monkeypatch.setattr(alternatives, "unanswered", lambda _was, _now: ["lighting"])
    monkeypatch.setattr(alternatives, "score_alternatives", scored)
    OFFERS[door](house)
    assert seen and seen[0].options
    for option in seen[0].options:
        assert "lighting" in option.without and not option.better


@pytest.mark.parametrize("name", ["plan_alternatives", "alternatives"])
def test_a_street_is_not_opened_in_the_middle_of_a_run_for_another_way_past_it(
    house: House, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """A run has to have a line, and a second one past part of it does not (`open_if_shut`)."""
    middle = Point(LON + 9.5 * STEP, LAT)
    beside = _Router.alternatives

    def shut(self: _Router, gpx: Route, *args: Any, **asked: Any) -> list[Route]:
        found = beside(self, gpx, *args, **asked)
        closed = any(
            shape(a["geometry"]).covers(middle)
            for a in self.asked[-1]
            if a["properties"].get("asked") and "multiply_by" not in a["properties"]
        )
        return [] if closed else found

    monkeypatch.setattr(_Router, "alternatives", shut)
    plan = {"plan_alternatives": "plan_path", "alternatives": "gpx_path"}[name]
    tool = build_server(ToolSettings.from_env())._tool_manager.get_tool(name).fn
    answer = tool(**{plan: str(house.path)}, **STRETCH)
    assert len(_Router.asked) > 1, "it was tried with the street open near the ends"
    assert not (answer.get("options") or answer.get("candidates")), answer


def test_no_way_past_a_closure_is_better_while_its_feed_is_silent(house: House) -> None:
    found = house.tool("plan_alternatives", plan_path=str(house.path), start_m=250, end_m=600)
    assert found["options"], found
    for option in found["options"]:
        assert not option["better"] and "closures" in option["without"]


@pytest.mark.parametrize(
    "door",
    [
        lambda h: h.shell("refresh", str(h.path), "--date", DAY, "--saved-profile"),
        lambda h: h.post("/api/plans/one/refresh", {"date": DAY, "saved_profile": True}),
        lambda h: h.tool(
            "refresh_plan", plan_path=str(h.path), date=DAY, saved_profile=True, write=True
        ),
    ],
    ids=["shell", "page", "tool"],
)
def test_a_refresh_against_the_saved_profile_reads_the_one_in_use(
    house: House, door: Callable[[House], Any]
) -> None:
    door(house)
    assert house.plan().profile.traffic_tolerance.updated == SAID


@pytest.mark.parametrize("door", [door for door in RESCORES if "refresh" in door])
def test_a_refresh_reads_what_the_runner_has_said_since(
    house: House, monkeypatch: pytest.MonkeyPatch, door: str
) -> None:
    """Today's preferences, what their feedback changed among them, with no option for it, and
    with no profile saved beside it."""
    monkeypatch.setenv("LONGRUN_PROFILE_PATH", str(house.root / "profile.yaml"))
    (house.root / remarks.REMARKS_FILE).write_text("remarks: []\n", encoding="utf-8")
    assert house.plan().profile.traffic_tolerance.updated != SAID
    RESCORES[door](house)
    assert house.plan().profile.traffic_tolerance.updated == SAID


#: Doors that score a line somebody supplied: the ones a doubt about it can go missing in.
SUPPLIED: dict[str, Callable[[House], Any]] = {
    **{door: made for door, made in MAKES.items() if "repair" in door},
    **RESCORES,
}


@pytest.mark.parametrize("door", SUPPLIED)
def test_a_line_that_may_be_on_a_closed_way_is_said_to_be_unverified(
    house: House, monkeypatch: pytest.MonkeyPatch, door: str
) -> None:
    """Four blocks of Main Street are private, with a path a foot away that fits as well."""
    corners = [(LON + i * STEP, LAT) for i in range(POINTS)]
    blocks = [LineString(pair) for pair in zip(corners, corners[1:], strict=False)]
    beside = LineString([(lon, lat + 0.000003) for lon, lat in corners])
    private = [16 <= n < 20 for n in range(len(blocks))]
    ways = {
        "way_id": [*range(1, len(blocks) + 1), 99],
        "name": [*["Main Street"] * len(blocks), None],
        "highway": [*["service" if shut else "residential" for shut in private], "footway"],
        "access": [*["private" if shut else None for shut in private], None],
    }
    gpd.GeoDataFrame(ways, geometry=[*blocks, beside], crs="EPSG:4326").to_file(
        house.root / "ways.gpkg", driver="GPKG"
    )

    def match(self: _Router, track: Route) -> tuple[Route, list[int | None]]:
        moved = [(p.lat + 0.000003, p.lon, None) for p in track.points]
        return Route(id="matched", points=normalize(moved), source="generated"), [99] * len(moved)

    monkeypatch.setattr(_Router, "map_match", match)
    plan = MAKES["shell: repair"](house)
    if door in RESCORES:
        house.path.write_text(plan.model_dump_json(), encoding="utf-8")
        RESCORES[door](house)
        assert house.plan() != plan, "the door did something to the plan"
        plan = house.plan()
    elif door != "shell: repair":
        plan = SUPPLIED[door](house)
    said = [w for w in plan.warnings if "Not verified: your line may be on a way closed" in w]
    assert len(said) == 1, plan.warnings
    [doubt] = unverified_in(plan)
    assert doubt.where in said[0]
    assert plan.verify is not None and not plan.verify.passed
    five = next(c for c in plan.verify.results if c.number == 5)
    assert five.undecided and doubt.where in five.detail


def test_the_tools_that_draw_with_no_plan_read_it_too(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.core.routing import custom_model

    seen: list[Any] = []

    class Reached(Exception):
        """The line itself is not what is asked here."""

    def drawn(profile: Any, **asked: Any) -> Any:
        seen.append(profile)
        raise Reached

    monkeypatch.setattr(custom_model, "drawn_with", drawn)
    with pytest.raises(Reached):
        house.tool("route", points=[[p.lat, p.lon] for p in ENDS])
    assert seen and seen[0].traffic_tolerance.updated == SAID


def test_a_name_that_cannot_be_kept_off_changes_nothing(house: House) -> None:
    """ "Avoid Elm Street" is one act: a plan that says it does and does not is worse."""
    before = house.path.read_text(encoding="utf-8")
    settings = ToolSettings.from_env()
    edit = build_server(settings)._tool_manager.get_tool("edit_plan").fn
    refused = edit(plan_path=str(house.path), operation="avoid", place="Elm Street")
    assert refused["checked"] is False and "was not honoured" in refused["reason"]
    assert not _Router.asked and house.path.read_text(encoding="utf-8") == before

    plan = json.loads(before)
    plan["request"]["avoid_names"] = []
    house.path.write_text(json.dumps(plan), encoding="utf-8")
    done = edit(plan_path=str(house.path), operation="avoid", place="Main Street")
    assert done["checked"] and _kept_off(_Router.asked)
    assert house.plan().request.avoid_names == ["Main Street"]


#: Doors a runner says "avoid Main Street" at of a plan that is there.
AVOIDS: dict[str, Callable[[House, str], Any]] = {
    "shell: chat": lambda h, name: h.shell("chat", str(h.path), f"avoid {name}", "--yes"),
    "page: a chat button": lambda h, name: h.post(
        "/api/plans/one/actions", {"operation": "avoid", "place": name, "summary": ""}
    ),
    "tool: edit_plan": lambda h, name: h.tool(
        "edit_plan", plan_path=str(h.path), operation="avoid", place=name
    ),
}


def _brought(house: House, *, area: bool = False) -> Plan:
    """The stored plan as one of the runner's own line, with nothing to stay off, or an area far
    from it that it is clear of."""
    from longrun.core.plan.refresh import checked_for_request

    plan = house.plan()
    ring = [[0, 0], [0.001, 0], [0.001, 0.001], [0, 0]]
    far = {
        "type": "Feature",
        "id": "avoid-0",
        "properties": {},
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }
    asked = plan.request.model_copy(
        update={
            "mode": "repair",
            "start": None,
            "end": None,
            "avoid_names": [],
            "avoid_polygons": [far] if area else [],
        }
    )
    told = [w for w in plan.warnings if "Main Street" not in w]
    plan = plan.model_copy(update={"request": asked, "warnings": told})
    plan = checked_for_request(plan)
    house.path.write_text(plan.model_dump_json(), encoding="utf-8")
    return plan


def _thirteen(plan: Plan) -> Any:
    assert plan.verify is not None
    return next((check for check in plan.verify.results if check.number == 13), None)


@pytest.mark.parametrize("door", AVOIDS)
def test_a_street_to_avoid_is_kept_on_the_runners_own_line_for_its_next_repair(
    house: House, door: str
) -> None:
    was = _brought(house, area=True)
    assert _thirteen(was).status == "passed"
    AVOIDS[door](house, "Main Street")
    kept = house.plan()
    assert kept.request.avoid_names == ["Main Street"] and kept.route == was.route
    assert not _Router.asked, "nothing is repaired until the runner asks for it"
    # Looked for on the line there is, which is along it: the earlier pass was of the area.
    assert (
        _thirteen(kept).status == "failed" and "along Main Street" in _thirteen(kept).offenders[0]
    )
    assert any("run along Main Street, which you asked to avoid" in w for w in kept.warnings)

    out = house.root / "new"
    house.shell("repair", str(house.path), "--rounds", "1", "--out", str(out))
    assert _Router.asked and all(
        any((a["properties"] or {}).get("asked") == "Main Street" for a in areas)
        for areas in _Router.asked
    )


def test_a_street_kept_for_the_next_repair_says_the_line_has_not_moved(house: House) -> None:
    _brought(house)
    said = " ".join(house.shell("chat", str(house.path), "avoid Main Street").split())
    assert "The line is yours, so the next repair takes it off that ground: Repair on" in said
    assert house.plan().request.avoid_names == [], "a message changes nothing"
    done = house.tool(
        "edit_plan", plan_path=str(house.path), operation="avoid", place="Main Street"
    )
    [note] = done["events"]
    assert "The line has not moved: " in note and "longrun repair" in note
    assert "of this route run along Main Street" in note


def test_a_street_that_is_not_there_is_not_kept(house: House) -> None:
    _brought(house)
    before = house.path.read_text(encoding="utf-8")
    edit = build_server(ToolSettings.from_env())._tool_manager.get_tool("edit_plan").fn
    refused = edit(plan_path=str(house.path), operation="avoid", place="Elm Street")
    assert refused["checked"] is False and "no street called Elm Street" in refused["reason"]
    assert house.path.read_text(encoding="utf-8") == before


def test_a_street_to_avoid_is_kept_once_however_it_is_written(house: House) -> None:
    _brought(house)
    AVOIDS["tool: edit_plan"](house, "Main Street")
    edit = build_server(ToolSettings.from_env())._tool_manager.get_tool("edit_plan").fn
    again = edit(plan_path=str(house.path), operation="avoid", place="main st")
    assert again["checked"] is False and "stay off already" in again["reason"], again
    assert house.plan().request.avoid_names == ["Main Street"]


def test_a_place_to_avoid_is_kept_as_its_ground_which_a_repair_goes_round(
    house: House, geocoder: None
) -> None:
    """By its name a repair looks for a street, finds none and moves nothing, and check 13 was
    passed for a line through the middle of it."""
    was = _brought(house)
    # An area the runner has already may be a bare shape.
    ring = [[0, 0], [0.001, 0], [0.001, 0.001], [0, 0]]
    asked = was.request.model_copy(
        update={"avoid_polygons": [{"type": "Polygon", "coordinates": [ring]}]}
    )
    house.path.write_text(was.model_copy(update={"request": asked}).model_dump_json())
    for _ in range(2):  # said twice, it is there once
        AVOIDS["tool: edit_plan"](house, "The Middle")
    kept = house.plan()
    assert kept.route == was.route and not _Router.asked
    assert kept.request.avoid_names == [] and len(kept.request.avoid_polygons) == 2
    assert "in an area to avoid" in _thirteen(kept).offenders[0]
    assert "The Middle, San Francisco" in str(_looked_up(kept))


@pytest.mark.parametrize("door", ["shell", "tool", "stored"])
def test_a_repair_takes_the_line_off_a_place_it_is_to_avoid_by_name(
    house: House, geocoder: None, monkeypatch: pytest.MonkeyPatch, door: str
) -> None:
    """It was looked for among the streets of the line: a run through a park it was to stay out of
    was left there, and check 13 passed it. "stored" is a plan that has the name from before."""
    monkeypatch.setattr(_Router, "aside", 0.0004)
    was, out = _brought(house), house.root / "new"
    if door == "tool":
        house.tool("repair", gpx_path=str(house.path), avoid_names=["The Middle"], out_dir=str(out))
    else:
        if door == "stored":
            asked = was.request.model_copy(update={"avoid_names": ["The Middle"]})
            house.path.write_text(was.model_copy(update={"request": asked}).model_dump_json())
        name = ["--avoid-name", "The Middle"] if door == "shell" else []
        house.shell("repair", str(house.path), "--out", str(out), *name)
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    assert plan.request.avoid_names == []
    [area] = plan.request.avoid_polygons
    assert area["properties"]["asked"] == "The Middle"
    assert plan.attempts[0].scorer == "avoided" and plan.route.points != was.route.points
    # The one street there is here leads through it, and that is told of what is left.
    check, inside = _thirteen(plan), through_areas(plan.route, [area])
    assert (check.status == "passed") is (inside == [])
    assert set(inside) <= set(plan.warnings)


def test_a_place_avoided_by_name_goes_on_being_called_by_it_and_goes_with_the_names(
    house: House, geocoder: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kept as its ground it was an area with no name in a second repair, and `--forget
    avoid_names` left it there without a word (#320)."""
    monkeypatch.setattr(_Router, "aside", 0.0004)
    _brought(house, area=True)
    drawn = house.plan().request.avoid_polygons
    said = "avoid 'The Middle': closed whole"

    def repaired(name: str, *more: str) -> Plan:
        out = house.root / name
        house.shell("repair", str(house.path), "--out", str(out), "--rounds", "0", *more)
        house.path.write_text((out / "plan.json").read_text(encoding="utf-8"))
        return house.plan()

    first = repaired("one", "--avoid-name", "The Middle")
    again = repaired("two")
    for plan in (first, again):
        assert [n for n in plan.manifest.degradation if n.startswith(said)], plan.manifest
        assert "The Middle" in _thirteen(plan).offenders[0]
        assert any("an area you asked to avoid (The Middle" in w for w in plan.warnings)
    for key, left in (("avoid_polygons", ["The Middle"]), ("avoid_names", [None])):
        house.path.write_text(again.model_dump_json())
        areas = repaired(key, "--forget", key).request.avoid_polygons
        assert [(a.get("properties") or {}).get("asked") for a in areas] == left, (key, drawn)


def test_a_place_asked_for_again_in_other_letters_is_no_error(house: House, geocoder: None) -> None:
    """The same ground under another spelling was refused, with the note that it was closed."""
    for name in ("The Middle", "the middle"):
        AVOIDS["tool: edit_plan"](house, name)
        [area] = house.plan().request.avoid_polygons
        assert area["properties"]["asked"] == "The Middle"


def test_a_name_no_one_has_looked_for_is_not_passed_by_an_earlier_check(house: House) -> None:
    """An edit of the request reads no map. The pass that was there is of what was asked then."""
    from longrun.agent.edits import edit_request, with_request
    from longrun.core.plan.edits import lock_range

    def ask(*names: str) -> Any:
        def change(plan: Plan) -> tuple[Plan, str]:
            return with_request(plan, avoid_names=list(names)), "asked"

        return _thirteen(edit_request(house.path, change, print))

    def lock() -> Any:
        def change(plan: Plan) -> tuple[Plan, str]:
            return with_request(plan, locked=lock_range([], 0.0, 100.0)), "locked"

        return _thirteen(edit_request(house.path, change, print))

    _brought(house, area=True)
    assert lock().status == "passed"
    unread = "nobody has looked for Main Street on this line"
    # The second edit changes nothing about the name, and may not pass it either.
    for check in (ask("Main Street"), lock()):
        assert (check.status, check.detail) == ("skipped", unread)
    # Looked for, it is answered; and that answer is of no other name.
    house.tool("refresh_plan", plan_path=str(house.path), write=True)
    assert _thirteen(house.plan()).status == "failed"

    _brought(house)
    AVOIDS["tool: edit_plan"](house, "Main Street")
    plan = house.plan()
    assert plan.verify is not None
    clear = _thirteen(plan).model_copy(update={"status": "passed", "offenders": []})
    rest = [check for check in plan.verify.results if check.number != 13]
    verify = plan.verify.model_copy(update={"results": [*rest, clear]})
    house.path.write_text(plan.model_copy(update={"verify": verify}).model_dump_json())
    assert lock().status == "passed", "it was looked for, and the line has not moved"
    check = ask("Main Street", "Elm Street")
    assert (check.status, check.detail) == (
        "skipped",
        "nobody has looked for Elm Street on this line",
    )


def test_the_lines_past_a_stretch_are_scored_in_one_context_with_a_clock_each(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With one context each, Portland's timetable was read again for every line, and four lines
    past a stretch of a 21 km plan took 53 s where they now take 23."""
    from longrun.core.plan import alternatives

    #: The budget each line was scored under, and how long it had been running by then.
    under: list[tuple[Any, float]] = []
    one_pass = alternatives._pass

    def passing(stored: Any, route: Any, context: Any, router: Any) -> Any:
        with context(route) as ctx:
            under.append((ctx.budget, ctx.budget.elapsed_s))
            ctx.budget.started_at -= 10_000
        return one_pass(stored, route, context, router)

    monkeypatch.setattr(alternatives, "_pass", passing)
    OFFERS["tool: plan_alternatives"](house)
    assert len(under) >= 2 and all(budget is under[0][0] for budget, _ in under)
    assert max(ran for _, ran in under) < 1_000, "one line used up the next one's time"


# --- places by name (ADR 0135) ---------------------------------------------------------

#: What the geocoder has, by name: a place's title and where it is.
PLACES = {
    "the start": [("The Start, San Francisco", ENDS[0])],
    "the finish": [
        ("The Finish, Ohio", LatLon(lat=40.0, lon=-83.0)),
        ("The Finish, San Francisco", ENDS[1]),
    ],
    "the middle": [("The Middle, San Francisco", LatLon(lat=LAT, lon=LON + 10 * STEP))],
}
FOUND = (
    "'The Start' is The Start, San Francisco; "
    "'The Finish' is The Finish, San Francisco, chosen from 2 matches"
)


@pytest.fixture
def geocoder(monkeypatch: pytest.MonkeyPatch) -> None:
    def answered(args: Any, contact: str) -> list[dict[str, Any]]:
        return [
            {"display_name": name, "lat": str(at.lat), "lon": str(at.lon)}
            for name, at in PLACES.get(args["q"], [])
        ]

    monkeypatch.setenv("LONGRUN_NOMINATIM_USER_AGENT", "a test")
    monkeypatch.setattr("longrun.core.data.geocode._get", answered)


def _looked_up(plan: Plan) -> list[tuple[bool, str | None]]:
    from longrun.core.data.geocode import lookups_in

    return [(entry.checked, entry.reason) for entry in lookups_in(plan.coverage)]


def _made_by_name(house: House, door: str) -> Plan:
    out = house.root / "new"
    quarry = "Nowhere Quarry"
    asked = {"date": DAY, "avoid_names": [quarry], "rounds": 0}
    if door == "page":
        name = house.post("/api/plans", {"start": "The Start", "end": "The Finish", **asked})
        return Plan.model_validate(house.client.get(f"/api/plans/{name}").json())
    if door == "tool":
        house.tool("plan", start="The Start", end="The Finish", out_dir=str(out), **asked)
    else:
        house.shell("plan", "--from", "The Start", "--to", "The Finish", "--date", DAY,
                    "--avoid-name", quarry, "--rounds", "0", "--out", str(out))  # fmt: skip
    return Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("door", ["shell", "page", "tool"])
def test_a_plan_says_once_what_it_looked_up_by_name(
    house: House, geocoder: None, door: str
) -> None:
    """Three names were three calls to the geocoder, and neither it nor its licence was listed."""
    from longrun.core.export.sheet_html import render_html
    from longrun.core.export.sheet_md import render_markdown

    plan = _made_by_name(house, door)
    assert _looked_up(plan) == [(True, FOUND), (False, "no match for 'Nowhere Quarry'")]
    for sheet in (render_markdown(plan), render_html(plan)):
        assert sheet.count("Geocoding: Nominatim / OpenStreetMap contributors") == 1


def test_a_plan_between_coordinates_does_not_say_it_asked(house: House, geocoder: None) -> None:
    assert _looked_up(MAKES["shell: plan"](house)) == []


def _names_kept(house: House) -> None:
    """The stored plan, as one whose start and finish were given by name."""
    from longrun.core.plan.edits import told_of

    said = dict(zip(("The Start", "The Finish"), FOUND.split("; "), strict=True))
    entry = CoverageEntry(source="nominatim", kind="geocode", checked=True, looked_up=said)
    house.path.write_text(told_of(house.plan(), [entry]).model_dump_json(), encoding="utf-8")


@pytest.mark.parametrize("door", [*REDRAWS, *RESCORES])
def test_a_plan_changed_goes_on_saying_what_was_looked_up(house: House, door: str) -> None:
    _names_kept(house)
    (REDRAWS | RESCORES)[door](house)
    assert _looked_up(house.plan()) == [(True, FOUND)]


def test_a_stored_plan_improved_again_goes_on_saying_it_too(house: House) -> None:
    _names_kept(house)
    out = house.root / "new"
    house.shell("repair", str(house.path), "--rounds", "0", "--out", str(out / "shell"))
    house.tool("repair", gpx_path=str(house.path), date=DAY, rounds=0, out_dir=str(out / "tool"))
    for door in ("shell", "tool"):
        made = (out / door / "plan.json").read_text(encoding="utf-8")
        assert _looked_up(Plan.model_validate_json(made)) == [(True, FOUND)], door


def test_a_via_and_an_avoid_named_in_a_change_are_added_to_it(house: House, geocoder: None) -> None:
    _names_kept(house)
    house.tool("edit_plan", plan_path=str(house.path), operation="via", place="The Middle")
    named = f"{FOUND}; 'The Middle' is The Middle, San Francisco"
    assert _looked_up(house.plan()) == [(True, named)]
    # An avoid that cannot be kept fails the change, so one the plan has already is redrawn.
    plan = house.plan()
    asked = plan.request.model_copy(update={"avoid_names": ["Main Street", "Nowhere Quarry"]})
    house.path.write_text(plan.model_copy(update={"request": asked}).model_dump_json())
    REDRAWS["shell: edit reroute"](house)
    REDRAWS["page: reroute"](house)
    assert _looked_up(house.plan()) == [(True, named), (False, "no match for 'Nowhere Quarry'")]


@pytest.mark.parametrize("door", ["shell: edit choose", "page: choose", "tool: edit_plan choose"])
def test_a_stretch_replaced_after_the_preferences_changed_is_not_said_to_be_drawn_as_the_rest(
    house: House, door: str
) -> None:
    """The other ways favoured paths, and the sheet of the plan with one in it said "neutral". Nor
    is it said that this line, which is nobody's answer, was asked for with anything."""
    from longrun.core.preferences.store import state_entry
    from longrun.core.routing.custom_model import drawn_again, drawn_with

    plan = house.plan()
    first = drawn_with(None)
    profile = state_entry(plan.profile, "scenery_vs_directness", 0.8)
    manifest = plan.manifest.model_copy(update={"drawn_with": first})
    plan = plan.model_copy(update={"profile": profile, "manifest": manifest})
    house.path.write_text(plan.model_dump_json(), encoding="utf-8")
    (REDRAWS | RESCORES)[door](house)
    said = house.plan().manifest.drawn_with
    assert said is not None and said.text.startswith(
        f"{first.text}; a stretch was replaced later, when"
    )
    assert said.text.endswith(
        "when your profile added: paths and footways preferred 1.8 to 1 for scenery"
    )
    # Another choice adds nothing to it, and a line drawn anew has only its own words.
    (REDRAWS | RESCORES)[door](house)
    assert house.plan().manifest.drawn_with == said
    assert drawn_again(said, profile) == drawn_again(first, profile)


def test_a_via_is_looked_for_round_the_route_before_anywhere_else(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Washington Square in San Francisco was not one of the first five in the world, so the change
    was refused for one 2,982 km away."""
    here = PLACES["the middle"][0][1]

    def answered(args: Any, contact: str) -> list[dict[str, Any]]:
        name, box = args["q"], args.get("viewbox")
        far = {"display_name": f"{name}, New York", "lat": "40.73", "lon": "-74.0"}
        if box is None:
            return [far]
        assert box[0] < here.lon < box[2] and box[1] < here.lat < box[3]
        near = {"display_name": f"{name}, here", "lat": str(here.lat), "lon": str(here.lon)}
        return [near] if name == "washington square" else []

    monkeypatch.setenv("LONGRUN_NOMINATIM_USER_AGENT", "a test")
    monkeypatch.setattr("longrun.core.data.geocode._get", answered)
    path = str(house.path)
    house.tool("edit_plan", plan_path=path, operation="via", place="Washington Square")
    assert "washington square, here" in str(_looked_up(house.plan()))
    # One that is nowhere near is still refused with how far off it is.
    with pytest.raises(Exception, match=r"nearest 'Times Square' that was found is [\d,]+ km"):
        house.tool("edit_plan", plan_path=path, operation="via", place="Times Square")


def test_a_town_beside_the_route_is_not_taken_for_a_bridge_named_after_it(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "Oakland" from San Francisco was the Bay Bridge, and 3.15 km was redrawn as 133.28."""
    here = PLACES["the middle"][0][1]
    near = {"lat": str(here.lat), "lon": str(here.lon)}
    found = {
        "oakland": (
            "Oakland Bridge West Span, Main Street",
            "Oakland, California",
            "administrative",
        ),
        "palo alto": ("Palo Alto Hotel, Main Street", "Palo Alto, California", "town"),
        "washington square": (
            "Washington Square Park, here",
            "Washington Square, New York",
            "square",
        ),
    }

    def answered(args: Any, contact: str) -> list[dict[str, Any]]:
        by, far, kind = found[args["q"]]
        if args.get("viewbox"):
            shop = {"display_name": f"{by} Grill", "category": "amenity", **near}
            return [shop, {"display_name": by, "category": "leisure", **near}]
        return [{"display_name": far, "type": kind, "lat": "10.8", "lon": "-10.0"}]

    monkeypatch.setenv("LONGRUN_NOMINATIM_USER_AGENT", "a test")
    monkeypatch.setattr("longrun.core.data.geocode._get", answered)
    path, before = str(house.path), house.path.read_bytes()
    for town, by in (("Oakland", "Oakland Bridge West Span"), ("Palo Alto", "Palo Alto Hotel")):
        with pytest.raises(Exception, match=f"km from this route, but there is '{by}"):
            house.tool("edit_plan", plan_path=path, operation="via", place=town)
    assert house.path.read_bytes() == before
    # Nor is a restaurant called exactly after ground that is somewhere else.
    eats = {"display_name": "Golden Gate, Pier 39", "category": "amenity", **near}
    strait = {"display_name": "Golden Gate, California", "category": "natural"}
    monkeypatch.setattr(
        "longrun.core.data.geocode._get",
        lambda args, contact: (
            [eats] if args.get("viewbox") else [{**strait, "lat": "10.8", "lon": "-10.0"}]
        ),
    )
    with pytest.raises(Exception, match="nearest 'Golden Gate' that was found is [0-9,]+ km"):
        house.tool("edit_plan", plan_path=path, operation="via", place="Golden Gate")
    monkeypatch.setattr("longrun.core.data.geocode._get", answered)
    # One that is called that and more is taken where no town is, and the answer says for what.
    made = house.tool("edit_plan", plan_path=path, operation="via", place="Washington Square")
    assert "Washington Square Park, here" in str(made)


def test_a_station_or_a_door_beside_the_route_is_taken_though_a_county_has_its_name(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Andrew station, 2.4 km from a run in Boston, was refused for Andrew County in Missouri."""
    here = PLACES["the middle"][0][1]
    near = {"lat": str(here.lat), "lon": str(here.lon)}
    found = {
        "andrew": {"display_name": "Andrew, 496, Southampton Street", "type": "station"},
        "1 beacon street": {"display_name": "One Beacon, 1, Beacon Street", "type": "office"},
        "central": {"display_name": "Central, Main Street", "type": "restaurant"},
    }

    def answered(args: Any, contact: str) -> list[dict[str, Any]]:
        if args.get("viewbox"):
            return [{"category": "building", **found[args["q"]], **near}]
        name = args["q"].title().replace("1 ", "1, ")
        there = {"category": "boundary", "type": "administrative", "lat": "10.8", "lon": "-10.0"}
        return [{"display_name": f"{name}, Missouri", **there}]

    monkeypatch.setenv("LONGRUN_NOMINATIM_USER_AGENT", "a test")
    monkeypatch.setattr("longrun.core.data.geocode._get", answered)
    path = str(house.path)
    for name, by in (("Andrew", "Andrew, 496"), ("1 Beacon Street", "One Beacon, 1")):
        made = house.tool("edit_plan", plan_path=path, operation="via", place=name)
        assert by in str(made)
    with pytest.raises(Exception, match=r"nearest 'Central' that was found is [\d,]+ km"):
        house.tool("edit_plan", plan_path=path, operation="via", place="Central")


def test_the_geocode_tool_says_whose_answer_it_is(house: House, geocoder: None) -> None:
    answer = house.tool("geocode", query="The Finish")
    assert len(answer["places"]) == 2
    assert answer["attribution"].startswith("Geocoding: Nominatim / OpenStreetMap contributors")
