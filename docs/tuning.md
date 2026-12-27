# Tuning and acceptance metrics

Scope §7.1 asks for two things this document is the answer to: the ~6 priority parameters
*"fit against pairwise route preferences"*, and acceptance metrics *"published for a set of
reference routes"*.

**The short version: the metrics are published below, the parameters have one runner's fit,
which beats neutral held out and is drawn with only for that runner once they save it (M24,
ADR 0051) — and as of M9 we know *why* the Bay Area measurements kept coming back empty.**
It was never that the parameters do nothing. It is that four of the five
regions built by then (Portland came later) have a low-stress network so well connected that GraphHopper's stock
`foot_priority` already finds it, and the LTS term merely agrees. In the one region without
that luxury the same term is worth tripling a route's length.

Last updated 2026-12-26 (ADR 0133): the table of reference routes measured again, for all ten.

## The question R1 asked, and M9's answer

§7.1 treats the six parameters as useful. Three Bay Area measurements disagreed:

| When | What was compared | Result |
|---|---|---|
| M0.5 | `avoid` (`lts >= 3 → ×0.2`) vs `neutral`, four Bay Area pairs | detour ≤ **+0.8%**; `avoid ≈ neutral` on 3 of 4 |
| M5.4 | mild `lts>=3 ×0.2` on a detour request | route moved **0 m** |
| M5.4 | severe `lts>=2 ×0.02` on the same request | 8152 → 8095 m, so the mechanism *does* work |
| M6.2 | `--avoid-high-stress` vs neutral, Ferry Building → de Young | **identical**: 7694.7 m both |

M6 recorded a hypothesis: *"the likeliest explanation is not that the parameters are wrong but
that these pairs offer no choice… the way to test it is more pairs in more places."* M9 built
the other three regions' graphs and ran exactly that test, on real LTS rather than the
placeholder the graph had carried until then.

**`avoid` against `neutral`, 2026-09-16, all five regions, real LTS:**

| Region | Network | Detour | LTS ≥ 3 share, neutral → avoid |
|---|---|---|---|
| Bay Area | dense grid | +0.0%, +0.1%, +0.8%, +0.0% | 0–3% → 0% |
| Boston | dense grid | −0.1%, +0.0%, +0.2% | small → 0% |
| Kansas City | dense grid | +0.0%, +0.0%, +0.0% | small → 0% |
| Phoenix | arterial sprawl | +0.0%, +0.0% | small → 0% |
| **Ozarks** | **one highway** | **+50.1%, +207.5%, +104.4%** | **100% → 1.9%** |

The hypothesis was right, and the answer is sharper than "no evidence":

**The six §7.1 parameters are near-inert wherever a parallel low-stress street exists, and
decisive wherever none does.** That is a statement about *regions*, not about the parameters.
In Shannon County, Missouri, Highway 19 is the only road between Eminence and Round Spring:
the neutral route runs **100% at LTS 4**, and avoiding it costs three times the distance. In
San Francisco the same term changes nothing, because `foot_priority` has already done the job.

Two consequences worth stating:

- **This is not an argument for turning the default on.** ADR 0021 stands. The regions where
  the term is free are the regions where it is also pointless, and the region where it bites
  produces a 44 km answer to a 14 km question — which a runner might well refuse. Whether that
  trade is wanted is a *preference*, which is exactly what there is still no human data for.
- **It does explain why Bay Area pairs were never going to settle R1.** A preference set drawn
  from a dense grid cannot distinguish a good LTS weight from a useless one, because every
  candidate vector produces the same route. Pairs from thin-network regions carry far more
  signal per pair, and M14's labelling effort should be weighted accordingly.

`seek` — the control, `lts >= 1 && lts <= 2` — reaches 80–99% of length at LTS ≥ 3 in every
region, so the mechanism demonstrably steers everywhere. The small detours are the cities
answering, not the model failing.

*One correction M9 made to the instrument itself.* The `seek` control had been
`lts <= 2` since the spike, and the `lts` encoded value stores **0 for a way with no `lts`
tag** — so `seek` rewarded every untagged way while `avoid`'s `lts >= 3` ignored them. The two
were not mirror images. Every route above carries `lts0 = 0.0%`, so no measurement here is
affected, but earlier `seek` figures were flattered by an unknown amount.

## Acceptance metrics for the reference routes

