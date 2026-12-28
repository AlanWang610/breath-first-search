# 0079 — GTFS-realtime amends a board when the run is near, and is never recorded

Status: **accepted**, 2026-12-24. Supersedes ADR 0043, and the "GTFS-RT is not built" half of
ADR 0065. The rest of 0065 stands.

## Context

Scope §7.7: "GTFS for every agency intersecting the region; GTFS-RT where published". ADR 0043
named four obstacles. ADR 0065 removed the first, the missing seam, and left the others because
a plan is made for a date ahead. Two things a live feed says are still worth having: a plan made
for the next hour or two, and an alert posted days ahead that the station will be closed.

## Decision

- **Trip updates are asked for only when the arrival is within two hours**, and alerts up to 14
  days ahead. Any other plan makes no request.
- **An alert counts in its own dates.** One already running with no end is today's news and is
  not carried to a later day. Lift and escalator notices are left out.
- **A slice names its trips** (`trips`, `routes`), only for a feed that declares a realtime URL,
  so other slices are byte-for-byte what they were. That is obstacle two: the update amends a
  timetable that says which trip it is.
- **The minute is in the cache key, and offline never asks.** That is obstacle three: a plan's
  dozen boards share one request, and no prediction can be read back on another day.
  Amended 2026-12-27 by [ADR 0154](0154-the-router-on-this-machine-is-no-outside-call.md): they did not
  share it. In a region each stop's timetable is read by itself, so each board asked about other stops, and
  a 21 km plan of Boston downloaded the MBTA's alerts 41 times in a minute. A plan now downloads a feed once
  for each URL and minute and is charged once. The cache keys are as they were.
  Amended 2026-12-26 by [ADR 0116](0116-offline-a-plan-reads-this-machines-map.md): a plan has one
  live moment for all its boards, and the same plan made again offline has that moment and its
  answers, dated. Any other offline plan still reads none, and its coverage says so.
- **Nothing live is recorded**, by a cassette or a golden. That is obstacle four. The tests write
  their own messages.
- **The decoder is ours**, about sixty lines: the messages needed are varints and lengths, and
  the published bindings bring the protobuf runtime.
- **A live time says so.** `live_at` is set only when the feed amended a departure on the board.
  A feed that is dead, stale, over budget or silent about these trips leaves the schedule's
  times and `live_reason`.
- A "no service" alert at the finish is a soft flag. It does not remove the stop.
- **URLs are region data**, keyless ones only: `realtime_trips` and `realtime_alerts` beside
  each feed. BART and MBTA have them. RideKC's vendor wants a key.
- **`frequencies.txt` is expanded.** Four rows for Phoenix's Sky Train made the whole Valley
  Metro feed refuse every board. A headway line's times are approximate, so its headsign says
  "about every 4-8 min".

- **An update that names no service day is about one run.** `start_date` is optional, and all
  of BART's updates leave it out. A board holds yesterday's, today's and tomorrow's runs, and
  the first version amended all three, so tomorrow's train took today's prediction and left
  the board. It now goes to the run scheduled nearest the time it predicts, or nearest to now
  for a delay or a cancellation. With none within six hours it amends nothing.

## Limits, stated

- A trip the feed mentions without this stop keeps its scheduled time: a feed drops the stops a
  vehicle has passed, and does not say which case it is.
- An added train that is not in the timetable is not shown.
- An alert that names only a mode is not used; the slice carries no route types.

## Evidence

On 2026-12-24 MBTA's feed held 1,897 trips and all 1,897 were in the loaded timetable. BART's
held 80 and none were, because the timetable BART publishes that day begins 2027-01-11: a plan
for that date is told its date is outside the calendar, not given a wrong train.

## Addendum, 2026-12-27: every keyless feed is asked, where its ids are the timetable's

BART and MBTA were the only ones named. The scope says "where published", so every live feed the Mobility
Database lists for a loaded agency was looked at, each asked once or twice, and its ids compared with
`gtfs.departures`, `gtfs.stations` and `gtfs.routes`.

| Feed | Trips | Alerts | What was seen |
|---|---|---|---|
| Santa Cruz METRO | yes | yes | 90 of 90 trips, 558 of 558 stops; the alerts' 6 stops and 10 routes too |
| Emery Go-Round | yes | yes | 15 of 15 trips |
| MVgo | **not yet** | yes | both empty on a Saturday evening; loops, see below |
| Mountain View Community Shuttle | yes | yes | no trip running; both stops of its alerts |
| SMART, Wilsonville | yes | yes | 2 of 2 trips |
| Yamhill County | **not yet** | yes | 2 of 2 trips; loops, see below |
| ClackCo Connects, Clackamas | **no** | yes | the live trips are of the vendor's own timetable: 0 of its 67 trips, 169 stops and 4 routes are in the loaded one |
| Sandy Area Metro | **no** | yes | the same: 0 of 130 trips, 259 stops and 6 routes |
| Washington Park Shuttle | needs a key | yes | empty |

- **A trip feed whose ids are another timetable's is not named.** It answers, and can amend nothing. Its
  alerts are named where they are for the whole agency, as all five seen were. One for a stop or a route
  would be left out, because the id is not known here.
- **A loop calls twice at a stop, and an update names the stop twice.** The two are taken in order, each for
  the departure it is about; where the trip ends at the stop the timetable has one departure there, and the
  return is nobody's. With the last for all, Emery Go-Round's 19:00 from MacArthur, on time, was
  "+40 min". That is right where a feed lists the stops a bus has passed, as Emery's does. One that drops
  them leaves only the return, which nothing here can tell from a late departure: the timetable keeps no
  `stop_sequence`. So the trips of MVgo (63 of 70 end at a stop they left) and Yamhill (42 of 98) are not named until
  somebody has seen theirs with a bus on the way.
- **Left out because they need a key**: VTA, San Francisco Bay Ferry, VINE, RideKC and Tillamook (the
  vendor's), Muni, Caltrain and Tri Delta (511.org's), TriMet with the Portland Streetcar, and Marin
  Transit. **Valley Metro**, Phoenix's only agency, is listed as needing none, and its address carries an
  `apiKey` that no page of the agency's was found to give out. It was not called and is not committed.
- **Left out because it is down**: C-TRAN's trip updates answered 521.
- For every other loaded agency the Database lists no live feed.
- `longrun region-terms` writes the addresses into a loaded region. A build does too, and loads every
  timetable again.
- **`live_at` was set when the feed amended any departure of three days, on the board or not.** A bus that
  had already gone made the scheduled times after it "live", which reads as on time. It is now set only
  for a time that is on the board, or a cancellation. Otherwise the board says "scheduled times: the live
  feed names none of these departures", which is also what a feed with other ids gets.
