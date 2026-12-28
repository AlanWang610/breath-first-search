# 0096 — A supplied line is asked about before it is called a trespass

Status: **accepted**, 2026-12-25.

## Context

A runner's own GPX is put on the map by nearest way (§6.1), and check 5 fails a plan for any
prohibited way it is on (§7.9). A watch is a few metres out. Of 104 legal runs in six regions,
resampled every 10 m with 4 m of correlated noise, 72 had a hard legality flag, which failed the
plan and sent the loop to move a line that was legal already.

Traffic stress had the same fault. The avenue beside a quiet street is as easy to be snapped to, its
hard flag moves the line as far, and more often: at that spacing and noise 79 of 84 legal lines had one.

The obvious rule is "believe the router's map match instead". It is wrong. The foot graph has no
prohibited way in it, so `/match` never puts a line on one: of 96 private roads, motorways,
`foot=no` and `access=no` ways, each run exactly, it put 94 elsewhere and had no answer for two.
By that rule no trespass would ever be flagged again.

## Decision

**What is compared is the fit.** For each stretch of a line no router drew that is on a prohibited
way, or past the runner's traffic floor, the router matches that stretch and 300 m either side. The
other ways its line is on are compared with the flagged one, at the track's own points. If they are
about as near, nobody can say which the runner was on. If they are further off than the track's own
wander allows, the runner was on the flagged way and the flag is hard, as before. The margin is four
times the line's median distance from the nearest way, less for a longer stretch, never under half a
metre (`core/scorers/confirm.py`).

**Where the router puts the line is not evidence for traffic either.** The avenue is in its graph, so
it can put a run along the side street there. Only the parts of its line on *other* ways count.

**Unverified is said, not hidden.** Such a stretch has no flag, because a flag of either kind moves
the line. Its measurement carries `unverified`, and one sentence with the kilometres
(`core/plan/unverified.py`) is on every surface that prints a flag: the terminal, both sheets, the
explanations, the API and MCP. A prohibited way that is unverified leaves check 5 *skipped* and
`undecided`, and a report with an undecided check has not passed. An unverified stretch counts neither
as LTS 4 nor as distance found quiet.

**With no router the flag stands**, and its detail says that it was not confirmed and why. The same
goes for a match that fails, for a router that does not answer and for an offline run.

**A line a router drew is not asked about.** It names its own ways. An edit leaves part of a drawn line
without them, and the plan's record that it was drawn is what then says so.

## What it measured

Tracks and seeds other than the ones the margin was chosen on, in all six regions, with made-up noise.
Runs with a hard legality flag; a run along such a way had one every time before:

| Points, noise | Legal, before | Legal, after | Private road | Motorway | `foot=no` | In a tunnel |
|---|---|---|---|---|---|---|
| 10 m, none | 1 of 42 | 0 of 42 | 24 of 24 | 20 of 20 | 18 of 18 | 15 of 15 |
| 10 m, 4 m | 62 of 84 | 1 of 84 | 47 of 48 | 35 of 40 | 22 of 36 | 21 of 30 |
| 10 m, 8 m | 38 of 42 | 6 of 42 | 22 of 24 | 18 of 20 | 11 of 18 | 9 of 15 |
| 25 m, 4 m | 15 of 42 | 1 of 42 | 24 of 24 | 17 of 20 | 11 of 18 | 9 of 15 |
| 50 m, none | 8 of 42 | 0 of 42 | 24 of 24 | 20 of 20 | 17 of 18 | 14 of 15 |
| 100 m, none | 8 of 42 | 0 of 42 | 21 of 24 | 18 of 20 | 10 of 18 | 11 of 15 |

A review measured the first form of this rule on tracks of its own. At 10 m and 4 m of noise 120 of 131
runs along private and `access=no` ways were still hard, 56 of 56 along motorways and 39 of 58 along
`foot=no`. Of 384 legal runs, 55 were hard before and none after.

Traffic, on the legal lines and on runs along an LTS 4 street:

| Points, noise | Legal lines flagged, before | after | False hard km, before | after | True hard km, before | after | LTS 4 runs still flagged |
|---|---|---|---|---|---|---|---|
| 10 m, none | 3 of 42 | 2 of 42 | 0.2 | 0.2 | 11.9 | 11.9 | 23 of 23 |
| 10 m, 4 m | 79 of 84 | 22 of 84 | 17.9 | 4.6 | 20.2 | 19.5 | 41 of 46 |
| 10 m, 8 m | 40 of 42 | 26 of 42 | 18.2 | 9.6 | 8.3 | 7.4 | 17 of 22 |
| 25 m, 4 m | 35 of 42 | 14 of 42 | 9.1 | 2.9 | 10.8 | 10.6 | 22 of 22 |
| 50 m, none | 30 of 42 | 4 of 42 | 5.3 | 1.1 | 11.3 | 11.0 | 21 of 22 |
| 100 m, none | 29 of 42 | 2 of 42 | 14.9 | 1.2 | 9.9 | 8.9 | 18 of 22 |

Whole repairs of 29 legal lines, 162 km, at 10 m and 4 m of noise: 22 were moved for traffic before and 7
after, and what all the moves added went from 12.5 km to 3.9. Of that 3.9, 1.5 km is on lines moved only for
stops, crossings and a hazard, which the loop now has the rounds to look at.

## Consequences

* **A real trespass can come back unverified instead of hard.** Mostly it is a road with a permitted path
  within about 8 m, which is what `foot=no` is usually put on. Not only: in the review's runs 11 of 492 had
  nothing permitted that near, and at 8 m of noise ways 17 to 29 m from anything permitted were cleared.
  None is silent: every one is said to be unverified, and check 5 does not pass.
* **A tunnel or a deck over a street is the weak case**, because the fit is read in two dimensions. A run
  through the Harvard Upper Busway with no noise was cleared by the first form of this rule: the line lay
  on the way, so its wander was nothing, but the footways over it wind to within 2 m and 2 m was the least
  margin. At half a metre it is hard, and so was every other noise-free run at 10 m. With noise nothing in
  the track tells the levels apart, and it can be unverified again (9 of 30 above).
* **Some true traffic is unverified too**: 4% of its length at 10 m and 4 m of noise, and 5 of 46 runs
  altogether. It is the avenue with a street or a path right beside it, and the sheet names the place.
* Surface and lighting still read the way a point was snapped to.
* Whether a router is running now changes what a repaired plan says about both. The flag's detail and
  check 5 say which it was.
