"""`router-import` and `router-serve`: the PowerShell launchers, without the platform (M27).

No JVM is started here. What is checked is what would be started, and the refusals that
stand between a command and a graph that is quietly wrong.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.regions import graphhopper
from longrun.regions.graphhopper import (
    WRAPPER_MAIN,
    LaunchError,
    import_launch,
    java_executable,
    resolve_entry,
    serve_launch,
)
from longrun.regions.routers import RouterEntry

runner = CliRunner()


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout with one region: registry, generated config, jar, wrapper and tagged pbf."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "deploy/regions").mkdir(parents=True)
    (tmp_path / "deploy/regions/routers.yaml").write_text(
        "kcmetro:\n  port: 8993\n  xmx: 2g\n", encoding="utf-8"
    )
    (tmp_path / "deploy/graphhopper").mkdir(parents=True)
    (tmp_path / "deploy/graphhopper/config-kcmetro-lts.yml").write_text(
        "graphhopper:\n"
        "  datareader.file: data/osm/kcmetro-lts.osm.pbf\n"
        "  graph.location: data/graphhopper/kcmetro-lts-gh\n"
        "  graph.encoded_values: >\n"
        "    foot_access, foot_priority,\n"
        "    lts\n",
        encoding="utf-8",
    )
    for path in (
        graphhopper.JAR,
        graphhopper.WRAPPER,
        Path("data/osm/kcmetro-lts.osm.pbf"),
    ):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_bytes(b"x")
    jdk = tmp_path / "jdk/bin"
    jdk.mkdir(parents=True)
    (jdk / ("java.exe" if os.name == "nt" else "java")).write_bytes(b"")
    monkeypatch.setenv("JAVA_HOME", str(tmp_path / "jdk"))
    return tmp_path


def _entry() -> RouterEntry:
    return RouterEntry(region="kcmetro", port=8993, xmx="2g")


def test_java_comes_from_java_home_and_a_wrong_one_is_not_fallen_through(tmp_path: Path) -> None:
    with pytest.raises(LaunchError, match="JAVA_HOME is"):
        java_executable({"JAVA_HOME": str(tmp_path / "nowhere"), "PATH": os.environ["PATH"]})


def test_no_jdk_at_all_says_how_to_supply_one(tmp_path: Path) -> None:
    with pytest.raises(LaunchError, match="set JAVA_HOME"):
        java_executable({"PATH": str(tmp_path)})


def test_an_unknown_region_names_the_known_ones() -> None:
    with pytest.raises(LaunchError, match="known: kcmetro"):
        resolve_entry("portland", {"kcmetro": _entry()})


def test_import_puts_the_wrapper_first_on_a_classpath_joined_for_this_platform(tree: Path) -> None:
    launch, stale = import_launch(_entry(), java=Path("java"))
    assert stale is None
    classpath = launch.argv[launch.argv.index("-cp") + 1]
    assert classpath == os.pathsep.join([str(graphhopper.WRAPPER), str(graphhopper.JAR)])
    assert launch.argv[-3:] == [
        WRAPPER_MAIN,
        "import",
        str(Path("deploy/graphhopper/config-kcmetro-lts.yml")),
    ]
    assert "-Xmx2g" in launch.argv


def test_import_refuses_an_existing_graph_because_graphhopper_would_load_it(tree: Path) -> None:
    _finished_graph(tree)
    with pytest.raises(LaunchError, match="--force"):
        import_launch(_entry(), java=Path("java"))
    _, stale = import_launch(_entry(), java=Path("java"), force=True)
    assert stale == Path("data/graphhopper/kcmetro-lts-gh")


def test_import_without_tagged_ways_says_which_step_makes_them(tree: Path) -> None:
    (tree / "data/osm/kcmetro-lts.osm.pbf").unlink()
    with pytest.raises(LaunchError, match="add_lts_tags"):
        import_launch(_entry(), java=Path("java"))


def test_serve_refuses_a_missing_graph_rather_than_letting_the_stock_jar_import(tree: Path) -> None:
    with pytest.raises(LaunchError, match="router-import kcmetro"):
        serve_launch(_entry(), java=Path("java"))


def _finished_graph(tree: Path) -> None:
    graph = tree / "data/graphhopper/kcmetro-lts-gh"
    graph.mkdir(parents=True)
    (graph / "properties").write_text("x", encoding="utf-8")


def test_serve_refuses_a_graph_an_import_is_still_writing(tree: Path) -> None:
    """The stock jar starts an import of its own in the same folder, and removes the lock."""
    (tree / "data/graphhopper/kcmetro-lts-gh").mkdir(parents=True)
    with pytest.raises(LaunchError, match="an unfinished graph"):
        serve_launch(_entry(), java=Path("java"))


def test_serve_uses_the_stock_jar_and_the_same_config_import_used(tree: Path) -> None:
    _finished_graph(tree)
    launch = serve_launch(_entry(), java=Path("java"), xmx="3g")
    imported, _ = import_launch(_entry(), java=Path("java"), force=True)
    assert launch.argv[-4:] == ["-jar", str(graphhopper.JAR), "server", str(imported.config)]
    assert launch.argv[1:3] == ["-Xmx3g", "-Xms3g"]


def _importer(monkeypatch: pytest.MonkeyPatch, code: int = 0) -> list[list[str]]:
    """The JVM `router-import` starts, as one that writes a graph where its config says."""
    started: list[list[str]] = []

    def run(argv: list[str], check: bool) -> Any:
        return type("Done", (), {"returncode": _fake_import(code, started)(argv, Path())})()

    monkeypatch.setattr("subprocess.run", run)
    return started


def test_the_cli_replaces_a_graph_only_with_a_finished_one(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _importer(monkeypatch)
    _finished_graph(tree)
    graph = tree / "data/graphhopper/kcmetro-lts-gh"
    (graph / "properties").write_text("old", encoding="utf-8")

    graphhopper.WRAPPER.unlink()
    refused = runner.invoke(app, ["router-import", "kcmetro", "--force"])
    assert refused.exit_code == 2
    assert graph.exists(), "a refused import must not have deleted the graph"
    assert not started

    graphhopper.WRAPPER.write_bytes(b"x")
    done = runner.invoke(app, ["router-import", "kcmetro", "--force"])
    assert done.exit_code == 0, done.output
    assert (graph / "properties").read_text(encoding="utf-8") == "new"

    _importer(monkeypatch, code=137)
    killed = runner.invoke(app, ["router-import", "kcmetro", "--force"])
    assert killed.exit_code == 137 and "The graph before it stays" in killed.output
    assert (graph / "properties").read_text(encoding="utf-8") == "new"
    assert [p.name for p in graph.parent.glob("kcmetro-lts-gh*")] == ["kcmetro-lts-gh"]


def test_the_cli_passes_the_jvms_exit_code_through(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _finished_graph(tree)
    monkeypatch.setattr("subprocess.run", lambda argv, check: type("Done", (), {"returncode": 3})())
    result = runner.invoke(app, ["router-serve", "kcmetro"])
    assert result.exit_code == 3
    assert "http://localhost:8993/" in result.output


def test_a_config_without_lts_is_served_with_no_graph_because_the_stock_jar_builds_it(
    tree: Path,
) -> None:
    baseline = tree / "deploy/graphhopper/config-bayarea.yml"
    baseline.write_text(
        "graphhopper:\n"
        "  datareader.file: data/osm/bayarea.osm.pbf\n"
        "  graph.location: data/graphhopper/bayarea-gh\n"
        "  graph.encoded_values: >\n"
        "    foot_access, foot_priority,\n"
        "    road_class\n",
        encoding="utf-8",
    )
    launch = serve_launch(
        _entry(), java=Path("java"), config=Path("deploy/graphhopper/config-bayarea.yml")
    )
    assert launch.argv[-1] == str(Path("deploy/graphhopper/config-bayarea.yml"))


@pytest.mark.skipif(
    not Path("deploy/graphhopper/config-kcmetro-lts.yml").exists(), reason="no deploy tree"
)
def test_the_committed_configs_say_which_ones_only_the_wrapper_can_build() -> None:
    from longrun.regions.graphhopper import declares_lts

    for region in ("bayarea", "boston", "kcmetro", "ozarks", "phoenix"):
        assert declares_lts(Path(f"deploy/graphhopper/config-{region}-lts.yml")), region
    assert not declares_lts(Path("deploy/graphhopper/config-bayarea.yml"))
    assert not declares_lts(Path("deploy/graphhopper/config-bayarea-fallback.yml"))


# --- elevation (ADR 0089) ----------------------------------------------------


def _with_elevation(tree: Path) -> Path:
    config = tree / "deploy/graphhopper/config-kcmetro-lts.yml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text + "  graph.elevation.provider: hgt\n", encoding="utf-8")
    return config


def test_a_graph_with_elevation_is_not_imported_without_the_ground(tree: Path) -> None:
    """GraphHopper's own answer to a missing height is to download another model of the earth."""
    _with_elevation(tree)
    with pytest.raises(LaunchError, match="no ground was given"):
        import_launch(_entry(), java=Path("java"))
    launch, _ = import_launch(_entry(), java=Path("java"), ground=Path("g.grid"))
    assert launch.argv[2] == "-Dlongrun.ground=g.grid", "a JVM property goes before the class"


