# ozarks-thin — the route where most of the data is not there

The seventh golden, and scope §11's region 3: *"Rural, thin data (Appalachia or Ozarks):
sparse OSM sidewalk/fountain tags, PAD-US resolving to USFS/NPS, no GTFS, cell gaps, likely
no WZDx or 511 API. Tests whether the coverage manifest tells the truth."*

10.4 km west out of Eminence, Missouri along MO-106 to Alley Spring, through Ozark National
Scenic Riverways in Shannon County. 2026-09-26, a Saturday, 07:30 CDT. The Ozarks over
Appalachia for the reason `deploy/regions/ozarks.yaml` gives: Missouri is inside
`us-midwest-latest.osm.pbf`, on disk since Kansas City, so region 3 cost a clip rather than a
1.5 GB download.

**Why this corridor.** Shannon County has one town and about three roads. This line leaves
the only incorporated place in the region, crosses the Jacks Fork, and runs inside a national
park unit for most of its length — so in 10 km it collects a place, a county, a state and
three PAD-US managers, which is the largest jurisdiction set a rural route here can produce.
It is also the only golden long enough for a dry gap to mean anything: at 10,395 m it is the
longest in the suite, and the water gap is the whole of it.

## What it pins, and what none of the other six could

```
route length_m           10395.3    the second longest; kc-long-loop is 23,460
segments                      54    all of them matched to a way by the router
surface unknown_m         1023.1     9.8% of the route has no surface tag at all
surface unpaved_m         9214.1    88.6%; every other *real* golden reports 0.0 unpaved
surface paved_m            158.2     1.5%
legality unknown_m           0.0    every way on the line answers the access rules
hostility scored_m       10395.3    the LTS table scores the whole route
services water_count           0    and max_water_gap_m is 10395.294: the entire route
services food_count            3    toilet_count 3, both clustered at the two ends
transit stops_in_corridor      0    stop_density stops 0, signals 0, gates 0
crossings                      0    no crossing node of any kind in 10 km
hazards                       11    possible_water_crossing, all 11 from NHD flowlines
closures jurisdictions         5    5 answered, 0 unanswered, all tier 1, 0 closures found
check 6 no_active_closures skipped  for one feed alone: wzdx.nps, which has no key here
sun_exposure svf           0.966    shaded_fraction 0.089, terrain only
cell_coverage segments         0    ABSENT, naming the download rather than a key
```

**Every jurisdiction is answered for, and check 6 still skips.** ADR 0013's rule is fail beats
skip beats pass. `kc-stateline` skips it with four of nine jurisdictions unasked; `bay-urban` and
`phoenix-heat` skip it with *every* one unasked. Here MoDOT's feed answers for all five, and until
2026-12-25 that passed. But the Riverways are also covered by the National Park Service's own
feed, which publishes closures MoDOT does not, and it is switched off for want of a key. The
check now names it (ADR 0013, addendum). It is the only golden where that is the whole reason.

**The zeros are different facts and the sheet keeps them apart.** `crossings: 0`
and `stop_density.stops: 0` are measurements — `nodes` was frozen, read, and holds 7 features
here, none of them a crossing or a stop. `transit.stops_in_corridor: 0` is also a measurement:
`transit_stops.gpkg` exists and is empty because there is no agency in Shannon County.
AirNow's two lines are neither — both are `NOT CHECKED`, because no reporting area or monitor is
within reach of Shannon County, and Open-Meteo's model answers alone.

**`cell_coverage` is one carrier deep.** `dark_fraction` is 0 because AT&T filed all of it; a
runner on Verizon has no mapped signal from end to end and one on T-Mobile loses 8.1 km
(ADR 0076). That is what `longest_gap_by_carrier` is for.

**88.6% unpaved is a first.** Every other real golden reports `unpaved_fraction: 0.0`; only
hand-written `synthetic-hazards` has any, because somebody typed the tag. So the unpaved
branch and the confidence it costs had been pinned end to end by nothing. The 9.8% that is
*unknown* is the other half of the same fact and scope §12's rule in the wild — a missing
`surface` tag is unknown, not absent, which is why the scorer reports mean confidence 0.935
rather than a clean answer about a road nobody has surveyed.

**Until 2026-12-24 (ADR 0017, amended) this page said 51.3% unknown surface, 43.5% unreadable access and 34 of 54
segments matched.** That was not thin data. The recorded match was right and its way ids were
joined to the wrong points, with none at all on the last 126 of 292, so the route was scored
partly on other roads' tags and partly on nothing.

