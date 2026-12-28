# kc-say

**What this golden is for: scope 1's first sentence, run once for real (M28).** Every other
golden starts from coordinates or a GPX and runs with no model (ADR 0015), which is right for
a regression suite and meant the headline path - a sentence in, a plan out - had never been
exercised. This one starts from what a runner would type:

> Tomorrow at 8am I want to run from Westwood, Kansas to the Nelson-Atkins Museum, staying
> off Ward Parkway.

- **The reading:** `anthropic:claude-sonnet-5`, prompt version 2, on 2026-12-18: from
  "Westwood, Kansas", to "Nelson-Atkins Museum", 2026-12-19 at 08:00, avoid "Ward Parkway".
  Recorded as an `intent.read` row - the reading and its provenance, never more
  (`test_golden_cassette_families`) - so the golden replays it with no key, as kc-reading
  replays a page reading.
- **The places:** Nominatim put Westwood at its village centroid (39.04056,-94.61690) and the
  museum at 39.04497,-94.58096. Both answers are in the cassette (ODbL, with their licence
  line).
- **The avoid:** Ward Parkway resolves to its ways in kc-stateline's own layer, near the
  run's endpoints, each stretch of it closed and the crossings left open - not to Nominatim's best answer, which was a
  *neighbourhood* of that name five kilometres south. That was the M28 finding: the first
  recording closed the neighbourhood, and the route missed the boulevard by luck. This
  run's route passes 170 m from the nearest Ward Parkway way, so the closure does not
  change it; `test_avoid_names` is where closing it is shown.
- **Route and layers:** routed live against the kcmetro graph `snapshot.json` names, and `fixtures_from: kc-stateline` - the same ground.
- **Tier 4:** the route crosses the Nelson-Atkins' grounds, and the visit page was read for
  `access_hours` in the first recording (one billed call); the `extraction.read` row is the
  facts, and the page's text was deleted from the cassette before commit.
- **What it cost:** two model calls when first recorded (the sentence and the page),
  neither of which recorded its tokens - the bug M28 fixed in `agent/model.py`. Re-recorded
  after the avoid fix with no key: both readings replayed, no model call.
- **Re-recorded in M34**, with no key: both readings replayed and only the router was asked
  again. The avoid now holds on the opening line (ADR 0070), and a detour is asked for around
  the flagged stretch alone.
- **Routing recorded again on 2026-12-25**, on the graph with slopes, because a detour now
  leaves the line at the last corner the two share. Round 1 clears an unsignalized crossing of
  a primary road between 0.1 and 1.0 km; round 2 finds no other line and stops. 3.86 km, where
  the recording before it went 1.2 km round for the same crossing and took 4.87.
- **And once more that day**, when an avoided street became one that can be crossed: the area
  sent to the router is another, so every route is asked for under a new key. Eleven router
  answers, one of them the line without the avoid, which is what the cost of avoiding is
  measured against. The plan came back the same to the byte, and `expected.json` is unchanged.
- **A third time**, when a piece of way that is only partly along the avoided street came to cost
  for that part instead of being closed: the areas are others again. Seven router answers are new
  and the ones nothing asks for any more are gone; every other row is as it was, and so is
  `expected.json`.
- **Timing:** 14 s wall-clock for the plan, one round, against scope 6.4's ~180 s; no scorer
  took longer than 1.1 s, on a machine at load 100.

**Re-recorded on 2026-12-24 (ADR 0017, amended).** The recorded matches had their way ids joined to the
wrong points. With each id on its own ground the loop flags a different stretch and asks for a
different detour, so that detour and its match were recorded from the same graph - it answers the
opening request exactly as the recording does. The route is 3.86 km, and its
174 points all carry a way: one round. It also enters a park whose manager PAD-US names only as `CITY`;
the state's feed answers for the ground it is on, so `no_active_closures` passes.

**Four router answers added on 2026-12-25.** A road the route follows is now crossed where the route
leaves it (ADR 0002, addendum), so the stretch flagged starts at 188 m and not 146 m and the detours
asked for start there too. Those three routes and one match were recorded from the running kcmetro
graph, with the areas the avoid now sends. The four they replace are gone. The plan is the same line,
3.86 km. Nothing else was asked again.

**On the graph of 24 December (2026-12-25).** kcmetro's streets and levels were loaded again and its graph
rebuilt, so every router answer was asked of the new one (`tests/golden/rerecord.py`). The plan is the same
line, and `expected.json` is unchanged.

**What it does not show:** a close call. The route met no same-tier conflict, so the loop
adopted one round with `status: complete` and `trade_offs` is empty; a close call being
settled and recorded (ADR 0067) is exercised in `tests/unit/test_loop.py`, not here.

**Weather warnings (2026-12-25, ADR 0110).** Check 12 is a skip here. The recording held NWS's answer
to an older question, which was what had been *sent* that day, and never showed that no warning was in
force. NWS says only what is in force now, so a day that is past cannot be recorded again.

**One router answer changed on 2026-12-25.** The detour of round 1 ends 3 cm past the point of the line
where it joins it, which is rounding, and that point is now where the next detour may leave from (ADR 0123).
So the second one is asked for from 48 m sooner. All the other rows came back from the running kcmetro graph
as they were, and so did the plan.

**Router answers recorded again on 2026-12-28.** Where an avoided street is touched to close it was
settled by the last bits of a distance where several places had the same room, and Windows asked for
another area than Linux had recorded. It is settled to the millimetre now (`street_block._dots`), so the
areas are others again. The answers are from the graph `snapshot.json` names, and the plan is the same.
