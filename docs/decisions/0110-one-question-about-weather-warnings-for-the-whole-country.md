# 0110 — Weather warnings are asked for once, for the whole country, and placed on the line here

Status: **accepted**, 2026-12-25. Amends the addendum on weather warnings in
[ADR 0011](0011-hazards-are-comfort-tier.md).

## Context

ADR 0011 made a flood or red-flag Warning in force during the run a hard flag that fails check 12.
So the plan has to find every one, and it did not. Each of these was seen on api.weather.gov on
2026-12-25:

* NWS was asked about a point every 30 km. Flood warnings are drawn round a river. On a short line
  only its two ends were asked, which on an out-and-back are one place, and a warning over half of
  the run was not found. The plan said check 12 `passed`.
* Red-flag warnings, watches and coastal floods have no outline. They name zones or counties, and a
  zone the line enters between two points was missed the same way.
* "Nothing in force" was taken for an all-clear up to a week ahead. Of the 1,194 flood and red-flag
  warnings NWS issued in the week before, the earliest came 69 hours before what it warned of.
* A warning that has been called off is mostly sent as a `Cancel`, and sometimes as an `Alert` whose
  VTEC line says `CAN` or `UPG` and whose headline says so in words.

## Decision

**One request, `/alerts/active`, for every flood and fire-weather event by name.** It is about
100 kB for the country. What is on the line is worked out here: by the outline where a warning has
one, and by the zones the line runs through where it has none. Every candidate line and start of a
plan reads the one answer.

**The zones are found by walking the line.** NWS says which zones the middle of a stretch is in and
gives their outlines; what is left of the line is asked about in the same way until nothing is.
Only the kinds of zone that some alert names are looked up, and forecast zones always. Outlines are
kept for the month. On live lines: 5 requests for 7 km, 10 to 14 for 73 km, 15 for 95 km, in one or
two seconds, and none for the next line over the same ground.

**What was not answered is named by its kilometres.** Ground over the border, or whose zone could
not be read, has a coverage row of its own that is not checked, and check 12 is a skip. A marine
zone counts as an answer: a bridge over the bay is in no zone on land.

**Silence is an all-clear for three days ahead (`WARNED_AHEAD_DAYS`), counted from the real day.**
Past that check 12 is a skip, and it says from which day to look again. What *is* in force is still
flagged up to a week ahead, since a river's warning can name an end five days off. A run that is
over is not asked about.

**An event ends at `ends`; at `expires` when no end is given; and not at all when the VTEC line gives
its end as zeros**, which is how NWS writes "until further notice" beside a null `ends`. A message
whose VTEC is only `CAN` or `UPG` is not a warning. `EXP` is sent up to an hour ahead and names the
end, so it stands until then.

**A replay is read as of the day it was recorded.** A plan made `--offline` from the runner's own
cache is not a replay: it is made today, and an answer over half an hour old clears nothing.

## Consequences

* The recorded question changed, so older recordings are not found. They were answers to "what was
  *sent* on that day" and never showed that nothing was in force. The goldens kc-say and
  loop-bayarea are dated in the past and cannot be recorded again: check 12 is a skip there.
  kc-long-loop was recorded on the day before its run.
* `freeze-cassette` records the warnings as well.
* A new event type with "flood" in its name would not be asked for.
  `tests/contract/test_alerts_live.py` compares the list with NWS's own.
* **Not covered:** Storm Surge Warning, Extreme Fire Danger and Fire Warning. Scope 7.6 names flood
  and red-flag warnings. Outside the United States nothing is asked.
