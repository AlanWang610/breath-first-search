# 0129 — A way its safety rules out is not scored further

Status: **accepted**, 2026-12-26. Amends
[ADR 0125](0125-a-round-does-only-its-own-work.md) (what a round costs) and
[ADR 0090](0090-a-long-plan-reads-the-map-it-is-on-and-stays-inside-its-clock.md) (which roads are
read). Scope 6.4, 8.1 step 6, 8.2 and 8.4.

## Context

Scope 8.2 expects a plan to settle in 2 to 3 rounds and 6.4 gives it about three minutes. Up to about
45 km that held. At 80 to 100 km the clock ended every plan, with hard flags left that the search knew
a way round. ADR 0125 left a pass over 100 km at 20 to 27 s and named the next step: score a way round
for its safety first, and the rest only if it is still in the running.

## Decision

### Safety first, and then no further

Scope 8.4 weighs hard safety flags before anything else. So the scorers that raise them (legality,
hostile streets, crossings, hazards, closures) are asked first, and then the ten checks. A way round
is left there, without the other eighteen scorers, when one of two things is already so:

1. it fails a check that the standing line passes, and that check rules a way out; or
2. it has more hard safety flags than the whole of the standing line has.

**The order of the questions cannot change the answer.** The checks read the line and those scorers
only, so they come out as they would at the end. A scorer still to come can add a hard safety flag and
cannot take one away, so a count that is over stays over. The first comparison of 8.4 is then lost
whatever the rest say, and neither the trade-offs between comforts, nor the runner's remarks, nor the
choice among several good ways is ever asked of such a way. Where one of those rules does not decide,
the way is scored in full:

* a way off ground that is shut, which may be taken though its flags are worse;
* a line nobody can follow, which is mended whatever its flags (only the checks count there).

**Only while time is short**: when the time left would not score as many ways as a search may try
(`MAX_TRIES`). With time to spare, and with no clock, every way is scored in full as before and the
sheet has all of it. The goldens are such plans and do not move.

Two things on the sheet differ, and neither is the line. A way left like this is listed as ruled out
for its safety, and says that nothing else was scored. And where a scorer had no answer for such a
way, it used to be put down as not checked, or not at all. It is now put down as refused for its
safety, which it was, and is not offered again for the same ground.

### The sweep of start times waits for the line that is kept

It raises no flag, so nothing is chosen by it, and it was a sixth of a pass. While time is short, and
no window for the start was given, a way round is weighed with the standing line's sweep in its place.
The line that is kept gets its own before the plan is put together, and the time for it is held back.
In a window the start is chosen by the sweep, so there it is part of every pass as before.

### What a pass asks of one line is worked out once

`once_a_pass` keeps the line in its own metres, the stops on it and the services along it for all who
ask in that pass, and for no other line. The layers keep their last 24 answers. The rest is the rule
of ADR 0125, that the long way gives the same:

* car parks, services, signals and stops are first held against the line all at once, and only those
  near it are measured;
* roads near a car park are put into metres, and not all 60,000 in the strip;
* **a wider strip of roads is read only beside a place that has none near.** One place in a wood
  had the ways read 8 km either side of all 100 km, in every pass: 256,000 ways in Boston, now
  102,000. What a strip holds within its width of a place is the nearest there is, so only the other
  places are asked about again;
* parks are asked which state they are in, where the line enters them and what of it is inside, all at
  once, and one at a time only where a shape is invalid;
* a road the line never touches is not asked which side of it the line is on;
* a stop no timetable can speak for is passed over once and not at every segment;
* ground read for one line's heights is kept for the next line over it.

### Replay

Whether time is short is asked of the clock through `Budget.decided`, like every other such question
(ADR 0116), so an offline replay leaves the same ways where the live run did.

## What was measured

Twelve plans of 39 to 104 km in four regions, budget 180 s, 28 December 07:00, four plans at a time on
this machine (24 cores, load 16 to 32). Each was made by the old code and the new alternately: first
from an empty cache, then from the cache that left. "Ended" is what stopped the search: *itself* when
it had done its five rounds or missed too often, *clock* when the time left would not score another way.
Flags are the hard ones left, crossings + hostile streets.

