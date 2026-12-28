# GraphHopper config

Flexible/LM mode so the custom model is a query-time parameter (scope 4.3, 7.1). CH is off
deliberately: a contraction hierarchy would freeze the custom model into the preparation.

Needs, per region:
- pedestrian and car profiles (car for `crew_points` drive times)
- encoded values including the offline LTS 1-4 score computed in PostGIS at import
- custom areas for avoid-polygons and per-polygon priority
- map matching enabled (history import and verification)
- elevation from the region's staged 3DEP, with `average_slope` and `max_slope` (ADR 0089)

## What is here

```
config-bayarea.yml           baseline: foot + car, LM, no LTS
config-bayarea-lts.yml       the same + the custom `lts` encoded value  <- the real one
config-bayarea-fallback.yml  decision 0001's escape hatch: LTS smuggled into `track_type`,
                             no custom Java anywhere
(`longrun router-serve`)      start the server (stock jar; --config overrides the region's)
start.sh                     every region's router as a user service; run from a copy in data/routers/
(`longrun router-import`)     build a graph containing `lts` (needs the wrapper)
(`longrun router-jar`)        fetch graphhopper-web-11.0.jar, checked against its sha1
lts-wrapper/                 small Maven module: the custom ImportRegistry, and the region's own
                             ground as the elevation source. See its README.
scripts/clip_pbf.py          bbox clip with complete-ways semantics (pyosmium IdTracker)
scripts/add_lts_tags.py      write `lts=1..4` from osm_lts.way_lts, and `no_sidewalk`, into a .pbf by hand
scripts/verify_lts_routing.py  prove LTS actually steers routing (--ev lts | track_type)
scripts/verify_slopes.py     prove the graph's slopes are the staged ground, and steer routing
```

`config-phoenix-lts.yml` is not listed above because it should not be hand-written. Region
configs are **generated from the region spec** — see "One config per region" below.

## Why import and serve are separate commands

GraphHopper consults an `ImportRegistry` only in `prepareImport()`, i.e. only on the import path.
`load()` rebuilds the EncodingManager from the stored graph, so **the stock
`graphhopper-web` jar serves an LTS graph unmodified**. Only the build step needs custom Java, and
`GraphHopperBundle.run()` gives no seam to inject the registry into a running server — hence
`longrun router-import` (wrapper) then `longrun router-serve` (stock). Both live in
`regions/graphhopper.py` since M27; until then they were PowerShell scripts with a Windows JDK
path as a default, and could not run on the Linux host the project moved to.

Import and serve must use the same config file: `load()` refuses a graph whose stored `profiles`
string differs from the configured one.

Full evidence and timings: `docs/decisions/0001-graphhopper-lts-encoded-value.md`.

## Region build, start to finish

```bash
mvn -f deploy/graphhopper/lts-wrapper/pom.xml package      # once per checkout

uv run longrun build-region deploy/regions/bayarea.yaml    # or a polygon: my-town.geojson
uv run longrun router-serve bayarea                        # refuses a missing graph
uv run python deploy/graphhopper/scripts/verify_lts_routing.py --region bayarea
uv run python deploy/graphhopper/scripts/verify_slopes.py --region bayarea
```

`build-region` does what was four commands until ADR 0088: it downloads the spec's `osm_sources`
and clips them, loads PostGIS, computes the offline LTS score per way (`osm_lts.way_lts`), writes
it onto the ways as a synthetic `lts` tag, and imports the graph. `--no-graph` stops before the
last two, and a host with no JDK gets a `blocked` line for that step and a whole region otherwise.
A server that is already running keeps its old graph until it is restarted.

The pieces still run by hand, for a graph the build does not own: `scripts/clip_pbf.py`,
`scripts/add_lts_tags.py`, then `longrun router-import <region>`, which refuses an existing graph
without `--force`.

The score has to be computed before it is written, so OSM loads before the graph is built. The
tagging step reads `osm_lts.way_lts`, computed by the same `lts_from_tags` every scorer calls
(ADR 0025). Until M9 it carried its own approximation, and on the Ozarks the two disagreed about
**469 of 1,600 ways**: the LTS a plan reported was never the LTS its route had been drawn to avoid.

The same step writes `no_sidewalk=yes` on every road whose tags say it has none, for scope 7.1's
missing-sidewalk term (ADR 0133). A graph built before that has no such value. `region-status` calls
it STALE, the next `build-region` makes it again, and it serves as it did until then.

There is no fallback scoring path, deliberately. The step refuses to write a `.pbf` when
fewer than 95% of the extract's roads carry a row, because a graph built on missing scores
imports cleanly, serves routes, and is wrong in a way nothing downstream can see.

`scripts/` needs pyosmium, which since M2 is a declared `ingest` extra rather than a
manual install: `uv sync --extra ingest`. ADR 0010 makes that the same dependency the OSM
loader uses, so a region build has one pbf reader and not two.
