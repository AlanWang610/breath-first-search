# 0156 — The tide is asked of the ground the line is on

Status: **accepted**, 2026-12-27. Follows [ADR 0042](0042-a-tide-conflict-is-soft-and-safety-tier.md), whose tiers
it keeps, and [ADR 0152](0152-a-start-is-judged-by-what-is-shut-when-the-runner-gets-there.md). Its table is kept as
[ADR 0025](0025-lts-is-computed-once.md) keeps the levels of traffic stress. Scope 7.6, 3.6, 13.

## Context

Scope 7.6 asks for "tide conflicts for beach segments". ADR 0042 read the tags of the way under a segment. A beach is
hardly ever a way: it is an area. Of 2.7 million ways loaded for six regions, 4 said that they were tidal and none that
it was a beach. So 4 km along Ocean Beach at high water had no flag, no row and no word, and
neither had a line drawn over a mudflat, which has no way under it.

## Decision

**Beaches by the sea and tidal flats are loaded as areas, in a table of their own** (`osm_tidal.tidal_areas`,
`core/data/tidal_areas.py`), those drawn as relations put together: Ocean Beach is one. In are:

* as a **tidal flat**: `natural=wetland` with `wetland=tidalflat`, and a beach, sand, a shoal or other ground with
  `tidal=yes`;
* as a **beach**: `natural=beach` with OSM's coastline within 150 m of it.

The coastline is the mean high water line of the sea and its bays, so this leaves out lakes and rivers: 41 beaches of
the Bay Area's and 90 of Boston's. The distance is asked of the beach at the load, and never of a run. In the Bay Area 319 of
385 touch the line, 344 are within 150 m and the next is 201 m away; in Boston the next is at 177 m.

A salt marsh is not in, nor any wetland but a tidal flat, whatever it says of itself: 13 marshes in Phoenix and two
mudflats of Kansas City say `tidal=yes`.

**A schema of its own, because a vintage is recorded by schema.** A region that is loaded already is given this
table by itself, with its streets, their levels and its graph left as they are. One that lacks it is known to lack it,
and is not taken for one with no beach. A region with none is loaded too, and that is its answer.

**The line has to be inside.** There is no distance: the paved promenade at Ocean Beach is a few metres from the sand and is
dry. A line along the edge of an area is not inside it, because a promenade is often what a beach is drawn to. The line needs no way
under it.

**What crosses one on something built is not on it**: a bridge, a tunnel, a pier or a bank; a way that is paved or of
boards; a sidewalk; `tidal=no`; and a road that does not say what it is made of. So is a footway that does not say, over a
flat and not over a beach: over water twice a day it is a harbour's walk, as Boston's HarborWalk is.

**A line on a way is where the way is, and not where a watch put it.** A brought line within 15 m of the way it is
matched to is on that way, whatever the way is made of. If the way is outside the area there, so is the run. The first
version said this of paved ways alone, and with 10 m. A watch is 3 to 5 m out in each direction, and levee paths are
gravel: with that error put on it, a run on Hamilton Field's path, 3 m from a flat, had up to half a kilometre "of
tidal flat" at the safety tier, and was given a start after dark to get away from it. With 15 m, 16 recordings each of
that path, the Golden Gate Promenade and the Bay Trail by Crittenden Marsh have no flag at 3 m of error or at 5 m; of
a hundred, one to three do at 5 m, for 40 to 70 m. With 10 m, half of those on the levee still had one at 5 m. A way
that does go over the ground is on it, for as far as it goes. A line further off than 15 m is asked for itself: a
match reaches 25 m, and Revere Beach is narrow enough that a line on the sand was given to the road beside it.

**Less than 30 m of a visit is not said**, unless a way's own tags say that the tide covers it. Outlines are drawn no
closer than that, and "0.00 km of tidal flat" is a warning about nothing.

**A beach is ADR 0042's beach**: soft, in the comfort tier, 90 minutes about high water. Its words are how far the line
runs on a beach, when high water is, and "The map does not say how far up the beach the tide comes". It is not said to be
under water, nor to be clear from any hour. What ADR 0152 says of a start is changed for it in the same way: one "gets
there away from high water", and not "is clear of it".

**A tidal flat is soft and in the safety tier, as `tidal=yes` is, and for three hours about high water and not one and
a half.** This is the one difference from a way that says `tidal=yes`. Ninety minutes was chosen for a causeway, which is built up as high as it can be. A
flat is the ground between the low water and the high: two hours before high water, three quarters of the rise has come in,
and a line across one was passed with no flag. Half tide is about three hours from high water, and what lies below the
middle of the range is covered until then. Its flag says "less than half a tide from high water".

**One visit is one flag.** A line along a beach goes in and out of its outline. What is less than 500 m apart is one
flag. Its length and its place are of what is inside alone.

**With none loaded it is said where it can matter**: a row in coverage, for a line that comes lower than 10 m. A
plan for Phoenix has no word of tides, loaded or not. High water is under 4 m on the scale of the terrain everywhere
in the country but Alaska. A line whose heights are not known has no such row; that they are not known is said
already.

## Consequences

* Loading takes 0.4 to 39 s a region. `load-osm` and a region build do it, `longrun load-tidal-areas` does it alone,
  and `region-status` lists its age, and says that it is missing until it is loaded.
* The four recorded plans that are near the sea, or low, were given the layer as a fixture, cut from the
  same extracts, so that they do not say it was not loaded. No recorded plan moved.
* A plan on a beach asks the tide gauge, which is one more outside call or two.
* The start a window is given can move: it is judged by the same flags (ADR 0152).

## What this leaves

* **The wet sand.** OSM draws a beach down to the high water line in most places, and what is seaward of that is in no area.
  A line drawn on the hard sand at low tide, outside the outline, has no word of it. No distance was put on it, because
  the same distance reaches the promenade.
* **How far up the tide comes.** Nobody maps it, and a storm's water is higher than the gauge says. The
  terrain and the tide are measured from two zeros that are not the same.
* **A flat drawn as a beach**, and a rocky shore, which is `natural=bare_rock` or nothing.
* A half tide by the clock is not one by height everywhere: in a bay with two unequal tides a day the lower high water
  covers less of a flat than this says.

* **A recording that is 10 m out in each direction**, as a watch among towers or cliffs can be. Beside a flat it still has a
  flag about half of the time: a line 20 m from its path may as well be on the sand, and nothing in it says which.
* **A run on the sand within 15 m of a path beside it**, where the line is matched to the path. It is
  taken for a run on the path: along the top of Revere Beach a run of 2.8 km is told of 1.4 to 1.6.

## What would make us revisit

* A run on a dry beach that is flagged often enough to be ignored. The answer is the height of that high water, which is
  carried (`TideExtreme.height_m`), and not less said.
* A flag on a walk that is not on the ground, of a kind that is not in the list above.
