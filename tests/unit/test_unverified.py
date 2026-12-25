"""What nobody could settle about a supplied line, on every surface that prints flags.

An unverified stretch has no flag, so a surface that prints flags, or counts them, or says a check
was skipped, has to be told to say it. MCP was not: a run through a bus tunnel came back from
`repair` with comfort flags alone, and `gpx_verify` said `passed: true`.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from tests.unit.test_confirm import (
    StreetEngine,
    _both,
    _hostility,
    _route,
    _wander,
)
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.export.sheet_html import render_html
from longrun.core.export.sheet_md import render_markdown
from longrun.core.geo.gpx import gpx_write
from longrun.core.models.measurement import FlagKind
from longrun.core.models.plan import Plan
from longrun.core.plan import explain
from longrun.core.plan.diff import result_diff
from longrun.core.plan.unverified import unverified_in

DAY = "2026-03-15"
CLOSED = "on a way closed to runners"
FAST = "on a road past your traffic floor"
PLACE = "km 0.51 to 0.55"


# --- every surface ----------------------------------------------------------------


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SimpleNamespace]:
    """A repair of a noisy legal line beside a private avenue, as the CLI leaves it."""
    home = tmp_path_factory.mktemp("unverified")
    root, out = home / "fixtures", home / "plans" / "p1"
    root.mkdir()
    _both(12).to_file(root / "ways.geojson", driver="GeoJSON")
    given = home / "given.gpx"
    gpx_write(_route(_wander), given)
    with pytest.MonkeyPatch.context() as patch:
        _served(patch, home)
        said = CliRunner().invoke(
            app,
            ["repair", str(given), "--date", DAY, "--utc-offset", "-7", "--fixtures", str(root)]
            + ["--out", str(out), "--rounds", "2"],
        )
    assert said.exit_code == 0, said.output
    yield SimpleNamespace(
        root=root, out=out, given=given, said=said.output, detours=StreetEngine.detours
    )


def _served(patch: pytest.MonkeyPatch, home: Path) -> None:
    patch.setattr("longrun.core.routing.graphhopper.GraphHopperRouter", StreetEngine)
    patch.setattr("longrun.planning._answers", lambda url: True)
    patch.setattr(StreetEngine, "detours", 0)
    patch.setenv("LONGRUN_GRAPHHOPPER_URL", "http://router.invalid")
    patch.setenv("LONGRUN_CACHE_DIR", str(home / "cache"))


@pytest.fixture
def plan(made: SimpleNamespace) -> Plan:
    return Plan.model_validate_json((made.out / "plan.json").read_text(encoding="utf-8"))


@pytest.fixture
def copy(made: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The plan again, for a surface that writes, with the router it was made with."""
    _served(monkeypatch, tmp_path)
    monkeypatch.setenv("LONGRUN_FIXTURES", str(made.root))
    shutil.copytree(made.out, tmp_path / "plans" / "p1")
    return tmp_path / "plans" / "p1" / "plan.json"


def _both_said(text: str) -> None:
    assert CLOSED in text and FAST in text and PLACE in text, text


def test_the_line_did_not_move_and_no_flag_says_it(made: SimpleNamespace, plan: Plan) -> None:
    assert made.detours == 0
    assert not [f for r in plan.results for f in r.flags if f.kind is FlagKind.HARD]
    _both_said("\n".join(plan.warnings))


def test_the_check_is_undecided_and_the_report_has_not_passed(plan: Plan) -> None:
    assert plan.verify is not None
    five = next(c for c in plan.verify.results if c.number == 5)
    assert five.status == "skipped" and five.undecided
    assert not plan.verify.passed and plan.verify.failures == []
    assert "check 5 not settled" in plan.verify.summary() and PLACE in plan.verify.summary()


def test_the_terminal(made: SimpleNamespace) -> None:
    _both_said(made.said)


