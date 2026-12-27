# 0137 — A long dry stretch is tried past water near it

Status: **accepted**, 2026-12-26. Follows
[ADR 0128](0128-a-way-round-that-gains-nothing-is-not-taken.md) and settles the case it left open.
Scope 7.5, 8.1 step 6, 8.3 and 8.4.

## Context

A loop of 40 km in Phoenix in July kept 160 minutes without water, over the hard limit of 150. There
were nine open taps within a kilometre of that stretch, the nearest 262 m from the line. Five tries were
made, none for the water. The sheet said to carry 1.6 L.

It was not an oversight in one place. Every try begins by closing the flagged ground and asking for a way
round it. A gap in the water has no ground to close: shutting the street it begins on takes the line
somewhere else that is as dry. So `resupply_schedule` was among the scorers no detour is for, and taking
it off that list would have spent tries on streets picked by accident.

## Decision

**A gap is tried by going to something, not round something.** `core/plan/by_water.py` picks the mapped
place that breaks the gap best, and the router draws the line through it. What comes back is a way like any
other: the same rounds, clock, calls, distance rules, locks, avoided ground, arbitration and record. The
planner still asks nobody.

* **Which place.** Within 1 km of the line, open when the run gets there, not in an area to stay out of.
  Not one that OSM says is private, for permit holders, broken or for customers, nor one out of its season:
  `seasonal=yes` is shut from November to March. A private or broken one no longer counts on any line, gone
  to or not, and neither does another source's copy of it. A place shut when the run gets there is no mark on
  the course. Best is the shortest longest wait that is left, with the minutes of the trip added.
* **Whether it is worth a try** is asked of the scorer's own limits before anything is drawn. It has to
  take a flag off, or a hard one down to a soft, or make it milder and leave no more than three quarters
  of the gap in one piece.
* **How it is drawn.** Twice: from close by, which is out to the tap and back, and from 1250 m either side,
  which finds the street over that goes by it. For one tap 726 m off, the first added 1,795 m and the second
  478. A dead end up to the tap is kept, where every other one is cut off. A way that ends more than 200 m
  from the tap, the reach the scorer counts, is thrown away. A tap behind a fence but nearer than that
  still counts as reached, as it does on every line.
* **Two or three at once**, where no single one is enough. A gap over twice its limit cannot be broken into
  two that are under it, and one stop then makes two hard flags of one, which is worse by the rule. Each stop
  is its own short piece, and the line between them stays and is not locked.
* **Its turn** is by tier like everything else, hard before soft. But a hard dry gap that nothing was tried on
  gets the last try a plan has. A long line has more dangerous places than a plan has tries, and the water
  would never have come up.
* **Toilets** are the same code with another limit. They do not get the last try.

**What is said.** The flag names the nearest open one off the line with its distance, or that none is mapped
within 2 km. "What was tried" names what a way went by. Where nothing was tried the entry is `no_stop`, and it
names the best split there is and what it leaves, because half of five hours is worth knowing about even when
no rule is met by it. A hard gap that stays has a warning with what came of looking. Where the clock or the
tries ended first, the sheet says that instead.

### A change to how two lines are compared

`scores_better` turned a way down at once if its whole key was no better. Weights go by the place along the
run, so 1.2 km added early moves the same dangerous road later, where it weighs more. The Phoenix line past
water lost for that: with the same roads and crossings, and a hard gap less. Now the first tier that
something *measured* tells apart decides, in both directions. ADR 0128 made that rule for a way that seemed
better by its metres, and named this as what would make it be looked at again. It applies to every way round,
not only to these. No recorded plan moved.

## What it does and what it costs

Live, before and after, on a machine with a load of 35 to 70 on 24 threads. Each is one run.

| | before | after |
|---|---|---|
| Phoenix 40 km, July, soft limit 45 min | 41.8 km; hard gap of 160 min | 43.2 km; no hard gap, longest 102 min |
| tries, rerouted; time | 5; 137 s | 6, 5 rerouted; 167 s |
| Boston 80 km, July | 81.3 km; hard gaps of 153 and 246 min | 82.4 km; one, of 247 min |
| tries, rerouted; time | 2, 1 rerouted; 153 s | 2, 2 rerouted; 155 s |
| Kansas City 80 km, July | 81.7 km; hard gap of 309 min | the same line; the best split is named |
| tries, rerouted; time | 7, 2 rerouted; 166 s | 6, 2 rerouted; 158 to 163 s |
| Ozarks 40 km, no water within 2 km | - | the gap stays and the sheet says so; 49 s |

**A try past water costs what any other does, and is one of them.** The clock is the same, so on a long line
it is made instead of another and not as well. In Boston it took the place of a crossing whose
only way round was worse. In Kansas City looking for a stop and finding none took no scoring pass.

**The clock still ends a plan of 80 km after 2 to 7 tries**, and the second gap in Boston was not reached. The
sheet says so and names `--minutes`. With 6 minutes that plan came out with both gaps: safety used the
metres first, and the way by water was then past the 84 km asked for. It says that too.

Two and three at once were drawn and scored live in a repair of the first Phoenix line, with a soft limit of
45 minutes. All three ways lost, for a dangerous road each. None has been seen to be taken on a real map;
that it is, with a lock between the two stops, is in the tests.

## What was not done

* **The severity of a gap still ends at 1.** 309 minutes and 160 are the same to the scorer, so two hard gaps
  of 160 count as worse than one of 309. Letting it go on rising would move every comparison that has a gap in
  it, and belongs to whoever next looks at the weights.
* **A place that sells food is not water.** The gap counts how many are passed, as before.
* **Asking for other ways past a stretch by hand** (`longrun alternatives`, `edit reroute`) still closes the
  stretch.
* `past` a stop is not on the page's list of tries, only on the sheet.

## What would make us revisit it

A line taken past a tap that turned out dry or shut, more than once: what is mapped as open is all that is
known here. Or a plan where the last try went to water and a dangerous road beside it had none.
