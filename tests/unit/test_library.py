"""The plan list, preference panel, chat pane and region status (scope 10.2, 10.3, 14).

Each is held on every surface it has - HTTP, the shell and MCP - because scope 3.9 asks for
the tool and the command before the control, and one test per surface over one stored plan is
how they are kept from drifting apart.
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi", reason="the `api` extra is not installed")

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from longrun.api.app import create_app
from longrun.cli.main import app as cli
from longrun.core.geo.gpx import normalize
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, Tier
from longrun.core.models.plan import Plan
from longrun.core.models.request import LockedRange, PlanRequest
from longrun.core.plan.versions import store_plan
from longrun.core.preferences.store import load_profile
from longrun.jobs.runner import JobRunner, JobStore

POINTS = normalize([(39.0, -94.6 + i * 0.001, None) for i in range(21)])


def _plan(hard: int = 1, bend: float = 0.0) -> Plan:
    points = (
        normalize(
            [(39.0 + (bend if 8 <= i <= 12 else 0), -94.6 + i * 0.001, None) for i in range(21)]
        )
        if bend
        else POINTS
    )
    segments = [
        Segment(
            id=f"s{i:05d}",
            index=i,
            start_idx=i,
            end_idx=i + 1,
            cum_start_m=points[i].cum_dist_m,
            length_m=points[i + 1].cum_dist_m - points[i].cum_dist_m,
        )
        for i in range(20)
    ]
    flags = [
        Flag(
            scorer="segment_hostility",
            segment_id=f"s{i:05d}",
            kind=FlagKind.HARD,
            tier=Tier.SAFETY,
            severity=1.0,
            reason_code="lts_4",
            detail="LTS 4",
        )
        for i in range(hard)
    ]
    coverage = CoverageManifest(
        entries=[
            CoverageEntry(source="ways", kind="ways", checked=True),
            CoverageEntry(source="airnow", kind="aqi", checked=False, reason="no key"),
        ]
    )
    return Plan(
        id="p1",
        request=PlanRequest(mode="repair", date=date(2026, 9, 15)),
        route=Route(id="r", points=points),
        segments=segments,
        results=[ScorerResult(name="segment_hostility", flags=flags)],
        coverage=coverage,
    )


@pytest.fixture
def path(tmp_path: Path) -> Path:
    """A plan with one earlier version, which had two hard flags and a detour in it."""
    target = tmp_path / "plans" / "p1" / "plan.json"
    store_plan(_plan(hard=2, bend=0.002), target)
    store_plan(_plan(hard=1), target)
    return target


@pytest.fixture
def client(path: Path) -> Any:
    runner = JobRunner(JobStore(path.parents[1] / "jobs"))
    with TestClient(create_app(runner, plans_dir=path.parents[1])) as made:
        yield made
    runner.shutdown()


@pytest.fixture
def profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "profile.yaml"
    target.write_text("# mine\ncarry_capacity_ml: {value: 700, weight: 1.0}\n", encoding="utf-8")
    monkeypatch.setenv("LONGRUN_PROFILE_PATH", str(target))
    return target


@pytest.fixture(scope="module")
def tools() -> dict[str, Any]:
    pytest.importorskip("mcp", reason="the `tools` extra is not installed")
    from longrun.tools.server import build_server

    return {tool.name: tool.fn for tool in build_server()._tool_manager.list_tools()}


def _finished(client: Any, response: Any) -> dict[str, Any]:
    import time

    assert response.status_code == 202, response.text
    job = response.json()["job_id"]
    until = time.monotonic() + 60  # a job is a thread, and a busy machine starts it late
    while time.monotonic() < until:
        view: dict[str, Any] = client.get(f"/api/jobs/{job}").json()
        if view["status"] not in ("pending", "running"):
            return view
        time.sleep(0.02)
    raise AssertionError("the job did not finish")


# --- the preference panel ---------------------------------------------------------------


def test_an_edit_is_saved_as_stated_and_leaves_the_rest_of_the_file(
    client: Any, profile: Path
) -> None:
    before = date.today()
    body = client.put("/api/profile/water_gap_max_min", json={"value": 60}).json()

    assert body["water_gap_max_min"]["value"] == 60
    assert body["water_gap_max_min"]["provenance"] == "stated"
    assert body["carry_capacity_ml"]["value"] == 700
    assert profile.read_text(encoding="utf-8").startswith("# mine\n")
    assert before <= load_profile(profile).water_gap_max_min.updated <= date.today()


@pytest.mark.parametrize(
    ("key", "value", "why"),
    [
        ("traffic_tolerance", 4, "hard flag"),
        ("water_gap_max_min", 500, "dry-gap floor"),
        ("wbgt_hard_c", 40, "unknown preference"),
        ("routing", {"params": {}}, "not stated"),
        ("pacing", {}, "not stated"),
        ("stops_tolerance", True, "takes a"),
    ],
)
def test_a_floor_cannot_be_lowered_and_nothing_is_written(
    client: Any, profile: Path, key: str, value: Any, why: str
) -> None:
    """`routing` is here for ADR 0051: a fitted vector is adopted by the person running
    `tune --save`, and a form that could write one would be a second way in."""
    before = profile.read_bytes()
    response = client.put(f"/api/profile/{key}", json={"value": value})
    assert response.status_code == 422 and why in response.json()["detail"]
    assert profile.read_bytes() == before


def test_every_stated_axis_is_described_and_every_floor_is_listed(client: Any) -> None:
    from longrun.core.preferences.floors import SafetyFloors
    from longrun.core.preferences.store import STATABLE

    body = client.get("/api/profile/axes").json()
    assert [axis["key"] for axis in body["axes"]] == list(STATABLE)
    assert {floor["name"] for floor in body["floors"]} == set(SafetyFloors.model_fields)
    held = load_profile().model_dump(mode="json")
    for axis in body["axes"]:
        parts = [part["part"] for part in axis["parts"]]
        value = held[axis["key"]]["value"]
        assert set(parts) == (set(value) if isinstance(value, dict) else {None})


def test_a_panel_offers_a_weight_only_where_one_is_read_and_what_it_offers_is_taken(
    client: Any, profile: Path
) -> None:
    from longrun.core.preferences.wording import NO_WEIGHT

    axes = {axis["key"]: axis for axis in client.get("/api/profile/axes").json()["axes"]}
    assert {key for key, axis in axes.items() if axis["weight"] is None} == set(NO_WEIGHT)
    held = client.get("/api/profile").json()
    for key, axis in axes.items():
        if axis["weight"] is None:
            continue
        # Changed alone, it goes with the value as it is: `{}` for one that has parts.
        same = held[key]["value"]
        same = {} if isinstance(same, dict) else same
        low, high = axis["weight"]["low"], axis["weight"]["high"]
        for weight, status in ((high, 200), (low, 200), (low - 0.5, 422)):
            said = client.put(f"/api/profile/{key}", json={"value": same, "weight": weight})
            assert said.status_code == status, (key, weight, said.text)
        assert (said := client.get("/api/profile").json()[key])["weight"] == low
        assert said["value"] == held[key]["value"]


def test_the_weight_a_panel_starts_a_surface_at_is_the_one_it_would_be_given(
    client: Any, profile: Path
) -> None:
    axes = {axis["key"]: axis for axis in client.get("/api/profile/axes").json()["axes"]}
    saved = client.put("/api/profile/surface", json={"value": "dirt"}).json()["surface"]
    assert saved["weight"] == axes["surface"]["weight"]["starts"]


def test_saves_that_overlap_are_all_kept(
    client: Any, profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each row of the panel has a Save of its own, and two can be pressed at once."""
    from concurrent.futures import ThreadPoolExecutor

    from longrun.core.preferences import store

    checked = store._check_floors

    def slowly(held: Any) -> Any:  # between every read of the file and the write after it
        time.sleep(0.05)
        return checked(held)

    monkeypatch.setattr(store, "_check_floors", slowly)
    said = [
        ("water_gap_max_min", 45),
        ("toilet_gap_max_min", 50),
        ("sun", {"cool": 0.4}),
        ("sun", {"hot": -0.7}),
    ]
    with ThreadPoolExecutor(len(said)) as pool:
        answers = pool.map(lambda s: client.put(f"/api/profile/{s[0]}", json={"value": s[1]}), said)
        assert [answer.status_code for answer in answers] == [200] * len(said)
    held = load_profile(profile)
    assert (held.water_gap_max_min.value, held.toilet_gap_max_min.value) == (45, 50)
    assert (held.sun.value.cool, held.sun.value.hot) == (0.4, -0.7)


