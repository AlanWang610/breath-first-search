# Golden routes

One directory per route under `routes/`:

```
routes/<name>/
  route.gpx         the geometry
  cache.sqlite      the recorded forecast, replayed offline
  request.yaml      the plan request: an absolute date and a pinned start time
  profile.yaml      the preference profile in force, pinned
  snapshot.json     data-snapshot pins, so the expectation is reproducible
  expected.json     the record of what the scorers used to say
  fixtures/         the layers and DEM the run reads: one file per layer
  README.md         what the route is built to exercise
```

Run through the CLI, no model in the loop, `LONGRUN_OFFLINE=1` exported so a scorer that
grows an external call fails loudly instead of depending on the network being up.

```
uv run pytest -m golden
uv run pytest -m golden --update-golden     # then read the diff before committing
```

When a region's graph is rebuilt, a loop golden still replays, on a graph nobody has any more.
`python -m tests.golden.rerecord NAME --router URL --graph IDENTITY` asks the router its questions
again and leaves the forecast as recorded.

## Why this tier exists

The unit tests pin each scorer against a corridor built for it. Nothing else pins the
*pipeline*. A change to segmentation, position weighting or arbitration alters what every
scorer says about a whole route while leaving every unit test green — that is the gap
these close, and it is why the run goes through `longrun repair --score-only` rather than calling
scorers directly.

## Two kinds of route, and the difference matters

**Synthetic** — a hand-drawn line over hand-written ways, where every LTS level, crossing
and water point is known because someone wrote the tags. These pin scorer **semantics**
and are reviewable line by line against the route's README. Layers are committed as
GeoJSON so the tags read in a diff.

**Real** — a clipped corridor frozen from PostGIS by `longrun freeze-fixture`. These pin
**integration and regression**. Nobody hand-verifies every number; you check the worst-N
lists and the summary statistics and treat the rest as a change detector. Layers are
GeoPackages, because that is what the database gave.

Start with one of each and resist adding more until scorer semantics stop churning. A
golden suite grown too early becomes a tax that discourages fixing scorers.

There are now **ten**: one synthetic and nine real. This paragraph said "exactly two"
until M13, having been written when `synthetic-hazards` (hand-written, every figure
checkable) and `bay-urban` (real 3DEP terrain and 8,480 Overture buildings) were the whole
suite. Each of those caught a class of bug the other could not — the synthetic one an
azimuth convention and a nodata policy, the real one a rasterizing loop that was a hundred
times too slow and an absolute path in a coverage reason that would have failed on CI.

The five that followed are one per dimension scope §11 asks for contrast on, not five more
of the same: `phoenix-heat` (region 2, WBGT in ordinary conditions), `kc-stateline`
(region 4, two DOTs on one route), `boston-winter` (region 1, the first plan run in the
dark), `ozarks-thin` (region 3, the coverage manifest with most of the data missing), and
`loop-bayarea`, the first to run the scope §8.1 loop. `kc-reading` (M22) is
kc-stateline's route on another day, for the one thing none of them shows: a tier-4 reading
replayed from its cassette. `kc-say` (M28) is the only one that starts from a sentence - a
recorded model reading of it, Nominatim's places, and the loop on the rebuilt kcmetro
graph (ADR 0067). `kc-long-loop` (ADR 0091) is the only one over 8 km: a 22 km loop drawn to
a target distance and rerouted twice. Each route's own
README opens by saying which of those it is; a new one that cannot finish that sentence is
the tax this section warns about.

## What `expected.json` holds

A summary, not a dump. A per-segment array for every scorer is a file nobody reviews and
every refactor rewrites. Stored instead: route and pacing totals; per scorer its
route-level summary, flag counts split hard from soft, mean confidence and worst-N as
`(segment_id, severity, reason_code)`; the residual flags after arbitration; all ten
verification results with their three states; the coverage manifest verbatim; and **a
content hash of the full measurement array**, so drift in something the summary does not
show still fails while the diff you read stays small.

Reason *codes*, never prose — `detail` is free to be rewritten without a golden diff.
Floats are rounded at serialization and never compared as raw f64.

## Discipline

`expected.json` is the record of what the scorers used to say. Diffs in it are **reviewed,
never blanket-regenerated**. `--update-golden` exists to write a change you have already
decided is correct, not to make a failure go away.

**A golden is not a speed test.** The harness gives each run 900 s where a real plan gets
180 s (`harness.GOLDEN_LATENCY_BUDGET_S`), because a slow CI machine that hits the limit
skips the last scorers and the diff looks like a changed score. If a digest shows "plan
latency budget exhausted", the run was slow and nothing about the scoring has been learned.
