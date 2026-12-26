# 0122 — A region is wide enough for the run, and has every bus that runs in it

Status: **accepted**, 2026-12-25. Follows
[ADR 0088](0088-a-region-builds-refreshes-and-loads-without-touching-another.md) and
[ADR 0090](0090-a-long-plan-reads-the-map-it-is-on-and-stays-inside-its-clock.md).

## Context

Scope 1 promises runs of 20 to 100 km, from one place to another and round. A route is drawn on one
region's graph, so both ends have to be in one region, and the shipped regions were small boxes round
a city's centre. Portland's was 12 by 20 km: Union Station to Gresham was refused, and an 80 km loop
came out at 73. Kansas City's was 35 by 31 km and refused Olathe. Boston's was 11 by 10 km, where
15 km is the longest straight line, an 80 km loop came out at 52 and one of 100 was refused. The
refusals were right. The regions were not.

And Kansas City had one of its two bus networks. A run that finished in Shawnee Mission Park on a
Monday was told that the nearest transit was 16.7 km away, with a stop of Johnson County Transit
1.7 km off.

## Decision

**A region for a metropolitan area is a box of 55 km a side or more**, with the towns a runner would
name as an end inside it and not on its edge. That holds 40 to 70 km between two points in a straight
line, 100 km with places in between, and a loop of 100.

| | Kansas City, before | now | Portland, before | now | Boston, before | now |
|---|---|---|---|---|---|---|
| box, km | 35 by 31 | 61 by 62 | 12 by 20 | 55 by 56 | 11 by 10 | 63 by 56 |
| now holds | | Olathe, Gardner, Lee's Summit, Blue Springs, Independence, Liberty | | Hillsboro, Gresham, Oregon City, Vancouver, Battle Ground | | Hopkinton, Framingham, Concord, Bedford, Salem, Marblehead, Quincy, the Blue Hills |
| ways | 159,653 | 326,756 | 56,843 | 334,913 | 72,062 | 393,051 |
| buildings | 362,571 | 732,205 | 155,544 | 871,025 | 84,155 | 965,002 |
| transit stops in the box | 2,059 | 2,813 | 2,213 | 7,162 | 1,711 | 7,515 |
| jurisdictions with a closure source | 51 of 56 | 83 of 94 | 14 of 27 | 82 of 101 | 23 of 23 | 95 of 95 |
| graph on disk | 72 MB | 143 MB | 28 MB | 142 MB | 33 MB | 166 MB |

**Boston's box starts at Hopkinton and ends past Marblehead.** The Boston Marathon is the run a
person would ask this region for first, and its start is 42 km west of its finish: the box's west
edge is 3.5 km beyond it. North of the city it takes in Concord, Bedford and Salem, which the
Minuteman Bikeway and the coast lead to, and south of it the Blue Hills. All of it is in
Massachusetts, so one state's extract and one closure source serve it.

**Every active feed of the Mobility Database that needs no key and has a trip at a stop in the box is
loaded, once, but for the kinds below.**
Its bounding box alone is not enough to go by, in either direction: Lower Columbia CAP meets
Portland's box and its file has no times in it. So a candidate's file is read before it is named.
Three kinds are left out, and the spec lists each with its reason, beside the feeds that want a key
and the city networks whose own file has run out:

* no trip at any stop in the box;
* the second publication of a system that is loaded, which would list each bus twice. Clackamas
  County and Sandy each publish one file for schedules and one for their live-position vendor;
  Columbia County one with its dial-a-ride and one without;
* intercity coaches, whose stops in the box are for leaving it, and a neighbour's bus that reaches
  the box's edge for a stop.

The box is the region's polygon. The Bay Area's streets are loaded for 18 to 40 km round it, and
nothing else is: the buses that run only in that margin are not loaded, and its spec names them.
Sacramento's is the largest, with 93 stops.

**A feed with no stated licence is loaded and says so.** Johnson County's states none, in the file or
on its page in the catalog. It is read here and committed nowhere (ADR 0066).

**The other three keep their boxes.** Tried on the live routers on 25 December 2026, with no
improvement rounds:

