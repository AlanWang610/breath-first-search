"""Import and serve a region's GraphHopper graph, on any host with a JDK (M27).

Until M27 this was three PowerShell scripts - `run.ps1`, `import-lts.ps1` and the
`registry.ps1` both dot-sourced - with a Windows JDK path as a parameter default and `;`
as a hard-coded classpath separator. The repository moved to an Ubuntu host and none of it
could run there. This is the same two commands with nothing platform-specific left in them:

* **the JDK** is `JAVA_HOME`, else `java` on `PATH`. Never a path baked into a default.
* **the region** is resolved by `routers.load_registry`, the authoritative reader, not by a
  second parser in another language that has to be kept in step with it.
* **the classpath** is joined with `os.pathsep`.

The rules the scripts enforced are kept, because each one was paid for:

* **Import refuses an existing graph** unless forced. GraphHopper's import *loads* a graph
  it finds rather than rebuilding it and exits 0, so a re-import after the `lts` tags
  changed reports success and serves the old scores (found in M9 on the Bay Area).
* **Import and serve read the same config** - the one `entry.config_path` names - because
  `GraphHopper.load()` refuses a graph whose stored `profiles` differ from the config's.
* **Serve refuses a missing graph.** New here. The stock jar, handed an LTS config and no
  graph, starts an import of its own and dies on "Unknown encoded value: lts"; the
  PowerShell script's help text warned about that and nothing stopped it.

Only the build needs the wrapper (ADR 0001): `load()` rebuilds the encoding manager from
the stored graph, so the stock jar serves an LTS graph unmodified.

A graph with elevation is built from the region's own staged 3DEP ground (ADR 0089), written to a
flat file for the length of the import. A config that asks for heights and is given no ground is
refused here and again in the wrapper, because GraphHopper's own answer is to download another
model of the earth and use that.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import sys
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from longrun.core.routing.custom_model import SIDEWALK_VALUE

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable, Iterator, Mapping

    from longrun.regions.routers import RouterEntry

GRAPHHOPPER_VERSION = "11.0"
#: GraphHopper writes this file last, so a folder without it is not a graph.
FINISHED = "properties"
JAR = Path(f"data/graphhopper/graphhopper-web-{GRAPHHOPPER_VERSION}.jar")
#: Maven Central, which publishes a `.sha1` beside every artifact - what `fetch_jar` checks.
JAR_URL = (
    "https://repo1.maven.org/maven2/com/graphhopper/graphhopper-web/"
    f"{GRAPHHOPPER_VERSION}/graphhopper-web-{GRAPHHOPPER_VERSION}.jar"
)
WRAPPER_POM = Path("deploy/graphhopper/lts-wrapper/pom.xml")
WRAPPER = Path("deploy/graphhopper/lts-wrapper/target/graphhopper-lts-wrapper-0.1.0.jar")
WRAPPER_MAIN = "com.longrun.graphhopper.lts.LtsGraphHopperApplication"


class LaunchError(RuntimeError):
    """Something the JVM would need is missing. The message says how to supply it."""


@dataclass(frozen=True)
class Launch:
    """One invocation, decided but not started."""

    argv: list[str]
    config: Path
    graph: Path
    #: What it needs in its environment beyond the caller's.
    env: dict[str, str] = field(default_factory=dict)


def java_executable(env: Mapping[str, str] | None = None) -> Path:
    """`JAVA_HOME/bin/java`, else `java` on `PATH`.

    A `JAVA_HOME` that is set and wrong is an error rather than a reason to fall through to
    `PATH`: whoever set it meant that JDK, and quietly running a different one is how an
    import ends up on a JVM nobody chose.
    """
    source = os.environ if env is None else env
    home = source.get("JAVA_HOME", "").strip()
    name = "java.exe" if os.name == "nt" else "java"
    if home:
        candidate = Path(home) / "bin" / name
        if not candidate.exists():
            raise LaunchError(f"JAVA_HOME is {home}, and there is no {candidate}")
        return candidate
    found = shutil.which("java", path=source.get("PATH"))
    if found is None:
        raise LaunchError("no JDK: set JAVA_HOME or put `java` on PATH (GraphHopper 11 needs 17+)")
    return Path(found)


def resolve_entry(region: str, registry: Mapping[str, RouterEntry]) -> RouterEntry:
    entry = registry.get(region)
    if entry is None:
        if not registry:
            raise LaunchError(
                f"no region is in {Path('deploy/regions/routers.yaml').absolute()}; what builds "
                "and serves a graph is run from the top of the repository"
            )
        known = ", ".join(sorted(registry))
        raise LaunchError(
            f"region {region!r} is not in deploy/regions/routers.yaml (known: {known})"
        )
    return entry


def _setting(config: Path, key: str) -> str | None:
    import yaml

    raw = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
    value = (raw.get("graphhopper") or {}).get(key)
    return None if value is None else str(value)


def graph_location(config: Path) -> Path:
    """The `graph.location` a GraphHopper config names, read the way GraphHopper reads it."""
    location = _setting(config, "graph.location")
    if not location:
        raise LaunchError(f"{config} names no graphhopper.graph.location")
    return Path(location)


def declared_values(config: Path) -> frozenset[str]:
    """The encoded values a config asks its graph for."""
    values = _setting(config, "graph.encoded_values") or ""
    return frozenset(v.strip() for v in values.replace("\n", ",").split(",") if v.strip())


def declares_lts(config: Path) -> bool:
    """Whether the config's encoded values include `lts`, which only the wrapper can build."""
    return "lts" in declared_values(config)