§7.1's three: fraction of length at LTS ≥ 3, count of LTS 4 segments, detour ratio against
the shortest legal route. The reference routes are the ten recorded plans in
`tests/golden/routes`. Measured 2026-12-26 with `longrun metrics PLAN --router URL`, each plan
replayed from its recording and asked of its own region's router, on graphs of the streets of
2026-12-24. `tests/unit/test_metrics.py` holds every column but the detour ratio to each route's
`expected.json`, so a plan that is recorded again fails there until its row is corrected.

| Route | Region | Length | LTS ≥ 3 | LTS 4 | Detour ratio | Scored |
|---|---|---|---|---|---|---|
| `bay-urban` | Bay Area | 2027 m | 4.2% | 1 | 0.990× | 62% |
| `boston-winter` | Boston | 2457 m | 0.2% | 1 | 1.005× | 100% |
| `kc-long-loop` | Kansas City | 22622 m | 0.6% | 0 | — | 100% |
| `kc-reading` | Kansas City | 3195 m | 1.8% | 0 | 0.912× | 76% |
| `kc-say` | Kansas City | 3857 m | 0.0% | 0 | 1.060× | 100% |
| `kc-stateline` | Kansas City | 3195 m | 1.8% | 0 | 0.912× | 76% |
| `loop-bayarea` | Bay Area | 7806 m | 0.0% | 0 | 1.032× | 29% |
| `ozarks-thin` | Ozarks | 10395 m | 2.1% | 1 | 1.147× | 100% |
| `phoenix-heat` | Phoenix | 5188 m | 0.0% | 0 | 1.013× | 100% |
| `synthetic-hazards` | none | 3954 m | 20.0% | 4 | — | 100% |

Five things need reading rather than scanning.

**The two blanks have two causes, and neither is a missing graph.** `kc-long-loop` ends where it
starts, so the shortest legal route between its ends has no length and there is nothing to divide
by. `synthetic-hazards` runs over streets that were made up for it. The Bay Area's router does
answer for its ends (64.5 km, which would read 0.061×), about streets the route is not on.

**`loop-bayarea` is the loop's own trade, made legible.** The shortest legal route between
its ends is 7561 m and the plan is 7806 m, so §8.1 step 6 bought **3.2% of extra distance, with
nothing it could score at LTS ≥ 3**. That is what an acceptance metric is for.

**`ozarks-thin` is 14.7% longer than the shortest legal route, and nobody asked it to be.** It is
the first line stock `foot_priority` draws there, with no fitted term and no reroute. It is the
thin-network region again: the one place where the choice of road costs distance.

**`bay-urban`, `kc-stateline` and `kc-reading` measure shorter than the shortest legal route, and
that is a defect in the route, not a triumph over the router.** All three are hand-drawn GPX (the
last two are one line), and a hand-drawn line is not on the graph: it cuts corners across plazas
and parks along lines that are not ways, so it measures shorter than any path a router can
construct. The `Scored` column says the same from the other direction: about a quarter or more of
each has no way that could be scored.

So **a detour ratio below 1.0 is a diagnostic**. It means the route is not on the network.
Worth stating because the obvious misreading — "this route beat the router" — is flattering and
wrong.

**A blank detour ratio is not 1.0.** `AcceptanceMetrics.detour_ratio` is `None` when nobody
measured, and the sheet prints "not measured". A 1.0 would read as "this route is already
as short as it could be", which is a claim; the truth is an absence.

**The `Scored` column is the caveat on the other two.** `fraction_lts3_plus` is a fraction
of the length whose way could be scored, not of the route. `loop-bayarea` scored 29% of its
length, because it deliberately leaves the corridor its fixtures were frozen for — so its
0.0% is a statement about 2.3 km, not about 7.8 km. The plan sheet carries the match rate;
this table repeats it because the fraction is unreadable without it.

`kc-long-loop`, `kc-say` and `loop-bayarea` were drawn again on 2026-12-27, on graphs with
`LTS_VERSION` 3 (ADR 0133). Only `kc-long-loop` came out as another line, from 23460 m and 0.5%.

*What this table was.* Until 2026-12-26 it was one of 2026-09-13 with five routes, from before
Kansas City had a graph. The recordings have been made again since on newer streets. The one lesson
of the old numbers is that they move with the map: `bay-urban` went from 5.7% and two LTS 4 segments
to 4.2% and one, and `loop-bayarea` from 7894 m with 15% scored to what is above, and neither was a
change to the router.

