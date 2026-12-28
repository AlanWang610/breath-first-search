"""Repair lines somebody hands in, and say what became of their length (ADR 0097).

    uv run python tests/bench/supplied_lines.py                    # all of them, four at a time
    uv run python tests/bench/supplied_lines.py ozarks-winona      # some of them
    uv run python tests/bench/supplied_lines.py --src ../base/src  # as another checkout does it

The lines are in `lines/`. Eleven were drawn along roads by a router's car profile, which is what
a runner who traced a road hands in. `ozarks-foot-north` and `bayarea-san-jose` are the two a
review found growing by 74% and 13% from the rounds after a failed check. The `ordinary-` six are
city runs drawn on foot. `ozarks-eminence-north-east-and-back` runs the same road twice.

Each is one `longrun repair` in its own process against the region's live router and PostGIS,
from an empty cache. A row has the length handed in and the length handed back, the places with a
hard flag before and after, how much of the line is run back along itself, how each attempt
ended, what each way taken added, check 8, and whether the sheet says what was left. To compare
two checkouts, run both on one day and on the same graphs.

Not a test: it needs the routers, a loaded database and the network.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from longrun.core.geo.gpx import gpx_read, haversine_m
from longrun.core.models.geometry import Route
from longrun.core.models.plan import Plan
from longrun.core.plan.lengths import hard_ground, places

LINES = Path(__file__).parent / "lines"
LONGRUN = [sys.executable, "-c", "from longrun.cli.main import app; app()"]

#: Two passes of one street this close, this far apart along the line, are the line run back.
BESIDE_M, LATER_M, STEP_M = 15.0, 100.0, 25.0


def run_back_m(route: Route) -> float:
    """Metres of a line that lie on ground it had already run."""
    import numpy as np

    cum = [p.cum_dist_m for p in route.points]
    at = np.arange(0.0, route.length_m, STEP_M)
    lat = np.interp(at, cum, [p.lat for p in route.points])
    lon = np.interp(at, cum, [p.lon for p in route.points])
    beside = LATER_M / STEP_M
    again = 0
    for i in range(len(at)):
        near = np.hypot((lat[:i] - lat[i]) * 111_195, (lon[:i] - lon[i]) * 88_000) < BESIDE_M * 2
        again += any(
            i - j > beside and haversine_m(lat[i], lon[i], lat[j], lon[j]) <= BESIDE_M
            for j in np.flatnonzero(near)
        )
    return float(again * STEP_M)


def repair(name: str, args: argparse.Namespace, into: Path, *extra: str) -> Plan | str:
    out = into / (name + "".join(extra).replace("--", "-"))
    env = dict(os.environ)
    if args.src is not None:
        env["PYTHONPATH"] = str(args.src.resolve())
    command = [*LONGRUN, "repair", str(LINES / f"{name}.gpx"), "--date", args.date]
    if args.tolerance_pct is not None:
        command += ["--tolerance-pct", str(args.tolerance_pct)]
    command += ["--start", args.start, "--out", str(out), "--cache", f"{out}.sqlite", *extra]
    cwd = None if args.src is None else args.src.resolve().parent
    done = subprocess.run(command, env=env, cwd=cwd, capture_output=True, text=True, timeout=400)
    (into / f"{out.name}.log").write_text(done.stdout + done.stderr, encoding="utf-8")
    plan = out / "plan.json"
    if not plan.exists():
        return (done.stderr or done.stdout).strip().splitlines()[-1][:200]
    return Plan.model_validate(json.loads(plan.read_text(encoding="utf-8")))


def hard(plan: Plan) -> str:
    ground = hard_ground(plan.results, plan.segments)
    metres = sum(end - start for start, end in ground)
    return f"{len(places(ground))} ({metres:.0f} m)"


def prohibited(plan: Plan) -> str:
    """Metres nobody may run on."""
    shut = [r for r in plan.results if r.name in ("legality", "closures")]
    return f"{sum(end - start for start, end in hard_ground(shut, plan.segments)):.0f}"


def row(name: str, args: argparse.Namespace, into: Path) -> dict[str, Any]:
    before, after = repair(name, args, into, "--score-only"), repair(name, args, into)
    if isinstance(before, str) or isinstance(after, str):
        return {"line": name, "failed": before if isinstance(before, str) else after}
    given = gpx_read(LINES / f"{name}.gpx", name)
    taken = [
        -next((o.length_delta_m for o in a.options if o.label == "original"), 0.0)
        for a in after.attempts
        if a.outcome == "rerouted"
    ]
    checks = {} if after.verify is None else {c.number: c.status for c in after.verify.results}
    said = [w for w in after.warnings if "way round" in w or "got longer" in w]
    return {
        "line": name,
        "km": f"{given.length_m / 1000:.1f} → {after.route.length_m / 1000:.1f} "
        f"({after.route.length_m / given.length_m - 1:+.0%})",
        "hard places": f"{hard(before)} → {hard(after)}",
        "prohibited, m": f"{prohibited(before)} → {prohibited(after)}",
        "run back, km": f"{run_back_m(given) / 1000:.1f} → {run_back_m(after.route) / 1000:.1f}",
        "attempts": ", ".join(
            f"{n} {o}" for o, n in Counter(a.outcome for a in after.attempts).items()
        ),
        "ways taken, m": ", ".join(f"{m + 0.0:+.0f}" for m in taken) or "none",
        "check 8": checks.get(8, "-"),
        "said": said,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("names", nargs="*", help="lines to repair; default all")
    parser.add_argument("--src", type=Path, help="the src folder of the checkout to measure")
    parser.add_argument("--date", default=str(date.today() + timedelta(days=2)))
    parser.add_argument("--start", default="08:00")
    parser.add_argument("--tolerance-pct", type=float, help="0 makes every way round pay")
    parser.add_argument("--out", type=Path, help="keep the plans here")
    parser.add_argument("--at-once", type=int, default=4)
    args = parser.parse_args()
    known = sorted(path.stem for path in LINES.glob("*.gpx"))
    if unknown := set(args.names) - set(known):
        parser.error(f"no such line: {', '.join(sorted(unknown))}. There are: {', '.join(known)}")
    into = args.out or Path(tempfile.mkdtemp(prefix="supplied-"))
    into = into.resolve()
    into.mkdir(parents=True, exist_ok=True)

    with ThreadPoolExecutor(args.at_once) as pool:
        rows = list(pool.map(lambda name: row(name, args, into), args.names or known))
    (into / "rows.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    good = [each for each in rows if "failed" not in each]
    heads = [key for key in (good[0] if good else {}) if key != "said"]
    print("| " + " | ".join(heads) + " |\n|" + " --- |" * len(heads))
    for each in good:
        print("| " + " | ".join(str(each[key]) for key in heads) + " |")
    for each in good:
        for line in each["said"]:
            print(f"{each['line']}: {line}")
    for each in rows:
        if "failed" in each:
            print(f"{each['line']}: FAILED: {each['failed']}")
    print(f"plans in {into}")
    return int(len(good) < len(rows))


if __name__ == "__main__":
    raise SystemExit(main())
