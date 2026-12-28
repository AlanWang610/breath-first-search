"""A plan or a job read while it is being written is never half there."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest

from longrun.core.plan import whole
from longrun.core.plan.whole import read_whole, write_whole


def test_a_file_read_while_it_is_written_is_one_of_the_two(tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    texts = {json.dumps({"n": n, "pad": str(n) * 400_000}) for n in (1, 2)}
    write_whole(path, min(texts))
    done = threading.Event()
    seen: list[bool] = []

    def reading() -> None:
        while not done.is_set():
            seen.append(read_whole(path) in texts)

    reader = threading.Thread(target=reading)
    reader.start()
    try:
        for _ in range(60):
            for text in sorted(texts):
                write_whole(path, text)
    finally:
        done.set()
        reader.join()
    assert len(seen) > 5 and all(seen)
    assert [p.name for p in tmp_path.iterdir()] == ["plan.json"], "nothing is left beside it"


def test_a_file_somebody_has_open_is_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows refuses to put a file in the place of one that is being read."""
    path = tmp_path / "plan.json"
    path.write_text("old", encoding="utf-8")
    real, refusals = Path.replace, [PermissionError("in use")] * 2
    monkeypatch.setattr(whole, "WAIT_S", 0.0)

    def replace(self: Path, target: Path) -> Path:
        if refusals:
            raise refusals.pop()
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    write_whole(path, "new")
    assert path.read_text(encoding="utf-8") == "new"

    refusals[:] = [PermissionError("in use")] * whole.TRIES
    with pytest.raises(PermissionError):
        write_whole(path, "newer")
    assert path.read_text(encoding="utf-8") == "new"
    assert [p.name for p in tmp_path.iterdir()] == ["plan.json"]


def test_a_job_and_a_plan_are_both_written_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two files the page reads while something else is writing them."""
    from longrun.core.plan import scratchpad, versions

    assert scratchpad.write_whole is write_whole
    assert versions.write_whole is write_whole


def test_a_file_that_is_being_put_in_place_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows opens nothing at a name another file is being given."""
    path = tmp_path / "plan.json"
    path.write_text("new", encoding="utf-8")
    real, refusals = Path.read_text, [PermissionError("denied")] * 2

    def read_text(self: Path, *args: Any, **given: Any) -> str:
        if refusals:
            raise refusals.pop()
        return real(self, *args, **given)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(whole, "WAIT_S", 0.0)
    monkeypatch.setattr(whole, "READ_TRIES", 3)
    assert read_whole(path) == "new"

    refusals[:] = [PermissionError("denied")] * 3
    with pytest.raises(PermissionError):
        read_whole(path)
