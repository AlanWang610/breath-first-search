# 0097 — A way round costs no more than what it leaves is worth

Status: **accepted**, 2026-12-25. Amends [ADR 0070](0070-one-way-into-a-plan-and-a-loop-that-moves-only-what-is-wrong.md).

## Context

`longrun repair` of a 9.9 km line up Highway 19 at Eminence came back as 21.0 km in one round. ADR
0070 capped a detour by `detour_tolerance_pct` where the flag is a preference, and not at all where
it is hard. The way round added 11.1 km to take 3.0 of 6.8 km of highway off the run, 3.8 km of it
were left, the time without water went to 142 minutes, and the sheet did not say that the run had
doubled. A 9.3 km line at Eminence came back as 19.7 km in the same way.

There was a shorter way. With the highway priced at twice its length and not closed, the router goes
to the far end in 6.0 km with 0.9 km of highway, where the straight way is 4.8 km with 2.5. The loop
never saw it: it closed 3 km of road, and with it the short pieces that lead to the quiet road beside
it. No way there avoids the highway altogether; with it closed the two ends are not joined.

A review the same day found the rule had a hole: a 9.5 km line in the same hills came back as 16.5 km.
The rounds refused a way for its length, then check 8 failed on the same crossing, and the round
after a failed check took it. It also found two ways of 136 and 289 m in San Jose refused past one
dangerous crossing and two stretches of a five-lane road, because those are 20 to 40 m of ground
each; and hard flags left for distance that nothing on the sheet mentioned.

## Decision

**A supplied line says how far the runner means to run.** So does the first line drawn between two
points. Up to the request's `distance_tolerance_pct` over it, a hard flag is left by whatever way
scores better, as before.

**Past that, a way round adds no more metres than what it takes off is worth.** A metre of
hard-flagged ground is worth a metre, and a separate dangerous place at least 200 m (`HARD_PLACE_M`):
a crossing is 20 m of road and more than 20 m of risk. A place is what a runner would count as one,
so flagged ground less than 50 m apart is one place (`ONE_PLACE_M`), be it both halves of a divided
road or a crossing and the lane beside it. A crossing passed twice is two. In San Jose the crossing
and the two stretches are one junction, 57 m of road, so the way of 136 m is worth it and the one of
289 m is not. The comparison is with the line as it stands, in the tier of the flag. A way that does not pay is
scored, kept under "What was tried" and on the map as a dashed line, and not taken. A runner who
wants it chooses it there, or gives a larger tolerance.

**Where the closed road leaves no way within the length, the router is asked once more with the road
dear.** At twice its length, which is the same rate: the router then pays a metre to leave a metre.
This is asked for one detour and is not the costing of the plan, which stays neutral (ADR 0021).

**Ground nobody can run on is gone round however far it is**: a closure, a prohibited way, a line
that leaves the network or jumps a gap. There is nothing to weigh.

**Check 8 is not among those.** It fails on a dangerous crossing, which can be run and has a worth.
The round after it asks what the other rounds ask: does the way score better, and is it worth its
length. Otherwise the check stays failed. Every such round is an attempt on the sheet, as the
others are.

**A target distance is still a constraint**, and nothing here loosens it. A way that would break it is
not scored, and the attempt says so: there was a way, and the distance ruled it out. It used to say that
the router had no other.

**What is left is read off the final line.** Each way left for its length or for the target keeps the
positions of the flagged ground it goes round. Whatever of that is still flagged on the line the
runner gets is a warning, on the sheet and the terminal, with what the way would add. So it is said
when half of a road was mended, when a later round moved the ground, and after an edit somewhere
else; and it is gone when the ground is. That the run got longer, from what and for what, is said too.

## What was measured

The lines are in `tests/bench/lines/`, and `tests/bench/supplied_lines.py` repairs them again. All were run
2026-12-25 for the 27th with the live routers and every scorer, by this rule and by the first form
of it side by side. Eleven were traced along roads, two are the review's, each also with a point every
25 m, and six are ordinary city runs:

