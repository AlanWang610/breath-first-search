# 0091 — A long golden, zipped layers and a benchmark

Status: **accepted**, 2026-12-25. Amends 0031 (what the 64 MB cap is spent on).

## Context

The longest golden was 7.9 km, and scope 1 starts at 20. The fixtures stood at 63.7 of 0031's
64 MB, so a longer one had no room, and what a 100 km plan costs was written down nowhere that
could be run again.

## Decision

**A frozen layer over 1 MiB is committed as `<layer>.gpkg.zip`.** A GeoPackage is a SQLite file
with one column a tag, mostly null, and GDAL reads it through the archive. Ten layers went from
63.7 to 36.4 MB in all and read back equal. `freeze-fixture` packs them, with fixed dates in the
archive so that a layer frozen twice is the same file. The cap stays where it is.

**`kc-long-loop` is the long golden**: 22 km, a loop drawn to a target distance, two reroute
rounds, every scorer. It is routed, not frozen as a line, because what a long run adds is the
search and the rounds. It had 7 MB of fixtures and replays in about 40 s on a busy machine. 50 km
would be 16 MB and pin nothing this does not. (Since ADR 0128 it is a 23 km loop, with 9 MB.)

**`tests/bench/long_runs.py` measures the rest**, through the CLI, against the live routers: 18
named runs of 20 to 100 km, one of them scope 1's own example, each in a new process from an empty
cache. It reports wall and CPU time, peak memory, external calls, rounds, the slowest scorers, each
check that did not pass, and the length of the line read back out of the GPX, TCX and FIT. It prints
the machine's load beside every time and exits 1 when a run misses 180 s or a file does not hold its
line.

It is not a test. It needs two graphs, a loaded database and the network, and a time measured
on a shared machine is a fact about the machine as well.

## Consequences

* A zipped layer does not diff. None did before: a GeoPackage is binary.
* The golden's weather is recorded, so re-recording it needs a new date.

## Revisit when

The tier passes 64 MB again, or a run fails at 80 km that would have passed at 22.
