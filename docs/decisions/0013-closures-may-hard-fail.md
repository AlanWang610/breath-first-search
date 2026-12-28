# 0013 — Closures may hard-fail a route; trail status and access hours may not

Status: accepted (2026-09-10). Gate 5 refined by
[ADR 0059](0059-tier-two-fails-a-route-only-along-a-drawn-line.md) (M20): at tier 2 a
record's confidence also says whether the publisher drew it, and only a drawn one clears.
Check 6 amended 2026-12-25: a feed that gave no answer skips it, whoever else answered. See the
addendum.

## Context

M4 lands the three scorers scope §7.6 names and nothing has implemented: `closures`,
`trail_status`, `access_hours`. Each returns a `ScorerResult` that may carry `Flag`s, and
two accepted rules in this repository point in opposite directions about whether they may
carry any at all.

**[ADR 0006](0006-open-meteo-for-air-quality.md)** decided that `air_quality` produces *no*
flags, because §8.3's threshold table has no air-quality row and *"inventing one would be
attaching a sign to a measurement — which §3.2 forbids a scorer to do."* §8.3 likewise has
no row for closures, trail status or access hours. Read as a general rule, all three M4
scorers emit nothing.

**`check_6_no_active_closures`** reads only *hard* flags — `verify/runner.py::_offenders_from`
filters on `FlagKind.HARD`. Its docstring says it is *"Skipped whenever the closures scorer
had no adapter to consult — reporting a pass would claim the route was checked against
closure data that was never fetched."* If `closures` emits no hard flags, then the moment an
adapter *does* answer, check 6 passes **vacuously** on every route — which is worse than
skipping, because it reports a verified pass that verified nothing.

Both cannot hold.

**A correction that dissolves the conflict.** ADR 0011 asserts that hazards *"appear
nowhere"* in §8.3 and that §8.4's safety tier lists *"legality, hard crossings, LTS 4 — and
hazards are not there either"*. Both claims are false. §8.3 line 285 reads
`| Legality / hazards | — | any |`, and §8.4 reads *"safety (legality, hard hostility, hard
crossings, **hazards**, time constraints)"*. ADR 0011 was accepted on that basis. Its
decision survives on its other arguments — see the erratum appended to it — but the relevant
consequence here is that **"no §8.3 row ⇒ no flags" was never the operative rule of this
codebase**, and ADR 0006's sentence is a correct statement about air quality generalised
past its evidence.

Three golden routes currently pin all three scorers as `checked: false`. Whatever M4 writes
gets frozen, which is exactly the position ADR 0002 described: *"leaving the tier unsettled
means the first golden route records an accident."*

## Decision

**Two independent tests decide what a scorer may emit.**

*A scorer emits `HARD` flags if and only if §7.9 gives it a check.* `legality` → check 5.
`crossings` → check 8. `closures` → check 6. `hazards` has no check and emits no hard flags,
which is the consequence ADR 0011 already drew for itself. The converse is what this ADR
adds: check 6 exists, so `closures` must be able to fail it or check 6 is decoration. A hard
flag is operationally defined by `VerifyReport.offending_segments()` feeding §8.1 step 9
back into rerouting — a finding with no route back to rerouting has no business being hard.

*A scorer may emit `SOFT` flags when the datum is a categorical statement by whoever owns
the ground, or a threshold §6.3 supplies.* A WZDx `all-lanes-closed`, an NPS `Closure`
alert, a posted gate schedule: the sign is already in the datum and reporting it is not
§3.2's forbidden act. US AQI is neither — it is a continuous index nobody has given this
project a line for — so ADR 0006 remains right about its own subject.

| scorer | kind | tier | severity |
|---|---|---|---|
| `closures` | HARD behind five gates, else SOFT | SAFETY / COMFORT | 1.0 hard; base × confidence soft |
| `trail_status` | SOFT only | COMFORT | base × confidence |
| `access_hours` | SOFT only | COMFORT | up to 0.9 × confidence |

