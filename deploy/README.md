# Deploy

Local-first. One GraphHopper process per region plus one PostGIS instance; nothing here
assumes a hosted deployment (multi-user auth and hosted regions are explicit non-goals).

```
deploy/
  docker-compose.yml    postgis only - see below
  docker-compose.router.yml  one region's router in a container; `router-serve --docker`
  graphhopper/          config per region: profiles, encoded values (incl. LTS and slopes),
                        custom-model defaults, LM preparation for flexible mode;
                        the import module for both (`longrun router-import` runs it)
  postgis/init/         init SQL: extensions, schema per layer, the vintage ledger,
                        and the index convention the loaders follow
```

**GraphHopper runs either way.** GraphHopper 11 ships a standalone jar that needs a JRE, so
`longrun router-serve` runs it directly, and `longrun router-serve <region> --docker` runs the same
jar, config and graph in a container of its own (ADR 0088). Building a graph always happens on the
host, because the LTS import module (ADR 0001) needs a JDK.

```bash
docker compose -f deploy/docker-compose.yml up -d   # PostGIS on 127.0.0.1:5432
uv run longrun router-serve bayarea                 # router on :8989 (registry port)
```

### A host from nothing

What M27 needed on Ubuntu 24.04, and the same list on any other host. The router commands
read `JAVA_HOME`, else `java` on `PATH`, and join the classpath for the platform they run on;
they replaced three PowerShell scripts that had a Windows JDK path baked in.

| Needs | Where it comes from |
|---|---|
| Docker + Compose | `docker.io` and `docker-compose-v2` from apt (needs root once), or Docker Desktop |
| JDK 17+ (21 used) | any distribution; Adoptium Temurin unpacks without root. Set `JAVA_HOME` |
| Maven 3.9 | builds the import wrapper once; unpacks without root |
| `uv` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Node 24 | the UI's type check, `npm test` and the Playwright tier (`npx playwright install chromium`); the nodejs.org tarball unpacks without root |

```bash
uv sync --extra dev --extra tools --extra agent --extra history --extra api --extra ingest
docker compose -f deploy/docker-compose.yml up -d
uv run longrun router-jar                                   # graphhopper-web-11.0.jar, sha1-checked
mvn -f deploy/graphhopper/lts-wrapper/pom.xml package       # the import wrapper: LTS and heights
# then a region: deploy/graphhopper/README.md, "Region build, start to finish"
```

The init SQL runs once, against an empty data directory. Changing it and restarting does
nothing; `docker compose -f deploy/docker-compose.yml down -v` destroys the volume so it
runs again.

Region data is built by `longrun build-region` into `data/`, not baked into an image.
There are no pre-built tiles for the whole country; regions are stood up on demand.

The program finds the database and each region's router with nothing set. To move one, or to give a
key, see `.env.example` and "Settings and keys" in the main README: no `.env` is read unless the command
is told to (`uv run --env-file .env longrun ...`, `UV_ENV_FILE`, or an `export`). A service that starts
`longrun api` or `longrun serve` passes its own environment (`EnvironmentFile=` in a systemd unit).

## Building a region, and keeping it current

```bash
uv run longrun build-region deploy/regions/boston.yaml   # a spec, or any polygon: my-town.geojson
uv run longrun router-serve boston                       # on its port in routers.yaml
uv run longrun region-status boston                      # each source's age, and the graph; exits 1 unless all are current
uv run longrun build-region deploy/regions/boston.yaml --refresh stale   # or: all, or names
```

A build that stops resumes at the step it stopped in; `--force` starts again. A refresh that stops
has renewed only what it finished: `region-status` still says the rest is old, and `--refresh stale`
fetches it. Regions share one
database, and a load replaces only its own region's rows (ADR 0088). A server that is running keeps
its old graph until it is restarted. Nothing schedules a refresh: `region-status`'s exit code is
what a cron line would act on.

