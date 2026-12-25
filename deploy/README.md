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

## Building a region, and keeping it current

```bash
uv run longrun build-region deploy/regions/boston.yaml   # a spec, or any polygon: my-town.geojson
uv run longrun router-serve boston                       # on its port in routers.yaml
uv run longrun region-status boston                      # each source's age; exits 1 if any is stale
uv run longrun build-region deploy/regions/boston.yaml --refresh stale   # or: all, or names
```

A build that stops resumes at the step it stopped in; `--force` starts again. Regions share one
database, and a load replaces only its own region's rows (ADR 0088). A server that is running keeps
its old graph until it is restarted. Nothing schedules a refresh: `region-status`'s exit code is
what a cron line would act on.

| Refreshed | Sources |
|---|---|
| weekly | OSM, GTFS, Overture places, and the graph with them |
| quarterly | Overture buildings |
| yearly | HPMS, PAD-US, NHD, TIGER, 3DEP and canopy |

<!-- COSTS -->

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
