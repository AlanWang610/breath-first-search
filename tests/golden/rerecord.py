"""Record a golden's router answers again, from a router that is running.

For the day a region's graph is rebuilt: a loop golden's routes, detours and match are keyed by
the graph they were drawn on, so the recording still replays and is of a map nobody has any more.

    uv run python -m tests.golden.rerecord kc-say --router http://localhost:8993 \\
        --graph "2026-12-24T21:21:14Z+lts2+aadtKS2025.MO2025.59e764f4"
    uv run pytest -m golden -k kc-say --update-golden     # then read the diff

It is the golden's own run, offline, in which one kind of question may be asked: what `--tool`
names, the router's by default. So it asks exactly what a replay asks, and a forecast for a day
that is past is never asked for again. `--tool nws. --tool open_meteo.` and so on ask those too,
for a golden whose day is still ahead. Rows of a tool that is asked again are dropped first, and
nothing is written if the run fails. `--graph` is what `longrun region-status` prints.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any
from unittest import mock

from tests.golden import harness

from longrun import goldens
from longrun.core.data.cache import CacheMiss, SqliteCache

ROUTER_TOOLS = ("graphhopper.",)


@contextmanager
def _may_ask(tools: tuple[str, ...]) -> Iterator[None]:
    """Offline stays offline but for `tools`: a miss of theirs is asked, and recorded."""
    real, real_put = SqliteCache.get, SqliteCache.put

    def get(self: SqliteCache, tool: str, key: str, day: str) -> Any | None:
        try:
            return real(self, tool, key, day)
        except CacheMiss:
            if tool.startswith(tools):
                return None
            raise

    def put(self: SqliteCache, tool: str, key: str, day: str, value: Any) -> None:
        if not tool.startswith(tools):
            return
        # An offline cache keeps nothing, so that a replay cannot change its cassette.
        self._offline, was = False, self._offline
        try:
            real_put(self, tool, key, day, value)
        finally:
            self._offline = was

    with (
        mock.patch.object(SqliteCache, "get", get),
        mock.patch.object(SqliteCache, "put", put),
    ):
        yield


def rerecord(directory: Path, router: str, graph: str, tools: tuple[str, ...]) -> harness.GoldenRun:
    """Run `directory` against `router` and keep what it answered, pinned to `graph`."""
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch) / directory.name
        shutil.copytree(directory, work, ignore=shutil.ignore_patterns("fixtures"))
        pins = json.loads((work / "snapshot.json").read_text(encoding="utf-8"))
        pins["graph"] = graph
        text = json.dumps(pins, indent=2, ensure_ascii=False) + "\n"
        (work / "snapshot.json").write_text(text, encoding="utf-8", newline="\n")
        cassette = work / "cache.sqlite"
        with closing(sqlite3.connect(cassette)) as db, db:
            for tool in tools:
                db.execute("DELETE FROM cache WHERE tool LIKE ?", (f"{tool}%",))
        fixtures = goldens.fixtures_of(directory)
        with (
            _may_ask(tools),
            mock.patch.object(goldens, "UNREACHABLE_ROUTER", router),
            mock.patch.object(goldens, "fixtures_of", lambda _: fixtures),
        ):
            run = harness.run(work, Path(scratch) / "out")
        with closing(sqlite3.connect(cassette, isolation_level=None)) as db:
            db.execute("VACUUM")
        for name in ("snapshot.json", "cache.sqlite"):
            shutil.copyfile(work / name, directory / name)
        return run


def main() -> None:
    ask = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    ask.add_argument("name", choices=harness.route_names())
    ask.add_argument("--router", required=True)
    ask.add_argument("--graph", required=True)
    ask.add_argument("--tool", action="append", default=[], help="another tool to ask again")
    ask.add_argument("--out", type=Path, help="also keep the plan here")
    args = ask.parse_args()
    run = rerecord(
        harness.ROUTES_DIR / args.name, args.router, args.graph, (*ROUTER_TOOLS, *args.tool)
    )
    if args.out is not None:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "sheet.md").write_text(run.sheet, encoding="utf-8")
        (args.out / "course.gpx").write_text(run.gpx, encoding="utf-8")
        (args.out / "plan.json").write_text(run.plan.model_dump_json(), encoding="utf-8")
    print(f"{args.name}: {run.plan.route.length_m:.0f} m, {len(run.plan.trade_offs)} close calls")


if __name__ == "__main__":
    main()
