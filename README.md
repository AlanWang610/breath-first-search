# breath-first-search

A long-run planner: turns a natural-language request or a user-supplied GPX into a
verified route plus a plan sheet, using a real router and geospatial tools. Point-to-point
and loop runs of 20-100 km, anywhere in the US, where traffic stress, heat, water gaps,
and bailouts decide success.

Full scope: [docs/long-run-planner-scope.md](docs/long-run-planner-scope.md).

**Status: implemented and running locally, as of 2026-12-26.** What each clause of the scope comes
to, what was seen working, what waits for a person and what has to be renewed when are in
[docs/scope-status.md](docs/scope-status.md). This line once said "scaffold — directories and
package boundaries only, no implementation yet" for thirteen milestones after it stopped being
true, which made it the most-read wrong sentence in the repository.

What is actually here: all **21 scorers** of scope §7 and two for §6.3's hills and scenery, all
**10 `gpx_verify` checks** of §7.9 and two more (the line passes the points asked for; no flood or
red-flag warning is in force), the §8.1 planning loop, the MCP tool surface, a Typer CLI, a FastAPI
job runner and a React map client. Ten golden routes run the whole pipeline end to end through the
CLI with no model call; one of them, `kc-say`, starts from a sentence and replays its recorded
reading.
Six regions are buildable — Bay Area, Boston, Phoenix, Kansas City, the Ozarks and
Portland–Vancouver — each with a GraphHopper graph carrying LTS as an encoded value; the last
was stood up from its polygon by `longrun region-init`.

A plan is asked for the same way from every surface (ADR 0070). From a shell:

```sh
longrun plan --from "39.0458,-94.5808" --loop --target-km 28-32 --date 2027-03-06 \
    --start-window 06:00-09:00 --arrive-by 12:30 --avoid-name "Ward Parkway" --out plans/loop
longrun plan request.yaml                 # the same fields as keys: from, to, loop, target_km, ...
longrun plan --say "20 miles from ..."    # the same, read from a sentence (needs a key)
longrun repair my-route.gpx --date 2027-03-06 --lock 0-2000 --out plans/mine
longrun repair my-route.gpx --date 2027-03-06 --via "39.04,-94.58"   # go by this point, keep the rest
longrun repair my-route.gpx --date 2027-03-06 --score-only   # measure it and change nothing
longrun repair plans/loop/plan.json --forget avoid_names --out plans/loop2   # improve it again
longrun refresh plans/loop/plan.json      # weather and closures again, same day and hour
longrun export plans/loop/plan.json --fit --out course.fit
```

`--from` and `--to` take `lat,lon`, a place name or `stop:NAME` for a transit stop. `--set
sun.hot=-1` changes a preference for one plan. The MCP tools `plan` and `repair` take the same
fields for the run, with `start` for the origin and `start_time` for the hour. A tool refuses an argument
it does not know and names the one it has (ADR 0138). A target distance shapes the line (ADR 0068), and a start window is settled on one hour
with the reason on the sheet (ADR 0069).

A plan takes about three minutes at most. A run of 80 km or more is often still getting better when
that is over, and its sheet then says so: `--minutes 6`, up to 10, gives the search longer (`minutes`
in a request file, the API and the MCP tools; "Minutes to search" under More on the page; ADR 0131).

What the runner must know before they trust a plan is under Warnings on every surface: closed ground,
a check that failed, a street or a preference that was not honoured (ADR 0117). The command
exits 0 when it made a plan, also one that fails a check: a script reads `verify` in `plan.json`.

| `longrun plan` exits | when |
|---|---|
| 0 | it made a plan |
| 2 | the request cannot be read or contradicts itself |
| 3 | no router answers |
| 4 | no pedestrian route joins the two points |
| 5 | `--offline`, and an answer is not on this machine, or the ones that are no longer make the same plan (ADR 0116) |
| 6 | a limit was reached before the first line was drawn |

### Settings and keys

Nothing has to be set. [`.env.example`](.env.example) lists every setting and every key, with where
to get one. The program reads no `.env` by itself, so say so when you start it:

```sh
cp .env.example .env                         # then fill in what you have
uv run --env-file .env longrun plan ...      # for one command
export UV_ENV_FILE="$PWD/.env"               # or for every `uv run` in this shell
```

An `export` in the shell does as well, and goes before the file. An MCP client starts the server
itself and passes what its own configuration says:

```json
{"command": "uv", "args": ["run", "longrun", "serve"], "cwd": "/path/to/this/repository",
 "env": {"LONGRUN_NPS_API_KEY": "...", "LONGRUN_NOMINATIM_USER_AGENT": "..."}}
```

