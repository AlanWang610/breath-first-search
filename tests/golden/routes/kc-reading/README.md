# kc-reading

**What this golden is for: a reading that is recorded and is not this route's.**
kc-stateline's route on another day, recorded with `freeze-cassette --with-extraction`
(ADR 0062, ADR 0063). It was written as the tier-4 replay and passed as one while a corridor
was the route's bounding box: the Nelson-Atkins' grounds are inside that box and more than
500 m from anywhere this route goes. Since ADR 0090 a corridor is a strip along the line, the
page's hours are not credited here, and `kc-say`, which does run past the grounds, is the
golden that replays a tier-4 answer. It replaces the `ozarks-alerts` golden the M22 plan named:
the Ozark Riverways' alerts and hours pages are drawn by script, and there was nothing on
them a model could read (M22.16).

- **Route and layers:** kc-stateline's own `route.gpx`, profile and snapshot pins, and its
  `fixtures/` through `fixtures_from: kc-stateline` - the same ground, and a copy would be
  9.7 MB against ADR 0031's cap.
- **Date:** 2026-12-05, 08:00 CST (UTC-6), recorded on 2026-12-02 in one sitting.
- **The reading:** the Nelson-Atkins' grounds (`padus:NGO:29`) are near the route, and
  `pages.yaml` adopts https://nelson-atkins.org/visit/ for `access_hours`. Read by
  `anthropic:claude-sonnet-5` with prompt version 2: one rule, the Donald J. Hall Sculpture
  Park's grounds, `sunrise-sunset`, confidence 0.5, quoting the page's one sentence ("free
  to visit and open from sunrise to sundown"). The museum's building hours on the same
  page were passed over, as a building is not a gate on a run. The row stays in the cassette
  and nothing on this route asks for it.
- **What the cassette holds:** the NWS forecast (`nws.*`, public domain), Open-Meteo air
  quality, Missouri's and Kansas's WZDx feeds, and one `extraction.read` row: the page's
  URL, kind, publisher, read date, model, prompt version, a sha256 and length of its text
  (6,584 characters), and the reading. **Never the page's text**, which stayed in a scratch
  cache (`test_golden_cassette_families` holds every golden to that).

Everything else - closures from MoDOT and KDOT at tier 1, the stateless `padus:CITY`, the
refusals for Kansas City's parks and the private manager, Shawnee Indian Mission still
undecided - reads as kc-stateline's does, on a December morning instead of a September one.