def test_the_panel_lists_the_floors_the_runner_raised(client: Any, profile: Path) -> None:
    from longrun.core.preferences.standing import FLOORS_FILE

    (profile.parent / FLOORS_FILE).write_text("dry_gap_hard_min: 45\n", encoding="utf-8")
    floors = client.get("/api/profile/axes").json()["floors"]
    assert "More than 45 min without water is flagged" in {floor["text"] for floor in floors}


def test_a_preference_a_raised_floor_is_stricter_than_is_saved_with_a_note(
    client: Any, profile: Path
) -> None:
    from longrun.core.preferences.standing import FLOORS_FILE

    (profile.parent / FLOORS_FILE).write_text("dry_gap_hard_min: 45\n", encoding="utf-8")
    saved = client.put("/api/profile/water_gap_max_min", json={"value": 90})
    assert saved.json()["water_gap_max_min"]["value"] == 90
    (note,) = json.loads(saved.headers["x-longrun-notes"])
    assert "plans use 45, not 90" in note
    said = {"text": "set my water gap to 80"}
    (proposal,) = client.post("/api/plans/p1/messages", json=said).json()["proposals"]
    assert "plans use 45, not 80" in proposal["summary"], "before it is saved, too"

    fine = client.put("/api/profile/water_gap_max_min", json={"value": 40})
    assert json.loads(fine.headers["x-longrun-notes"]) == []