## §11's prediction about this region did not hold

§11 says region 3 has *"likely no WZDx or 511 API"*. It has WZDx, and it covers everything.
**Five of five jurisdictions answer at tier 1** — Shannon County, Eminence and all three
PAD-US managers — from **one** fetch of MoDOT's statewide CC0 feed, which returned 693 work
zones. `registry._plan` groups by adapter rather than by jurisdiction, so a state feed answers
for every body inside the state and each records `covered_by`.

Worth being precise about rather than celebrating. What makes the park units answer is
`from_padus_row` putting `tiger:state:29` in their `within` tuple, which happens because this
region touches exactly one state; `kc-stateline` touches two, `only_state` is `None` there,
and its `padus:CITY` falls to the tier-4 seam unqualified. So the coverage is real — MoDOT's
feed does describe roads inside the park — but it is coverage of *Missouri roads*, obtained by
asking the state on the park's behalf, and says nothing about a trail. The `trail_status`
lines for the same three jurisdictions are the honest counterpart: `padus:NPS` is matched by
the tier-3 NPS alerts adapter and reports `LONGRUN_NPS_API_KEY is not set` by name, while
`padus:OTHF` and `padus:NGO:29` fall to tier 4. Since M22, `pages.yaml` refuses the
Riverways' pages - their alerts and hours are drawn by script from the same NPS data API -
for `padus:NPS` and `padus:OTHF`, and `padus:NGO:29` says no page covers it yet. Three
jurisdictions, three different reasons, none of them "no closures here".

What §11 got right: no GTFS (0 stops), sparse tagging (9.8% unknown surface, zero drinking
water in 10 km), and PAD-US resolving to NPS. `USFS` is in the region — the build found 8
units — but not in this corridor, so this route pins NPS and not USFS. Cell gaps are the one
prediction nothing here can test: there is no cell-coverage layer for any region, so the
answer is an absent source rather than a measured gap.

## The date, the offset, and the two windows

Recorded 2026-09-22 for **2026-09-26**. The cassette is permanent: a WZDx feed serves current
conditions and has no archive, and a forecast cannot be re-issued for a past date.

The binding constraint is not the weather. Queried on the recording day, Open-Meteo's
**weather** endpoint forecast hourly to 2026-10-07 and its **air-quality** endpoint only to
2026-09-28 — sixteen days against seven. A date inside the first and outside the second
records a cassette that half-scores, which is what the first `kc-stateline` attempt did.
2026-09-26 is four days out with two days of margin at the end that binds, and both endpoints
were asked for that exact date and returned a full 24 hours before anything was written.

A **Saturday** deliberately: day of week is the only input `transit` and `bailouts` have, so a
weekday zero would leave a reader unable to tell an absent agency from a weekday-only service.
**UTC−5, stated not guessed** — Shannon County is Central Time and observes daylight saving,
and the 2026 switch is 2026-11-01. ADR 0008 settled that the offset is looked up, and
`lighting` records `utc_offset_source: stated`. Sunrise at Eminence is about 07:01, so 07:30
runs entirely in daylight and `dark_m` is 0.0 on purpose: darkness is `boston-winter`'s
subject.

## Fixtures: all of them, and nothing dropped

`boston-winter` carries two layers of nine and `loop-bayarea` four, because a dense corridor
is expensive. This one carries **everything** — `ways`, `nodes`, `amenities`, `parks`,
`railways`, `flowlines`, `transit_stops`, `boundaries` and a clipped 3DEP DEM — for 4.68 MB,
of which 1.45 MB is the DEM and 1.73 MB the cassette. A 400 m corridor around 10.4 km of the
Ozarks holds **341 ways**; the same buffer around 2.5 km of the Charles holds 14,158.

`railways.gpkg` and `transit_stops.gpkg` are empty files and it matters that they exist: each
says the layer is loaded for this region and this corridor has none of it. `freeze-fixture`
refuses to write a file for a layer with *no table*, because "an empty GeoPackage in a fixture
is indistinguishable from a corridor that genuinely contains nothing" — so here the empty file
is the positive statement, and deleting it would turn a measured none back into an unchecked
layer.

## Reproducing

`route.gpx` is **not an input** — this route runs in generate mode from the `from`/`to` in
`request.yaml`. It is kept because the corridor and the cassette were frozen against it, and
it was drawn by `GraphHopperRouter.route`, the same call `longrun plan` makes.

