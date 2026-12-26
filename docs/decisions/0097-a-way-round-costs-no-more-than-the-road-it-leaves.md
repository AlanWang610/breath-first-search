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
so flagged ground less than 200 m apart is one place (`ONE_PLACE_M`), be it both halves of a divided
road, a crossing and the lane beside it, or one hazard after another. That is as far apart as a place
is worth: at 50 m, forty-one flagged stretches of 20 m along 2.9 km of road let 9.0 km become 16.9.
Two places that become one pay less the metres they grew by. A crossing passed twice is two. In San Jose the crossing
and the two stretches are one junction, 57 m of road, so the way of 136 m is worth it and the one of
289 m is not. The comparison is with the line as it stands, in the tier of the flag. A way that does not pay is
scored, kept under "What was tried" and on the map as a dashed line, and not taken. A runner who
wants it chooses it there, or gives a larger tolerance.

**Where the closed road leaves no way within the length, the router is asked once more with the road
dear.** At twice its length, which is the same rate: the router then pays a metre to leave a metre.
This is asked for one detour and is not the costing of the plan, which stays neutral (ADR 0021).

**Ground nobody can run on is gone round however far it is**: a closure, a prohibited way, a line
that leaves the network or jumps a gap. There is nothing to weigh. It is also gone round first. Every
hard flag has the same severity, and the later in the run used to be tried first, so the five rounds
for a line in Phoenix went to slivers of a wide road and it kept 3.4 km of motorway.
Three more things had kept it there, and all three are gone:

- **Closing a motorway closed every way off it.** The detour area takes in the streets beside a road
  and the bridges over it. A prohibited way is now first asked round with nothing closed, since the
  graph has no walking on it, and with the area closed after that.
- **A stretch was cut at 3 km**, so the router was asked for a way from the middle of a motorway. Shut
  ground is left all at once, over pieces of up to 200 m between two parts of it.
- **The way off it crossed a main road**, which failed check 8, and a way that newly fails a check was
  refused. A dangerous crossing no longer rules out a way off ground nobody can run on. It is flagged.

A review found four more ways to be left on it, or to be hurt by leaving it:

- **A way that takes off closed ground is not weighed, whichever flag it was asked for.** A road on San
  Bruno Mountain is closed to walkers and has fast traffic. The way off it was found under the traffic,
  so it was weighed as traffic, and 1.7 km of the road stayed "because of its length". Taking off is a
  place fewer, or most of the metres.
- **A timetable with no answer for the way does not rule it out** (ADR 0090). One stop with a
  calendar that began in January was enough to refuse it.
- **Pieces are joined into one run only while two thirds of it is shut.** A private piece in every block
  joined 1 km of closed ground into 10 km of the runner's line. Where no way was found round the
  pieces one by one they are asked about once more, joined: an estate may only have a way round all of it.
- **Closed ground that cannot be left does not use up the search.** A run of it says nothing of a
  dangerous road between two parts of it, which is still asked about, and after ten tries that led
  nowhere every other flag goes first.

**What is still shut on the final line is the first thing said**: "DO NOT RUN THIS LINE AS IT IS", with
the place and why. It is above the distance on both sheets, above the map on the web page, first among
the warnings whoever adds one, and in the terminal of every command that scores a line: `refresh` is
what is run on the day. A closure kept from an earlier pass says as of when.

**A private way of 200 m or less at the very start or finish is said more mildly**: "This run starts with
35 m on a private way. That is fine if it is yours". It is still a hard flag and check 5 still fails. But
a runner with a drive had DO NOT RUN on every run from home, and would learn to look past it.

**A sliver of closed ground is closed ground.** A way that leaves the last of it is taken at any
length, and the sheet says that the run got longer and by how much.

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
else; and it is gone when the ground is. What a way goes round is read from the part of the line it
replaces: on ground run twice the other pass is still on the way, and hid it. The warning names the
pass the way goes round, and says where the run is on that ground again. That the run got longer, from what and for what, is said too, and so is
that it got shorter: 12.8 km in Portland, 7.7 of it motorway, came back as 6.8 without a word.

## What was measured

The lines are in `tests/bench/lines/`, and `tests/bench/supplied_lines.py` repairs them again. Run
2026-12-26 for the 28th with the live routers and every scorer, on the merge of everything up to ADR
0128. Eleven were traced along roads by car, two are a review's, each also with a point every 25 m,
one is a road run there and back, and six are ordinary city runs drawn on foot:

