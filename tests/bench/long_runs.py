"""Time real plans of 20 to 100 km through the CLI (scope 1, 6.4; ADR 0091).

    uv run python tests/bench/long_runs.py                       # every run, one at a time
    uv run python tests/bench/long_runs.py kc-80-loop pdx-20-p2p # some of them
    uv run python tests/bench/long_runs.py --list

Each run is one `longrun plan` in its own process, as a person would type it, against the
region's live router and PostGIS with every scorer on and nothing degraded by hand. A run
starts from an empty cache unless `--cache` names one, because a first plan is the one a
person waits for. `--date` defaults to two days out, inside every forecast's reach.

What it reports, per run: wall and CPU seconds, peak memory, the distance drawn, reroute
rounds, external calls, the slowest scorers, each verification check that did not pass, how
many flags stand, what was degraded, and whether the GPX, TCX and FIT hold the whole line.
The machine's load is on every row: a wall time without it says little. Exit is 1 when a run
fails, misses 180 s, or writes a file that does not hold its line.

Not a test: it needs two routers, a loaded database and the network, and a wall clock.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path

from longrun.core.models.measurement import FlagKind

#: The CLI as installed beside this interpreter, so the checkout under test is what runs.
LONGRUN = [sys.executable, "-c", "from longrun.cli.main import app; app()"]

#: Scope 6.4.
BUDGET_S = 180.0

#: An export may round its last point or simplify a bend; it may not lose a kilometre.
EXPORT_TOLERANCE = 0.01


@dataclass(frozen=True)
class Run:
    """One request, in the CLI's own words."""

    region: str
    km: int
    args: tuple[str, ...]


def _at(*points: str) -> tuple[str, ...]:
    """From, to and what lies between, in order."""
    middle = [arg for point in points[1:-1] for arg in ("--via", point)]
    return ("--from", points[0], *middle, "--to", points[-1])


def _loop(start: str, km: int) -> tuple[str, ...]:
    """A loop to a distance, give or take 5 %: the planner finds the points."""
    return ("--from", start, "--loop", "--target-km", f"{km * 0.95:g}-{km * 1.05:g}")


_KC = {
    "leawood": "38.9560,-94.6090",
    "shawnee": "39.0228,-94.7152",
    "op": "38.9822,-94.6708",
    "nelson": "39.0450,-94.5809",
    "raytown": "39.0086,-94.4636",
    "indep": "39.0911,-94.4155",
    "claycomo": "39.2030,-94.4920",
    "gladstone": "39.2039,-94.5547",
    "northkc": "39.1430,-94.5730",
    "parkville": "39.1899,-94.6822",
    "westwood": "39.0405,-94.6169",
    # Outside the region until it was widened (ADR 0122).
    "gardner": "38.8108,-94.9272",
    "olathe": "38.8839,-94.8189",
    "liberty": "39.2461,-94.4191",
}
_PDX = {
    "psq": "45.5189,-122.6793",
    "sellwood": "45.4830,-122.6610",
    "vanc": "45.6280,-122.6720",
    "stjohns": "45.5900,-122.7550",
    "forest": "45.5400,-122.7300",
    "airport": "45.5870,-122.6060",
    "mttabor": "45.5120,-122.6060",
    # Outside the region until it was widened (ADR 0122).
    "hillsboro": "45.5221,-122.9898",
    "gresham": "45.4979,-122.4330",
    "oregoncity": "45.3573,-122.6068",
    "battleground": "45.7810,-122.5330",
}
_BOS = {
    "copley": "42.3499,-71.0790",
    # Outside the region until it was widened (ADR 0122). Hopkinton is where the marathon starts.
    "hopkinton": "42.2297,-71.5178",
    "waltham": "42.3736,-71.2356",
    "bedford": "42.4849,-71.2770",
    "concord": "42.4604,-71.3489",
    "bluehills": "42.2085,-71.0965",
    "salem": "42.5224,-70.8955",
}


def _kc(*names: str) -> tuple[str, ...]:
    return _at(*(_KC[name] for name in names))


def _pdx(*names: str) -> tuple[str, ...]:
    return _at(*(_PDX[name] for name in names))


