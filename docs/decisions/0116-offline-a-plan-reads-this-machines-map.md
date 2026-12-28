# 0116 — Offline, a plan reads this machine's map and says what it lacks

Status: **accepted**, 2026-12-25. Amended by
[ADR 0145](0145-the-answers-of-a-plan-are-kept-by-default-and-no-env-file-is-read.md): no `--cache` is
needed, and a plan that used an answer nobody may keep is refused. Amends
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
flags. If any is another, no plan is written.
A cache filled before this record was kept is refused as well: the plan could be made with a warning
that it may differ, but what a runner wants of a replay is the line they have, and nothing would
say whether this was it.

A line of the runner's own (`repair`) that was not improved with this cache is scored as given, and
the sheet says so. No line is drawn for it that nobody has seen.

**A plan made offline says so first**, before closed ground, on every surface, with when its oldest
and newest answers were given. Each coverage line that rests on a dated answer carries the date.

Measured: 30 km, 48 km and 8 km in San Francisco, planned online and then again offline at once. The
GPX was the same byte for byte, and the sheets differed in the plan's id, the dates and the time spent.

## Second addendum, 2026-12-26: what the plan read, and not only how it came out

A reviewer found two replays that ended with exit 0 and were not the plan, and several that said
less than they knew.

**The record names each answer the plan read**, by a short hash of the question and one of the answer
as it is stored. An answer with another hash was renewed by a later plan, and the replay fails and
names it, for which day. Before, only the line, the start and three counts were compared: a forecast
8 C warmer left all of them as they were and put its own heat on the sheet. An answer the record does
not name was asked for later and is not used. This is about 35 bytes for each answer.

**A line of the runner's own is scored as given only where nothing was drawn for it.** With another
request, another profile or no record, `repair --offline` gave the line back as it came, said that
nobody had improved it, and exited 0, when this cache held the better one. It now fails as `plan`
does. A cache with a router's lines in it and no note of what they were for cannot say, and counts as
drawn.

**Live alerts and predictions are in the replay**, with their date. They were never read offline, so a
stop closed that evening was open in the replay and the ways out of the run went by it, which moved
the line. A plan now has one live moment, taken at its first question, where it had asked each feed
again for every minute it took: 75 requests for a 12 km loop in Boston and not 106. Offline with no
plan to follow, no feed is read, and a coverage line of its own says so (`transit_live`, not checked).

**So are the pages a plan searched for** (ADR 0080): which were found, what was read off them, and why
one was not. This takes no model and no key.

**A plan that failed is followed too**: no route, the router down or the calls spent end offline with
the same words and the same exit code. A failure is never kept over a plan.

**A partial refresh does not make the rest new.** What it brings along keeps the date it was answered,
the result carries it as well as the manifest, and the first warning says which parts are old, online
too. "It has no answer about closures, weather or alerts" is said only where none is held.

**Two runs of one plan could differ with nothing changed.** The database returns rows in no fixed order,
and a crossing between carriageways of two names was called by whichever came first. Rows are now
sorted by their way or their shape as they are read, live too.

## Third addendum, 2026-12-26: which map it was made from

The record named the answers of the services and not the map. With every other shop of the region
gone, a replay in Portland had the same line, start and turns, and six places to drink fewer on
its sheet, with exit 0.

**The record names each layer the plan read, and which load of it.** A replay compares them before its
first question and again at its end. One that is not the same ends it with exit 5 and is named:
`parks was loaded again since`, `transit_stops (gtfs_c-tran) was loaded again since`. So is one that
was not here then, or is not here now. A load of another region, or of a layer the plan never
read, changes nothing. A record from before this is refused as one of another version.

**The load, and not a vintage or a hash of what was read.**

| | why not, or why |
|---|---|
| vintage | a second load of PAD-US is `padus-4.1` again |
| `loaded_at` | it is the day a kept file was fetched, so loading that file again can leave it as it was |
| hash of each query's rows | 1.6 s on a 48 km plan (469 queries, 398,000 rows), over the second it was allowed. An honest replay also asks fewer queries: skylines kept from the first plan answer some |
| **the vintage row's own version (`xmin`)** | every loader writes the row again in the commit that ends the load, with whatever it says. Every database has it, so none has to be loaded again |

What is joined to a layer as it is read counts as part of it: traffic counts and surveyed speeds for the
ways. A timetable is the feeds of the region's stops, each with its own load. A terrain, canopy or
layer file is known by its size and the time it was written, since terrain is too large to read.

What this refuses and need not: the same data loaded twice, and a database restored from a dump.
Boundaries and cell coverage are loaded by the whole state, and Kansas City and the Ozarks both read
Missouri's. A load of them by any region therefore counts for every region. That refuses more than it
must, and they are loaded about once a year. The boundaries of all levels and states are now committed
at once, with their row: they were committed one by one, so a load that failed on its last download
had changed names on the sheet and no row said so.
What it does not see: a load of another region whose OSM box, parks or streams overlap this one's. The
boxes of the six do not.
A database that went away during one of the two plans, and not the other, is refused too.

**What a service says of its own sending is no part of its answer**: how long Open-Meteo took, the
moment PurpleAir answered, and the date a work zone feed puts on itself. Arizona's, Maricopa's and
Missouri's are of the second of the request, so every one of them asked again had been "renewed".
A real time of issue counts, and so does a feed's date once it is a fortnight old, which is when its
closures are no longer checked.

**One check of a replay differs from the first plan's by design.** An answer of NWS clears a run for half
an hour (ADR 0110). In a replay made later the check for flood and fire-weather warnings is `skipped`
where it had passed: a warning issued since would not be in it. The sheet said that NWS had not answered
again, when nobody had asked. It now says that nobody was asked, and when the answer is from.

**The shade is said to be cast from what it was cast from then.** Footprints with no height are
counted by tile, and the tiles depend on which skylines the machine had already kept.