A transit feed's licence, link and credit, and where it publishes GTFS-realtime, are in the region
file, and a build writes them beside the feed's times. After editing them alone, `longrun region-terms
deploy/regions/boston.yaml` writes just those (ADR 0135, ADR 0079): no download, and no other column or
row. A plan made from then on prints the terms and asks the live feed.

Beaches by the sea and tidal flats are in a table of their own (ADR 0156). A region loaded before there was one is
`tidal_areas: missing` in `region-status`. `longrun load-tidal-areas data/osm/boston.osm.pbf --region boston` gives it
that and nothing else, in under a minute: no download, and no street, level or graph is touched. Lakes, rivers and the
sea are in another (ADR 0157): `water_areas`, and `longrun load-water-areas`, the same way.

A build does not notice that a region's polygon has changed: the clipped extract is kept, and the
steps that are done stay done. After an edit to it, delete the clip (`data/osm/NAME.osm.pbf`) and
build with `--force`.

| Refreshed | Sources |
|---|---|
| weekly | OSM, its beaches, tidal flats and water, GTFS, Overture places, and the graph with them |
| quarterly | Overture buildings |
| yearly | HPMS, PAD-US, NHD, TIGER, 3DEP and canopy |

What the shipped regions cost in December 2026, on one 24-core machine that was busy with other
work, so every time is an upper bound:

| | Ozarks | Boston | Kansas City | Portland | Phoenix | Bay Area |
|---|---|---|---|---|---|---|
| OSM ways loaded | 1,657 | 393,051 | 326,756 | 334,913 | 641,638 | 962,605 |
| buildings loaded | 2,511 | 965,002 | 732,205 | 871,025 | 1,601,854 | 2,075,518 |
| layers, downloads included | 4 min | 10 min | 11 min | 33 min | 37 min | 32 min |
| traffic counts (HPMS) | 19 s | 4 min | 5 min | 3 min | 27 min | 9 min |
| level of traffic stress | 2 s | 24 s | 41 s | 32 s | 4 min | 2 min |
| terrain, canopy and lidar | 2 min | 7 min | not timed | not timed | 11 min | 20 min |
| router graph | seconds | 5 min | 7 min | 8 min | 25 min | 34 min |
| graph on disk | 10 MB | 166 MB | 143 MB | 142 MB | 262 MB | 396 MB |
| terrain on disk | 548 MB | 1.1 GB | 1.2 GB | 766 MB | 1.4 GB | 2.8 GB |
| router's heap | 1 GB | 4 GB | 2 GB | 2 GB | 4 GB | 6 GB |

Before any of that the region is clipped out of its state's extract, which reads the whole state:
13 minutes for a 2 MB town, 33 for the Bay Area or for Portland, which is in two states and
reads both. A bare polygon with no spec (Columbia, Missouri) took 18 minutes from the polygon to a
graph, 13 of them that clip. State extracts, basins and county files stay under `data/` (2.2 GB and
4.7 GB for these six regions), so the next region in the same state starts from them.

## The one errand a build cannot run for you

Everything `build-region` needs it fetches, except **FCC mobile coverage**. No credential
is involved — the account and API token at `bdc.fcc.gov` are for the API, which a
build-time polygon layer has no use for — but `broadbandmap.fcc.gov`'s CDN answers **403
to every non-browser request**, `curl` included. So the file arrives by hand, in the same
shape the OSM extracts already do:

1. open <https://broadbandmap.fcc.gov/data-download> in a browser
2. **Mobile Broadband** → the state → Shapefile or GeoPackage (either is read)
3. save it under `data/` and name it in the region spec, keyed by state FIPS:

```yaml
cell_coverage:
  "29": ../../data/fcc_bdc/bdc_29_mobile.gpkg
# the "Data as of" date the download page prints beside the file
cell_coverage_vintage: fcc-bdc-2025-06-30
```

Until that file exists, `cell_coverage` reads the FCC's public LTE map of 15 May 2021 instead,
at lower confidence, and every plan says which it read (ADR 0076). A loaded file is current and
is preferred.

**The column names are a guess.** `national.FCC_COLUMN_ALIASES` was read off the FCC's
published field list, because nobody here has been able to download a file to check. If
yours uses different spellings the load fails immediately, by name, printing the columns it
actually found — add the real ones there. It will not quietly write a table of nulls.