**What outside services answered is kept for 30 days** in `~/.longrun/cache/`, for the command line,
the page and the MCP tools alike (ADR 0145). The same plan again asks nobody, and `--offline` makes
it with no network. An answer about today or later is asked for again after three hours, and a
weather warning after half an hour; `longrun refresh` asks for all of them again at once. The files
say where you run and which places you looked up. They stay on this machine, readable by you alone. To be rid of them, delete that directory. `--cache FILE`
or `LONGRUN_CACHE_DIR` names another place, and `none` for either keeps nothing between runs. The
closure lists of Michigan, New Mexico and Oklahoma publish no terms of use and are never kept, so a
plan that used one cannot be made again offline.

`python tests/bench/long_runs.py` times real plans of 20 to 100 km against the live routers and
exits 1 when one takes over 180 s (ADR 0091). `--list` names the runs.
`python tests/bench/supplied_lines.py` repairs the lines kept beside it and says how each one's
length and dangerous places changed (ADR 0097).

What is **not** here, stated because a status line that only lists successes is the same
failure in a new costume:

- **No eval verdict is a person's yet.** Every eval label is `by: claude` or `synthetic`; the
  suite prints the count of human labels on every run, and it is 0 of 5 (ADR 0022). Three more
  cases - `boston-winter`, `ozarks-thin`, `kc-long-loop` - ask their question and have no label at
  all: they wait for a person (`longrun label status` names them).
  Preference pairs are a person's: 50 judged by one runner are in `tests/eval/pairs/` (ADR
  0049, 0050), and a fit on them beats neutral held out. The shipped custom model is still
  neutral (ADR 0021); a runner's plans are drawn with their own fit only after they save it
  with `longrun tune --save` (ADR 0051), and every sheet says which vector drew it. The
  doors a person labels through - `longrun label`, the Judge panel, the Review tab and the
  hosted page - record to `~/.longrun/labels/` first (ADR 0048), and an agent never walks
  through them.
- **Cell coverage is from 2021 unless somebody runs an errand**: the FCC's current files are a
  browser download (`deploy/README.md`), so a plan reads the FCC's public LTE map of May 2021
  and says so (ADR 0076). Every other source of scope 5 loads per region, and
  `longrun region-status` says which are past their refresh date (ADR 0088); the next dates are in
  `docs/scope-status.md`. HPMS loads where
  the state has a service without a token.
- **The submit form is driven by hand.** `ui/` has a Vitest tier and a Playwright tier, both
  in CI (`ui/README.md`), but a real `POST /api/plans` needs GraphHopper, so the browser
  suite checks the body the form sends and stops there.
