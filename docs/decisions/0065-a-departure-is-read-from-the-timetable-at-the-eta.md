# 0065 — A departure is read from the timetable at the ETA, and GTFS-RT is not built

Status: **accepted**, M26, 2026-12-02. Amends ADR 0043.

## Context

Scope §7.7 names `transit_at(point, time)` — *"departures at start/end/bailout points"* — and
`bailouts` and `transit` asked only "is a stop here useful at this hour". ADR 0043 declined a
departure board on four obstacles: no seam for a lookup by stop and time, GTFS-RT being two
data paths, a day-keyed cache that cannot hold a 30-second answer, and RT cassettes as a
redistribution question.

All four were about **live** departures. A plan is made for a date ahead; a live feed describes
the next hour. What a runner deciding at 32 km wants on the day they plan is the *schedule*:
"the nearest station is 1.9 km away and the next train leaves at 18:12". So the question this
decides is narrower than 0043's, and three of its four obstacles fall away.

## Decision

**A departure is read from the agency's static GTFS schedule, at the time the runner would
reach the stop. GTFS-RT is not built.**

- **Three stages, each doing what only it can.**
  - A region build loads the timetable *by service*: `gtfs.services`, `service_dates`
    (removals kept), `stations` and `departures`. These are boardable stop times only, never
    `pickup_type=1` or a trip's last stop. The date is unknown at build time, and resolving
    every date would multiply the rows by 150 to 365.
  - `freeze-fixture` writes the slice a fixture's stops use as `transit_timetable.json`:
    deterministic, one departure per line.
  - A plan resolves which services run on its date and reads the board. It is pure, with no
    I/O after loading.
- **Its own seam, not a `LayerStore` method.** `Timetable` is injected on
  `ScorerContext.timetable` as ADR 0014 injects `FeatureSource`. A plan always reads files, so
  a PostGIS implementation would be code nothing calls. Coverage survives the bypass: a
  `DepartureBoard` carries `checked`, a reason from a closed set and a vintage, as a
  `JurisdictionAnswer` does.
- **The calendar decides validity, not `feed_info.txt`.** BART v72 declares 2026-01-12 to
  2026-08-30, and its own calendar rows run to 2027-01-10. A date inside the calendar is read;
  a date outside the declared window carries a caveat. A date outside the calendar is
  `date_outside_calendar`, naming the window. `boston-winter` pins that case.
- **A clock that differs is refused, not converted.** GTFS times are the agency's wall clock
  and an ETA is the route's (ADR 0045). They are compared only when the agency's offset on
  that date equals the route's, resolved for the stop's own time and place (ADR 0008).
  - GTFS measures a service day from "noon minus 12 h", so on the two DST-change days a
    board can be an hour out. That is ADR 0008's kind of caveat.
- **The walk.** A board is read at ETA plus the straight-line distance to the stop at
  1.2 m/s. That is slower than an ordinary walk, because it is the walk at the end of a run.
- **What a board shows.**
  - A station's platforms, and any stop of the same feed within 150 m, board together.
  - The next three departures per route and direction within 120 minutes.
  - The last train tonight; tonight ends at 04:00.
  - When nothing falls inside the horizon, the first departure after it.
- **Boards are a sibling list, not measurements** (`ScorerResult.departures`, ADR 0027's
  argument). No `measurements_hash` moves for a board; a waypoint's `detail` and the sheet
  carry it.
- **The cache is untouched.** There is no plan-time fetch, so obstacle 3 does not arise.
- **A dense corridor is sliced to the stops its plan asks about.** A bus network's 400 m is
  hundreds of stops: boston-winter has 291, whose slice is 16 MB, twice the fixture headroom.
  `freeze-fixture --timetable-for PLAN.json` slices only the stops that plan asked boards for.
  Which stops a plan asks about does not depend on the timetable, so the slice covers it.

## Defaults taken, and why

- A region with no loaded feed reports a `null` vintage rather than "unavailable". It loaded
  nothing, and that is not a missing layer.
- Constants: 1.2 m/s, 120 min, 3 per line, 150 m, 04:00. Each is named beside the code that
  reads it.

## Consequences

- `transit_at` leaves `ABSENT`; `longrun transit-at` is its CLI half.
- `bay-urban`, `loop-bayarea` and `boston-winter` carry slices, committed on the grants ADR
  0066 records.
- `gtfs-realtime-bindings` stays out of the dependency set.

## Follow-ups, deliberately not done here

- **The per-stop summary over-claims alternating services.** BART's two Saturday services run
  on alternate weeks and both say `saturday=1`, so Embarcadero's Saturday count is their sum:
  351 where a resolved Saturday has 156 per platform. M26.15 fixed the other over-claim, the
  drop-offs and trip ends. Fixing this one means summarising a representative resolved date
  per day type, and every such rule tried disagreed with the summary's rule that an added date
  does not widen a service its calendar describes. That is a decision, not a patch. The board
  resolves the date and is exact.
- **Date-precise `in_service`.** `transit` and `bailouts` still ask the summary whether a stop
  is running. They could ask the board instead.
- **A board at the start** ("arrive by"), `frequencies.txt` expansion, interpolating untimed
  stop times, and converting between clocks. Each is a reason code today, never a wrong answer.
- **The UI.** `plan.json` carries the boards; the web client does not render waypoints yet.

## What would make us revisit RT

The same as ADR 0043's: a same-day use case, and an agency RT feed whose terms grant
redistribution, so it could be recorded and tested.

## Addendum, 2026-12-24

GTFS-RT is built, for a run in the next two hours and for alerts, and `frequencies.txt` is
expanded (ADR 0079). Everything else here stands.

## Addendum, 2026-12-26: whose buses are not on the board

Where one agency at a shared pole could not be read and another had departures, the other's were
shown and the first was not named. In the week before Kansas City's own calendar began, Union
Station had two suburban buses and no word of the rest; so had San Francisco's stations of BART.
A board now carries `not_read`, one reason for each agency at the pole that is not on it, and
`boards_near` lists the nearest stop of every agency, past its limit of stations if need be.