def test_a_build_hands_the_import_its_ground_and_takes_it_away_after(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.regions import terrain
    from longrun.regions.graphhopper import build_graph, graph_elevation, graph_identity, grid_path

    _with_elevation(tree)

    def write_grid(source: Path, target: Path) -> Path:
        target.write_bytes(b"grid")
        return target

    monkeypatch.setattr(terrain, "write_grid", write_grid)
    imported = _fake_import(0, [])

    def run(argv: list[str], log: Path) -> int:
        assert f"-Dlongrun.ground={grid_path('kcmetro')}" in argv
        assert grid_path("kcmetro").read_bytes() == b"grid"
        return int(imported(argv, log))

    graph = build_graph(
        _entry(), "2026+lts1", java=Path("java"), ground=(Path("dem.tif"), "3dep-13@x"), run=run
    )
    assert graph_identity(graph) == "2026+lts1" and graph_elevation(graph) == "3dep-13@x"
    assert not grid_path("kcmetro").exists()


def test_router_import_brings_the_ground_under_the_extract(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.cli import region as cli
    from longrun.regions import terrain
    from longrun.regions.graphhopper import graph_elevation, graph_identity, grid_path, tagged_as

    _with_elevation(tree)
    monkeypatch.setattr(cli, "_extract_ground", lambda region: (Path("dem.tif"), "3dep-13@x"))
    monkeypatch.setattr(terrain, "write_grid", lambda dem, grid: grid.write_bytes(b"g") and grid)
    seen: list[bool] = []

    def fake_run(argv: list[str], check: bool) -> Any:
        seen.append(grid_path("kcmetro").exists() and f"{grid_path('kcmetro')}" in argv[2])
        return type("Done", (), {"returncode": _fake_import(0, [])(argv, Path())})()

    monkeypatch.setattr("subprocess.run", fake_run)
    tagged_as(Path("data/osm/kcmetro-lts.osm.pbf")).write_text("2026+lts1\n", encoding="utf-8")
    done = runner.invoke(app, ["router-import", "kcmetro"])
    assert done.exit_code == 0, done.output
    assert seen == [True] and not grid_path("kcmetro").exists()
    graph = Path("data/graphhopper/kcmetro-lts-gh")
    assert graph_identity(graph) == "2026+lts1" and graph_elevation(graph) == "3dep-13@x"


def test_a_forced_import_whose_ground_cannot_be_had_keeps_the_graph(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #17, item 6: it deleted the graph, then went to the network for the ground."""
    from longrun.cli import region as cli

    def down(region: str) -> Any:
        raise OSError("3DEP did not answer")

    _with_elevation(tree)
    _finished_graph(tree)
    monkeypatch.setattr(cli, "_extract_ground", down)
    started = _importer(monkeypatch)
    failed = runner.invoke(app, ["router-import", "kcmetro", "--force"])
    assert failed.exit_code != 0 and not started
    assert graphhopper.is_finished(Path("data/graphhopper/kcmetro-lts-gh"))


def test_a_wrapper_from_before_the_ground_is_refused(tree: Path) -> None:
    """It ignores `longrun.ground`, imports a flat graph and exits 0: the main checkout had one
    for a day, and the build recorded slopes from 3DEP for a graph with none."""
    import zipfile

    config = _with_elevation(tree)
    for entries, refused in ((["App.class"], True), (["App.class", "GroundGrid.class"], False)):
        with zipfile.ZipFile(graphhopper.WRAPPER, "w") as jar:
            for name in entries:
                jar.writestr(f"com/longrun/graphhopper/lts/{name}", b"")
        if refused:
            with pytest.raises(LaunchError, match=r"flat graph .*mvn -f"):
                import_launch(_entry(), java=Path("java"), config=config, ground=Path("g.grid"))
        else:
            import_launch(_entry(), java=Path("java"), config=config, ground=Path("g.grid"))


@pytest.mark.skipif(
    not Path("deploy/graphhopper/config-kcmetro-lts.yml").exists(), reason="no deploy tree"
)
def test_every_region_is_built_with_elevation_and_the_slopes_a_hills_term_reads() -> None:
    from longrun.regions.graphhopper import _setting, wants_ground
    from longrun.regions.routers import load_registry

    for entry in load_registry().values():
        values = _setting(entry.config_path, "graph.encoded_values") or ""
        assert {"average_slope", "max_slope", "no_sidewalk"} <= {
            v.strip() for v in values.split(",")
        }
        assert wants_ground(entry.config_path), entry.region
    assert not wants_ground(Path("deploy/graphhopper/config-bayarea-fallback.yml"))


def test_a_wrapper_from_before_the_sidewalk_value_is_refused_before_it_runs(tree: Path) -> None:
    """It dies on "Unknown encoded value" in a log nobody was pointed at."""
    import zipfile

    config = _entry().config_path
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("lts\n", "lts, no_sidewalk\n"), encoding="utf-8")
    assert "no_sidewalk" in graphhopper.declared_values(config)
    with zipfile.ZipFile(graphhopper.WRAPPER, "w") as jar:
        jar.writestr("com/longrun/graphhopper/lts/GroundGrid.class", b"")
    with pytest.raises(LaunchError, match="mvn -f"):
        import_launch(_entry(), java=Path("java"))
    with zipfile.ZipFile(graphhopper.WRAPPER, "w") as jar:
        jar.writestr("com/longrun/graphhopper/lts/OSMNoSidewalkParser.class", b"")
    import_launch(_entry(), java=Path("java"))


# --- the build's own import (ADR 0088) ---------------------------------------


def _fake_import(code: int, seen: list[list[str]], largest: dict[str, int] | None = None) -> Any:
    """An importer that writes its graph where its config says, whole unless `code` is not 0."""

    def run(argv: list[str], log: Path) -> int:
        seen.append(argv)
        graph = graphhopper.graph_location(Path(argv[-1]))
        assert not graph.exists(), "GraphHopper would load an old graph rather than rebuild it"
        graph.mkdir(parents=True)
        (graph / "edges").write_bytes(b"half")
        if code == 0:
            (graph / "properties").write_text("new", encoding="utf-8")
            values = [
                json.dumps({"name": name, "bits": 5, "max_value": top})
                for name, top in (largest or {}).items()
            ]
            (graph / "properties.txt").write_text(
                f"graph.encoded_values={json.dumps(values)}\n", encoding="utf-8"
            )
        return code

    return run


def test_a_built_graph_records_what_it_is_of(tree: Path) -> None:
    from longrun.regions.graphhopper import build_graph, graph_identity

    entry = RouterEntry("kcmetro", port=8993, xmx="2g")
    seen: list[list[str]] = []
    graph = build_graph(entry, "2026+lts1", java=Path("java"), run=_fake_import(0, seen))
    assert graph_identity(graph) == "2026+lts1"
    assert WRAPPER_MAIN in seen[0] and "-Xmx2g" in seen[0]
    build_graph(entry, "2027+lts1", java=Path("java"), run=_fake_import(0, seen))
    assert graph_identity(graph) == "2027+lts1"
    assert not graph.with_name("kcmetro-lts-gh.previous").exists()


def test_an_import_that_fails_leaves_the_graph_there_was(tree: Path) -> None:
    from longrun.regions.graphhopper import build_graph, graph_identity

    entry = RouterEntry("kcmetro", port=8993, xmx="2g")
    graph = build_graph(entry, "old", java=Path("java"), run=_fake_import(0, []))
    with pytest.raises(LaunchError, match="exited 1"):
        build_graph(entry, "new", java=Path("java"), run=_fake_import(1, []))
    assert graph_identity(graph) == "old"


def test_an_import_that_is_interrupted_never_touches_the_graph_there_was(tree: Path) -> None:
    """Review #17, item 2. Ctrl-C left the good graph under another name and half a graph in its
    place; the next build called that done, and the next failed import deleted the good one."""
    from longrun.regions.graphhopper import build_graph, graph_identity

    graph = build_graph(_entry(), "old", java=Path("java"), run=_fake_import(0, []))
    held: list[str | None] = []

    def interrupted(argv: list[str], log: Path) -> int:
        _fake_import(1, [])(argv, log)
        held.append(graph_identity(graph))
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        build_graph(_entry(), "new", java=Path("java"), run=interrupted)
    assert held == ["old"], "the graph stays in place while another is being made"
    assert graph_identity(graph) == "old" and graphhopper.is_finished(graph)
    assert [p.name for p in graph.parent.glob("kcmetro-lts-gh*")] == [graph.name]


def test_a_kill_between_the_two_renames_is_put_right(tree: Path) -> None:
    from longrun.regions.graphhopper import build_graph, graph_identity, settle

    graph = build_graph(_entry(), "old", java=Path("java"), run=_fake_import(0, []))
    previous = graph.with_name(f"{graph.name}.previous")
    graph.rename(previous)
    settle(graph)
    assert graph_identity(graph) == "old" and not previous.exists()

    # And what a build from before this one left: half a graph where the whole one was.
    graph.rename(previous)
    graph.mkdir()
    (graph / "edges").write_bytes(b"half")
    with pytest.raises(LaunchError, match="exited 1"):
        build_graph(_entry(), "new", java=Path("java"), run=_fake_import(1, []))
    assert graph_identity(graph) == "old"


def _ended() -> int:
    """The number of a process that has been and gone."""
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    return child.pid


def test_what_a_killed_build_left_goes_at_the_next_build(tree: Path) -> None:
    """Review #55, minor 3. A killed build left a folder as big as the graph for a day, and its
    config for ever."""
    from longrun.regions.graphhopper import build_graph

    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    made_by: dict[str, tuple[int | None, str]] = {
        "dead": (_ended(), socket.gethostname()),
        "alive": (running.pid, socket.gethostname()),
        "elsewhere": (_ended(), "another-machine"),
        "unsaid": (None, ""),
    }
    graph = build_graph(_entry(), "old", java=Path("java"), run=_fake_import(0, []))
    graphs, name = graph.parent, graph.name

    def leave() -> None:
        for number, (pid, host) in enumerate(made_by.values()):
            left = graphs / f"{name}.building-{number}"
            left.mkdir(exist_ok=True)
            (left / "edges").write_bytes(b"half")
            owner = graphhopper._OWNER.format(pid=pid, host=host) if pid else ""
            left.with_name(f"{left.name}.yml").write_text(f"{owner}graphhopper:\n", "utf-8")

    def there() -> list[str]:
        kinds = list(made_by)
        found = {p.name.removeprefix(f"{name}.building-") for p in graphs.glob(f"{name}.b*")}
        assert {f"{n.removesuffix('.yml')}.yml" for n in found} <= found, "a config goes last"
        return [kinds[int(n)] for n in sorted(found) if not n.endswith(".yml")]

    try:
        leave()
        assert there() == list(made_by)
        build_graph(_entry(), "new", java=Path("java"), run=_fake_import(0, []))
        assert there() == ["alive", "elsewhere", "unsaid"]
        # Whose it is cannot be told, or is still running: a day is longer than any import.
        for left in graphs.glob(f"{name}.building-*"):
            os.utime(left, (0, 0))
        build_graph(_entry(), "newer", java=Path("java"), run=_fake_import(0, []))
        assert there() == []
    finally:
        running.kill()
        running.wait()


def test_another_build_of_the_same_region_leaves_a_running_one_be(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.regions.graphhopper import build_graph, settle

    def run(argv: list[str], log: Path) -> int:
        code = int(_fake_import(0, [])(argv, log))
        making = graphhopper.graph_location(Path(argv[-1]))
        with monkeypatch.context() as other:
            other.setattr(graphhopper.os, "getpid", lambda: 0)
            settle(making.with_name(making.name.split(".building-")[0]))
        assert graphhopper.is_finished(making) and Path(argv[-1]).exists()
        return code

    build_graph(_entry(), "new", java=Path("java"), run=run)


def test_a_graph_with_nothing_in_a_value_it_was_built_for_is_not_put_in_place(tree: Path) -> None:
    from longrun.regions.graphhopper import build_graph, graph_identity

    def build(identity: str, **largest: int) -> Path:
        run = _fake_import(0, [], largest)
        return build_graph(_entry(), identity, java=Path("java"), run=run)

    graph = build("old", lts=4)
    with pytest.raises(LaunchError, match="has no lts. The graph before it stays"):
        build("new", foot_access=1, lts=0)
    assert graph_identity(graph) == "old"


def test_a_region_is_served_in_its_own_container(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scope 4.4. The same jar, config and heap as the direct serve, one project per region."""
    ran: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(argv: list[str], check: bool, env: dict[str, str]) -> Any:
        ran.append((argv, env))
        return type("Done", (), {"returncode": 0})()

    monkeypatch.setattr("subprocess.run", fake_run)
    refused = runner.invoke(app, ["router-serve", "kcmetro", "--docker"])
    assert refused.exit_code == 2 and not ran, "a container cannot import a missing graph"

    _finished_graph(tree)
    (tree / graphhopper.COMPOSE).write_text("services: {}\n", encoding="utf-8")
    result = runner.invoke(app, ["router-serve", "kcmetro", "--docker"])
    assert result.exit_code == 0, result.output
    [(argv, env)] = ran
    assert argv[:4] == ["docker", "compose", "-p", "longrun-router-kcmetro"]
    assert env["LONGRUN_ROUTER_HEAP"] == "2g"
    assert env["LONGRUN_ROUTER_JAR"] == graphhopper.JAR.as_posix()
    assert env["LONGRUN_ROUTER_CONFIG"] == "deploy/graphhopper/config-kcmetro-lts.yml"


def test_the_compose_file_asks_for_exactly_what_the_launch_supplies() -> None:
    import re

    compose = Path(__file__).parents[2] / graphhopper.COMPOSE
    wanted = set(re.findall(r"\$\{(\w+)", compose.read_text(encoding="utf-8")))
    assert wanted == {
        "LONGRUN_ROUTER_HEAP",
        "LONGRUN_ROUTER_JAR",
        "LONGRUN_ROUTER_CONFIG",
        "LONGRUN_ROUTER_USER",
    }
