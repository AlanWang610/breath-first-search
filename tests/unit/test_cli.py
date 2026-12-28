"""CLI tests (scope 10.1).

The CLI is the test harness, so it gets tested like one: in-process through Typer's
runner for speed, plus one subprocess check that the installed entry point really works.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.geo.gpx import gpx_write
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.plan import Plan
from longrun.core.scorers.registry import NOT_YET_IMPLEMENTED, SCORERS

runner = CliRunner()


@pytest.fixture
def route_file(tmp_path: Path) -> Path:
    """A short Embarcadero line with ~40 m point spacing."""
    route = Route(
        id="sf",
        name="Embarcadero test",
        points=[
            RoutePoint(lat=37.7955, lon=-122.3937 + i * 0.00045, cum_dist_m=i * 40.0)
            for i in range(60)
        ],
    )
    return gpx_write(route, tmp_path / "sf.gpx")


def test_version_is_reported() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert "longrun" in result.stdout


def test_repair_is_registered() -> None:
    assert "repair" in runner.invoke(app, ["--help"]).stdout


def test_repair_writes_a_sheet_and_a_plan(route_file: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    result = runner.invoke(
        app,
        ["repair", str(route_file), "--date", "2026-03-15", "--start", "07:30", "--out", str(out)],
    )
    assert result.exit_code == 0, result.stdout
    assert (out / "sheet.md").exists()
    assert (out / "plan.json").exists()


def test_the_sheet_reports_distance_and_duration(route_file: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    runner.invoke(
        app,
        ["repair", str(route_file), "--date", "2026-03-15", "--start", "07:30", "--out", str(out)],
    )
    sheet = (out / "sheet.md").read_text(encoding="utf-8")
    assert "Distance: 2.4 km" in sheet or "Distance: 2.3 km" in sheet
    assert "Projected duration" in sheet


def test_every_scorer_is_named_in_coverage(route_file: Path, tmp_path: Path) -> None:
    """Scope 3.6 applied to our own build state: a scorer that could not run is reported,
    not hidden.

    Asserted over every scorer that ran rather than over `NOT_YET_IMPLEMENTED`, which M4
    emptied. The old form looped over a dict that is now empty, so it passed by having
    nothing to check - and would have kept passing if every scorer in the build went silent.

    The invariant is the one `core/scorers/base.py` states: *"A scorer that returns neither
    has told the plan sheet nothing, and that is the failure mode the coverage tests exist
    to catch."* Note it is not that the scorer's **name** appears - a scorer that ran
    records the *source* it consulted, because attribution is owed by source and
    `microclimate` reports `nws` or `open_meteo`. What must hold is that each one said
    something about what it could and could not establish.
    """
    from longrun.core.models.plan import Plan

    out = tmp_path / "out"
    runner.invoke(
        app,
        ["repair", str(route_file), "--date", "2026-03-15", "--start", "07:30", "--out", str(out)],
    )
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    silent = sorted(r.name for r in plan.results if not r.coverage)
    assert not silent, f"these scorers reported no coverage at all: {silent}"
    assert {r.name for r in plan.results} == set(SCORERS) | set(NOT_YET_IMPLEMENTED)


def test_the_sheet_carries_pacing_caveats(route_file: Path, tmp_path: Path) -> None:
    """Scope 12: population-curve pacing must be labelled a guess."""
    out = tmp_path / "out"
    runner.invoke(
        app,
        ["repair", str(route_file), "--date", "2026-03-15", "--start", "07:30", "--out", str(out)],
    )
    sheet = (out / "sheet.md").read_text(encoding="utf-8")
    assert "population" in sheet.lower()


def test_verification_runs_and_reports_skips(route_file: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    runner.invoke(
        app,
        ["repair", str(route_file), "--date", "2026-03-15", "--start", "07:30", "--out", str(out)],
    )
    sheet = (out / "sheet.md").read_text(encoding="utf-8")
    assert "Verification" in sheet
    assert "skipped" in sheet


def test_target_distance_is_checked_when_given(route_file: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    runner.invoke(
        app,
        [
            "repair",
            str(route_file),
            "--date",
            "2026-03-15",
            "--start",
            "07:30",
            "--out",
            str(out),
            "--target-km",
            "50",
        ],
    )
    sheet = (out / "sheet.md").read_text(encoding="utf-8")
    assert "distance_in_tolerance" in sheet


def test_a_malformed_gpx_is_a_clean_error_not_a_traceback(tmp_path: Path) -> None:
    bad = tmp_path / "bad.gpx"
    bad.write_text("<gpx><unclosed>", encoding="utf-8")
    result = runner.invoke(app, ["repair", str(bad), "--date", "2026-03-15"])
    assert result.exit_code == 2
    assert "could not parse" in result.stderr


def test_a_bad_start_time_is_a_clean_error(route_file: Path) -> None:
    result = runner.invoke(
        app, ["repair", str(route_file), "--date", "2026-03-15", "--start", "breakfast"]
    )
    assert result.exit_code == 2
    assert "HH:MM" in result.stderr


def test_output_to_stdout_when_no_out_directory(route_file: Path) -> None:
    result = runner.invoke(
        app, ["repair", str(route_file), "--date", "2026-03-15", "--start", "07:30"]
    )
    assert result.exit_code == 0
    assert result.stdout.lstrip().startswith("# Plan")


def test_plan_json_round_trips(route_file: Path, tmp_path: Path) -> None:
    """The plan schema is the API contract (scope 10.3); the CLI must emit a valid one."""
    from longrun.core.models.plan import Plan

    out = tmp_path / "out"
    runner.invoke(
        app,
        ["repair", str(route_file), "--date", "2026-03-15", "--start", "07:30", "--out", str(out)],
    )
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    assert plan.route.length_m > 0
    assert len(plan.results) == len(SCORERS) + len(NOT_YET_IMPLEMENTED)


def test_repair_is_deterministic_apart_from_the_plan_id(route_file: Path, tmp_path: Path) -> None:
    """A golden route must produce the same sheet every run.

    Two things in a sheet are legitimately not reproducible and are normalised out: the
    plan id, which is a uuid, and the manifest's wall-clock timings, which M2.7c started
    recording so the scope 6.4 budget could be measured. A stopwatch reading is not a
    measurement of the route, which is why `expected.json` has never carried one — and why
    this failed on CI's slower Windows runner and not on this machine, where both runs
    happened to round to the same tenth of a second.
    """
    # The slowest tools are named in stopwatch order, so on a busy machine the names move too.
    timings = re.compile(r"Slowest: .*|[\d.]+ s( total)?")
    plan_id = re.compile(r"plan `[^`]+`")
    sheets = []
    for i in range(2):
        out = tmp_path / f"out{i}"
        runner.invoke(
            app,
            [
                "repair",
                str(route_file),
                "--date",
                "2026-03-15",
                "--start",
                "07:30",
                "--out",
                str(out),
            ],
        )
        text = (out / "sheet.md").read_text(encoding="utf-8")
        text, ids = plan_id.subn("plan <id>", text)
        assert ids == 1, "the plan id is on the sheet once"
        sheets.append(timings.sub("<elapsed>", text))
    assert sheets[0] == sheets[1]


def test_the_cache_directory_env_var_reaches_the_command(
    route_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LONGRUN_CACHE_DIR is wired to the cache, not merely documented in .env.example."""
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("LONGRUN_CACHE_DIR", str(cache_dir))
    result = runner.invoke(
        app, ["repair", str(route_file), "--date", "2026-03-15", "--start", "07:30"]
    )
    assert result.exit_code == 0
    assert (cache_dir / "cache.sqlite").exists()


