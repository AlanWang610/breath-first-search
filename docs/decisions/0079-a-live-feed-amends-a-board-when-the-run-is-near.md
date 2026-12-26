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
