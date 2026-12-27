# 0153 — A place with no hours on the map is not called open

Status: **accepted**, 2026-12-27. Follows [ADR 0078](0078-places-from-overture-and-water-a-person-can-drink.md),
whose fourth decision was written and never built, and
[ADR 0090](0090-a-long-plan-reads-the-map-it-is-on-and-stays-inside-its-clock.md). Scope 3.3, 3.6, 7.5 and 12.

## Context

A 12 km run in Boston from 23:00 had 137 places selling food, 4 toilets and 25 taps, each "open at arrival".
The map has hours for 9 of them. The rule behind it is right for a tap: hours that are absent are not hours
that say shut. It was used for a cafe at three in the morning as well, and the words went to the sheet, the
page, the GPX, the TCX and the tools. ADR 0078 said that such a place was "hours unknown". Nothing
said it.

How many have hours, on the maps of two regions: of OSM's places selling food, 50% in Boston and 38% in Kansas
City; of toilets, 6% and 1%; of taps, one in 468. Overture publishes none for anything.

Urgent care was never asked. The sheet named the nearest whether or not it was shut.

## Decision

**What counts does not change, and what is said does.** A place that is not known to be shut still counts. One
whose hours are missing says "hours not on the map". Only one whose hours say so is "open at arrival".

**Missing is not unreadable.** Hours that are written and not understood are still counted by themselves, and
still lower the confidence. Missing ones are counted apart (`*_without_hours`) and lower nothing, or every
run would be in doubt for its taps. The sheet has a line with how many of each kind there are.

| | figure and flag | said |
|---|---|---|
| water | as before. Counting only taps with hours would make one hard dry gap of every run | how many have no hours |
| toilets | as before. Only those with hours would be the whole run on 3 of 4 routes at noon | how many have no hours |
| food | as before, and the longest wait between places known to be open | both, where they are 15 minutes or more apart |
| urgent care | the nearest that is not known to be shut | open when you pass, or hours not on the map |

**Fifteen minutes.** At noon on four routes the two figures for food were 0 to 4 minutes apart, and at 03:00
28 to 77. A smaller difference changes no plan, and by day the second figure would read as a warning.

**Nothing leans on such a shop without saying so.** A dry gap with shops in it says how many are known to be
open. The smaller carry, with water bought on the way, has beside it what it is with only those. A tap or
toilet off the line that ends a gap says that it has no hours.

**Urgent care is read at the hour the run is nearest to it.** One that is shut then is counted, is not on the
map or the watch, and is named in the sheet only as shut, where it is nearer than the one named or where all
are, with the hour it opens that day. Where the nearest has no hours, the nearest known to be open is named
beside it, and is always on the map. With no start, as in `longrun services`, only missing hours are said.

**A watch keeps the toilet or clinic known to be open, of two at a spot.** Not over one that anybody can use:
a cafe's toilet or a children's hospital still comes second. And not the tap: the nearest one is better than
one 40 m further with hours.

`open_when` answers `None` for no hours, and `no_hours` says which kind of `None` it is. `is_open` still reads
absent hours as open, since a gate is asked by it.

## Consequences

* Nine recorded plans gained the new figures. Nothing else in them moved.
* Usual hours are not guessed from the clock. A cafe with none at noon is as unknown as at three.
* A plan stored earlier keeps its words until it is refreshed.
* An emergency room whose hours are wrong on the map would be left out. All 157 with hours in the six regions
  say 24/7.
