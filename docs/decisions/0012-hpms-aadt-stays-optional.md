# 0012 — HPMS AADT stays optional, and spike S2's measurement could not be made

Status: accepted, 2026-09-10. Closes risk R2 by its own pre-authorised fallback rather than
by the measurement the build plan asked for. **Amended 2026-12-18 (M31): the endpoints
were re-checked, a per-state service answers without a token, and the measurement has been
made - see the amendment at the end.**

## Context

The build plan's risk R2 reads:

> **HPMS AADT ↔ OSM conflation.** The literature is blunt: no general method, error-prone,
> hard to verify. But §12 already concedes AADT covers arterials and collectors only, and
> tag-only LTS is a published, defensible approach (Wasserman et al., TRR 2019). **Decide
> now:** AADT is a confidence-raiser, never a requirement — `lts_from_tags(tags, *,
> aadt=None)`. Spike before M3: match HPMS CA against OSM `primary|secondary|trunk` for one
> county and report match rate. If it is under 60% in the Bay Area, cut the feature and say
> so in §12.

The spike was attempted. **It could not be run, because the data is not publicly
reachable.** Checked on 2026-09-10:

| endpoint | answer |
|---|---|
| `fhwa.dot.gov/policyinformation/hpms/shapefiles/ca2022.zip` (also 2021, 2020) | `404` |
| `geo.dot.gov/.../services/HPMS_Public_Release` | `{"code": 499, "message": "Token Required"}` |
| `geo.dot.gov/.../services/ARNOLD_Inventory_HPMS` | `Token Required` |
| `geo.dot.gov/.../services/HPMS_Measure` | `Token Required` |
| the Caltrans open ArcGIS organisation (167 services) | no AADT or traffic-volume service |

This is not a claim that HPMS is unobtainable — a person with an account, or willing to
work a portal by hand, can very likely get it. It is a claim that **no unauthenticated
endpoint serves it**, which is what a region build would need.

## Decision

**AADT stays exactly what R2 pre-authorised: an optional confidence-raiser, absent by
default.** `lts_from_tags(tags, aadt=None)` already has that shape and has since M1.5, so
this ADR changes no code. What it changes is the status of the question: it is settled by
the fallback, not left open pending a spike that cannot be run.

**Scope §12 already says the right thing** — AADT covers arterials and collectors only —
and this adds the sharper version: *no AADT is loaded for any region, and none is planned
until a source is reachable without credentials.* `hostility` reports `aadt: null` on every
segment of every route today, which is the honest form of that.

**The measurement is not abandoned, it is blocked on a key.** Should HPMS become reachable,
the spike is unchanged and its threshold stands: match HPMS against OSM
`primary|secondary|trunk` for one Bay Area county, and if the rate is under 60%, cut the
feature outright rather than shipping a conflation nobody can verify.

## Consequences

* `lts_from_tags`' `aadt` parameter, `_common.AADT_COLUMNS` and `hostility`'s `aadt` value
  stay. They cost nothing, they are tested, and they are the seam a future loader plugs
  into. Removing them would have to be undone to add the loader back.
* `regions/build.py` records `hpms (no loader written)` among the sources step 2 did not
  load, and step 5's coverage report says so per region. A reader of a Phoenix or Bay Area
  build sees the absence rather than inferring it.
* **The LTS level a plan reports is tag-only, everywhere, today.** Wasserman et al. is the
  defence for that being a reasonable thing to publish, and it is what `hostility`'s
  reasons list already shows: `highway:primary; no_sidewalk; lanes_4` and no volume term.

## What would make us revisit

A reachable volume source of any provenance — HPMS through an account, a state DOT's own
traffic census, or OSM's own sparse `aadt`/`traffic_signals:volume` tagging. The first two
would need the spike run before anything is wired; the third needs no conflation at all,
because it is already on the way, and would be the cheapest thing to try first.

## Amendment, 2026-12-18 (M31): re-checked, reachable, and measured

**The endpoints, re-checked on 2026-12-18.** The national `HPMS_Public_Release` service on
`geo.dot.gov` still answers "Token Required". The same server now also lists
`Hosted/HPMS_FULL_<ST>_<year>` - one FeatureServer per state per year, 2020 to 2025 - and
**those answer without a token**: polylines with `aadt`, `f_system`, `through_lanes`,
`speed_limit` and `route_name`, 2,000 records a page. That is the "reachable volume source"
the last section was waiting for, and `regions/hpms.py` loads it at region build into
`osm.way_aadt`, the table `regions/lts.py` has left-joined since ADR 0025.

**The measurement R2 asked for, made on Kansas City** (kcmetro, the region M30 derived from
one polygon) rather than a Bay Area county, because that was the region being built:

| | |
|---|---|
| sections read | Kansas 2025: 4,128; Missouri 2025: 5,531 |
| ways given a volume | 10,970 |
| **match rate on OSM `trunk|primary|secondary`** | **91% of 6,578 ways** |
| graph identity after | `2026-12-18+lts1+aadtKS2025.MO2025` |

From 2026-12-24 the identity also ends in a hash of the merged volumes
(`+aadtKS2025.MO2025.<hash>`), as a speed survey's always has. The state and year alone did
not move when a rebuild merged different volumes, so routes cached on the old graph were
reused on the new one. A region built before then takes the new form on its next build.

91% clears the spike's 60% bar, so the feature stays. The rate is recomputed and reported in
every build's manifest (`HpmsReport.match_rate`), so a region where it falls under 60% says
so rather than shipping a conflation nobody checked. The same rules match it as match a
speed survey (ADR 0053), with names as a tie-breaker and not a gate.

**One lesson, kept as a test.** The services call the route name `route_name`, not
`routename`. An ArcGIS layer asked for a field it does not have answers HTTP 500 on every
page rather than ignoring it, which the first live build met; `tests/contract/test_hpms_live.py`
now asks the Kansas and Missouri layers whether every field the query names exists.

**What this leaves of the original decision.** AADT is still a confidence-raiser and never a
requirement: `lts_from_tags(tags, aadt=None)` is unchanged, a region whose state has no
`HPMS_FULL` service builds exactly as before, and `hostility` reports `aadt: null` wherever
no section matched. What changed is that a built region can now carry a volume where the
service has one, and the graph identity says which states and years it read.
