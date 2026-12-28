# 0125 — A round does only its own work

Status: **accepted**, 2026-12-26. Amends
[ADR 0090](0090-a-long-plan-reads-the-map-it-is-on-and-stays-inside-its-clock.md) (what a round
costs, what of the map is held) and
[ADR 0113](0113-what-is-said-of-a-stop-comes-from-its-date.md) (the hours a stop is read for).

## Context

Scope 6.4 gives a plan about three minutes, and scope 8.1 spends them on rounds: find the worst
stretch, draw ways round it, score each whole. At 80 and 100 km there was time for one stretch or
none, so the line first drawn was the plan, and 12 of 13 long plans kept a crossing of a busy road
with no signal.

Measured on this machine (24 cores, load 21 to 42), four plans of 50 to 100 km spent nearly all of it
in scoring: 44 to 106 s in the first pass and 13 to 50 s in each later one. Drawing took 0.4 to
7.5 s, finding ways round under half a second, the turns 4 to 6 s. No one scorer was to blame. The
time went, a second or two at a time, on work done again: ways read twice, a strip a hundred
kilometres long read again for the streets of one detour, stops read for one scorer and dropped
for the next, the same sun worked out for one scorer after another.

## Decision

**What cannot have changed is not worked out again, and what can is worked out as before.** No
check, tool or precision is given up, the budget stands, and the figures are the same bit for bit.
Where a shortcut could only be close, it was not taken.

* **The database is asked for the ground not held.** Where less than a twentieth of an area is
  new, only that is asked for, piece by piece, against the index. Fifty tiles' footprints are one
  question. What is asked for is first shown to be all that is missing; where it cannot be, the
  whole area is asked for, because ground lost there would count as read (ADR 0126). The ways are
  read 1.2 km wide at once, because the scorer that looks for a crew's car park wants that and asked
  again.
* **Every query is planned for its own place** (`plan_cache_mode=force_custom_plan`). From the
  eleventh asking on, PostgreSQL may use one plan for any place at all. The signals along 100 km then
  went from a quarter of a second to past the 20 s limit, and the plan lost its map in the middle.
  More rounds ask more often, so this would have come up more.
* **And none is compiled** (`jit=off`). The server takes the few ways a detour adds for millions of
  rows, and compiled the query for them each time: 0.32 to 0.41 s in three cities, and 0.08 to 0.15 without.
  The same rows come back, and the whole of a line's ways or amenities takes as long either way.
* **A read ahead that fails is only that.** The tiles then ask for their footprints one by one, and
  the first of them finds out whether the database is gone.
* **The hours a stop is read for are held side by side.** One scorer asks about the hours before the
  start and another about the run. Only the last were kept, so 800 stops were read twice a round.
* **An old answer is opened only when some of it might stand.** Carrying a hundred kilometres of
  measurements onto a new line, to find that every source had answered again, was a tenth of a round.
  `nothing_kept` asks that first. When it cannot tell, the old way is taken.
* **Many places are measured at once**: distances from the line, stops from a point, a forecast's
  fields, a sun for all who ask of one run, building outlines handed to GDAL.
* **A window inside a raster is read from the raster**, and not through a virtual one built to
  allow for the edge.

## What was measured

Whole plans, begun with an empty cache, two at a time, budget 180 s. A round is one stretch tried; it
costs one pass for each way round that is scored. Lengths are of the line first drawn.

| plan | load, before / now | first pass, s | later passes, s | rounds | passes in them |
|---|---|---|---|---|---|
| Portland, 50 km | 25-31 / 26-29 | 57 / 52 | 22-24 / 13-14 | 3 / 4 | 4 / 7 |
| Bay Area, 82 km | 25-32 / 28-25 | 108 / 65 | none / 23-33 | 0 / 3 | 0 / 3 |
| Kansas City, 80 km | 35-41 / 26-25 | 64 / 42 | 22-25 / 14-27 | 2 / 4 | 3 / 6 |
| Portland, 99 km | 42-28 / 26-29 | 106 / 69 | 50 / 22-27 | 1 / 2 | 1 / 3 |
| Kansas City loop, 76 km | 25-22 / 28-23 | 44 / 40 | 13-23 / 10-17 | 5 / 6 | 6 / 8 |
| Phoenix loop, 48 km | 25-21 / 25-22 | 51 / 37 | 15-24 / 11-15 | 6 / 8 | 5 / 9 |

The third and fourth were measured before on a busier machine, so part of their gain is the load.
In processor seconds their first pass went from 62 to 48 and from 102 to 76.

The answers are the same. Four plans (Portland 50 and 99 km, both Kansas City ones) were run with
the old code and the new without a clock, 6 to 12 stretches tried in each. `course.gpx` is the same
byte for byte and all 22 parts of `plan.json` are equal, the flags compared without regard to order,
because the database does not promise one. On the 80 km plan the first runs differed in which parks
had been asked about: the parks were loaded again between them, and the two run side by side agree.
The 99 km plan took 487 s where it had taken 667, side by side. The goldens pass without being
recorded again.

An offline replay of a live run that ended on the clock gives the same `course.gpx` byte for byte
(Portland 50 and 99 km, Bay Area 82 km). As ADR 0116 says, weather warnings over half an hour old
count as not answered in it.

## What did not help

* **More threads for the shade.** Twelve in place of six took as long (11.4 s against 9 to 13).
* **Asking the server for the exact ground still missing.** Held against a forest's every corner it
  took 2 s, and up to 6 for a ragged ring. The index is asked with boxes, and the rows are held
  against the ground here.

## Consequences

* A crossing of a busy road goes down when a round comes to it and there is a better way. With no
  clock, Portland's 50 km went from the 7 such crossings of its first line to 3, its 99 km from 15
  to 10 and Kansas City's 80 km from 6 to 1; Kansas City's loop kept 3. Inside 180 s they keep 4,
  15, 2 and 3. What stays is of two kinds. Some crossings no round came to, because rounds begin at
  the end of the line and hostile streets take their turn in the same order. At others every way
  round is worse by the scope's own order: it crosses the same road elsewhere, or runs along a
  hostile one.
* The ray-cast still coarsens when over half the time is gone before the shade is worked out, and
  the sheet says so. No plan here came to that in 180 s. Given 26 s and 16 s, the 80 km plan cast at
  reduced and at minimal resolution, and its sheet named both and the share left uncast.
* A new way to skip work belongs beside a test that the long way gives the same
  (`tests/unit/test_less_work.py`), and one that fails when the work is done again.

## What would make us revisit it

The 99 km plan of Portland keeps 15 such crossings and has time for two rounds. A round at 100 km is
still 20 to 27 s, nearly all of it Python on one core. The next step is of another kind: score a way
round for safety first and the rest only if it is still in the running, or score two in two
processes. Trying the crossings before the hostile streets was measured too, on four plans: one
crossing fewer at 50 km, none at 80, and one round fewer at 100. It changes plans that do not end on
the clock, so it is not taken here.
