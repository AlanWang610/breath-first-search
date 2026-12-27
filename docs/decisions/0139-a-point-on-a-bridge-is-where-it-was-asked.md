# 0139 — A point on a bridge or in a tunnel is where it was asked

Status: **accepted**, 2026-12-27. Scope 6.1, 6.4, 7.7 and 8.1 steps 6 and 9.

## Context

Every region's router is configured with `routing.snap_preventions_default: tunnel, bridge, ferry`. A
request that says nothing else has each of its points taken to the nearest way that is none of the three.

* A run to 37.8199, -122.4785, on the Golden Gate Bridge, ended 909 m past it. 4.1 km for 1.5.
* A way round that has to join the line on the Longfellow Bridge in Boston began 110 m from it. The planner
  throws away a way that misses its line, and the sheet said that the router had no other.
* A crew's drive to the same place on the Golden Gate Bridge ended 967 m from it.

The setting is there for a reason. The middle of the Broadway tunnel in San Francisco is 5 m, on the map,
from the street above it. Without the rule a run from that corner begins inside the tunnel. And the rule
is one for the whole request, not one for each point.

## Decision

**What a point is decides it.** `Pin` is a place cut from a line there already is: the ends of a way
round, of a way past water, of what mends a line that doubles back, and the points that hold a lock. It is
on the bridge if the line is. Every other point is a place somebody gave.

**The router is asked without the rule only where it moved a point far, and that is used only where it puts
the point back.** GraphHopper says where it took each point, so nothing new is asked for the rest.

| | asked again when moved more than | used when then within |
|---|---|---|
| a place somebody gave | 50 m | 15 m |
| a pin | 15 m | 15 m |
| a pin | 5 m | 1 m |

* 15 m, because a deck is wide: from the middle of the road to the walkway is up to 12 m on the bridges
  looked at, and one was 15.
* The last row is for a line this planner drew, which is on its way exactly. A supplied line is a few metres
  out, and on a street over a tunnel it can be nearer the tunnel.

**The place is asked about by itself first**, which takes 4 ms. A start in a park is as far from any way, and
a line of 80 km is not drawn twice to find out that there is no bridge. That answer is recorded once,
whatever lines go there. Then the line is asked for again, with the points that were not in question where
the first answer had them: so a start above a tunnel stays above it when the finish is on a bridge.

**A boat is still kept off, always, and a tunnel for a car.** Nobody meets a crew in one: of 105 places over
a car tunnel, 5 would have been driven to inside it.

Where the second answer cannot be had, the first stands. In the cache's key the field is there only where it
was sent, so every answer recorded before is still found.

No router's configuration changes and none has to be restarted.

## What it does

Real bridges over 60 m and tunnels over 30 m that can be run, in the Bay Area, Boston, Kansas City and
Portland, 27 December. "Off" is how far the router's point is from the one asked for.

| asked for | points | off before | off after |
|---|---|---|---|
| the middle of a bridge, as a pin | 180 | 148 over 15 m | 1 |
| the middle of a tunnel, as a pin | 150 | 66 over 15 m | 5 |
| the middle of a bridge, given | 180 | 50 over 50 m | 1 |
| the middle of a bridge, by car (some carry only a path) | 180 | 49 over 50 m | 14 |
| a street under a bridge, given | 70 | | 1 put on the bridge |
| a street over a tunnel, given | 69 | | none put in it |
| a mapped place within 40 m of a bridge | 555 | | 1 put on it |
| a mapped place within 40 m of a tunnel | 382 | | 1 put in it |

The three that were put on or in one had no other way within 50 m.

The commands that showed it: the run to the Golden Gate Bridge is 1.5 km and ends there. `repair
--avoid-name 'Cambridge Street' --rounds 1` left 977 m on that street and two dangerous crossings, with
"none was found"; it is now rerouted, and checks 8 and 13 pass.

## What it does not do

A given place on a bridge that is 15 to 50 m from the ground is still taken to the ground: 99 of the 180.
With 25 m in place of 50, 13 of the 937 mapped places would have been put on a bridge or in a tunnel and not 2.
Check 11 allows 150 m.

A place on a bridge or in a tunnel so far from anything else that the router finds nothing at all is still
refused. None of the points asked was one.

## Recordings

Three goldens hold a place that is far from any way, and were recorded again. `loop-bayarea` gained one
small question and `kc-long-loop` six, with every other answer the same and nothing in either plan moved.
The graph `ozarks-thin` was drawn on is gone, so all of its router answers are new: the line, flags and
checks are the same, and it now has the drives between meeting places.

## The rounds, and a failed check

`longrun plan --rounds 0` said in its help that it "scores the route once", and rerouted a stretch that
failed a check. The help is from before there was a step 9. Step 9 has no condition: "on failure, return to
step 6 with the failing segment". `MAX_VERIFY_ROUNDS` are extra rounds, the tests of them run with no
others, and the README of the golden `ozarks-thin` counts the way round it tried with `rounds: 0`. So the
behaviour is what is meant, and the help of both commands and both tools now says it. To have a line scored
and left alone there is `longrun repair --score-only`.