**A closure is hard only if all five gates pass.** Each exists because of a real property of
real data — the Maricopa County feed carries 115 work zones, most of them lane closures on
highways no pedestrian is on, one of them running from 2024-10-22 to 2028-06-16.

1. **Pedestrian passage is actually removed** — `vehicle_impact` of `all-lanes-closed`, or a
   category naming a sidewalk or full closure. `some-lanes-closed` is never hard.
2. **It lies along the route, not across it** — within `CLOSURE_BUFFER_M` (20 m) *and* within
   `PARALLEL_BEARING_DEG` (30°) of the route's bearing. You can get across a work zone; you
   cannot get through 400 m of closed sidewalk. This is the gate that stops every Phoenix
   route flagging.
3. **Active at the segment's ETA**, not merely on the route's date. §7.6 signs the tool
   `closures(gpx, date)` and the flag is tested at arrival.
4. **Not a standing condition** — a window longer than `STANDING_CONDITION_DAYS` (180) caps
   at soft. A four-year work zone is either stale or a permanent reconfiguration OSM has
   already absorbed, and either way it is not an event to reroute around.
5. **Tier ≤ 2 and confidence ≥ 0.8.**

**`MIN_HARD_FLAG_TIER = 2` is the load-bearing consequence.** A verification gate that can
be tripped by a model reading a PDF is worse than no gate. `MAX_EXTRACTION_CONFIDENCE = 0.5`
already makes tier 4 provably incapable of clearing gate 5, so half this rule is enforced by
a validator written in M1; this states the other half.

**Confidence gates kind and scales severity.** `arbitrate` never reads confidence — `Flag`
has no such field and adding one would re-open ADR 0002's invariant that one higher-tier
flag beats any lower-tier evidence. So confidence acts through the two channels that exist:
it decides hard-versus-soft (gate 5), and it multiplies soft severity, following
`hazards.CONFLATION_CONFIDENCE`.

**`access_hours` is soft at 0.9 despite a locked gate being genuinely disqualifying.** An
arbitration tier is not a severity ranking; it is a claim of *incommensurability*, and SAFETY
means no amount of everything below buys it back. A gate is bought back by starting twenty
minutes later. §6.4 already files *"earliest start (e.g. gate opens)"* as a **request
constraint**, and §8.1 step 7's `start_time_optimizer` is the mechanism. So the scorer
surfaces a proposed start shift as a route-summary measurement rather than a reroute demand —
and deliberately does **not** write it into `PlanRequest.time_constraints`, or check 9 would
begin failing on a constraint the user never stated.

**`trail_status` is soft because a park alert is prose.** "Muddy", "bridge out", "lion
sighted" — sorting the disqualifying from the merely wet *is* inventing a sign. The escape
hatch is structural rather than textual: §7.10 says a jurisdiction is a *"Census GEOID or
PAD-US unit ID"*, so an agency adapter that sees a structured closure emits
`Feature(kind="closures")`. One hard-flag owner, one check, no classifier.

**Check 6 becomes fail > skip > pass.**

```python
if closure_offenders is None:
    return skip("no closure data available for this route")
if closure_offenders:
    return fail(closure_offenders)
if unanswered:
    return skip(f"no closure adapter for {', '.join(unanswered)}")
return pass_()
```

A closure found in a jurisdiction that answered is a fact regardless of another
jurisdiction's silence, so `requires=` alone — which skips whenever any entry of the kind is
unchecked — would throw that fact away. Partial coverage skips; a positive finding fails.

**No eleventh check.** §7.9 fixes ten, and neither `trail_status` nor `access_hours`
produces hard flags, so a new check would have nothing to read.

## Consequences

* Check 6 can fail a route and send it back to rerouting. It is the second check that can,
  after check 5.
* **Tier-4 extraction provably cannot fail a route**, by arithmetic rather than by care.
* Check 6 will report `skipped` on most real routes for years, naming the jurisdictions with
  no adapter. That is §12 working as written, not a regression.
* `trail_status` joins `POSITION_WEIGHTED` at `MAX_WEIGHT`: a trail condition is something
  you endure and it compounds with fatigue, where a closed road is categorical. It was
  previously in neither collection and so behaved as never-weighted by accident.