def _bos(*names: str) -> tuple[str, ...]:
    return _at(*(_BOS[name] for name in names))


RUNS: dict[str, Run] = {
    "kc-20-p2p": Run("kcmetro", 20, _kc("leawood", "northkc")),
    "kc-32-p2p": Run("kcmetro", 32, _kc("leawood", "gladstone")),
    "kc-50-p2p": Run("kcmetro", 50, _kc("op", "nelson", "claycomo")),
    "kc-80-p2p": Run("kcmetro", 80, _kc("shawnee", "leawood", "raytown", "indep", "claycomo")),
    "kc-100-p2p": Run(
        "kcmetro",
        100,
        _kc("shawnee", "leawood", "raytown", "indep", "claycomo", "gladstone", "parkville"),
    ),
    "kc-40-far": Run("kcmetro", 40, _kc("olathe", "northkc")),
    "kc-60-far": Run("kcmetro", 60, _kc("olathe", "liberty")),
    "kc-80-far": Run("kcmetro", 80, _kc("gardner", "liberty")),
    "kc-100-far": Run("kcmetro", 100, _kc("gardner", "indep", "liberty")),
    "kc-20-loop": Run("kcmetro", 20, _loop(_KC["leawood"], 20)),
    "kc-32-loop": Run("kcmetro", 32, _loop(_KC["westwood"], 32)),
    "kc-50-loop": Run("kcmetro", 50, _loop(_KC["westwood"], 50)),
    "kc-80-loop": Run("kcmetro", 80, _loop(_KC["westwood"], 80)),
    "kc-100-loop": Run("kcmetro", 100, _loop(_KC["nelson"], 100)),
    "pdx-20-p2p": Run("pdxvan", 20, _pdx("sellwood", "vanc")),
    "pdx-32-p2p": Run("pdxvan", 32, _pdx("sellwood", "forest", "stjohns", "vanc")),
    "pdx-50-p2p": Run(
        "pdxvan", 50, _pdx("sellwood", "forest", "stjohns", "vanc", "airport", "mttabor")
    ),
    "pdx-50-far": Run("pdxvan", 50, _pdx("hillsboro", "gresham")),
    "pdx-60-far": Run("pdxvan", 60, _pdx("oregoncity", "battleground")),
    "pdx-80-far": Run("pdxvan", 80, _pdx("hillsboro", "gresham", "vanc")),
    "pdx-100-far": Run("pdxvan", 100, _pdx("hillsboro", "oregoncity", "gresham", "vanc")),
    "pdx-20-loop": Run("pdxvan", 20, _loop(_PDX["psq"], 20)),
    "pdx-32-loop": Run("pdxvan", 32, _loop(_PDX["psq"], 32)),
    "pdx-50-loop": Run("pdxvan", 50, _loop(_PDX["psq"], 50)),
    "pdx-80-loop": Run("pdxvan", 80, _loop(_PDX["psq"], 80)),
    "bos-42-p2p": Run("boston", 42, _bos("hopkinton", "copley")),
    "bos-50-far": Run("boston", 50, _bos("hopkinton", "waltham", "bedford")),
    "bos-80-far": Run("boston", 80, _bos("hopkinton", "salem")),
    "bos-100-far": Run("boston", 100, _bos("hopkinton", "bluehills", "copley", "salem")),
    "bos-20-loop": Run("boston", 20, _loop(_BOS["copley"], 20)),
    "bos-40-loop": Run("boston", 40, _loop(_BOS["concord"], 40)),
    "bos-60-loop": Run("boston", 60, _loop(_BOS["waltham"], 60)),
    "bos-80-loop": Run("boston", 80, _loop(_BOS["waltham"], 80)),
    "bos-100-loop": Run("boston", 100, _loop(_BOS["copley"], 100)),
    # Scope section 1's own example.
    "bay-80-p2p": Run(
        "bayarea",
        80,
        (*_at("37.7766,-122.3947", "37.3297,-121.9020"), "--avoid-name", "El Camino Real"),
    ),
}


