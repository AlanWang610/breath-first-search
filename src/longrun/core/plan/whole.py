"""Writing a file that is being read (scope 4.2), and asking first whether it can be.

The page asks for a job while it is planned and for a plan while it is edited, each from its own
file. Written in place, one asked for at the wrong moment was half there, and the answer was a
server error about a plan that was going well.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from uuid import uuid4

#: Windows does not put a file in the place of one that is open, and a read is short.
TRIES = 40
WAIT_S = 0.05
#: Nor does it open one that is being put in place. Elsewhere no permission means no permission.
READ_TRIES = TRIES if os.name == "nt" else 1


def write_whole(path: Path, text: str) -> None:
    """`text` at `path`, which holds what it held until all of it is there."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # A name of its own, or two writers at once would share one.
    staging = path.with_name(f"{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        staging.write_text(text, encoding="utf-8", newline="")
        for left in reversed(range(TRIES)):
            try:
                staging.replace(path)
                return
            except PermissionError:
                if not left:
                    raise
                time.sleep(WAIT_S)
    finally:
        staging.unlink(missing_ok=True)


def read_whole(path: Path) -> str:
    """The text at `path`, which `write_whole` may be putting another in the place of."""
    for _ in range(READ_TRIES - 1):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            time.sleep(WAIT_S)
    return path.read_text(encoding="utf-8")


def unwritable(path: Path, *, folder: bool = False) -> str | None:
    """Why no file can be written at `path`, or with `folder` none in it, or `None`.

    Asked before the work and not found out after it: a re-score took its half minute and then
    ended in a traceback, because `--out` was a folder.
    """
    if not folder:
        if path.is_dir():
            return f"{path} is a folder, and this writes one file: name a file in it"
        path = path.parent
    there = next((each for each in (path, *path.parents) if each.exists()), None)
    if there is not None and not there.is_dir():
        return f"{there} is a file, and this writes in a folder"
    return None


__all__ = ["read_whole", "unwritable", "write_whole"]