def lacking(graph: Path, config: Path) -> list[str]:
    """What the config asks for that a finished graph was built without, sorted.

    A value added to the configs reaches a region when its graph is next built, and until then the
    graph answers as it always did. Nothing for a graph that does not say what it holds.
    """
    held = _stored_values(graph)
    return sorted(declared_values(config) - held) if held else []


def holds_sidewalks(graph: Path) -> bool:
    """Whether a finished graph can say which roads have no sidewalk (ADR 0133)."""
    return SIDEWALK_VALUE in _stored_values(graph)


def marks_no_sidewalk(graph: Path) -> bool:
    """Whether any road in it is marked as having none. A thin region may have no such road, so
    this refuses nothing: an extract tagged before ADR 0133 looks the same."""
    return holds_sidewalks(graph) and not _stored_nothing(graph, SIDEWALK_VALUE)


def _stored_values(graph: Path) -> frozenset[str]:
    """The encoded values a finished graph says it has."""
    try:
        text = (graph / f"{FINISHED}.txt").read_text(encoding="utf-8")
    except OSError:
        return frozenset()
    return frozenset(re.findall(r'"name\W+(\w+)', text))


def wants_ground(config: Path) -> bool:
    """Whether the config's graph has elevation, which the import then needs the ground for."""
    return (_setting(config, "graph.elevation.provider") or "noop").lower() != "noop"


def _require(path: Path, how: str) -> None:
    if not path.exists():
        raise LaunchError(f"missing {path}: {how}")


def _jar_hint() -> str:
    return "run `longrun router-jar` to fetch it from Maven Central"


def import_launch(
    entry: RouterEntry,
    *,
    java: Path,
    force: bool = False,
    xmx: str | None = None,
    jar: Path = JAR,
    wrapper: Path = WRAPPER,
    config: Path | None = None,
    ground: Path | None = None,
) -> tuple[Launch, Path | None]:
    """The import invocation, and the graph it will replace (if any).

    `ground` is the grid `terrain.write_grid` makes, for a config whose graph has elevation; it
    is only named here, so the caller may write it after everything else has been checked.

    `run_import` is what replaces a graph, and only with a finished one. `config` overrides
    the region's generated one - ADR 0001's fallback config is the case it exists for.
    """
    config = config or entry.config_path
    _require(config, f"run `longrun region-config deploy/regions/{entry.region}.yaml`")
    _require(jar, _jar_hint())
    _require(wrapper, f"build the wrapper: `mvn -f {WRAPPER_POM} package`")
    graph = graph_location(config)
    pbf = datareader_file(config)
    _require(pbf, "run `build-region`, whose graph step writes it (or `add_lts_tags.py` by hand)")

    stale: Path | None = None
    if is_finished(graph):
        if not force:
            built = _built_at(graph)
            raise LaunchError(
                f"a graph already exists at {graph}{built}. GraphHopper's import would load "
                "it rather than rebuild it, exit 0, and leave the old scores in place - so "
                "re-importing after the `lts` tags changed would report success and change "
                "nothing. Re-run with --force to replace it."
            )
        stale = graph

    if wants_ground(config) and ground is None:
        raise LaunchError(f"{config} builds a graph with elevation, and no ground was given")
    if SIDEWALK_VALUE in declared_values(config) and not _has(wrapper, "OSMNoSidewalkParser"):
        raise LaunchError(
            f"{wrapper} was built before it could read which roads have no sidewalk, and would "
            f"refuse the config. Build it again: `mvn -f {WRAPPER_POM} package`"
        )
    if ground is not None and not _has(wrapper, "GroundGrid"):
        raise LaunchError(
            f"{wrapper} was built before it could read the ground, and would import a flat graph "
            f"and exit 0. Build it again: `mvn -f {WRAPPER_POM} package`"
        )
    argv = [
        str(java),
        f"-Xmx{xmx or entry.xmx}",
        *([f"-Dlongrun.ground={ground}"] if ground is not None else []),
        "-cp",
        os.pathsep.join([str(wrapper), str(jar)]),
        WRAPPER_MAIN,
        "import",
        str(config),
    ]
    return Launch(argv=argv, config=config, graph=graph), stale


