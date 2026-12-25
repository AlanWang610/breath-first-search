# 0116 — Offline, a plan reads this machine's map and says what it lacks

Status: **accepted**, 2026-12-25. Amends
[ADR 0090](0090-a-long-plan-reads-the-map-it-is-on-and-stays-inside-its-clock.md) and
[ADR 0017](0017-router-responses-are-metered-and-cached-by-graph.md).

## Context

`--cache` keeps every outside answer, so the same command with `--offline` should make the same plan.
It never did for an ordinary plan. It exited 5 with `offline cache miss:
graphhopper.route(args=bf2f5dfdd47d)`.

Offline had been taken to mean "a replay of a recording", which must not depend on what a machine
has loaded. So the region database was not opened. The router's answers are filed under the graph
they were drawn on, the graph's name is in that database, and with no name no answer was found.

## Decision

**Only a directory of recorded layers is a replay.** Offline without one reads what is on this
machine: the region database, the staged terrain, the kept skylines. None of them is an outside
call. The goldens all have recorded layers and still open nothing.

**A plan made again follows what the first one did, or fails.** Superseded the first answer to this
on the same day; see the addendum.

**Where the line itself is missing, the message says why**, as one of three things: this start was
never planned with this cache; it was, on another build of the map; or it was, with a different
request. For the second to be told, a plan leaves in its cache a note of the map it was drawn on.
Weather that was not recorded says whether nobody had it or nobody asked.

## What was measured

A 28.0 km loop in Kansas City for 27 December, planned with 56 calls and then again from its cache
with `--offline`: no request to any host, exit 0, the same GPX byte for byte, the same start, 165
turns, the same 3 stretches tried and the same warnings. `refresh --offline` of that plan makes
no request either, and re-scores 15 scorers. Before, it had no map to score.

## Consequences

* A copy of the cache on another machine replays only where that machine has the same region build.
* An alert's answer clears a run for half an hour, offline too (ADR 0110). A plan made again later
  says of NWS that its last word is too old, where the first plan had an all-clear.

## Addendum, the same day: the plan is followed

The first version let the looking end where the cache did. A 30 km loop in Portland and a 48 km one
in San Francisco had run out of time online. Offline nothing took any time, so the clock allowed
more. Both came back as another line (45.37 km as 44.77 km) with no turn list and exit 0. The
answers do not hold what the plan decided for want of time or calls, nor what it was refused.

**So a plan keeps that beside its answers**, in one row of the cache (`longrun.plan`), under a hash of
the request and of the map: how many more candidates there was time for, each time it was asked;
which scorers were cut off; how finely the shade was cast and where it was not; which questions were
refused, and how. The same request offline takes each decision and meets each refusal again
(`core.data.replay`). It has no clock of its own.

**It fails, with exit 5, where that cannot be done.** An answer that is gone is named. What comes out
is compared with what came out then: the line, the start, the turns, the stretches tried and the hard
flags. If any is another, no plan is written. That happens when a later plan has renewed a forecast.
A cache filled before this record was kept is refused as well: the plan could be made with a warning
that it may differ, but what a runner wants of a replay is the line they have, and nothing would
say whether this was it.

A line of the runner's own (`repair`) that was not improved with this cache is scored as given, and
the sheet says so. No line is drawn for it that nobody has seen.

**A plan made offline says so first**, before closed ground, on every surface, with when its oldest
and newest answers were given. Each coverage line that rests on a dated answer carries the date.

Measured: 30 km, 48 km and 8 km in San Francisco, planned online and then again offline at once. The
GPX was the same byte for byte, and the sheets differed in the plan's id, the dates and the time spent.
