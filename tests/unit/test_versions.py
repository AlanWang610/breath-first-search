"""A stored plan's earlier versions (scope 10.3): kept on every overwrite, never listed as plans."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.plan import Plan
from longrun.core.models.request import PlanRequest
from longrun.core.plan.versions import KEEP, find_version, list_versions, store_plan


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
