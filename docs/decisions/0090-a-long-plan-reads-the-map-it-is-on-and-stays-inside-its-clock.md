# 0090 — A long plan reads the map it is on and stays inside its clock

Status: **accepted**, 2026-12-25. Amends 0003 (the shade grid), 0005 (skylines are kept), 0067
and 0070 (what a round costs), 0068 (how a length is found), 0074 and 0075 (where weather is
asked) and 0089 (a route that leaves its region).

## Context

Scope 1 promises 20 to 100 km and scope 6.4 about three minutes. Every measurement behind that
was of a route under 8 km, or of one step on a made-up surface. Planned for real, on the
kcmetro and pdxvan graphs with every scorer on, long runs were not slow so much as wrong:

* **A live plan read no map.** `plan` looked for layer files, found none, and 20 scorers
  reported nothing to score. The region database was never opened.
* **A corridor was a box.** A 90 km loop's box is a city: ways, taps and railways 10 km from
  the runner were loaded, matched and counted.
* **Way ids sat on the wrong points.** The router's ranges count the points it sent; two later
  steps had dropped some and added others.
* **A place passed twice counted once**, so a tap beside an out-and-back left a dry gap over a
  tap the runner stands at.
* **A bridge was a crossing.** Roads were crossed wherever two lines met, so an interstate
  overhead was a dangerous junction.
* **Turns came from streets the line does not take**, a few hundred metres from where they are.
* **An 80 km loop came back at 94 km, and a 100 km one could not be drawn.**
* **One stretch 700 m past the terrain's edge** cost 110 km of elevation, shade and hill pacing.
* **Lines ran up dead ends and back.** GraphHopper's alternatives go by way of some other
  junction: one 80 km line went 1.2 km up a service road and returned. A loop's shaping points
  did the same three times in 100 km, 2.1 to 3.9 km each way.
* **Most turns had no name.** 157 of 260 were on an unnamed street, which was a sidewalk of a
  named one.
* **A refresh asked nothing again.** Answers are kept by the day of the run, so Monday's forecast
  for Saturday was still Monday's on Friday.
* **The clock was overrun by its own caution and its own network.** Rounds were priced by the
  first pass, which is two or three times a later one; and a forecast service that had stopped
  answering was waited for at every site, by each of five scorers, in every pass.

## Decision

**A plan with no fixture reads the region database**, read-only, for the region the route is in.
A directory with one frozen layer in it is a fixture and stands alone: a golden must not depend
on what a machine has loaded.

**A corridor is a strip along the line**, 500 m either side unless a scorer says otherwise.

**A drawn line knows its ways.** Each point carries the OSM way it was drawn along, joined by
distance and kept through a splice. A road is crossed at a node both ways share; where the line
shares no node with it, one is over the other. A line nobody drew on the map is still matched
by geometry.

**A place counts each time it is passed**, for water, toilets and food. Urgent care is asked how
near it is, and counts once.

**A cue is placed by its own point**, looked for a leg on from the last. A turn the line does
not make is left out, and the sheet says how many were.

**The surface is built on the grid its rasters have**, 2 m where none is finer. Skylines are
held by place, so a detour casts only its own ground, and kept between plans (below).

**A length is closed in on.** A ring that would leave the graph is pressed against its edge, a
point no path comes near is moved towards the middle, sizes narrow from one too short and one
too long, and every line drawn is a candidate. At most 60 are asked for. Where no single ring is
any good, two or three clean loops from the same start are run one after another.

**A dead end nobody asked for is cut off at its mouth**, in a detour, an alternative and a loop.
It is one way run out and straight back, by the ground it is on: two legs of a switchback ten
metres apart are two ways, and so are the two sidewalks of a street. (Decided by distance at first,
it cut 74 of 798 plain shortest paths, which have no dead end. It now cuts none of 1,040.) The line
is joined on the way itself. A dead end that leads to a place the runner named or a stretch they
locked stays.

**Out along a road and back on its sidewalk is one too, and the router is asked.** Those are two
ways nine metres apart, as the legs of a switchback are, and what tells them from one is whether
there is a shorter way between the two ends of it, with the costs the line was drawn with. If so
that is taken. A join that would begin or end on a bridge over the line is refused. On 1,040 plain
paths the router was asked about 92 stretches and none was changed; a 670 m one in Kansas City and
a 405 m one in Phoenix go. Left in, 200 m of SE 47th Avenue put a 50 km loop at its longest
allowed, so that no detour fitted, and cost it six hard flags. An out-and-back that is most of the
line, or that a place the runner asked for is at the end of, is not looked at. A line that still repeats more than a tenth of itself says so.

