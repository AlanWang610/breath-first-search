"""The region build's spec, manifest and step orchestration (scope 13).

The steps themselves need PostGIS and a 233 MB extract, so they live in
`tests/contract/test_region_build.py`. What is here is everything that decides *whether a
step runs at all*, which is the part a resumed build depends on and the part that can be
tested with a dictionary.

Two behaviours carry the weight.

**`blocked` counts as complete.** A step whose input does not exist will not have it on
the next run either, and re-discovering that costs the whole build's progress. The
distinction between `blocked` and `failed` is the one a resumed build turns on, so it is
tested directly rather than inferred from a green build.

**A failure stops the build.** Steps 4 and 5 read what step 2 loaded, and a coverage report
written over a half-loaded database would be the one artefact of the build that lied.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from longrun.core.models.jurisdiction import Jurisdiction
from longrun.regions import build
from longrun.regions.build import (
    STEPS,
    BuildContext,
    BuildManifest,
    RegionSpec,
    StepRecord,
    build_region,
)

POLYGON = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {},
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [[-122.5, 37.7], [-122.3, 37.7], [-122.3, 37.9], [-122.5, 37.9], [-122.5, 37.7]]
                ],
            },
        }
    ],
}


def _spec_dir(tmp_path: Path, **extra: Any) -> Path:
    import yaml

    (tmp_path / "region.geojson").write_text(json.dumps(POLYGON), encoding="utf-8")
    body: dict[str, Any] = {"name": "testregion", "polygon": "region.geojson", **extra}
    path = tmp_path / "region.yaml"
    path.write_text(yaml.safe_dump(body), encoding="utf-8")
    return path


# --- the spec ---------------------------------------------------------------


def test_spec_paths_are_relative_to_the_spec(tmp_path: Path) -> None:
    """So a region moves with its data, and a build runs from any working directory."""
    (tmp_path / "extract.osm.pbf").write_bytes(b"not really a pbf")
    spec = RegionSpec.load(_spec_dir(tmp_path, osm_extract="extract.osm.pbf"))
    assert spec.osm_extract is not None
    assert spec.osm_extract.is_absolute()
    assert spec.osm_extract.exists()


def test_the_polygon_is_read_in_wgs84(tmp_path: Path) -> None:
    spec = RegionSpec.load(_spec_dir(tmp_path))
    west, south, east, north = spec.shape().bounds
    assert (round(west, 1), round(south, 1)) == (-122.5, 37.7)
    assert (round(east, 1), round(north, 1)) == (-122.3, 37.9)


def test_gtfs_feeds_are_a_mapping_of_id_to_path(tmp_path: Path) -> None:
    """The id is half the stop's primary key, so it has to be the author's choice and
    stable across builds - two agencies both numbering a stop `1` is the ordinary case."""
    (tmp_path / "bart.zip").write_bytes(b"")
    spec = RegionSpec.load(_spec_dir(tmp_path, gtfs={"bart": "bart.zip"}))
    assert set(spec.gtfs) == {"bart"}
    assert spec.gtfs["bart"].path.name == "bart.zip"


def test_a_gtfs_feed_may_declare_where_it_came_from_and_on_what_terms(tmp_path: Path) -> None:
    """M26.2: GTFS has no licence field, so a spec records the terms beside the path."""
    (tmp_path / "bart.zip").write_bytes(b"")
    spec = RegionSpec.load(
        _spec_dir(
            tmp_path,
            gtfs={
                "bart": {
                    "path": "bart.zip",
                    "url": "https://example.org/gtfs.zip",
                    "licence": "An Agency developer licence",
                }
            },
        )
    )

    feed = spec.gtfs["bart"]
    assert feed.path.is_absolute() and feed.path.name == "bart.zip"
    assert (feed.url, feed.licence, feed.redistribution) == (
        "https://example.org/gtfs.zip",
        "An Agency developer licence",
        None,
    )


def test_every_feed_of_every_region_says_what_its_terms_are() -> None:
    """Scope 14, "Record per feed" (ADR 0135). An agency that publishes none is a thing to say, with
    the day and the places it was looked for, and is not a grant to pass its file on."""
    unlicensed = 0
    for path in sorted((Path(__file__).parents[2] / "deploy" / "regions").glob("*.yaml")):
        if path.name == "routers.yaml":
            continue
        for feed, source in RegionSpec.load(path).gtfs.items():
            assert source.licence, f"{path.name}: {feed} has no terms recorded"
            if "looked for on" in source.licence:
                unlicensed += 1
                assert re.search(r"looked for on \d{4}-\d\d-\d\d at \S+\.\w+", source.licence), feed
                assert source.redistribution is None, feed
            else:
                assert source.licence_url, f"{path.name}: {feed} names terms and not where they are"
    assert unlicensed


def test_a_spec_with_nothing_but_a_polygon_is_valid(tmp_path: Path) -> None:
    """Most fields are optional because most regions are built in stages."""
    spec = RegionSpec.load(_spec_dir(tmp_path))
    assert spec.osm_extract is None
    assert spec.huc4 == []
    assert spec.cell_coverage == {}


def test_a_hand_downloaded_coverage_file_is_named_by_its_state(tmp_path: Path) -> None:
    """M13.4. `cell_coverage` maps a state FIPS to a file, and the key is not decoration:
    an FCC state download does not reliably carry the state it is, so `normalise_fcc_bdc`
    takes it from here the way `normalise_nhd` takes its watershed from the spec.

    The YAML key is quoted in practice - `29` unquoted is an integer - which is why the
    loader coerces it back to a string rather than trusting the file.
    """
    (tmp_path / "bdc_29_mobile.gpkg").write_bytes(b"")
    spec = RegionSpec.load(
        _spec_dir(
            tmp_path,
            cell_coverage={29: "bdc_29_mobile.gpkg"},
            cell_coverage_vintage="fcc-bdc-2025-06-30",
        )
    )
    assert set(spec.cell_coverage) == {"29"}
    assert spec.cell_coverage["29"].is_absolute()
    assert spec.cell_coverage_vintage == "fcc-bdc-2025-06-30"


def test_the_missing_coverage_layer_reports_an_errand_and_not_an_account() -> None:
    """The wrong reason survived here after five other copies of it were fixed.

    "Behind an account" says a reader cannot get this; "nobody has clicked a link" says
    they can. The first is what this line claimed until M13.4 and it was never true - the
    FCC page needs no credential, its CDN 403s every non-browser request, and that is the
    whole of the blocker. Pinned as a test for the reason it was wrong in the first place:
    a sentence living as a literal inside a list is a sentence nothing checks.

    Since ADR 0076 the errand is no longer the difference between coverage and none: a plan
    reads the FCC's 2021 map without it, and the line has to say that too.
    """
    from longrun.regions.build import FCC_ERRAND_REASON

    assert "account" not in FCC_ERRAND_REASON
    assert "browser download" in FCC_ERRAND_REASON and "deploy/README.md" in FCC_ERRAND_REASON
    assert "`cell_coverage`" in FCC_ERRAND_REASON, "the reason should name what to feed"
    assert "May 2021" in FCC_ERRAND_REASON


# --- the manifest -----------------------------------------------------------


def test_a_done_step_and_a_blocked_step_are_both_complete() -> None:
    """The distinction a resumed build turns on. A step whose input does not exist will
    not have it next time either, and re-discovering that costs the build's progress."""
    assert StepRecord(status="done").complete
    assert StepRecord(status="blocked").complete
    assert not StepRecord(status="failed").complete
    assert not StepRecord(status="skipped").complete