@pytest.mark.parametrize("command", ["repair", "refresh", "summary", "chat"])
def test_the_other_commands(made: SimpleNamespace, copy: Path, command: str) -> None:
    fixtures = ["--fixtures", str(made.root)]
    asked = {
        "repair": ["repair", str(made.given), "--date", DAY, "--score-only", *fixtures],
        "refresh": ["refresh", str(copy), "--date", "2026-03-16", *fixtures],
        "summary": ["summary", str(copy)],
        "chat": ["chat", str(copy), "explain the plan"],
    }[command]
    said = CliRunner().invoke(app, asked)
    assert said.exit_code == 0, said.output
    _both_said(said.output)


def test_both_sheets(plan: Plan) -> None:
    text = render_markdown(plan)
    _both_said(text)
    assert "neither flagged nor cleared" in text
    assert "- LTS 4 segments: 0" in text and "- not in the LTS figures: " in text
    page = render_html(plan)
    _both_said(page)
    assert 'class="pill unverified"' in page and "not verified: may be on it" in page
    # Both maps: the drawing, and what `sheet.js` puts on the live one. That it does is
    # `ui/gestures/sheet.spec.ts`'s to see.
    doubted = {sid for each in unverified_in(plan) for sid in each.segment_ids}
    dashed = re.findall(r'stroke-dasharray="2 5"><title>(s\d+): [^<]*, unverified: ', page)
    assert doubted and set(dashed) == doubted
    data = re.search(r'id="sheet-data">(.*?)</script>', page, re.S)
    assert data is not None
    on_the_map = json.loads(data[1])["unverified"]
    assert {each["id"] for each in on_the_map} == doubted
    assert all("unverified" in each["text"] for each in on_the_map)


def test_the_metrics_do_not_count_it_as_none(copy: Path) -> None:
    said = CliRunner().invoke(app, ["metrics", str(copy)])
    assert "LTS 4 segments 0" in said.output and "not in the LTS figures: " in said.output


@pytest.mark.parametrize("drawn", [True, False])
def test_repairing_a_stored_plan_asks_about_its_line_unless_a_router_drew_it(
    made: SimpleNamespace, copy: Path, tmp_path: Path, drawn: bool
) -> None:
    """The file leaves out the way each point was drawn on, so `repair plan.json` took a line
    the router drew for a runner's own, and its hard traffic flags came back unverified."""
    stored = Plan.model_validate_json(copy.read_text(encoding="utf-8"))
    stored = stored.model_copy(update={"drawn_on_ways": drawn})
    copy.write_text(stored.model_dump_json(), encoding="utf-8")
    out = tmp_path / "again"
    said = CliRunner().invoke(
        app,
        ["repair", str(copy), "--score-only", "--fixtures", str(made.root), "--out", str(out)],
    )
    assert said.exit_code == 0, said.output
    again = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    hard = {f.scorer for r in again.results for f in r.flags if f.kind is FlagKind.HARD}
    assert hard == ({"legality", "segment_hostility"} if drawn else set())
    assert bool(unverified_in(again)) is not drawn
    assert again.drawn_on_ways is drawn


def test_an_explanation_of_the_plan_a_segment_and_a_topic(plan: Plan) -> None:
    _both_said("\n".join(explain.explain_plan(plan)))
    legality = plan.result("legality")
    assert legality is not None
    doubted = next(m.segment_id for m in legality.measurements if m.values.get("unverified"))
    segment = next(s for s in plan.segments if s.id == doubted)
    lines = "\n".join(explain.explain_segment(plan, segment))
    _both_said(lines)
    assert "Nothing is flagged here" not in lines
    for scorer, words in (("legality", CLOSED), ("segment_hostility", FAST)):
        said = "\n".join(explain.explain_topic(plan, scorer))
        assert words in said and "nothing passed a threshold" not in said


def test_a_flag_that_became_a_doubt_is_not_reported_as_gone_and_nothing_else(plan: Plan) -> None:
    now = plan.result("legality")
    assert now is not None
    flagged = _hostility(_route(_wander), _both(12), None).model_copy(update={"name": "legality"})
    line = result_diff([flagged], [now]).summary()
    assert "+" in line and "unverified" in line


