# 0095 — What is said after a run leans the profile, and never writes it

Status: **accepted**, 2026-12-25. Applies ADRs 0020, 0022, 0048 and 0067. Extends ADRs 0072 and 0073.

## Context

§6.3: *"`stated` always overrides `inferred`; `inferred` entries come only from post-run feedback and
carry low weight."* There was nowhere to give feedback after a run. The only inferred entries came
from an uploaded history (ADR 0073).

"Too many hills" about one route on one day is weak evidence about a runner. It is also not a
verdict: nobody said whether they would run the route again, or against what.

**Moving the entry a little was tried, and is not little.** The first version took one remark to 25% of
a cap. On a 12 km Kansas City plan `scenic` moved an entry by 0.08, and the plan went from 46 flags to
272 and kept 14 of 519 route points. `street_against_preference` fires on every street once the weight
is above 0, and GraphHopper returned the same line for a priority factor of 0.93 as for 0.5. There is
no small dose of a preference that has a sign.

## Decision

**The runner volunteers it, and nothing asks.** `longrun feedback PLAN`, "Say how it went" under a
stored plan in the page, `POST /api/plans/{id}/feedback`, and the MCP tool `feedback`, which saves only
with `confirmed`. Everything in it is optional: a direction on eleven topics, for the whole run or a
stretch of kilometres; how long it took, typed or from a GPX or FIT; a note about a place, which goes
to the place notes; and free words, which go through `profile say` and are saved only on a yes. With no
model configured the words are kept, and the reply says nobody read them.

**An inference is a leaning beside the entry, and the entry's value does not change.** So no scorer
raises or drops a flag for it, no router draws a line for it, and it cannot reach a safety floor. Two
places read it:

- **Between lines the loop is already comparing.** Only on a draw: every tier above comfort equal, and
  comfort within the margin §8.4's close calls use (0.15). The line with less of what the runner has
  complained of is taken, and the sheet's close call says that this settled it. The margin belongs to
  the search and not to the round: it is measured from the best line the search would have had without
  remarks. Measured from each round's own line, five rounds in a test gave up 0.43.
- **Between start hours in a window**, for sun, after every other measure ties and before "the earliest".
  The reason says "more sun" or "more shade" only where the hour chosen has it. An hour can also win by
  being cool enough that the remark is not about it.

"Busier roads are fine" is no reason to choose a busier road. On the topics that say what a runner puts
up with, that direction only cancels remarks the other way.

**It takes two runs that agree.** One is kept and shown as "noted from one run; it counts once a second
run says the same". With `v` from -1 to 1 for each run, newest first, the strength is
`0.25 × Σ v·0.75^age`: 44% for two runs, 58% for three. One each way comes to 6%, and under 10% is nothing.

**A run is a day, and counts once.** Two stored plans of one morning are one run, whichever of them it
is reported against. Two runs on one day count as one, which errs towards doing nothing. A stretch
counts by its share of the route. On its own ground it stands over a remark about the whole run, which
stands everywhere else, whichever came first. A second account of the same day is added to the first,
and the reply says so.

**A remark is about the plan as it was run.** An edit or a refresh since then leaves another line, or
another day's weather, in the file. `plan_as_run` finds the version that stood on that day (ADR 0087).
The page refuses a stretch when the line has changed since, because its stretch is on the new one.

**How long it took is a measurement, so it does move the pace. This is the one exception to "a remark
never raises a flag".** Two runs have to agree, and each counts for at most 15%, so two very slow ones
come to 6.6%. The flat speed and each grade's speed scale together: one time for a whole run cannot say
which hill was slow. The arrival times move, and with them the flags that read a clock: a slower runner
does arrive later, and a plan that hid it would be wrong about the gate, the dark and the arrive-by
time. In Kansas City, two runs of 1:55 made a plan with an arrive-by time finish past it, which is a
hard flag, and the loop works on such a flag as on any other. The sheet says, under the flags, that the
pace came from the runner's own finish times and which flags read the clock. It cannot say which of them
the old pace would also have had. A typed time under 0.7 or over 1.5 times the plan's is refused,
because it is most often half the run typed as the whole. A recording is believed from a third to three
times. It is compared where it follows the plan's line, less 500 m at each end, and is refused if it is
under 80% on it. The track is not kept.

**Remarks are kept in `remarks.yaml` beside the profile, and what they infer is worked out each time.**
`profile_in_use` is the profile file with the leanings beside it, and `load_profile` is the file alone.

- Stating a part of an entry silences remarks about that part, and not about the others. An entry in the
  file that does not say who said it is the runner's.
- `longrun profile undo [ENTRY]` sets the remarks so far aside. Later ones count from nothing.
- `longrun feedback PLAN --undo` deletes what was said about one plan, with its place notes.
- A damaged file, whatever is wrong with it, is renamed, and every sheet and profile says so until the
  runner mends or deletes it. No plan stops for it. A later build's file is left where it is and counts
  for nothing. Saying more, undoing and deleting are refused with that reason, because each would have
  to rewrite it.
- The remarks and the notes are changed under a lock that holds across processes.

**What a history infers keeps its present powers** (ADR 0073). It is measured from many runs and it is a
value in the file, so it flags and routes as before. Remarks lean beside it. A finish time from before
the history was read is not counted, and the reply says why.

**A remark is not a label.** It is never written to the ledger or `tests/eval/`, and nothing under
`core/labels/`, `longrun label` or `longrun tune` reads it. `tune` costs its pairs with `load_profile`, so
a remark cannot reach a fit through the profile either. `tests/unit/test_feedback.py` holds both.

## Consequences

Measured with two agreeing remarks on each of the eleven topics, on three plans with a start window: 12.7
km in Kansas City, 6.3 km in Portland and 5.5 km in Boston. A second base plan came out identical in each.
**No flag count changed on any of the 33.** One line did: in Kansas City `fewer hills` settled a close call
and moved 3.8% of it. One start hour did: there too, `more sun` took 11:30 over 10:00, which tied with it.
The other 31 plans were the ones made without remarks, so this is close to nothing on a single plan. That
is the intent, and the way to be sure of an effect is to state the preference.

The 0.75, the 10% and the two runs are judgements. No runner's remarks existed to fit them to.

A runner who always says "fewer hills" after flat runs still leans that way. The remark is read as a
direction and not checked against what the plan measured there.

**What would change this.** Runners who say the same thing after many runs and state nothing: then a
draw is too small a place for it, and the planner could offer them the stated entry.