**An unnamed way is described**: "sidewalk along State Line Road", "crossing of Wornall Road".
14 of the 260 are left.

**A crew is offered one car park a kilometre**, the best one, and told how many there are.

**A long line is matched whole, in one request.** For a while it was cut into pieces of about
10 km, eight at once, because one match of 82 km had taken 79 s. That was a server still busy with
a search nobody was waiting for, which it is now told to stop. Whole, lines of 45 to 112 km
take 2 to 7 s on a loaded machine, and four of 107 km at once take 7 s each. The pieces took 1 to 2
s and were wrong: joined by distance, a 55.6 km line lost 6.4 km and the turns there with it.
Joined by the corners two pieces both drew, 15 lines of 15 to 112 km had the same ways, and one
still lacked a turn. The server splits a street wherever a point of the line falls on it, and says
a turn by the splits around it, so a line that comes back past a corner is told another turn there
than a piece with one pass. No join mends that.

**A staged region answers for a route that is mostly in it.** What is past the edge is reported
missing. With `--remote-rasters` it must hold the whole route, since the rest can be read.

**A database that goes away in the middle of a plan is a source that did not answer.** What was
read from it is kept, it is not asked again, and the sheet says so once. So is one with no tables
in it. Either ended the plan with a traceback before. One that keeps the connection open and says
nothing is given up after 30 s, and the server is told to stop at 20; the slowest question of
three long plans took 5.6 s.

**Every hour of a run is asked for, to the hour after it ends.** A provider's day stops at 23:00
UTC, and a value is read between two hours, so a run that ended in the last hour of a UTC day had
no weather: a 32 km loop in Phoenix in July had 708 hard heat flags from 12:00 and none from
12:15. Of two providers that both fall short, the one that reaches more of the run is read. A day
that does not come is a hole and not a straight line across it. Where heat was read for none or
only part of a run, that is the first thing under the flags, the first warning and a line on the
terminal.

**A round is priced by what a round takes**: the first by the first pass less what the plan now
holds, and the rest by the slowest seen. 15 s are kept back for the write-up. A detour that
runs out is set aside and the sheet does not say the kept line went unscored.

**A detour asks for weather where the plan already has.** A place within 1 km of one an earlier
line asked about uses that answer; an NWS cell is 2.5 km. A provider that twice does not answer
is not asked again in that plan, and the sheet names it. A 404 is an answer. Sites are asked
six at a time: one after another they were a fifth of an 80 km plan. A host that has
twice left a plan hanging is not asked again, and once a plan has lost 30 s to such hosts, any
other gets 5 s and one try.

**The router is told how long it has**, as `timeout_ms`. It answers a search it cut off with
"connection not found", which was recorded as there being no route; such an answer is now an
outage and is not kept. The first line may take half of the time there is.

**An answer about today or later is asked for again after 3 hours.** Days that are over, answers
that hold for any day and a model's paid readings are kept, and a recording never ages.
`longrun refresh plan.json` keeps the plan's own day and hour unless told otherwise.

**The routing tools hand over a line.** Scope 7.1's `route`, `alternatives` and `map_match`
write a GPX and return each way's tags and the graph's values. They returned a length, and every
other tool takes a GPX.

### Skylines are kept

0005 refused a cache because casting 100 km took 0.46 s. That was the cast alone, on a surface
already in memory. Reading and warping the rasters is nine tenths of the work, and shade is
18.5 s of a first 80 km plan. From kept skylines it is 6.9 s.

They are kept as horizons at route points in `skylines.sqlite`, beside the cache of external
answers and only when there is one. Not as COG tiles of view factor: a tile is a million cells,
each costing what a route point costs, and a view factor cannot say where the sun is. 0005's
first objection was the right one, so an entry is filed under every raster's name, size and
time, the buildings' vintage, the grid and the settings, and nothing is kept where one of those
cannot be named.

### A line is never taken for one nobody could check (2026-12-25)

