# 0096 — A supplied line is asked about before it is called a trespass

Status: **accepted**, 2026-12-25.

## Context

A runner's own GPX is put on the map by nearest way (§6.1), and check 5 fails a plan for any
prohibited way it is on (§7.9). A watch is a few metres out. Of 104 legal runs in six regions,
resampled every 10 m with 4 m of correlated noise, 72 had a hard legality flag, which failed the
plan and sent the loop to move a line that was legal already.

The obvious rule is "believe the router's map match instead". It is wrong. The foot graph has no
prohibited way in it, so `/match` never puts a line on one: of 96 private roads, motorways,
`foot=no` and `access=no` ways, each run exactly, it put 94 elsewhere and had no answer for two.
By that rule no trespass would ever be flagged again.

## Decision

**What is compared is the fit.** For each prohibited stretch of a line no router drew, the
router matches that stretch and 300 m either side. If its line is about as near to the track as the
prohibited way is, nobody can say which the runner was on. If it is further off than the track's own
wander allows, the runner was on the prohibited way and the flag is hard, as before. The margin is
four times the line's median distance from the nearest way, less for a longer stretch, never
under 2 m (`core/scorers/confirm.py`).

**Unverified is said, not hidden.** Such a stretch has no flag, because a flag of either kind moves
the line. Its measurement carries `unverified`, the plan has a warning with the kilometres, and
check 5 is *skipped* with the same places rather than passed (ADR 0013's order: fail, skip, pass).

**With no router the flag stands**, and its detail says that it was not confirmed and why. The same
goes for a match that fails and for an offline run.

**A line a router drew is not asked about.** It names its own ways.

## What it measured

Tracks and seeds other than the ones the margin was chosen on. Runs with a hard legality flag:

| Points, noise | Legal, before | Legal, after | Private road | Motorway | `foot=no` |
|---|---|---|---|---|---|
| 10 m, none | 4 of 26 | 0 of 26 | 18 of 18 | 15 of 15 | 14 of 14 |
| 10 m, 4 m | 72 of 104 | 4 of 104 | 72 of 72 | 60 of 60 | 39 of 56 |
| 10 m, 8 m | 22 of 26 | 7 of 26 | 17 of 18 | 15 of 15 | 9 of 14 |
| 25 m, 4 m | 8 of 26 | 1 of 26 | 18 of 18 | 14 of 15 | 12 of 14 |
| 5 m, 4 m | 21 of 26 | 2 of 26 | 18 of 18 | 15 of 15 | 7 of 14 |

The last three columns are runs along such a way, after the change; before it every one was flagged.

## Consequences

* A run on a prohibited road with a permitted path within about 8 m of it, from a noisy watch, is
  unverified and not hard. At 10 m and 4 m of noise every run missed was one of these, and all 156
  with nothing permitted that near were still hard. `foot=no` is mostly put on roads with a path
  beside them, which is why it is the column that moved.
* Only `legality` asks. Traffic stress, surface and lighting still read the way a point was snapped
  to, so a stretch snapped to a motorway can still be moved for its traffic.
* Whether a router is running now changes what a repaired plan says about legality. The flag's
  detail and check 5 say which it was.