def test_a_manifest_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "build.json"
    manifest = BuildManifest(region="r")
    manifest.record("layers", StepRecord(status="done", counts={"ways": 3}))
    manifest.save(path)
    restored = BuildManifest.load_or_new(path, "r", path)
    assert restored.steps["layers"].counts == {"ways": 3}
    assert restored.steps["layers"].at


def test_a_corrupt_manifest_starts_a_new_build_rather_than_crashing(tmp_path: Path) -> None:
    """An unreadable record of what happened is not a reason to refuse to do it again."""
    path = tmp_path / "build.json"
    path.write_text("{ this is not json", encoding="utf-8")
    manifest = BuildManifest.load_or_new(path, "r", path)
    assert manifest.steps == {}


def test_a_manifest_is_complete_only_when_every_step_is() -> None:
    manifest = BuildManifest(region="r")
    for step in STEPS[:-1]:
        manifest.record(step, StepRecord(status="done"))
    assert not manifest.complete
    manifest.record(STEPS[-1], StepRecord(status="done"))
    assert manifest.complete


# --- orchestration ----------------------------------------------------------


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Replace the five steps with recorders, so orchestration is testable alone."""
    from longrun.regions import build as mod

    ran: dict[str, list[str]] = {"order": []}

    def recorder(name: str) -> Any:
        def run(ctx: BuildContext) -> StepRecord:
            ran["order"].append(name)
            return StepRecord(status="done", detail=name)

        return run

    monkeypatch.setattr(mod, "STEP_FUNCTIONS", {name: recorder(name) for name in STEPS})
    # These build nothing, so what a step made is always as new as what it read.
    monkeypatch.setattr(mod, "behind", lambda ctx, step, record: None)
    return ran


def _run(tmp_path: Path, **kwargs: Any) -> BuildManifest:
    spec = RegionSpec.load(_spec_dir(tmp_path))
    return build_region(spec, None, tmp_path / "build.json", log=lambda _: None, **kwargs)


def test_every_step_runs_in_the_order_the_scope_lists(tmp_path: Path, steps: dict) -> None:
    """Step 4 reads what step 2 loaded, so the order is a dependency and not a listing."""
    _run(tmp_path)
    assert steps["order"] == list(STEPS)


def test_a_second_run_skips_what_the_first_finished(tmp_path: Path, steps: dict) -> None:
    _run(tmp_path)
    steps["order"].clear()
    _run(tmp_path)
    assert steps["order"] == []


def test_force_re_runs_everything(tmp_path: Path, steps: dict) -> None:
    _run(tmp_path)
    steps["order"].clear()
    _run(tmp_path, force=True)
    assert steps["order"] == list(STEPS)


def test_only_runs_the_named_steps(tmp_path: Path, steps: dict) -> None:
    _run(tmp_path, only=["terrain"])
    assert steps["order"] == ["terrain"]


def test_a_failing_step_stops_the_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Steps 4 and 5 read what step 2 loaded. A coverage report written over a half-loaded
    database would be the one artefact of the build that lied."""
    from longrun.regions import build as mod

    ran: list[str] = []

    def ok(name: str) -> Any:
        def run(ctx: BuildContext) -> StepRecord:
            ran.append(name)
            return StepRecord(status="done")

        return run

    def boom(ctx: BuildContext) -> StepRecord:
        ran.append("layers")
        raise RuntimeError("the database went away")

    functions = {name: ok(name) for name in STEPS}
    functions["layers"] = boom
    monkeypatch.setattr(mod, "STEP_FUNCTIONS", functions)

    manifest = _run(tmp_path)
    assert ran == ["osm_graph", "layers"]
    assert manifest.steps["layers"].status == "failed"
    assert "the database went away" in manifest.steps["layers"].detail
    assert "terrain" not in manifest.steps