A Phoenix loop at noon on 15 July had 693 hard heat flags. Round 4 took a detour with none, because
the detour had no weather. Open-Meteo had failed at two places the detour had moved to, and a
provider that fails twice was not asked again in that plan, *for anything*: not for the eight
places whose hours were already in the cache. NWS answered in its place, with this week's hours.

* **A line, a detour or a start hour replaces the one that stands only if every scorer that
  answered for that one answered for it too** (`core/scorers/evidence.py`). One that has no result,
  no reading of any segment, or a question it was asked and got nothing for has not answered. Nor
  has one whose whole gain in hard flags is ground it could not read. Where nothing qualifies the
  line stays, and the sheet says a way round was found that could not be checked, and by whom.
* **It has to be as much of an answer.** Sources are compared one by one: a jurisdiction with a feed
  that has since failed has lost what that feed publishes, however many flags the line has from
  the others. By name (`CoverageEntry.answered` and `silent`, through `kept.went_silent`) and never
  by what is said of the failure: one feed that hangs says so in other words once a plan has
  stopped asking it, and every later way round was refused for that. The ground both lines take is
  compared segment by segment. And a forecast, the air and the shade could be read all along any
  line, so one read less far does not replace. Ground the surface model does not cover is not
  unread in this sense: no line could be given shade there. Nor is what a longer line runs after
  the hour the standing one was last read at, which is where the forecast ends for both. That hour
  is set for both lines: what the standing one runs after it excuses no gap in the other before it.
* **Where the runner did the asking, it is said and not refused.** An edit, a chosen way round and a
  refresh are kept, with "Less was checked" and by whom on the sheet, and another way offered for a
  stretch is not marked as better.
* **What stops at a provider that has gone is the asking.** The cache is read first.
* **An answer past its three hours that nobody will renew is used, and dated on the sheet.** It was
  dropped, which made a service that is down worse than one that was never asked again.
* **An hour the forecast does not reach is not a cool hour.** The start-time sweep gave it no heat,
  and the choice took no heat for 0 C. Hours are compared where all of them were measured.
* `--alternatives` scores its lines and compares nothing. One that was measured on less says so.

`core/scorers/kept.py` holds the same rule for one line scored twice, by a refresh or an edit: what
raised a flag has to have answered again before the flag goes. It keeps the flag, because the
ground is the same; here the ground is not, so what is kept is the line.

## What was measured

On 2026-12-25, on a 24-core machine that other work kept at a load of 17 to 39. Each run is a new
process with an empty cache, every scorer on, the routers and PostGIS on the same machine. All
exited 0, and the GPX, TCX and FIT each held the line's length.

| Run | Line | Wall | Peak memory | Rounds that moved it | External calls | Hard flags | Load |
|---|---|---|---|---|---|---|---|
| `kc-20-p2p` | 24.6 km | 134 s | 587 MB | 5 | 75 | 0 | 28-24 |
| `kc-32-p2p` | 36.2 km | 60 s | 650 MB | 2 | 91 | 2 | 25-24 |
| `kc-50-p2p`* | 39.8 km | 162 s | 784 MB | 4 | 83 | 3 | 35-32 |
| `kc-80-p2p`* | 76.8 km | 156 s | 763 MB | 5 | 108 | 16 | 34-38 |
| `kc-100-p2p`* | 103.6 km | 153 s | 737 MB | 5 | 155 | 24 | 39-28 |
| `kc-20-loop` | 19.4 km | 71 s | 533 MB | 1 | 66 | 1 | 32-37 |
| `kc-32-loop` | 31.0 km | 118 s | 571 MB | 3 | 63 | 2 | 37-28 |
| `kc-50-loop` | 52.2 km | 140 s | 624 MB | 5 | 111 | 11 | 28-31 |
| `kc-80-loop` | 80.4 km | 156 s | 876 MB | 3 | 163 | 42 | 31-30 |
| `kc-100-loop` | 103.9 km | 161 s | 831 MB | 5 | 189 | 67 | 29-24 |
| `pdx-20-p2p` | 20.0 km | 157 s | 643 MB | 3 | 68 | 3 | 26-22 |
| `pdx-32-p2p` | 44.5 km | 136 s | 747 MB | 5 | 82 | 3 | 22-20 |
| `pdx-50-p2p` | 67.0 km | 146 s | 862 MB | 3 | 83 | 18 | 20-24 |
| `pdx-20-loop` | 21.0 km | 131 s | 682 MB | 5 | 67 | 5 | 24-24 |
| `pdx-32-loop` | 32.9 km | 116 s | 696 MB | 5 | 93 | 4 | 24-21 |
| `pdx-50-loop` | 52.4 km | 159 s | 810 MB | 4 | 141 | 6 | 21-18 |
| `pdx-80-loop` | 74.1 km | 162 s | 882 MB | 3 | 145 | 45 | 17-22 |
| `bay-80-p2p` | 83.0 km | 143 s | 1713 MB | 1 | 100 | 11 | 22-25 |

