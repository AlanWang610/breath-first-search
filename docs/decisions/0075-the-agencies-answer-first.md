# 0075 - NWS and AirNow answer without anyone setting anything up

Status: accepted, 2026-12-24. Amends ADR 0006 and ADR 0045.

## Context

Scope 7.4 names NWS as the primary forecast and AirNow and PurpleAir for air quality. In
practice an install nobody configured asked neither: NWS waited for `LONGRUN_NWS_USER_AGENT`, and
AirNow was passed over because its API needs a key. ADR 0045 also left an evening plan with no
weather at all west of Greenwich, because each request was one UTC day.

## Decision

**1. NWS is asked by default.** It asks that a client identify itself with a way to reach it. This
project's name and repository are that, so they are the default; a user can put their own contact
there, or blank it to turn NWS off.

**2. The provider that reaches the whole plan answers.** NWS stops at seven days. A site takes the
first provider whose hours cover the plan's first and last arrival, and a partial one only when
nothing better answered. `window_gap_entry` reports a partial gap as well as a whole one.

**3. Every UTC day the plan touches is asked for, one key each.** That closes ADR 0045's gap and
keeps every recorded key. The start-time sweep widens the days, not the choice of provider.

**A service that hangs or breaks is asked once a plan.** A timeout, a refused connection or a 5xx
from NWS, AirNow, the FCC's tiles or PurpleAir is remembered on the plan's budget and the service
is not asked again until the next plan (`outage.ask`). Asked by default and hanging, NWS cost ten
seconds a site for every scorer that wanted weather, and a 95 km plan ran out of time with hazards
and closures unscored. A 429 counts with these; any other 4xx is about one place and stops nothing.
Nothing stands behind Open-Meteo, so its forecast and its air quality are each asked twice before
they are given up. What the cache already holds is served either way.

The rule holds for every live source, not only the weather (`core/data/outage.py`). An agency's
feed is counted by its host, because one portal serves many agencies, and Open-Meteo's forecast
and archive are two hosts given up on apart. One host that hangs is that host's trouble, and
several are usually the network's: once a plan has lost 30 seconds to requests that never came
back, every other service is asked once, for five seconds at most. No request waits longer than
the plan has left. And the scorers a runner's safety rests on -
legality, traffic, crossings, hazards and closures - run before the rest, so what a plan runs out
of time for is the weather and the view. With every service hanging at once, a 22 km plan in San
Francisco still scored all five.

**4. AirNow is read from its files.** `files.airnowtech.org` publishes, with no key, the
reporting-area forecasts and observations (`reportingarea.dat`) and every monitor's hourly
concentrations (`HourlyAQObs_*.dat`), and keeps each day's. Checked 2026-12-24: dated directories
back to January answered, and today's hourly file is about two hours behind.

* `us_aqi` is the agency's forecast for the day where it published a number for an area within
  50 km, else Open-Meteo's model at the arrival hour. `modelled_us_aqi` is always there: a day's
  forecast has no hours in it. `aqi_source` says which was used.
* `observed_pm2_5_ug_m3` is the nearest monitor's latest reading within 40 km, with its time.
* AirNow's data-use guidelines ask for credit to the agencies, that the data be called
  preliminary, and that forecasts not be altered. The coverage lines name the agency and say
  preliminary, and an agency that published only a category is reported as only a category - in
  the route summary too (`worst_forecast_category`), where the number beside it is the model's.
* A monitor reads slightly below zero in clean air (63 of 1275 did in one hour of 2026-12-24).
  That is reported as zero.

**5. PurpleAir is asked only with the user's own key** (`LONGRUN_PURPLEAIR_API_KEY`). Readings get
EPA's extended correction: linear up to a raw 570 (Barkjohn et al. 2021), quadratic from 611
(Barkjohn et al. 2022), because the line alone reads low in heavy smoke. The coverage line says
when the sensors were read, since a cached answer is replayed for the plan's date. Its terms forbid passing the data on, so
`freeze-cassette` never records it and the cassette allow-list forbids it. Nobody here holds a
key: the client is tested against the response shape PurpleAir's community pages show and has
never been run live.

## ADR 0045 said air quality could not be recorded again

It can. Open-Meteo's air-quality API answers for past dates (2026-01-15 and 2026-07-15, asked on
2026-12-24), so the evening hours the goldens lacked were recorded rather than given up. With the
hours there, `AirSite.at` no longer clamps to the nearest hour it has: more than an hour away is
no reading.

## What would make us revisit

Reporting areas are matched by distance to a centre point. AirNow also publishes their
boundaries; if a route is ever matched to the wrong metro, that is the fix.

## Addendum, 2026-12-25: a day a service does not have is not asked for

A 4xx "stops nothing" was right about places and wrong about days: Open-Meteo refuses a day past its
range with a 400 at every site. That is now remembered for the plan, and a day known to be out of
reach is not asked for ([ADR 0114](0114-a-day-no-service-has-is-not-asked-for.md)).

## Addendum, 26 December 2026

**The file writes the hour of a morning with one digit** (`3:00`). Only two-digit hours were read, so
from midnight to ten o'clock local time no monitor was asked for, and the plan said that no agency
reported an observed AQI, while one in west Phoenix read 142 ug/m3.

**A run past midnight has two dates**, and each segment takes the forecast of its own. The sheet's line
gives an agency's category beside the number, since the number may be a model's.
