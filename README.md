# breath-first-search

A long-run planner: turns a natural-language request or a user-supplied GPX into a
verified route plus a plan sheet, using a real router and geospatial tools. Point-to-point
and loop runs of 20-100 km, anywhere in the US, where traffic stress, heat, water gaps,
and bailouts decide success.

Full scope: [docs/long-run-planner-scope.md](docs/long-run-planner-scope.md).

**Status: implemented and running locally, as of 2026-09-22.** This line said "scaffold —
directories and package boundaries only, no implementation yet" for thirteen milestones
after it stopped being true, which made it the most-read wrong sentence in the repository.

What is actually here: all **21 scorers** of scope §7, all **10 `gpx_verify` checks**, the
§8.1 planning loop, the MCP tool surface, a Typer CLI, a FastAPI job runner and a React
map client. Nine golden routes run the whole pipeline end to end through the CLI with no
model call; one of them, `kc-say`, starts from a sentence and replays its recorded reading.
Six regions are buildable — Bay Area, Boston, Phoenix, Kansas City, the Ozarks and
Portland–Vancouver — each with a GraphHopper graph carrying LTS as an encoded value; the last
was stood up from its polygon by `longrun region-init`.

What is **not** here, stated because a status line that only lists successes is the same
failure in a new costume:

- **No eval verdict is a person's yet.** Every eval label is `by: claude` or `synthetic`; the
  suite prints the count of human labels on every run, and it is 0 of 5 (ADR 0022).
  Preference pairs are a person's: 50 judged by one runner are in `tests/eval/pairs/` (ADR
  0049, 0050), and a fit on them beats neutral held out. The shipped custom model is still
  neutral (ADR 0021); a runner's plans are drawn with their own fit only after they save it
  with `longrun tune --save` (ADR 0051), and every sheet says which vector drew it. The
  doors a person labels through - `longrun label`, the Judge panel, the Review tab and the
  hosted page - record to `~/.longrun/labels/` first (ADR 0048), and an agent never walks
  through them.
- **Two sources are absent, for two different reasons**: FCC mobile coverage is a manual
  download nobody has made (`deploy/README.md`), and Overture buildings load per corridor
  rather than per region (ADR 0009). HPMS was the third until M31 found a per-state
  service that answers without a token; it loads at region build where the state has one,
  91% matched on Kansas City's arterials (ADR 0012's amendment).
- **The submit form is driven by hand.** `ui/` has a Vitest tier and a Playwright tier, both
  in CI (`ui/README.md`), but a real `POST /api/plans` needs GraphHopper, so the browser
  suite checks the body the form sends and stops there.
- **Tier 4 reads one page, and only with a key.** Every plan asks the extractor that reads
  `adapters/extraction/pages.yaml` (ADR 0062), but the list is new: one page adopted (the
  Nelson-Atkins' grounds hours) and fifteen refused - every National Park Service page is
  drawn by script. A reading needs `ANTHROPIC_API_KEY`; without one a recorded reading
  replays and nothing new is read. One golden, `kc-reading`, replays a recorded reading
  of that one adopted page (ADR 0063); discovery (`longrun pages discover`, ADR 0064) has
  not been run live.

- **The imagery spot-check has not met a real model.** Scope 8.1 step 8 shows a model at most
  ten half-metre aerial photos of segments the map leaves open, and prints what it says as
  advice (ADR 0083). It is tested on a stand-in: how well a model reads a photo is unmeasured.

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
data/          region builds and caches; gitignored
```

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
* **GPX**: in `<copyright>`. A FIT or TCX course does not carry one; the sheet does.
* **Rendered map**: in the pixels, bottom right.
* **Web UI**: on the map for the tiles behind it, and in the credits panel for the plan.

The HTML sheet and the web UI carry MapLibre GL JS (BSD 3-Clause); its licence is in
`src/longrun/core/export/assets/maplibre-gl.LICENSE.txt`.
