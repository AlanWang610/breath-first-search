# 0111 — A signal to cross at is on the road it is named for

Status: **accepted**, 2026-12-25.

## Context

A route that follows a road and leaves it on the other side counts as crossing at a signal only when
the plan names one: "cross Main Street at the signal at km 4.20". Any signal within 30 m of the
route on that stretch was taken. Blocks can be shorter than that, and a dual carriageway wider. On
random lines from the car router, the signal named was not on the road named for 10 of 76 in Kansas
City, 9 of 37 in San Francisco and 7 of 53 in Phoenix. One sent the runner to Troost Avenue to cross
Gillham Road, a block away, and the crossing's flag was cleared for it.

## Decision

A signal counts for a followed road only when it is within 2 m (`ON_ROAD_M`) of a way of that road.
OSM puts a signal at a point of the way it stops, so it is on the line but for rounding. The road is
called what it is called where the signal stands, since a road can change its name on the way.
Without such a signal the crossing is flagged.

## Consequences

* On the same lines none of the 166 is on another road, and the number of crossings flagged did not
  change: each stretch had a signal of its own close by.
* A crossing in one place is as it was: any signal within 30 m. It names no signal, and at a junction
  the one that stops the crossed road is often mapped on the other street.
