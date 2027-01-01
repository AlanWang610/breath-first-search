# 0157 — What the first ratings found: a line in the water, a sidewalk said to be missing, and no number for no signal

Status: **accepted**, 2027-01-01. Adds to [ADR 0124](0124-a-line-follows-a-road-or-it-is-a-gap.md),
[ADR 0022](0022-an-eval-label-carries-its-author.md) and
[ADR 0025](0025-lts-is-computed-once.md), whose levels it does not change. The water's table is kept as
[ADR 0156](0156-the-tide-is-asked-of-the-ground-the-line-is-on.md) keeps the beaches. Scope 7.1, 7.7, 7.9, 11.

## Context

A person rated the eight recorded routes on 1 January 2027. Three of the reasons were about what the sheet said, or did
not say.

* **`bay-urban` is in San Francisco Bay** for most of a kilometre, from pier to pier. The sheet failed it as "not on the
  walking network" and named the buildings it goes through. Nothing said "water": it took a photograph to see it.
* **Memorial Drive in Boston** has a sidewalk on both sides, mapped as ways of their own. Its flag said `no_sidewalk`.
* **`ozarks-thin` was a "no" for want of a phone signal**, and no bound could say so. The label carries `gap:`, which is
  for what nothing measures; `cell_coverage` had measured it.

## Decision

### Where a line is in the water, it is said

"This line is in the water for 697 m where the map has no way over it, at km 0.1 to 1.2." It stands beside the sentence
about buildings, on every surface that takes a line, and is asked of the same stretches: those no way runs along. So a
bridge, a pier's walk and a boardwalk are not in the water, and nor is a line a router drew. It is a warning and not a
check. Scope 7.9 has ten checks, and a line like this one fails the second.

**Water is a layer of its own** (`osm_water.water_areas`, `core/data/water_areas.py`). Lakes and rivers are areas in
OSM. The sea is not: it is what lies to the right of `natural=coastline`. The coastline and the edge of the extract cut a
region into faces, and each is sea or land by the side of the coast it is on. Where a piece of coastline is missing the two
sides disagree, and that face is left out and counted: a town must not be taken for the sea. In the Bay Area and Boston
none was.

**What is over the water is not in it**: piers, breakwaters, bridges drawn as areas, and the beaches, flats and marshes
the tide leaves, are cut out at the load. So is a building, when a plan asks. Water that is dry for part of the year
(`intermittent`, `seasonal`) is not loaded, nor is a covered tank.

**Less than 15 m of a stretch is not said**, as for buildings. Of 120 paths within 30 m of water in the Bay Area and
Boston, run with a watch's error put on them, none was said to be in the water at 3 m of error in each direction or at 5 m. At
8 m, 17 were. The sentence says that a watch may have been off; beside the sea, that the tide may have been out.

**With none loaded, that is said**, for a line that leaves the ways. `region-status` lists the layer's age, and that it
is missing until it is loaded.

### A road whose sidewalk is on the map is not said to have none

The reason is `sidewalk_on_its_own_way` where any side of the road is tagged `separate`, and `no_sidewalk` where
the tags say there is none. **The level is the same.** The run is matched to the roadway, which carries no sidewalk, and ADR
0025 read the tag that way on purpose. What the router is given (`no_sidewalk` in the graph, ADR 0133) is not changed
either.

### Two bounds for a phone

* `no_signal_m`: the longest stretch where no carrier has a signal. The sheet flags one of
  3 km; the number is of the longest there is, however short. It used to be the longest single segment below that.
* `one_carrier_gap_m`: the longest stretch without a signal on AT&T, T-Mobile or Verizon, whichever is worst there.

The first alone would not have served. On `ozarks-thin` it is 0, because AT&T covers all of the loop; Verizon covers
none of it, and the second is 10.4 km. In the other nine recorded plans the second is 0, but for the synthetic one.
UScellular is left out: it has no network in most cities, and the worst of all four would be nearly the whole of every city route.
Where a carrier was not read neither number is given, and a bound on it is refused: that carrier may be the one with
the gap, or without it.

**No label was changed.** `ozarks-thin`'s still says `gap:`. Whether to put a number there is the person's.

## Consequences

* Loading takes 2 to 20 s a region, and the six together are 22 MB. `load-osm` and a region build do it; `longrun load-water-areas`
  does it alone.
* `bay-urban` and the two Kansas City plans on one line leave the ways, and were given the layer as a fixture. In the
  other recorded plans nobody would ask.
* Every recorded plan's digest has one more number, `one_carrier_gap_m`, and a new hash where a road's reason changed.
  No flag, level or total moved.

## What this leaves

* **A line in the water near a way.** A way within 8 m along it is taken for what it is on.
* **How far a phone is from a signal for one person**, whose carrier is not asked. The sheet lists the gap of each.
* **The coverage map is of 2021**, as ADR 0076 says, so a gap may have closed.
* **Boston's path in the dark.** The same ratings found a path that OSM says is not lit and that may be. That is the
  map's to correct.
