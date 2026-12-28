# 0113 — What is said of a stop comes from its date, and of a hospital from its door

Status: **accepted**, 2026-12-25. Follows
[ADR 0065](0065-a-departure-is-read-from-the-timetable-at-the-eta.md),
[ADR 0078](0078-places-from-overture-and-water-a-person-can-drink.md) and
[ADR 0088](0088-a-region-builds-refreshes-and-loads-without-touching-another.md).

## Context

A review of six freshly loaded regions made plans on them (results/90). On Christmas Day the board
under a Phoenix finish said "nothing runs at McDowell Rd & 14149 West" and the plan said
`finish_served: true`, because a Friday is a weekday. In Kansas City the feed began on 3 January, the
board said so, and a finish on 28 December was served. Saint Luke's Hospital was at the runner's
elbow, and the nearest urgent care was given as 1,268 m away.

## Decision

**Whether a stop is served is asked of the timetable, for that date.** Served means something leaves
within a board's two hours of the runner getting there. So `finish_served`,
`finish_after_last_departure`, the bailouts, the start-time table and the boards are one answer. The
flag uses the board's own words. The start-time table asks about the stop at the finish, as the sheet
does. It used to ask whether any stop along the whole route was in service.

**A date outside a feed's own calendar is not known.** It is not served, and it is not unserved: the
value is empty, there is no flag, and the coverage entry and the sheet give the feed's dates. A
bailout passes over such a stop and says that it did. A feed with untimed stops can say yes and
cannot say no.

**The day-type summary answers only where no timetable of the stop is at hand**: a corridor frozen
without one, a stop its slice left out, a region loaded before departures were. `in_service` is
that summary, and nothing else reads it.

**A `calendar.txt` row counts by its days, like a date.** VTA writes New Year's Eve as a row that
starts and ends on it, and 91 stops had a last weekday departure of 24:25. A service's days are its
pattern from first to last, less those taken away and with those added, and `ORDINARY_SHARE` is asked
of them all. A stop that only a holiday's service calls at stays in the table with no ordinary
departure, because its date's timetable has one.

**A feed that has not begun, or has ended, says so** in `region-status` beside "current". It is still
current: fetching it again gives the same file.

**A place drawn as a relation is loaded**, `multipolygon` or `site`, at a point a runner can come to:
the emergency entrance where one is mapped, else the main one, else any other, else the point of the
outline nearest its middle. Its id is `-(3,600,000,000 + relation id)`, Overpass's own offset. A node
or way of the same kind and name in the outline is the same place, and is the one kept, unless only
the relation says it takes emergencies.

**Urgent care is a place, once.** An Overture `emergency_department` has to be named as one: of 257,
135 are physicians, wards, laboratories or a pet hospital. A clinician's degree in a name is not a
place in any category. An emergency room within 150 m of a hospital is that hospital's, and two
medical places of one name within 400 m are one campus, and two of OSM's only where the names say the
same: a hospital inside another's name is not that one. A name inside a name was enough at first, and
the nearer was kept, so Legacy Emanuel in Portland was lost to the children's hospital beside it and
Washington Hospital in Fremont to an urgent care that shuts. The sheet names the nearest, with its
distance, under "Getting out".

**A trip is on a board once**, at the asked stop where it calls there. A live plan's slice keeps every
trip id for that. A fixture still names only the trips of feeds that can be asked live, so without
ids only one line at one minute is folded.

**A stop where one agency has nothing is asked of the others that call there** (2026-12-26, reviews
#145 and #148). The agencies of a
city share poles, and each publishes a stop of its own at one. The board was the nearest stop's alone:
in Kansas City "nothing runs at ON OAK AT 12TH" on a Sunday, by Johnson County's six weekday departures,
where the city's own feed has 153 and did not cover that date yet. Where the asked agency has nothing,
the nearest stop of each other feed within 150 m is asked. One with a departure is the answer; one that
cannot be read makes it "not known"; of several with nothing, the one that says when the next bus is.
Where the asked agency has a departure the board is its own, and does not list the others' buses.
At the two ends of a line every other stop within 1 km is asked as well, of any agency
([ADR 0146](0146-a-stop-is-the-one-that-serves-and-the-one-that-was-meant.md), 2026-12-27).

## Cost

OHSU's emergency room in Portland is in Overture only as its physicians and wards, and OSM tags the
hospital `emergency=no`. It is not listed any more; the nearest that is, the VA's, is 540 m on.
No other emergency room was lost.

A 50 km plan through San Francisco spends about two seconds more, once, asking the database when
things leave the stops near it. The nearest eight to each segment are asked first.
