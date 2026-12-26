# 0128 — A way round that gains nothing is not taken

Status: **accepted**, 2026-12-26. Amends [ADR
0070](0070-one-way-into-a-plan-and-a-loop-that-moves-only-what-is-wrong.md) (what a round takes) and
[ADR 0097](0097-a-way-round-costs-no-more-than-the-road-it-leaves.md) (what a way round may cost).

## Context

An 82 km loop in Kansas City was rerouted twice for 261 and 262 m more. The sheet said of the first
"no scorer differs", and of the second that the line it left had the shorter time without water. Two
of the plan's five rounds went to that, and the runner ran half a kilometre for it.

A flag weighs by where it is along the run, as a share of the whole (scope 8.2). Metres added near
the finish make the run longer, so every flag before them sits at a smaller share of it and weighs
less. Nothing about those flags has changed. The two ways won by 0.015 and 0.005 of weight, on the
safety tier, which comes before everything the scorers did say of them. The same in reverse: near
the start a longer way loses by it.

## Decision

**A way is taken for something measured on it, never for coming out ahead alone.** One of three
things (`gains`, in `arbitrate.py`):

1. *It scores better, and a scorer says so.* The first tier that tells the two lines apart decides,
   and in that tier the way has a flag fewer or a milder one, or less ground under a hard flag. A
   tier in which nobody tells them apart never wins it for the way. The drift in one can still lose
   it, since the weights are compared as well (last section). "Tells apart" is what the sheet has
   words for: a flag, or 0.005 of severity.
2. *It spares dangerous road, for no more metres than that road is long.* This is the reverse of the
   drift: near the start a longer way makes every flag after it weigh more, and it loses. Two runs in
   the Ozarks kept 219 m of hard-flagged highway for that, where the way round added 99 m. So where
   the flags of the deciding tier are the same, the metres under its hard ones decide, whatever the
   tiers below it say.
3. *Its length is better, and nothing is against it.* With a distance asked for, the better length is
   the nearer to it, but a run already within the tolerance of it is only made shorter, never longer;
   without one, the shorter, down to the first line drawn less the tolerance.
   Against it is a flag more or a worse one in any tier, more ground under hard flags, or a scorer
   that answered for one line alone. A runner's own line is not moved for its length, unless it is
   off the distance they asked for.

Lengths, and metres of dangerous road, within 50 m of each other are the same (`ALIKE_M`, which the
loop already used for that).

**A run at its distance stays there.** Until now a shorter way was taken as long as the run stayed
inside the tolerance, so a run exactly at its distance was moved off it for nothing.

**Of several ways that gain, the best is the same one whatever order the router gave them in.** They
were ranked by weight, so the drift chose between them: of two that no scorer told apart, one
119 m longer was taken. "Not told apart" does not carry over from one pair to the next, so they are
not compared pair by pair down a list (`best_of`). Tier by tier, those go out that

- have a hard flag more than the fewest;
- have another way beside them that is better by every scorer that tells the two apart;
- are told apart from the lightest;
- run on dangerous road that another spares for no more metres than it is long.

The best length of what is left wins. Three ways can each beat the next in a ring, the first by its
road and the others by their lengths. Dangerous road is asked about before length, so that settles
it.

**Ground under hard flags is said.** A flag is one, be it about 200 m of a dangerous road or 34. On
80 km out of Kansas City a way 1.2 km longer took 165 m of such road off the run under the same
number of flags. "What was tried" says "+165 m of hard-flagged ground" for the line it left, and so
do the close calls, the web map and `longrun alternatives`. The metres are those of the tier that
decided, they come first, and they are said whenever that tier's count of hard flags did not move.
Tiers are not added together: 300 m of highway less and 280 m of hot road more are not 20 m less.

**A line that was left always has a reason beside it.** Where its scores give none, the entry says
what did: "the same flags, and longer", "the same flags, and further from the distance asked for",
"it fails the check this was for", or "what you said after earlier runs settled it".

**A flag that only changed its place is no reason.** The same hard flag near the start weighs less
than near the finish, so scope 8.2 prefers the first line. Between two ways round one stretch that is
a matter of some hundred metres, and it cannot be told from the drift. Neither is taken for it.

**The rounds and the round after check 8 fails use the same two functions.** After check 8 the first
way that was better used to be taken; now all are scored and the best one is. A line that cannot be
followed (a gap, shut ground) is still mended by the first way that mends it, whatever its scores.

**`longrun alternatives` uses the first two of the three.** It marks a line as the better one for its
scores or for the dangerous road it spares. It does not for its length alone: the runner asked to
see other lines, both lengths are printed, and "scores better" would not be true.

