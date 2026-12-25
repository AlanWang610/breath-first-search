# 0067 — The first real plan ran in under thirty seconds, and the loop never asked

Status: **accepted**, M28, 2026-12-19. A measurement, written down whatever it said, as the
M27-M32 roadmap asked; and one question it raises that is the person's to answer.
**Answered 2026-12-20 (M33): the planner never asks** - see the last section.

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
would show the margin is reachable and this ADR's numbers were one city's. (The person
decided: never. See below.)

## Decided, M33 (2026-12-20): the planner never asks

The person answered the question above, and with none of its three options: **the planner
never stops to ask.** A plan is something a runner starts and comes back to, not a
conversation they sit through, and a pause that never fired in 73 real arbitrations was
machinery kept for a moment they did not want.

**So a close call is settled, and said.** Scope §8.4's rule was that a same-tier conflict is
never resolved *silently*. ADR 0019 read that as "resolved by the runner"; this reads it as
"resolved where the runner can see it":

* `compare` finds a close call exactly as before - the first difference falls in a tier's
  weighted sum and below `TRADEOFF_MARGIN` - and now returns the better side as `winner`
  **and** the `TradeOff`. `Arbitration.needs_input` is gone; `Arbitration.close` says a
  trade-off was recorded.
* The loop adopts the winner under the same strictly-better rule as any other round (ADR
  0019's tie consequence stands), so a close call the route wins keeps the route and a close
  call a detour wins adopts it and locks the span as the loop's own, like every round.
* `TradeOff.chosen` records the label kept, and `TradeOff.passed_over` the other. Both
  sheets and the UI panel read **"Close calls the planner settled"** - "kept alternative 1
  over original", then the comparison - where they used to read "Choices left to you".
  Disagreeing is an edit: select the stretch and **Replace this stretch**.

**Removed, rather than left unreachable:** the `needs_input` plan and job status;
`PendingQuestion`, `Scratchpad.question`, `.answers` and `.questions_asked`; `agent.loop.answer()`
and the `resume` path through `plan_route`; `JobRunner.resume`; `longrun resume`, and
`longrun jobs`, which listed stored jobs so a runner could find the one waiting on them;
`longrun plan`'s exit code 6; `POST /api/jobs/{id}/resume`
and `JobView.question`; the Job panel's question and its buttons; and in-context elicitation
(`core/preferences/elicitation.py` and the `questions` call site), which was the other half of
the same pause. That leaves four model call sites - intent, the trade-off sentence,
preference proposals and tier-4 extraction (ADR 0015's addendum). `prompts.VERSION` is 3; the
trade-off prompt now tells the model the choice is made and its sentence sits beside it.
Recorded readings carry the version in the value, not the key, so the goldens replay
unchanged, and none of them ever parked.

**Stored state from before still opens.** A plan saved as `needs_input` loads as complete,
with its trade-off's `chosen` empty and the sheet saying "not recorded"; a job scratchpad
saved as `needs_input` loads as failed, because nothing will resume it and it never wrote a
plan. An old `question` key is dropped like any unknown one.

**`TRADEOFF_MARGIN` keeps its value.** It no longer decides whether a runner is interrupted,
only whether a decision is labelled close on the sheet - so the "Decision" options above are
no longer the person's call about interruptions. They are a question of what counts as
close enough to mention, and any of them would change sheets, not routes.

The two tests "The path itself is tested" cites were removed with the path.
`test_loop.py::test_a_close_call_is_settled_and_recorded_rather_than_asked` and
`test_a_close_call_keeps_the_route_when_the_route_is_ahead` replace them, one for each side
winning.

### Revisit when

The runner asks to be asked. Rebuilding the pause would be the whole list above, and
nothing in this change made it harder than it was in M7 - but it should come back from a
request, not from a scope line.

## Addendum, 2026-12-25: one street, several names

The scope's first example, San Francisco to San Jose avoiding El Camino, ran 16.4 of its 82 km
within 20 m of the street it was told to avoid. The street is "El Camino Real" in some towns and
"South", "West" or "East El Camino Real" in others, and only the bare name was closed. The sheet
did not show it, because sidewalks had no names then.

A name given without a compass point now closes every compass point's stretch of that street. A
name given with one still means that stretch. A name that matches nothing but starts one street's
name ("El Camino") is completed, and the plan says what it was taken for. The same run now has no
metre within 30 m of the street, at 82.5 km.

## Addendum, 2026-12-25: an avoided street can be crossed

Closing the whole strip shut the crossings with it. Palo Alto station to Stanford, 2.1 km across
El Camino, became 10.9 km, and the sheet did not say why. "Stay off El Camino" is about running
along it; nobody means that a run may not cross the road.

GraphHopper closes an edge that touches the area anywhere, so the area need not cover a street to
close it. Each piece of way within 20 m of the street, between one junction and the next, is now
sorted, and only a small shape on the piece itself goes to the router (`core/routing/street_block`):

- **Closed:** the street's own pieces, and what runs beside it for 30 m or more, such as its
  sidewalks and the other carriageway.
- **Twenty times dear:** a piece under 30 m along the street, near a junction with ways on both
  sides. A crossing is often staggered and needs those metres; no line wants them twice.
- **Open:** everything that crosses, over a bridge, under one or at grade.

A place that is not a street, and a polygon the runner drew, are closed whole as before.

Trips between random points in a box around each street, drawn on the live graphs without the
avoid, with the strip and with the pieces. A trip with no line is left out of the lengths: in Kansas
City two with the strip and one with the pieces, which is the start described below.

| Street | Trips | Mean length over the open line, strip | Pieces | Worst, strip | Pieces | Longest run along it, open | Pieces |
|---|---|---|---|---|---|---|---|
| El Camino Real, Bay Area | 40 | 3.35 | 1.03 | 8.8 | 1.58 | 688 m | 10 m |
| Ward Parkway, Kansas City | 60 | 2.15 | 1.03 | 8.6 | 1.69 | 1,681 m | 43 m |
| Massachusetts Avenue, Boston | 30 | 2.57 | 1.07 | 14.5 | 1.78 | 900 m | 6 m |
| Hawthorne Boulevard, Portland | 60 | 1.87 | 1.01 | 10.6 | 1.14 | 725 m | 15 m |

Palo Alto to Stanford is 2.1 km again. San Francisco to San Jose is 82.8 km, crosses El Camino four
times and runs along none of it.

**A start on the avoided street.** One Kansas City trip begins on a path that joins nothing but
Ward Parkway, and had no line at all. When no line exists, the named streets are made twenty times
dear instead of closed and the plan says so. A detour may then not put more metres on the street
than the line it replaces.

**What the sheet says.** How many metres of the route run along an avoided street and from which
kilometre, counting stretches of 30 m or more. And, when avoiding it made the router's line longer
than the runner's detour tolerance, both lengths. That takes one more router call a plan, and none
for a run of an asked-for length, which is as long as it was asked to be either way.

A route's cache key holds the area, so plans with a named avoid ask the router again. No other key
changed. Of the goldens only `kc-say` has one; its cassette was recorded again and its plan is the
same.

## Addendum, 2026-12-25: every street the name could mean

Larkspur to San Jose avoiding "El Camino" ran 38.8 km along El Camino Real. Larkspur has two lanes
called exactly "El Camino", so the name was never completed; one lane was closed, and the sheet
said nothing.

A name now closes every way it could mean: with or without a compass point, with or without the
kind of street ("Hawthorne" is Hawthorne Boulevard, "Main St" is Main Street), and, for a name that
says no kind, the longest street it is the start of as well as the one called exactly that. What is
said is held to: "West 63rd Street" is that part of it, "Main Street" is not Main Avenue. A name
that ends in a place, "Central Park" or "Loose Park", is that place and not the street beside it.

A street the runner did not mean costs a detour, and one left open is the road they asked to stay
off, so the wider reading is the default and the sheet always says what it was: which names, how
many pieces, and how many separate streets. "Main Street" from San Francisco to San Jose is 14.
The Larkspur line is now 107.4 km instead of 105.4, with no metre along El Camino.

The cap on a street is 600 km of it, not 4 km². It was there to keep the ground around a street
open, and only pieces of the street itself have been closed since the addendum above. A place or a
drawn polygon keeps the 4 km².

`kc-say`'s plan gained the one line that says this. Its area, and so its cassette, did not change.

## Addendum, 2026-12-25: every line drawn for a plan stays off what it named

A review of the three addenda above drew more trips and found seven faults.

**A redraw forgot the names.** A plan stores the names and not the areas they became, so
`edit reroute`, on the command line and in the app, drew as if none had been given: 868 m of West
Burnside on a plan made to stay off it. One place now turns names into areas and draws under them
(`core/plan/avoided`), for the loop and for a redraw alike, and what it had to do goes on the sheet
either way. A refresh draws nothing, so it keeps what the stored line's drawing said. The MCP tool
`alternatives` takes a `plan.json`, or names, and stays off them too.

**A piece that is partly along the street.** Pieces were closed, dear or open whole. 3.3 km of
trail was closed for the 41 m of it beside Broadway in Kansas City, and a 589 m trip in Phoenix went
1,532 m round a piece that was twenty times dear for 8 m. A piece with less than half of its length along the street now
costs twenty times for that part and nothing for the rest. GraphHopper prices an edge as a whole, so
it is one price that comes to the same, to the nearest halving. That trip is 589 m again.

**Only the street in the way is opened, and only where it is in the way.** When no line existed,
every named street was opened from end to end. Now each is tried alone, those that shut the run in
are opened within 500 m of its own points, and further only if that is not enough. The sheet names
the street and says how far. One Phoenix trip with thirteen such metres: 2,080 m with the street
open, 3,599 m staying off the rest of it.

**The names a cost is put down to** are the ones that were honoured.

**How far a name is looked for.** It was 3 km around the start and the finish. A run of an asked-for
length is now looked over as far as it can go, half of what it has to spare. Any other line is looked
along once it is drawn, and drawn again if a street of that name turns out to be in its way. The
database answers by name, so this costs little: 2.4 s for 25 km around Kansas City, 3.7 s for "Main
Street" over 50 km. Where that is more street than can be closed, what is within 3 km is closed and
the sheet says so.

**The metres on the sheet.** Steps along the street less than 10 m apart are one stretch, so a kink
no longer hides the rest. Held against PostGIS on lines between random points, measured there every
5 m without this code:

| Region | Median difference | Range |
|---|---|---|
| Bay Area, Boston, Kansas City, Portland, Phoenix (46 lines with metres along) | -0.1% to 0.0% | -41 m to +24 m, -1.5% to +1.6% |

One line in Boston is outside that: 35 m by PostGIS, and on the sheet no stretch of the 30 m it
takes to be listed.

**Was still open, and was worse than written here.** This said that a line could use the sidewalks of
Commonwealth Avenue in Boston for 413 m in the worst trip, and that the sheet said so. Those are the
outer sidewalks of its frontage roads. A review found a trip with 1,240 m on them, of which the
sheet listed 433 m. The addendum below closes them. Of the 66 trips drawn for the table, five more had 32 to 66 m left along the
street with nothing opened.

A request that names nothing sends what it sent before: no golden but `kc-say` changed a key.
`kc-say` was recorded again and its plan is the same.

## Addendum, 2026-12-25: which street a name means, and what is said when it means none

Two reviews asked for streets that are not there, for roads that have a number, and for names spelled
as people write them.

**A name is looked for only where the line can go.** "Broadway", in a part of the Ozarks that has
none, was closed in Melbourne, and "Highway 19" in Kazakhstan, and the plan said it had stayed off
them. The geocoder is now asked within the ground the run can use and nothing outside that is closed.
When what it finds there is a street, nothing is closed: it gives one block of it, and closing that
block left 3.7 km of Emanuel Cleaver II Boulevard open to a runner who had typed "Cleaver". The plan
says the avoid was not honoured and gives the street's name on the map.
A name that says it is a street or a numbered road is not put to it at all where the streets here
are loaded. Finding nothing, the plan closes nothing and says: *no street called Broadway was found
near this route, so it was not avoided*, on the sheet, in the plan's notes, on a reroute, and from the
MCP tools. A place that is closed is said to be closed as a place, and which one.

**A numbered road is its `ref`.** "Highway 19" and "Route 106" are MO 19 and MO 106; "US 71", "I-35"
and "Missouri Highway 19" say whose road it is and are held to it. A business route is another road.
Most of a state road has a ref and no name. One Ozarks trip has no line without Highway 19, which is
then opened and said to be, as any other street is.

**One spelling, for both sides.** `core/data/street_names` writes a runner's name and a map's the
same way: kinds of street, compass points, Jr, Saint, Mount and Fort, ordinals, accents, apostrophes,
"MLK". "Mass Ave" is in a small table under `adapters/`, because it names one street and no rule
gives it safely: a short word read as the start of a long one makes Hillsborough of "Hill Street".
What a runner said is still held to: "NE 5th Avenue" is not "SE 5th Avenue". Held against the 100,584 names in the six regions, 236 of
them became the same as another once spelled, each the same street written twice. The database folds
a name as Python does, and a test holds the two together.

**The street here comes before its namesake two towns on.** A 60 km loop avoiding "West Walnut
Street" closed the one in Independence and left open the Walnut Street it started on. Where no street
within 3 km of the run's own points has the name, one there that differs only by the direction is
the one meant, and the note says both things. Where the only street of that name is further off
than that, it is closed in case the line goes there, and the note gives the distance.

**A frontage road is part of the street it is named after, where it runs beside it.** "Commonwealth
Avenue Frontage Road" is the avenue, for closing and for the metres on the sheet, where half or more
of it is within 25 m of the avenue. By name alone, a service road that leaves for somewhere else
would be the street too, and by distance alone, a separate street close by would be.

* Commonwealth Avenue, 51 trips: at most 73 m beside it, counting out to 36 m. In 19 of the review's
  50 it was 100 m or more. The review's trip is 4,081 m, with none along the avenue, instead of 3,739.
* Divided streets elsewhere, looked at one by one: Redwood Highway; Jefferson, Washington,
  Saguaro, Palisades and Apache Trail around Phoenix; the Jamaicaway and Riverway in Boston; Troost,
  Meyer, Cliff Drive and I-35 in Kansas City; Columbia, Powell, Yeon, Naito and Barbur in Portland. The rule
  adds the frontage roads and unnamed footways and driveways. It touches one other named street:
  278 m of East Washington Street, which itself runs up to 14 m from Jefferson Street there.
* Frontage roads further away than that are left open: Troost's at 30 m, Meyer's at 28 m,
  Columbia's at 41 m, Apache Trail's at hundreds of metres.

**`alternatives` over MCP answers with lines, or with the reason there are none.** It closed again a
street that the plan had had to open, and returned an empty list. It now opens it as the plan does and
says so, and says how much of each line runs along it.

`kc-say`'s key did not change.
