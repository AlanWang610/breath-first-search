"""Horizons and sky view factor for a whole route corridor (scope 5, 7.4).

`raycast.py` answers for one grid; `dsm.py` produces grids a tile at a time. This is the
join: walk the tiles, cast from the route points each tile owns, and assemble one
`(n_points, n_azimuths)` horizon array for the route — which is what `sun_exposure` needs
for direct sun and, through `sky_view_factor`, for diffuse.

**Kept per point, not as COG tiles.** Scope 5 specifies sky view factor "cached as COG tiles
keyed by tile ID", computed on first use. ADR 0003 dropped the cache on a cost of 0.46 s for
100 km, which was the arithmetic alone; reading and warping the ground under it is most of a
minute on a busy machine. `core.geo.skylines` keeps the horizon at each route point, from
which both halves of shade come, and says why a tile of view factors is the wrong unit.

The corridor is walked once and the horizons are kept; the tiles are not. A horizon array
for a 100 km route at 72 azimuths is 1000 x 72 floats — half a megabyte — while the tiles
it came from are 22 MB each. Keeping the answer and discarding the evidence is the whole
reason the tile is the unit of work.
"""

from __future__ import annotations

import math
import warnings
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

import numpy as np

from longrun.core.geo.dsm import (
    BUILDINGS_LAYER,
    CANOPY_LAYER,
    DEM_LAYER,
    DsmCoverage,
    accumulate_coverage,
    build_tile,
    cell_for,
    hold_buildings,
    tile_rows_cols,
    tile_specs,
)
from longrun.core.geo.raycast import LADDER, horizon_profile, sky_view_factor
from longrun.core.geo.skylines import Skyline, source_key

if TYPE_CHECKING:  # pragma: no cover
    from numpy.typing import NDArray

    from longrun.core.geo.dsm import LayerContribution, TileSpec
    from longrun.core.geo.raycast import RaycastSettings
    from longrun.core.models.context import Budget, ScorerContext
    from longrun.core.models.geometry import Route


#: The share of a line's skylines that must be held at full resolution for the rest to be
#: cast at it too, however little time is left.
MOSTLY_CAST = 0.75

#: Tiles built at once.
TILE_THREADS = 6

#: The share of the plan's time that casting has to be done by, and the least it is given
#: however late it starts. Shade can fail no route, and what runs after it can (scope 8.3): an
#: 86 km route through San Francisco spent 499 s here and thirteen scorers never ran.
SHADE_DONE_BY = 0.6
SHADE_AT_LEAST = 0.1


@dataclass(frozen=True)
class CorridorHorizons:
    """The skyline around every route point, and what it was built from."""

    horizons: NDArray[np.float64]
    svf: NDArray[np.float64]
    support: NDArray[np.float64]
    coverage: DsmCoverage
    settings: RaycastSettings
    #: Points nobody cast for, because the plan's time was going. Their horizon reads as open
    #: sky, which is a guess and not a measurement: a caller must leave them out of any figure.
    uncast: NDArray[np.bool_]

    @property
    def azimuths(self) -> int:
        return int(self.horizons.shape[1])

    def shaded_by_skyline(self, threshold: float = 0.5) -> NDArray[np.bool_]:
        """Points whose sky is more than half obstructed, by view factor."""
        return self.svf < threshold


#: The share of the plan's time that must be left for each rung of `LADDER` but the last.
RUNG_NEEDS = (0.5, 0.3, 0.15)


def rung_for(ctx: ScorerContext) -> RaycastSettings:
    """How finely to cast, given the time this plan has left (scope 6.4, 7.4).

    "Ray-cast resolution degrades before the time budget is exceeded, not after". The rungs
    were built for that and nothing descended them. Full resolution is the answer whenever
    more than half the time remains, which is every first pass; a drop is named once in the
    budget's degradation, so the sheet says the shade was read coarser and why.
    """
    budget = ctx.budget
    left = budget.time_left_s / budget.latency_budget_s if budget.latency_budget_s else 1.0
    index = budget.decided("rung", sum(1 for need in RUNG_NEEDS if left <= need))
    config = LADDER[index]
    if index:
        budget.note(
            f"shade ray-cast at {config.rung} resolution ({config.azimuths} azimuths, "
            f"{config.max_radius_m:.0f} m): over half the plan's time was used"
        )
    return config


