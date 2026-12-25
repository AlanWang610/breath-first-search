# 0097 — A way round costs no more than the road it leaves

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

## Decision

**A supplied line says how far the runner means to run.** So does the first line drawn between two
points. Up to the request's `distance_tolerance_pct` over it, a hard flag is left by whatever way
scores better, as before.

**Past that, a way round takes off at least as many metres of hard-flagged ground as it adds.**
Metres are compared with the line as it stands, in the tier of the flag. One that does not pay is
scored, kept under "What was tried" and on the map as a dashed line, and not taken. A runner who
wants it chooses it there, or gives a larger tolerance.

**Where the closed road leaves no way within the length, the router is asked once more with the road
dear.** At twice its length, which is the same rate: the router then pays a metre to leave a metre.
This is asked for one detour and is not the costing of the plan, which stays neutral (ADR 0021).

**Ground nobody can run on is gone round however far it is**: a closure, a prohibited way, a check
that failed. There is nothing to weigh.

**A target distance is still a constraint**, and nothing here loosens it.

**Both are said** in the warnings, and on the terminal: that the run got longer, from what and for
what; and that a safer way was not taken for its length, where, and that the ground is still there.

## What was measured

Eleven supplied lines in three regions, 2026-12-25, with the live routers and every scorer:

| Line | Supplied | Before: km, hard flags | After: km, hard flags |
|---|---|---|---|
| Eminence, out and back on MO 19 | 9.9 km, 32 | 21.0, 18 | 12.6, 10 |
| Eminence to the north-east | 9.3 km, 20 | 19.7, 2 | 10.7, 8 |
| Winona | 8.3 km, 0 | 8.3, 0 | 8.3, 0 |
| Eminence, south loop | 15.2 km, 0 | 15.2, 0 | 15.2, 0 |
| Alley Spring to MO 19 | 12.5 km, 14 | 12.9, 13 | 13.9, 2 |
| Leawood to midtown | 12.0 km, 15 | 12.9, 8 | 13.2, 2 |
| Raytown to Independence | 11.6 km, 1 | 12.3, 1 | 12.3, 1 |
| North Kansas City, out and back | 17.7 km, 98 | 19.6, 89 | 20.5, 67 |
| Phoenix to Camelback | 10.7 km, 56 | 12.1, 39 | 11.2, 43 |
| Tempe, out and back | 12.7 km, 8 | 13.8, 2 | 12.8, 1 |
| North Phoenix | 11.9 km, 15 | 14.1, 12 | 12.0, 8 |

Two lines keep more hard flags than before: the second, which was twice as long for it, and the one to
Camelback, which used its five rounds on shorter detours.

## Revisit when

Runners take the long way from "What was tried" more often than they leave it.
