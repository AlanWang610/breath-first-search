"""A stored plan's earlier versions, so that two of them can be compared (scope 10.3).

Scope 10.3's plan list offers "`route_diff` between versions", and until this module there
was only ever one version: a lock, a reroute and a refresh each wrote over `plan.json`, so
what the plan said before the edit was gone the moment the edit landed.

`store_plan` is the one way a stored plan is overwritten. It moves the bytes it is about to
replace into `<name>.versions/0001.json` beside the plan, and then writes. **The current plan
stays where it was**, because every reader - `longrun export`, the API's `_plan_path`, a
golden - opens `plan.json` and none of them should have to know that history exists. The
directory name ends in `.versions` rather than `.json` so that neither of the plan list's
two globs can mistake an old version for a plan.

Nothing here reads the clock. A version's time is its file's modification time, which is
when it stopped being the current plan.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.plan import Plan
    from longrun.core.plan.refresh import Refreshed

#: How many superseded versions are kept. A stored 100 km plan is megabytes, and an evening
#: of locks and unlocks writes one per click; twenty is further back than a person compares.
KEEP = 20


class OutOfTime(RuntimeError):
    """A re-score stopped before it had answered what the stored plan already answers."""


class PlanVersion(BaseModel):
    """One version of a stored plan, and where it is."""

    model_config = ConfigDict(frozen=True)

    #: 1 for the first version ever superseded. The current plan has the next number up.
    number: int
    path: Path
    current: bool = False
    #: When this version was replaced, or, for the current one, last written.
    written_at: datetime


def versions_dir(plan_path: Path) -> Path:
    return plan_path.with_suffix(".versions")


def store_plan(plan: Plan, path: Path) -> Path:
    """Write `plan` to `path`, keeping what was there as the previous version.

    Bytes that would not change are not a new version: an unlock that released nothing, or a
    refresh that found nothing different, leaves the history as it was.
    """
    text = plan.model_dump_json(indent=2)
    if path.exists():
        previous = path.read_bytes()
        if previous == text.encode("utf-8"):
            return path
        directory = versions_dir(path)
        directory.mkdir(parents=True, exist_ok=True)
        numbers = _numbers(directory)
        number = (numbers[-1] if numbers else 0) + 1
        (directory / f"{number:04d}.json").write_bytes(previous)
        for old in numbers[: max(0, len(numbers) + 1 - KEEP)]:
            (directory / f"{old:04d}.json").unlink(missing_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    _write_beside(plan, path)
    return path


def _write_beside(plan: Plan, path: Path) -> None:
    """Write the sheet and the course that are beside a plan again, from the plan it now is.

    `longrun plan` and `longrun repair` leave a folder with all three in it, and a runner opens
    the sheet. An edit wrote the plan alone, so the sheet went on naming a closure on a street
    the line no longer took and the course went on taking it. Only what is there already, and
    only in such a folder: beside a plan under a name of its own they may be another plan's.
    """
    if path.name != "plan.json":
        return
    sheet, course = path.with_name("sheet.md"), path.with_name("course.gpx")
    if sheet.exists():
        from longrun.core.export.sheet_md import render_markdown

        sheet.write_text(render_markdown(plan), encoding="utf-8")
    if course.exists():
        from longrun.core.export.formats import export_plan

        course.write_bytes(export_plan(plan, "gpx").body)


def store_rescored(refreshed: Refreshed, path: Path, *, replace: bool = False) -> Path:
    """Write a re-scored plan over the stored one, unless it knows less than what is there.

    A scorer the clock stopped flags nothing, so written over the plan it reads as ground with
    nothing wrong - and the start-time sweep, which runs last, goes first, which leaves the
    slider nothing to move the start back with. The stored plan is still true at its own hour.
    A plan that was itself cut short may be replaced by one that got as far. `replace` is the
    runner saying to write it anyway.
    """
    if refreshed.cut_short and path.exists() and not replace:
        raise OutOfTime(
            f"ran out of time before {', '.join(refreshed.cut_short)}, so the stored plan was "
            "left as it was. Trying again is quicker: what was fetched is kept"
        )
    return store_plan(refreshed.plan, path)


def list_versions(path: Path) -> list[PlanVersion]:
    """Every version of the plan at `path`, oldest first; the last one is the current plan."""
    directory = versions_dir(path)
    out = [
        PlanVersion(
            number=number,
            path=directory / f"{number:04d}.json",
            written_at=_written_at(directory / f"{number:04d}.json"),
        )
        for number in _numbers(directory)
    ]
    if path.exists():
        latest = out[-1].number if out else 0
        out.append(
            PlanVersion(number=latest + 1, path=path, current=True, written_at=_written_at(path))
        )
    return out


def find_version(path: Path, number: int) -> PlanVersion | None:
    return next((v for v in list_versions(path) if v.number == number), None)


def _numbers(directory: Path) -> list[int]:
    if not directory.is_dir():
        return []
    return sorted(int(p.stem) for p in directory.glob("*.json") if p.stem.isdigit())


def _written_at(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).replace(microsecond=0)


__all__ = [
    "KEEP",
    "OutOfTime",
    "PlanVersion",
    "find_version",
    "list_versions",
    "store_plan",
    "store_rescored",
    "versions_dir",
]