def test_a_failed_step_is_retried_on_the_next_run(tmp_path: Path, steps: dict) -> None:
    """The complement of the blocked rule: a failure is a thing that might work next time."""
    path = tmp_path / "build.json"
    manifest = BuildManifest(region="testregion")
    manifest.record("layers", StepRecord(status="failed", detail="transient"))
    manifest.save(path)
    _run(tmp_path)
    assert "layers" in steps["order"]


def test_an_extract_that_arrives_after_a_build_re_runs_what_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found building Kansas City in M27: the first build ran while the extract downloaded,
    so `layers` finished without OSM and `way_lts` blocked. A resumed build counts both as
    complete, and skipped them - a region with no streets, from a build that said done."""
    from longrun.regions import build as mod

    ran: list[str] = []

    def recorder(name: str) -> Any:
        def run(ctx: BuildContext) -> StepRecord:
            ran.append(name)
            return StepRecord(status="done")

        return run

    functions = {name: recorder(name) for name in STEPS}
    functions["osm_graph"] = mod.step_osm_graph  # the real one, which reads the extract
    monkeypatch.setattr(mod, "STEP_FUNCTIONS", functions)
    monkeypatch.setattr(mod, "behind", lambda ctx, step, record: None)

    path = tmp_path / "build.json"
    manifest = BuildManifest(region="testregion")
    manifest.record("osm_graph", StepRecord(status="blocked", detail="no OSM extract"))
    for step in STEPS[1:]:
        manifest.record(step, StepRecord(status="blocked" if step == "way_lts" else "done"))
    manifest.save(path)
    (tmp_path / "extract.osm.pbf").write_bytes(b"arrived")

    spec = RegionSpec.load(_spec_dir(tmp_path, osm_extract="extract.osm.pbf"))
    after = build_region(spec, None, path, log=lambda _: None)

    assert after.steps["osm_graph"].status == "done"
    assert ran == [step for step in STEPS if step in mod._READS_THE_EXTRACT]
    assert "terrain" not in ran, "a step that never read the extract is not re-run"


def test_the_manifest_is_written_after_every_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build that only saved at the end would have nothing to resume from, which is the
    case resuming exists for."""
    from longrun.regions import build as mod

    seen: list[int] = []

    def counting(ctx: BuildContext) -> StepRecord:
        path = tmp_path / "build.json"
        # Absent before the first step, which is the point: the file appears as soon as
        # there is something to resume from, not at the end.
        recorded = json.loads(path.read_text())["steps"] if path.exists() else {}
        seen.append(len(recorded))
        return StepRecord(status="done")

    monkeypatch.setattr(mod, "STEP_FUNCTIONS", dict.fromkeys(STEPS, counting))
    _run(tmp_path)
    # Each step sees exactly its predecessors already on disk, so a build interrupted
    # after step n resumes at step n+1 rather than at the beginning.
    assert seen == list(range(len(STEPS)))


