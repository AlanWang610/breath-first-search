# 0083 — A model looks at ten photos at most, and changes nothing

Status: **accepted**, M34, 2026-12-24. Reverses ADR 0037, whose own "revisit when" list is
the reason.

## Context

Scope 8.1 step 8 is "optional `imagery_tile` spot-checks on remaining ambiguous segments", and
scope 7.9 caps it at about ten. ADR 0037 declined to build it, on four arguments: no
deterministic path without a model, two budgets that do not compose, a text-only `ask`, and
imagery too coarse to answer the question. It said the fourth would still bind if the others
were solved, and named what would dissolve it: imagery finer than about half a metre.

**That imagery exists, from the same agency, in the public domain and with no key.** The
National Map's tile cache stops at zoom 16, 1.9 m a pixel, which is what ADR 0023 measured.
Its NAIP image service draws any box asked of it at the resolution flown, about half a metre.
Looked at on 2026-12-24 over Kansas City and Cambridge: sidewalks, crosswalks, parked cars
and centre lines are all visible at zoom 18.

## Decision

Build it, answering each argument:

1. **The deterministic path is not to look.** The step is optional in the scope's own words.
   With no key the manifest says `step 8 skipped`, as it always has. ADR 0015's rule was
   against a call site a plan would depend on, and nothing depends on this one.
2. **It has its own pool.** `Budget.spot_checks_max` is ten, beside tier 4's six and the
   plan's twelve, so a photo cannot take a trade-off sentence's call.
3. **`ask` takes what pydantic-ai takes**, a string or a sequence with a picture in it. It is
   still the one place a call is charged.
4. **`usgs-naip` is a provider** in `core/data/tiles.py`, and the spot-check always uses it,
   whatever draws the basemap. `LONGRUN_TILE_PROVIDER=none` turns both off.

**What is ambiguous is arithmetic** (`agent/spot_check.py::ambiguities`): a flagged segment
whose sidewalk OpenStreetMap leaves unrecorded, or whose surface it does. Those are the two
things a photo at half a metre can settle. A crossing whose signal is unknown is ambiguous
too, and is not asked about: a signal head cannot be seen from above.

**One tile a segment**, at the point on the segment nearest the middle of a tile, with the
line marked by a thin rail either side so that the ground under it is still visible.

**The answer is an `Observation`**, printed under "Seen in aerial imagery". It is held to half
confidence by the field's own bound. It moves no flag, changes no line and is not a
measurement, so scope 11's rule that such a reading may not fail a route holds by
construction. "Cannot tell" is an answer, at no confidence.

## Consequences

**The service is slow**: five to thirty seconds an image on the day it was measured. So the
step stops when the plan is out of time and says after how many. It runs last, on the line
the rounds ended with, so what it costs is only itself.

**It has not been run against a real model.** There was no key on the machine it was built
on. The tests use pydantic-ai's `FunctionModel`, which proves the selection, the caps, the
caching and what an answer may do, and nothing about how well a model reads a photo.

**Outside the country the service answers 200 with a transparent square.** That is read as
"no tile here" (`TileProvider.blank_is_absent`).

**A reading is recorded** with its model and prompt version, keyed by the tile, the line and
the questions, so a golden could replay one.

## Revisit when

- A person compares ten readings with the ground. If "yes, there is a sidewalk" is wrong one
  time in four, the section should go, whatever it cost to build.
- NAIP is served from a tile cache at zoom 18, which would remove the wait.
