# 0134 — A supplied line is taken off what the runner asked to avoid

Status: **accepted**, 2026-12-26. Extends
[ADR 0090](0090-a-long-plan-reads-the-map-it-is-on-and-stays-inside-its-clock.md)'s avoided names and
[ADR 0117](0117-what-a-runner-must-know-is-a-warning.md)'s warnings to a line the runner brought. Follows
[ADR 0097](0097-a-way-round-costs-no-more-than-the-road-it-leaves.md) on what a check may refuse. Scope 6.1,
6.4, 7.7, 7.9, 8.1 and 9.

## Context

A line drawn here stays off what the runner named or drew round. A line they brought did not.

* `longrun repair beacon.gpx --avoid-name "Beacon Street" --avoid-name "Commonwealth Avenue"` closed both
  streets to the detours of other flags, never asked for a way off either, and left 3.0 of 3.4 km on Beacon
  Street under a warning. An area put on a stored plan with `edit avoid`, then repaired, was the same, and
  `repair` took no area of its own.
* The loop had a router for its detours and told the crew there was none. A drawn plan lost its Drive column to
  `repair plan.json`. MCP `crew_points` had drives only with `LONGRUN_GRAPHHOPPER_URL` set, not from the
  region's own router or `serve --router`.
* With more than twelve meet points the table is thinned, and lost the Drive column, because a drive is from
  the point before and that one may not be shown.
* Check 11 sent the runner of a supplied line to `longrun edit reroute`, which refuses every such line.

## Decision

### Avoided ground is taken before any flag

In repair, each stretch on avoided ground is a stretch to route round. It comes **before the flagged ones**, the
longest first, and takes a round and its tries from the same rounds, calls and clock. At most half of the tries
and of the time that is left go to it, so that a street with no way off it in twenty places leaves some for a
dangerous road. (The first is always made: on a very long line that is most of three minutes, and `--minutes`
gives more.)

**An avoid is a limit and not a price.** So a way is taken for having less of that ground, whatever it does
to the comfort of the run and however long it is. A drawn line is as long as the closed street makes it, too. Of several,
one with the least of it is taken, then the best by its flags. A way is not taken when:

* it fails a check that the line passes. A dangerous crossing is the exception, as it is for a way off shut
  ground (ADR 0097): it can be crossed with care;
* a scorer had no answer for it;
* it takes the run off a distance that was asked for.

One with **more hard safety flags is taken, and the plan says so**, with how many or how many metres. Refusing
it would let a floor overrule what the runner said of a street they know; taking it without a word would
hide a danger.

**A lock is kept first.** Both are the runner's, and a lock is of this line. What is locked is not asked about, and
the plan says that is why. What is beside it is still taken off.

**What is left is said, with its kilometres and metres and why**: none was found, it was locked, the way found
failed a named check, or the rounds or the time ran out. `--score-only` looks for nothing and says nothing of a search.

Where the closed streets leave no way at all, the ones near the ends of the stretch are opened and kept dear, as
they are for a line drawn from such a place (`avoided.open_if_shut`).

### Check 13

A final line on avoided ground **fails check 13**, `off_avoided_ground`, drawn or brought. Scope 6.4 has a point to pass
and a place to avoid in one list of hard constraints, and check 11 fails for the first. It is there only
where something is to be avoided, so no other plan has a new line in its report. A name that could not be looked up is
`skipped`: nothing was cleared. A run whose start is on the street it avoids fails it by a few metres of
necessity, which is what the warnings beside it explain.

It is made when the line is final and not in the rounds. There it would send step 9 after ground that was already
asked about.

### The crew has the router that is there

The loop hands its router to the scorers in repair as well. The line itself is still not matched to the graph: a
match replaces it, and it is the runner's. MCP `crew_points` asks the router it was given, or the region's. A
refresh asks for drives only where the stored plan had them from a router, so which router happens to be running
changes nothing about a line that no router drew.

### A thinned table asks for its own drives

The drives between the points a table shows are **asked for, and never added up**: the legs between go by every
car park that is left out, which is another drive and a longer one. It is one request, or up to eleven where one point
cannot be reached, in the plan's own calls and clock, made once for the line that is kept. The answer is stored with
the plan. A plan recorded before this has no answer to that question, and its table is as it was.

## Consequences

* Beacon Street: four stretches, four taken off, none left. The run went from 3.4 to 4.5 km, and the plan says that the way
  round has one more hard safety flag, a primary road crossed at km 1.1.
* The ground a way was taken over is locked like any other the loop moved, so a flag on it is not routed round later. It is listed.
* `kc-say` avoids a street and has a thirteenth check, passed. No other recorded plan moved.
* `repair` takes `--avoid-polygon`, and MCP `repair` takes `avoid_polygons`, read as `plan` reads them.
* Check 11 names `longrun edit choose` for a line with no start and end, and says how to draw what it takes.

## Addendum, 2026-12-27: a table without its drives says why

"In the plan's own calls and clock" could leave none for it: the table of an 80 km plan of Boston lost its Drive
column without a word, and coverage said the drives had been read. The table now says why a drive is missing, whatever the
reason, and the coverage entry for `crew_drive_time` is not `checked` ([ADR 0154](0154-the-router-on-this-machine-is-no-outside-call.md)).
