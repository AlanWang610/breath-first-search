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

### The routing graph reads the same ground

Scope 4.3 counts elevation as built into the router, and 7.1 wants hills set from the profile at
query time. No graph had either: `graph.elevation.provider` was commented out from the start, so
a runner's dislike of hills changed what a route scored and never where it went.

**Every graph is now built with heights, `average_slope` and `max_slope`, from the staged 3DEP.**
GraphHopper's own providers download a global model at 30 to 90 m in whole metres. Using one would
have the router avoid hills the sheet does not show. The wrapper of ADR 0001 is already the
importer, so it takes the region's `dem.tif`, written flat for the length of the import
(`GroundGrid.java`), and refuses to run without it. The stock jar still serves.

**Slopes are sampled along the street, not read at its mapped points.** GraphHopper's calculator
uses the points somebody drew, and a straight road over a hill has two of them. Ours samples every
10 m and takes the steepest 50 m, the window a plan's grades are smoothed over
(`GroundSlopeParser.java`). `max_slope` is of a whole street, as GraphHopper defines it, so one
hill marks a kilometre of highway that nothing crosses. A bridge or a tunnel is 0, because bare
earth has the river under one and the hill over the other.

**The ground reaches as far as the extract.** The Bay Area's extract is wider than its polygon, so
`dem-graph.tif` is staged beside `dem.tif` for the import alone. A degree of open ocean has no
3DEP tile, which is not an error.

**The graph directory is `<region>-lts3d-gh`.** GraphHopper refuses a flat graph under a config
that has elevation, and the reverse. With a new name, a region is rebuilt beside the graph it is
serving and swapped by restarting the server.

**The ground is part of a graph's identity**, in `longrun-graph.json` and in
`meta.layer_vintage`, and so part of what a recorded route is keyed on. A golden carries the
snapshot it was frozen with and replays as before.

## Consequences

* GraphHopper measures length along the slope once a graph has heights: about 0.1% longer, 0.4% on
  the worst Portland route. Where two streets were equal to a rounding, that can choose the other
  one. Measured against the flat graphs: 131 of 150 random Kansas City routes and 97 of 100 in
  Portland are the same line, and over 117 more in Kansas City a different line never cost more
  than 0.09% extra.
* `deploy/graphhopper/scripts/verify_slopes.py` reads the staged ground under both ends of every
  stretch of the verify pairs. 330 of 330 match in the Ozarks, Kansas City and Portland, 360 of 360 in
  the Bay Area and 82 of 82 in Phoenix, and a term that avoids 6% steers every city pair.
* Remote reads keep ADR 0007's rules, and now name every tile the route has a point in.
* A staged region is refreshed yearly (ADR 0088). 3DEP is rewritten in place, so its vintage is
  the newest `Last-Modified` among its tiles.
* Sizes and times are in `deploy/README.md`.

## What would make us revisit

A first-return lidar surface. 3DEP publishes bare earth, so trees still come from a satellite
estimate; a point cloud would give both, at a hundred times the bytes.

## Addendum, 2026-12-25: a route that leaves its region

A staged region answers for a route that is mostly in it, and what is past the edge is reported
missing. One stretch 700 m outside had cost 110 km of elevation and shade (ADR 0090). With
`--remote-rasters` the region must hold the whole route, since the rest can be read.