| Line | Length, km | Hard-flagged places | Prohibited, m | Run back, km |
|---|---|---|---|---|
| `bayarea-san-jose` | 7.7 → 8.3 (+9%) | 2 (357 m) → 2 (137 m) | 0 → 0 | 0.0 → 0.0 |
| `bayarea-san-jose-every-25m` | 7.5 → 8.2 (+9%) | 2 (358 m) → 2 (139 m) | 0 → 0 | 0.0 → 0.0 |
| `kcmetro-leawood-midtown` | 12.0 → 12.5 (+4%) | 4 (3194 m) → 1 (50 m) | 0 → 0 | 0.0 → 0.0 |
| `kcmetro-north-out-back` | 17.7 → 18.2 (+3%) | 2 (16079 m) → 4 (482 m) | 9500 → 0 | 4.7 → 8.6 |
| `kcmetro-raytown-independence` | 11.6 → 12.3 (+6%) | 2 (896 m) → 1 (4 m) | 0 → 0 | 0.0 → 0.0 |
| `ordinary-bayarea-golden-gate-park` | 5.3 → 5.3 (+0%) | 0 (0 m) → 0 (0 m) | 0 → 0 | 0.0 → 0.0 |
| `ordinary-bayarea-oakland-berkeley` | 5.5 → 5.9 (+7%) | 0 (0 m) → 0 (0 m) | 0 → 0 | 0.0 → 0.0 |
| `ordinary-boston-charles` | 4.8 → 5.1 (+7%) | 1 (4 m) → 1 (4 m) | 0 → 0 | 0.0 → 0.0 |
| `ordinary-kcmetro-plaza-waldo` | 5.9 → 6.3 (+7%) | 0 (0 m) → 0 (0 m) | 0 → 0 | 0.0 → 0.0 |
| `ordinary-pdxvan-springwater` | 5.0 → 5.1 (+2%) | 0 (0 m) → 0 (0 m) | 0 → 0 | 0.0 → 0.0 |
| `ordinary-phoenix-canal` | 10.9 → 11.8 (+9%) | 0 (0 m) → 0 (0 m) | 0 → 0 | 0.0 → 0.0 |
| `ozarks-alley-spring` | 12.5 → 13.9 (+11%) | 1 (2851 m) → 2 (127 m) | 0 → 0 | 0.0 → 0.0 |
| `ozarks-eminence-north-east` | 9.3 → 12.1 (+30%) | 1 (4167 m) → 2 (686 m) | 0 → 0 | 0.0 → 0.0 |
| `ozarks-eminence-north-east-and-back` | 18.6 → 21.4 (+15%) | 2 (8333 m) → 5 (2666 m) | 0 → 0 | 9.2 → 10.4 |
| `ozarks-eminence-south-loop` | 15.2 → 14.7 (-3%) | 0 (0 m) → 0 (0 m) | 0 → 0 | 7.5 → 7.3 |
| `ozarks-foot-north` | 9.5 → 9.5 (+0%) | 1 (4 m) → 1 (4 m) | 0 → 0 | 0.0 → 0.0 |
| `ozarks-foot-north-every-25m` | 9.4 → 9.4 (+0%) | 1 (4 m) → 1 (4 m) | 0 → 0 | 0.0 → 0.0 |
| `ozarks-highway-out-back` | 9.9 → 12.7 (+29%) | 2 (6866 m) → 5 (1202 m) | 0 → 0 | 4.9 → 6.1 |
| `ozarks-winona` | 8.3 → 8.3 (+0%) | 0 (0 m) → 0 (0 m) | 0 → 0 | 0.0 → 0.0 |
| `phoenix-camelback` | 10.7 → 11.5 (+7%) | 2 (9612 m) → 6 (197 m) | 4474 → 0 | 0.0 → 0.0 |
| `phoenix-north` | 11.9 → 16.5 (+39%) | 1 (11224 m) → 7 (1096 m) | 0 → 0 | 0.0 → 0.1 |
| `phoenix-tempe-out-back` | 12.7 → 14.9 (+17%) | 4 (7672 m) → 5 (3312 m) | 0 → 0 | 5.0 → 2.0 |

No line of this table stopped on the clock. `kcmetro-leawood-midtown` used to, and kept 241 to 1086
m by the load on the machine; it has 50 m left since pieces of a dangerous road are asked about
together (ADR 0127), and ADR 0128 says why those are. Where the number of places went up and the
metres down, one long place became a few short ones.

The clock still matters on a busy machine. At a load of 55 to 71 on 24 cores `phoenix-north` had
time for four ways round and not five, came back at 15.5 km with 3264 m, and said that the clock cut
the search short. `phoenix-tempe-out-back` had one way fewer to choose from in its last round, and
came back at 14.8 km with six places. The other 20 were as in the table, and so were these two with
no clock.

Before there was any rule, `ozarks-highway-out-back` came back as 21.0 km, `ozarks-eminence-north-east`
as 19.7 and `ozarks-foot-north` as 16.5.

- **No line is left on prohibited ground.** `phoenix-camelback` kept 3.4 km of motorway and
  `kcmetro-north-out-back` 3.8 km, whatever the rest of this record said about going round it.
- **The hard ground supplied is more than the first table here had**, because a road traced corner to
  corner was read as the path beside it: `phoenix-north` had 2.1 km and has 11.2. It is the true
  figure. `bayarea-san-jose` now has 357 m, and the same line with a point every 25 m has 358. The six
  lines drawn on foot have none that they did not have.
- **`phoenix-north` grows by 39%, `ozarks-eminence-north-east` by 30% and `ozarks-highway-out-back` by
  29%**, for 10.1, 3.5 and 5.7 km less of a road with a hard flag. That is the rule: no more metres than
  it takes off.
- **What is left for its length is said**, on ground run twice as well.
- **A 21 km loop at San Mateo with a target of 19 to 21 km** had two ways, of 21,008 and 21,038 m, for
  the hostile road left at km 0.8. The sheet names them. Seven other stretches that "had no other" had one.

A line that keeps check 8 failed says so under Verification, as before.

## Revisit when

Runners take the long way from "What was tried" more often than they leave it.