| plan | cache | wall, s | later passes, s | tries | ended | flags left | km |
|---|---|---|---|---|---|---|---|
| Kansas City 39 km | empty | 166 / 121 | 6-13 / 2-9 | 11 / 11 | itself / itself | 1+5 / 1+5 | 39.2 / 39.2 |
| | full | 111 / 76 | 5-7 / 1-5 | 11 / 11 | itself / itself | 1+5 / 1+5 | 39.2 / 39.2 |
| Boston 45 km | empty | 157 / 159 | 11-18 / 5-12 | 9 / 12 | clock / clock | 2+2 / 2+2 | 45.4 / 45.4 |
| | full | 163 / 103 | 8-16 / 4-6 | 12 / 13 | clock / itself | 2+2 / 2+2 | 45.4 / 45.4 |
| Bay Area loop, 45 km | empty | 158 / 161 | 15-21 / 10-15 | 3 / 4 | clock / clock | 1+0 / 1+0 | 44.3 / 44.3 |
| | full | 162 / 162 | 14-18 / 7-9 | 5 / 9 | clock / clock | 1+0 / 1+0 | 44.5 / 44.9 |
| Portland 61 km | empty | 149 / 161 | 10-16 / 4-12 | 5 / 10 | clock / itself | 5+27 / 5+22 | 61.1 / 64.1 |
| | full | 160 / 101 | 8-17 / 2-9 | 9 / 10 | clock / itself | 6+22 / 5+22 | 62.9 / 64.1 |
| Kansas City loop, 80 km | empty | 148 / 112 | 15-19 / 3-14 | 9 / 9 | clock / itself | 2+24 / 3+7 | 80.6 / 86.2 |
| | full | 132 / 81 | 11-20 / 2-14 | 9 / 9 | itself / itself | 3+7 / 3+7 | 86.2 / 86.2 |
| Portland loop, 80 km | empty | 151 / 161 | 16-21 / 8-11 | 2 / 5 | clock / clock | 5+49 / 4+45 | 78.4 / 79.2 |
| | full | 163 / 162 | 14-19 / 8-19 | 4 / 6 | clock / itself | 6+45 / 3+45 | 79.1 / 80.4 |
| Boston loop, 80 km | empty | 163 / 161 | 17-21 / 3-12 | 3 / 9 | clock / clock | 5+11 / 4+7 | 76.4 / 77.0 |
| | full | 159 / 166 | 16-17 / 3-11 | 4 / 10 | clock / clock | 5+8 / 4+3 | 76.9 / 77.8 |
| Bay Area 82 km | empty | 143 / 156 | 23-24 / 6-15 | 2 / 6 | clock / clock | 3+9 / 3+3 | 81.9 / 84.5 |
| | full | 151 / 156 | 20-25 / 5-17 | 4 / 7 | clock / clock | 3+5 / 3+3 | 83.6 / 84.5 |
| Kansas City loop, 100 km | empty | 152 / 158 | 11-20 / 3-12 | 5 / 12 | clock / clock | 0+6 / 0+6 | 101.2 / 101.9 |
| | full | 158 / 146 | 10-19 / 2-13 | 7 / 13 | clock / itself | 0+6 / 0+6 | 101.4 / 101.9 |
| Portland 99 km | empty | 161 / 158 | 19-22 / 5-14 | 3 / 8 | clock / clock | 17+90 / 15+89 | 99.4 / 101.0 |
| | full | 141 / 169 | 21-25 / 5-15 | 2 / 9 | clock / clock | 17+90 / 15+88 | 99.4 / 101.0 |
| Boston 102 km | empty | 175 / 181 | 20-24 / 5-15 | 3 / 6 | clock / clock | 6+9 / 5+9 | 101.9 / 102.1 |
| | full | 181 / 182 | 20-26 / 6-14 | 3 / 7 | clock / clock | 6+9 / 5+9 | 101.9 / 102.1 |
| Bay Area loop, 100 km | empty | 153 / 162 | 16-19 / 9-14 | 3 / 4 | clock / clock | 6+1 / 5+1 | 99.6 / 100.3 |
| | full | 158 / 158 | 17-20 / 11-16 | 4 / 5 | clock / clock | 5+1 / 5+0 | 100.3 / 101.3 |

