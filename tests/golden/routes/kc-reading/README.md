# kc-reading

**What this golden is for: a tier-4 reading, replayed.** kc-stateline's route on another
day, recorded with `freeze-cassette --with-extraction`, so one coverage line is answered at
tier 4 by what a model read off a page - and the golden replays it with no key and no
network (ADR 0062, ADR 0063). It replaces the `ozarks-alerts` golden the M22 plan named:
the Ozark Riverways' alerts and hours pages are drawn by script, and there was nothing on
them a model could read (M22.16).

- **Route and layers:** kc-stateline's own `route.gpx`, profile and snapshot pins, and its
  `fixtures/` through `fixtures_from: kc-stateline` - the same ground, and a copy would be
  9.7 MB against ADR 0031's cap.
- **Date:** 2026-12-05, 08:00 CST (UTC-6), recorded on 2026-12-02 in one sitting.
- **The reading:** the route crosses the Nelson-Atkins' grounds (`padus:NGO:29`), and
  `pages.yaml` adopts https://nelson-atkins.org/visit/ for `access_hours`. Read by
  `anthropic:claude-sonnet-5` with prompt version 2: one rule, the Donald J. Hall Sculpture
  Park's grounds, `sunrise-sunset`, confidence 0.5, quoting the page's one sentence ("free
  to visit and open from sunrise to sundown"). The museum's building hours on the same
  page were passed over, as a building is not a gate on a run. The coverage line is checked
  at tier 4 with vintage "read 2026-12-02 from https://nelson-atkins.org/visit/"; at an 08:00
  arrival in December the grounds are open, so no flag.
- **What the cassette holds:** the NWS forecast (`nws.*`, public domain), Open-Meteo air
  quality, Missouri's and Kansas's WZDx feeds, and one `extraction.read` row: the page's
  URL, kind, publisher, read date, model, prompt version, a sha256 and length of its text
  (6,584 characters), and the reading. **Never the page's text**, which stayed in a scratch
  cache (`test_golden_cassette_families` holds every golden to that).

Everything else - closures from MoDOT and KDOT at tier 1, the stateless `padus:CITY`, the
refusals for Kansas City's parks and the private manager, Shawnee Indian Mission still
undecided - reads as kc-stateline's does, on a December morning instead of a September one.
