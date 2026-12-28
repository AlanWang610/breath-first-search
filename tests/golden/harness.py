"""Running a golden route the way a user would (scope 10.1).

Through the CLI, with no model in the loop and nothing reaching the network. That is the
point of running goldens this way rather than calling the scorers directly: the thing
under test is the whole pipeline — GPX read, way matching, segmentation, scoring,
arbitration, verification — and a harness that assembled a `ScorerContext` itself would
be testing a path no user ever takes.

Everything the run depends on is pinned in the route directory and nothing is read from
the environment. `LONGRUN_OFFLINE=1` is exported for the invocation, so a scorer that
grows an external call fails the golden loudly instead of silently depending on the
network being up.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.models.context import Budget
from longrun.core.models.plan import Plan
from longrun.core.plan.scratchpad import Scratchpad
from longrun.goldens import UNREACHABLE_ROUTER, golden_args, load_request

ROUTES_DIR = Path(__file__).parent / "routes"

# `UNREACHABLE_ROUTER` and `load_request` are re-exported: they moved to `longrun.goldens`
# in M23.2, when `longrun label show` became a second runner of these directories.
__all__ = ["UNREACHABLE_ROUTER", "load_request"]

#: How long one golden may run, in place of the 180 s a real plan gets (scope 6.4).
#:
#: A golden says what the scorers say, not how fast the machine is. At 180 s a slow Windows
#: runner skipped the last scorers of a plan and failed the comparison: nine goldens on #33,
#: and one on #34 at 182 s. Still a limit, so a loop that never ends fails by name well
#: inside CI's 30 minutes. How fast a plan is has its own tests (`test_raycast_budget.py`).
GOLDEN_LATENCY_BUDGET_S = 900.0

#: Every file a golden route directory must carry. `route.gpx` is the geometry,
#: `request.yaml` the pinned request, `profile.yaml` the preferences in force,
#: `snapshot.json` the source vintages, `cache.sqlite` the recorded forecast, and
#: `expected.json` the record of what the scorers used to say.
#:
#: The cassette is required, not optional. "This route was run against a recorded
#: forecast" is exactly the pin scope 6.4 asks for, and an optional file is one that
#: quietly stops existing.
REQUIRED_FILES = (
    "route.gpx",
    "request.yaml",
    "profile.yaml",
    "snapshot.json",
    "cache.sqlite",
    "expected.json",
)

#: A generate-mode route has no `route.gpx`, and requiring one would be requiring the
#: answer: its geometry is what the loop produces, not what it is given. Everything else
#: is still required, including the cassette - the router answers are pinned exactly as
#: the forecast is.
GENERATED_FILES = tuple(f for f in REQUIRED_FILES if f != "route.gpx")

#: What a run *writes*, as opposed to what a route directory must carry.
#:
#: Deliberately a separate constant. `REQUIRED_FILES` describes inputs, and `route.gpx`
#: there is the user's own line; the course this project emits is a different artefact and
#: goes to `--out`. Conflating the two would make a generate-mode route look like it needed
#: the answer as an input.
PRODUCED_FILES = ("plan.json", "sheet.md", "course.gpx")


def required_files(directory: Path) -> tuple[str, ...]:
    """What this route must carry, which depends on how it is entered."""
    request = load_request(directory)
    return GENERATED_FILES if request.get("from") or request.get("say") else REQUIRED_FILES


class GoldenError(RuntimeError):
    """A golden route could not be run at all, which is distinct from failing."""


@dataclass(frozen=True)
class GoldenRun:
    """One route, run end to end."""

    name: str
    directory: Path
    plan: Plan
    sheet: str
    #: Only a generate-mode run has one: `repair` scores a route once and never opens a
    #: scratchpad, which is exactly the difference this field records.
    scratchpad: Scratchpad | None = None
    #: The GPX the run wrote, as text. Scope 9's first output, and the only one the digest
    #: cannot see - `expectation.digest` reads `plan.json` alone.
    gpx: str = ""


#: What `conftest.golden_run` hands back: a route name in, that route's one run out. Named
#: here rather than in the conftest so a test annotating the fixture imports from the module
#: that owns `GoldenRun` instead of from a conftest.
GoldenRunner = Callable[[str], GoldenRun]


def route_names() -> list[str]:
    """Every golden route in the suite, in a stable order.

    Keyed on `request.yaml` rather than `route.gpx`: a generate-mode route has no GPX to
    be keyed on, and a discovery rule that required one would silently exclude the loop
    golden - which is the same class of failure as `test_the_golden_suite_is_not_empty`
    exists to prevent.
    """
    if not ROUTES_DIR.is_dir():
        return []
    return sorted(d.name for d in ROUTES_DIR.iterdir() if (d / "request.yaml").exists())


@contextmanager
def patient_deadline() -> Iterator[None]:
    """Hold plans to `GOLDEN_LATENCY_BUDGET_S` while this is open.

    At `check_deadline` because every deadline is asked there, whichever command built the
    budget, and from here so that nothing a user can set turns the real limit off.
    """
    real = Budget.check_deadline

    def check(self: Budget, what: str | None = None) -> None:
        if self.elapsed_s > GOLDEN_LATENCY_BUDGET_S:
            real(self, what)

    # The loop and the ray-cast ladder ask how much time is *left*, and both change a plan
    # by the answer. A replay's speed is the machine's, so here there is always plenty.
    plenty = property(lambda self: GOLDEN_LATENCY_BUDGET_S)
    with (
        mock.patch.object(Budget, "check_deadline", check),
        mock.patch.object(Budget, "time_left_s", plenty),
    ):
        yield


def run(directory: Path, out_dir: Path, *, profile: Path | None = None) -> GoldenRun:
    """Invoke the CLI over a route directory and read back what it wrote.

    `repair` for a route directory that supplies its own geometry, and `plan` - the scope
    8.1 loop - for one whose `request.yaml` carries `from` and `to`, or a sentence in `say`.
    All go through the CLI with `LONGRUN_OFFLINE=1` and **no model in the loop**, which is
    what makes the loop golden-testable at all (ADR 0015): every call site has a
    deterministic path, so the only thing a missing model changes is how terse a trade-off
    line reads. A `say` golden's reading of its sentence is a recording in its cassette,
    replayed the way a tier-4 reading is (M28), so it needs no model either.

    The argv is `longrun.goldens.golden_args`, shared with `longrun label show` so the plan
    a person judges is the plan `expected.json` was written from (ADR 0048). A loop golden's
    router is `UNREACHABLE_ROUTER`: every route, detour and match it needs is in the
    cassette, so a request that is *not* recorded fails as a loud `CacheMiss` rather than
    quietly reaching a GraphHopper somebody happens to be running.

    `profile` is another runner's on the same recordings. The route's own is what
    `expected.json` was written from, and is not edited to ask what somebody else would get.
    """
    args = golden_args(directory, out_dir)
    if profile is not None:
        args[args.index("--profile") + 1] = str(profile)
    with patient_deadline():
        result = CliRunner().invoke(app, args, env={"LONGRUN_OFFLINE": "1"})
    if result.exit_code != 0:
        raise GoldenError(
            f"`longrun {args[0]}` exited {result.exit_code} on {directory.name}:\n"
            f"{result.output}\n{result.exception!r}"
        )
    return _read_back(directory, out_dir)


def _read_back(directory: Path, out_dir: Path) -> GoldenRun:
    # The scratchpad is the loop's own state and the only place the round count and the
    # locks live - `Plan` carries what the loop *produced*, not what it did. A golden that
    # read only the plan could not tell one round from five.
    pad_path = out_dir / "scratchpad.json"
    scratchpad = Scratchpad.load(pad_path) if pad_path.exists() else None
    return GoldenRun(
        name=directory.name,
        directory=directory,
        plan=Plan.model_validate_json((out_dir / "plan.json").read_text(encoding="utf-8")),
        sheet=(out_dir / "sheet.md").read_text(encoding="utf-8"),
        scratchpad=scratchpad,
        gpx=(out_dir / "course.gpx").read_text(encoding="utf-8")
        if (out_dir / "course.gpx").exists()
        else "",
    )
