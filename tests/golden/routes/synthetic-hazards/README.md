# synthetic-hazards

A hand-written route over hand-written ways. No OSM data, no real place: every LTS level,
crossing, gate and water point here is known **by construction**, because the tags were
written to produce it. That is what a synthetic golden is for — `expected.json` can be
checked line by line against this file, which a real route's expectation never can be.

The route is deliberately *bad*. It runs on a motorway, crosses a fast road unsignalized,
and spends 800 m on gravel. Repair mode exists for routes with problems, and a golden
whose every check passes would exercise none of the reporting that is the actual product.

## Geometry

101 points at latitude 37.7955, from longitude −122.4000 eastward in steps of 0.00045°.
That is 39.54 m per step and **3954.0 m** in total. Points are indexed 0-100 below.

## Ways along the route

| way | points | length | tags | what it is there for |
|---|---|---|---|---|
| 101 | 0-20 | 790.8 m | `highway=footway, surface=asphalt, lit=yes` | benign opening |
| 102 | 20-30 | 395.4 m | `highway=residential, maxspeed=25 mph, sidewalk=both` | low LTS |
| 103 | 30-40 | 395.4 m | `highway=primary, maxspeed=80, lanes=6, sidewalk=no` | **LTS 4**; no `shoulder` tag, so a warning says that nobody knows |
| 104 | 40-60 | 790.8 m | `highway=track, surface=gravel` | **sustained unpaved** |
| 105 | 60-70 | 395.4 m | `highway=motorway, foot=no` | **illegal on foot** |
| 106 | 70-100 | 1186.2 m | `highway=footway, surface=asphalt` | benign close |

## Ways the route crosses

Placed at *half*-steps, so no route point sits on an intersection: a point equidistant
from its own way and a crossing way would make way assignment a coin flip, and the golden
would be non-deterministic for a reason that has nothing to do with any scorer.

| way | at point | tags | expected |
|---|---|---|---|
| 201 | 24.5 | `highway=primary, maxspeed=60` | **hard** — primary, 60 kph > the 40 kph floor |
| 202 | 44.5 | `highway=secondary, maxspeed=30` | **soft** — below primary rank |
| 203 | 88.5 | `highway=primary, maxspeed=60` | **no flag** — a signal node sits on it |

Way 203 is the negative control. It is a crossing that *counts* (`crossings: 3`) and does
not *flag*, so a bug that stopped detecting it entirely would change the count while
leaving the flags identical — which is why the route-level summary is pinned and not only
the flags.

## Nodes

`stop_density` counts signals and gates, and nothing else — a node tagged `crossing` is
neither, so a cluster of those would measure zero and prove nothing.

- one `traffic_signals` at point 88.5, which is what signalizes crossing 203
- one `gate` at point 40
- five `traffic_signals` at points 72, 74, 76, 78, 80 — 316 m apart end to end, so a
  1 km window over them holds 6 stops against the default tolerance of 3.0/km

## Amenities and parks

Water at points 6 and 89, a toilet at 15, a cafe at 33; all within 30 m of the line, well
inside the 200 m service buffer. The long water gap is between the two water points:
3519.4 − 237.2 = **3281.8 m**, which is what `max_water_gap_m` reports.

One park polygon covers points 2-18.

## Elevation and the surface model

`dem.tif` is a plane: elevation rises linearly with longitude from **5 m** at the west end
to **65 m** at the east, on a 0.0002° grid (≈22 m). Uniform 1.5 % grade, no spikes, so
verification check 4 passes and the pacing figure is a clean function of distance and
climb. Regenerate with the same linear ramp if it is ever lost; do not substitute real
terrain, which would make the pacing number unreviewable.

It extends **±0.011° of longitude and ±0.010° of latitude beyond the route**, which is not
slack: a DSM tile pads the route by the corridor half-width (400 m) plus the ray-cast
search radius (500 m), and a raster that stopped at the route would leave those margins as
nodata and drag the shade confidence down for a reason that has nothing to do with the
route.

`canopy.tif` is 12 m of tree over points 40–60 — the gravel track — and zero elsewhere.

`buildings.geojson` is 25 m tall throughout: a **canyon** lining both sides of points 0–20
at 20 m from the line, then a **single row on the south side only** over points 22–30, so
one stretch is half-open rather than enclosed. One footprint near point 32 carries **no
height at all**, because Overture records frequently lack the attribute and the coverage
manifest has to be able to say so.

Two properties this fixture is built to demonstrate, both visible in `expected.json`:

- The canyon does **not** shade the route at 07:00. The sun is barely up and almost due
  east, the street runs east–west, and a canyon parallel to the sun's azimuth is lit down
  its axis. Shade appears where geometry puts it, not where buildings are.
- `heat_stress` reports WBGT around **14 °C** at 15–16 °C under a low sun, well under the
  26 °C soft threshold — so the flag path stays untested here on purpose. A hot-region
  golden is what would exercise it (scope §11 test region 2).

