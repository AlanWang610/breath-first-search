"""Writing a file that is being read (scope 4.2).

The page asks for a job while it is planned and for a plan while it is edited, each from its own
file. Written in place, one asked for at the wrong moment was half there, and the answer was a
server error about a plan that was going well.
"""

from __future__ import annotations

import time
from pathlib import Path
from uuid import uuid4

#: Windows does not put a file in the place of one that is open, and a read is short.
TRIES = 40
WAIT_S = 0.05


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


__all__ = ["write_whole"]
