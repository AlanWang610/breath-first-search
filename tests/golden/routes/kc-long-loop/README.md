# kc-long-loop

**What this golden is for: length.** Scope 1 promises 20 to 100 km, and until this one the
longest golden was 10.4 km, so nothing pinned what only a long run has: a loop drawn to a
distance by more than one try, a second reroute round, thirteen start times over two and a
quarter hours, forecasts at six sites, and nine jurisdictions asked about closures.

A loop of 21 to 24 km from 38.9560,-94.6090 in Leawood, Kansas, 2026-12-26 at 07:00 local,
shipped defaults, two rounds.

- **The line:** 21,980 m, inside the target, all 243 segments joined to a way. The router's
  first answers miss the distance; the search that brings it into the range is ADR 0068's,
  and every question it asked is in the cassette.
- **Two reroutes, two locks:** 13,146 to 13,803 m, then 11,191 to 11,858 m. Each records a
  close call in `trade_offs`, which no other golden has.
- **Verification fails, and should:** check 8 names two crossings of fast roads with no
  signal that no detour removed. The run finishes `complete` because the flags were tried
  and are reported, not because they went away.
- **A winter dawn:** the start is dark for 927 m of the route, and no way there says whether
  it is lit.
- **What is quiet is quiet on evidence:** 9 of 9 jurisdictions answered with no closure,
  6 of 6 hazard sources were read, and 6 of 6 sites had a National Weather Service forecast.

## What it was recorded against

- **Router:** the kcmetro graph named in `snapshot.json`. The golden runs offline against a
  closed port, so a question that is not in the cassette fails the test.
- **Layers:** 500 m either side of the line, from the kcmetro region. There is no
  `transit_stops` file because nobody has granted a slice of KCATA's feed to be committed
  (ADR 0066): an empty layer would claim there is no stop there, and `bailouts` must say it
  could not check.
- **Terrain:** USGS 3DEP 1/3 arc-second clipped from the region's staged raster, no lidar or
  canopy, so the shade is terrain's alone and the sheet says so.
- **Re-recording:** `python -m tests.golden.rerecord kc-long-loop`, then `--update-golden`. It asks
  only the router again and the weather stays as it was; a forecast is served for days ahead
  only, so asking for that too (`--tool`) means another `date`. Done on 2026-12-25, when the
  region's streets, levels and graph were renewed: the same line, and one more place a crew
  could wait, of the car parks OpenStreetMap draws as relations.

- **Weather warnings** were recorded on 2026-12-25, the day before the run, by making this plan
  online with every other answer kept: NWS's flood and red-flag alerts in force across the country,
  and the two forecast zones the line is in (ADR 0110). None of them was on the line.

**What it does not show:** 50 to 100 km. Those are measured live by `tests/bench/long_runs.py`
(ADR 0091), because their layers would not fit under ADR 0031's cap.