Each cell is old / new. Of the 24 pairs the new code leaves fewer hard flags in 15 and as many in 9,
and more in none. Kansas City's 80 km loop has one crossing more and 17 hostile segments fewer: the
old plan was stopped before the round that makes that trade, and with time it makes the same one.

**The line is the one the old code would have come to.** Four plans were made by the old code with no
clock. The new code comes to the same `course.gpx`, byte for byte, leaving the unsafe ways early:

| plan | old, no clock, s | new, s |
|---|---|---|
| Kansas City loop, 80 km | 245 | 96 |
| Portland loop, 80 km | 334 | 162 |
| Bay Area 82 km | 499 | 189 |
| Portland 99 km | 704 | 277 |

The old were measured at load 32 to 40 with an empty cache, the new at load 20 to 26 with a full one,
so part of that is the machine. In processor seconds: 176 to 78, 291 to 148, 364 to 169 and 557 to 258. A
fifth plan, Boston at 102 km, was stopped in the old run by the 200 outside calls; every try before that is
the same. Beside the line, every part of `plan.json` but the times and the order of the coverage entries
is the same, except the two things
named above and the forecast where an hour had passed.

An offline replay gives the same `course.gpx` as the live run, byte for byte, for Kansas City 39 km,
the Portland loop of 80 km, and Boston and the Bay Area loop at 100 km. The last three had been ended by
the clock. The goldens pass without being recorded again.

### What it would take to finish

The new code, from an empty cache, given all the time it wants but leaving unsafe ways early as it does
when time is short (four at a time, load 18 to 37):

| plan | to the end, s | tries | ended |
|---|---|---|---|
| Portland loop, 80 km | 230 | 6 | itself |
| Boston loop, 80 km | 250 | 11 | itself |
| Bay Area 82 km | 286 | 9 | itself |
| Kansas City loop, 100 km | 201 | 13 | itself |
| Portland 99 km | 304 | 12 | itself |
| Boston 102 km | 326 | 10 | 200 outside calls |
| Bay Area loop, 100 km | 223 | 7 | 200 outside calls |
| Bay Area loop, 45 km | 393 | 13 | itself |

So **180 s is still too little at 80 to 100 km, except in Kansas City at 80.** 240 to 300 s would do
at 80 km and 330 s at 100. A cache that is already full takes 50 to 100 s off. The budget is not changed
here: it is the scope's own number. At 100 km the ceiling of 200 calls is met too, on the first plan in a
place. The loop through San Francisco is a case of its own: its one hard flag is asked about first, and
the rest of its 24 ways round are for comfort, most of them for streets with many stops.

## What did not help, or was not done

* **Two ways in two processes.** Each would need its own connection, layers and caches, or a fork, which
  Windows has not. Only two thirds of what the wait is made of would be shared out, because the first
  pass and the turns stay on one core.
* **Leaving a way before the closures and hazards are asked.** The count is often over after the
  crossings. It saves about 2 s of a pass, and the sheet would then not say whether the way refused was
  shut as well.
* **Keeping departure boards between passes.** A tenth of a pass in Portland. Live alerts are part of a
  board, and those may change while a plan is made.

## Consequences

* A later pass over 80 to 100 km is 3 to 15 s where it was 11 to 26, and two to three times as many
  stretches are tried in the same 180 s.
* A scorer that raises hard safety flags belongs in `SAFETY_FIRST`. One that is not there does no harm,
  but a way it would have refused is then scored in full. A check that read a scorer outside that list
  would come out differently for a way that is left, and a test fails if one does
  (`tests/unit/test_safety_first.py`, which also plans 40 made-up cities both ways).
* A scorer in `LATE` may raise no flag, for the same reason.
* On the 102 km plan of Boston the router gives no turn list within its 30 s, with the old code and the
  new. That is why those plans end at 181 s. The sheet says there is no turn list.

## What would make us revisit it

A pass is now spread thin: of 11 s in Portland, 2 to 3 are the crossings, as much the bailouts, and no
other scorer is over 1. The next gain is the first pass, 40 to 60 s from an empty cache, a third of the
budget: the shade is 18 of them and reading the map most of the rest.