## The fit, and the pair count behind it

```
$ uv run longrun tune
lts3=0.25, lts4=0.5, unpaved=2, path_bonus=0.5 | agreement 77.9% | detour penalty 0.004 | 50 real pair(s)
  evidence, metres of difference each parameter has seen: lts2 39739, lts3 27687, lts4 7852, unpaved 87828, path_bonus 117469, missing_sidewalk 41860
```

That is the current state (2026-12-26), over the 50 published pairs of one runner. It is a fit and
not what a plan is drawn with: that waits for the runner to save it, below. Until those pairs were
published in October the same command said "0 preference pair(s) from a person, fewer than the 12
needed" and returned the neutral vector, which is what `tuning.fit` still does under the floor.

All 50 are from the third of these sources. The two §7.1 names are empty still:

- **Manual GPX edits.** `pairs_from_edit` exists and `longrun repair` is already the command
  that takes an edited route. Nobody has edited one.
- **The accepted-road set from history.** `tune --history SOURCE --router URL` compares what a
  runner ran, 3 km at a time, with what the router would have drawn there (ADR 0073). The pairs
  train that one fit, are never stored, and count toward no gate. No real export has been
  ingested yet.

- **A person's judgements (M23).** The third source, and the one that can be filled today:
  `longrun label seed` draws lines between ends somebody runs between, under competing
  vectors, and the Review tab asks which they would rather run (ADR 0049). A choice is a
  `source: judged` pair in `~/.longrun/labels/pairs`, published into `tests/eval/pairs/` by
  `longrun label publish` as summaries only. One runner answered 66 between 2026-10-09 and
  10-11; the 50 that chose a line are published as `judged-alan-*.yaml`.

**Why the gap is not filled with generated labels.** The scorers already read LTS. A fit
that maximised agreement with routes this project scored would recover the scorers' own
weights and report them as a runner's preference — circular, and circular in the exact
direction that would make R1 look answered. `tuning.fit` counts `synthetic` pairs separately
and never toward `MIN_PAIRS`, and `tests/eval` labels carry `by:` for the same reason
(ADR 0022).

## What the optimiser is known to do

Proven by construction, with no router and no person, in `tests/unit/test_tuning.py`:

- Given pairs generated from a known vector, it reproduces that vector's choices — on the
  training pairs and on held-out pairs it never saw.
- Given evidence with no signal, it returns neutral rather than a grid corner.
- Given twenty pairs it could win by taking a route 1.8× the direct one, **the detour
  regulariser refuses**, and a control with the penalty switched off confirms it would
  otherwise take them. That is §7.1's *"can't solve the problem by routing through every
  park"*, planted and caught.
- The full grid — 15,625 vectors, 24 pairs — runs in **0.91 s** (ADR 0020).

Recovery is asserted as behaviour, never as parameter identity. Avoiding LTS 3 and seeking
footways are the same hypothesis on evidence where every route is one or the other, so
several vectors explain the same preferences exactly; demanding the original six numbers back
is demanding the optimiser solve an unidentifiable problem. Two real bugs surfaced from
getting that wrong — a tie-break in linear space against a grid symmetric in log space, and
a tie scored as a disagreement, which made neutral score 0.0 on signal-free evidence.

## How to add evidence

```bash
# Pairs you judge (M23, ADR 0049): start the region's router, queue questions, answer them.
uv run longrun router-serve bayarea
uv run longrun label seed --bbox -122.56,37.82,-122.47,37.88 --sample 25 --km 3-9 --seed 1
uv run longrun api --ui ui/dist        # then the Review tab; or `longrun label pair TASK ...`
uv run longrun tune --pairs ~/.longrun/labels/pairs --labeler NAME --holdout 5

# The same questions on a hosted page (ADR 0050): gather them, answer anywhere, import the file.
uv run longrun label batch --limit 30      # writes ~/.longrun/batches/BATCH.json and .page.json
uv run longrun label import ~/Downloads/longrun-answers-BATCH.json   # with LONGRUN_LABELER set

# Draw your own plans with your fit (ADR 0051). Six gates, the last re-drawing every pair, so
# the region's router must be running. `--reroute` runs that check alone and saves nothing;
# `longrun plan --neutral` draws one plan without the fit.
uv run longrun tune --labeler NAME --save

# A route you edited. The edited one is the preferred one.
uv run longrun tune --edit original.gpx edited.gpx --fixtures data/

# Your own runs beside your answers, for this fit only. Needs the region's router (ADR 0073).
uv run longrun tune --labeler NAME --history export.zip --router http://localhost:8993

# Everything currently in tests/eval/pairs/, fitted.
uv run longrun tune
```

