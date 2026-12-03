# 0066 — GTFS is recorded per feed, and a slice is committed only on a grant made by name

Status: **accepted**, M26, 2026-12-03. The repository owner granted all three feeds below
by name at review of the M26 PR (#24). Applies the ADR 0059 pattern (Caltrans) to GTFS.

## Context

ADR 0038's rule is that a payload is committed only when it declares its own licence. GTFS
cannot meet it: neither `feed_info.txt` nor any other member has a licence field. So the rule
cannot be applied to the payload, and the alternatives were:
- never commit a slice of an agency's timetable, and test boards only on synthetic ones; or
- record the terms beside the feed and let a person grant redistribution by name.

BART-derived stop rows have been committed in two goldens since M2 without anyone asking. That
question is answered here too.

## Decision

**Each feed's terms are recorded in its region spec, and a slice — or a non-empty stop layer —
is committed only on a recorded `redistribution` basis.** The repository owner grants that
basis by name, per agency, at review.

- `deploy/regions/*.yaml` declares per feed: `url`, `licence`, `licence_url`, `redistribution`
  and, where the licence requires one, `attribution`. They reach `gtfs.feeds` at load, the
  slice at freeze, and the board at plan time, so a sheet prints each feed's credit without
  naming an agency in code (ADR 0060).
- `tests/golden/test_timetable_licences.py` fails on any committed slice whose feed has no
  recorded basis, or whose basis differs from the spec's. It fails the same way on any
  non-empty committed `transit_stops.gpkg` whose feed has none.
- A declined feed loses its `redistribution` line. The test then fails on the goldens that
  carry the feed, and a follow-up moves them to a synthetic timetable. The decision is a
  person's; the suite is what makes it binding.

## The grants, made by the repository owner on 2026-12-03, with the terms read on 2026-12-02

Each feed was granted by name at review of #24: `bart`, `mbta` and `caltrain`. None was declined.

| Feed | Licence | Operative terms | Committed in |
|---|---|---|---|
| `bart` | BART Developer License Agreement, bart.gov/schedules/developers/developer-license-agreement | "hereby grants you (Licensee) non-exclusive, limited and revocable rights to use, reproduce, and redistribute BART Data". BART trademarks "may not be used in association with Data". BART "reserves the right to modify or revoke this agreement at any time". | bay-urban, loop-bayarea: `transit_timetable.json` (v72) and `transit_stops.gpkg` |
| `mbta` | MassDOT Developers License Agreement, cdn.mbta.com/…/mbta-massdot-develop-license-agreement.pdf | §3.1 "grants You (Licensee) non-exclusive, limited, and revocable rights to use, reproduce, and redistribute the Data". §4.1: "Clearly acknowledge MassDOT as the provider of the Data", and do not use MassDOT logos or trademarks. Recorded `attribution`: "Schedule data provided by MassDOT". | boston-winter: `transit_timetable.json` (Fall 2026) and `transit_stops.gpkg` |
| `caltrain` | PCJPB Developer License Agreement, caltrain.com/developer-resources | "grants you (Licensee) non-exclusive, limited and revocable rights to use, reproduce, and redistribute PCJPB Data". PCJPB trademarks may not be used with the data, and the Caltrain logo needs written consent. | loaded for the Bay Area; nothing committed yet |

All three grants are **revocable**. A revocation is handled the way a decline is: remove the
line, and let the test name the goldens to move.

## Consequences

- `gtfs.feeds` records the terms, and `freeze-fixture` carries them into every slice.
- The sheet's attribution names each feed's terms and the credit MassDOT requires.
- Nothing here commits a GTFS zip; the zips stay in gitignored `data/gtfs/`.
