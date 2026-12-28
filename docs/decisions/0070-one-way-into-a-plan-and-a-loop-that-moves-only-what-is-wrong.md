# 0070 — One way into a plan, and a loop that moves only what is wrong

Status: **accepted**, M34, 2026-12-24.

## Context

Reading scope §6.1, §6.4 and §8.1 clause by clause against the code found the loop doing less
than its own description, and each surface doing a different part of it.

- **Repair mode did not repair.** The scope expects it to be "the common mode for experienced
  users" and has it start the same loop at step 4. `longrun repair` scored the line once.
- **A detour redrew the whole route.** It asked the router for start, two pins, end. Via
  points, the rounds before, and in repair mode the runner's own line were all lost.
- **An avoided street was only avoided by detours.** The opening line was drawn without it.
- **The loop stopped at the first stretch it could not fix**, however many others there were.
- **A failed verification ended the plan** instead of returning to step 6.
- **Arrive-by, earliest start, time budget and overrides** could not be set from any surface.
- **The CLI, the API and the tools each built their own request**, and each was missing
  something the others had.

## Decision

**`longrun.planning` builds every request and runs every plan.** The CLI, the API and the MCP
tools `plan` and `repair` hand it named fields; it returns a plan or a `BadRequest` naming the
field. A sentence, a request file and command-line options are layers of the same fields, the
later over the earlier. A clause settable in one place is settable in all.

**A round moves one stretch.** The line is cut at a pin either side, the router joins the pins
around the stretch, and the rest is the present line point for point. Pins stop at locks and at
the runner's own points. Neighbouring segments with one complaint are one stretch.

**What is worth a round is decided before scoring it.** Out at once: a detour longer than
`detour_tolerance_pct` for a flag that is only a preference, one that leaves the asked-for
length, one that is another candidate again. Out after scoring: one that fails a check the
present line passes, and one the clock cut short.

*Amended 2026-12-25: a detour for a hard flag has a length it may not pass either (ADR 0097).*

**A miss moves on.** Six stretches with scored candidates and no better line, or three for one
scorer, end the search. So do five rounds.

**A failing check goes back to step 6** with the segments it names, at most twice. Checks 2, 3,
5, 6 and 8 can name one; the others are about the whole line and are reported. (Amended
2026-12-25: at most four times, once for each place. A supplied line that jumped two gaps kept both,
because a way that closed one left the check failing. Such a way is now taken when it leaves fewer
places failing, or less than half of the stretch. The way that
joins a gap on a straight road is the same line as before, and is not dropped for that. Check 8 still
gets one try. Amended again, ADR 0123: at most five times, so that each of those five checks can have
a round, and a gap is judged itself and not by the segment it is in.)

**Two points far apart on one straight road are not a gap** (added 2026-12-25). Check 3 is there for
missing track. A line traced corner to corner failed it eighteen to forty times in the bench lines, and
the rounds went to joining a street to itself. So before it is scored, a supplied line gets points put
in wherever the straight line between two of its own runs along a way from end to end. (It was "is within
15 m of a way all along", which is so of lines through buildings: ADR 0124.) The line does
not move. Where the straight line leaves the roads, the gap stays, fails check 3 and goes to step 6.

**Repair runs all of it on the runner's line.** Their GPX is the first line; `--lock` ranges do
not move, and check 10 compares what comes out with what went in. `--score-only` is the old
behaviour, and it is what goldens run, since a golden pins what the scorers say of one line.
With no router the line is scored as given and the sheet says it was not improved.

**The clock is watched, not hit.** A round starts only if a pass fits, at the slowest pass
seen, leaving out fetches the cache now holds. Ray-cast resolution drops a rung at 50, 30 and
15% of the time left (`core/geo/svf.py::rung_for`): the four rungs had been built and nothing
ever moved down them. Caps, spend and elapsed time are in the manifest.

**A route that cannot be drawn names the pair** (`core/routing/noroute.py`): which two points,
whether an avoided area is what closes the way, and how near the far one can be reached.

**Overrides last one plan.** `--set sun.hot=-1` changes the profile this plan is scored with and
nothing on disk. A safety floor cannot be lowered by one; the refusal is on the sheet and the
other overrides still apply.

**Step 8 is a hook here**, `CallSites.spot_check`: a callable given the finished line and every
flagged segment, worst first, that returns observations. It scores nothing, and with none the
sheet says step 8 was skipped.

## What live runs changed

Three faults were found only by planning on the built regions: the first pass's downloads were
counted against every later pass, so a Portland run with six hard crossings and 108 s in hand
tried nothing; one detour cut from two pins was scored twice; and a transit stop was looked for
under a column the database does not have. After them that 9-11 km run took four rounds in 75 s
on a machine at load 85, and three of the six hard crossings were gone. A 15 km Kansas City loop
with a window, an arrive-by and a two-hour budget had taken the whole 180 s, gone to the coarsest
ray-cast rung and missed one scorer of 21 in its last pass, all of it said on the sheet. With
those fixed, and spliced detours keeping their way ids (ADR 0090), the same request took 135 s at
load 130: three rounds, every scorer, full resolution, no hard flag left.

## Consequences

`agent/loop.py` still has no model in it. `longrun repair` now needs a router to do its new job
and takes `--rounds`, `--router` and `--region` like `plan`. A script that wanted one scoring
pass adds `--score-only`.

## Revisit when

A plan needs two stretches changed at once to improve on either. A round moves one.

## Addendum, 2026-12-25: what the review found

**A ceiling ends the looking, never the plan.** With the call cap reached, asking for a detour
raised out of `plan_route` and lost a line already scored. The rounds now stop and the sheet says
why. A cap reached before the first line exists is an error naming the cap (exit 6), where it had
been reported as "no pedestrian route".

**Only a line scored in full is adopted.** That held for a detour and not for the same line at a
better start hour, which could replace a finished scoring with one the clock had cut. And a scorer
that ran and found nothing now counts as an answer that a cut-short line has lost.

**A detour is joined where it leaves the line.** With the way ahead closed the router may go back
the way the runner came, and joining at the pin drew that street twice: 204 m each way on a 15 km
loop. `rejoin` moves the cut to the last place the two run together, or to where the router put the
pin when it could not use the street the pin was on. It does not pass a lock or a via point, so a
line can still go out and back to one of those.

**There is an eleventh check, `passes_through`.** A router takes a point to the nearest path it can
use, however far away. A via on an airfield was passed at 309 m, and one inside an avoided area at
342 m, with nothing said. The check names the point and the distance and fails beyond 150 m, which
is a park's half-width and not a measurement. It is on the report when the request has via points,
and whenever the start or the finish was missed.

**A field is refused or read, never guessed at.** One value where a list is wanted is a list of one;
an unknown key in a request file is an error even when it is empty; `rounds:` in a file is honoured.
"Arrive by 06:00" on a 07:00 start is still the next morning, and the sheet now says it was read so.
`repair plan.json --forget overrides` drops a field of the stored request.

**A run the clocks change on says so.** Every time on a plan is the start plus the time taken, so the
sun and the weather are right and the hour printed after the change is one out. The warning gives
the finish by the new clock. A time limit after the change is still checked against the old one.
