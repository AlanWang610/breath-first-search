# 0132 — A weight is how much a flag counts between two lines

Status: **accepted**, 2026-12-26. Scope 6.3 and 8.4. Amends
[ADR 0128](0128-a-way-round-that-gains-nothing-is-not-taken.md) (what tells two lines apart) and
[ADR 0069](0069-the-planner-takes-an-hour-from-the-window-and-says-why.md) (how an hour is chosen).

## Context

Scope 8.4 compares two lines, within a tier, by "severity x w(d) x profile weight", and 6.3 gives every
entry of the profile a `weight`. The third factor was not there. `weight` was read for `surface` alone,
by the router and by the surface scorer. `longrun profile set stops_tolerance 2 --weight 1` was taken,
saved as "weight +1" and changed nothing, and so were the same from a tool and over HTTP.

## Decision

**A soft flag's part in a comparison is multiplied by `1 + weight` of the entry it answers to**, as the
router's surface term is. At 0, which is what every entry ships with, nothing changes and no recorded
plan moves. At 1 the flag counts double, at -1 not at all. The alternative, a plain `severity x weight`,
would make the shipped 0 mean "ignore all of it".

`core/plan/weighting.py` has the table (`ANSWERS_TO`), by scorer *and* reason:

| Entry | Flags |
|---|---|
| `traffic_tolerance` | roads above it that are not at the hard level |
| `stops_tolerance` | more stops per km than it |
| `grade` | climbs and descents past the limits |
| `darkness_tolerance` | unlit ground in the dark |
| `toilet_gap_max_min` | gaps past it |
| `water_gap_max_min`, `carry_capacity_ml` | dry stretches past them, short of the hard limit |

**No strength is counted twice.** Left out are the flags whose severity is times the runner's strength
already: `surface` (the weight itself), `sun` (`cool` and `hot`), `scenery_vs_directness`, and of
`grade` the flags for hills (`hills`). A place note has the severity the runner gave it, and is not about
the traffic tolerance though the same scorer raises it.

**Only up, where it is about safety.** A hard flag is never touched. A soft one in the safety or
physiological tier counts for more and never for less: a floor is raised and not lowered (6.3). In a file
kept by hand a lower weight there is read as 0. The tiers come first as before, so no weight on a comfort
outranks anything above it.

**A weight that nothing would read is refused with the reason**, and so is one below 0 on water. `sun`,
`scenery_vs_directness` and `detour_tolerance_pct` take none. Being accepted and ignored was the fault.

**Where it holds.** The result of a scorer carries the settings it was judged by (`judged_by`), the
weight among them, so whatever ranks or compares results has it at hand: which stretch the loop works
on next, which way it takes, whether a choice was close, "Find other ways" and the order of what is left
on the sheet. A changed weight makes the scorer due again in a refresh, as a changed value does.

* `arbitrate` also asks, scorer by scorer, whether anything measured tells two lines apart (ADR 0128).
  It asks it of the flags as they count. Otherwise a line with two stops fewer, for a runner whose stops
  count for nothing, could be taken for the metres it adds.
* A flag that counts for nothing gets no round of its own. It is still listed, last in its tier, since
  what is left is always listed (8.4).
* A start hour is chosen by minutes of darkness and not by flags. Those minutes are multiplied the same
  way. The hours are compared one measure after another, so there a weight decides whether a few minutes
  are worth noticing, and at -1 whether any are.

What the sheet says of a line is what was measured: severities and counts are not multiplied in it.
`longrun profile show`, and the `profile` tool, say what the weight of each entry does.

**On the page** (2026-12-26, first coverage round) a surface has "how strongly" beside it, since "dirt" is
half said without it, and not for "mixed", which nothing weighs. The other seven are behind one box, "Set how
much each one counts": few runners want them, and seven more numbers in the list would hide the values. One
that is not 0 is shown with the box shut, or a weight set from a shell would be used and not seen. The three
that take none have no field. For one run it is `<entry>.weight`, as `--set` has it.

## What would make us revisit it

A fit of position or profile weights to a runner's own answers. `longrun tune` fits the router's six
multipliers and neither of these.
