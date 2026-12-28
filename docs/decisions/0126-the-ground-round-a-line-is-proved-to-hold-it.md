# 0126 — The ground round a line is proved to hold all of it

Status: **accepted**, 2026-12-26. Amends
[ADR 0090](0090-a-long-plan-reads-the-map-it-is-on-and-stays-inside-its-clock.md).

## Context

Every scorer reads the map through one strip: 400 m to either side of the line (ADR 0090). It was the
buffer GEOS draws round the line, thinned to 5 m. GEOS thins a line again before it buffers it, by a
hundredth of the distance, and says so nowhere. From a line that comes back over itself that can take whole
stretches. Of an out-and-back on a highway in the Ozarks 21 of 199 points were outside their own strip, and
of one through Kansas City 95 of 745. No road, closure, crossing or hazard there was ever asked for, and the
plan did not say that it had not looked.

It was short on sound lines as well. The arcs of a buffer are drawn inside the circle, so with the thinning
"400 m" was as little as 392 at a bend.

## Decision

**What is drawn round a line is proved, each time** (`geo.around`). All ground within `r` of a line is in a
shape if the line is, and the shape's edge is nowhere nearer to the line than `r`: to leave the shape one
has to cross its edge. Both are one quick question to GEOS, and neither uses a buffer.

**A line is buffered in pieces of 30 steps**, each proved, and joined. A piece that falls short is drawn
1.1% wider, for the thinning; one that still does is buffered a step at a time, since a step between two
points has nothing to thin. The whole is proved again, for the strip against the line as it was given. If
nothing holds it, the answer is the box round it: slow, and with everything in it. There is no way to get
less than was asked and not be told, whatever GEOS does next.

**400 m is 400 m on the ground.** The strip allows for its arcs, for UTM's scale, and for a long step that
is straight in degrees and not in metres (25 m off, in the middle of 40 km). It reaches 405 to 410 m, as it did.

**Whatever buffers a line of the run asks `around`:** the strip, the ground a region store fetches and then
holds to have been read, the ground a detour stays off, what is beside a closure's own line, the band a line
is held against (ADR 0124), and the line on the picture.

What buffers one way of the map, or one record of a survey, does not. Of 230,000 ways in Kansas City and
Boston, buffered at four widths, no way had a point outside.

## What had been missed

Of 146 lines a router drew in six cities, taken there and back, 13 had points outside their own 400 m strip,
up to a quarter of the line. At 1,200 m, which is where a crew is looked for, it was 45, with up to 98% of
the line outside. One way none had. Now none has.

Six plans there and back, and the 22 lines of `tests/bench/lines`, scored before and after:

| line | flags | what changed |
|---|---|---|
| Kansas City, 13 km | 127 to 152 | `stop_density` 121 to 150, `segment_hostility` 4 to 0; checks 2 and 3 had failed on mapped streets |
| Bay Area, 16 km | 217 to 223 | two tunnels, a level 3 road and three stretches of stops; checks 2 and 3 as above |
| Boston, 16 km; Phoenix, 24 km | 306 to 304; 280 to 278 | "no transit at the start" and "at the finish", where there is some |
| Portland, 21 km; Ozarks, 24 km | none | |
| bench, `ozarks-highway-out-back` | 36 to 38 | `segment_hostility` 4 to 6; checks 2 and 3 as above |
| bench, the other 21 | none | |

None of these had a closure or an illegal road on the ground that was missed. Nothing kept that from
happening. No golden changed.

## Cost

| line | before | now |
|---|---|---|
| 20 km one way | 4 ms | 10 ms |
| 100 km one way | 11 ms | 36 ms |
| 100 km there and back | 128 ms | 49 ms |
| 100 km of laps | 532 ms | 87 ms |

Once for each width that is asked, and held. The strip is up to 2% larger.

## What would make us revisit it

A GEOS that buffers a line without thinning it. The proof stays then too.