* `CoverageEntry.__str__` and the golden coverage digest grow `jurisdiction` and `tier`,
  without which the suite cannot regress-detect the exact thing §7.6 asks a plan to report.
* ADR 0011 gains an erratum. Its decision stands; its account of §8.3 and §8.4 does not.

## What would make us revisit

**A `confidence` field on `Flag`, consumed by `arbitrate`,** if severity scaling proves too
blunt an instrument — a 0.55-confidence tier-3 closure and a 0.95-confidence tier-1 one
currently differ only in magnitude.

**A WZDx profile with a real pedestrian-impact field.** Gate 1 reads `vehicle_impact` and a
tag heuristic because pedestrians are not what the schema is about; a field that named them
would retire the heuristic outright.

**An eval set (M6) showing runners reject routes that gate 4's 180-day line waved through.**
The number is a judgement about what a work zone *is*, and it is the least evidenced thing
in this document.

**A trail-status feed structured enough to classify without prose.** That would let
`trail_status` produce hard flags on its own terms rather than deferring to an adapter
re-emitting `kind="closures"`.

## Addendum, 2026-12-25: one feed does not answer for another

Check 6 asked whether each *jurisdiction* had been answered for, and one is when any of its
feeds answers. A city's own feed and the state's both cover the city and do not publish the same
closures. With the city's down, the state's empty answer passed the check, and the plan said the
route was clear of closures that nobody had been able to read.

**A feed that covers a place on the route and gave no answer makes check 6 `skipped`, by name,
even when another feed answered for the same place.** It does not matter whether the feed has
ever answered. The order is as it was: a hard flag still fails the check first.

* **Switched off for want of a key is not checked either.** It is named apart from one that
  failed, since setting a key is the runner's to do and an outage is not.
* **Each feed is named once**, however many jurisdictions it covers. Places that no source
  answered for are still named as places.
* A page read at tier 4 is not a feed: it is asked only where none answered, and the place is
  what is named, as a place where only a page was read, by a model.
* **When nothing answered for anywhere**, the reason still says which places, which feeds and
  which key. "No closure data available for this route" was true and told nobody what to do.
* **An adapter that cannot be imported is a silent feed.** Which places it covers is written in the
  module that did not load, so it is taken to cover any, is named, and check 6 is not passed.

So the reason has several parts, as in `not checked for every closure: no source answered for
Daly City (tiger:place:0617918); no answer from city.sf; switched off, with no key set for it:
state.511 (LONGRUN_511SF_API_KEY)`.

**Consequence.** Where a keyed feed covers the route and the key is not set, check 6 is skipped
until it is, even where a keyless feed has always answered. That was a pass before.

## Addendum, 2026-12-25: a state's feed does not answer for a town's streets

A feed can answer for a place and hold none of its streets. Missouri's and Kansas's cover Kansas City
and publish state highways, and check 6 passed over 28 km of city streets on their word. Partial
coverage skips, whether the part is a jurisdiction, a feed, or whose roads were read. **Check 6 is
`skipped` for a place whose own roads no source publishes**, and names it: `state roads only for
Merriam`. [ADR 0120](0120-a-closure-source-says-whose-roads-it-covers.md) has how
a source says what it covers.

## Addendum, 2026-12-25: a road shut along the line, by a record that may not fail it

Gates 4 and 5 say what may fail a route, and a city's portal and a closure of more than half a year may
not. They stay. But check 6 passed as well. On 28 December, North 12th Street in Kansas City, Kansas is
shut from 30 November to 11 January, by the Unified Government's own layer. A line along it had that as
one soft flag among others, and `no closure on this line` beside it. Three of the layer's seven full
closures in force that day run for longer than 180 days.

**Where a closure clears the first three gates and not the last two, check 6 is `skipped` and names it**:
where on the line, what is closed, from when to when, how long it will have been shut when the runner
gets there, and by whose word. An open-ended one and one with no dates are among them. It is neither a
failure, which gates 4 and 5 forbid, nor a pass, which would be false. The check was made and could not
be settled, so a plan with it has not passed. A hard closure still fails first.

