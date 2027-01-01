# bay-urban

A real corridor, scored against real data: the Embarcadero north to Fort Mason, 2.0 km,
over **USGS 3DEP terrain** and **7,038 Overture building footprints**. This is the route
that answers M2's exit criterion — *"a plan sheet reports shaded fraction and WBGT per
segment from real DSM geometry"*.

It is the counterpart to `synthetic-hazards`, and the division of labour matters. The
synthetic route proves the numbers are **arithmetically right**: a wall of height H at
distance D subtends `arctan(H/D)`, and every figure in its expectation was hand-checked.
This one proves the pipeline **survives contact with real data** — 7,038 footprints of
wildly varying quality, real terrain that goes below sea level at the waterfront and climbs
115 m two blocks inland, and a real forecast. Nobody hand-verifies these numbers; the
worst-N lists and the summaries are reviewed and the rest is a change detector.

## Why late afternoon

`request.yaml` pins **17:30**. At 07:00 — `synthetic-hazards`' hour — the sun is barely up
and almost due east, and a street canyon running east–west is lit straight down its axis:
buildings are present and cast almost nothing onto the route. At 17:30 in September the sun
is low in the west and downtown blocks put real shadows across real streets, so the shade
figure has something to measure. Peak irradiance is 279 W/m² against the synthetic route's
45, which is the difference between "just after sunrise" and "an hour before it".

## What is real, and what is missing

| Layer | Source | State |
|---|---|---|
| DEM | USGS 3DEP 1/3 arc-second, tile `n38w123`, clipped | real, −1.1 to 5.7 m along the route |
| Buildings | Overture `2026-08-19.0`, via duckdb over S3 | real, 6,470 of 7,038 with a height |
| Canopy | Meta/WRI | **not fetched** — the tile index is 15 MB and this corridor is downtown |
| Ways, nodes, amenities | OSM, Geofabrik NorCal clipped to the Bay Area, `2026-09-04` | real, via `longrun load-osm` → PostGIS → `freeze-fixture` |
| Parks | PAD-US | **absent** — that loader is still M3 |
| Railways, flowlines | OSM, USGS NHD HUC4 1805 | real — 162 railway ways, and **zero** flowlines, which is the right answer downtown |
| Transit stops | BART GTFS, summarised per stop | real — 6 stops in the corridor, service spans per day type |
| Transit timetable | BART GTFS v72, sliced for those stops (M26.8) | real — 5,466 departures, 5 services, 20 calendar exceptions, 357 KB; committed on the grant ADR 0066 records |

All fifteen implemented scorers now measure. `transit` flags the finish: Fort Mason is
1.9 km from Embarcadero station, past the 1 km an endpoint counts as served within, so
the sheet says so before anyone plans to take BART home. Only BART is loaded — Muni
serves Fort Mason and is not in the region build yet, which is why the number is a
statement about the loaded feeds and not about San Francisco. The five that report `unavailable` are the
ones whose milestone has not arrived: `closures`, `trail_status` and `access_hours` need
the M4 adapter registry, `hazards` needs NHD, `bailouts` needs GTFS.

## What the OSM layers changed, and what to read in them

Segments went from 9 to 51 (46 since the change below). That is scope's segment rule working rather than a tuning
change: with no way ids a route is cut into uniform ~250 m pieces, and with them it is cut
at way-change boundaries.

**Four HARD legality flags on a waterfront route is not a bug, and it took checking.**
One is a pier gangway tagged `foot=private, bridge=yes, layer=1`, up to 24 m from the line. Two
are at 1655-1708 m, where the route leaves the promenade and runs onto The Embarcadero itself
(`highway=primary, foot=no, lanes=4`) and its Muni busway (`access=no`). The last is a private
service way at 1850 m, up to 16 m off. The route really does go there. This is `repair` mode doing
its job on a route with problems in it.

There were seven until December 2026, when a point began to be read as on the way its stretch
*follows* and not on whichever is nearest the point. The Bay Street ramp (`primary_link, foot=no`)
was one of the three that went: the line comes within 0.1 m of it and leaves it at once, 13 m away
by the next point.

**Three crossings, all in the seventy metres where the route goes over The Embarcadero.** Eighteen
ways meet the route line; twelve are `service` driveways and parking aisles, below
`crossings.MIN_REPORTED_RANK`. Four count: The Embarcadero as `primary` and again as `secondary`,
and the two Bay Street `primary_link` ramps, which are one divided road and one crossing. The route goes over them aslant, from
30 m on one side of each to 30 m on the other.

This said one until 2026-12-25, and explained the others as ways the route *runs along*. It
does not: a point or two is nearest to each on the way over, and `crossings` left out any way a
point was matched to. It asks which side of a road the route is on now (ADR 0002, addendum).

None is flagged. The scorer finds `traffic_signals` nodes within 30 m of each, which is
correct: Bay Street at The Embarcadero is a signalized intersection. Hence `unsignalized: 0`.

**62% of route points snap to a way within 25 m**, so 38% of the route carries no tags at
all: `legality` reports 776 m of 2027 m as unknown and `surface_profile` reports 70%
unknown, which are the same fact seen twice. That figure now reaches the coverage manifest
on every run. Until this fixture existed it was recorded only below 50%, so a route like
this one said nothing at all — a cliff no reader could see.

**It is in the bay for 697 m.** The line is straight between six points, and from km 0.1 to 1.2 it goes
from pier to pier over the water. The first person to rate the route saw that on a photograph. The
sheet says so since ADR 0157, from `water_areas.geojson`, cut from the extract of 2026-12-24.

## Fixture extent

The rasters and the buildings cover the route bounding box plus **990 m** on every side —
the corridor half-width (400 m) plus the ray-cast search radius (500 m), plus 10%. Not a
round number and not a guess: a DSM tile pads by exactly that, and a fixture that stopped
at the route would leave the margins as nodata and drag the shade confidence down for a
reason that has nothing to do with the route.

`dem.tif` is clipped on a **whole-pixel window** of the source. An unsnapped float window
rounds on read, so re-clipping with slightly different padding lands on a different pixel
grid, and the same route then samples different cells: trimming this fixture moved the
elevation gain from 32.6 m to 38.9 m for no reason but the window. Snapped, two clips at
different paddings agree exactly.

## Regenerating

`route.gpx` is interpolated between six real waypoints. The fixtures were built by the
script recorded in the M2.6 commit; `cache.sqlite` was recorded with
`longrun freeze-cassette` before 2026-09-12. Its evening, which is the next UTC day, was added
on 2026-12-24 from Open-Meteo's archives (ADR 0075); what was there was not touched. Do not
regenerate the cassette: an archive's hours are not the forecast that was recorded.
