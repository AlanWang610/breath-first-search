"""A stored plan's earlier versions (scope 10.3): kept on every overwrite, never listed as plans."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from typer.testing import CliRunner

import longrun.cli
from longrun.cli.main import app
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.plan import Plan
from longrun.core.models.request import PlanRequest
from longrun.core.plan.versions import KEEP, find_version, list_versions, store_plan
from longrun.core.plan.warnings import GUESSED_SAID


def _plan(day: int = 1) -> Plan:
    points = [RoutePoint(lat=39.0, lon=-94.6 + i * 0.001, cum_dist_m=i * 86.0) for i in range(4)]
    return Plan(
        id="p",
        request=PlanRequest(mode="repair", date=date(2026, 9, day)),
        route=Route(id="r", points=points),
    )


def test_overwriting_a_plan_keeps_what_was_there(tmp_path: Path) -> None:
    path = tmp_path / "p" / "plan.json"
    store_plan(_plan(1), path)
    store_plan(_plan(2), path)

    versions = list_versions(path)
    assert [(v.number, v.current) for v in versions] == [(1, False), (2, True)]
    first = Plan.model_validate_json(versions[0].path.read_text(encoding="utf-8"))
    assert first.request.date == date(2026, 9, 1)
    assert Plan.model_validate_json(path.read_text(encoding="utf-8")).request.date.day == 2


def test_writing_the_same_plan_again_is_not_a_version(tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    store_plan(_plan(), path)
    store_plan(_plan(), path)

    assert [v.number for v in list_versions(path)] == [1]


def test_history_is_bounded_and_numbers_are_never_reused(tmp_path: Path) -> None:
    """A diff link says "version 3"; if the number moved to another plan it would lie."""
    path = tmp_path / "plan.json"
    for day in range(1, KEEP + 5):
        store_plan(_plan(day), path)

    numbers = [v.number for v in list_versions(path)]
    assert len(numbers) == KEEP + 1
    assert numbers[-1] == KEEP + 4
    assert find_version(path, 1) is None
    assert find_version(path, numbers[-1]).current  # type: ignore[union-attr]


def test_versions_are_not_mistaken_for_plans(tmp_path: Path) -> None:
    """The plan list globs `*/plan.json` and `*.json`; neither may find history."""
    store_plan(_plan(1), tmp_path / "a" / "plan.json")
    store_plan(_plan(2), tmp_path / "a" / "plan.json")
    store_plan(_plan(1), tmp_path / "b.json")
    store_plan(_plan(2), tmp_path / "b.json")

    found = sorted(tmp_path.glob("*/plan.json")) + sorted(tmp_path.glob("*.json"))
    assert [p.relative_to(tmp_path).as_posix() for p in found] == ["a/plan.json", "b.json"]


def test_repairing_into_a_directory_that_holds_a_plan_keeps_that_plan(tmp_path: Path) -> None:
    gpx, out = tmp_path / "run.gpx", tmp_path / "out"
    points = "".join(f'<trkpt lat="39.0" lon="{-94.6 + i * 0.001}"/>' for i in range(12))
    gpx.write_text(
        '<gpx version="1.1" creator="t" xmlns="http://www.topografix.com/GPX/1/1">'
        f"<trk><trkseg>{points}</trkseg></trk></gpx>",
        encoding="utf-8",
    )
    plan = out / "plan.json"
    store_plan(_plan(), plan)
    before = plan.read_bytes()

    said = ["repair", str(gpx), "--date", "2026-09-20", "--offline", "--out", str(out)]
    said += ["--fixtures", str(tmp_path / "none"), "--cache", str(tmp_path / "cache.sqlite")]
    result = CliRunner().invoke(app, said)

    assert result.exit_code == 0, result.output
    assert [v.path.read_bytes() for v in list_versions(plan) if not v.current] == [before]


def test_a_repair_still_says_what_a_name_was_taken_for(tmp_path: Path) -> None:
    """The stored ends are places, so the names behind them are not read again."""
    guessed = f"'Airport'{GUESSED_SAID}, and this run is at the likeliest that has it"
    old = "nothing longer than 9.1 km was found"
    path, out = tmp_path / "plan.json", tmp_path / "out"
    store_plan(_plan().model_copy(update={"warnings": [guessed, old]}), path)

    said = ["repair", str(path), "--date", "2026-09-20", "--offline", "--out", str(out)]
    said += ["--fixtures", str(tmp_path / "none"), "--cache", str(tmp_path / "cache.sqlite")]
    result = CliRunner().invoke(app, said)

    assert result.exit_code == 0, result.output
    warnings = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8")).warnings
    assert warnings.count(guessed) == 1
    assert old not in warnings, "what the old line was like is not said of the new one"


def test_no_command_that_plans_writes_over_a_stored_plan_by_itself() -> None:
    """`plan --out` needs a router to run, so this reads it: `store_plan` or nothing."""
    for module in ("edit", "metrics", "plan", "refresh", "repair"):
        text = (Path(longrun.cli.__file__).parent / f"{module}.py").read_text(encoding="utf-8")
        assert "model_dump_json" not in text, f"cli/{module}.py writes a plan past store_plan"


def test_the_sheet_and_the_course_beside_a_plan_are_that_plans(tmp_path: Path) -> None:
    """A runner opens the sheet. After an edit it named the old line and the course took it."""
    path = tmp_path / "plan.json"
    store_plan(_plan(1), path)
    assert not (tmp_path / "sheet.md").exists(), "a folder that has none is not given one"
    for name in ("sheet.md", "course.gpx"):
        (tmp_path / name).write_text("the old one", encoding="utf-8")

    store_plan(_plan(2), path)
    assert "2026-09-02" in (tmp_path / "sheet.md").read_text(encoding="utf-8")
    assert "<trkpt" in (tmp_path / "course.gpx").read_text(encoding="utf-8")


def test_a_sheet_beside_a_plan_of_another_name_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "sheet.md").write_text("somebody else's", encoding="utf-8")
    store_plan(_plan(1), tmp_path / "b.json")
    store_plan(_plan(2), tmp_path / "b.json")
    assert (tmp_path / "sheet.md").read_text(encoding="utf-8") == "somebody else's"


def test_a_plan_is_never_read_half_written(tmp_path: Path) -> None:
    """The file was emptied and then written, and a request between the two read no plan."""
    import threading

    target = tmp_path / "plan.json"
    plans = [_plan(), _plan().model_copy(update={"warnings": ["x" * 2_000_000]})]
    store_plan(plans[0], target)
    stop, bad = threading.Event(), []

    def read() -> None:
        while not stop.is_set():
            text = target.read_text(encoding="utf-8")
            if not text.endswith("}"):
                bad.append(len(text))

    reader = threading.Thread(target=read)
    reader.start()
    for turn in range(30):
        store_plan(plans[turn % 2], target)
    stop.set()
    reader.join()
    assert bad == []
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == ["plan.json"]