**The runner is told in a warning**, in the same words. How old it is lets them judge: a street shut for a
year may be open, or gone. The flag is soft and its code is `closed_on_the_line`, so that it is not lost
among closures near the route. One closure that two sources give in the same words is said once.

**And a park beside the line does not count.** A place that no source answers for skips the check when
the line is in it. The managers of parks within 500 m are asked too, and one whose parks the line only
goes past is a coverage line and no more.

## Addendum, 2026-12-25: gate 2 is judged piece by piece

Gate 2 compared one bearing of the route with one of the closure, at the one place where they came
nearest. A run 138 m up that same North 12th Street that then turned off it crossed the closure's line at
the corner, and it was the next street's bearing that was compared: a cross-street, and check 6 passed. So
did a state's tier-1 feed, on a run 880 m along a shut street, and an L-shaped closure exactly under an
L-shaped run. Missouri has 270 m of Benton Boulevard shut for a bridge, and a run from one end of that to
the other was read as crossing it: where the two come nearest, the line crosses the street for 12 m.

**The two are compared every 2 m, wherever they are within 20 m of each other** (`_alongside.py`): the way
the line goes there against the way the nearest piece of the closure does, within the same 30°. Either may
turn at the place, so the way to it and the way from it are both tried.

* **Less than 30 m of that is a crossing.** A run over a staggered crossroads is on the shut street for as
  long as the stagger, and gets across. A closure shorter than that is on the line when half of it is.
  (Changed: see the next addendum.)
* **Past the end of a closure is not along it.** One that begins where the run ends, or where it turns off,
  was "along" it, and a tier-1 feed would have failed a line that is on none of it.
* **An area is run along inside it**, except for a strip crossed from side to side, which is how a city draws
  a carriageway. Beside a closed park is not in it.
* **When it is met is where the runner first goes along it**, and the second time, where it is shut only
  then. It was wherever the two came nearest, which could be the far end.

A closure given as one point is as it was: placed, and never along the line.

## Addendum, 2026-12-26: a crossing is not a closed street, and neither is a freeway's ramp

The rule of the addendum before this finds the runs along closed streets: 175 of 249 router lines drawn end
to end over live full closures, where the old one found 97. It also closed streets that a runner only crosses.
Over the same closures, 155 of 2,545 router lines across one were called along when run there and back, and
not when run once. In Phoenix one of them, under a closed freeway's bridge, was sent over a motorway link
posted at 45 mph.

**Each stretch is judged by itself.** The 30 m were added up over the whole run, so two crossings of 20 m were
"along". Stretches up to 6 m apart are one, because a trace shakes. At 8 m the two halves of a street corner
were joined, and two lines over it were called along. Of the 155, 24 are left on the lines alone: most end on
the closed street and turn round there, and the rest are 30 m or just over it on the way back. All 175 stay.

**A closure shorter than 38 m is on the line when four fifths of it is run**, and not half. Half of a 40 m block
is what a crossing with a 12 m stagger does.

**A closed motorway or ramp closes nothing to a runner on another way**, nor does a trunk road that is a
`motorroad`. Nobody runs on those, so their closure is no news of a bridge over them, a street under them or a
footway beside a ramp's mouth. It stays `closure_nearby`, with its dates. The same holds for any road where the
way run on goes over or under it: one of the two is on a bridge or in a tunnel, the other is not at its level,
and their lines cross on the map.

* **The map says which road it is, not the record's words** (`_closed_road.py`): of the ways that go the
  closure's way within 20 m of its line, the nearest, and any within 5 m of being as near. The run has to be
  apart from all of them.
* **At a ramp's mouth the street goes the same way for some tens of metres**, and it could be either. There the
  closure is on what it is plainly on nearest along its own line, up to 100 m each way, if the two sides agree.
* **`foot=no` does not make a street a freeway.** For a day a trunk road with that tag was let go as well. On a
  street it often says to use the pavement that is mapped beside it: with Armour Road (MO 210) in North Kansas City
  shut, a run along its pavement passed check 6 (results/130). It released none of the lines measured here.
