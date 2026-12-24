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
  preliminary, and an agency that published only a category is reported as only a category.

**5. PurpleAir is asked only with the user's own key** (`LONGRUN_PURPLEAIR_API_KEY`). Readings get
EPA's correction (Barkjohn et al. 2021). Its terms forbid passing the data on, so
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