def test_no_cache_directory_means_no_files_are_written(
    route_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unconfigured, the cache is in-memory: a plain run must not litter the filesystem."""
    # A directory of its own, because `route_file` writes its GPX into tmp_path.
    workdir = tmp_path / "cwd"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    result = runner.invoke(
        app, ["repair", str(route_file), "--date", "2026-03-15", "--start", "07:30"]
    )
    assert result.exit_code == 0
    assert list(workdir.iterdir()) == []


def test_the_offline_env_var_reaches_the_command(
    route_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scope 4.4: LONGRUN_OFFLINE=1 must turn on no-miss mode without the flag.

    Golden and contract runs rely on the environment variable alone, so a flag-only
    implementation would leave them quietly able to reach the network.

    The command resolves the flag against the environment, and the one cache its plan uses (M34)
    is opened with that, which is what this asserts.
    """
    from longrun import runtime

    seen: list[bool] = []
    real = runtime.runners_cache

    def spy(*args: object, offline: bool = False, **kwargs: object) -> object:
        seen.append(offline)
        return real(*args, offline=offline, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(runtime, "runners_cache", spy)
    monkeypatch.setenv("LONGRUN_OFFLINE", "1")
    runner.invoke(app, ["repair", str(route_file), "--date", "2026-03-15", "--start", "07:30"])
    assert seen == [True]


def test_installed_entry_point_works() -> None:
    """The subprocess smoke test: proves `[project.scripts]` actually resolves.

    **Unmarked in M13.3.** This carried `pytest.mark.network` and opens no socket - it
    starts a subprocess, and `conftest._block_network` patches `socket.socket.connect` in
    *this* interpreter, which a subprocess would not inherit in any case. So the marker
    bought nothing and cost the one thing in the suite that checks the packaging: it ran
    on a laptop when somebody typed `-m network` and nowhere else, for ten milestones. It
    costs about a second.

    It also did not test what it says. `python -m longrun.cli.main` proves the module is
    importable in a fresh interpreter, which is worth having and is *not* the entry point -
    `[project.scripts] longrun = "longrun.cli.main:app"` could be missing, misspelled or
    pointing at a name that no longer exists and this would still pass. Both are checked
    now, and the console script is looked up rather than assumed: a sync that installed no
    script is exactly the failure this test's name promises to catch, so it is an assertion
    and not a skip.
    """
    module = subprocess.run(
        [sys.executable, "-m", "longrun.cli.main", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert module.returncode == 0, module.stderr
    assert "longrun" in module.stdout

    script = shutil.which("longrun")
    assert script is not None, (
        "no `longrun` executable on PATH: [project.scripts] did not produce one, which is "
        "the packaging failure this test exists for"
    )
    installed = subprocess.run([script, "--version"], capture_output=True, text=True, check=False)
    assert installed.returncode == 0, installed.stderr
    assert "longrun" in installed.stdout


# --- freeze-fixture ---------------------------------------------------------
#
# The command itself needs a database and is exercised in tests/contract. What is
# hermetic is everything it does *before* connecting - which is where a typo in a layer
# name should be caught, rather than after a ten-second connection timeout.


def test_freeze_fixture_is_registered() -> None:
    assert "freeze-fixture" in runner.invoke(app, ["--help"]).stdout


def test_an_unknown_layer_is_refused_before_connecting(route_file: Path, tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "freeze-fixture",
            str(route_file),
            "--out",
            str(tmp_path / "fixtures"),
            "--layers",
            "ways,fountains",
        ],
    )
    assert result.exit_code == 2
    assert "fountains" in result.stderr
    assert "known layers are" in result.stderr
    assert not (tmp_path / "fixtures").exists(), "nothing is written before the layers check"


def test_a_malformed_gpx_is_refused_by_freeze_too(tmp_path: Path) -> None:
    bad = tmp_path / "bad.gpx"
    bad.write_text("<gpx>", encoding="utf-8")
    result = runner.invoke(app, ["freeze-fixture", str(bad), "--out", str(tmp_path / "fixtures")])
    assert result.exit_code == 2
    assert "could not parse" in result.stderr


# --- export -----------------------------------------------------------------
#
# The point of `export` reading a stored plan rather than rescoring is that the fixtures
# and the DEM may be gone by the time anyone wants a sheet. These tests run it against a
# plan file with the fixture directory deleted, which is the only way to prove that.


def _stored_plan(route_file: Path, tmp_path: Path) -> Path:
    out = tmp_path / "run"
    result = runner.invoke(
        app, ["repair", str(route_file), "--date", "2026-09-12", "--out", str(out)]
    )
    assert result.exit_code == 0, result.stdout
    return out / "plan.json"


def test_export_renders_markdown_from_a_stored_plan(route_file: Path, tmp_path: Path) -> None:
    plan_path = _stored_plan(route_file, tmp_path)
    result = runner.invoke(app, ["export", str(plan_path), "--md"])
    assert result.exit_code == 0, result.stdout
    assert result.stdout.lstrip().startswith("# Plan")


def test_export_writes_a_self_contained_html_sheet(route_file: Path, tmp_path: Path) -> None:
    plan_path = _stored_plan(route_file, tmp_path)
    sheet = tmp_path / "sheet.html"
    result = runner.invoke(app, ["export", str(plan_path), "--html", "--out", str(sheet)])

    assert result.exit_code == 0, result.stdout
    text = sheet.read_text(encoding="utf-8")
    assert text.startswith("<!doctype html>")
    # The map library is in the file, and its source holds both words, so what is checked is
    # the document around the scripts. `ui/gestures/sheet.spec.ts` watches what a browser
    # asks for. `found` and not `text` in the assertion: pytest takes minutes to explain a
    # failure on a string of a megabyte.
    document = re.sub(r"(<(script|style)\b[^>]*>).*?</\2>", r"\1", text, flags=re.S)
    assert "<script" in document
    found = re.findall(r"\b(?:href|src)=.{0,60}", document)
    assert found == []


def test_export_refuses_two_formats_at_once(route_file: Path, tmp_path: Path) -> None:
    plan_path = _stored_plan(route_file, tmp_path)
    result = runner.invoke(app, ["export", str(plan_path), "--html", "--md"])
    assert result.exit_code == 2
    # The message names the flags that were actually given, which matters now there are
    # five of them: "choose one of --html or --md" is unhelpful when you passed --fit too.
    assert "--html" in result.stderr and "--md" in result.stderr


def test_export_refuses_a_course_with_no_destination(route_file: Path, tmp_path: Path) -> None:
    """FIT is binary and cannot go to stdout; the same rule covers all three courses."""
    plan_path = _stored_plan(route_file, tmp_path)
    result = runner.invoke(app, ["export", str(plan_path), "--fit"])
    assert result.exit_code == 2
    assert "--out" in result.stderr


def test_export_writes_a_fit_course_that_decodes(route_file: Path, tmp_path: Path) -> None:
    """End to end through the CLI, decoded back with CRC checking on."""
    fitdecode = pytest.importorskip("fitdecode")
    plan_path = _stored_plan(route_file, tmp_path)
    out = tmp_path / "course.fit"
    result = runner.invoke(app, ["export", str(plan_path), "--fit", "--out", str(out)])

    assert result.exit_code == 0, result.output
    assert out.exists()
    frames = list(
        fitdecode.FitReader(BytesIO(out.read_bytes()), check_crc=fitdecode.CrcCheck.RAISE)
    )
    assert (
        any(isinstance(f, fitdecode.FitDataMessage) and f.name == "course_point" for f in frames)
        or not Plan.model_validate_json(plan_path.read_text(encoding="utf-8")).waypoints
    )


def test_export_reports_an_unreadable_plan_cleanly(tmp_path: Path) -> None:
    bad = tmp_path / "not-a-plan.json"
    bad.write_text("{", encoding="utf-8")
    result = runner.invoke(app, ["export", str(bad), "--md"])
    assert result.exit_code == 2
    assert "could not read" in result.stderr


def test_summary_names_every_scorer_and_the_unchecked_sources(
    route_file: Path, tmp_path: Path
) -> None:
    plan_path = _stored_plan(route_file, tmp_path)
    result = runner.invoke(app, ["summary", str(plan_path)])

    assert result.exit_code == 0, result.stdout
    assert "sun_exposure" in result.stdout
    assert "verification:" in result.stdout
    assert "unchecked_sources" in result.stdout


def test_the_manifest_records_how_long_each_scorer_took(route_file: Path, tmp_path: Path) -> None:
    """Scope 6.4 wants per-tool elapsed time so the budget is measured, not assumed.

    `Manifest.tool_calls` existed from M1.1 with nothing writing to it, which meant "which
    scorer is slow" was a question only a profiler could answer. Filling it answered R5 in
    one run: on a real corridor `sun_exposure` was 2.00 s of a 2.01 s total.
    """
    out = tmp_path / "run"
    result = runner.invoke(
        app, ["repair", str(route_file), "--date", "2026-09-12", "--out", str(out)]
    )
    assert result.exit_code == 0, result.stdout

    from longrun.core.models.plan import Plan

    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    recorded = {call.tool for call in plan.manifest.tool_calls}
    assert recorded == set(SCORERS), "every scorer that ran should be timed"
    assert plan.manifest.total_elapsed_s >= 0.0


def test_refresh_writes_the_refreshed_plan_back(tmp_path: Path) -> None:
    """End to end, and proof the write happens at all - the MCP tool never wrote anything.

    The route comes from a golden fixture so the pass has layers to read; what matters is
    that the file on disk afterwards carries the new date, the same id, and carried scorers.
    """
    directory = Path("tests/golden/routes/synthetic-hazards")
    out = tmp_path / "out"
    made = runner.invoke(
        app,
        [
            "repair",
            str(directory / "route.gpx"),
            "--date",
            "2026-03-15",
            "--start",
            "07:00",
            "--fixtures",
            str(directory / "fixtures"),
            "--cache",
            str(directory / "cache.sqlite"),
            "--out",
            str(out),
        ],
        env={"LONGRUN_OFFLINE": "1"},
    )
    assert made.exit_code == 0, made.output

    plan_path = out / "plan.json"
    before = Plan.model_validate_json(plan_path.read_text(encoding="utf-8"))

    refreshed = runner.invoke(
        app,
        [
            "refresh",
            str(plan_path),
            "--date",
            "2026-03-20",
            "--fixtures",
            str(directory / "fixtures"),
            "--cache",
            str(directory / "cache.sqlite"),
        ],
        env={"LONGRUN_OFFLINE": "1"},
    )
    assert refreshed.exit_code == 0, refreshed.output
    assert "re-scored" in refreshed.output and "carried" in refreshed.output

    after = Plan.model_validate_json(plan_path.read_text(encoding="utf-8"))
    assert after.id == before.id, "a refresh restates a plan; it does not mint a new one"
    assert after.request.date.isoformat() == "2026-03-20"
    assert [r.name for r in after.results if r.carried], "nothing was carried"
    assert [p.ele_m for p in after.route.points] == [p.ele_m for p in before.route.points]


def test_refresh_dry_run_says_what_it_would_do_and_writes_nothing(tmp_path: Path) -> None:
    directory = Path("tests/golden/routes/synthetic-hazards")
    out = tmp_path / "out"
    runner.invoke(
        app,
        [
            "repair",
            str(directory / "route.gpx"),
            "--date",
            "2026-03-15",
            "--fixtures",
            str(directory / "fixtures"),
            "--cache",
            str(directory / "cache.sqlite"),
            "--out",
            str(out),
        ],
        env={"LONGRUN_OFFLINE": "1"},
    )
    plan_path = out / "plan.json"
    stamp = plan_path.stat().st_mtime_ns

    result = runner.invoke(
        app,
        ["refresh", str(plan_path), "--date", "2026-03-20", "--dry-run"],
        env={"LONGRUN_OFFLINE": "1"},
    )
    assert result.exit_code == 0, result.output
    assert "would re-score" in result.output and "would carry" in result.output
    assert plan_path.stat().st_mtime_ns == stamp, "--dry-run wrote to the plan"


def test_refresh_as_the_scope_writes_it_keeps_the_plans_own_day_and_hour(tmp_path: Path) -> None:
    """`longrun refresh plan.json` was refused for want of a date, and an 08:30 start given a
    date and no hour was quietly moved to 07:00."""
    directory = Path("tests/golden/routes/synthetic-hazards")
    out = tmp_path / "out"
    files = ["--fixtures", str(directory / "fixtures"), "--cache", str(directory / "cache.sqlite")]
    offline = {"LONGRUN_OFFLINE": "1"}
    args = ["repair", str(directory / "route.gpx"), "--date", "2026-03-15", "--start", "08:30"]
    runner.invoke(app, [*args, *files, "--out", str(out)], env=offline)
    plan_path = out / "plan.json"

    result = runner.invoke(app, ["refresh", str(plan_path), *files], env=offline)
    assert result.exit_code == 0, result.output
    after = Plan.model_validate_json(plan_path.read_text(encoding="utf-8"))
    assert after.etas[0].isoformat() == "2026-03-15T08:30:00"

    runner.invoke(app, ["refresh", str(plan_path), "--date", "2026-03-20", *files], env=offline)
    after = Plan.model_validate_json(plan_path.read_text(encoding="utf-8"))
    assert after.etas[0].isoformat() == "2026-03-20T08:30:00"
    assert "2026-03-20" in (out / "sheet.md").read_text(encoding="utf-8"), "the old sheet stayed"


def test_a_refresh_writes_a_sheet_beside_a_plan_json_and_no_other(tmp_path: Path) -> None:
    """`--out p/plan_tue.json` left `p/plan.json` on its own day and put Tuesday's sheet beside it.
    So did a refresh of `p/plan_tue.json` itself."""
    directory = Path("tests/golden/routes/synthetic-hazards")
    out = tmp_path / "out"
    files = ["--fixtures", str(directory / "fixtures"), "--cache", str(directory / "cache.sqlite")]
    offline = {"LONGRUN_OFFLINE": "1"}
    args = ["repair", str(directory / "route.gpx"), "--date", "2026-03-15", *files]
    runner.invoke(app, [*args, "--out", str(out)], env=offline)
    plan, sheet, other = out / "plan.json", out / "sheet.md", out / "plan_fri.json"
    was, stored = sheet.read_bytes(), plan.read_bytes()

    for args in (
        ["refresh", str(plan), "--date", "2026-03-20", "--out", str(other)],
        ["refresh", str(other), "--date", "2026-03-21"],
    ):
        result = runner.invoke(app, [*args, *files], env=offline)
        assert result.exit_code == 0, result.output
        assert sheet.read_bytes() == was and plan.read_bytes() == stored
    assert Plan.model_validate_json(other.read_text("utf-8")).request.date.isoformat() == (
        "2026-03-21"
    )

    # A folder is where a plan.json goes, as `plan` and `repair` have it, and a sheet with it.
    friday = tmp_path / "friday"
    friday.mkdir()
    args = ["refresh", str(plan), "--date", "2026-03-20", "--out", str(friday)]
    result = runner.invoke(app, [*args, *files], env=offline)
    assert result.exit_code == 0, result.output
    assert "2026-03-20" in (friday / "sheet.md").read_text(encoding="utf-8")
    assert "2026-03-20" in (friday / "plan.json").read_text(encoding="utf-8")
    assert sheet.read_bytes() == was and plan.read_bytes() == stored


def test_refresh_refuses_a_file_that_is_not_a_plan(tmp_path: Path) -> None:
    bad = tmp_path / "not-a-plan.json"
    bad.write_text("{}", encoding="utf-8")
    result = runner.invoke(app, ["refresh", str(bad), "--date", "2026-03-20"])
    assert result.exit_code == 2


def test_refresh_refuses_a_scorer_no_one_answers_to(tmp_path: Path) -> None:
    directory = Path("tests/golden/routes/synthetic-hazards")
    out = tmp_path / "out"
    runner.invoke(
        app,
        [
            "repair",
            str(directory / "route.gpx"),
            "--date",
            "2026-03-15",
            "--fixtures",
            str(directory / "fixtures"),
            "--cache",
            str(directory / "cache.sqlite"),
            "--out",
            str(out),
        ],
        env={"LONGRUN_OFFLINE": "1"},
    )
    result = runner.invoke(
        app,
        ["refresh", str(out / "plan.json"), "--date", "2026-03-20", "--only", "lightng"],
    )
    assert result.exit_code == 2


# --- `longrun plan`'s must-avoids (scope 6.4, M12.3) --------------------------
#
# The CLI half of `PlanSubmission`'s parity. A parameter the UI had and a command did not
# would be a capability only the UI had, which is the one thing scope 3.9 forbids - so the
# two grew together and are asserted on both sides.


def _square(path: Path, half_deg: float) -> Path:
    import json as _json

    lat, lon = 37.7749, -122.4194
    ring = [
        [lon - half_deg, lat - half_deg],
        [lon + half_deg, lat - half_deg],
        [lon + half_deg, lat + half_deg],
        [lon - half_deg, lat + half_deg],
        [lon - half_deg, lat - half_deg],
    ]
    path.write_text(_json.dumps({"type": "Polygon", "coordinates": [ring]}), encoding="utf-8")
    return path


def test_plan_takes_the_same_two_must_avoids_the_api_does() -> None:
    """`PlanSubmission` grew `avoid_names` and `avoid_polygons` in M12.3, and this is the
    direction its own test cannot check.

    **Asked of the command, not of its help text.** The first version read the two switches
    out of `plan --help`, which passed locally and failed on both CI legs: Typer renders
    help through Rich, and Rich's option highlighter styles a switch in pieces, so a
    coloured `--avoid-name` is not the substring `--avoid-name`. CI sets `FORCE_COLOR` and
    a developer shell usually does not, which makes rendered help a test that agrees with
    whoever ran it last. What the milestone actually promised is that the flag *exists*,
    and `click` knows that without rendering anything.
    """
    from typer.main import get_command

    plan_command = get_command(app).commands["plan"]  # type: ignore[attr-defined]
    switches = {switch for param in plan_command.params for switch in param.opts}

    assert "--avoid-name" in switches
    assert "--avoid-polygon" in switches


def test_an_avoid_polygon_is_rounded_before_anything_is_routed(tmp_path: Path) -> None:
    """M5.13: an avoid area travels inside `custom_model` and `CachedRouter` hashes that
    into its key, so this happens before the router is opened rather than after."""
    from longrun.cli.repair import avoid_areas

    areas = avoid_areas([_square(tmp_path / "small.json", 0.002)])

    assert len(areas) == 1
    ring = areas[0]["geometry"]["coordinates"][0]
    assert all(value == round(value, 6) for point in ring for value in point)


def test_an_over_cap_avoid_polygon_stops_the_plan_by_name_with_its_size(tmp_path: Path) -> None:
    """A polygon is a shape the runner drew: there is nothing to be uncertain about, so it
    stops the plan rather than becoming a note. A name that will not geocode is a note,
    because prose is ambiguous - that asymmetry is deliberate and `avoid_areas` says so.

    It also exits before the router is reached, which is what makes this testable at all
    in a suite that must not open a socket."""
    result = runner.invoke(
        app,
        [
            "plan",
            "--from",
            "37.7955,-122.3937",
            "--to",
            "37.7715,-122.4686",
            "--date",
            "2026-09-15",
            "--avoid-polygon",
            str(_square(tmp_path / "huge.json", 0.03)),
        ],
    )

    assert result.exit_code == 2
    assert "km2" in result.output


# --- the vector a plan is drawn with (M24, ADR 0051) -----------------------------------

_ENDS = ["--from", "37.7955,-122.3937", "--to", "37.7715,-122.4686", "--date", "2026-09-15"]


def test_plan_can_be_asked_for_neutral_over_a_fitted_vector() -> None:
    """`--neutral` is the per-plan way back to stock foot_priority. `PlanSubmission` grew
    `neutral` in the same commit; `test_api.py` checks that direction."""
    from typer.main import get_command

    plan_command = get_command(app).commands["plan"]  # type: ignore[attr-defined]
    switches = {switch for param in plan_command.params for switch in param.opts}

    assert "--neutral" in switches


def test_two_named_vectors_stop_the_plan_before_anything_is_routed() -> None:
    result = runner.invoke(app, ["plan", *_ENDS, "--neutral", "--avoid-high-stress"])

    assert result.exit_code == 2
    assert "two vectors" in result.output


def _record_and_refuse(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """GraphHopper's stand-in: keep each request's custom model, then answer "no route".

    `NoRouteError` exits 4 after the model was chosen and sent, so the vector a plan asked
    for is observable without running a single scorer.
    """
    from longrun.core.routing.base import NoRouteError

    sent: list[Any] = []

    class _Refusing:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def paths(self, body: dict[str, Any], waypoints: list[Any]) -> list[Any]:
            sent.append(body.get("custom_model"))
            raise NoRouteError(waypoints[0], waypoints[-1], detail="recorded the request")

    monkeypatch.setattr("longrun.core.routing.graphhopper.GraphHopperRouter", _Refusing)
    return sent


def test_a_saved_fit_is_the_model_a_plan_asks_the_router_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0021's "the default for the runner it was fitted for", end to end through the
    command: the profile's vector reaches the request body, and `--neutral` sends none."""
    from longrun.core.models.profile import (
        FittedRouting,
        PreferenceEntry,
        PreferenceProfile,
        Provenance,
    )
    from longrun.core.preferences.store import save_profile
    from longrun.core.routing.custom_model import CustomModelParams, to_custom_model
    from longrun.core.routing.graphhopper import NO_FERRY

    fitted = CustomModelParams(lts3=0.25, path_bonus=0.5)
    profile = PreferenceProfile(
        routing=PreferenceEntry(
            value=FittedRouting(params=fitted, labeler="runner-1", pairs=50),
            provenance=Provenance.INFERRED,
        )
    )
    path = save_profile(profile, tmp_path / "profile.yaml")
    sent = _record_and_refuse(monkeypatch)
    args = [
        "plan",
        *_ENDS,
        "--router",
        "http://router.invalid",
        "--profile",
        str(path),
        "--cache",
        str(tmp_path / "cache.sqlite"),
    ]

    fitted_run = runner.invoke(app, args)
    neutral_run = runner.invoke(app, [*args, "--neutral"])

    assert (fitted_run.exit_code, neutral_run.exit_code) == (4, 4)
    # More than one request each: a refused route is asked about again, pair by pair, to say
    # where the gap is. Every one of them carries the vector the run was asked for.
    asked_fitted = {"priority": [*to_custom_model(fitted, profile)["priority"], NO_FERRY]}
    neutral = {"priority": [NO_FERRY]}
    assert sent[0] == asked_fitted and sent[-1] == neutral
    assert all(model in (asked_fitted, neutral) for model in sent)
    assert "drawn with fitted for runner-1 from 50 pairs" in fitted_run.output
    assert "was not used" in neutral_run.output


@pytest.mark.parametrize("flags", [[], ["--neutral"], ["--avoid-high-stress"]])
def test_a_plan_says_the_scenery_it_was_drawn_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    """The router was sent a model and the line said "neutral" (ADR 0133)."""
    sent = _record_and_refuse(monkeypatch)
    args = ["plan", *_ENDS, "--router", "http://router.invalid", *flags]
    args += ["--cache", str(tmp_path / "c.sqlite"), "--profile", str(tmp_path / "none.yaml")]

    done = runner.invoke(app, [*args, "--set", "scenery_vs_directness=0.8"])

    assert done.exit_code == 4, done.output
    paths = {"if": "!(road_class == PATH || road_class == FOOTWAY)", "multiply_by": "0.5556"}
    assert paths in sent[0]["priority"]
    (said,) = [line for line in done.output.splitlines() if line.startswith("drawn with ")]
    assert said.endswith("from your profile: paths and footways preferred 1.8 to 1 for scenery")
    assert not said.startswith("drawn with neutral")


# --- whose start time a plan is scored at ----------------------------------------------


@pytest.mark.parametrize(
    ("flag", "filed", "said", "scored"),
    [
        # Codex on #29: the default was the string "07:00", so asking for it looked like not
        # asking, and whatever the file or the sentence said replaced it.
        ("07:00", None, "08:00", "07:00"),
        ("07:00", "08:00", None, "07:00"),
        (None, "07:00", "08:00", "07:00"),
        ("06:15", "08:00", "09:00", "06:15"),
        (None, None, "08:00", "08:00"),
        (None, "08:00", None, "08:00"),
        (None, None, None, "07:00"),
    ],
)
def test_a_start_time_somebody_gave_is_never_mistaken_for_the_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flag: str | None,
    filed: str | None,
    said: str | None,
    scored: str,
) -> None:
    """The flag, then the request file, then the sentence, then 07:00."""
    from longrun.cli import plan as plan_module
    from longrun.planning import BadRequest

    ends = {"from": "37.7955,-122.3937", "to": "37.7715,-122.4686"}
    times: list[str] = []

    def heard(asked: Any, *args: Any, **kwargs: Any) -> Any:
        times.append(f"{asked.start_at:%H:%M}")
        raise BadRequest("far enough")

    monkeypatch.setattr(plan_module, "run_plan", heard)
    monkeypatch.setattr(
        plan_module, "read_say", lambda *a, **k: {**ends, **({"start": said} if said else {})}
    )

    request = {"date": "2026-09-15"}
    if filed:
        request["start"] = filed
    if said:
        request["say"] = "a run"
    else:
        request.update(ends)
    path = tmp_path / "request.yaml"
    path.write_text(json.dumps(request), encoding="utf-8")
    args = ["plan", str(path), "--rounds", "0", "--router", "http://router.invalid"]
    args += ["--cache", str(tmp_path / "cache.sqlite")]
    result = runner.invoke(app, [*args, *(["--start", flag] if flag else [])])

    assert "far enough" in result.output, result.output
    assert times == [scored]


def test_every_door_says_what_a_failed_check_gets_with_no_rounds() -> None:
    """`plan --rounds 0` said "scores the route once", and scope 8.1 step 9 goes back whatever the
    rounds were. A repair of 0 rounds asks no router. Read from the options themselves, for the
    reason given above."""
    import typer.main

    from longrun.agent.loop import CHECKS_BUT_WITH_0, CHECKS_TOO
    from longrun.tools.base import ToolSettings
    from longrun.tools.server import build_server

    commands = typer.main.get_command(app).commands  # type: ignore[attr-defined]
    said = {"plan": CHECKS_TOO, "repair": CHECKS_BUT_WITH_0}
    for name, words in said.items():
        [rounds] = [p for p in commands[name].params if p.name == "rounds"]
        assert words in rounds.help
    for tool in build_server(ToolSettings())._tool_manager.list_tools():
        if tool.name in said:
            assert said[tool.name] in tool.description
