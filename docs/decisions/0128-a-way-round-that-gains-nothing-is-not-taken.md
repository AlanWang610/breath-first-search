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

**A way is better only where something measured on it is.** It still has to come out ahead by the
tiers. The first tier that tells the two lines apart decides, and in that tier a scorer has to have
a flag fewer or a milder one, or there has to be less ground under a hard flag. A tier in which
nobody tells them apart decides nothing. "Tells apart" is what the sheet has words for: a flag, or
0.005 of severity.

**Ground under hard flags counts by the metre, and is said.** A flag is one, be it about 200 m of a
dangerous road or 34. On 80 km out of Kansas City a way 1.2 km longer took 165 m of such road off
the run under the same number of flags. It is taken as before, and "What was tried" now says it:
"+165 m of hard-flagged ground" for the line it left. The web map says it too, of that line: it had
only the flags, and "scores the same". From 50 m, which is what the loop already calls the same
(`ALIKE_M`).

**Less dangerous road is worth as many metres as it is long.** The reverse of the drift: near the
start a longer way makes every flag after it weigh more, and it loses. Two runs in the Ozarks kept
219 m of hard-flagged highway for that, where the way round added 99 m. So where the flags of a tier
are the same, a way with less ground under its hard ones is taken when it adds no more metres than
it takes off, whatever the tiers below it say.

**What nobody tells apart is chosen by its length.** A way more than 50 m shorter (`TRIFLE_M`) is
taken, while the run stays as long as it was asked to be: the target distance and its tolerance, or
the first line drawn less that tolerance. A runner's own line is not moved for it, because nothing
is wrong there.

**A run that is off the distance asked for is still brought nearer to it.** Metres in that direction
are something gained, and such a way is taken when it comes out ahead or when nobody tells the two
apart.

**The same rule wherever two lines are compared:** in the rounds, in the round after check 8 fails,
and where `longrun alternatives` marks a line as the better one.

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

## What was not done

**The weights themselves are as they were.** Ground both lines share could be given one weight on
both, by its place on the line as it stands. It would also have left the way with 165 m less
dangerous road, which comes out ahead by its metres as things are, and it would move every
comparison a little, those that are right as well.

## What would make us revisit it

A way that is better in comfort and loses on the safety tier by the same drift, because it is longer
and has flags after it. It was seen once in 74, for 0.67 of severity in stops and 170 m.
