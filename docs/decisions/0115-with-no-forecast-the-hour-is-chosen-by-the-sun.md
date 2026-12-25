# 0115 — With no forecast the hour is chosen by the sun

Status: **accepted**, 2026-12-25. Amends
[ADR 0069](0069-the-planner-takes-an-hour-from-the-window-and-says-why.md).

## Context

ADR 0069 compares hours by heat first, and an axis with no data ties. Past the end of the forecast
heat always ties, and what decided was the next thing that differed: how many shops are open. A
48 km loop in Portland on 24 July with a window of 05:00 to 10:00 was given 10:00, for its 541 open
shops, with 91% of it in the sun. The reason did not say that nobody had looked at the heat.

## Decision

**Where no hour in the window has a temperature, the sun stands in for heat.** The order is then:

1. minutes past a time limit;
2. minutes in the dark, unless the profile accepts it;
3. minutes with the sun more than 45 degrees up, in steps of ten;
4. a finish with no transit;
5. the runner's own setting for sun;
6. where the run is out in that high sun at all, the mean clear-sky irradiance, in steps of 25 W/m2;
7. open shops, and then the earlier hour.

The sixth is for runs longer than the high sun lasts. A 94 km loop on 17 July is out in all 388
minutes of it from any start after 05:00, and the shops chose again: 08:00, to finish at 20:00. It is not for a cool
day: tried on every day whose noon passes 45 degrees, it had a run on 6 March leave at 06:30 to keep
out of a weak sun.

**Which side of the runner's sun setting a day falls on is read from its noon.** The setting has one
weight for cool days and one for hot ones. With no temperature, a noon sun of 45 degrees or less is
taken for a cool day. That is the season and not the weather.

**The reason begins "chosen without a heat forecast"** and gives the minutes and the share in the sun.
Where any hour has a forecast nothing changes: hours without one are set aside (ADR 0090).

The start is still only the best guess for that day. The coverage says when to refresh the plan, and
a refresh with a forecast is scored on heat.

## A climate normal: what it could add, and why there is none

NOAA publishes 1991-2020 normals for every hour of the year, by station, with no key: temperature
and dew point, each with its 10th and 90th percentile, cloud and wind
(<https://www.ncei.noaa.gov/data/normals-hourly/1991-2020/>, read 2026-12-25). They could add three
things the sun does not know:

* **Where the heat of the day is.** The hottest hour of a normal 17 July at Kansas City's airport is
  15, and of 24 July at Portland's 16, by the file's own hours. The high sun is centred well before.
* **How hot a place is for its sun.** Those two hours are 30.9 C with a dew point of 20.4, and 27.7 C
  with 12.4.
* **How far a day can be from it.** The 10th and 90th percentiles are 25.6 and 35.6 C in Kansas City,
  and 21.7 and 34.4 C in Portland.

The third is why it is not built. The spread at one hour is as wide as the day's own rise, so a
normal cannot say whether that run will be over a floor, and scope 8.3's floors are what a WBGT is for
here. Printed where a forecast is printed it would be taken for one. For ordering the
hours of one morning, which is all this decision does, it agrees with the sun: both rise from
dawn to past noon.

If it is built, it should order hours and settle the side of the sun setting, with the 90th
percentile as a sentence about a hot year's day. It should never raise or clear a heat flag.

## What was measured

| Run | Window | Before | After |
|---|---|---|---|
| Portland, 48.4 km, 24 July | 05:00-10:00 | 10:00 | 05:30, 68 min of high sun and not 338, 54% in the sun |
| Kansas City, 93.6 km, 17 July | 03:00-08:00 | 08:00 | 06:00, 77% in the sun and not 85%, done by 18:00 and not 20:00 |
| Kansas City, 28.0 km, 6 March | 06:00-09:00 | 09:00 | 09:00: 3 min of high sun, and more shops |

## Revisit when

A window that reaches into the afternoon is chosen badly. When the high sun is over the air is at its
hottest, and this order does not know it. That is when a normal would be worth having.
