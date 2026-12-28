"""Region files, the data folder and terrain, from whatever folder a door was opened in (ADR 0148).

A chat client starts `longrun serve` in a folder of its own choosing. From there a Boston route was
sent to the Bay Area's router, and a plan in San Francisco had no map and said that no built region
contained it.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from longrun.core.data import where
from longrun.core.data.rasters import STAGED_INDEX, terrain_root
from longrun.core.data.where import checkout, data_dir, no_terrain, regions_dir, terrain_dir

REPO = Path(__file__).resolve().parents[2]
BOSTON = [[42.3554, -71.0640], [42.3601, -71.0589]]
ENDS = {"start": "42.3554,-71.0640", "end": "42.3601,-71.0589"}
LINE = "".join(f'<trkpt lat="{lat}" lon="{lon}"/>' for lat, lon in BOSTON)


@pytest.fixture
def elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty folder, and nothing said about where anything is."""
    folder = tmp_path / "elsewhere"
    folder.mkdir()
    monkeypatch.chdir(folder)
    monkeypatch.delenv("LONGRUN_TERRAIN_DIR", raising=False)
    return folder


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout the package lies in, with a region's files, frozen layers and terrain."""
    root = tmp_path / "installed"
    _fill(root)
    monkeypatch.setattr(where, "checkout", lambda: root)
    return root


def _fill(root: Path) -> None:
    (root / "deploy/regions").mkdir(parents=True)
    (root / "deploy/regions/routers.yaml").write_text("here:\n  port: 9100\n", encoding="utf-8")
    (root / "data/terrain/here").mkdir(parents=True)
    (root / "data/terrain/here" / STAGED_INDEX).write_text("{}", encoding="utf-8")


#: Each kind: its finder, its variable, and where it is in a checkout.
KINDS = [
    (regions_dir, "LONGRUN_REGIONS_DIR", "deploy/regions"),
    (data_dir, "LONGRUN_DATA_DIR", "data"),
    (terrain_dir, "LONGRUN_TERRAIN_DIR", "data/terrain"),
]