What was not taken is an attempt like any other: "kept the line; no alternative scored better", with
the way and its metres.

On an out-and-back moved one way only, the new line still passes every point of the old one, and the
entry said "rerouted" with nothing beside it. It now shows the way home that was left.

## What was measured

Six plans of 48 to 99 km, old rule and new, side by side. Without a clock 74 ways round were scored.
The two rules differ on two, both on the Kansas City loop. The other five plans are the same line
byte for byte, with a clock and without.

| Kansas City loop | length, km | hostile road, m | dangerous crossings | passes |
|---|---|---|---|---|
| first line | 76.25 | 1441 | 3 | |
| after 5 passes, old / new | 77.33 / 76.81 | 1368 / 1356 | 3 / 3 | |
| after 7 passes, old / new | 82.13 / 81.61 | 314 / 301 | 3 / 3 | |
| end, old / new | 82.13 / 81.61 | 314 / 301 | 3 / 3 | 19 / 13 |
| end within 180 s, old / new | 82.13 / 81.61 | 314 / 301 | 3 / 3 | 14 / 13 |

So the run is 0.52 km shorter for the same result, and nothing more is mended. A way has to be
scored before it is known to gain nothing, so the pass is spent all the same; what is freed is one
of the five rounds. The stretches after it were tried already, in the same order, and no way round
the three crossings is better. A stretch kept counts towards the six that end the search, so that
came three tries sooner: those were for stops.

Of 21 lines handed in to be repaired (`tests/bench/lines`, all but the one in Boston), three differ.
`kcmetro-raytown-independence` comes back at 12.61 km where it was 12.94: the first way, 698 m
longer and with a soft hazard more, is no longer taken, and the round goes to one that takes two of
those and two stops off. The two Ozarks lines above are 99 m longer with 220 m less highway: 1414 to
1194 m, and 2885 to 2666.

With ADR 0127's stops and joined pieces beside it these came out at other lengths, Raytown at 12.3
km: ADR 0097's table is of the two together.

The golden `kc-long-loop` had taken a way 31 m longer with no scorer telling it apart, in its second
round. That round now looks at the next stretch. On the merged branch the same request is rerouted
once, so the golden asks for a kilometre more, where it is rerouted in both rounds (its README).

### The choice among several ways, and by length

The same six plans, a Kansas City point to point and the 21 lines, with the rule as it was before
"the best is the same one" and "a run at its distance stays there", and after. Without a clock. Four
of the six plans and 17 of the 21 lines are the same line.

| | length, km, old / new | what else moved |
|---|---|---|
| Kansas City point to point | 41.57 / 41.42 | nothing |
| Kansas City loop | 81.61 / 81.66 | 1 soft crossing and 1 hostile road less, 2 hazards more |
| Portland, 100 km | 101.41 / 101.41 | 7 stops less |
| `kcmetro-leawood-midtown` | 12.66 / 12.45 | 15 stops less, 50 m of dangerous road more |
| `kcmetro-north-out-back` | 18.75 / 18.21 | 2 soft crossings and 3 hazards less, 6 soft hostile roads more; 8.6 km run back where it was 3.7 |
| `phoenix-camelback` | 11.46 / 11.48 | 15 stops less, 9 soft closures more |
| `phoenix-tempe-out-back` | 14.90 / 14.90 | 124 m less dangerous road |

*Within the tolerance no metres are added for metres.* The Kansas City loop was asked to be 76 to 84
km, which is kept as 80 and 5%. Its first line is 76.25, so with "the nearer to 80" alone it took the
261 m of the first paragraph again, for a round, and ended at 81.92 with the same roads and
crossings. Of eight loops of 20 to 80 km in five regions, drawn with and without this condition, the
other seven are the same line.

One of these is not better.

*Leawood keeps 50 m of a trunk road.* Of two ways with the same dangerous road the first round used
to take the longer, which has 6 stops more. The one it takes now joins the line 2.5 m inside that
road's segment. Ground a round has drawn is locked, by whole segments, so no later round may ask
about it.

## What was not done

**The weights themselves are as they were.** Ground both lines share could be given one weight on
both, by its place on the line as it stands. It would also have left the way with 165 m less
dangerous road, which comes out ahead by its metres as things are, and it would move every
comparison a little, those that are right as well.

## What would make us revisit it

A way that is better in comfort and loses on the safety tier by the same drift, because it is longer
and has flags after it. It was seen once in 74, for 0.67 of severity in stops and 170 m, and in
Leawood.