| region | box, km | between two points | loops: asked, drawn |
|---|---|---|---|
| Bay Area | 92 by 111 | 109 km, San Jose to San Rafael | 100, 117 |
| Phoenix | 93 by 67 | 76 and 113 km | 100, 98 |
| Ozarks | 36 by 39 | 69 km, corner to corner | 20, 19; 50, 51; 100, 104 |

The Bay Area's 117 is not for want of ground.

## Consequences

* Kansas City and Portland still build and serve in the heap they had, 2 GB; Boston has 4 GB for its
  2, by the size of its extract. Clipping the state extracts takes 18, 33 and 10 minutes, terrain
  besides, and the rest 24, 45 and 20. The costs are in `deploy/README.md`.
* What they hold, planned live on 25 December 2026, two at a time on a busy machine, against the
  budget of 180 s (scope 6.4):

  | Kansas City | km drawn | s | Portland | km drawn | s |
  |---|---|---|---|---|---|
  | Olathe to North Kansas City | 42 | 156 | Hillsboro to Gresham | 50 | 149 |
  | Olathe to Liberty | 64 | 157 | Oregon City to Battle Ground | 58 | 149 |
  | Gardner to Liberty | 80 | 155 | Hillsboro, Gresham, Vancouver | 80 | 171 |
  | Gardner, Independence, Liberty | 102 | 168 | Hillsboro, Oregon City, Gresham, Vancouver | 99 | 125 |
  | 80 km loop | 77 | 163 | 80 km loop | 78 | 165 |

  At 80 and 100 km between two places the first line is the last: scoring it takes the time that
  rounds would need. Every one of these ten keeps a crossing of a busy road with no signal, and
  its sheet names each.

  Boston, on 26 December, for a run on Monday 28 December, a date all seven of its feeds hold:

  | between two places | km drawn | s | loops | km drawn | s |
  |---|---|---|---|---|---|
  | Hopkinton to Copley Square | 45 | 160 | 20 km | 20 | 155 |
  | Hopkinton, Waltham, Bedford | 53 | 149 | 40 km | 42 | 119 |
  | Hopkinton to Salem | 80 | 171 | 60 km | 59 | 173 |
  | Hopkinton, Blue Hills, Copley Square, Salem | 102 | 185, 179 | 80 km | 76 | 170 |
  | | | | 100 km | 97 | 174 |

  The 185 is five seconds over, with the machine's load above its 24 cores; planned again by itself
  at a load of 21 it took 179. So 100 km through a city with this many stops is at the budget's edge
  on a busy machine. Eight of the nine keep a crossing of a busy road with no signal and name it.
* Terrain went from 0.3 to 1.2 GB in Kansas City and from 0.1 to 0.8 in Portland and 0.04 to 1.1 in Boston, most of it lidar.
* A folder in `data/terrain` serves a region only when it has the region's name. For 13 minutes of the
  first swap an old copy of Kansas City's lay there under another one, was the smaller box of the two,
  and was read; such a folder is now passed over.
* 57 of Portland's 82 closure sources wait on Oregon's key, as before; the box holds more of them. All 95 of
  Boston's wait on Massachusetts' key, as its 23 did.
* Two of Boston's bus networks have no running file: Lowell's ended on 14 November 2026 and
  Lexington's address gives an error. A plan has no buses of theirs in Chelmsford, Billerica,
  Tewksbury, Wilmington and Lexington, though the MBTA's are there where it runs.
* A row of a region's old box that is still true is the same row: loads are upserts on the source's
  own id (ADR 0010), so nothing outside these three boxes moved.
* Eight of Johnson County's nine routes end on 31 December 2026 in the file published on 3 December,
  and KCATA's own file begins on 3 January. A feed is a week's work and not a fact: it is fetched
  again by `--refresh gtfs`. The feed's calendar runs to 15 January, which is the ninth route's, so
  the calendar is judged at the stop: one whose services have all ended, or none of whose has begun,
  is "not established" and names the day, and is no finish without a bus. The day is the service
  day: the bus at 25:58 of the last evening is given at 01:58 the next morning, and only what comes
  after it is not known. A stop where some still
  run gives their times and says which routes have none after which day. `region-status` and the
  build's report name the day most of a feed's routes end, when it is within 30 days.

## What would make us revisit it

A run that has to cross from one region into the next. One box can always be drawn round both, and
the Bay Area's 92 by 111 km is served from 6 GB; past that, a graph for each state would be cheaper
than another box.
