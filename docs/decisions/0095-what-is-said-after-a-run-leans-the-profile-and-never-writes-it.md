# 0095 — What is said after a run leans the profile, and never writes it

Status: **accepted**, 2026-12-25. Applies ADRs 0020, 0022, 0048 and 0067. Extends ADRs 0072 and 0073.

## Context

§6.3: *"`stated` always overrides `inferred`; `inferred` entries come only from post-run feedback and
carry low weight."* There was nowhere to give feedback after a run. The only inferred entries came
from an uploaded history (ADR 0073).

"Too many hills" about one route on one day is weak evidence about a runner. It is also not a
verdict: nobody said whether they would run the route again, or against what.

## Decision

**The runner volunteers it, and nothing asks.** `longrun feedback PLAN`, "Say how it went" under a
stored plan in the page, `POST /api/plans/{id}/feedback`, and the MCP tool `feedback`, which saves only
with `confirmed`. Everything in it is optional: a direction on eleven topics, for the whole run or a
stretch of kilometres; how long it took, typed or from a GPX or FIT; a note about a place, which goes
to the place notes; and free words, which go through `profile say` and are saved only on a yes. With no
model configured the words are kept, and the reply says nobody read them.

**Remarks are kept in `remarks.yaml` beside the profile, and what they infer is worked out each time.**
`profile_in_use` is the profile file with the inference on top, and every surface that plans or shows
a profile reads that. `load_profile` is the file alone. So:

- stating an entry silences the remarks about it at once, and nothing has to be cleaned up;
- `longrun profile undo [ENTRY]` sets the remarks so far aside. Later ones count from nothing;
- `longrun feedback PLAN --undo` deletes what was said about one plan.

**One run moves an entry a quarter of the way to a cap.** With `v` as +1 or -1 for each run, newest
first, the move is `cap × 0.25 × Σ v·0.75^age`. Two runs that agree come to 44% of the cap, three to 58%,
and no number of them to more than all of it. One each way comes to 6%, and anything under 10% is
nothing. A run counts once however much was said of it.

| Topic | Entry | Cap |
|---|---|---|
| hills, scenery | `grade.hills`, `scenery_vs_directness` | 0.3 |
| sun | `sun.hot` or `sun.cool`, by the temperature the plan had there | 0.3 |
| surface | `surface`, dirt to paved as one line through `mixed` | weight 0.2 |
| stops, detours | `stops_tolerance`, `detour_tolerance_pct` | 1 per km, 5% |
| water, toilets, carry | `water_gap_max_min`, `toilet_gap_max_min`, `carry_capacity_ml` | 20 min, 30 min, 150 ml |
| traffic, darkness | `traffic_tolerance`, `darkness_tolerance` | one step, once it passes half |
| how long it took | `pacing` | 15% either way |

- **Low weight is a small step.** Only the surface entry has a weight that a score reads (ADR 0072). For
  the others the cap does that work, and the weight stays as it was.
- **Nothing passes a safety floor.** The water gap stops at the runner's own dry-gap floor, and traffic
  one level below the hard one. There is no topic for legality, heat or crossings.
- **An inferred carrying capacity raises no flag.** ADR 0072 flags a *stated* capacity that cannot cover a
  dry stretch. The code tested for "not the default", which was the same thing until now.

**A history comes first and remarks move from there.** What ADR 0073 writes to the file is the start:
a history's `paved` at 0.2 and one remark for dirt come to `paved` at 0.15. A history is many runs, so
every remark there can be only brings it back to `mixed`. A finish time from before the history was
read is ignored, because the history has that run.

**How long it took moves the whole curve, not its shape.** The flat speed and each grade's speed scale
together. One time for a whole run cannot say which hill was slow. The run also counts towards the
longest effort on record. Each time is kept with the flat speed its plan used, so it still means the same
speed after the curve has moved. A recording is compared where it follows the plan's line, less 500 m
at each end, and is refused if it is under 80% on it. The track is not kept.

**The sheet says so.** A plan made after a remark has a section "From what you said after earlier runs",
with lines such as `hills -0.13, not 0: inferred from 2 runs: fewer hills on ...`. An override for one run
drops the line for what it replaced.

**A remark is not a label.** It is never written to the ledger or `tests/eval/`, and nothing under
`core/labels/`, `longrun label` or `longrun tune` reads it. `tune` costs its pairs with `load_profile`, so
a remark cannot reach a fit through the profile either. `tests/unit/test_feedback.py` holds both.

## Consequences

One remark may change no route at all. That is the intent, and the reply prints the number that moved.

The caps, the quarter and the 0.75 are judgements. No runner's remarks existed to fit them to.

A runner who always says "fewer hills" after flat runs still gets fewer hills. The remark is read as a
direction and not checked against what the plan measured there.

**What would change this.** Runners who keep undoing the same inference, or who state an entry far past
its cap soon after remarking on it: then the step is the wrong size.