* **A path on the same bridge or in the same tunnel as the closed road is on it**, whatever kind of road that is,
  unless their lines cross. The sidewalks of the Golden Gate Bridge are ways of their own beside a motorway, and
  the map does not tell them from a footbridge next to it, so both stay closed. Of 136 pairs of a motorway's or
  ramp's bridge and a path's within some 20 m on the maps loaded here, 127 stay closed whole, where 4 did; the paths
  that still go free cross the road that is shut.
* **A divided street drawn down its middle is one of the roads it may be**, whatever stands on the median: two
  one-way ways of one name, one each side of the line and as far from it to within 5 m.
* **What cannot be told counts, as before**: no map, a way run on that is not known, no way under the line, a
  street and a ramp side by side all along. So does a run on the motorway or a ramp itself, and a closure drawn
  as an area.
* **A path or sidewalk beside a closed ordinary street is still closed.** So is a bridge's own sidewalk where the
  map does not say that it is on the bridge, and a footbridge over a creek beside the street. A record that says
  the footway is shut is taken at its word, whatever road it is beside.

With the map, 148 of the 249 lines are along a closure. The other 27 are on streets and paths beside closed ramps
or a freeway: North McDonnell Road beside a ramp of US 101, the frontage road of the 202 in Phoenix. No line
along an ordinary street was lost.

**The place that is named is where the run is on the street while it is shut.** The first way along it can be
before it shuts, and that was the kilometre given. A closure that begins and ends while the runner is on one
long stretch is found as well: only the two ends of a stretch were looked at.

### A closure given as one point stays as it is

A road said to be shut and given as one coordinate is `closure_nearby` and check 6 passes over it. The street's
name was looked at as a way to do better, and it would not. In force inside the six regions there were 7 such
records of 36 full closures on 25 December, and 1 of 31 for 28 December, all of them California's. No full closure
given as a point has a name in the snapshot (103 of Caltrans, 37 of Arizona, 17 of Kansas), and Caltrans's text names
the route: the one on a street that can be run is called `I-80 ... Surface Street`, 1 m from Appian Way, and a match
by name would miss it. Six of the seven are on a motorway, a ramp or a footway. Worth another look if the work-zone
adapters fill in `name` from the feed's `road_names`. One given as its two ends is measured along the straight line
between them; of twelve or thirteen in force, one is longer than 200 m.

## Addendum, 2026-12-26: works that are over, or not begun, are not told of

Only gate 3 read the clock, so a record that did not pass it became `closure_nearby`: "any closure
within 60 m whatever its window". Two Phoenix feeds still publish works of September 2024, a closed
sidewalk on Mill Avenue among them, and the sheet of a run in December 2026 had six lines of them
among what is wrong with the line. In San Francisco a run at nine in the morning was told of lane
closures on the next four nights.

**A closure that ended more than an hour before the run starts, or begins more than two hours after the
projected finish, is no flag.** Runners are late and works overrun, so inside that margin it is told of:
soft, never hard, with how close it is and the time ("begins 40 min after the finish, at 20:01"). Records
about a whole jurisdiction, which had this rule with no margin, have the same one. One that is shut for
any part of the run is told of as before, wherever the runner is by then, and so is one with no dates, or
a run with no clock to read them by. A refresh for another day asks the feeds again, so what is over on
Monday and not on Sunday comes back with the date.

## Addendum, 2026-12-27: the start shift was read by nobody

The decision on `access_hours` rests on §8.1 step 7 solving a gate by the clock. The shift was surfaced, and nothing read
it: the optimizer never asked about a gate, and the planner could choose a start that met a shut one, or a closure that
failed the plan, with clear starts in the window. [ADR 0152](0152-a-start-is-judged-by-what-is-shut-when-the-runner-gets-there.md)
does what this one took for done, by judging each start and not by the shift, which knows of one start and one gate. A
gate stays soft and in the comfort tier. It is still a reason to look for a way round when no start opens it.
