"""Where the files a plan reads are, whatever folder it was started in (ADR 0148).

Every one of them was a path relative to the folder a command was started in, which is the top of
the repository for somebody at a shell and any folder at all for a chat client that starts
`longrun serve`. Three kinds are looked for here, and nowhere else:

* the region files: `routers.yaml` and a spec for each region, in `deploy/regions`;
* the data folder: `data`, or one of frozen layers;
* the staged terrain: `terrain` in the data folder.

For each the first of these that is so decides: a folder given by option; the one its variable
names; the one in the folder this was started in, if it holds any; the one in the checkout this
package is installed from, if that does. A variable is taken at its word, so a folder it names
and that holds nothing is not made up for from another.

**This is for reading.** A plan is stored where the caller says, and a region is built in the
folder `build-region` is started in: neither goes looking for another place to write to.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path

REGIONS_ENV_VAR = "LONGRUN_REGIONS_DIR"
DATA_ENV_VAR = "LONGRUN_DATA_DIR"
#: A folder of frozen layers, before the data folder. It moves the layers and not the terrain.
FIXTURES_ENV_VAR = "LONGRUN_FIXTURES"
TERRAIN_ENV_VAR = "LONGRUN_TERRAIN_DIR"

REGIONS = Path("deploy/regions")
DATA = Path("data")
TERRAIN = DATA / "terrain"

#: What a region build makes in the data folder. A folder that is only called `data` has none:
#: `/data` is one on many servers, and a chat client starts its servers in `/`.
_BUILT = ("graphhopper", "gtfs", "national", "osm", "terrain")


def checkout() -> Path | None:
    """The repository this package runs from, or None where it was installed as a wheel."""
    root = Path(__file__).resolve().parents[4]
    return root if (root / "pyproject.toml").is_file() and (root / REGIONS).is_dir() else None


def regions_dir(given: Path | None = None) -> Path:
    """Where `routers.yaml` and the regions' specs are."""
    return given or _named(REGIONS_ENV_VAR) or _here_or_checkout(REGIONS, _holds_regions)


def data_dir(given: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Where frozen layers and rasters are read from: what `--fixtures` names."""
    named = _named(FIXTURES_ENV_VAR, env) or _named(DATA_ENV_VAR, env)
    return given or named or _here_or_checkout(DATA, _holds_data)


def terrain_dir() -> Path:
    """Where staged terrain is, a folder for each region."""
    if named := _named(TERRAIN_ENV_VAR):
        return named
    if data := _named(DATA_ENV_VAR):
        return data / TERRAIN.name
    return _here_or_checkout(TERRAIN, holds_terrain)


def no_regions(folder: Path | None = None) -> str:
    """Where region files were looked for when none could be used, and what to do about it."""
    looked = regions_dir(folder)
    lacking = (
        "none there can be used: each is a spec with an entry in the routers.yaml beside it"
        if _holds_regions(looked)
        else "there are none there"
    )
    return (
        f"regions are read from {looked.absolute()}, and {lacking}; set {REGIONS_ENV_VAR} to the "
        "deploy/regions folder of the longrun repository"
    )


def no_terrain() -> str | None:
    """The same of the terrain, or None where some region's is staged."""
    looked = terrain_dir()
    if holds_terrain(looked):
        return None
    return (
        f"no region's terrain is in {looked.absolute()}; {TERRAIN_ENV_VAR} names another folder, "
        f"or {DATA_ENV_VAR} the one it is in"
    )


def holds_terrain(folder: Path) -> bool:
    return any(folder.glob("*/index.json"))


def _holds_regions(folder: Path) -> bool:
    return any(folder.glob("*.yaml"))


def _holds_data(folder: Path) -> bool:
    from longrun.core.data.file_store import LAYER_SUFFIXES

    if any((folder / name).is_dir() for name in _BUILT):
        return True
    return folder.is_dir() and any(
        each.name.endswith((".tif", *LAYER_SUFFIXES)) for each in folder.iterdir()
    )


def _named(variable: str, env: Mapping[str, str] | None = None) -> Path | None:
    """A chat client's `env` block goes through no shell, so `~` is read here."""
    value = (os.environ if env is None else env).get(variable, "").strip()
    return Path(value).expanduser() if value else None


def _here_or_checkout(relative: Path, holds: Callable[[Path], bool]) -> Path:
    root = checkout()
    if not holds(relative) and root is not None and holds(root / relative):
        return root / relative
    return relative


__all__ = [
    "DATA_ENV_VAR",
    "FIXTURES_ENV_VAR",
    "REGIONS_ENV_VAR",
    "TERRAIN_ENV_VAR",
    "checkout",
    "data_dir",
    "holds_terrain",
    "no_regions",
    "no_terrain",
    "regions_dir",
    "terrain_dir",
]
