# 0068 — A target distance is reached by choosing points, not by drawing

Status: **accepted**, M34, 2026-12-24.

## Context

Scope §6.1 takes a target distance or an acceptable range, and its first sentence of all is
about loops of 20-100 km. Until now `--target-km` was checked after the fact by `gpx_verify`
and nothing used it: a loop from one start point could not be asked for at all, because a
router joins points and one point joins to itself with a line of no length.

## What was measured

GraphHopper has an algorithm for this, `round_trip`. Asked for 30 km from the Nelson-Atkins on
the kcmetro graph with six seeds, it answered 22.1 to 27.7 km, and one of the six took 39.6 s.
A seed is also a random choice that would have to be recorded to replay a plan, and the
algorithm is one engine's: `core/routing` is the only place that may know which engine it is.

Points through plain `/route` answer in about 0.1 s each. On the same graph:

| asked for | got | router calls | seconds |
|---|---|---|---|
| 20 km loop, 10% | 18.6 km | up to 32 | under 9 |
| 30 km loop, 10% | 28.0 km | 32 | 8.7 |
| 50 km loop, 5% | 49.5 km | up to 32 | under 9 |
| 25 km between two points 3 km apart | 23.7 km | | |

## Decision

`core/routing/shape.py` chooses places to pass and the router draws through them.

- **A loop** is a circle through the start: three points on it are passed, in eight
  directions, each resized up to three times until the line is inside the tolerance.
- **A point-to-point that should be longer** bulges on its longest leg, to either side. The
  runner's own points are always passed, in their order.
- **A point at the end of a cul-de-sac is moved to its mouth**, because a shaping point is a
  place on a map and not somewhere to visit.
- **One shape is kept**: inside the tolerance first, then the least line run twice or beside
  LTS 3 and 4. The loop of §8.1 improves it from there, and a detour that would take the line
  off its length is out before anything scores it.
- **What cannot be met is said.** A target shorter than the shortest way there, or one nothing
  reached, is a line in the manifest's degradation with the length that was found.

The scope's rule holds: nothing here is geometry, and every metre is the router's.

The points are kept as `PlanRequest.shape_via`, apart from `via`. They are the planner's own:
an edit that redraws the whole line passes them so a 30 km loop stays one, and gives them up
if one can no longer be reached. The runner's points never give way.

## Consequences

A shaped plan spends up to about 50 of its 200 external calls before scoring starts. They are
router calls on this machine and cached like any other.

A ring is a crude shape for a town on a coast: directions over water fail and cost one call
each. Eight directions leave enough on land in the regions built so far.

## Revisit when

A runner wants the loop to go somewhere in particular. That is a via point, which already
works, or a scenery score, which is another scorer's business.

## Addendum, 2026-12-25: rings at 100 km

ADR 0090 changes how the search runs, and not what it is. A ring that would leave the graph is
pressed against its edge; sizes narrow between one too short and one too long; at most 60 lines
are asked for. Dead ends are cut out of a line instead of being drawn round. Where no single
ring is any good, two or three clean loops from the same start are run one after another. A
line that repeats more than a tenth of itself says so.

## Addendum, 2026-12-27: what shaping spends

"Up to about 50 of its 200 external calls" was not so at length: an 80 km loop of Boston spent 81, with the 19
requests that were asked again. They are no longer outside calls where the router is on this machine ([ADR 0154](0154-the-router-on-this-machine-is-no-outside-call.md)).
With a router elsewhere they are, and a long loop still has that much less for the rest.
