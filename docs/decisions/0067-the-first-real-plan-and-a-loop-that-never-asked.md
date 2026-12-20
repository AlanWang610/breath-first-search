# 0067 — The first real plan ran in under thirty seconds, and the loop never asked

Status: **accepted**, M28, 2026-12-19. A measurement, written down whatever it said, as the
M27-M32 roadmap asked; and one question it raises that is the person's to answer.

## Context

Scope §1's first sentence - a request in words becomes a verified route - had never been run.
Every golden starts from coordinates or a GPX and runs with no model (ADR 0015), and §6.4's
~180 s budget had been cited per component (ADR 0003, 0005, 0033) and never for a whole plan.
M28 ran it once, with a real model, against the kcmetro graph M27 and M30 rebuilt on this
machine:

> Tomorrow at 8am I want to run from Westwood, Kansas to the Nelson-Atkins Museum, staying
> off Ward Parkway.

Read by `anthropic:claude-sonnet-5` on 2026-12-18 as: from Westwood, to the Nelson-Atkins
Museum, 2026-12-19 at 08:00, avoid Ward Parkway. It planned: 3.66 km, one round, complete,
every coverage line accounted for, with the Nelson-Atkins' grounds hours read at tier 4. That
plan is the golden `kc-say`.

## What it found broken, fixed in M28.2

Five things, each found only because a real plan ran: token usage recorded as zero on every
live call (pydantic-ai's `usage` became a property); "avoid Ward Parkway" closing a
*neighbourhood* five kilometres away rather than the boulevard; the sheet saying "no router
answered" on a routed plan; a recorded geocode refusing to replay without a contact string;
and a router's "no route" answer never being recorded, so its replay was a `CacheMiss`. The
commit message has each.

## Timing, against §6.4's ~180 s

The same sentence, timed per loop step on 2026-12-19 with every source live except the two
model readings, which replayed from the cassette:

| step | seconds |
|---|---|
| read the sentence (replayed) | 0.00 |
| geocode two names (Nominatim, live) | 0.66 |
| resolve the avoid into an area (ways layer) | 0.37 |
| route, then score the opening route: 21 scorers, `gpx_verify`, live forecasts and DOT feeds | 12.85 |
| propose a detour (router), twice | 0.09 |
| score the one candidate and arbitrate | 8.98 |
| finish the plan | 0.00 |
| **whole command** | **23.2** |

The first run, which made both model calls for real, took **28.9 s**; the two readings cost
about six seconds between them. No scorer took longer than 2.0 s (`closures`, which fetches
two DOTs' work-zone feeds). Forty-eight further plans across the same ground, below, took
15-34 s each without a model.

**So a plan is about a sixth of the budget**, and the budget's headroom is in the scoring
pass, which runs once per candidate: five rounds of one candidate each is roughly 13 + 5 x 9
= 58 s before any model call.

## The loop never stopped to ask

The roadmap asked for the `needs_input` path to be driven once by a real plan: a same-tier
trade-off asked, answered, and auto-locked (ADR 0019). It could not be. **73 arbitrations
over 48 real plans** - twelve endpoint pairs on the kc-stateline ground, each at 05:30, 07:00,
12:00 and 16:30 on 2026-12-20 - **asked zero times.**

| | |
|---|---|
| candidates in every field | 2 - the route and one detour |
| settled by a hard-flag count (never close, by design) | 24 |
| settled within a tier's weighted sum | 49 |
| smallest within-tier gap | 0.155, against `TRADEOFF_MARGIN` = 0.15 |
| median within-tier gap | 1.4 |
| median comfort-tier sum of the better route | 55 |
| original route kept / a detour adopted | 48 / 25 |

Two properties of real data, not of the code, explain it:

1. **The margin is absolute and the sums are not.** `TRADEOFF_MARGIN` is 0.15 of weighted
   severity, chosen when the goldens were synthetic and a route carried a handful of flags.
   `kc-say`'s 3.66 km carries 81 `stop_density` flags on its own, so a comfort sum is tens
   to a hundred, and 0.15 of that is a rounding error. Every comfort-tier decision was a
   "win".
2. **A field is two.** A detour has three or more waypoints, and GraphHopper's alternative
   routes need exactly two, so each round compares the route with one candidate. "The best
   two are close" can only ever mean "the detour is about as good as the route".

The path itself is tested: `test_loop.py::test_a_parked_job_resumes_from_disk_and_locks_what_was_chosen`
parks a job, resumes it from disk and checks the lock, and `test_api.py` reports a parked
job with its question and refuses an answer that was not on offer. What no real plan has
shown is that it is ever reached.

## Decision

**Nothing about when to ask is changed here.** How often a runner is interrupted is a product
decision, and it belongs to the person this tool plans for. The options, for that decision:

- **A relative margin** - close means within some fraction of the larger sum. At 2% it
  would have asked on 16 of the 49 within-tier decisions above, at 5% on 19 - stopping 8
  and 11 of the 48 plans respectively. From never to one plan in four or six is the range
  this one number spans, which is why it is the person's.
- **Compare the span, not the route.** A detour changes a few hundred metres, and the rest of
  the route's flags are common to both candidates; comparing only the span's flags would put
  the gap on the scale of what actually differs.
- **More than one candidate per round**, so a field can hold two detours that differ in kind.

Each of them changes which routes the goldens choose, so whichever is picked is re-recorded
and its diff read, not slipped in.

## Revisit when

The person decides how often they want to be asked - or a real plan parks on its own, which
would show the margin is reachable and this ADR's numbers were one city's.
