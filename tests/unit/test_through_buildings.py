"""A line through buildings or over water is said on every surface that takes one (ADR 0124, 0157).

The rule itself is in `test_matching.py`. This is that `repair`, `refresh`, `edit choose` and MCP's
`gpx_verify` ask it, over a town whose streets the line crosses and never follows.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import LineString, box
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.geo.gpx import gpx_write, normalize
from longrun.core.models.geometry import Route
from longrun.core.models.plan import Plan

LAT, LON = 39.05, -94.59
UP, EAST = 1 / 111_000, 1 / 86_500
DAY = "2026-03-15"
SAID = "This line goes through buildings for "


def _at(x: float, y: float) -> tuple[float, float]:
    return LON + x * EAST, LAT + y * UP


def _line(path: Path, *metres: tuple[float, float]) -> Path:
    points = normalize([(lat, lon, None) for lon, lat in (_at(x, y) for x, y in metres)])
    gpx_write(Route(id="town", points=points), path)
    return path


@pytest.fixture
def town(tmp_path: Path) -> Path:
    """An east-west street, cross streets every 28 m, and houses along a line 60 m north of it."""
    streets = [[_at(-50, 0), _at(850, 0)], *([_at(x, 0), _at(x, 100)] for x in range(0, 801, 28))]
    ways = {"way_id": range(1, len(streets) + 1), "highway": ["residential"] * len(streets)}
    frame = gpd.GeoDataFrame(ways, geometry=[LineString(each) for each in streets], crs=4326)
    root = tmp_path / "fixtures"
    root.mkdir()
    frame.to_file(root / "ways.geojson", driver="GeoJSON")
    houses = [box(*_at(200, 45), *_at(500, 75))]
    gpd.GeoDataFrame({"height_m": [6.0]}, geometry=houses, crs=4326).to_file(
        root / "buildings.geojson", driver="GeoJSON"
    )
    return root


def _run(*args: str) -> str:
    said = CliRunner().invoke(app, list(args))
    assert said.exit_code == 0, said.output
    return said.output


def _repaired(town: Path, given: Path, out: Path) -> Path:
    told = ("--date", DAY, "--utc-offset", "-6", "--fixtures", str(town), "--out", str(out))
    _run("repair", str(given), "--score-only", *told)
    return out / "plan.json"


def _plan(path: Path) -> Plan:
    return Plan.model_validate_json(path.read_text(encoding="utf-8"))


def _failed(plan: Plan) -> set[int]:
    assert plan.verify is not None
    return {check.number for check in plan.verify.failures}


def test_a_supplied_line_and_a_refresh_of_it_say_so(town: Path, tmp_path: Path) -> None:
    given = _line(tmp_path / "through.gpx", *((x, 60) for x in range(0, 785, 20)))
    path = _repaired(town, given, tmp_path / "out")
    plan = _plan(path)
    assert not _failed(plan) & {2, 3}, "no check looks between the points"
    [said] = [text for text in plan.warnings if text.startswith(SAID)]
    assert "for 300 m" in said
    assert SAID in _run("refresh", str(path), "--fixtures", str(town))
    assert [text for text in _plan(path).warnings if text.startswith(SAID)] == [said]


def test_a_chosen_stretch_says_so_and_two_points_of_it_are_a_gap(
    town: Path, tmp_path: Path
) -> None:
    given = _line(tmp_path / "street.gpx", *((x, 0) for x in range(0, 801, 20)))
    path = _repaired(town, given, tmp_path / "out")
    assert not [text for text in _plan(path).warnings if text.startswith(SAID)]
    copy = path.with_name("dense.json")
    copy.write_bytes(path.read_bytes())

    def choose(plan: Path, stretch: Path) -> Plan:
        cut = ("--from-m", "100", "--to-m", "700", "--alternative", str(stretch))
        _run("edit", "choose", str(plan), *cut, "--fixtures", str(town))
        return _plan(plan)

    dense = _line(tmp_path / "dense.gpx", (112, 0), *((x, 60) for x in range(112, 700, 20)))
    assert [text for text in choose(copy, dense).warnings if text.startswith(SAID)]
    assert 3 in _failed(choose(path, _line(tmp_path / "two.gpx", (112, 60), (700, 60))))


def test_mcp_repair_of_a_stored_plan_keeps_what_is_said_of_a_jump(
    town: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mcp.server.mcpserver", reason="the `tools` extra is not installed")
    from longrun.tools.server import build_server

    given = _line(tmp_path / "street.gpx", *((x, 0) for x in range(0, 801, 20)))
    path = _repaired(town, given, tmp_path / "out")
    aside = _line(tmp_path / "aside.gpx", *((x, 80) for x in range(110, 700, 20)))
    cut = ("--from-m", "100", "--to-m", "700", "--alternative", str(aside))
    _run("edit", "choose", str(path), *cut, "--fixtures", str(town))
    jumps = [text for text in _plan(path).warnings if text.startswith("The line jumps ")]
    assert jumps

    monkeypatch.setenv("LONGRUN_FIXTURES", str(town))
    tools: dict[str, Any] = {t.name: t.fn for t in build_server()._tool_manager.list_tools()}
    done = tools["repair"](gpx_path=str(path), out_dir=str(tmp_path / "again"), score_only=True)
    assert done["checked"], done
    again = _plan(Path(done["plan_path"]))
    assert [text for text in again.warnings if text.startswith("The line jumps ")] == jumps

    # So does the plan's own GPX, handed back into the plan's own folder (review #136).
    again = _plan(_repaired(town, path.with_name("course.gpx"), path.parent))
    assert [text for text in again.warnings if text.startswith("The line jumps ")] == jumps


def test_mcp_says_so_beside_the_checks_that_pass(
    town: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mcp.server.mcpserver", reason="the `tools` extra is not installed")
    from longrun.tools.server import build_server

    monkeypatch.setenv("LONGRUN_FIXTURES", str(town))
    tools: dict[str, Any] = {t.name: t.fn for t in build_server()._tool_manager.list_tools()}
    given = _line(tmp_path / "through.gpx", *((x, 60) for x in range(0, 785, 20)))
    said = tools["gpx_verify"](gpx_path=str(given), date=DAY)
    assert [each for each in said["unverified"] if each.startswith(SAID)]


def test_a_line_over_water_is_said_in_the_same_places(
    town: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0157. Its points are near streets here, so that no check fails on them."""
    pond = [box(*_at(560, 45), *_at(700, 75))]
    gpd.GeoDataFrame({"kind": ["inland"]}, geometry=pond, crs=4326).to_file(
        town / "water_areas.geojson", driver="GeoJSON"
    )
    wet = "This line is in the water for 140 m"
    given = _line(tmp_path / "through.gpx", *((x, 60) for x in range(0, 785, 20)))
    path = _repaired(town, given, tmp_path / "out")
    assert not _failed(_plan(path)) & {2, 3}
    [said] = [text for text in _plan(path).warnings if text.startswith(wet)]
    assert "at km 0.6 to 0.7." in said
    _run("refresh", str(path), "--fixtures", str(town))
    assert said in _plan(path).warnings

    pytest.importorskip("mcp.server.mcpserver", reason="the `tools` extra is not installed")
    from longrun.tools.server import build_server

    monkeypatch.setenv("LONGRUN_FIXTURES", str(town))
    tools: dict[str, Any] = {t.name: t.fn for t in build_server()._tool_manager.list_tools()}
    assert said in tools["gpx_verify"](gpx_path=str(given), date=DAY)["unverified"]
