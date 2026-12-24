"""`router-import` and `router-serve`: the PowerShell launchers, without the platform (M27).

No JVM is started here. What is checked is what would be started, and the refusals that
stand between a command and a graph that is quietly wrong.
"""

from __future__ import annotations

import os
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
    (tree / "data/graphhopper/kcmetro-lts-gh").mkdir(parents=True)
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


def test_serve_uses_the_stock_jar_and_the_same_config_import_used(tree: Path) -> None:
    (tree / "data/graphhopper/kcmetro-lts-gh").mkdir(parents=True)
    launch = serve_launch(_entry(), java=Path("java"), xmx="3g")
    imported, _ = import_launch(_entry(), java=Path("java"), force=True)
    assert launch.argv[-4:] == ["-jar", str(graphhopper.JAR), "server", str(imported.config)]
    assert launch.argv[1:3] == ["-Xmx3g", "-Xms3g"]


def test_the_cli_removes_a_stale_graph_only_after_every_input_checked(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[list[str]] = []

    def fake_run(argv: list[str], check: bool) -> Any:
        started.append(argv)
        return type("Done", (), {"returncode": 0})()

    monkeypatch.setattr("subprocess.run", fake_run)
    graph = tree / "data/graphhopper/kcmetro-lts-gh"
    graph.mkdir(parents=True)

    graphhopper.WRAPPER.unlink()
    refused = runner.invoke(app, ["router-import", "kcmetro", "--force"])
    assert refused.exit_code == 2
    assert graph.exists(), "a refused import must not have deleted the graph"
    assert not started

    graphhopper.WRAPPER.write_bytes(b"x")
    done = runner.invoke(app, ["router-import", "kcmetro", "--force"])
    assert done.exit_code == 0, done.output
    assert not graph.exists()
    assert started and started[0][-2:] == [
        "import",
        str(Path("deploy/graphhopper/config-kcmetro-lts.yml")),
    ]


def test_the_cli_passes_the_jvms_exit_code_through(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tree / "data/graphhopper/kcmetro-lts-gh").mkdir(parents=True)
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


# --- the build's own import (ADR 0088) ---------------------------------------


def _fake_import(code: int, seen: list[list[str]]) -> Any:
    def run(argv: list[str], log: Path) -> int:
        seen.append(argv)
        graph = Path("data/graphhopper/kcmetro-lts-gh")
        assert not graph.exists(), "GraphHopper would load an old graph rather than rebuild it"
        graph.mkdir(parents=True)
        if code == 0:
            (graph / "properties").write_text("new", encoding="utf-8")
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

    (tree / "data/graphhopper/kcmetro-lts-gh").mkdir(parents=True)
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
