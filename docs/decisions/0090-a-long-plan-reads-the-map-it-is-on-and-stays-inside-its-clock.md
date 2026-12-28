# 0090 — A long plan reads the map it is on and stays inside its clock

Status: **accepted**, 2026-12-25. Amends 0003 (the shade grid), 0005 (skylines are kept), 0067
and 0070 (what a round costs), 0068 (how a length is found), 0074 and 0075 (where weather is
asked) and 0089 (a route that leaves its region).
Amended by [ADR 0126](0126-the-ground-round-a-line-is-proved-to-hold-it.md): the strip is proved to hold the line.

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

(26 December) That was asked of the whole line, and one stretch put in by an edit took it from all of
it: choosing another way at km 49 made the freeway a 57 km run passes under at km 18 a hard crossing.
It is asked of the place now. An edited line keeps the ways of the ground that did not move, a
stretch the router offered has them from its match, one drawn by hand has none, and the plan stores
which parts were drawn (`drawn_parts`).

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
holds - skylines, weather and the map beside the line - and the rest by the slowest seen, with a
third to spare. The first has nothing to spare added, because it errs high: 46 s for what took 32 on
82 km. 15 s are kept back for the write-up. A detour that runs out is set aside and the sheet does
not say the kept line went unscored.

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
* **A timetable is the exception, where a way leaves closed ground or runs on less hard-flagged road.** All that
  `transit` and `bailouts` ever flag is a soft matter of comfort, so what they did not say cannot make
  that way the worse one. Kansas City's bus calendar began on 3 January, and a run of 27 December
  kept 3 km of dangerous road because the way round it passed a stop. A way with every answer comes
  first where it leaves the run on ground as good, and the sheet says what is not known of the one
  taken.
  *(ADR 0123: nor where a way crosses a gap in the line.)*
* **A way round a closure may go into a place no closure adapter covers.** It has lost no answer:
  nobody ever published one there. A road known to be closed is worse than one nobody publishes about,
  so the way is taken, and the place is reported as uncovered, which is all scope 7.9 asks of check 6:
  the sheet's warnings and its coverage name it, and check 6 is `skipped` with its name. A place whose
  feed exists and did not answer is the first rule above, and does not replace.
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

On 2026-12-25, with everything of that day merged, on a 24-core machine shared with other work. Each
run is a new process with an empty cache, every scorer on, the routers and PostGIS on the same
machine. All exited 0 inside 180 s, and the GPX, TCX and FIT each held the line's length. All three
regions had buildings, places and timetables loaded; for an earlier table here Kansas City had none.

| Run | Line | Wall | CPU | Peak memory | Rounds that moved it | External calls | Hard flags | Load |
|---|---|---|---|---|---|---|---|---|
| `kc-20-p2p` | 24.1 km | 167 s | 153 s | 711 MB | 4 | 73 | 0 | 32-36 |
| `kc-32-p2p` | 34.5 km | 158 s | 146 s | 784 MB | 1 | 84 | 2 | 40-24 **high** |
| `kc-50-p2p` | 39.8 km | 158 s | 143 s | 869 MB | 4 | 75 | 3 | 25-33 |
| `kc-80-p2p` | 73.2 km | 156 s | 163 s | 894 MB | 4 | 98 | 31 | 25-17 |
| `kc-100-p2p` | 94.9 km | 152 s | 152 s | 858 MB | 3 | 136 | 35 | 26-20 |
| `kc-20-loop` | 19.3 km | 64 s | 62 s | 591 MB | 0 | 65 | 1 | 13-12 |
| `kc-32-loop` | 30.9 km | 137 s | 134 s | 716 MB | 3 | 70 | 2 | 11-23 |
| `kc-50-loop` | 52.4 km | 106 s | 101 s | 691 MB | 5 | 97 | 12 | 22-22 |
| `kc-80-loop` | 81.2 km | 154 s | 157 s | 931 MB | 3 | 127 | 44 | 21-28 |
| `kc-100-loop`* | 103.5 km | 157 s | 162 s | 957 MB | 5 | 179 | 72 | 16-14 |
| `pdx-20-p2p`* | 19.6 km | 118 s | 115 s | 751 MB | 1 | 63 | 5 | 13-9 |
| `pdx-32-p2p` | 44.1 km | 149 s | 147 s | 884 MB | 4 | 84 | 4 | 23-24 |
| `pdx-50-p2p` | 67.5 km | 144 s | 134 s | 1020 MB | 3 | 73 | 20 | 33-26 |
| `pdx-20-loop` | 21.0 km | 160 s | 158 s | 900 MB | 4 | 58 | 5 | 17-27 |
| `pdx-32-loop` | 31.5 km | 120 s | 121 s | 919 MB | 5 | 86 | 3 | 19-14 |
| `pdx-50-loop`* | 52.3 km | 161 s | 165 s | 1018 MB | 3 | 132 | 6 | 14-16 |
| `pdx-80-loop` | 72.8 km | 145 s | 151 s | 1149 MB | 2 | 146 | 44 | 12-11 |
| `bay-80-p2p`* | 81.9 km | 138 s | 132 s | 1370 MB | 0 | 97 | 12 | 16-12 |