@pytest.fixture
def tools(copy: Path) -> dict[str, Any]:
    pytest.importorskip("mcp.server.mcpserver", reason="the `tools` extra is not installed")
    from longrun.tools.server import build_server

    return {tool.name: tool.fn for tool in build_server()._tool_manager.list_tools()}


def test_mcp_repair_and_refresh_and_edit(
    made: SimpleNamespace, copy: Path, tools: dict[str, Any], tmp_path: Path
) -> None:
    repaired = tools["repair"](
        gpx_path=str(made.given), date=DAY, out_dir=str(tmp_path / "again"), score_only=True
    )
    assert repaired["checked"], repaired
    _both_said("\n".join(repaired["warnings"]))
    assert "check 5 not settled" in repaired["verify"]
    refreshed = tools["refresh_plan"](plan_path=str(copy), date="2026-03-16")
    _both_said("\n".join(refreshed["warnings"]))
    _both_said("\n".join(refreshed["changed"]))
    edited = tools["edit_plan"](plan_path=str(copy), operation="lock", start_m=0, end_m=100)
    assert edited["checked"], edited
    _both_said("\n".join(edited["warnings"]))


def test_mcp_verify_has_not_passed_and_says_where(
    made: SimpleNamespace, tools: dict[str, Any]
) -> None:
    said = tools["gpx_verify"](gpx_path=str(made.given), date=DAY)
    five = next(c for c in said["checks"] if c["number"] == 5)
    assert said["passed"] is False
    assert five["status"] == "skipped" and PLACE in five["detail"]
    _both_said("\n".join(said["unverified"]))


def test_mcp_explains_it_and_each_scorer_says_its_own(
    made: SimpleNamespace, copy: Path, tools: dict[str, Any]
) -> None:
    _both_said("\n".join(tools["explain_plan"](plan_path=str(copy))["lines"]))
    for name, words in (("legality", CLOSED), ("segment_hostility", FAST)):
        said = tools[name](gpx_path=str(made.given), date=DAY)
        assert said["flags"] == [] and words in said["unverified"][0]


def test_the_api(copy: Path) -> None:
    pytest.importorskip("fastapi", reason="the `api` extra is not installed")
    from fastapi.testclient import TestClient

    from longrun.api.app import create_app
    from longrun.jobs.runner import JobRunner, JobStore

    plans = copy.parents[1]
    with (
        JobRunner(JobStore(plans.parent / "jobs"), max_workers=1) as jobs,
        TestClient(create_app(jobs, plans_dir=plans)) as client,
    ):
        held = client.get("/api/plans/p1").json()
        _both_said("\n".join(held["warnings"]))
        five = next(c for c in held["verify"]["results"] if c["number"] == 5)
        assert five["undecided"] and PLACE in five["detail"]
        told = client.post("/api/plans/p1/messages", json={"text": "explain the plan"})
        assert told.status_code == 200, told.text
        _both_said(told.json()["text"])
        versions = client.get("/api/plans/p1/versions").json()
        assert versions[-1]["unverified"] > 0 and versions[-1]["hard"] == 0


def test_a_course_has_no_place_for_a_flag_and_so_none_for_a_doubt(copy: Path) -> None:
    """Flags are not put in a GPX, a TCX or a FIT, hard ones included, so nothing is missing
    there that a flag would have said. If one ever is, a doubt belongs beside it."""
    from longrun.core.export.formats import export_plan

    held = json.loads(copy.read_text(encoding="utf-8"))
    flag = {"scorer": "legality", "segment_id": held["segments"][0]["id"], "kind": 1, "tier": 0}
    flag |= {"severity": 1.0, "reason_code": "access_no", "detail": "tagged access=no"}
    next(r for r in held["results"] if r["name"] == "legality")["flags"] = [flag]
    held["residual_flags"] = [flag]
    body = export_plan(Plan.model_validate(held), "gpx").body.decode()
    assert "access" not in body and "closed to runners" not in body