```bash
docker compose -f deploy/docker-compose.yml up -d
uv run longrun build-region deploy/regions/ozarks.yaml
uv run longrun router-serve ozarks                  # port 8997

uv run longrun freeze-fixture tests/golden/routes/ozarks-thin/route.gpx \
    --out tests/golden/routes/ozarks-thin/fixtures \
    --dem "/vsicurl/https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/13/TIFF/current/n38w092/USGS_13_n38w092.tif"
# ^ writes everything then does not exit; kill it after the last line (freeze.py documents why)

uv run longrun freeze-cassette tests/golden/routes/ozarks-thin/route.gpx \
    --date 2026-09-26 --out tests/golden/routes/ozarks-thin/cache.sqlite \
    --fixtures tests/golden/routes/ozarks-thin/fixtures \
    --with-adapters --with-routes --router http://localhost:8997 --graph "2026-09-13+lts1"

# `--with-routes` records the map-match and one detour and NOT the opening route, so
# generate mode still misses. One online plan against the same cache and snapshot fills it:
uv run longrun plan --from "37.1508,-91.3576" --to "37.1497,-91.4436" \
    --date 2026-09-26 --start 07:30 --rounds 0 --utc-offset -5 \
    --fixtures tests/golden/routes/ozarks-thin/fixtures \
    --profile  tests/golden/routes/ozarks-thin/profile.yaml \
    --snapshot tests/golden/routes/ozarks-thin/snapshot.json \
    --cache    tests/golden/routes/ozarks-thin/cache.sqlite \
    --router http://localhost:8997 --out $env:TEMP/ozarks-online
```

**The router's answers were recorded again on 27 December 2026**, with `tests.golden.rerecord` on the
graph `2026-12-24T21:21:14Z+lts3+aadtMO2025.7d732323`, because the start is 103 m from any way and
such a place is now asked about by itself (ADR 0139); the September graph no longer exists. The line,
its flags and its checks are the same. What moved is the drives between meeting places, which the old
recording did not have.

`snapshot.json` carries that graph and `region: "ozarks"`, so the route cache
key is the extract *and* the LTS rules; `--graph` on the freeze and `graph_identity` on the
replay must agree or the cassette misses loudly.

Recorded with **no keys in the environment**, deliberately: `uv run` does not load `.env`, so
the route pins the answer a keyless machine gets. A cassette recorded *with*
`LONGRUN_NPS_API_KEY` set would no longer be unreplayable, as this note used to say - since
M17 a keyed adapter with no key peeks the cassette before refusing, and since M18 the NPS
adapters record one row per park (`ozar` here). Recording one would move this golden's NPS
lines from "key not set" to OZAR's own alerts and hours; that is a deliberate re-record, not
something to do in passing.

## Known weakness

**The `transit_stops` vintage was wrong, and M26.3 fixed it rather than hand-correcting it.**
`snapshot.json` pinned `transit_stops: "gtfs-mbta"` for a corridor with no transit agency:
`PostGISLayerStore.vintage()` took the most recent `meta.layer_vintage` row for the schema
with no idea which region was asking, and no GTFS feed has ever been loaded for the Ozarks
because none exists, so it returned Boston's. The store now takes a region, the pin is read
off the frozen frame's own `feed` column, and re-freezing this route's empty stop layer
removed the pin. The two coverage lines that carried `gtfs-mbta` now carry no vintage, which
is the true answer for a corridor no agency serves.

**Elevation is terrain-only.** `sun_exposure` reports `shade measured from dem; buildings and
canopy unavailable` at a mean sky-view factor of 0.966, over a route under closed
oak-hickory canopy for most of its length. `ozarks.yaml` predicted this region would be the
first real test of M2's height arithmetic over forest; it is not, because the canopy raster
has never been fetched for any region. 0.966 is honest about a bare-earth DEM and dishonest
about the shade a runner gets, and `canopy: NOT CHECKED` is all that stands between the two.

**It is `rounds: 0` and pins nothing about arbitration**, and nothing here exercises tier-4
extraction with a model — the Riverways' pages are refused as script-drawn and the fee
area has no page yet (M22.16), so no reading is recorded here. The cassette does hold one detour, and
its number is worth knowing: the only alternative around the 4.2–5.2 km span is **26.87 km**
against a 10.4 km route. In a county with one road a reroute is not a small correction, and a
loop golden here would be testing that rather than arbitration. `loop-bayarea` stays the loop
golden.