@dataclass
class Result:
    """What one run did, as printed and as `--json` writes it."""

    name: str
    asked_km: int
    exit_code: int
    wall_s: float
    cpu_s: float | None
    peak_mb: float | None
    load_before: float | None
    load_after: float | None
    km: float | None = None
    rounds: int | None = None
    api_calls: int | None = None
    router_calls: int | None = None
    flags: int | None = None
    hard_flags: int | None = None
    verify: dict[str, str] = field(default_factory=dict)
    slowest: dict[str, float] = field(default_factory=dict)
    degradation: list[str] = field(default_factory=list)
    exports_km: dict[str, float] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def _load() -> float | None:
    return round(os.getloadavg()[0], 1) if hasattr(os, "getloadavg") else None


def _timed(argv: list[str], log: Path) -> tuple[int, float, float | None, float | None]:
    """Exit code, wall seconds, CPU seconds and peak megabytes of one child.

    CPU and memory are POSIX's to say (`wait4`); Windows reports the wall time only.
    """
    start = time.perf_counter()
    with log.open("wb") as sink:
        child = subprocess.Popen(argv, stdout=sink, stderr=subprocess.STDOUT)
        if not hasattr(os, "wait4"):
            return child.wait(), time.perf_counter() - start, None, None
        _, status, usage = os.wait4(child.pid, 0)
    child.returncode = os.waitstatus_to_exitcode(status)
    # Linux counts ru_maxrss in KiB and macOS in bytes.
    peak = usage.ru_maxrss / (1024 * 1024 if sys.platform == "darwin" else 1024)
    wall = time.perf_counter() - start
    return child.returncode, wall, usage.ru_utime + usage.ru_stime, peak


def _line_km(points: list[tuple[float, float]]) -> float:
    from longrun.core.geo.gpx import haversine_m

    return round(sum(haversine_m(*a, *b) for a, b in itertools.pairwise(points)) / 1000, 2)


def _read_back(path: Path) -> list[tuple[float, float]]:
    """The line a course file holds, read by something other than what wrote it."""
    if path.suffix == ".fit":
        import fitdecode

        with fitdecode.FitReader(str(path)) as reader:
            fixes = [
                (frame.get_value("position_lat"), frame.get_value("position_long"))
                for frame in reader
                if frame.frame_type == fitdecode.FIT_FRAME_DATA and frame.name == "record"
            ]
        return [(lat * 180 / 2**31, lon * 180 / 2**31) for lat, lon in fixes]
    root = ET.parse(path).getroot()
    if path.suffix == ".gpx":
        return [
            (float(p.get("lat", 0)), float(p.get("lon", 0))) for p in root.iterfind(".//{*}trkpt")
        ]
    return [
        (
            float(p.findtext("{*}LatitudeDegrees") or 0),
            float(p.findtext("{*}LongitudeDegrees") or 0),
        )
        for p in root.iterfind(".//{*}Track//{*}Position")
    ]


def _read_plan(result: Result, plan_path: Path, out: Path) -> None:
    """Fill in what the stored plan says, and check the files made from it."""
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    manifest = plan["manifest"]
    result.km = round(plan["route"]["points"][-1]["cum_dist_m"] / 1000, 2)
    result.rounds = sum(each["outcome"] == "rerouted" for each in plan.get("attempts") or [])
    result.api_calls = manifest["api_calls_used"]
    result.router_calls = manifest["router_calls_used"]
    result.flags = len(plan["residual_flags"])
    result.hard_flags = sum(flag["kind"] == int(FlagKind.HARD) for flag in plan["residual_flags"])
    result.degradation = [str(each) for each in manifest["degradation"]]
    for check in (plan.get("verify") or {}).get("results", []):
        if check["status"] != "passed":
            count = len(check.get("offenders") or [])
            result.verify[f"{check['number']} {check['name']}"] = f"{check['status']} ({count})"
    spent: dict[str, float] = {}
    for call in manifest["tool_calls"]:
        spent[call["tool"]] = spent.get(call["tool"], 0.0) + call["elapsed_s"]
    result.slowest = {
        name: round(seconds, 1)
        for name, seconds in sorted(spent.items(), key=lambda item: -item[1])[:5]
    }
    for kind in ("gpx", "tcx", "fit"):
        path = out / f"course.{kind}"
        command = [*LONGRUN, "export", str(plan_path), f"--{kind}", "--out", str(path)]
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
        if done.returncode or not path.exists():
            result.problems.append(f"{kind}: {done.stderr.strip()[-200:]}")
            continue
        result.exports_km[kind] = _line_km(_read_back(path))
        if abs(result.exports_km[kind] - result.km) > EXPORT_TOLERANCE * result.km:
            result.problems.append(f"{kind} holds {result.exports_km[kind]} of {result.km} km")