The starred rows include one change the rest do not, the one that let a detour cut back into the
loop's own lock. The number in a name is a label for a point-to-point run and a target for a
loop. The kcmetro region had no buildings, places or timetable loaded at the time, so its runs
are lighter than they will be; the Bay Area had all three.

Four runs again later that day, with lines matched whole, dead ends told by the way they are on,
and no line taken on less evidence (load 27 to 41). Each cue sheet was checked:

| Run | Line | Wall | Peak memory | Rounds that moved it | External calls | Hard flags |
|---|---|---|---|---|---|---|
| `kc-100-p2p` | 97.4 km | 157 s | 786 MB | 5 | 138 | 34 |
| `kc-100-loop` | 103.4 km | 163 s | 818 MB | 5 | 181 | 68 |
| `pdx-50-loop` | 52.4 km | 155 s | 830 MB | 1 | 140 | 12 |
| `bay-80-p2p` | 82.2 km | 120 s | 1445 MB | 0 | 91 | 12 |

And again with every hour's weather, road-and-sidewalk dead ends trimmed and evidence compared by
source and segment. The upper rows ran at the usual load, the lower ones on a machine with two to
five times as much to do as it has cores:

| Run | Line | Wall | Peak memory | Rounds that moved it | External calls | Hard flags | Load |
|---|---|---|---|---|---|---|---|
| `pdx-50-loop`, three times | 52.3 km | 151 to 160 s | 834 MB | 3 | 128 | 6 | 22-29 |
| `kc-100-loop` | 103.4 km | 161 s | 817 MB | 5 | 181 | 68 | 30-31 |
| `kc-100-p2p` | 97.2 km | 137 s | 764 MB | 4 | 132 | 36 | 34-46 |
| `bay-80-p2p` | 82.2 km | **198 s** | 1348 MB | 0 | 71 | 12 | 53-119 |
| `bay-80-p2p` | 82.2 km | 179 s | 1403 MB | 0 | 91 | 12 | 57-94 |
| `kc-50-loop` | 51.0 km | 158 s | 574 MB | 2 | 83 | 12 | 93-124 |
| `pdx-50-p2p` | 66.6 km | 152 s | 881 MB | 2 | 68 | 21 | 90 |
| `pdx-50-loop` | 51.8 km | 169 s | 831 MB | 1 | 118 | 12 | 98-106 |
| `kc-100-loop` | 99.1 km | 169 s | 757 MB | 2 | 160 | 77 | 90-107 |

One run of these was late: `bay-80-p2p` took 198 s of its 180 when the load doubled under it, with
two scorers not run and half the shade not worked out. Its sheet said all three.

An 80 km plan made again from its own cache took 139 s of CPU where it had taken 156, but the same
160 s of wall time, with the load at 28 to 46. With hills avoided, which asks the router twice as much, `kc-20-p2p` took 157 s and `kc-32-loop` 130 s.
With every outside service hanging, a 30 km loop took 131 s, where it had taken 328 s.

## Consequences

* A first plan in an area costs more than a second.
* In a region smaller than the run, a loop misses its length. Portland's graph is 17 by 23 km, and
  the best 80 km loop in it is 70 km, 74 km after the rounds. The sheet says so and check 7
  fails; a wider region is the fix.
* A long plan stops because of the clock, not because it has converged. Scope 8.2 expects 2 to 3
  rounds; these made 1 to 5, and up to 67 hard flags are left at 100 km. Each is on the sheet.
* A machine twice as busy gets fewer rounds, and more hard flags left on the line for it. At four
  times its cores an 80 km plan can also be late, by 18 s in the one run that was.

## Revisit when

A region is wide enough that no 100 km loop reaches its edge, or the router and the weather are
on another machine, where 1 km and two silences were not measured.