@pytest.mark.parametrize(("find", "variable", "relative"), KINDS)
def test_the_variable_then_this_folder_then_the_checkout(
    find: Any,
    variable: str,
    relative: str,
    elsewhere: Path,
    installed: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert find() == installed / relative
    _fill(elsewhere)
    assert find() == Path(relative), "as it was before anything else was looked in"
    monkeypatch.setenv(variable, "~/mine")
    assert find() == Path.home() / "mine", "taken at its word, though nothing is there"


@pytest.mark.parametrize(("find", "variable", "relative"), KINDS)
def test_with_nothing_anywhere_it_is_the_folder_of_before(
    find: Any, variable: str, relative: str, elsewhere: Path
) -> None:
    assert find() == Path(relative)


def test_an_option_comes_before_every_variable(
    elsewhere: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LONGRUN_DATA_DIR", "/data-dir")
    assert data_dir() == Path("/data-dir")
    monkeypatch.setenv("LONGRUN_FIXTURES", "/frozen")
    assert data_dir() == Path("/frozen")
    assert data_dir(Path("given")) == Path("given")
    assert regions_dir(Path("given")) == Path("given")


def test_the_data_folder_takes_the_terrain_with_it(
    elsewhere: Path, installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LONGRUN_DATA_DIR", "/big/data")
    assert terrain_dir() == Path("/big/data/terrain")
    monkeypatch.setenv("LONGRUN_TERRAIN_DIR", "/fast/terrain")
    assert terrain_dir() == Path("/fast/terrain")


def test_a_folder_that_is_only_called_data_is_not_ours(elsewhere: Path, installed: Path) -> None:
    """`/data` on many a server, and a chat client starts in `/`."""
    (elsewhere / "data/projects").mkdir(parents=True)
    (elsewhere / "data/notes.txt").write_text("x", encoding="utf-8")
    assert data_dir() == installed / "data"
    (elsewhere / "data/ways.gpkg").write_bytes(b"")
    assert data_dir() == Path("data"), "frozen layers are"


def test_this_package_knows_the_checkout_it_lies_in() -> None:
    assert checkout() == REPO


def test_a_build_stages_where_it_did(
    elsewhere: Path, installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reading looks further than the folder it is started in. Writing does not."""
    monkeypatch.setenv("LONGRUN_DATA_DIR", "/big/data")
    assert terrain_root() == Path("data/terrain")


def test_a_region_is_set_up_in_this_folder_and_not_in_the_checkout(
    elsewhere: Path, installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.cli.main import app

    monkeypatch.setenv("LONGRUN_REGIONS_DIR", str(installed / "deploy/regions"))
    for command in (["router-serve", "here"], ["region-config"]):
        run = CliRunner().invoke(app, command)
        assert run.exit_code == 2, run.output
    assert not (installed / "deploy/graphhopper").exists()


def test_the_settings_readme_gives_a_chat_client_are_ones_that_are_read() -> None:
    text = (REPO / "README.md").read_text(encoding="utf-8")
    block = text.split("## Use it from a chat client", 1)[1].split("```json", 1)[1].split("```")[0]
    server = json.loads(block)["mcpServers"]["longrun"]
    assert server["args"][-2:] == ["longrun", "serve"]
    assert set(server["env"]) <= {variable for _, variable, _ in KINDS}


# --- every door, from an empty folder ----------------------------------------------


def _tool(name: str) -> Any:
    from longrun.tools.base import ToolSettings
    from longrun.tools.server import build_server

    server = build_server(ToolSettings.from_env())
    return next(t.fn for t in server._tool_manager.list_tools() if t.name == name)


def _by_mcp(folder: Path) -> str:
    made = _tool("plan")(**ENDS, date="2027-03-06", out_dir=str(folder / "out"))
    assert made["checked"] is False
    return str(made["reason"])


def _by_command(folder: Path) -> str:
    from longrun.cli.main import app

    ends = ["--from", ENDS["start"], "--to", ENDS["end"]]
    run = CliRunner().invoke(app, ["plan", *ends, "--date", "2027-03-06"])
    assert run.exit_code == 3, run.output
    return run.output


@contextmanager
def closing_down(runner: Any) -> Iterator[None]:
    try:
        yield
    finally:
        runner.shutdown()


def _by_api(folder: Path) -> str:
    from fastapi.testclient import TestClient

    from longrun.api.app import create_app
    from longrun.jobs.runner import JobRunner, JobStore

    plans = folder / "plans"
    runner = JobRunner(JobStore(plans / "jobs"))
    with closing_down(runner), TestClient(create_app(runner, plans_dir=plans)) as client:
        sent = client.post("/api/plans", json={**ENDS, "date": "2027-03-06"})
        assert sent.status_code == 202, sent.text
        for _ in range(600):
            job = client.get(f"/api/jobs/{sent.json()['job_id']}").json()
            if job["status"] not in ("queued", "running"):
                return " ".join(str(event) for event in job["events"])
            time.sleep(0.05)
    raise AssertionError("the job did not end")


DOORS = [_by_mcp, _by_command, _by_api]


@pytest.mark.parametrize("door", DOORS)
def test_a_boston_plan_goes_to_bostons_router(
    door: Any, elsewhere: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(where, "checkout", lambda: REPO)
    monkeypatch.setenv("LONGRUN_GRAPHHOPPER_URL_BOSTON", "http://127.0.0.1:2")
    said = door(elsewhere)
    assert "http://127.0.0.1:2" in said and "regions are read from" not in said.lower()


@pytest.mark.parametrize("door", DOORS)
def test_with_no_region_file_every_door_says_where_it_looked_and_what_to_set(
    door: Any, elsewhere: Path
) -> None:
    said = door(elsewhere).replace("\\\\", "\\")  # as JSON writes a Windows path
    assert str(elsewhere / "deploy/regions") in said and "LONGRUN_REGIONS_DIR" in said
    assert "no built region" not in said


def test_a_tool_that_asks_a_router_says_so_too(elsewhere: Path) -> None:
    gpx = elsewhere / "line.gpx"
    gpx.write_text(
        '<gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1" creator="t">'
        f"<trk><trkseg>{LINE}</trkseg></trk></gpx>",
        encoding="utf-8",
    )
    path = {"gpx_path": str(gpx)}
    said = {
        "route": _tool("route")(points=BOSTON)["reason"],
        "cue_sheet": _tool("cue_sheet")(**path)["reason"],
        "map_match": _tool("map_match")(**path)["reason"],
        "region_status": _tool("region_status")()["reason"],
        # It asks none, and has no map to measure by.
        "crossings": " ".join(_tool("crossings")(**path, date="2027-03-06")["notes"]),
    }
    for name, reason in said.items():
        assert str(elsewhere / "deploy/regions") in reason, name
        assert "LONGRUN_REGIONS_DIR" in reason, name


def test_a_sheet_does_not_say_no_region_holds_a_run_when_none_was_looked_in(
    elsewhere: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.runtime import _in_no_region

    assert "no built region" not in _in_no_region()
    monkeypatch.setattr(where, "checkout", lambda: REPO)
    assert _in_no_region() == "no built region contains this route"


def test_missing_terrain_is_said_with_the_folder(elsewhere: Path) -> None:
    said = no_terrain() or ""
    assert str(elsewhere / "data/terrain") in said and "LONGRUN_TERRAIN_DIR" in said
    _fill(elsewhere)
    assert no_terrain() is None


def test_the_region_a_page_reads_of_is_the_checkouts(
    elsewhere: Path, installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its config and graph too: they were looked for in the folder the server was started in."""
    from types import SimpleNamespace

    from longrun.regions import build, freshness, state, status

    asked: dict[str, Any] = {}

    def graph(spec: Any, connection: Any, **given: Any) -> tuple[str, str]:
        asked.update(given)
        return state.STALE, "behind"

    monkeypatch.setattr(freshness, "ages", lambda connection, spec, **_: [])
    monkeypatch.setattr(state, "graph_state", graph)
    monkeypatch.setattr("longrun.core.data.gtfs.feed_gaps", lambda connection, region: [])
    monkeypatch.setattr(
        build.RegionSpec, "load", classmethod(lambda cls, path: SimpleNamespace(name=path.stem))
    )
    now = status.region_now(None, regions_dir() / "here.yaml")
    assert asked == {"root": installed, "terrain": installed / "data/terrain"}
    assert now.renew is not None
    config = Path("deploy/regions/here.yaml")
    assert now.renew.startswith(f"uv run --directory {installed} longrun build-region {config}")


def test_health_says_what_is_missing(elsewhere: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from longrun.api.app import create_app

    with TestClient(create_app(plans_dir=elsewhere / "plans")) as client:
        body = client.get("/api/health").json()
        assert str(elsewhere / "deploy/regions") in body["regions_missing"]
        assert str(elsewhere / "data/terrain") in body["terrain_missing"]
        monkeypatch.setattr(where, "checkout", lambda: REPO)
        body = client.get("/api/health").json()
    assert body["regions_missing"] is None
    assert body["regions"] == str(REPO / "deploy/regions")
