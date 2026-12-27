# 0154 — The router on this machine is no outside call, and a live feed is one

Status: **accepted**, 2026-12-27. Amends [ADR 0017](0017-router-responses-are-metered-and-cached-by-graph.md) on what
a router call is charged to, [ADR
0131](0131-a-runner-who-will-wait-gets-a-longer-search-and-every-long-line-its-turns.md) on what grows with
`--minutes`, and [ADR 0079](0079-a-live-feed-amends-a-board-when-the-run-is-near.md), whose boards did not share a
request. Scope 4, 6.4, 7.7, 8.1 step 6 and 9.

## Context

An 80 km loop of Boston, planned from an empty cache, had used its 200 calls after 82 s of its 180. It had tried one
stretch and rerouted none, and left two gaps of over 150 min without water and five dangerous crossings that nobody
had looked for a way round. Of the 200:

* 89 were requests to the router on the same machine, 81 of them to shape the loop. ADR 0017 charged them on purpose,
  because until then no router call was counted at all. ADR 0068 expected about 50 to shape a loop.
* 27 were one file, the MBTA's alerts. A cached answer is of the stops a board asked about, a region reads each stop's
  timetable by itself, and so each board was another question and another download. A 21 km plan downloaded it 41
  times in one minute.

The crew's table came last. Its drives were refused, the refusal was thrown away, the Drive column was gone, and
coverage said the drives had been read.

The scope caps "external API calls and imagery tiles". Its diagram has the router beside "External APIs" and not in
it.

## Decision

### The router has a pool of its own

A router whose address is a loopback one (`localhost`, `127.0.0.0/8`, `::1`) is on this machine. Its requests are
counted against `Budget.router_calls_max`: **1,000 for a plan of three minutes**, and more for a longer one in the
measure that `--minutes` gives more outside calls. It is still a hard cap, for a search that goes wrong. It is set
where the clock ends a search of 100 km first.

**A router anywhere else is an outside service** and is charged as one, as before. The address is read as it is
written. No name is looked up, so a router on this machine that is given by another name is charged as outside. A
tunnel to another machine is charged as here.

**What is kept back for the turns is of the pool their router is charged to** (ADR 0114). So is the second request
that a match may need (ADR 0131).

A larger cap for both together was not taken. One kind would go on starving the other: a long loop takes the weather's
calls, or many weather sites take the detours'.

**The manifest has both counts and both caps**, and the sheet says "121 of 200 external API call(s), 100 of 1000 to
this machine's router". Where one of them ended the search, the reason names it. A plan stored before has the router's
calls in the first number, no cap for the second, and a sheet that does not mention one.

**The outside calls still end the search.** The router was the one refused before, and that was what ended it. It now
has calls left when the weather's are gone, and each further way would be scored, found unanswered and set aside until
the clock ran out. So the first way that is set aside for want of calls is the last, and the sheet says which calls.

### A live feed is downloaded once

`LiveTransit` holds what a feed said for the minute it was read in. Each board still asks about its own stops, and
that answer is cached under the key it always had, so a plan made again offline finds what it did. The plan is charged
for the download. A feed that is down is asked once, as before, and the reasons are the same.

### A crew table without its drives says why

Under the table: "No drive times: ..." with the reason, or "No drive time where there is a dash: ..." where some are
known. It is so for any reason: no router, no way there by car, no calls left. The coverage entry `crew_drive_time` is
not `checked` when the drives between the points shown were asked for and not answered. The drives between all of
them, in `plan.json` and the course, stay. A plan stored before this says "this plan did not record why".

## Measured

One run each, 2026-12-27, two plans at a time on a shared machine at a load of 13 to 25. "Warm" is the same plan again
on the cache the first left. Dated 29 December: Boston from 42.3555,-71.0656 at 19:00, Portland from 45.5231,-122.6765
at 09:00.

| Plan | | Charged as outside | Router here | Live feed | Weather, air, warnings, signal | Tried / rerouted | Took |
|---|---|---|---|---|---|---|---|
| Boston 80 km, empty cache | before | 200, the cap | 89 | 27 | 84 | 1 / 0 | 108 s |
| Boston 80 km, empty cache | after | 121 | 100 | 1 | 120 | 4 / 3 | 158 s |
| Boston 80 km, warm | before | 97 | 15 | 35 | 47 | 6 / 4 | 159 s |
| Boston 80 km, warm | after | 33 | 7 | 1 | 32 | 6 / 4 | 168 s |
| Boston 21 km, empty cache | before | 111 | 33 | 41 | 37 | 5 / 5 | 147 s |
| Boston 21 km, empty cache | after | 38 | 33 | 1 | 37 | 5 / 5 | 135 s |
| Boston 21 km, warm | before | 41 | 0 | 41 | 0 | 5 / 5 | 109 s |
| Boston 21 km, warm | after | 1 | 0 | 1 | 0 | 5 / 5 | 110 s |
| Portland 42 km, empty cache | before | 78 | 44 | 0 | 34 | 10 / 5 | 106 s |
| Portland 42 km, empty cache | after | 34 | 44 | 0 | 34 | 10 / 5 | 128 s |
| Portland 42 km, warm | before | 0 | 0 | 0 | 0 | 10 / 5 | 81 s |
| Portland 42 km, warm | after | 0 | 0 | 0 | 0 | 10 / 5 | 103 s |
| Boston 102 km, empty cache | after | 93 | 96 | 1 | 92 | 3 / 3 | 169 s |
| Kansas City 98 km, empty cache, `--minutes 6` | after | 126 | 52 | 0 | 126 | 10 / 5 | 194 s |

"Before", the router's calls are part of the first number. In every pair but the first the plan is the same line
before and after, point for point, so what differs in its seconds is the machine. In the first, one stretch of the 80
km was tried and now four are, the gap of 154 min without water is gone, and the hard flags left are 22 for 26. Both
plans of 100 km from an empty cache were ended by the clock or by themselves. The most asked of the router here was
100 of its 1,000.

No recorded plan moved: a replay makes no request, so it has no calls to count.

## Consequences

* More of a long plan's three minutes is used, since the calls no longer end it early.
* A plan with a router elsewhere can still run out of calls while its loop is shaped, and says so.
* The MBTA's server is asked for the file once a plan and not dozens of times.

## What would make us revisit it

A search that the router's cap ends. None here came near it, so the likely cause is a loop in the code and not a run
too long.
