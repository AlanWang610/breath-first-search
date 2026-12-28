"""Whether what a region is made of has fallen behind what it was made from (ADR 0088).

The rule under test: "current" is said only of something that was looked for, found, and holds
the vintages that are here now. Everything else has a word of its own and an exit code of 1.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.regions import state
from longrun.regions.build import BuildContext, BuildManifest, RegionSpec, StepRecord, behind

DAY = "2026-12-20T00:00:00Z"
LEVELS = f"{DAY}+lts1"
GROUND = "3dep-13@2024-04-08"


@pytest.fixture
def region(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A region built from one extract, whole. A test moves one thing and asks."""
    from longrun.core.data import osm
    from longrun.regions import lts, terrain

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LONGRUN_TERRAIN_ROOT", raising=False)
    here: dict[str, Any] = {"extract": DAY, "loaded": DAY, "levels": LEVELS, "volumes": None}
    here["ground"] = GROUND
    monkeypatch.setattr(osm, "extract_vintage", lambda path: here["extract"])
    monkeypatch.setattr(state, "loaded_osm", lambda connection, name: here["loaded"])
    monkeypatch.setattr(lts, "recorded_vintage", lambda connection, name: here["levels"])
    monkeypatch.setattr(
        lts,
        "current_vintage",
        lambda connection, name, extract: f"{extract}+lts1{here['volumes'] or ''}",
    )
    monkeypatch.setattr(
        terrain,
        "held_ground",
        lambda *_, **__: here["ground"] and (Path("dem.tif"), here["ground"]),
    )

    regions = Path("deploy/regions")
    regions.mkdir(parents=True)
    ring = [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
    (regions / "here.geojson").write_text(json.dumps({"type": "Polygon", "coordinates": [ring]}))
    (regions / "here.yaml").write_text(
        "name: here\npolygon: here.geojson\nosm_extract: here.osm.pbf\n"
    )
    for near in (Path("here.osm.pbf"), regions / "here.osm.pbf"):
        near.write_bytes(b"pbf")
    (regions / "routers.yaml").write_text("here:\n  port: 8993\n  xmx: 2g\n")
    config = Path("deploy/graphhopper/config-here-lts.yml")
    config.parent.mkdir(parents=True)
    config.write_text(
        "graphhopper:\n  datareader.file: data/osm/here-lts.osm.pbf\n"
        "  graph.location: data/graphhopper/here-gh\n  graph.elevation.provider: hgt\n"
    )
    graph = Path("data/graphhopper/here-gh")
    graph.mkdir(parents=True)
    (graph / "properties").write_text("whole")
    (graph / "longrun-graph.json").write_text(json.dumps({"graph": LEVELS, "elevation": GROUND}))
    return here


def _spec() -> RegionSpec:
    return RegionSpec.load(Path("deploy/regions/here.yaml"))


def _graph() -> tuple[str, str]:
    return state.graph_state(_spec(), None)


def test_a_graph_of_what_is_here_is_current(region: dict[str, Any]) -> None:
    assert _graph() == ("current", f"{Path('data/graphhopper/here-gh')}, of {LEVELS}")


def test_a_graph_without_a_value_its_config_asks_for_is_behind(region: dict[str, Any]) -> None:
    """ADR 0133: the next build makes it again, and until then the graph answers as it did."""
    config = Path("deploy/graphhopper/config-here-lts.yml")
    config.write_text(config.read_text() + "  graph.encoded_values: lts, no_sidewalk\n")
    held = Path("data/graphhopper/here-gh/properties.txt")
    assert _graph()[0] == "current", "one that does not say what it holds is taken at its word"
    held.write_text('graph.encoded_values=["{\\"name\\":\\"lts\\"}"]')
    word, why = _graph()
    assert word == "STALE" and "before its config asked for no_sidewalk" in why
    held.write_text(
        'graph.encoded_values=["{\\"name\\":\\"lts\\"}","{\\"name\\":\\"no_sidewalk\\"}"]'
    )
    assert _graph()[0] == "current"


@pytest.mark.parametrize(
    ("moved", "to", "word", "why"),
    [
        ("levels", "2026-12-24T00:00:00Z+lts1", "STALE", "the levels here are of 2026-12-24"),
        ("extract", "2026-12-24T00:00:00Z", "STALE", "would be of 2026-12-24"),
        ("volumes", "+aadt2025", "STALE", "would be of 2026-12-20T00:00:00Z+lts1+aadt2025"),
        ("ground", "3dep-13@2026-01-01", "STALE", "the ground here is 3dep-13@2026-01-01"),
        ("ground", None, "unknown", "that ground is not staged here"),
        ("levels", None, "unknown", "no levels are loaded"),
    ],
)
def test_a_graph_older_than_anything_it_was_made_from_is_not(
    region: dict[str, Any], moved: str, to: str | None, word: str, why: str
) -> None:
    region[moved] = to
    said, because = _graph()
    assert said == word and why in because


def test_a_machine_that_cannot_read_an_extract_says_so_and_does_not_fail(
    region: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a machine that builds regions has osmium, and `region-status` ended in a traceback
    on one with an extract and without it."""
    from longrun.core.data import osm

    def no_osmium(path: Path) -> str:
        raise ModuleNotFoundError("No module named 'osmium'", name="osmium")

    monkeypatch.setattr(osm, "extract_vintage", no_osmium)
    word, why = _graph()
    assert word == "unknown" and f"of {LEVELS}" in why
    assert "osmium" in why and why.endswith("uv sync --extra ingest")


def test_no_graph_half_a_graph_and_one_that_does_not_say_are_three_things(
    region: dict[str, Any],
) -> None:
    graph = Path("data/graphhopper/here-gh")
    (graph / "longrun-graph.json").unlink()
    assert _graph()[0] == "unknown" and "does not say" in _graph()[1]
    (graph / "properties").unlink()
    assert _graph() == ("missing", f"an unfinished graph at {graph}")
    graph.rmdir()
    assert _graph() == ("missing", f"no graph at {graph}")


def test_a_finished_step_is_behind_when_its_input_has_moved(region: dict[str, Any]) -> None:
    spec = _spec()
    ctx = BuildContext(
        spec=spec,
        connection=None,
        manifest=BuildManifest(region="here"),
        manifest_path=Path("b.json"),
    )
    done = StepRecord(status="done", built_from=DAY)
    steps = ("layers", "speed_surveys", "hpms", "way_lts", "graph")
    assert [behind(ctx, step, done) for step in steps] == [None] * 5
    assert "no " in str(behind(ctx, "terrain", done)), "a staged index that is not there"

    region["extract"] = "2026-12-24T00:00:00Z"
    moved = [step for step in steps if behind(ctx, step, done)]
    assert moved == ["layers", "way_lts", "graph"]
    region["loaded"] = "2026-12-24T00:00:00Z"
    moved = [step for step in steps if behind(ctx, step, done)]
    assert moved == ["speed_surveys", "hpms", "way_lts", "graph"]


# --- region-status -----------------------------------------------------------


class _Connection:
    """No row in any table, as for a region that was never built."""

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    cursor = __enter__

    def execute(self, *_: Any) -> None: ...

    def fetchone(self) -> tuple[str]:
        return ("meta.layer_vintage",)

    def fetchall(self) -> list[Any]:
        return []


def _status(monkeypatch: pytest.MonkeyPatch) -> Any:
    from longrun.cli import region as cli

    monkeypatch.setattr(cli, "_connect", lambda dsn: _Connection())
    return CliRunner().invoke(app, ["region-status", "here"])


def test_a_region_never_built_says_so_and_does_not_exit_0(
    region: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """It printed "nothing loaded" and exited 0, which a scheduled job reads as fine."""
    result = _status(monkeypatch)
    assert result.exit_code == 1
    assert "osm: missing, not loaded" in result.output and "terrain: missing" in result.output
    assert "current" not in result.output.replace("graph: current", "")


@pytest.mark.parametrize(
    ("graph", "code"), [("current", 0), ("STALE", 1), ("missing", 1), ("unknown", 1)]
)
def test_the_exit_code_is_0_only_when_everything_is_current(
    region: dict[str, Any], monkeypatch: pytest.MonkeyPatch, graph: str, code: int
) -> None:
    from longrun.regions import freshness

    monkeypatch.setattr(freshness, "ages", lambda connection, spec, **_: [])
    monkeypatch.setattr(state, "graph_state", lambda spec, connection, **_: (graph, "because"))
    result = _status(monkeypatch)
    assert result.exit_code == code and f"graph: {graph}, because" in result.output
    assert ("--only graph --force" in result.output) == (graph == "unknown")


def test_what_a_build_did_not_believe_is_printed_kept_and_read_back(
    region: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step is done and the region current, so nothing else would say so."""
    from longrun.core.data import gtfs
    from longrun.regions import build

    refused = "HPMS posted speeds of MO not taken off the interstates: 60 of the 100"
    halves = {"here": ["gtfs c-tran has departures and no stop"]}
    step = StepRecord(status="done", detail="volumes", warnings=[refused])
    monkeypatch.setitem(build.STEP_FUNCTIONS, "hpms", lambda ctx: step)
    monkeypatch.setattr(gtfs, "feed_gaps", lambda connection, name: halves[name])
    said: list[str] = []
    manifest = Path("deploy/regions/here.build.json")
    build.build_region(_spec(), None, manifest, only=["hpms"], log=said.append)
    assert f"  warning: {refused}" in said

    result = _status(monkeypatch)
    assert result.output.count(refused) == 1
    assert result.output.count(f"warning: {halves['here'][0]}") == 1

    held = json.loads(manifest.read_text(encoding="utf-8"))
    report = f"warning: {halves['here'][0]}"
    held["steps"]["coverage_report"] = {"status": "done", "detail": report}
    manifest.write_text(json.dumps(held), encoding="utf-8")
    assert _status(monkeypatch).output.count(report) == 1, "said once, whoever saw it first"


def test_a_fresh_feed_that_has_not_begun_is_not_current_alone() -> None:
    """BART's file was a day old and "current", and had nothing in it before 11 January."""
    from datetime import date

    from longrun.regions.freshness import Age

    feeds = Age("gtfs", date(2026, 12, 25), 0, 7, ("gtfs-bart@72",))
    assert feeds.line().startswith("gtfs: current, as of 2026-12-25")
    why = ("for bart its calendar begins 2027-01-11", "for vine its calendar ended 2026-12-20")
    late = Age("gtfs", date(2026, 12, 25), 0, 7, ("gtfs-bart@72",), but=why)
    assert late.line().startswith(f"gtfs: current, but {why[0]} and {why[1]}, as of 2026-12-25")
    assert late.state == "current", "fetching it again gives the same file"


# --- the build's graph step ----------------------------------------------------


def test_an_import_that_fails_in_a_build_is_tried_again_by_the_next(
    region: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """It was recorded `blocked`, which counts as complete: nothing ever tried it again."""
    from longrun.regions import build, graphhopper, lts, tags, terrain

    class Tagged:
        roads = missing = no_sidewalk = 0

    class Rolled:
        def rollback(self) -> None: ...

    def fails(*_: Any, **__: Any) -> Path:
        raise graphhopper.ImportFailed(137, "the import exited 137 and left no graph")

    monkeypatch.setattr(terrain, "graph_ground", lambda *_, **__: (Path("dem.tif"), GROUND))
    monkeypatch.setattr(graphhopper, "require_importer", lambda: Path("java"))
    monkeypatch.setattr(graphhopper, "build_graph", fails)
    monkeypatch.setattr(tags, "tag_extract", lambda *_, **__: Tagged())
    monkeypatch.setattr(lts, "lookup", lambda connection: {})
    Path("data/osm").mkdir(parents=True)
    region["levels"] = region["extract"] = "2026-12-24T00:00:00Z"
    region["levels"] += "+lts1"
    ctx = BuildContext(
        spec=_spec(),
        connection=Rolled(),
        manifest=BuildManifest(region="here"),
        manifest_path=Path("b.json"),
        log=lambda _: None,
    )
    record = build.step_graph(ctx)
    assert record.status == "failed" and "exited 137" in record.detail and not record.complete
    assert Path("data/osm/here-lts.osm.pbf.from").read_text().strip() == region["levels"]


def test_a_graph_is_never_built_with_another_days_levels(region: dict[str, Any]) -> None:
    from longrun.regions import build

    region["extract"] = "2026-12-24T00:00:00Z"
    ctx = BuildContext(
        spec=_spec(),
        connection=None,
        manifest=BuildManifest(region="here"),
        manifest_path=Path("b.json"),
    )
    record = build.step_graph(ctx)
    assert record.status == "failed" and "run the way_lts step first" in record.detail


def test_a_specs_paths_are_its_own_and_not_the_current_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build of a copy of `deploy/` inside a checkout wrote its feeds over the checkout's."""
    regions = tmp_path / "checkout/data/copy/deploy/regions"
    regions.mkdir(parents=True)
    for name in ("kcmetro.yaml", "kcmetro.geojson"):
        shutil.copy(Path("deploy/regions") / name, regions / name)
    live = tmp_path / "checkout/data/osm/kcmetro.osm.pbf"
    live.parent.mkdir()
    live.touch()
    at = tmp_path / "checkout/data/copy"
    monkeypatch.chdir(at)
    spec = RegionSpec.load(Path("deploy/regions/kcmetro.yaml"))
    assert spec.osm_extract == at / "data/osm/kcmetro.osm.pbf"
    assert all(feed.path.is_relative_to(at) for feed in spec.gtfs.values())


class _Holding:
    """A connection to a database that has parks in the box, or none."""

    def __init__(self, parks: bool) -> None:
        self.parks, self.rolled = parks, 0

    def rollback(self) -> None:
        self.rolled += 1

    def cursor(self) -> _Holding:
        return self

    def __enter__(self) -> _Holding:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, *_: object) -> None:
        return None

    def fetchone(self) -> tuple[bool]:
        return (self.parks,)


def _ctx(connection: Any) -> BuildContext:
    return BuildContext(
        spec=_spec(),
        connection=connection,
        manifest=BuildManifest(region="here"),
        manifest_path=Path("b.json"),
        log=lambda _: None,
    )


def test_parks_are_kept_through_an_outage_and_never_built_without(
    region: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.core.data import padus
    from longrun.core.data.ddl import EmptyAnswer
    from longrun.core.models.geometry import BBox
    from longrun.regions import build

    def down(*_: Any) -> int:
        raise RuntimeError("could not query PAD-US in 3 attempts")

    monkeypatch.setattr(padus, "load_padus", down)
    box = BBox(min_lat=37.0, min_lon=-122.0, max_lat=37.1, max_lon=-121.9)
    with pytest.raises(EmptyAnswer, match="in 3 attempts"):  # What `step_layers` keeps them for.
        build._load_parks(_ctx(_Holding(True)), box)
    with pytest.raises(RuntimeError) as none_held:
        build._load_parks(_ctx(_Holding(False)), box)
    assert not isinstance(none_held.value, EmptyAnswer)


def test_volumes_that_do_not_answer_are_a_failed_step_and_not_the_end_of_the_build(
    region: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from longrun.core.data import national
    from longrun.regions import build, hpms

    def answer(url: str, **_: Any) -> httpx.Response:
        return httpx.Response(
            200, json={"type": "Feature Layer"}, request=httpx.Request("GET", url)
        )

    def down(*_: Any, **__: Any) -> Any:
        raise RuntimeError("could not query it in 3 attempts")

    def pages(*_: Any, get: Any, **__: Any) -> Any:
        return get("https://example.invalid/query", {})

    monkeypatch.setattr(build, "_table_exists", lambda *_: True)
    monkeypatch.setattr(build, "states_touching", lambda _: ["29"])
    monkeypatch.setattr(httpx, "get", answer)
    monkeypatch.setattr(national, "get_json", down)
    monkeypatch.setattr(hpms, "cached_sections", pages)
    record = build.step_hpms(_ctx(None))
    assert record.status == "failed" and "in 3 attempts" in record.detail


@pytest.mark.parametrize("answer", [{"message": "down"}, {"errors": ["x"], "items": []}])
def test_a_tile_index_that_gives_no_list_is_not_ground_nobody_has_flown(
    answer: dict[str, Any],
) -> None:
    from longrun.regions.terrain import find_lidar

    with pytest.raises(ValueError, match="gave no list of tiles"):
        find_lidar((-122.0, 37.0, -121.9, 37.1), lambda *_: answer)
    assert find_lidar((-122.0, 37.0, -121.9, 37.1), lambda *_: {"items": [], "total": 0}) == []
