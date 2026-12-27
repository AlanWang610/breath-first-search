# kc-long-loop

**What this golden is for: length.** Scope 1 promises 20 to 100 km, and until this one the
longest golden was 10.4 km, so nothing pinned what only a long run has: a loop drawn to a
distance by more than one try, a second reroute round, thirteen start times over two and a
quarter hours, forecasts at six sites, and nine jurisdictions asked about closures.

A loop of 22 to 25 km from 38.9560,-94.6090 in Leawood, Kansas, 2026-12-26 at 07:00 local,
shipped defaults, two rounds.

- **The line:** 22,622 m, inside the target, all 307 segments joined to a way. The router's
  first answers miss the distance; the search that brings it into the range is ADR 0068's,
  and every question it asked is in the cassette.
- **Two reroutes, one in each round:** 17,738 to 20,433 m, past a tap, for a stretch too long without
  water (ADR 0137), and 5,097 to 5,549 m, for a watercourse with no bridge on the map. `trade_offs`
  has four close calls, one of them the crossing below, where the line was kept.
- **Verification fails, and should:** check 8 names a crossing of a 35 mph primary road with no
  signal, at 12.2 km, that no detour removed. The run finishes `complete` because the flag was
  tried and is reported, not because it went away.
- **A winter dawn:** the start is dark for 995 m of the route, and no way there says whether
  it is lit.
- **What is quiet is quiet on evidence:** 8 of 8 jurisdictions answered with no closure,
  7 of 7 hazard sources were read, and 6 of 6 sites had a National Weather Service forecast.

## What it was recorded against

- **Router:** the kcmetro graph named in `snapshot.json`. The golden runs offline against a
  closed port, so a question that is not in the cassette fails the test.
- **Layers:** 500 m either side of every line the router answered with, from the kcmetro region,
  and not only of the line that won. Beyond the frozen ground no road is known and so no danger is,
  and a loop chosen there would be chosen for that. There is no
  `transit_stops` file because nobody has granted a slice of KCATA's feed to be committed
  (ADR 0066): an empty layer would claim there is no stop there, and `bailouts` must say it
  could not check.
- **Terrain:** USGS 3DEP 1/3 arc-second clipped from the region's staged raster, no lidar or
  canopy, so the shade is terrain's alone and the sheet says so.
- **Re-recording:** `python -m tests.golden.rerecord kc-long-loop`, then `--update-golden`. It asks
  only the router again and the weather stays as it was; a forecast is served for days ahead
  only, so asking for that too (`--tool`) means another `date`. Look at the line it gives: if it
  leaves the frozen ground (points with no elevation), plan it live and freeze the layers again.
- **Drawn again on 2026-12-27**, on the graph that reads a sidewalk from each side of a road (ADR 0133).
  It had been 23,460 m, with its first reroute for a crossing. Only the router was asked.
- **Asked for 21 to 24 km until 2026-12-26.** A way round that gains nothing is no longer taken
  (ADR 0128), and on the graph with this year's traffic counts that request is rerouted once. One
  kilometre more brings back what this golden is for, a reroute in each of two rounds. The layers,
  the terrain, the forecasts, the closures and the weather warnings (ADR 0110) were all asked again
  the evening before the run. No warning was on the line. The plan made live with the full map, with
  buildings, tree cover and stops, is the same line point for point.

**What it does not show:** 50 to 100 km. Those are measured live by `tests/bench/long_runs.py`
(ADR 0091), because their layers would not fit under ADR 0031's cap.
