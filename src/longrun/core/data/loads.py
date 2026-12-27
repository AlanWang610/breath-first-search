"""Which load of each map layer a plan read, so that a replay can tell another one (ADR 0116).

A plan's record holds the answers of the services it asked. The map is on this machine, and a
layer loaded again between a plan and its replay gave another plan with nothing to say so: fewer
water stops, another park beside the line, and exit 0.

**The load, and not a vintage or a hash of the rows.** A second load of PAD-US is still
`padus-4.1`. A hash of what each query returned took 1.6 s of a 48 km plan, and would not be the
same in an honest replay: skylines kept from the first plan answer what was a query then.

A layer is marked before it is first read. One loaded while a plan was reading it is then of
another load than the plan's record says, and not the other way about.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterable, Mapping
from typing import Any

#: What a layer was read from, by the name of each source or file: a short hash of which load of
#: it that was. Empty where the layer was asked for and is not here.
Load = dict[str, str]


class Loads:
    """The layers a store was asked for, each with the load that answered first."""

    def __init__(self, load_of: Callable[[str], Load]) -> None:
        #: Which load of a layer is here now.
        self.now = load_of
        self.read: dict[str, Load] = {}

    def reading(self, layer: str) -> None:
        if layer not in self.read:
            self.read.setdefault(layer, self.now(layer))


def stamp(*parts: Any) -> str:
    """Enough of a hash to tell two loads of one source apart."""
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:12]


def of_files(paths: Iterable[Any]) -> Load:
    """Files by their size and the time they were written: terrain runs to gigabytes, and is too
    much to read. One that was written again counts as another, whatever is in it."""
    out: Load = {}
    for path in paths:
        try:
            held = os.stat(path)
        except OSError:
            continue
        out[_file(os.path.abspath(path))] = stamp(held.st_size, held.st_mtime_ns)
    return out


def _file(name: str) -> str:
    """A file by its folder and its own name, `boston/dem.tif`. The whole path is `data/...` for
    somebody in the checkout and `/home/...` for a chat client, and it is the same file."""
    return "/".join(name.replace(os.sep, "/").split("/")[-2:])


#: The stores of a context that a plan reads its map through.
_STORES = ("layers", "rasters", "timetable")


def stands_on(ctx: Any) -> dict[str, Any]:
    """Every layer this plan read and which load of it, as JSON for its record."""
    out: dict[str, Any] = {
        name: dict(loads.read)
        for name in _STORES
        if (loads := getattr(getattr(ctx, name), "loads", None)) is not None
    }
    # What a database that went away did not give is not said by the layers it gave first.
    return out | {"lost": _lost(ctx)}


def not_the_same(then: Mapping[str, Any], ctx: Any) -> list[str]:
    """Each layer the plan of `then` read that is not the one here now, or that this one read and
    that plan did not, in words. A layer neither read is no concern of theirs."""
    said: list[str] = []
    for name in _STORES:
        loads: Loads | None = getattr(getattr(ctx, name), "loads", None)
        if loads is None:
            continue
        before: Mapping[str, Load] = then.get(name) or {}
        for layer in sorted(before):
            if (other := _differs(layer, before[layer], loads.now(layer))) is not None:
                said.append(other)
        said += [
            f"{layer} was not read then"
            for layer, load in sorted(loads.read.items())
            if load and layer not in before
        ]
    # Asked last, because the questions above may be what finds it gone.
    lost, now = then.get("lost"), _lost(ctx)
    if (lost is None) == (now is None):
        return said
    return [f"{now} now"] if lost is None else [f"{lost} then"]


def _differs(layer: str, then: Load, now: Load) -> str | None:
    then = {_file(name): load for name, load in then.items()}  # A path, in older records.
    if then == now:
        return None
    if not then:
        return f"{layer} was not here then"
    if not now:
        return f"{layer} is not here now"
    names = sorted({*then, *now})
    moved = [name for name in names if then.get(name) != now.get(name)]
    # Files are named by where they are, which is no news to whoever put them there.
    several = len(names) > 1 and not any("/" in name for name in names)
    return f"{layer}{f' ({", ".join(moved)})' if several else ''} was loaded again since"


def _lost(ctx: Any) -> str | None:
    said: str | None = getattr(getattr(ctx.layers, "source", None), "lost", None)
    return said


__all__ = ["Load", "Loads", "not_the_same", "of_files", "stamp", "stands_on"]