# --- the plan list ----------------------------------------------------------------------


def test_versions_are_listed_and_compared(client: Any) -> None:
    listed = client.get("/api/plans/p1/versions").json()
    assert [(v["number"], v["current"], v["hard"]) for v in listed] == [
        (1, False, 2),
        (2, True, 1),
    ]

    found = client.get("/api/plans/p1/diff").json()
    assert (found["a"], found["b"]) == (1, 2)
    assert found["length_delta_m"] < 0 and len(found["spans"]) == 1
    assert (found["same_line"], found["order"]) == (False, "same")
    assert any("segment_hostility" in line for line in found["scorers"])
    assert client.get("/api/plans/p1/diff?a=9").status_code == 404


def test_a_version_says_the_hour_it_starts(client: Any, path: Path) -> None:
    """Five versions of an evening's edits had one length and one count of flags between them."""
    assert client.get("/api/plans/p1/versions").json()[-1]["start"] is None, "it has no times"
    store_plan(_plan().model_copy(update={"etas": [datetime(2026, 12, 28, 6, 30)] * 21}), path)
    assert client.get("/api/plans/p1/versions").json()[-1]["start"] == "06:30"


def test_two_plans_are_compared_by_id(client: Any, path: Path) -> None:
    store_plan(_plan(hard=0), path.parents[1] / "p2" / "plan.json")
    found = client.get("/api/plans/p1/diff?other=p2").json()
    assert found["spans"] == [] and found["same_line"]
    # An empty list is "No flag differs" on the page, and p2 measured nothing at all.
    (said,) = found["scorers"]
    assert "not scored the second time, so its 1 flag(s) may still be there" in said
    lonely = client.get("/api/plans/p2/diff")
    assert lonely.status_code == 404 and "no earlier version" in lonely.json()["detail"]


@pytest.mark.parametrize("fmt", ["md", "html", "gpx", "fit", "tcx"])
def test_every_export_button_is_a_file(client: Any, fmt: str) -> None:
    response = client.get(f"/api/plans/p1/export/{fmt}")
    if response.status_code == 422:
        assert response.json()["detail"], "a course that cannot be written says why"
        assert fmt in {"fit", "tcx"}
        return
    assert response.status_code == 200, response.text
    assert f'.{fmt}"' in response.headers["content-disposition"]
    assert response.content


def test_an_export_of_an_unknown_format_is_refused(client: Any) -> None:
    assert client.get("/api/plans/p1/export/exe").status_code == 422


def test_attribution_names_what_was_read_and_not_what_was_not(client: Any) -> None:
    body = client.get("/api/plans/p1/attribution").json()
    assert any("OpenStreetMap" in source["text"] for source in body["sources"])
    assert not any("AirNow" in source["text"] for source in body["sources"])
    assert body["unrecorded"] == []


def test_a_drawn_line_is_openstreetmaps_whatever_the_last_scoring_read(
    client: Any, path: Path
) -> None:
    """A refresh that reaches no ways layer still holds a line off the OSM graph (scope 14)."""
    from longrun.core.export.sheet_md import render_markdown

    plan = Plan.model_validate_json(path.read_text(encoding="utf-8"))

    def credited(source: str) -> tuple[bool, bool]:
        route = plan.route.model_copy(update={"source": source})
        entries = [e for e in plan.coverage.entries if e.source not in ("ways", "way_matching")]
        coverage = plan.coverage.model_copy(update={"entries": entries})
        stored = plan.model_copy(update={"route": route, "coverage": coverage})
        path.write_text(stored.model_dump_json(), encoding="utf-8")
        listed = client.get("/api/plans/p1/attribution").json()["sources"]
        page = any("OpenStreetMap" in each["text"] and each["share_alike"] for each in listed)
        return page, "OpenStreetMap" in render_markdown(stored).split("## Attribution")[1]

    assert credited("generated") == (True, True)
    assert credited("edited") == (True, True)
    assert credited("imported") == (False, False), "a runner's own GPX owes OSM nothing"


