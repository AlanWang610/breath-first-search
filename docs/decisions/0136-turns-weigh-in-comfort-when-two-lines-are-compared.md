# 0136 — Turns weigh in comfort when two lines are compared, and flag no ground

Status: **accepted**, 2026-12-26. Scope 8.4. Follows
[ADR 0128](0128-a-way-round-that-gains-nothing-is-not-taken.md) (what a way round is taken for).

## Context

Scope 8.4 lists comfort as "(surface, stops, shade, turns, scenery)". Four of the five had a scorer.
Nothing flagged or weighed turns, so a way round through a dozen corners was never the worse for them,
and nothing said so. The scope gives no threshold, and the profile (6.3) has no entry for turns.

## Decision

**A way is compared with the line by how many more turns it makes.** The difference goes into the comfort
sum, 0.05 for each turn past the first two, below every safety and physiological matter. It is the same in the rounds, in the round
after a failed check and in "Find other ways" (`score_candidate`, in `arbitrate.py`).

**No ground is flagged for turns.** The other form was a scorer with a soft flag where turns come thick.
City lines make 3 to 5 turns a km and the Ozarks one in two, so a limit low enough to tell two ways round
apart would flag most of every city, as stops did before ADR 0127, and nobody has said what they mind. A
flag also belongs to a place, and what is asked here is about a whole way. The cue sheet already tells a
runner where the turns are and which are hard to follow.

**A turn is counted from the line itself**: where it goes onto another OSM way and bends 35 degrees or
more, read over 3 m either side of the corner. Two within 25 m are one place to look, as on the cue
sheet. The router's own list would be better, but it is there for the finished line alone, and asking for
it takes up to 8 s for every way round on a long plan. This takes 0.1 ms a km.

**Fewer than three turns tell nothing apart.** Between 215 pairs of ways in six regions, the line's count
and the router's list, taken by the same 25 m, agree at 0.94:

| the line's count differs by | pairs | the list agrees | it has them level | it says the opposite |
|---|---|---|---|---|
| 1 or 2 | 70 | 67% | 14% | 19% |
| 3 or 4 | 41 | 88% | 12% | none |
| 5 or more | 85 | 100% | none | none |

A second person's sample of 105 pairs, against the header of the cue sheet, had the opposite in five and no
difference in three. So the number is an estimate, and is said as one.

**0.05 for each turn past those two.** Up to four turns more, with nothing else between two lines, is a
close call (under 0.15) and is said to be one. All of them together weigh 0.2 at most. A bad crossing
or a busy road the runner has not run weighs 0.4 and more, so not even between a way with many turns fewer and one with many more
do turns buy one. Counting them from
nothing keeps two ways that are one turn apart close to each other. With 0.15 at the third turn and nothing
at the second, a plan in San Francisco lost two of its close calls from the sheet. No weight for the place along the run (8.2): the number is a difference between two lines and not a
thing at a kilometre.

**Turns count on both lines or on neither.** They are read only where a router drew the line. A recording
wanders about the street, and with 3 m of noise it read as up to 70% more turns than it makes. Where one
of two lines has 50 m more of such ground than the other, turns say nothing of either. So a runner's own
GPX is not moved for turns in a repair, which is ADR 0070's rule as well: only what is wrong is moved. A
drawn line reads the same drawn, matched again or snapped to the map.

**It is said.** What was tried reads "about +7 turns", and so do a close call, `longrun edit alternatives`, the
MCP answer and the page. A model that writes the trade-off sentence is told the number.

## Consequences

* A way with the same flags and three turns fewer is a better one, and may be taken for that.
* A shorter way with three turns more is no longer taken for its length alone: something is against it.
* The ten recorded plans are the same.

Five live plans of 10 to 17 km, one each in Kansas City, San Francisco, Portland, Boston and Phoenix, were
drawn with the old rule and the new on one forecast. Each is the same line: a safety flag or a larger
comfort difference decided first. In Kansas City, San Francisco and Phoenix ways of 3 to 10 turns more were
passed over, before without a word of them, and now with it. In Portland `longrun edit alternatives` had two
ways of the same length at the same +0.03 in comfort, and now tells them apart: one has four turns more and
the other three.

## What was not done

* Turning about on the same street is not counted: a turn is read where the way changes.
* A turn that is hard to follow weighs no more than another. That it is one is known from names, which
  come with the router's list.
* No profile entry. One would need a scale somebody can answer to; a runner who minds turns has not said so.
* `longrun diff` compares flags and does not say turns: it reads two finished plans, each with its own cue
  sheet.

## What would make us revisit it

Ratings in which people take the way with more turns, or refuse one for them: 0.05 is a judgement, and
the only part of this that is not measured.
