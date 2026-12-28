"""Skylines kept between plans (scope 5's "on first use per tile"; ADR 0005 as amended).

A skyline is what the sun has to clear at one place. It depends on the ground, the trees and
the buildings there, and not on the route, the date or the runner. Casting them for a long
run is among the slowest things a plan does, and a refresh, an edit, a repair and next week's
run from the same door ask for the same ones.

**Points, not tiles.** The scope says COG tiles of sky view factor. A two-kilometre tile at
2 m is a million cells, and casting each one costs what 1,000 km of route costs; and the view
factor is only the half of shade that does not know where the sun is. What is kept is the
horizon at each route point, which both halves come from.

**A stale skyline is a wrong shade figure that looks like a right one**, so an entry is filed
under everything it was cast from: the settings, the grid, each raster file with its size and
time, and the vintage of the buildings. Change any and the entry is not found. Where one of
them cannot be named - a raster read over the network, buildings with no vintage - nothing is
kept and nothing is read.

A cache and nothing more: a file that is locked, full or damaged costs a cast, never a plan.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from longrun.core.data.cache import make_private
from longrun.core.geo.dsm import (
    BUILDINGS_LAYER,
    LIDAR_LAYER,
    LayerContribution,
)

if TYPE_CHECKING:  # pragma: no cover
    from numpy.typing import NDArray

    from longrun.core.geo.raycast import RaycastSettings
    from longrun.core.models.context import ScorerContext

#: The file, beside the cache of external answers.
SKYLINES_FILE = "skylines.sqlite"

#: Decimal places a place is filed at: a centimetre, so a route read back from a plan or a
#: GPX finds what the first plan of it cast.
PLACE_PRECISION = 7

#: Raised when what is cast from the same inputs changes, which no file can show.
METHOD = 1

#: A source nobody has asked for in this long is a raster that was replaced.
KEEP_DAYS = 120

#: Places looked up in one statement.
_BATCH = 400


@dataclass(frozen=True)
class Skyline:
    """One point's horizon, and the tile it was cast in."""

    horizon: NDArray[np.float64]
    support: float
    contributions: tuple[LayerContribution, ...]


Place = tuple[float, float]


def source_key(
    ctx: ScorerContext, settings: RaycastSettings, cell_m: float, layers: Sequence[str]
) -> str | None:
    """What these skylines are cast from, as one string; None where it cannot be said."""
    fingerprint = getattr(ctx.rasters, "fingerprint", None)
    if fingerprint is None:
        return None
    parts: dict[str, Any] = {
        "method": METHOD,
        "settings": settings.model_dump(mode="json"),
        "cell_m": cell_m,
    }
    for layer in (*layers, LIDAR_LAYER):
        if layer == BUILDINGS_LAYER:
            if not ctx.layers.has_layer(layer):
                parts[layer] = None
                continue
            vintage = ctx.layers.vintage(layer)
            if vintage is None:
                return None
            parts[layer] = vintage
            # Kept skylines stand on the buildings, though nobody reads them again.
            if (loads := getattr(ctx.layers, "loads", None)) is not None:
                loads.reading(layer)
        elif ctx.rasters.has_layer(layer):
            named = fingerprint(layer)
            if named is None:
                return None
            parts[layer] = named
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:32]