def test_a_refresh_is_a_job_that_can_use_the_saved_profile(
    client: Any, profile: Path, path: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LONGRUN_FIXTURES", str(tmp_path / "empty"))
    monkeypatch.setenv("LONGRUN_OFFLINE", "1")
    monkeypatch.setenv("LONGRUN_CACHE", str(tmp_path / "cache.sqlite"))
    client.put("/api/profile/water_gap_max_min", json={"value": 45})

    asked = {"date": "2026-10-04", "start": "06:30", "saved_profile": True}
    view = _finished(client, client.post("/api/plans/p1/refresh", json=asked))

    assert view["status"] == "complete", view
    plan = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    assert plan.request.date == date(2026, 10, 4)
    assert plan.etas[0].strftime("%H:%M") == "06:30"
    assert plan.profile.water_gap_max_min.value == 45
    assert plan.route.length_m == pytest.approx(_plan().route.length_m)
    assert len(client.get("/api/plans/p1/versions").json()) == 3


@pytest.mark.parametrize(
    ("method", "tail", "body"),
    [
        ("get", "versions", None),
        ("get", "diff", None),
        ("get", "export/gpx", None),
        ("get", "attribution", None),
        ("post", "refresh", {"date": "2026-10-04"}),
        ("post", "messages", {"text": "explain"}),
        ("post", "actions", {"operation": "reroute", "summary": ""}),
    ],
)
def test_these_take_an_id_and_never_a_path(client: Any, method: str, tail: str, body: Any) -> None:
    for bad in ("nope", "C:plan", "%2e%2e"):
        kwargs = {"json": body} if body is not None else {}
        assert getattr(client, method)(f"/api/plans/{bad}/{tail}", **kwargs).status_code == 404


def test_the_other_side_of_a_diff_is_an_id_too(client: Any) -> None:
    assert client.get("/api/plans/p1/diff", params={"other": "../../etc"}).status_code == 404


# --- the chat pane ----------------------------------------------------------------------


def test_a_message_proposes_and_only_the_button_does(client: Any, path: Path) -> None:
    before = path.read_bytes()
    reply = client.post("/api/plans/p1/messages", json={"text": "lock segment 3"}).json()
    (proposal,) = reply["proposals"]
    assert path.read_bytes() == before

    view = _finished(client, client.post("/api/plans/p1/actions", json=proposal))
    assert view["status"] == "complete"
    (lock,) = Plan.model_validate_json(path.read_text(encoding="utf-8")).request.locked
    assert lock.source == "user"


def test_a_preference_from_chat_is_saved_only_through_the_profile(
    client: Any, profile: Path
) -> None:
    before = profile.read_bytes()
    said = {"text": "I don't mind sun when it's cool"}
    (proposal,) = client.post("/api/plans/p1/messages", json=said).json()["proposals"]
    assert client.post("/api/plans/p1/actions", json=proposal).status_code == 422
    assert profile.read_bytes() == before

    stated = {"value": proposal["value"], "weight": proposal["weight"]}
    client.put(f"/api/profile/{proposal['key']}", json=stated)
    assert load_profile(profile).sun.provenance.name == "STATED"


def test_with_no_key_the_pane_is_told_so_and_still_works(client: Any) -> None:
    status = client.get("/api/chat").json()
    assert status["model"] is False and "ANTHROPIC_API_KEY" in status["note"]
    reply = client.post("/api/plans/p1/messages", json={"text": "explain segment 0"}).json()
    assert "LTS 4" in reply["text"]


# --- region status ----------------------------------------------------------------------


@pytest.fixture
def regions(tmp_path: Path) -> Path:
    specs = tmp_path / "regions"
    specs.mkdir()
    (specs / "routers.yaml").write_text("built:\n  port: 9100\n", encoding="utf-8")
    for name in ("built", "bare", "broken"):
        (specs / f"{name}.yaml").write_text(f"name: {name}\n", encoding="utf-8")
    report = (
        "amenities: 13,008 row(s), vintage 2026-12-18; "
        "cell_coverage: ABSENT (fcc_bdc.cell_coverage does not exist); "
        "parks: 0 rows IN THIS REGION, vintage padus-4.1; "
        "gtfs feed x: version 1, calendar 2026-01-01 to 2027-01-01, clock UTC; "
        "  warning: x its declared window ends 2026-12-20, before its own calendar does "
        "(2027-01-01); departures are read from the calendar; "
        "age of osm: current, as of 2026-12-17 (1 day(s) old, refresh every 7), 2026-12-17; "
        "routing graph: unknown, a graph is of 2026-12-17, and osmium, which reads the "
        "extract, is not installed: uv sync --extra ingest"
    )
    counts = {"county": 2, "place": 3, "state": 1, "park": 0, "with_adapter": 4, "tier_1": 4}
    steps = {
        "coverage_report": {"status": "done", "detail": report},
        "jurisdictions": {"status": "done", "counts": {**counts, "key_missing": 1}},
        "hpms": {"status": "blocked", "detail": "no file"},
    }
    (specs / "built.build.json").write_text(
        json.dumps({"updated_at": "2026-12-18T00:00:00+00:00", "steps": steps}), encoding="utf-8"
    )
    (specs / "broken.build.json").write_text("{", encoding="utf-8")
    return specs


def test_a_built_region_says_what_loaded_at_what_resolution_and_who_answers(
    regions: Path,
) -> None:
    from longrun.regions.status import region_statuses

    found = {s.name: s for s in region_statuses(regions, probe=lambda url: False)}
    assert set(found) == {"built", "bare", "broken"}, "the router table is not a region"

    built = found["built"]
    layers = {layer.name: layer for layer in built.layers}
    assert (layers["amenities"].rows, layers["amenities"].vintage) == (13008, "2026-12-18")
    assert not layers["cell_coverage"].loaded
    assert "does not exist" in (layers["cell_coverage"].note or "")
    assert not layers["parks"].loaded and "nothing in this region" in (layers["parks"].note or "")
    assert "10 m" in (layers["dem"].resolution or "")
    # What was written of the day of the build is left out, and a sentence with a "; " in it is
    # one line still. What is wrong comes first.
    assert built.notes == [
        "warning: x its declared window ends 2026-12-20, before its own calendar does "
        "(2027-01-01); departures are read from the calendar",
        "gtfs feed x: version 1, calendar 2026-01-01 to 2027-01-01, clock UTC",
    ]
    (closures,) = built.adapters
    assert (closures.covered, closures.of, closures.by_tier, closures.key_missing) == (
        4,
        6,
        {1: 4},
        1,
    )
    assert built.steps == {"coverage_report": True, "jurisdictions": True, "hpms": False}
    text = "\n".join(built.lines())
    assert "hpms: blocked - no file" in text and "not answering" in text

    assert not found["bare"].built and found["bare"].layers == []
    assert "could not be read" in found["broken"].notes[0]


@pytest.fixture
def month_later(regions: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The three regions a month after the build, and a database that says so."""
    from contextlib import nullcontext
    from types import SimpleNamespace

    import psycopg

    from longrun.core.data import gtfs
    from longrun.regions import build, freshness, state, status

    age = freshness.Age("osm", date(2026, 12, 17), 32, 7, ("2026-12-17",))
    monkeypatch.delenv("LONGRUN_POSTGIS_DSN", raising=False)
    monkeypatch.setenv("LONGRUN_REGIONS_DIR", str(regions))
    monkeypatch.setattr(status, "router_answers", lambda url: False)
    monkeypatch.setattr(
        build.RegionSpec, "load", classmethod(lambda cls, path: SimpleNamespace(name=path.stem))
    )
    monkeypatch.setattr(freshness, "ages", lambda connection, spec, **_: [age])
    monkeypatch.setattr(state, "graph_state", lambda spec, connection, **_: (state.STALE, "behind"))
    monkeypatch.setattr(gtfs, "feed_gaps", lambda connection, region: ["gtfs x has no stop"])
    monkeypatch.setattr(
        psycopg, "connect", lambda *_, **__: nullcontext(SimpleNamespace(closed=False))
    )


def test_the_page_and_a_chat_client_are_told_todays_ages_and_not_the_builds(
    month_later: None, tools: dict[str, Any]
) -> None:
    """Both read the ages back out of the build's manifest, so a month on they still said
    "1 day(s) old, current", and that osmium was not installed where it was."""
    from longrun.api.app import _regions

    page = {r["name"]: r for r in _regions()}
    chat = tools["region_status"]("built")["regions"]
    assert chat == [page["built"]]

    now = page["built"]["now"]
    assert now["asked_on"] > "2026-12-18" and now["behind"]
    (osm,) = now["sources"]
    assert (osm["state"], osm["days"]) == ("STALE", 32) and "32 day(s) old" in osm["text"]
    assert (now["graph"], now["warnings"]) == ("STALE", ["warning: gtfs x has no stop"])
    assert now["renew"].endswith("built.yaml --refresh stale")
    said = json.dumps(page["built"]["notes"])
    assert "day(s) old" not in said and "osmium" not in said
    # One that nobody built from here may still be in the database, and plans.
    assert page["bare"]["now"]["sources"] and not page["bare"]["built"]


def test_a_region_nobody_can_ask_about_today_says_why(
    month_later: None, tools: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import psycopg

    from longrun.regions import freshness

    def one_table_gone(connection: Any, spec: Any, **_: Any) -> list[Any]:
        if spec.name == "built":
            raise psycopg.errors.UndefinedTable("no such table\nLINE 1: SELECT")
        return []

    monkeypatch.setattr(freshness, "ages", one_table_gone)
    found = {r["name"]: r for r in tools["region_status"]()["regions"]}
    assert found["built"]["now_unknown"] == "no such table" and found["bare"]["now"]

    def refused(*_: Any, **__: Any) -> Any:
        raise psycopg.OperationalError("connection refused\nIs the server running?")

    monkeypatch.setattr(psycopg, "connect", refused)
    (status,) = tools["region_status"]("built")["regions"]
    assert status["layers"] and status["now"] is None
    assert status["now_unknown"] == "the database did not answer: connection refused"

    monkeypatch.setenv("LONGRUN_POSTGIS_DSN", "none")
    (status,) = tools["region_status"]("built")["regions"]
    assert status["now_unknown"] == "no database is configured"
    assert tools["region_status"]("nowhere")["checked"] is False


def test_the_command_says_what_loaded_and_then_how_old_it_is(
    regions: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two questions about a region and one command: the build's record, then the database's."""
    from contextlib import nullcontext
    from types import SimpleNamespace

    import typer
    from typer.testing import CliRunner

    from longrun.cli import region
    from longrun.cli.main import app
    from longrun.core.data import gtfs
    from longrun.regions import build, freshness, state, status

    age = freshness.Age("osm", date(2026, 6, 1), 200, 7, ("2026-06-01",))
    graph = (state.UNKNOWN, "a graph, and osmium is not installed: uv sync --extra ingest")
    real = status.region_statuses
    monkeypatch.setattr(status, "region_statuses", lambda probe: real(regions, probe=probe))
    monkeypatch.setattr(status, "router_answers", lambda url: False)
    monkeypatch.setattr(
        build.RegionSpec, "load", classmethod(lambda cls, path: SimpleNamespace(name=path.stem))
    )
    monkeypatch.setattr(freshness, "ages", lambda connection, spec, **_: [age])
    monkeypatch.setattr(state, "graph_state", lambda spec, connection, **_: graph)
    monkeypatch.setattr(gtfs, "feed_gaps", lambda connection, region: [])
    monkeypatch.setattr(region, "_connect", lambda dsn: nullcontext())

    run = CliRunner().invoke(app, ["region-status", "built"])
    assert run.exit_code == 1, run.output
    assert run.output.index("amenities: 13,008 row(s)") < run.output.index("200 day(s) old")
    assert "1 day(s) old, refresh" not in run.output.replace("200 day", ""), "the build's own age"
    assert "--refresh stale" in run.output
    # A package this machine lacks is not something a build renews.
    monkeypatch.setattr(freshness, "ages", lambda connection, spec, **_: [])
    run = CliRunner().invoke(app, ["region-status", "built"])
    assert run.exit_code == 1 and "graph: unknown" in run.output and "renew" not in run.output

    def no_database(dsn: str | None) -> None:
        raise typer.Exit(code=2)

    # With no database, what the build recorded is still said, and the exit is not "fresh".
    monkeypatch.setattr(region, "_connect", no_database)
    run = CliRunner().invoke(app, ["region-status", "built"])
    assert run.exit_code == 2 and "amenities: 13,008 row(s)" in run.output
    run = CliRunner().invoke(app, ["region-status", "built", "--json"])
    assert run.exit_code == 0 and json.loads(run.output)[0]["name"] == "built"
    assert CliRunner().invoke(app, ["region-status", "nowhere"]).exit_code == 2


def test_every_layer_the_store_knows_has_a_resolution() -> None:
    from longrun.core.data.postgis import DEFAULT_LAYER_TABLES
    from longrun.regions.status import RESOLUTION

    assert set(DEFAULT_LAYER_TABLES) <= set(RESOLUTION)


# --- the shell and the MCP server -------------------------------------------------------


def test_the_shell_reads_a_message_and_waits_for_yes(path: Path, profile: Path) -> None:
    run = CliRunner().invoke
    before = path.read_bytes()
    asked = run(cli, ["chat", str(path), "lock segment 3"])
    assert asked.exit_code == 0 and "nothing was changed" in asked.output
    assert path.read_bytes() == before
    assert "wrote" in run(cli, ["chat", str(path), "lock segment 3", "--yes"]).output
    assert path.read_bytes() != before

    kept = profile.read_bytes()
    said = run(cli, ["chat", str(path), "set water gap to 60", "--yes"])
    assert "nothing was saved" in said.output, "--yes is about the plan"
    assert profile.read_bytes() == kept
    run(cli, ["chat", str(path), "set water gap to 60", "--save"])
    assert load_profile(profile).water_gap_max_min.value == 60

    unread = run(cli, ["chat", str(path), "what do you reckon"])
    assert unread.exit_code == 1 and "ANTHROPIC_API_KEY" in unread.output


def test_the_shell_holds_a_conversation(path: Path) -> None:
    typed = "explain segment 0\nlock segment 3\ny\nlock segment 5\nn\nquit\n"
    said = CliRunner().invoke(cli, ["chat", str(path)], input=typed)
    assert said.exit_code == 0 and "LTS 4" in said.output
    assert len(Plan.model_validate_json(path.read_text(encoding="utf-8")).request.locked) == 1


def test_keep_that_is_saved_from_the_page_the_shell_and_a_chat_client(
    client: Any, tools: dict[str, Any], path: Path, profile: Path
) -> None:
    """It locked the stretch selected, or asked for one (scope 6.3, 10.2)."""
    plan = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    given = {"sun.hot": -1, "traffic_tolerance": 3}
    request = plan.request.model_copy(update={"overrides": given})
    path.write_text(
        plan.model_copy(update={"request": request}).model_dump_json(), encoding="utf-8"
    )
    before = profile.read_bytes()

    said = {"text": "keep that", "selection": {"start_m": 100, "end_m": 150}}
    page = client.post("/api/plans/p1/messages", json=said).json()["proposals"]
    assert [p["operation"] for p in page] == ["preference", "preference"]
    # Without the fields that are empty, so that `edit_plan` can be handed one back whole.
    filled = [{k: v for k, v in each.items() if v is not None} for each in page]
    assert tools["read_reply"](str(path), "keep that")["proposals"] == filled

    run = CliRunner().invoke
    asked = run(cli, ["chat", str(path), "keep that", "--yes"])
    assert "run it again with --save" in asked.output, "--yes is about the plan"
    assert profile.read_bytes() == before

    sun, traffic = page
    client.put("/api/profile/sun", json={"value": sun["value"], "weight": sun["weight"]})
    assert (load_profile().sun.value.hot, load_profile().traffic_tolerance.value) == (-1.0, 2)
    assert "saved traffic_tolerance" in run(cli, ["chat", str(path), "keep that", "--save"]).output
    assert load_profile().traffic_tolerance.value == traffic["value"] == 3


def test_a_weight_given_for_one_run_is_kept_from_every_surface(
    client: Any, tools: dict[str, Any], path: Path, profile: Path
) -> None:
    """`surface.weight` was "surface takes 'paved', 'dirt' or 'mixed'" to whoever kept it."""
    plan = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    given = {"surface": "dirt", "surface.weight": 0.8, "stops_tolerance.weight": 1}
    given["grade.weight"] = -0.5
    request = plan.request.model_copy(update={"overrides": given})
    path.write_text(
        plan.model_copy(update={"request": request}).model_dump_json(), encoding="utf-8"
    )
    before, shipped = profile.read_bytes(), load_profile()

    def held() -> list[tuple[Any, float]]:
        now = load_profile()
        entries = (now.surface, now.stops_tolerance, now.grade)
        return [(entry.value, entry.weight) for entry in entries]

    kept = [("dirt", 0.8), (shipped.stops_tolerance.value, 1.0), (shipped.grade.value, -0.5)]

    page = client.post("/api/plans/p1/messages", json={"text": "keep that"}).json()["proposals"]
    assert {p["key"]: p["weight"] for p in page} == {
        "grade": -0.5,
        "stops_tolerance": 1.0,
        "surface": 0.8,
    }
    assert profile.read_bytes() == before
    for each in page:  # what its button sends
        said = {"value": each["value"], "weight": each["weight"]}
        assert client.put(f"/api/profile/{each['key']}", json=said).status_code == 200
    assert held() == kept

    profile.write_bytes(before)
    changes = tools["profile_keep"](str(path))["changes"]
    assert any("dirt, weight +0.8" in change["now"] for change in changes)
    assert profile.read_bytes() == before
    assert tools["profile_keep"](str(path), confirmed=True)["saved"] is True
    assert held() == kept

    profile.write_bytes(before)
    said = CliRunner().invoke(cli, ["profile", "keep", str(path)])
    assert said.exit_code == 0, said.output
    assert held() == kept


def test_versions_prints_paths_that_diff_takes(path: Path) -> None:
    run = CliRunner().invoke
    lines = run(cli, ["versions", str(path)]).output.splitlines()
    assert len(lines) == 2 and "current" in lines[1]
    old, new = (line.split()[-1] for line in lines)
    assert "segment_hostility" in run(cli, ["diff", old, new]).output
    assert run(cli, ["versions", str(path.with_name("none.json"))]).exit_code == 2


def test_a_chat_client_can_do_all_of_scope_10_2(
    tools: dict[str, Any], path: Path, profile: Path
) -> None:
    assert "LTS 4" in "\n".join(tools["explain_plan"](str(path), segment=0)["lines"])
    assert tools["explain_plan"](str(path), segment=99)["checked"] is False
    assert "no segment s99999" in tools["explain_plan"](str(path), segment="s99999")["reason"]

    (proposal,) = tools["read_reply"](str(path), "lock segment 3")["proposals"]
    given = {k: proposal[k] for k in ("operation", "start_m", "end_m", "line")}
    done = tools["edit_plan"](str(path), **given)
    assert len(done["locked"]) == 1
    assert "no start and end" in tools["edit_plan"](str(path), operation="reroute")["reason"]
    assert tools["edit_plan"](str(path), operation="verdict")["checked"] is False
    assert len(tools["plan_versions"](str(path))["versions"]) == 3

    (stated,) = tools["read_reply"](str(path), "set water gap to 60")["proposals"]
    kept = profile.read_bytes()
    refused = tools["edit_plan"](str(path), operation="preference")
    assert stated["operation"] == "preference" and "saved to the profile" in refused["reason"]
    assert profile.read_bytes() == kept


def test_a_proposal_is_done_when_it_is_handed_back_whole(path: Path) -> None:
    """Through the server, which refuses an argument `edit_plan` does not know (ADR 0138)."""
    import asyncio

    from longrun.tools.server import build_server

    def call(name: str, **given: Any) -> dict[str, Any]:
        answer = asyncio.run(build_server().call_tool(name, {"plan_path": str(path), **given}))
        found: dict[str, Any] = answer.structured_content
        return found

    by_id = call("explain_plan", segment="s00003")
    assert by_id["checked"] and by_id == call("explain_plan", segment=3)
    assert call("explain_plan", segment="") == call("explain_plan")
    for said, left in (("lock s00003", 1), ("unlock segment 3", 0)):
        (proposal,) = call("read_reply", message=said)["proposals"]
        done = call("edit_plan", **proposal)
        assert done["checked"] and len(done["locked"]) == left, done


def test_unlock_mine_leaves_the_planners_own_lock(tools: dict[str, Any], path: Path) -> None:
    """The page has "Unlock mine" and the command `--mine`; the tool let go of both."""
    plan = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    locks = [
        LockedRange(start_m=0, end_m=300, source="user"),
        LockedRange(start_m=300, end_m=600, source="loop"),
    ]
    request = plan.request.model_copy(update={"locked": locks})
    held = plan.model_copy(update={"request": request}).model_dump_json()
    for mine, left in ((True, ["loop"]), (False, [])):
        path.write_text(held, encoding="utf-8")
        done = tools["edit_plan"](str(path), "unlock", start_m=0, end_m=600, mine=mine)
        assert [lock["source"] for lock in done["locked"]] == left


@pytest.mark.parametrize(
    ("operation", "given", "names"),
    [
        ("lock", {"start_m": 0, "end_m": 100, "date": "2027-01-05"}, ["`date`", "for refresh"]),
        ("reroute", {"start_time": "06:00"}, ["`start_time`", "for refresh"]),
        ("lock", {"start_m": 0, "end_m": 100, "mine": True}, ["`mine`", "for unlock"]),
        ("refresh", {"place": "Elm Street"}, ["`place`", "for avoid and via"]),
    ],
)
def test_an_edit_refuses_what_its_operation_does_not_read(
    tools: dict[str, Any], path: Path, operation: str, given: dict[str, Any], names: list[str]
) -> None:
    """`edit_plan` took a date for every operation, and used it for one."""
    before = path.read_bytes()
    refused = tools["edit_plan"](str(path), operation, **given)
    assert refused["checked"] is False
    assert all(name in refused["reason"] for name in names), refused
    assert path.read_bytes() == before


def test_a_chat_client_is_told_of_a_stretch_that_does_not_reach_the_line(
    tools: dict[str, Any], path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`edit_plan` took one 3.5 km off, and only `longrun edit choose` looked (ADR 0117)."""
    monkeypatch.setenv("LONGRUN_FIXTURES", str(tmp_path))
    route = Plan.model_validate_json(path.read_text(encoding="utf-8")).route
    mid = [p for p in route.points if 200 <= p.cum_dist_m <= 700]
    away = [(p.lat + 0.03, p.lon) for p in mid]
    done = tools["edit_plan"](
        str(path),
        operation="choose",
        start_m=mid[0].cum_dist_m,
        end_m=mid[-1].cum_dist_m,
        points=away,
    )
    assert done["checked"], done
    [jumps] = [said for said in done["warnings"] if said.startswith("The line jumps ")]
    assert jumps in done["events"]
    [refused] = [tools["edit_plan"](str(path), operation="reroute")["reason"]]
    assert "Replace a stretch of it instead" in refused


def test_a_lock_past_the_end_of_the_plan_is_refused(client: Any, path: Path) -> None:
    before = path.read_bytes()
    past = {"start_m": 100_000, "end_m": 200_000, "reason": "keep"}
    view = _finished(client, client.post("/api/plans/p1/lock", json=past))
    assert view["status"] == "failed", view
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("axis", "body"),
    [
        ("sun", '{"value": {"pivot_c": 500}}'),
        ("grade", '{"value": {"max_climb_pct": 900}}'),
        ("water_gap_max_min", '{"value": NaN}'),
    ],
)
def test_the_server_holds_the_ranges_the_panel_shows(client: Any, axis: str, body: str) -> None:
    before = client.get("/api/profile").json()
    said = client.put(
        f"/api/profile/{axis}", content=body, headers={"content-type": "application/json"}
    )
    assert 400 <= said.status_code < 500, said.text
    assert client.get("/api/profile").json() == before


@pytest.mark.parametrize(("parts", "many"), [("1", False), ("auto", True)])
def test_a_course_one_file_cannot_hold_is_offered_in_parts(
    client: Any, monkeypatch: pytest.MonkeyPatch, parts: str, many: bool
) -> None:
    """The page had one button, whose file lost its turns and whose note named a CLI flag."""
    import io
    import zipfile

    from tests.unit.test_export_course import _long_plan

    import longrun.agent.edits as edits

    monkeypatch.setattr(edits, "load_plan", lambda path: _long_plan())
    got = client.get(f"/api/plans/p1/export/tcx?parts={parts}")
    notes = got.headers["x-longrun-notes"]
    assert got.status_code == 200 and ("--parts auto" in notes) is not many
    if many:
        names = zipfile.ZipFile(io.BytesIO(got.content)).namelist()
        assert names == ["long-1of2.tcx", "long-2of2.tcx"]
        assert 'filename="long.tcx.zip"' in got.headers["content-disposition"]
    assert client.get("/api/plans/p1/export/gpx?parts=auto").status_code == 422