Starred rows are the last code. The others are one change older: they read each stop's timetable by
itself, which cost Portland the most. The number in a name is a label for a point-to-point run and a
target for a loop. Some of Kansas City's speeds were wrong in the database at the time, so its hard
flags will move.

**Load.** The wall time hardly shows it, because a plan stops improving when its clock says so. The
rounds do. This machine usually has 15 to 39. Where it was 40 or more at either end the row says
high, and its numbers are not the usual ones. Three rows were repeated:

| Run | Line | Wall | CPU | Peak memory | Rounds that moved it | External calls | Hard flags | Load |
|---|---|---|---|---|---|---|---|---|
| `bay-80-p2p` | 81.9 km | 139 s | 121 s | 1136 MB | 0 | 95 | 12 | 61-47 **high** |
| `bay-80-p2p` | 81.9 km | 139 s | 123 s | 1125 MB | 0 | 95 | 12 | 44-48 **high** |
| `bay-80-p2p` | 81.9 km | 146 s | 132 s | 1127 MB | 0 | 95 | 12 | 44-52 **high** |
| `bay-80-p2p` | 81.9 km | 160 s | 163 s | 1420 MB | 0 | 97 | 12 | 26-19 |
| `pdx-50-loop` | 51.9 km | 163 s | 140 s | 1059 MB | 1 | 124 | 12 | 44-40 **high** |
| `pdx-50-loop` | 51.9 km | 149 s | 133 s | 1053 MB | 1 | 124 | 12 | 39-39 |
| `pdx-50-loop` | 52.1 km | 155 s | 146 s | 1038 MB | 2 | 128 | 9 | 40-31 **high** |
| `pdx-50-loop` | 52.1 km | 149 s | 147 s | 1027 MB | 2 | 128 | 9 | 18-24 |
| `pdx-50-loop`* | 52.3 km | 150 s | 154 s | 1028 MB | 3 | 130 | 6 | 11-16 |
| `pdx-50-loop`* | 52.3 km | 156 s | 162 s | 1001 MB | 3 | 132 | 6 | 14-14 |
| `kc-100-loop` | 98.7 km | 160 s | 143 s | 937 MB | 2 | 158 | 77 | 49-47 **high** |
| `kc-100-loop` | 101.8 km | 168 s | 162 s | 942 MB | 3 | 168 | 74 | 37-36 |
| `kc-100-loop` | 98.3 km | 152 s | 134 s | 914 MB | 1 | 155 | 80 | 40-43 **high** |
| `kc-100-loop` | 103.0 km | 155 s | 162 s | 964 MB | 4 | 174 | 74 | 19-18 |

At a load of about 40 the 50 km loop got 1 or 2 rounds and kept 9 to 12 hard flags. At 11 to 16 it
got 3 and kept 6, partly by the last change: the code before it got 2 and kept 9 at 18 to 24.

**The merges cost no round.** The code from before them, on the same data:

| Run | Code | Wall | CPU | Rounds that moved it | Hard flags | Load |
|---|---|---|---|---|---|---|
| `bay-80-p2p` | before the merges | 150 s | 138 s | 0 | 12 | 26-26 |
| `bay-80-p2p` | after | 138 s | 132 s | 0 | 12 | 16-12 |
| `pdx-50-loop` | before the merges | 150 s | 151 s | 3 | 6 | 17-17 |
| `pdx-50-loop` | after | 161 s | 165 s | 3 | 6 | 14-16 |
| `kc-100-loop` | before the merges | 153 s | 148 s | 4 | 70 | 23-19 |
| `kc-100-loop` | after | 157 s | 162 s | 5 | 72 | 16-14 |

At first they had: crossings took three times as long at 80 km, and the 82 km run tried no way round
with 50 s in hand. An index for the edges beside a signal, the map counted as held, and timetables
read at once gave it back. No scorer, measurement or coverage entry was lost. The 82 km run now
tries one way round and does not take it, because it trades one bad crossing for two hostile
segments. At a load of 44 or more it still tries none.

