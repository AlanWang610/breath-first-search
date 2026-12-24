# breath-first-search

A long-run planner: turns a natural-language request or a user-supplied GPX into a
verified route plus a plan sheet, using a real router and geospatial tools. Point-to-point
and loop runs of 20-100 km, anywhere in the US, where traffic stress, heat, water gaps,
and bailouts decide success.

Full scope: [docs/long-run-planner-scope.md](docs/long-run-planner-scope.md).

**Status: implemented and running locally, as of 2026-09-22.** This line said "scaffold —
directories and package boundaries only, no implementation yet" for thirteen milestones
after it stopped being true, which made it the most-read wrong sentence in the repository.

What is actually here: all **21 scorers** of scope §7 and two for §6.3's hills and scenery, all **10 `gpx_verify` checks**, the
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

## A runner's own settings

```bash
uv run longrun profile show                    # every entry, its weight, and who said it
uv run longrun profile set surface dirt        # shows the change, saves on a yes
uv run longrun profile say "I hate steep descents"   # needs ANTHROPIC_API_KEY
uv run longrun profile floor wbgt_hard_c 28     # raise a safety floor; never lower one
uv run longrun notes add "loose dog" --at 39.05,-94.59 --radius 80   # or --way ID
uv run longrun ingest-history export.zip --save      # pace, habits, known roads (ADR 0073)
```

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

Code is MIT (see `LICENSE`). Some *outputs* are not: OSM-derived artifacts (the offline
LTS table, a distributed GraphHopper graph) are derivative databases under ODbL, and
several layers carry attribution requirements. See scope section 14; the plan sheet and
web UI render attribution per source.