def measure(name: str, out: Path, cache: Path | None, run_date: date, extra: list[str]) -> Result:
    """Plan one named run in its own process and read back what it wrote."""
    run = RUNS[name]
    out.mkdir(parents=True, exist_ok=True)
    argv = [
        *LONGRUN,
        "plan",
        *run.args,
        "--region",
        run.region,
        "--date",
        run_date.isoformat(),
        "--start",
        "07:00",
        "--out",
        str(out),
        "--cache",
        str(cache or out / "cache.sqlite"),
        *extra,
    ]
    before = _load()
    code, wall, cpu, peak = _timed(argv, out / "log.txt")
    result = Result(
        name=name,
        asked_km=run.km,
        exit_code=code,
        wall_s=round(wall, 1),
        cpu_s=None if cpu is None else round(cpu, 1),
        peak_mb=None if peak is None else round(peak),
        load_before=before,
        load_after=_load(),
    )
    if (out / "plan.json").exists():
        _read_plan(result, out / "plan.json", out)
    else:
        result.problems.append((out / "log.txt").read_text(encoding="utf-8")[-300:])
    if wall > BUDGET_S:
        result.problems.append(f"took {wall:.0f} s of {BUDGET_S:.0f}")
    return result


def show(result: Result) -> str:
    """One run as a few lines a person can read."""
    lines = [
        f"{result.name}: {result.wall_s} s wall, {result.cpu_s} s CPU, {result.peak_mb} MB peak, "
        f"load {result.load_before} to {result.load_after}, exit {result.exit_code}",
        f"  {result.km} km (asked {result.asked_km}), {result.rounds} rounds that moved the line, "
        f"{result.api_calls} external calls, {result.router_calls} to the router here, "
        f"{result.flags} flags ({result.hard_flags} hard)",
        f"  slowest: {result.slowest}",
        f"  not passed: {result.verify or 'none'}",
        f"  files: {result.exports_km}",
    ]
    lines += [f"  degraded: {each}" for each in result.degradation]
    lines += [f"  PROBLEM: {each}" for each in result.problems]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Time real plans of 20 to 100 km.")
    parser.add_argument("names", nargs="*", metavar="RUN", help="default: every run")
    parser.add_argument("--list", action="store_true", help="name the runs and stop")
    parser.add_argument("--out", type=Path, help="keep each run's files here")
    parser.add_argument("--cache", type=Path, help="start from this cache, not an empty one")
    parser.add_argument("--date", type=date.fromisoformat, help="the run date (YYYY-MM-DD)")
    parser.add_argument("--json", type=Path, help="also write the results here")
    parser.add_argument("--plan-arg", action="append", default=[], help="one more plan argument")
    options = parser.parse_args(argv)
    if options.list:
        print("\n".join(f"{name}  {' '.join(run.args)}" for name, run in RUNS.items()))
        return 0
    if unknown := [name for name in options.names if name not in RUNS]:
        parser.error(f"no such run: {', '.join(unknown)} (see --list)")
    out = options.out or Path(tempfile.mkdtemp(prefix="longrun-bench-"))
    when = options.date or date.today() + timedelta(days=2)
    results = []
    for name in options.names or RUNS:
        results.append(measure(name, out / name, options.cache, when, options.plan_arg))
        print(show(results[-1]), flush=True)
        if options.json:
            rows = json.dumps([asdict(each) for each in results], indent=2) + "\n"
            options.json.write_text(rows, encoding="utf-8", newline="\n")
    print(f"files in {out}")
    return int(any(each.problems for each in results))


if __name__ == "__main__":
    raise SystemExit(main())