Twelve real pairs is the floor (`MIN_PAIRS`). Below it this document's table does not change
and the shipped model stays neutral.

**Above it, the number to read is the held-out one, against neutral.** `--holdout K` fits on
all but one fold and scores the fold, and prints the fitted vector's agreement with a 95%
Wilson interval beside NEUTRAL's and AVOID_HIGH_STRESS's on the same folds. NEUTRAL costs a
route by its length, so it is "prefer the shorter line" and not a coin flip; a fit is worth
shipping only when the interval's floor clears it (ADR 0021, amended). `tune` also prints the
metres of difference each parameter has seen: a parameter no pair separated lines on has a
value that is the grid's tie-break, not the runner's.

**The first fit, 2026-10-21: 50 pairs, one runner, their stated 15% detour tolerance.**

| | |
|---|---|
| Vector | `lts3=0.25, lts4=0.5, unpaved=2, path_bonus=0.5` (`lts2`, `missing_sidewalk` stay 1) |
| In sample | agreement 77.9%, detour penalty 0 |
| Held out, 5 folds | fitted **64.9%** (95% 51.1%-76.7%), neutral 37.7%, avoid-high-stress 55.8% |
| Evidence, km of difference | lts2 39.7, lts3 27.7, **lts4 7.9**, unpaved 87.8, path_bonus 117.5, missing_sidewalk 41.9 |

It beats neutral, which is the bar, and does not separate from avoid-high-stress. Neutral
below 50% says this runner chose the longer line more often than not. `lts4` is the thinnest
evidence, and its 0.5 being milder than `lts3`'s 0.25 is more likely that than a preference.

**What `missing_sidewalk` was measured on is not quite what it now does.** A pair counts the metres
on every secondary and tertiary road, since no graph could say which of them had a sidewalk. Since
ADR 0133 a graph can, and there the router puts the term only on those known to have none. This fit
leaves it at 1, so nothing drawn with it is affected; a later fit that moves it should be read with
that in mind, and `tune --save`'s re-route check asks the router itself.

**The same 50 pairs refitted, 2026-12-25, after hills reached the router and the way-id fix.**

| Held out, 5 folds | fitted | neutral | avoid-high-stress |
|---|---|---|---|
| 2026-10-21 | 64.9% (95% 51.1%-76.7%) | 37.7% | 55.8% |
| 2026-12-25 | 64.9% (95% 51.1%-76.7%) | 37.7% | 55.8% |

The vector, the in-sample agreement and the evidence are the same too, and that is not a
second opinion. A pair keeps the metres of each road class it was drawn with, so a fix to how
a line is measured cannot reach pairs that already exist. Measuring them again needs their
lines, which are in the runner's own ledger and not in a published pair. The re-route check,
which does route, now draws each pair as `longrun plan` would for that runner, hills
preference and its traffic check included (ADR 0072).

**Saving a fit (M24, ADR 0051).** `tune --labeler NAME --save` writes the fit into that
runner's own profile as `routing`, and `longrun plan`, the API and the MCP `route` tool draw
with it from then on; each sheet's manifest says which vector drew it. It refuses unless six
gates pass: one runner, `MIN_PAIRS`, a non-neutral vector, a detour penalty of zero, the
held-out floor above neutral, and the router agreeing - each pair's ends re-drawn once with
the vector, nothing refused, more lines on the chosen side than the rejected one, none
beyond the detour tolerance. Only the `routing:` block of the profile file is rewritten.
Adopting a fit is the runner's decision, so the runner runs it.

**Two things M23 found that a fit would have run into.** Every vector that *sought* anything
was a request GraphHopper refuses (a priority above 1), so a fitted vector could not have
been shipped at all until seeks were written as avoids on the complement. And a stated
`surface: dirt` was applied at query time and ignored by the fit, which would have learned
the same preference a second time; the fit now costs pairs with the multipliers the router
actually applies (`custom_model.effective_params`).