def corridor_horizons(
    route: Route,
    ctx: ScorerContext,
    *,
    settings: RaycastSettings | None = None,
    cell_m: float | None = None,
    layers: tuple[str, ...] = (DEM_LAYER, CANOPY_LAYER, BUILDINGS_LAYER),
) -> CorridorHorizons:
    """Cast a horizon profile at every route point, tile by tile.

    Points whose tile produced no valid surface keep a zero horizon — an open sky — and
    are marked in `support`. That is the conservative direction stated in `dsm.py`: claim
    less shade than there may be, and report having done so. A caller that treats
    `support` as decoration turns "we could not tell" back into "there is nothing there".
    """
    cell_m = cell_m if cell_m is not None else cell_for(ctx)
    keys = [(point.lon, point.lat) for point in route.points]
    skylines = _HELD.setdefault(ctx.rasters, {})
    # A line whose skylines are mostly cast already is cheapest at full resolution, and a
    # coarser rung would cast every one of them again.
    full = skylines.get((LADDER[0], cell_m, layers), {})
    known_already = sum(1 for key in keys if key in full) > MOSTLY_CAST * len(keys)
    config = settings or (LADDER[0] if known_already else rung_for(ctx))
    count = len(route.points)
    horizons = np.zeros((count, config.azimuths), dtype=np.float64)
    support = np.zeros(count, dtype=np.float64)
    uncast = np.zeros(count, dtype=np.bool_)

    held = skylines.setdefault((config, cell_m, layers), {})
    store = ctx.skylines
    source = None if store is None else source_key(ctx, config, cell_m, layers)
    if store is not None and source is not None:
        held.update(store.read(source, [key for key in keys if key not in held]))
    fresh = [index for index, key in enumerate(keys) if key not in held]
    tape = ctx.budget.tape
    if tape is not None and tape.following:
        # What there was no time for then is left now, whatever this machine has worked out since.
        uncast_then: list[int] = tape.decided("uncast", [])
        for left in uncast_then:
            held[keys[left]] = None
        fresh = [index for index in fresh if keys[index] not in held]
    if fresh:
        began, held_s = ctx.budget.elapsed_s, ctx.budget.held_s
        wanted = route.model_copy(update={"points": [route.points[index] for index in fresh]})
        # No corridor either side: rays start from the route's own points, so the search
        # radius is all the ground a tile needs, and the 400 m the tiler adds by default is
        # more than half of what was being warped.
        specs = tile_specs(wanted, cell_m=cell_m, settings=config, corridor_m=0.0)

        stop_at = math.inf if tape is not None and tape.following else _cast_until(ctx.budget)
        # Under way before the clock is looked at, so there is always a part that was measured.
        first = {spec.index for spec in specs[:TILE_THREADS]}

        def cast(spec: TileSpec) -> list[Skyline] | None:
            if spec.index not in first and ctx.budget.elapsed_s > stop_at:
                return None
            tile = build_tile(spec, wanted, ctx, layers=layers)
            rows, cols = tile_rows_cols(spec, wanted)
            skyline = horizon_profile(tile.surface, tile.cell_m, rows, cols, config)
            # How much of each sample's surroundings the tile actually knew. A point whose
            # neighbourhood is half nodata has a horizon built partly from ground never seen.
            known = float(tile.valid.mean())
            if source is not None:
                # As the store will hand it back, so a plan and its refresh read one shade.
                skyline = skyline.astype(np.float32).astype(np.float64)
            return [Skyline(horizon, known, tile.contributions) for horizon in skyline]

        # Reading and warping rasters is nine tenths of this and GDAL does it outside the
        # interpreter lock. A tile lives only as long as its own cast, so what is resident is
        # one tile per thread whatever the route's length (ADR 0003).
        with _quiet_threads(), ThreadPoolExecutor(max_workers=TILE_THREADS) as pool:
            if BUILDINGS_LAYER in layers:
                # While the others warp the first tiles' ground. What it cannot read, they will
                # not be able to either, and they are asked to say so.
                pool.submit(hold_buildings, ctx, specs)
            for spec, cast_here in zip(specs, pool.map(cast, specs), strict=True):
                for position, index in enumerate(spec.point_indices):
                    # None is remembered too: what this plan had no time for it does not
                    # start on again for the next scorer that asks.
                    held[keys[fresh[index]]] = None if cast_here is None else cast_here[position]
        if store is not None and source is not None:
            cast_now = {keys[index]: held[keys[index]] for index in fresh}
            store.write(source, {key: each for key, each in cast_now.items() if each is not None})
        # Not added to what the tiles' own reads of the map counted, which is in this time.
        ctx.budget.held_s = held_s + ctx.budget.elapsed_s - began
    if tape is not None and not tape.following:
        tape.decided("uncast", [index for index in fresh if held[keys[index]] is None])

    contributions: list[LayerContribution] = []
    tiles: set[int] = set()
    for index, key in enumerate(keys):
        found = held[key]
        if found is None:
            uncast[index] = True
            continue
        horizons[index], support[index] = found.horizon, found.support
        if id(found.contributions) not in tiles:
            tiles.add(id(found.contributions))
            contributions.extend(found.contributions)

    if uncast.any():
        done = float(1.0 - uncast.mean())
        ctx.budget.note(
            f"shade worked out for {done:.0%} of the route: the rest was left so that what can "
            "fail a route still ran"
        )

    coverage = accumulate_coverage(len(tiles), contributions, cell_m)
    if tape is not None:
        # Counted by tile, and which tiles there are goes by which skylines were kept already.
        surface = tape.decided("surface", coverage.model_dump(mode="json"))
        coverage = DsmCoverage.model_validate(surface)
    return CorridorHorizons(
        horizons=horizons,
        svf=sky_view_factor(horizons),
        support=support,
        coverage=coverage,
        settings=config,
        uncast=uncast,
    )