- `cell_coverage` flags a 3.1 km gap. The hand-drawn line runs due east off the Embarcadero, so
  from its first kilometre it is over the Bay, where the FCC's map draws nothing (ADR 0076).

## The forecast cassette

`cache.sqlite` is a recorded Open-Meteo forecast for 2026-09-12 at the route's two sample
sites, written by `longrun freeze-cassette` — the same `route_forecast` a scorer calls, so
it holds exactly the keys a scorer will ask for. It is permanent: the forecast that was made
for a past date can never be re-fetched, which is also why `request.yaml` pins an absolute
date. AirNow's files and the FCC's map were added on 2026-12-24.

`request.yaml` pins `utc_offset_hours: -7`. Longitude alone gives −8, and 12 September is
Pacific Daylight Time; an hour of error is fifteen degrees of solar azimuth.

## Rail and water the route meets

Added when `hazards` landed, so the route named for hazards actually exercises one. Both
files carry a crossing **and** a control that must stay silent, and both crossing points
are arithmetic: half-steps at 39.54 m each.

| feature | file | where | expected |
|---|---|---|---|
| way 301 `railway=rail` | `railways.geojson` | across at point 14.5 = **573.3 m** | `rail_at_grade`, soft, COMFORT |
| way 302 `railway=rail` | `railways.geojson` | parallel, 111 m north | **no flag** |
| `creek-across` | `flowlines.geojson` | across at point 74.5 = **2945.7 m** | `possible_water_crossing` |
| `creek-alongside` | `flowlines.geojson` | parallel, 55 m north | **no flag** |

The rail crossing is on way 101, the benign opening footway, on purpose: putting it on the
LTS 4 primary or the motorway would make the flag impossible to read against the flags
those already produce.

The creek is deliberately unbridged. NHD and OSM are separately digitised, so a real
crossing like this is often a culvert nobody tagged — which is why the flag goes out at
`CONFLATION_CONFIDENCE` with the reason saying so, rather than as a claim about the ground.

**The parallel controls do not test what they look like they test.** A line that never
touches the route produces an empty intersection, so it exercises nothing in the
run-along filter; deleting that filter leaves both controls green. The case that reaches
it is a railway **collinear** with the route — a tram down the middle of the path — and
that lives in `tests/unit/test_scorer_hazards.py`, where the geometry can be built to
overlap exactly. Found by sabotage, which is what sabotage is for.

## What this route does not cover

Closures, trail status, access hours and bailouts report `unavailable` here, because
their scorers do not exist yet. `hazards` runs but reports **`nws_alerts` unchecked**: NWS
requires a contact string in `LONGRUN_NWS_USER_AGENT` and this fixture does not carry one,
so the alert half of scope 7.6 is honestly unanswered rather than quietly empty. All of it
appears in the coverage manifest with a reason, which is the scope 3.6 behaviour under
test — not an omission from this fixture.

Way matching is geometric (repair mode has no router), so verification check 2
(`on_network`) reports `skipped`. It is not a pass.

**San Francisco's portal is asked and deliberately not recorded (M21).** The route runs along
the Embarcadero, inside the city, so its closures line climbs to SFMTA's Temporary Street
Closures at tier 3. The dataset is public domain and could be recorded, and it is not: real
closures on a hand-written route would add flags nobody wrote, and every number in this
fixture is known by construction. The line says `not in the cassette`, which is true.

**Caltrans' District 4 is recorded, and its flags are real ones nobody wrote (M20).** The
opposite call to the portal's, made by the user on 2026-10-29. Caltrans claims the state,
so both San Francisco closures lines climb to its Lane Closure System at tier 2. Its file
is committed under Caltrans' conditions of use (ADR 0059). `cache.sqlite` holds District 4
exactly as `caltrans_lcs` fetched it on 2026-10-29: 1,369 records, 2.8 MB of the cassette.
It is filed under the pinned date, because a cache key is the plan's day. So:

- Both lines answer, `checked: true` at tier 2, and no closure is hard. Check 6 is `skipped`
  all the same: 511 SF Bay has no key here and the city's portal is not recorded, and Caltrans'
  answer is not theirs (ADR 0013, addendum of 2026-12-25; it was `passed` before).
- **Not one is flagged**, though ten of its records are within 60 m of the line: I-80 lane
  closures on the Bay Bridge, each placed as a chord from its San Francisco end to Yerba
  Buena Island, which the route's latitude crosses at 1.67-2.23 km.
  - Their windows are 28-31 October 2026, weeks after the pinned 12 September. Works that
    ended an hour before a run or begin two hours after it are not told of (ADR 0013,
    addendum of 2026-12-26). Ten of them were soft flags here until then.
  - A run on one of those days would have them as `closure_nearby` and nothing harder: the
    chords cross the route rather than running along it.

Re-recording can bring flags. A file read on another day has other closures in it.
