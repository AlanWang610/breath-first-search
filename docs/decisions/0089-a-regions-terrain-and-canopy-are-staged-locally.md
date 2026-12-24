# 0089 — A region's terrain and canopy are staged on the machine that plans

Status: accepted, 2026-12-24. Amends 0007, which read both from S3 at plan time.

## Context

ADR 0007 made `/vsicurl/` reads a named exception and staged nothing. By scope 13 step 3, what
that left undone was:

* **Canopy was never read.** Meta and WRI publish it in strips 65,536 pixels wide with no
  overviews, so the smallest window costs whole rows of a tile. `--remote-rasters` never offered
  it, and every live plan's shade was measured with no trees.
* **One-metre lidar had no reader**, though scope 5 wants it "where available" and scope 7.4 rests
  on it.
* **A route over a degree line lost half its elevation.** The remote map named the one 3DEP tile
  under the route's centroid. San Francisco to San Jose crosses 122 W.
* **The build's terrain step checked nothing.** It printed the names of tiles.

## Decision

**The region build fetches the region's own piece**, once, into `data/terrain/<region>/`:

| File | Source | Cell |
|---|---|---|
| `dem.tif` | 3DEP 1/3 arc-second, however many tiles | 10 m |
| `lidar-<epsg>.tif` | 3DEP one-metre, listed by The National Map, one file per UTM zone | 2 m |
| `canopy.tif` | Meta/WRI canopy height v1 | 2.4 m, the tallest of each four pixels |
| `index.json` | the box, and each file's tiles, resolution and vintage | |

Two metres is scope 5's own figure for the surface model.

**A context reads the fixture directory, then the staged region, then the network if asked.** A
region is used only when its box holds the whole route: past the edge of a staged file there is
no ground and no trees, and both read as open sky. A staged read is not charged to the raster
budget, which meters what leaves the machine.

**Never offline.** Goldens are offline, and what one answers may not depend on which regions a
machine has built. The suite points `LONGRUN_TERRAIN_DIR` at an empty directory for the same
reason.

**Lidar is painted over the ten-metre ground, not added as a source.** Both are bare earth in
NAVD88 from one programme. The surface model reports the finer resolution where lidar is most of
a tile. Elevation along the route still comes from the ten-metre grid, so climb is comparable
between a place that was flown and one that was not.

What was read is pinned: `dem_resolution_m`, `canopy_version` and a vintage for each layer.

## Consequences

* Remote reads keep ADR 0007's rules, and now name every tile the route has a point in.
* A staged region is refreshed yearly (ADR 0088). 3DEP is rewritten in place, so its vintage is
  the newest `Last-Modified` among its tiles.
* Sizes and times are in `deploy/README.md`.

## What would make us revisit

A first-return lidar surface. 3DEP publishes bare earth, so trees still come from a satellite
estimate; a point cloud would give both, at a hundred times the bytes.