def _has(wrapper: Path, name: str) -> bool:
    """Whether a wrapper jar is new enough to have one of its classes (ADR 0089, 0133)."""
    import zipfile

    if not zipfile.is_zipfile(wrapper):
        return True  # Not a jar at all, which the JVM says better.
    with zipfile.ZipFile(wrapper) as jar:
        return f"{WRAPPER_MAIN.rpartition('.')[0].replace('.', '/')}/{name}.class" in (
            jar.namelist()
        )


def serve_launch(
    entry: RouterEntry,
    *,
    java: Path,
    xmx: str | None = None,
    jar: Path = JAR,
    config: Path | None = None,
) -> Launch:
    """The serve invocation: the stock jar, the region's config, a graph that already exists.

    A config without `lts` (the Bay Area baseline, ADR 0001's fallback) is served even with
    no graph yet: the stock jar imports those itself, and that is how they were built.
    """
    config = config or entry.config_path
    _require(config, f"run `longrun region-config deploy/regions/{entry.region}.yaml`")
    _require(jar, _jar_hint())
    graph = graph_location(config)
    # An import that is still running, or one that died: the stock jar would start writing into it.
    if not is_finished(graph) and declares_lts(config):
        found = "an unfinished graph" if graph.exists() else "no graph"
        raise LaunchError(
            f"{found} at {graph}. The stock jar would start an import of its own and fail on "
            f"'Unknown encoded value: lts' - run `longrun router-import {entry.region}` first."
        )
    heap = xmx or entry.xmx
    argv = [str(java), f"-Xmx{heap}", f"-Xms{heap}", "-jar", str(jar), "server", str(config)]
    return Launch(argv=argv, config=config, graph=graph)


#: One region's router in a container (scope 4.4).
COMPOSE = Path("deploy/docker-compose.router.yml")


def container_launch(
    entry: RouterEntry,
    *,
    xmx: str | None = None,
    jar: Path = JAR,
    config: Path | None = None,
) -> Launch:
    """The same serve in a container, one Compose project per region (scope 4.4).

    Decided by `serve_launch`, so it refuses what that refuses, and only the wrapping differs.
    A graph is never imported here: a container has no wrapper to import one with.
    """
    direct = serve_launch(entry, java=Path("java"), xmx=xmx, jar=jar, config=config)
    if not direct.graph.exists():
        raise LaunchError(f"no graph at {direct.graph}: a container serves one and builds none")
    _require(COMPOSE, "run from the repository root")
    env = {
        "LONGRUN_ROUTER_HEAP": xmx or entry.xmx,
        "LONGRUN_ROUTER_JAR": jar.as_posix(),
        "LONGRUN_ROUTER_CONFIG": direct.config.as_posix(),
    }
    if sys.platform != "win32":
        env["LONGRUN_ROUTER_USER"] = f"{os.getuid()}:{os.getgid()}"
    project = f"longrun-router-{entry.region}"
    argv = ["docker", "compose", "-p", project, "-f", str(COMPOSE), "up", "--detach"]
    return Launch(argv=argv, config=direct.config, graph=direct.graph, env=env)


#: Written into a graph by `run_import`, so a build can tell what the graph on disk is of.
IDENTITY = "longrun-graph.json"


def is_finished(graph: Path) -> bool:
    """Whether a folder is a graph, and not what an import that died left of one."""
    return (graph / FINISHED).exists()


def graph_identity(graph: Path) -> str | None:
    """What the import recorded, or None for a graph nothing recorded."""
    return _recorded(graph, "graph")


def graph_elevation(graph: Path) -> str | None:
    """The vintage of the ground a graph's slopes came from, or None for one without."""
    return _recorded(graph, "elevation")


def _recorded(graph: Path, key: str) -> str | None:
    try:
        found = json.loads((graph / IDENTITY).read_text(encoding="utf-8"))[key]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None if found is None else str(found)


def tagged_as(pbf: Path) -> Path:
    """Where the levels in a tagged extract are named, for an import run by hand."""
    return pbf.with_name(f"{pbf.name}.from")