- **Tier 4 reads one reviewed page, and only with a key.** Every plan asks the extractor that reads
  `adapters/extraction/pages.yaml` (ADR 0062), but the list is new: one page adopted (the
  Nelson-Atkins' grounds hours) and seventeen refused - every National Park Service page is
  drawn by script. A reading needs `ANTHROPIC_API_KEY`; without one a recorded reading
  replays and nothing new is read. One golden, `kc-reading`, replays a recorded reading
  of that one adopted page (ADR 0063). Where nobody has decided a page, a plan with a key may
  make one search per kind and read what it finds as unverified (ADR 0080); that has not
  been run live.

## A runner's own settings

```bash
uv run longrun profile show                    # every entry, its weight, and who said it
uv run longrun profile set surface dirt        # shows the change, saves on a yes
uv run longrun profile say "I hate steep descents"   # needs ANTHROPIC_API_KEY
uv run longrun profile floor wbgt_hard_c 28     # raise a safety floor; never lower one
uv run longrun feedback plan.json --hills fewer --km 12-15 --took 3:42   # after a run; counts once two runs agree (ADR 0095)
uv run longrun profile undo hills               # stop counting what remarks inferred
uv run longrun notes add "loose dog" --at 39.05,-94.59 --radius 80   # or --way ID
uv run longrun ingest-history export.zip --save      # pace, habits, known roads (ADR 0073)
```

- **The imagery spot-check has not met a real model.** Scope 8.1 step 8 shows a model at most
  ten half-metre aerial photos of segments the map leaves open, and prints what it says as
  advice (ADR 0083). It is tested on a stand-in: how well a model reads a photo is unmeasured.

## Use it from a chat client

`longrun serve` is an MCP server that speaks stdio, so the client starts it. Set the environment up once
in the checkout with `uv sync --all-extras`, and give the client this, with your own path in it:

```json
{
  "mcpServers": {
    "longrun": {
      "command": "uv",
      "args": ["run", "--directory", "/home/you/breath-first-search", "--no-sync", "longrun", "serve"],
      "env": {
        "LONGRUN_DATA_DIR": "/home/you/breath-first-search/data",
        "LONGRUN_REGIONS_DIR": "/home/you/breath-first-search/deploy/regions"
      }
    }
  }
}
```

A client passes the server little of your shell, so what it is to know goes in `env`. The two above are
what it would find by itself, and are for when they are somewhere else. Where the client does not find
`uv`, give `command` its full path. The database and the routers are the ones a command uses, and have to
be running. `region_status` says which regions the server found; where it found none, that answer, a route
it could not draw and a plan with no map each say which folder it looked in and what to set.

Then ask for a run. `plan` writes to the `out_dir` it is given; one that is not a full path is under the
folder after `--directory`.

## Layout

```
src/longrun/
  core/        deterministic geospatial library; zero LLM dependency; all tests live here
    models/      Pydantic types shared across layers (segments, plan, manifest, profile)
    geo/         GPX I/O, geometry, DEM/DSM/SVF raster work
    routing/     router interface + GraphHopper adapter (scope 4.3, 7.1)
    pacing/      grade-adjusted pace, fatigue drift, ETA vector (scope 6.2, 7.3)
    preferences/ preference profile: schema, provenance, safety floors (scope 6.3)
    scorers/     pure (gpx, context) -> SegmentMeasurements functions (scope 7.2, 7.4-7.6)
    verify/      gpx_verify checks (scope 7.9)
    plan/        scratchpad, manifest, arbitration, plan sheet assembly (scope 8.4, 9)
    export/      GPX 1.1, FIT course, TCX, HTML plan sheet (scope 7.8, 9)
    data/        PostGIS, raster store, external-API cache clients (scope 5)
  adapters/    jurisdiction-specific sources by tier, discovered via entry points (scope 7.10)
  tools/       MCP server wrapping core; one surface for CLI, chat, orchestrator, web UI
  agent/       the scope 8 planning loop as explicit code; LLM called at fixed points
  cli/         `longrun` Typer app; the test harness (scope 10.1)
  jobs/        async job runner with progress events (scope 4.4)
  regions/     build_region steps and coverage report (scope 13)
  api/         FastAPI over the job runner, backing the web UI (scope 10.3)
ui/            React + MapLibre client (scope 10.3)
deploy/        GraphHopper and PostGIS containers, per-region config
tests/         unit, golden routes, adapter contract, human-judged eval set (scope 11)
docs/          scope, architecture decisions
data/          region builds; gitignored
```

The region files in `deploy/regions` and what is under `data/` are found from any folder, by every
command, the MCP server and the API alike: in the folder it is started in if they are there, else in
the checkout it is installed from. `LONGRUN_REGIONS_DIR` and `LONGRUN_DATA_DIR` name another place, and
`LONGRUN_TERRAIN_DIR` one for `data/terrain` alone; `--fixtures` names a folder of frozen layers for one
command (ADR 0148). What is written goes where it is told, or under the folder it is started in: a plan,
and everything `build-region` and the other region commands make, which are run from the top of the
repository.

## Ground rules these boundaries enforce

- **The LLM does not draw routes.** `core/` has no model in the loop and no import from
  `agent/`. Every golden test runs through the CLI against `core/` alone.
- **Scorers measure; preferences assign cost.** Nothing in `core/scorers/` attaches a sign
  to a measurement — that is `core/preferences/` plus the arbitration in `core/plan/`.
- **Router behind an interface.** Only `core/routing/` knows GraphHopper exists.
- **Tool and CLI before UI.** A capability lands in `core/` -> `tools/` -> `cli/` before
  `api/` or `ui/` gets a control for it.
- **Jurisdiction-specific code and data live only under `adapters/`** (ADR 0060): the WZDx
  modules, the NPS units and the portal catalog. Nothing in `core/` names a city or a state.

## Licensing

Code is MIT (see `LICENSE`). Some *outputs* are not, because some of what this project makes
is a derivative of somebody else's database (scope section 14).

**Encumbered by the ODbL if you hand them to anyone**, under its share-alike terms:

| Output | Why |
|---|---|
| The offline LTS table and the tagged `.osm.pbf` a region build writes | derived from OpenStreetMap |
| A GraphHopper graph built from them | the same |
| The `ways`, `nodes` and other OSM layers in PostGIS, and dumps of them | the same |
| Overture layers whose theme is ODbL (buildings, transportation) | per theme, checked at ingest |

**Owed a credit**: a plan sheet, a course file and a rendered map are made *from*
OpenStreetMap. This project treats them as what the ODbL calls produced works, which need not
be shared alike and must say where the data came from. That is a reading and not legal advice.

**How the credit is shown.** `core/export/attribution.py` holds one row for each source: its
licence and the words it asks for. A plan records which sources answered, and only those are
credited. A source with no row prints `LICENCE NOT RECORDED` rather than nothing.

* **Plan sheet**, markdown and HTML: an attribution block at the end, one line a source, with
  each transit feed's own terms.
* **GPX**: in `<copyright>`, and in the description for the transit feeds whose times it carries. A TCX
  has those in its notes and no other credit, and a FIT has none; the sheet has them all.
* **Rendered map**: in the pixels, bottom right.
* **Web UI**: on the map for the tiles behind it, and in the credits panel for the plan.

The HTML sheet and the web UI carry MapLibre GL JS (BSD 3-Clause); its licence is in
`src/longrun/core/export/assets/maplibre-gl.LICENSE.txt`.

The WBGT calculation follows Argonne National Laboratory's program; the notice and
acknowledgement its licence asks for are in `docs/third-party/argonne-wbgt.txt`.
