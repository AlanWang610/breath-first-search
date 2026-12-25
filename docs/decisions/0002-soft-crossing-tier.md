# 0002 — Soft crossings are arbitrated in the COMFORT tier

Status: accepted, 2026-09-09.

## Context

Scope 8.4 arbitrates lexicographically over three tiers — safety, physiological, comfort —
and lists what belongs in the first two. Crossings appear in the scope under 7.3 as a
measurement, but 8.4 never says which tier a crossing flag lands in. `crossings.py`
already splits them:

* a **hard** crossing — an unsignalized crossing of a road at or above the speed floor —
  is `Tier.SAFETY`, which 8.4 does cover;
* a **soft** crossing — signalized, or below the speed floor — was assigned
  `Tier.COMFORT` when the scorer was written, with no decision behind it.

M1.7 forces the question. A golden `expected.json` pins arbitration output, so leaving the
tier unsettled means the first golden route records an accident, and any later change to
the tier rewrites expectations for reasons unrelated to the change under review.

## Decision

**Soft crossings stay in `Tier.COMFORT`.**

The tiers are lexicographic, not weighted: a single flag in a higher tier beats *any*
amount of evidence in a lower one, regardless of severity. Promoting soft crossings to
SAFETY would therefore mean a route with one signalized crossing loses to a route with
dangerous heat exposure — the arbitration would never reach the physiological tier to
notice. That is not a defensible reading of scope 8.4, whose whole point is that the tiers
encode kinds of harm that are not commensurable.

The honest argument on the other side is that crossings are where pedestrians are actually
struck. But that argument is about the *density* of crossings along a route, not about any
one of them, and density is already what `stop_density.py` measures. A route where soft
crossings accumulate to something dangerous is a route the density scorer flags.

## Consequences

* `crossings.py` is unchanged; the tier it already assigns is now deliberate.
* Golden expectations may pin soft-crossing flags at COMFORT.
* Hard crossings keep their SAFETY tier, and the speed floor
  (`CROSSING_HARD_SPEED_KPH`) is the only lever that moves a crossing between the two.

## What would make us revisit

A density-triggered promotion — soft crossings above some crossings-per-km threshold
becoming a SAFETY flag in aggregate — is the one extension that would not break the
lexicographic argument, because it would flag the accumulation rather than the individual
crossing. If the eval set in M6 shows runners rejecting routes that this arbitration
accepts, and the rejections cluster on crossing-dense routes, build that. Do not simply
move the tier.

## Addendum, 2026-12-25: what counts as crossing a road

Scope 7.2 asks for the crossings "of roads above a class threshold" and does not say what is one
when the route also runs along the road. `crossings` left out every road any segment was matched
to. A route that ran a block of a primary was then not told of crossing it later, and nor was one
with a single point snapped to the primary at the junction, as `repair`, which matches each
point to the nearest way, often does. Check 8 passed over both.

**A route has crossed a road when it was on one side of it and is next on the other**
(`core/scorers/_roads.py`).

* On the road is neither side. Coming on from the left, following it and going off to the right
  is one crossing, placed where it goes off. Going off to the left again is none. A route that
  starts on a road has not crossed it by leaving.
* A road is its ways joined end to end, so a change of way id in mid-block changes nothing. The
  two carriageways of one are two roads. Passing the end of a road crosses its mouth. A road
  that ends on another at the very place that other is crossed, as a second carriageway does where
  the median begins, is not a second crossing: it is one, as bad as the worse of the two.
* A road followed can be crossed at any signal along the stretch, and counts as signalized when
  there is one. Which side of the street to run on is not something the plan can tell a runner,
  so this is the hopeful reading; the other is a hard flag on every arterial with a signal at the
  first corner and none at the last.
* A road split into two ways at a junction is crossed once there. It used to be counted twice.

On 26 round trips drawn by the router (276 km, seeds in the result of task 50) this found 360
crossings where there had been 328: 66 new and 34 gone. Matched by nearest way, as `repair`
does, it found 369 where there had been 307. On those lines redrawn with the drift of a
recording the old rule missed 185 of the 360, and this one 20.

What it can still get wrong: a line that wanders over the centre of a road it was not matched to
is counted each time. A road that bends back on itself inside 40 m is two roads, so a route that
follows it round such a bend and goes off to the other side is not counted. A point on the ground
matched to a viaduct over it is taken to be on the viaduct.