def grid_path(region: str) -> Path:
    """Where a region's ground lies flat while its graph is imported."""
    return Path("data/graphhopper") / f"{region}-ground.grid"


@contextmanager
def ground_grid(region: str, dem: Path) -> Iterator[Path]:
    """A region's ground as the file the importer maps, for as long as the import runs."""
    from longrun.regions.terrain import write_grid

    target = grid_path(region)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        yield write_grid(dem, target)
    finally:
        target.unlink(missing_ok=True)


def require_importer(jar: Path = JAR, wrapper: Path = WRAPPER) -> Path:
    """The JDK, if everything an import needs besides the extract is here."""
    java = java_executable()
    _require(jar, _jar_hint())
    _require(wrapper, f"build the wrapper: `mvn -f {WRAPPER_POM} package`")
    return java


def build_graph(
    entry: RouterEntry,
    identity: str,
    *,
    java: Path,
    ground: tuple[Path, str] | None = None,
    run: Callable[[list[str], Path], int] | None = None,
) -> Path:
    """Import a region's graph and record what it is of; the old graph stays until it works.

    `ground` is the DEM under the extract and its vintage, from `terrain.graph_ground`.
    """
    log = graph_location(entry.config_path).with_name(f"{entry.region}-import.log")

    def logged(argv: list[str]) -> int:
        return (run or _run_logged)(argv, log)

    elevation = ground[1] if ground else None
    built_from = {"graph": identity, "elevation": elevation, "region": entry.region}
    with ground_grid(entry.region, ground[0]) if ground else nullcontext() as grid:
        launch, _ = import_launch(entry, java=java, force=True, ground=grid)
        try:
            return run_import(launch, built_from, logged)
        except ImportFailed as exc:
            raise ImportFailed(exc.code, f"{exc}; see {log}") from exc


class ImportFailed(LaunchError):
    """The importer ran and left no graph. `code` is what it exited with."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def run_import(
    launch: Launch, built_from: Mapping[str, str | None], run: Callable[[list[str]], int]
) -> Path:
    """Import beside the graph there is, and take its place only when finished.

    An import takes up to half an hour and dies in many ways, a kill among them, which no
    handler here sees. So the graph in place is not touched until there is another: the importer
    is given a config that differs only in where the graph goes. A server already running holds
    its graph in memory and answers from the old one until it is restarted.
    """
    graph = launch.graph
    settle(graph)
    # A folder of its own for each run: an importer whose build was killed may still be writing.
    # The config beside it says whose it is, so that the next build can tell (`_is_over`).
    beside = graph.with_name(f"{graph.name}{BUILDING}{os.getpid()}")
    config = beside.with_name(f"{beside.name}.yml")
    graph.parent.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(beside, ignore_errors=True)
    try:
        config.write_text(_owned(_relocated(launch.config, beside)), encoding="utf-8")
        code = run([str(config) if arg == str(launch.config) else arg for arg in launch.argv])
        if code or not is_finished(beside):
            stays = ". The graph before it stays" if is_finished(graph) else ""
            raise ImportFailed(code, f"the import exited {code} and left no graph{stays}")
        wanted = ["lts"] if declares_lts(launch.config) else []
        wanted += ["max_slope"] if built_from.get("elevation") else []
        if hollow := [value for value in wanted if _stored_nothing(beside, value)]:
            stays = ". The graph before it stays" if is_finished(graph) else ""
            raise ImportFailed(code, f"the graph imported has no {' or '.join(hollow)}{stays}")
        (beside / IDENTITY).write_text(json.dumps(dict(built_from)) + "\n", encoding="utf-8")
        previous = graph.with_name(f"{graph.name}{PREVIOUS}")
        shutil.rmtree(previous, ignore_errors=True)
        if graph.exists():
            graph.replace(previous)
        beside.replace(graph)
        shutil.rmtree(previous, ignore_errors=True)
    finally:
        shutil.rmtree(beside, ignore_errors=True)
        config.unlink(missing_ok=True)
    return graph


def _stored_nothing(graph: Path, value: str) -> bool:
    """Whether a finished graph has an encoded value and no edge with anything in it.

    GraphHopper keeps the largest it stored of each. An import handed the wrong extract, or by a
    jar that ignores the ground, exits 0 with every one of them empty.
    """
    try:
        text = (graph / f"{FINISHED}.txt").read_text(encoding="utf-8")
    except OSError:
        return False
    found = re.search(rf'"name\W+{value}\W[^{{}}]*?"max_value\W+(-?\d+)', text)
    return found is not None and int(found[1]) <= 0


#: What an import in progress and a graph being replaced are called, after the graph's own name.
BUILDING, PREVIOUS = ".building-", ".previous"


def settle(graph: Path) -> None:
    """Put back the graph an interrupted replacement moved aside, and clear what it left.

    A build killed outright leaves a folder as big as the graph. It goes at the next build of
    that graph, unless the process that was making it is still there.
    """
    previous = graph.with_name(f"{graph.name}{PREVIOUS}")
    if is_finished(previous) and not is_finished(graph):
        shutil.rmtree(graph, ignore_errors=True)
        previous.replace(graph)
    # A folder before the config that says whose it is.
    for left in sorted(graph.parent.glob(f"{graph.name}{BUILDING}*")):
        if _is_over(left):
            # One an orphaned importer has open cannot go on Windows, and does the next time.
            shutil.rmtree(left, ignore_errors=True) if left.is_dir() else left.unlink(
                missing_ok=True
            )


_OWNER = "# made by process {pid} on {host}, whose import this is\n"


def _owned(config: str) -> str:
    return _OWNER.format(pid=os.getpid(), host=socket.gethostname()) + config


def _is_over(left: Path) -> bool:
    """Whether the build that made this has gone: its process, or, where nothing says which that
    was or it is another machine's, a day. No import takes that long."""
    config = left if left.suffix == ".yml" else left.with_name(f"{left.name}.yml")
    if config.exists():
        said = re.match(
            _OWNER.format(pid=r"(\d+)", host=re.escape(socket.gethostname())),
            config.read_text(encoding="utf-8"),
        )
        # An import of this process's own has not begun when this is asked.
        if said and (int(said[1]) == os.getpid() or not is_running(int(said[1]))):
            return True
    return datetime.now(UTC).timestamp() - left.stat().st_mtime > 86_400