**"Find other ways"** on a stretch of a finished plan, at a load of 14 to 25, each line shown when it
is scored:

| Plan | First other way | All of them |
|---|---|---|
| 19 km loop, Kansas City | 12 to 13 s | 16 s for three, 19 s for two |
| 21 km without hills, Portland, a stretch asked about before | 16 s | 26 s for three |
| 21 km without hills, Portland, a new stretch | 18 to 22 s | 33 s for three, 23 s for one |

At a load of 40 to 70 the Kansas City loop took 21 to 28 s. The Portland plan was not timed at such a
load with this code.

These are from before the tables above. An 80 km plan made again from its own cache took 139 s of CPU
where it had taken 156, but the same 160 s of wall time, with the load at 28 to 46. With hills
avoided, which asks the router twice as much, `kc-20-p2p` took 157 s and `kc-32-loop` 130 s.
With every outside service hanging, a 30 km loop took 131 s, where it had taken 328 s.

## Consequences

* A first plan in an area costs more than a second.
* In a region smaller than the run, a loop misses its length. Portland's graph is 17 by 23 km, and
  the best 80 km loop in it is 71 km, 73 km after the rounds. The sheet says so and check 7
  fails; a wider region is the fix.
* A long plan stops because of the clock, not because it has converged. Scope 8.2 expects 2 to 3
  rounds; these made 0 to 5, and up to 80 hard flags are left at 100 km. Each is on the sheet.
* A machine twice as busy gets fewer rounds, and more hard flags left on the line for it. At four
  times its cores an 80 km plan was once late, by 18 s, on earlier code.

## Revisit when

A region is wide enough that no 100 km loop reaches its edge, or the router and the weather are
on another machine, where 1 km and two silences were not measured.

## Addendum, 2026-12-25

One call is kept back for the turns beside the 15 s for the write-up
([ADR 0114](0114-a-day-no-service-has-is-not-asked-for.md)). Offline, a plan with no recorded layers
reads the region database as a live one does
([ADR 0116](0116-offline-a-plan-reads-this-machines-map.md)).

## Addendum, 2026-12-27: what a silence may cost

The rule stands: what nobody could check does not replace what somebody did. It was asked of every scorer
alike and of nothing else, and a start was refused that way for one that broke a limit. Boston,
`--date 2026-12-29 --start-window 23:00-06:00 --earliest-start 05:00`: AirNow forecasts two days ahead, so it had
the 29th and not the 30th. The plan started at 23:00, six hours before it was allowed to, "because air_quality had
no answer" for 06:00. It had one, from Open-Meteo, and nothing is decided by it.

* **What flags nothing, and what nothing is chosen by, gives up no start and no way round**: `air_quality`,
  `microclimate` and `crew_points` (`evidence.MEASURED_ONLY`). Their silence can hide no hazard. The temperature has
  a say in a draw that a remark about sun settles, as a mean over the ground that has one. `services_along` flags
  nothing either and is not among them: the water is judged by the same city lists. Nor is the sweep, which the
  start is chosen by. Such a way is weighed like any other, and not only where no other is as good, which is what
  a timetable's silence makes of one. What is missing is said.
* **A start that is safer is taken whoever is silent.** Safer is by a weather warning, then the time limits, a
  closure that fails the plan and tidal ground, in the order of
  [ADR 0152](0152-a-start-is-judged-by-what-is-shut-when-the-runner-gets-there.md)
  (`start_time.safety_of`). All four are known from the standing pass, so no later silence is about them. The
  sheet says what the start left was in, and what was not read at the one taken. Heat is not among them: an hour with
  no forecast is not a cool one, and that is what this rule is for.
* **Where a start is given up, the next best is tried**, within the clock and the calls. A plan gives up three at the
  most, since a feed that has gone is gone at every hour and each costs a round, and scores none of them again
  unless it has come to be safer than the start it has.
* **What is said is of the start the plan has.** A second choice before the last round can move it again. The note on
  the one it left goes, and what is not known is counted from the start there was before either.
* **The one who was silent is named**: "airnow (aqi forecast) had no answer for it", and not the scorer.
* Calls that have run out do not set a safer start aside. The clock does: half a scoring is still worth nothing, and the
  sheet says that a better start was not scored.

`evidence.unanswered` is as it was. A refresh, an edit and the alternatives say what was lost by it, the air
included.

**Open-Meteo's air model answers past its last hour**, with the hours and nothing in them. That was down as checked, "2 of 2
sites", for 21:00 on 31 December. It is not checked now, and says when the model ends.