| Line | Supplied | As it was | Now | Hard-flagged places, before and after | Run back, km |
|---|---|---|---|---|---|
| `ozarks-highway-out-back` | 9.9 km | 12.6, +28% | 12.6, +28% | 2 (6817 m) → 4 (1422 m) | 4.9 → 6.2 |
| `ozarks-eminence-north-east` | 9.3 km | 10.7, +15% | 10.7, +15% | 1 (4142 m) → 2 (1442 m) | 0.0 → 0.0 |
| `ozarks-winona` | 8.3 km | 8.3 | 8.3 | 0 (0 m) → 0 (0 m) | 0.0 → 0.0 |
| `ozarks-eminence-south-loop` | 15.2 km | 15.2 | 15.2 | 0 (0 m) → 0 (0 m) | 7.5 → 7.5 |
| `ozarks-alley-spring` | 12.5 km | 13.9, +11% | 13.9, +11% | 1 (2827 m) → 2 (127 m) | 0.0 → 0.0 |
| `kcmetro-leawood-midtown` | 12.0 km | 13.2, +10% | 13.2, +10% | 4 (2654 m) → 1 (100 m) | 0.0 → 0.0 |
| `kcmetro-raytown-independence` | 11.6 km | 12.3, +6% | 12.3, +6% | 1 (4 m) → 1 (4 m) | 0.0 → 0.0 |
| `kcmetro-north-out-back` | 17.7 km | 20.5, +16% | 20.5, +16% | 8 (12548 m) → 4 (7515 m) | 4.7 → 2.0 |
| `phoenix-camelback` | 10.7 km | 11.2, +4% | 11.2, +4% | 6 (5764 m) → 4 (3498 m) | 0.0 → 0.0 |
| `phoenix-tempe-out-back` | 12.7 km | 12.8 | 12.8 | 3 (434 m) → 1 (58 m) | 5.0 → 4.8 |
| `phoenix-north` | 11.9 km | 12.0, +1% | 12.0, +1% | 6 (2129 m) → 5 (714 m) | 0.0 → 0.0 |
| `ozarks-foot-north` | 9.5 km | 16.5, +74% | 9.5 | 1 (4 m) → 1 (4 m) (was → 0 (0 m)) | 0.0 → 0.0 |
| `ozarks-foot-north-every-25m` | 9.4 km | 16.4, +75% | 9.4 | 1 (4 m) → 1 (4 m) (was → 0 (0 m)) | 0.0 → 0.0 |
| `bayarea-san-jose` | 7.7 km | 8.3, +9% | 8.3, +9% | 1 (57 m) → 1 (11 m) | 0.0 → 0.0 |
| `bayarea-san-jose-every-25m` | 7.5 km | 8.2, +9% | 8.2, +9% | 2 (358 m) → 2 (139 m) | 0.0 → 0.0 |
| `ordinary-bayarea-golden-gate-park` | 5.3 km | 5.3 | 5.3 | 0 (0 m) → 0 (0 m) | 0.0 → 0.0 |
| `ordinary-bayarea-oakland-berkeley` | 5.5 km | 5.5 | 5.5 | 0 (0 m) → 0 (0 m) | 0.0 → 0.0 |
| `ordinary-boston-charles` | 4.8 km | 4.8 | 4.8 | 1 (4 m) → 1 (4 m) | 0.0 → 0.0 |
| `ordinary-kcmetro-plaza-waldo` | 5.9 km | 6.3, +7% | 6.3, +7% | 0 (0 m) → 0 (0 m) | 0.0 → 0.0 |
| `ordinary-pdxvan-springwater` | 5.0 km | 5.1, +3% | 5.1, +3% | 0 (0 m) → 0 (0 m) | 0.0 → 0.0 |
| `ordinary-phoenix-canal` | 10.9 km | 11.1, +2% | 11.1, +2% | 0 (0 m) → 0 (0 m) | 0.0 → 0.0 |

Before there was any rule the first two came back as 21.0 and 19.7 km.

- **The 200 m brings back no doubling and does not eat the tolerance.** Every length but the
  review's two is what it was without it. None of these lines was helped by it either: the 136 m way did
  not come up again, and what it does for a crossing is shown by the tests.
- **With `--tolerance-pct 0`, where every way for a hard flag has to pay**, eight of the lines ended
  as long as under the first form. One round in Phoenix went to a way of a few metres that the first
  form refused, and the first form used it on a prohibited road and left 350 m less flagged.
- **What was not said is now said** on `ozarks-eminence-north-east`: half the highway was mended, and
  a way 9.0 km longer would have cleared the rest.
- **A 21 km loop at San Mateo with a target of 19 to 21 km** had two ways, of 21,008 and 21,038 m, for
  the hostile road left at km 0.8. The sheet names them. Seven other stretches that "had no other" had one.

A line that keeps check 8 failed says so under Verification, as before.

## Revisit when

Runners take the long way from "What was tried" more often than they leave it.