def is_running(pid: int) -> bool:
    """Whether there is a process of this number on this machine."""
    if sys.platform == "win32":  # pragma: no cover - `os.kill(pid, 0)` ends a process there
        import ctypes

        kernel = ctypes.windll.kernel32
        # SYNCHRONIZE, and a wait of nothing: it times out while the process runs.
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if not handle:
            return bool(kernel.GetLastError() == 5)  # Access denied: somebody else's.
        try:
            return bool(kernel.WaitForSingleObject(handle, 0) == 0x102)
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _relocated(config: Path, graph: Path) -> str:
    """The config with another `graph.location`, and otherwise the text it was."""
    text, found = re.subn(
        r"(?m)^(\s*graph\.location:\s*).*$",
        lambda line: line[1] + json.dumps(graph.as_posix()),
        config.read_text(encoding="utf-8"),
    )
    if found != 1:
        raise LaunchError(f"{config} names graph.location {found} times; once is expected")
    return text


def _run_logged(argv: list[str], log: Path) -> int:
    import subprocess

    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as out:
        return subprocess.run(  # noqa: S603 - argv we built
            argv, check=False, stdout=out, stderr=subprocess.STDOUT
        ).returncode


def fetch_jar(target: Path = JAR, url: str = JAR_URL) -> str:
    """Download the GraphHopper web jar and check it against Maven Central's `.sha1`.

    Returns the digest. Written to a temporary name and renamed only once the digest
    matches, so an interrupted download never leaves a jar that looks whole.
    """
    import hashlib

    import httpx

    target.parent.mkdir(parents=True, exist_ok=True)
    expected = httpx.get(f"{url}.sha1", timeout=60, follow_redirects=True)
    expected.raise_for_status()
    want = expected.text.split()[0].strip().lower()

    partial = target.with_suffix(target.suffix + ".part")
    digest = hashlib.sha1()  # noqa: S324 - Maven Central's published checksum, not security
    with httpx.stream("GET", url, timeout=300, follow_redirects=True) as response:
        response.raise_for_status()
        with partial.open("wb") as out:
            for chunk in response.iter_bytes():
                digest.update(chunk)
                out.write(chunk)
    got = digest.hexdigest()
    if got != want:
        partial.unlink(missing_ok=True)
        raise LaunchError(f"{url}: sha1 {got} does not match the published {want}")
    partial.replace(target)
    return got


def datareader_file(config: Path) -> Path:
    location = _setting(config, "datareader.file")
    if not location:
        raise LaunchError(f"{config} names no graphhopper.datareader.file")
    return Path(location)


def _built_at(graph: Path) -> str:
    properties = graph / FINISHED
    if not properties.exists():
        return ""
    when = datetime.fromtimestamp(properties.stat().st_mtime, tz=UTC)
    return f" (built {when:%Y-%m-%d %H:%M} UTC)"