# --- refresh (ADR 0088) ------------------------------------------------------


def test_a_refresh_re_runs_what_reads_the_source_and_nothing_else(
    tmp_path: Path, steps: dict
) -> None:
    _run(tmp_path)
    steps["order"].clear()
    _run(tmp_path, refresh=["gtfs"])
    assert steps["order"] == ["layers", "coverage_report"]
    steps["order"].clear()
    _run(tmp_path, refresh=["osm"])
    assert steps["order"] == [
        "osm_graph",
        "layers",
        "speed_surveys",
        "hpms",
        "way_lts",
        "graph",
        "coverage_report",
    ]


def test_new_terrain_is_new_slopes_in_the_graph(tmp_path: Path, steps: dict) -> None:
    """Review #17, item 5: the graph kept the slopes of the ground before."""
    _run(tmp_path)
    steps["order"].clear()
    _run(tmp_path, refresh=["terrain"])
    assert steps["order"] == ["terrain", "graph", "coverage_report"]


@pytest.mark.parametrize("death", [RuntimeError("the disk filled"), KeyboardInterrupt()])
def test_a_refresh_that_dies_is_taken_up_by_the_next_build(
    tmp_path: Path, steps: dict, monkeypatch: pytest.MonkeyPatch, death: BaseException
) -> None:
    """Review #17, item 4. New streets were loaded, the levels failed, and the next build ran the
    levels alone and called itself complete with a graph of the old streets."""
    from longrun.regions import build as mod

    _run(tmp_path)
    working = dict(mod.STEP_FUNCTIONS)

    def dies(ctx: BuildContext) -> StepRecord:
        raise death

    monkeypatch.setitem(mod.STEP_FUNCTIONS, "way_lts", dies)
    if isinstance(death, KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            _run(tmp_path, refresh=["osm"])
    else:
        assert not _run(tmp_path, refresh=["osm"]).complete
    saved = BuildManifest.load_or_new(tmp_path / "build.json", "testregion", tmp_path)
    assert not saved.steps["graph"].complete, "the record of the old graph is not left standing"

    monkeypatch.setattr(mod, "STEP_FUNCTIONS", working)
    steps["order"].clear()
    assert _run(tmp_path).complete
    assert steps["order"] == ["way_lts", "graph", "coverage_report"]


def test_a_step_runs_again_when_what_it_was_built_from_has_moved(
    tmp_path: Path, steps: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever the manifest says: it may be true of a build before the one that died."""
    from longrun.regions import build as mod

    _run(tmp_path)
    steps["order"].clear()
    stale = {"graph": "the graph is of last week's levels"}
    monkeypatch.setattr(mod, "behind", lambda ctx, step, record: stale.get(step))
    said: list[str] = []
    spec = RegionSpec.load(_spec_dir(tmp_path))
    build_region(spec, None, tmp_path / "build.json", log=said.append)
    assert steps["order"] == ["graph", "coverage_report"]
    assert "graph: the graph is of last week's levels" in said


def test_half_a_step_is_rolled_back_and_not_committed(
    tmp_path: Path, steps: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.regions import build as mod

    class Connection:
        undone = 0

        def rollback(self) -> None:
            self.undone += 1

    def dies(ctx: BuildContext) -> StepRecord:
        raise RuntimeError("half way")

    monkeypatch.setitem(mod.STEP_FUNCTIONS, "osm_graph", dies)
    connection = Connection()
    spec = RegionSpec.load(_spec_dir(tmp_path))
    build_region(spec, connection, tmp_path / "build.json", log=lambda _: None)
    assert connection.undone == 1


def test_the_graph_can_be_left_out(tmp_path: Path, steps: dict) -> None:
    manifest = _run(tmp_path, skip=("graph",))
    assert "graph" not in steps["order"]
    assert not manifest.complete, "a region with no graph has not finished building"


def test_a_refresh_loads_only_its_own_sources_over_a_finished_layers_step(tmp_path: Path) -> None:
    def ctx(layers: str | None, refresh: set[str]) -> BuildContext:
        manifest = BuildManifest(region="r")
        if layers:
            manifest.record("layers", StepRecord(status=layers))
        return BuildContext(
            spec=RegionSpec.load(_spec_dir(tmp_path)),
            connection=None,
            manifest=manifest,
            manifest_path=tmp_path / "b.json",
            refresh=frozenset(refresh),
        )

    assert ctx("done", set()).wants("nhd")
    assert ctx("done", {"gtfs"}).wants("gtfs") and not ctx("done", {"gtfs"}).wants("nhd")
    # Half a layers step is not a base to renew one source over.
    assert ctx("failed", {"gtfs"}).wants("nhd") and ctx(None, {"gtfs"}).wants("nhd")


def test_the_coverage_report_names_who_has_no_closure_adapter() -> None:
    """Scope 13 step 4 asks which are missing; a count named nobody."""
    nowhere = Jurisdiction(id="tiger:place:0000000", name="Nowhere", level="place", source="tiger")
    assert build.uncovered_lines([nowhere]) == ["no closure adapter for 1 place: Nowhere"]
    assert build.uncovered_lines([]) == []


def test_the_coverage_report_says_the_terrain_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LONGRUN_TERRAIN_DIR", str(tmp_path))
    assert "not staged" in build.terrain_lines("ozarks")[0]
    (tmp_path / "ozarks").mkdir()
    entry = {"files": ["f.tif"], "tiles": ["a", "b"], "resolution_m": 2.0, "vintage": "2021"}
    layers = {
        "lidar": {**entry, "source_resolution_m": 1.0},
        "canopy": {**entry, "files": [], "tiles": []},
    }
    (tmp_path / "ozarks" / "index.json").write_text(json.dumps({"layers": layers}))
    assert build.terrain_lines("ozarks") == [
        "canopy: none published over this region",
        "lidar: 2 source tile(s) of 1 m read at 2 m, vintage 2021",
    ]
