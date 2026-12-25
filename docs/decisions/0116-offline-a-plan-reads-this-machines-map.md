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

**The looking for ways round ends where the cache does.** Rounds go on for as long as there is time,
so a replay on a faster day looks further than the plan that filled the cache. That is the end of the
looking and not a failure: the line stands, and the sheet says "offline, and the plan this
cache was filled by looked no further".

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
* A replay may stop earlier than the plan did if the machine is slower.