@contextmanager
def _quiet_threads() -> Iterator[None]:
    """rasterio hushes its own scratch rasters one call at a time, and filters are shared: two
    threads that do it at once let "Dataset has no geotransform" through to the runner. Hushed
    here before they start, there is nothing for either to put back."""
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Dataset has no geotransform")
        yield


def _cast_until(budget: Budget) -> float:
    """The plan's elapsed second after which no further tile is begun."""
    if budget.latency_budget_s is None:
        return math.inf
    if budget.reserve_s:
        # A detour. Few of its tiles are new, and it is dropped whole if time runs out.
        return budget.latency_budget_s - budget.reserve_s
    share = max(
        SHADE_DONE_BY * budget.latency_budget_s,
        budget.elapsed_s + SHADE_AT_LEAST * budget.latency_budget_s,
    )
    return min(share, budget.latency_budget_s)


#: Skylines already cast, per raster store - so per plan - and settings. A skyline belongs to
#: a place and not to a route: `sun` and the start-time sweep ask for the same ones, and a
#: candidate in the loop differs from the route it would replace by a few hundred points out
#: of thousands (ADR 0090). A hundred kilometres is three thousand points of 72 numbers.
_HELD: WeakKeyDictionary[
    Any,
    dict[tuple[RaycastSettings, float, tuple[str, ...]], dict[tuple[float, float], Skyline | None]],
] = WeakKeyDictionary()


__all__ = ["CorridorHorizons", "corridor_horizons", "rung_for"]