class SkylineStore:
    """Skylines in one SQLite file. Every method survives a file it cannot use."""

    def __init__(self, path: Path, today: date) -> None:
        self.path = path
        #: The day it is opened, for dropping what nobody has read in months. Never a plan's
        #: own date, which may be next summer.
        self.today = today

    def read(self, source: str, places: Iterable[Place]) -> dict[Place, Skyline]:
        """Those of `places` that are held. A place is (longitude, latitude)."""
        wanted = {_filed(place): place for place in places}
        found: dict[Place, Skyline] = {}
        if not wanted or not self.path.exists():
            return found
        try:
            with self._open() as db:
                tiles = {
                    int(key): _contributions(text)
                    for key, text in db.execute(
                        "SELECT id, contributions FROM tile WHERE source = ?", (source,)
                    )
                }
                filed = list(wanted)
                for start in range(0, len(filed), _BATCH):
                    batch = filed[start : start + _BATCH]
                    marks = ",".join("?" * len(batch))
                    for place, tile, support, blob in db.execute(
                        "SELECT place, tile, support, horizon FROM skyline "
                        f"WHERE source = ? AND place IN ({marks})",
                        (source, *batch),
                    ):
                        if tile in tiles:
                            horizon = np.frombuffer(blob, dtype="<f4").astype(np.float64)
                            found[wanted[place]] = Skyline(horizon, support, tiles[tile])
                if found:
                    db.execute(
                        "UPDATE source SET used = ? WHERE source = ?",
                        (self.today.isoformat(), source),
                    )
        except (sqlite3.Error, OSError, ValueError):
            return {}
        return found

    def write(self, source: str, skylines: Mapping[Place, Skyline]) -> None:
        """Keep these, and drop what no plan has read for `KEEP_DAYS`."""
        if not skylines:
            return
        try:
            make_private(self.path)  # each skyline is filed under a place on a route
            with self._open() as db:
                old = (self.today - timedelta(days=KEEP_DAYS)).isoformat()
                for (gone,) in db.execute("SELECT source FROM source WHERE used < ?", (old,)):
                    for table in ("skyline", "tile", "source"):
                        db.execute(f"DELETE FROM {table} WHERE source = ?", (gone,))
                db.execute(
                    "INSERT INTO source VALUES (?, ?) "
                    "ON CONFLICT (source) DO UPDATE SET used = excluded.used",
                    (source, self.today.isoformat()),
                )
                tiles: dict[int, int] = {}
                rows = []
                for place, each in skylines.items():
                    tile = tiles.get(id(each.contributions))
                    if tile is None:
                        text = json.dumps([c.model_dump(mode="json") for c in each.contributions])
                        cursor = db.execute(
                            "INSERT INTO tile (source, contributions) VALUES (?, ?)", (source, text)
                        )
                        tile = tiles[id(each.contributions)] = int(cursor.lastrowid or 0)
                    blob = each.horizon.astype("<f4").tobytes()
                    rows.append((source, _filed(place), tile, each.support, blob))
                db.executemany("INSERT OR REPLACE INTO skyline VALUES (?, ?, ?, ?, ?)", rows)
        except (sqlite3.Error, OSError):
            return

    def _open(self) -> _Closing:
        return _Closing(self.path)


class _Closing:
    """A connection that commits and closes: Windows locks a file somebody left open."""

    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(path, timeout=2.0)

    def __enter__(self) -> sqlite3.Connection:
        try:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS source (source TEXT PRIMARY KEY, used TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS tile (
                    id INTEGER PRIMARY KEY, source TEXT NOT NULL, contributions TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS skyline (
                    source TEXT NOT NULL, place TEXT NOT NULL, tile INTEGER NOT NULL,
                    support REAL NOT NULL, horizon BLOB NOT NULL,
                    PRIMARY KEY (source, place)) WITHOUT ROWID;
                CREATE INDEX IF NOT EXISTS tile_source ON tile (source);
                """
            )
        except BaseException:
            self.db.close()
            raise
        return self.db

    def __exit__(self, kind: Any, *rest: object) -> None:
        try:
            if kind is None:
                self.db.commit()
        finally:
            self.db.close()


def _filed(place: Place) -> str:
    return f"{place[0]:.{PLACE_PRECISION}f},{place[1]:.{PLACE_PRECISION}f}"


def _contributions(text: str) -> tuple[LayerContribution, ...]:
    return tuple(LayerContribution.model_validate(each) for each in json.loads(text))


__all__ = ["SKYLINES_FILE", "Skyline", "SkylineStore", "source_key"]
