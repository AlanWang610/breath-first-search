"""One writer at a time in the folder a runner's profile, notes and remarks are kept in."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from typing import IO

#: The file two processes agree on. Empty, and left where it is.
LOCK_FILE = ".lock"

_THREADS = Lock()


@contextmanager
def alone_in(directory: Path) -> Iterator[None]:
    """Alone with the files of `directory` for a read, a change and a write.

    Against the API's threads and against another process: the system drops the lock when its
    holder ends, however it ends. Not to be taken twice by one caller.
    """
    directory.mkdir(parents=True, exist_ok=True)
    with _THREADS, (directory / LOCK_FILE).open("a+b") as handle:
        _hold(handle)
        try:
            yield
        finally:
            _let_go(handle)


if sys.platform == "win32":  # pragma: no cover
    import msvcrt

    def _hold(handle: IO[bytes]) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)

    def _let_go(handle: IO[bytes]) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _hold(handle: IO[bytes]) -> None:
        fcntl.flock(handle, fcntl.LOCK_EX)

    def _let_go(handle: IO[bytes]) -> None:
        fcntl.flock(handle, fcntl.LOCK_UN)


__all__ = ["LOCK_FILE", "alone_in"]
