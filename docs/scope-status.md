# Where each clause of the scope stands

Against `docs/long-run-planner-scope.md`, 26 December 2026, with every branch merged. No row waits for
another piece of work: what is left waits for a person, or is said to be missing.

Each row was judged by reading the clause and then trying it on a surface. What was tried is named by the
runs below, or by a command, a test or a file. A state says what *this* tree does:

| State | Meaning |
|---|---|
| met | tried here, and it does what the clause says |
| test | not tried by hand; the test named passes |
| partly | the missing part is in the row |
| changed | decided otherwise since the scope was written; the ADR is named |
| person | needs something only a person has: a key, a rating, a watch, a run, a decision |

## Not met, or only in part

1. **Nothing that needs a model has been run live**: reading a sentence (`plan --say`, 8.1 step 1), the
   trade-off sentence (8.4), tier-4 extraction and search (7.10), the imagery check (8.1 step 8), free chat
   (10.2). There is no API key. Each says so and falls back.
2. **8.2, "converges in 2-3 rounds".** Not so at length, and nearer than it was. Plans of 80 to 100 km make 4 to 13
   tries in 180 s where they made 2 to 9, and 4 of 16 end by themselves where 1 did; at 40 to 60 km, 5 of 8 where 2
   did. They end where the old code came to with no clock, after 5 to 6 rounds and not 2 to 3. From an empty cache the
   end takes 110 to 290 s at 80 km and 200 to 330 s at 100, so 180 s is short by up to 150. The clock is what ends
   them: the 200 outside calls ran out first in dense Boston at 80 km, after one try, until the router on this machine
   and a live feed's repeats stopped spending them (ADR 0154). The budget is the scope's and stays the default (ADR
   0129). A runner who will wait asks for more, `--minutes 6` and up to 10, and the sheet of a search that was cut
   short says so: seven plans of 80 to 102 km then all ended by themselves, in 164 to 274 s (ADR 0131).
3. **8.3, "hazards: hard, any".** Partly. A National Weather Service flood or red-flag Warning in force
   during the run is hard and fails check 12, and the sheet says to pick another day or place. A watch, a level
   crossing, a tunnel, a ford, a cattle grid and a windy bridge are soft by ADR 0011. That is a choice, and it
   still differs from the scope. **Only flood and red-flag warnings are read**, the two 7.6 names. A warning
   of a storm surge, a tornado, a fire, a thunderstorm or anything else is not. The sheet speaks of "flood and
   red-flag warnings" and does not add that no other is read.
4. **8.3, crossings at "speed >40" has no unit.** Decided as km/h, OpenStreetMap's own unit and the stricter
   reading (ADR 0002, addendum). In mph, a primary road posted at 56 km/h would not be a hard flag.
5. **GraphHopper in Docker (4.4)** is written and has never been started: this account may not open the
   Docker socket. The routers run from the jar, as user services.
6. **3.9, "any capability exists as a tool and a CLI path".** Some commands have no tool: `ingest-history`, `tune`, `pages`, what
   builds and looks after a region, and `label`, which must not have one. Only `label` has a control in the page.
   The row says why.

## What waits for a person

| What | Why it matters | Where |
|---|---|---|
| Decide on a fit of your 50 pairs | until it is saved every plan is drawn neutral (7.1) | `longrun tune`, then `--save` |
| `ANTHROPIC_API_KEY` | item 1 above: nothing that needs a model has run live | environment |
| `LONGRUN_MASSDOT_API_KEY` | every closure source Boston has (counted in section 13) | https://api-app.massdot-swzm.com/ |
| `LONGRUN_511SF_API_KEY` | closures for most of the Bay Area (counted in section 13), and the timetables of SamTrans, SMART and ACE | https://511.org/open-data/token |
| An API token of AC Transit | the buses of Oakland and Berkeley: `bailouts` is thin there without them | AC Transit |
| `LONGRUN_NPS_API_KEY` | closures in national parks, everywhere | https://www.nps.gov/subjects/developer/ |
| `LONGRUN_ORDOT_API_KEY` | Oregon's roads: Portland's check 6 is skipped for it | https://apiportal.odot.state.or.us/ |
| Keys for New York's and North Carolina's closure feeds | both were open and now ask for one (found 25 December). No region is built there; a plan there says the closures are not checked | their modules in `adapters/wzdx/` say where |
| `LONGRUN_PURPLEAIR_API_KEY` | a second reading of the air | https://develop.purpleair.com |
| `LONGRUN_IDOT_API_KEY`, `LONGRUN_SOCRATA_APP_TOKEN` | Illinois, where no region is built; and a higher limit on city portals. Neither is needed today | `.env.example` |
| The FCC's current coverage files | phone coverage is of May 2021 until then (7.7) | a browser download, `deploy/README.md` |
| Michigan, New Mexico and Oklahoma | their closure sources publish no terms of use. They are read live, held for the run and written to no cache, so a plan that used one cannot be made again offline (ADR 0145): is that enough? | a decision |
| Load a course on a watch | FIT and TCX are read back by a library here and by no watch | `longrun export --fit` |
| Run one, and say how it went | paces, carry and remarks are tested on made-up runs | `longrun feedback` |

A key is given in the environment: `uv run --env-file .env longrun ...`, `UV_ENV_FILE` or an `export`, and the `env`
block of an MCP client. No `.env` is read otherwise (`.env.example`, ADR 0145).

**What to renew, and when.** `longrun region-status` says it with an exit code of 1 when something is past its
date; `longrun build-region NAME --refresh SOURCE` renews it.

| When | What |
|---|---|
| 31 December to 15 January | the calendars of nine Bay Area feeds end: Vine 31 December, Commute.org 1 January, Capitol Corridor 3, County Connection and Golden Gate Transit 9, Marin Transit and VTA 10, Mission Bay TMA 12, SFMTA 15. After its day a plan says it has no times from that agency |
| 31 December and 15 January | Johnson County Transit, Kansas City: eight of its nine routes end on the first day and the ninth on the second. No newer file was out on 25 December; `build-region kcmetro --refresh gtfs` in the first days of January |
| from 1 January | OpenStreetMap is over a week old in every region, and with it levels and graphs (`osm`, then the graph) |
| from 2 January | feeds and places are over a week old (`gtfs`, `places`) |
| until 3 and 11 January | Kansas City's bus calendar begins 3 January and BART's 11 January. A plan before that has no times from them, and says so |

## Runs

| Run | What |
|---|---|
| LIVE | 25 December, all merged: a plan from the shell and one through the API in each of the six regions, 9.5 to 28.2 km, 26 to 161 s of scoring at twice the load the machine has cores for. Every sheet read; what was wrong is in the last section |
| OPS | on LIVE plans in Boston, Phoenix and Portland: a refresh for the same hour and for another day, `edit lock`, `via`, `avoid`, `alternatives`, `choose` and `reroute`, a repair of a GPX from `tests/bench/lines`, and lock, reroute, refresh and diff through the API |
| SFSJ | the scope's own example: `plan --from "stop:San Francisco Caltrain" --to "stop:San Jose Diridon" --start-window 06:00-08:00 --arrive-by 21:00 --avoid-name "El Camino Real"`. 82.1 km, 225 s |
| SF | a 20-24 km loop in San Francisco with a via point, a window, an avoided name and `--set`. 21.9 km, 126 s |
| BOS | Boston Common to Cambridge at 16:30 in December, with `--alternatives`. 5.3 km, 96 s |
| REQ | `plan request.yaml`: Park Street to Harvard, window 15:00-17:00, `arrive_by`, `avoid_names`, `overrides`. 6.1 km |
| FIX | `repair` of the BOS course as a bare GPX, once plain, once with two locks, an avoided name, `--arrive-by` and `--set` |
| EDIT | on copies of BOS: `edit lock`, `unlock`, `via`, `avoid`, `alternatives`, `reroute`, `chat --yes`, `refresh`, `versions`, `diff` |
| HIST | `ingest-history --save` on a made-up Strava zip and on a folder of files: 6 runs, one named as a race |
| MCP | every tool the server lists, called on the BOS course |
| API | `longrun api`: every read endpoint except the labels', a plan and a start change as jobs, a message |
| GEST | the browser tests in `ui/gestures`, against a real server: 86 of 86 on 27 December |
| SUITE | every test that needs no network, in shards; and against PostGIS 96 passed |

SFSJ, SF and the runs down to API are from before the last merges. SFSJ and SF had 0 improvement rounds: scoring used up
the 180 s, which it no longer does (ADR 0090).

## 1. Purpose

| Clause | State | Evidence |
|---|---|---|
| A sentence becomes a verified route and a sheet | person | `plan --say` with no key says why and stops. `kc-say` replays a recorded reading |
| A supplied GPX becomes one | met | FIX |
| The example itself | met | SFSJ kept off the street by name, but 12 of 23 scorers ran. It now takes 138 s with all of them (ADR 0090), and "South El Camino Real" and its kind are avoided too |
| Point-to-point and loops of 20-100 km | met | 18 runs of 20 to 100 km, each under 170 s (ADR 0090). Since Kansas City and Portland were widened (ADR 0122), 42 to 102 km between two places and an 80 km loop in each: ten runs, 125 to 171 s. Boston since 26 December: Hopkinton to Copley Square, to Salem and round by the Blue Hills, 45 to 102 km, and loops of 20, 40, 60, 80 and 100 km that come out at 20, 42, 59, 76 and 97: nine runs, 119 to 174 s but for the 102 km, which took 185 on a busy machine and 179 by itself. At 80 and 100 km between two places there was no time then to improve the first line; since ADR 0125 there is (item 2 has the counts), and `--minutes` gives it longer (ADR 0131). Most long runs keep a crossing of a busy road with no signal, named on the sheet. |
| Anywhere in the United States | met | the default sources are national. A place in no region is refused, and told `longrun build-region AREA.geojson` |

## 2. Non-goals

Respected: no navigation, lodging, training plan, sharing, watch app or push to Strava, and no accounts.

## 3. Principles

| Clause | State | Evidence |
|---|---|---|
| 3.1 The model does not draw routes | met | nothing in `core/` imports `agent/` (`tests/unit/test_layering.py`); a chat proposal names a request field and never a line |
| 3.2 Scorers measure, preferences cost | met | `sun_exposure` gives a shaded fraction and energy with no sign; `--set sun.cool=0.5` changes flags only |
| 3.3 Everything at the time you get there | met | EDIT: moving BOS from 16:30 to 15:00 re-scored the 15 scorers that read the clock and carried 8. Hours that the map does not have are said to be missing, and not that the place is open (new here, ADR 0153) |
| 3.4 Worst N with reasons, no total | met | the sheet's "Flagged segments" |
| 3.5 Late is worse | test | `test_arbitrate.py`, `core/plan/weighting.py` |
| 3.6 Say what was not checked | met | BOS lists 21 sources not checked, each with a reason; every MCP tool answers with a reason. Where no region file or no terrain was found, the plan, the refusal and the tool name the folder and the variable; it used to say that no region was built there (ADR 0148) |
| 3.7 History stays local | met | HIST writes curves, habits and way ids and copies no track. Matching asks the router on this machine unless an address is set elsewhere |
| 3.8 Router behind an interface | met | only `core/routing/` knows GraphHopper; the tests plan with a stand-in |
| 3.9 Tool and command before a control | partly | each control in the page has a command, and what plans, scores, edits or explains a run, or changes the profile, has a tool too: raising a floor (`profile_floor`), keeping a run's preferences (`profile_keep`) and `metrics` since 26 December; since 27 December `avoid_high_stress` and scored `alternatives` on `plan`, `tolerance_pct` on `repair`, `saved_profile` on `refresh_plan` and `mine` on `edit_plan`'s unlock. Options that are the command line's alone: what names this machine's files and services (`--region`, `--profile`, `--fixtures`, `--snapshot`, `--remote-rasters`; `serve` is given the cache, the router and offline for all its tools); `--say` with `--today`, since in a chat the client's own model reads the words; `--no-standing`, which leaves out the floors and notes a runner keeps; `refresh --fail-on-new-hard`, an exit code; `refresh --only`, `--all`, `--replace`, `--out`, `--dry-run` (the tool writes only when asked to) and `--resample-elevation`; `edit choose` and `edit reroute` with `--date`, `--start`, `--only` or `--out`, which in a chat is a `refresh` after; and `edit avoid --polygon`, for which the tool is `repair` on the plan with `avoid_polygons`. A command and **no tool**: `ingest-history` (it reads a whole archive of the runner's own runs) and `tune` (the vector a runner's lines are drawn with is theirs to adopt, ADR 0051), neither built for a chat client; `metrics --write`, since the tool only reads; `summary` (a stored plan in short, for the terminal); `pages` (adopting a page is a person's decision); building and looking after a region, its data and its router (`build-region`, `region-init`, `region-config`, `load-*`, `router-*`, `jurisdiction-table`, `nps-units`) and what a developer runs (`freeze-*`, `promote-adapter`, `adapter-coverage`, `survey-portal`), which are done on the machine and not in a chat; and `serve` and `api`, which start the tools and the page. `label` never will have one (ADR 0048). None of these but `label` has a control in the page |

## 4. Architecture

| Clause | State | Evidence |
|---|---|---|
| 4.1 `core/` in Python, pure scorers, tests with no model | met | SUITE; `test_layering.py` |
| 4.1 numba for the ray-cast | changed | ADR 0003: numpy was fast enough |
| 4.1 One tool layer for every surface | met | CLI, MCP and API all go through `planning.run_plan` and `agent/edits.py` |
| 4.1 Model calls at fixed points with schemas | test | five call sites in `agent/`; person for a live run |
| 4.2 No graph framework | met | the loop is `agent/loop.py` |
| 4.2 Pauses and `needs_input` | changed | ADR 0067: the planner never asks. It settles a close call and says so |
| 4.3 Custom models, areas, matching, elevation | met | MCP `route`, `alternatives`, `map_match`; the graphs carry heights, so hills can be avoided |
| 4.4 GraphHopper in Docker per region | partly | one router per region from the jar, all six answering; in Docker never started, item 5 above |
| 4.4 PostGIS, Overture through DuckDB | met | rows for all six regions, 6.2 million buildings |
| 4.4 Rasters as COGs, windowed | met | terrain and canopy staged for the six regions (ADR 0089). LIVE: every plan has heights and check 4 passes in all twelve |
| 4.4 Region build as idempotent steps with a manifest | met | `build-region` from a bare polygon, run to the end on Columbia, Missouri |
| 4.4 Plans as jobs with progress | met | API: two jobs at once, events as they went. Changes to one plan take turns: `test_api_turns.py`. The command and the MCP tools wait for their plan and are no jobs. All three run one function and say the same lines: each stage, and each try as it begins. The command prints them. MCP `plan`, `repair`, `edit_plan` and `refresh_plan` send them as progress to a client that gives a token (a refresh has one stage and no tries) (ADR 0151, `test_mcp_progress.py`) |
| 4.4 Results cached by tool, arguments and date | met | in `~/.longrun/cache`, with nothing to set (until 27 December only where a cache was named): the same 5 km plan in Kansas City made 39 calls and then none, two MCP calls 41 and none. An answer about today or later is asked again after 3 hours, and one is dropped after 30 days. `--cache` or `LONGRUN_CACHE_DIR` names another place, or `none`. A file that is locked, damaged or full costs the calls and not the plan (ADR 0145, `test_default_cache.py`) |
| 4.4 The scratchpad and manifest are the stored plan | met | `plan.json`, which `refresh`, `diff`, `edit` and `export` read |

## 5. Data stores

From `longrun region-status` and the row counts in PostGIS. That command gives each source's age against the
refresh the scope sets.

| Store | State | Evidence |
|---|---|---|
| Graph with LTS, foot and car profiles, weekly | met | six routers answer; crew drive times use the car profile |
| OSM ways and tags, weekly | met | 2.66 million ways for the six regions and the ground round them, of 24 December. pyosmium, not osm2pgsql (ADR 0010) |
| HPMS volume, class, posted speed, yearly | met | 2025, six states. LIVE: "40 mph by the state's record (HPMS), no sign in OSM". Ozarks and slip roads take no speed from it, for want of signs to check it by |
| Overture buildings, quarterly | met | all six regions, release of 16 December |
| Places, weekly | met | all six, 32 thousand, the same release |
| PAD-US, NHD, TIGER, yearly | met | 61 thousand, 131 thousand and 452 rows in the six regions |
| GTFS, weekly | met | the Ozarks have none to load. Every feed of the Mobility Database whose box meets a region was looked at on 25 December; each spec lists the active ones with a stop in its box that it leaves out, and why (ADR 0122). Two calendars begin in January, see above. person: AC Transit and the 511.org feeds |
| DEM, canopy | met | staged by region (ADR 0089); LIVE: gain on every sheet, canopy checked |
| Sky view factor tiles | changed | ADR 0005; kept as skylines per point |
| Weather, air, closures cache | met | forecasts, AirNow and closures in SF's manifest: 173 calls. The same command with `--offline` makes the same plan from its cache with no request, whether or not a cache was named (ADR 0145), also where the first ran out of time (30 and 48 km in San Francisco), and says first how old its answers are; or it fails and names the answer that is missing or was renewed since, or the map layer that was loaded again. A plan that failed online fails offline in the same words (ADR 0116) |
| Profile, notes, curves, roads, habits | met | EDIT and HIST |
| Strava heatmap | changed | Strava is out |

## 6. Inputs

| Clause | State | Evidence |
|---|---|---|
| 6.1 Generate and repair | met | BOS and FIX. A repaired plan is repaired again from every surface: `repair plan.json`, MCP `repair`, and Repair on the page or `POST /api/plans/{id}/repair`, which change the stored plan in place (ADR 0144, `test_repair_in_place.py`) |
| 6.1 Address, transit stop, coordinates, loop | met | "24 Beacon Street, Boston, MA"; `stop:Harvard`; SF. The names of one request are placed together, in one region, in any order; it was San Francisco's Harvard St unless a Boston point came first (ADR 0123, `test_placing.py`). A point on a bridge or in a tunnel is where it was asked: a run to the middle of the Golden Gate Bridge ended 909 m past it (ADR 0139, `test_where_asked.py`). One that is 15 to 50 m from the nearest way that is neither still goes to that way. `stop:NAME` is the station or centre of that name and not the nearest stop that has the words in it, and where no station is called that the plan warns that it guessed and names the others: Palo Alto was a hospital 5 km from its station. Every plan names the stop taken, up to three others of as good a name, and the walk to the line; a name that only a street has is a warning (ADR 0146, `test_stop_names.py`) |
| 6.1 Date, start time or window | met | REQ took 15:30 from 15:00-17:00 and said why |
| 6.1 Target distance or range | met | SF: 20-24 km asked, 21.9 km drawn |
| 6.1 Overrides for one run | met | REQ; nothing saved until `profile keep`. `<entry>.weight` sets how much one counts (`--set surface.weight=0.8`), on an entry that takes a weight. On the page: "Preferences for this run only" on the plan form, a surface with how strongly, the other weights behind a box (GEST: `vector`) |
| 6.2 FIT files | test | `test_history_readers.py`; my made-up files were GPX |
| 6.2 Strava zip, Garmin export | met | HIST |
| 6.2 Strava OAuth | changed | Strava is out |
| 6.2 Pace by grade, fatigue drift | met | HIST: 2 bins and 3.55% per 10 km. Drift is read from runs of 15 km or more, and is never over 10%: five runs of 5 km with a cool-down had said 45%, and a 44 km plan took 12 hours |
| 6.2 HR against pace | test | `test_history.py` |
| 6.2 Surface and descent sensitivity | met | HIST: descents 0.93x; surface says too few strides off pavement |
| 6.2 Roads run twice or more | met | HIST: 200 ways, matched on Boston's router with no address given (new here) |
| 6.2 Start times and walk breaks | met | HIST: usual start 07:30, used by the commands, the MCP tools and the page's form where no hour is given; the form says which hour that is. Walk breaks: `test_run_habits.py` |
| 6.2 Race, half-distance, 500 m trimmed | met | HIST names the likely race, says "longer than 23 km is extrapolation"; `test_history.py` for the trim |
| 6.2 Minetti with drift when there is none | met | SF's warnings |
| 6.3 Profile file: value, weight, provenance, updated | met | `profile show`, which says what each weight does. One that nothing would read is refused (ADR 0132), and the page offers none there |
| 6.3 Every key in the table, with its default | met | `profile show` prints the eleven and pacing; carry is 500 ml, sun 0 / 0 / 22 |
| 6.3 Sun is not assumed bad; WBGT counts anyway | met | SF: 0% shade, no sun flag. Phoenix golden: WBGT hard on every stretch. A sun weight that no temperature was read for is a warning, with how much of the run (`test_past_the_floors.py`) |
| 6.3 Overrides do not persist unless kept | met | REQ, then `profile keep` made both `stated`. "Keep that", "keep it" and "keep my changes" in the page's chat, `longrun chat` and MCP `read_reply` propose the same, one preference to a button, and nothing is saved without it; MCP `profile_keep` writes with `confirmed=true`. With a stretch selected the answer adds how to lock it, and offers the lock where the plan was run with nothing of its own. "Keep segment 14" and "lock this" are a lock (`test_chat.py`, `test_library.py`) |
| 6.3 A remark becomes a proposal, confirmed before saving | met | with no model, only the chat reads it: the page's pane, `longrun chat` and MCP `read_reply` propose "I don't mind sun when it's cool", and nothing is saved without `--save`. `profile say` and MCP `profile_say` need a model and refuse without one |
| 6.3 Stated over inferred | met | HIST with a stated surface leaves it (`test_cli_profile.py`) |
| 6.3 Inferred only from feedback after a run | changed | `longrun feedback`, the page, the API and MCP (ADR 0095, `test_feedback.py`). An uploaded history infers too (ADR 0073), and keeps its say. A remark counts once two runs agree, and then only settles draws; finish times that agree move the pace, and flags that read the clock follow it |
| 6.3 Floors: raised, never lowered | met | `profile floor`, and MCP `profile_floor` with `confirmed=true`, refuse 32 for WBGT and also loosening the runner's own raise; a preference past a floor says it will not count, on all four surfaces (new here). A refresh applies today's floors to a stored plan by CLI, API and MCP: `test_refresh_settings.py`. The heat floor counts in the choice of a start and is the limit the HTML sheet prints: `test_runner_heat_floor.py` |
| 6.3 Ask in context, at most 3; two at first use | changed | ADR 0067 |
| 6.4 Arrive-by, earliest start, total budget | met | a 20 minute budget and a late earliest start on a 10:00 run: two hard flags, and check 9 fails. A misspelled one is refused by the command, a request file, the API and MCP (ADR 0138) |
| 6.4 Via points, avoided ways and areas | met | SF, FIX, EDIT. A name that no street on the map has, with a letter or two wrong in one word, is read as the one street near the run it can be. Any other is a warning with the nearest names (ADR 0117). A line the runner brought is taken off both by `repair`, before its flags; one that still runs along such a street or through a drawn area fails check 13 and says where, how far and why (ADR 0134, `test_avoid_in_repair.py`). It is taken by a point it misses in the same way: the stretch nearest it is replaced, and check 11 says why where it cannot be (ADR 0140, `test_via_in_repair.py`) |
| 6.4 Locks and pins | met | FIX, EDIT. Where a lock and a via point cannot both be kept the lock is, and a warning says how far off the point is (ADR 0118) |
| 6.4 About 3 minutes, caps on calls and tiles | met | what was asked in the last hours is not asked again and costs none of them (4.4). Caps are in the manifest (200 outside calls, 10 tiles, 180 s, and 1,000 requests to a router on this machine, which is no external service: one elsewhere is charged as outside, ADR 0154), and 18 runs of 20 to 100 km kept to them (ADR 0090). A day past the forecast is not asked for, and a call is kept back for the turns: 28, 48 and 94 km loops dated in March and July took 41, 84 and 81 calls where each had used all 200 and had no turns (ADR 0114). Plans of 80 to 100 km try 4 to 13 stretches in that time, where they tried 2 to 9 (ADR 0125, ADR 0129). `--minutes`, on every surface, gives one plan 1 to 10 minutes and the calls to match, 200 outside and 1,000 to the router for each 3 (ADR 0131). A live transit feed is downloaded and charged once a plan, where one of 21 km asked for it 41 times (ADR 0154) |
| 6.4 The ray-cast coarsens before time runs out | met | `test_raycast.py`. No run of 20 to 100 km needed it: shade took 11 to 37 s (ADR 0090). An 80 km plan given 26 s and 16 s cast at reduced and minimal resolution, and the sheet said so (ADR 0125) |
| 6.4 Snapshot pins | met | SF's manifest: OSM date, feed versions, graph. Adapters: each one asked, by a hash of its code or its catalogue row (nothing wrote them until 26 December) |
| 6.4 No route names the pair that failed | met | Boston to a harbour island: names the two points and why. No route goes by ferry (ADR 0130) |

## 7. Tools

All are on MCP. Those marked CLI have a command of their own; the rest are in every plan. A tool for one
scorer answers with its measurements, its flags and a `worst` list of at most five, each with its kilometre.

| Clause | State | Evidence |
|---|---|---|
| 7.1 `route` | met | MCP, in the city the points are in (new here: it asked the Bay Area) |
| 7.1 `alternatives` | met | MCP on the 20.2 km Boston loop: three ways past 300-900 m, 20.3 km each, the rest of the line as it was, 11 s. CLI: each scored, with the command that takes it. It used to redraw the rest |
| 7.1 `elevation_profile` | met | MCP on the Phoenix plan: 56 m up, 28 m down, no sample missing |
| 7.1 `map_match` | met | MCP: 244 of 244 points on a way |
| 7.1 LTS per way, in the graph | met | `osm_lts.way_lts`; graphs say which rules (`+lts3`) and speeds they hold |
| 7.1 Six parameters; surface and hills from the profile | met | the sheet's "Drawn with" line names every term sent, scenery and directness too, and says neutral only of none (ADR 0133). Neutral until fitted (ADR 0021) |
| 7.1 Missing sidewalk on a collector | test | on roads known to have none, where the graph says (`no_sidewalk`), as the six here do since 2026-12-27. On an older graph the term is on every collector, and a plan it draws says so (ADR 0133). At 1.0 until a fit moves it |
| 7.1 Hard excludes | test | `verify_lts_routing.py`, contract tests. Of ways, and of shut gates in the middle of one. The router ignores a gate where ways meet, so a line it draws can go through a shut one there: `legality` reads the gate and the loop goes round it (new here, ADR 0150, `test_gates.py`) |
| 7.1 Weight by position not in the router | met | `core/plan/weighting.py`, used by the loop only |
| 7.1 Tuning on pairs and known roads | person | `longrun tune` fits; saving is the runner's (ADR 0051) |
| 7.1 Acceptance metrics | met | on every sheet; `longrun metrics --router` adds the detour ratio (CLI). Published for the ten recorded plans in `docs/tuning.md`, 26 December; a test holds the table to them |
| 7.2 `segment_hostility` | met | MCP; volume, class, speed surveys (2,034 ways), notes, known roads and posted speeds. On a supplied line a hard flag is checked against the router's match, as `legality` is |
| 7.2 `crossings` | test | `test_crossings_by_place`: by which side of the road the route is on, so one it also runs along counts. At a signal on a followed stretch only if the sheet, the cue sheet and the course files say which, and it is on that road (ADR 0111) |
| 7.2 `stop_density` | met | MCP. One stop per junction the runner goes through (ADR 0127) |
| 7.2 `surface_profile`, long shoulder running | met | MCP; its imagery check is person. A shoulder with no sidewalk and a roadway with neither are two flags, and both are raised. The shoulder is said and not weighed, and every road for cars is taken to be crowned (ADR 0141) |
| 7.2 `cue_sheet` | met | MCP: 47 turns, 41 ambiguous, on the BOS course. A plan with no turns has a warning (ADR 0114). At 98 to 102 km in four regions the list has 387 to 525 turns and takes 4 to 8 s. The one that never came was of a line by ferry, which none is now (ADR 0130), and a stored one like it has its turns too (ADR 0131) |
| 7.3 `pacing_model` | met | MCP. The three tools that time a GPX, this, `distance_markers` and `services_along`, take it from one place, and give a plan's times for the same line, to some seconds where the file has only its corners (new here, `test_tools.py`) |
| 7.4 `sun_exposure` | met | MCP; footprints, heights and canopy |
| 7.4 `heat_stress` | met | MCP; WBGT from sun, wind and humidity (ADR 0074) |
| 7.4 `microclimate`, several points | met | MCP; NWS first |
| 7.4 `air_quality` | met | MCP; AirNow and Open-Meteo. Hours past the end of the model are not down as checked, and the sheet says when it ends (`test_start_not_given_up.py`). PurpleAir: person |
| 7.4 `lighting` | met | MCP; BOS has minutes in the dark. The sheet says how much dark ground is tagged lit, tagged unlit and not tagged, and the last is a warning (ADR 0119) |
| 7.5 `services_along` | met | MCP and CLI: every kind, "in Boston Common" for park fountains. Urgent care is read at the hour the run is nearest to it: at 06:00 in Malden the one 38 m off the line is said to be shut, and at noon it is the nearest and open (new here, ADR 0153). That hour is the plan's own for the same line, and what it rests on is in `caveats`: it had counted 24 signals and gates for a plan's 17, and no dirt (new here) |
| 7.5 `resupply_schedule` | met | MCP; SF: 42 min without water, 420 ml. A gap past its limit says how far the nearest open water or toilet off the line is, or that none is mapped within 2 km (ADR 0137). A place with no hours on the map counts, and says so in place of "open at arrival": 157 of 158 on 11 km of Boston at 03:00, where food was 10 min apart and is 69 between places known to be open. The sheet has both, and one figure at noon (new here, ADR 0153, `test_hours_not_on_the_map.py`) |
| 7.6 `closures`, four tiers, per jurisdiction | met | SF flags tier-3 street permits; BOS names seven places whose closures nobody could check. A nearby one says its road, distance and dates (ADR 0119). Every source says whose roads it covers, and a town where only a state's feed was read says `state roads only`, as does one that has stopped sending to a feed it shares. A feed whose own date is over 14 days old clears nowhere (ADR 0120) |
| 7.6 `trail_status`, `access_hours`, tides | met | MCP, each saying which agency publishes nothing. A park is asked about under its own manager, and every park the line enters is named. No park's hours were read on six routes of 26 December: they want the parks service's key, or a model to read a page (ADR 0121, `test_park_managers.py`). Tides: of the ground the line is on, a beach by the sea or a tidal flat, with a way under it or none, and not of a boardwalk over it, nor of a path or promenade beside it (nearly always so on a recording 5 m out). Less than 30 m of one is not said, unless the way itself says that the tide covers it. A beach's flag says that the map does not say how far up the tide comes; wet sand below a beach's outline is in no area and has no word. It wants the region's `tidal_areas` loaded, and a line near the sea says so where they are not (new here, ADR 0156, `test_tidal_areas.py`). A gate on the line that has `opening_hours` on the map is asked at the arrival, and hours nobody can read are said to be unread (ADR 0150, `test_gates.py`). A gate, a park or a tide that is shut then says when it opens, and a warning says what start would find it open, or that the one that would is outside the hours given or breaks a time limit (new here, ADR 0152, `test_start_on_arrival.py`) |
| 7.6 `legality` | met | MCP. A flag on a supplied line is checked against the router's match first; what that does with a noisy one is measured below. A gate the line goes through is read off its own node, `foot` first: a locked one was passed with no word. Shut is a hard flag; one that may be open on foot, as a locked one on a trail or a road may, or that shuts only the way leading off there, is said and flags nothing; the only gate out of where a run begins is taken for the runner's own. A gate beside the line is not told: none of 9 within 15 m on 64 drawn runs was (new here, ADR 0150). Chains, blocks, turnstiles and fences are read once a region's nodes are loaded again |
| 7.6 `hazards` | met | MCP; rail, tunnels, bridges, wind, fords, cattle grids, snow, flood and red-flag warnings, and no other kind of warning (item 3). A Warning in force during the run is hard, wherever on the line it is; silence counts for three days ahead (ADR 0110): `test_weather_warnings`. A railway in its own tunnel or on its own bridge is not a crossing |
| 7.7 `transit_at` | met | MCP and CLI: San Francisco, Boston, Johnson County until 31 December; Kansas City's own buses from 3 January, and until then every board there says they are not on it (ADR 0065). Where nothing leaves the nearest five stations, the nearest that something leaves is listed too (ADR 0146, `test_timetable.py`) |
| 7.7 The departures at a finish and a start | met | LIVE: by the nearest stop on foot that something leaves, within 1 km in a straight line and 1.5 km of walking, which the router says; with no router the sheet says that it is a straight line. It was the nearest stop: downtown Vancouver had "nothing leaves" with six lines 73 m further on, and a Boston loop done at 01:11 had it 46 m from Park Street. "Nothing" is said when no stop in reach has anything, and the sheet says when a nearer one was passed by. Live times and cancellations are of the stop used (ADR 0146, `test_transit.py`) |
| 7.7 GTFS-RT where published | partly | asked: BART, MBTA, Santa Cruz METRO, Emery Go-Round, Mountain View Community Shuttle, SMART (Wilsonville); alerts alone from ClackCo Connects, Sandy, the Washington Park Shuttle, MVgo and Yamhill County. The first two of those five have live trips with another timetable's ids; the last two run loops, and whether their feeds can tell a return from a late bus is not yet seen. The database holds the new ones once `longrun region-terms` or a build has run. Not asked: C-TRAN (down on 27 December), and Valley Metro, whose address carries a key nobody was seen to publish. person: a key for VTA, SF Bay Ferry, VINE, RideKC, Tillamook, Muni, Caltrain, Tri Delta, TriMet and Marin (ADR 0079) |
| 7.7 `bailouts` | met | MCP; stations and pickups marked likely or possible. LIVE: next departures at each |
| 7.7 `crew_points` | met | MCP; 213 meet points, drive times from the router the run has: a repair, the region's own and `serve --router` as well (ADR 0134). A meeting place on a bridge is driven to where it is, and none is ever in a tunnel (ADR 0139). Where a drive is missing the coverage entry is not `checked` and says why (ADR 0154) |
| 7.7 `cell_coverage` | met | MCP; the FCC's 2021 map, and it says so |
| 7.7 `start_time_optimizer(gpx, date, window)` | met | MCP (new here: it took no window); in a plan with `--start-window`. It takes no time limit, so its coolest start is of every one it swept, and says so: the limits are a plan's (9, start-time table). With no forecast the sun and the dark choose the hour, and the reason says so: 05:30 and not 10:00 for 48 km in Portland in July (ADR 0115). Every start is also asked what is shut when the run gets there: gates, parks, tides and closures. None of these was, and Cowell-Purisima was given 06:00 with its gate opening at 08:00 and the window open to 09:30 (new here, ADR 0152). Not compared across starts: a trail notice with hours of its own, high wind, and the air by the hour |
| 7.8 `import_route`, `lock_segment`, `pin_waypoint` | met | MCP; `edit lock`, `edit via`. A line drawn here goes through a new point at `edit reroute`, one the runner brought at the next repair, from a shell, a chat client or the page, and the answer names which (ADR 0140, 0144). `lock_segment` and `pin_waypoint` change the stored plan and say which file they wrote: given the scratchpad `plan` also returns, they answered success and wrote where nothing reads, and now change the plan beside it, or refuse where that is another's or none. A GPX, which has nowhere to keep a lock, a missing file and a range that ends before it starts get a reason (new here, ADR 0149) |
| 7.8 `route_diff` | met | MCP and CLI: "1.98-4.91 km (+310 m): crossings -1 soft; ...". The two lines are laid side by side in the order they are run, so each difference is set against the part of the other that stands in for it: another way home on an out-and-back, a loop run the other way (said to be), laps (ADR 0147). One in the middle of a long straight edge is put where it is. The parts, with "on the rest of the line", make the whole, in flags and in metres |
| 7.8 `distance_markers` | met | MCP: miles with times, and in `caveats` what those rest on. A GPX with a date is timed as a plan of it is, signals, gates, surface and the runner's own standing time with it: on 5.4 km in Boston the 5 km marker was 5 minutes early (new here, `test_tools.py`) |
| 7.8 `refresh_plan` | met | MCP on the Portland plan with no date and no start: kept 28 December 09:00, 15 scorers asked again, 34 s. CLI and API in OPS. The same hour keeps its reason and what was found of the locks; a changed floor, preference or note is applied and named. On another day, "arrive by" and "not before" go with it (ADR 0092). The sheet follows a `plan.json`; beside a plan of another name it is left alone, as it may be another plan's (new here, ADR 0149) |
| 7.8 `place_notes` | met | a note on a way near BOS reached the next re-score, and a refresh by any door: `test_refresh_settings.py` |
| 7.8 `export` GPX, FIT, TCX | met | CLI, MCP, API: all written, FIT read back with `fitdecode` |
| 7.9 `gpx_read`, `gpx_write` | met | MCP |
| 7.9 `gpx_verify` | met | MCP; its checks follow. Beside them it says where a line goes through buildings, which no check looks at (ADR 0124), and where it is in a lake, a river or the sea (ADR 0157) |
| 1 valid, 2 near a way, 3 no gaps | met | BOS passes |
| 4 heights agree with the ground | met | LIVE: passes in all twelve |
| 5 nothing illegal | met | BOS passes, and its bare GPX now does too. A supplied line that may be on such a way or beside it is skipped, with the places named (ADR 0096). A shut gate on the line fails it, and one that may be shut leaves it skipped with its kilometre (new here, ADR 0150). It passed both |
| 6 no active closure | met | `skipped`, naming the place, the feed or the key, until every feed that covers the line has answered, and for a place whose own roads no source publishes (ADR 0013, addenda; ADR 0120). It is `skipped` too where a road is said to be shut along the line by a record that may not fail it, a city portal's or one of over 180 days, and names it with its dates and age. Whether the line goes along a closure or crosses it is judged piece by piece, and a closed motorway, ramp or road on another level closes nothing to a runner who is on another way (`test_alongside.py`). So it passes only on a line whose every town, county and manager of a park it enters publishes its own closures, which is rare: Phoenix and five cities round it do, and in Kansas City the Kansas side of it. The LIVE plans in both from before this say `passed`; Kansas City's no longer would, nor would one through a park whose manager publishes nothing. A detour may go into a place no adapter covers, and both sheets name it (ADR 0090, `test_loop.py`) |
| 7 distance | met | SF passes |
| 8 no dangerous crossing | met | BOS fails it, by name, at 1.63 km |
| 9 time limits | met | see 6.4 |
| 10 locks unchanged | met | FIX with two locks. After an edit it is `skipped`: `reroute` itself puts a locked stretch back, keeps what the new line still runs of it, or says which part it could not (OPS) |
| (ours) 11 passes the points asked for, 12 no weather warning, 13 off the ground to avoid | test | none is in 7.9; `test_weather_warnings` (ADR 0011), `test_avoid_in_repair` (ADR 0134) |
| 7.9 `imagery_tile`, about 10 a plan | met | MCP: a USGS tile; cap of 10 in the manifest |
| 7.9 `render` | test | `test_render.py`; CLI and MCP (ADR 0082) |
| 7.10 Plug-in modules by jurisdiction, kind, tier | met | `longrun adapter-coverage` |
| 7.10 Boundaries to jurisdictions to adapters | met | BOS names Boston, Cambridge and the reservation |
| 7.10 Nothing there: search and read, at most 0.5 | person | ADR 0080; `test_plan_search.py`. Needs a key |
| 7.10 A good reading becomes a draft adapter | test | `longrun promote-adapter`; `test_promote.py` |

## 8. The loop

| Clause | State | Evidence |
|---|---|---|
| 8.1 step 1 parse | person | `kc-say` replayed; form, flags and request file need no model |
| 8.1 step 2 history, profile, notes | met | HIST, EDIT |
| 8.1 steps 3-5 draw, pace, score | met | BOS, FIX |
| 8.1 step 6 alternatives, locks, 5 rounds | met | BOS and FIX tried several stretches each. Longer lines get theirs too, and past the run's tolerance a way round adds no more than the hard-flagged ground it takes off is worth, a dangerous place counting at least 200 m; what is left for distance is a warning (ADR 0097). A longer way that nothing measured prefers is not taken, and of several that are as good the best length is (ADR 0128). Pieces of a dangerous road up to 500 m apart are asked about together once each has been tried alone (ADR 0127). A long gap in water or toilets is tried past an open one within 1 km, or two or three together: Phoenix, 40 km, lost its hard gap of 160 min, and Boston, 80 km, one of two. The clock ended the 80 km plan before the other, and in Kansas City no tap broke 309 min under the limit; the sheets say so (ADR 0137). A way round may leave or join the line on a bridge or in a tunnel; it was thrown away for missing the line, and the sheet said there was no other (ADR 0139) |
| 8.1 step 6 conflicts put to the user | changed | ADR 0067 |
| 8.1 step 7 sweep before the last round | met | REQ. A start that is clear of a closure that fails the plan, of tidal ground near high water, of hard heat, of time without water past its limit and of a shut gate is taken before one that is not, in that order and behind warnings and time limits; the reason says so where that settled it, and where every start meets one (new here, ADR 0152, `test_start_on_arrival.py`). Hard heat is past the runner's own floor where they raised it, for the hour taken and for one offered: `test_runner_heat_floor.py`. A start is given up for a source that was silent only where that could hide a hazard and the start is no safer than the one it would replace; the next best is then tried, and the source is named. Boston, 23:00-06:00 and not before 05:00, took 23:00 because AirNow has no forecast for the third day; it takes 06:00 and says so (ADR 0090, addendum; `test_start_not_given_up.py`) |
| 8.1 step 8 imagery | person | built, `agent/spot_check.py` (ADR 0083), and never run with a real model; the manifest says it was skipped |
| 8.1 step 9 verify and go back | met | the loop picks a failing check's stretch (`test_loop.py`); a way round a dangerous crossing (check 8) is weighed like any other (ADR 0097). A gap in a supplied line is asked about itself, each kind of failure has a round, and a gap the runner locked says so; a line with two gaps used to keep one (ADR 0123). `plan --rounds 0` goes back too, and the help, which said such a line is scored once, says so (ADR 0139); `repair --rounds 0` and `--score-only` reroute nothing |
| 8.1 step 10 outputs | met | section 9 |
| 8.2 1.0 to 40%, then up to 2.0; heat to 1.5; not legality | test | `test_arbitrate.py` |
| 8.2 Settles in 2-3 rounds | **no** | item 2 above: 5 to 6 rounds, and at 80 to 100 km the clock ends 12 of 16 plans before that (ADR 0129); with `--minutes 6` it ended none of 7 (ADR 0131) |
| 8.3 Hostility, dry gap, heat, grade, daylight, time | met | codes seen in BOS, SF and the goldens; floors in `preferences/floors.py` |
| 8.3 Crossings | met | item 4 above; `test_crossings_by_place.py` |
| 8.3 Hazards hard | partly | item 3 above |
| 8.4 By tier, then a weighted sum | met | severity x w(d) x (1 + the entry's weight), for the soft flags that answer to an entry; water never counts for less, and `surface`, `sun`, `scenery` and `hills` have their strength in the severity (ADR 0132). Tried: Kansas City, 4.8 km, `profile set stops_tolerance 2 --weight -1`: no round goes to stops, and the line keeps clear of the crossing it took at 0. `test_arbitrate.py`, `test_loop.py`, `test_alternatives.py`, `test_start_choice.py` |
| 8.4 Turns in the comfort tier | met | a way with at least three turns more than the line is worse by how many, below safety and heat, in the rounds and in `edit alternatives`, at most as much as a small flag, and "about +7 turns" is said of it. No ground is flagged for them. On a line no router drew they cannot be counted and tell nothing apart, so a runner's own GPX is not moved for them (ADR 0136; `test_turns.py`) |
| 8.4 Never silent, one line on the trade | met | "kept original over alternative 1", with the length and the flags it would have cost (new here: it said "within 0.15") |
| 8.4 What is left is always listed | met | both sheets: the five worst of each scorer in full, the longest first where they are as bad as each other, and every other hard one by its kilometre. The soft ones after those are counted, and drawn on the maps |

## 9. Outputs

| Clause | State | Evidence |
|---|---|---|
| GPX with track and every kind of waypoint | met | SF: water, toilets, food, bailouts, crew, medical, hazards, markers. A `gate` is one that is shut on the map, or shut or of unread hours when the runner gets there. On these it had none; a repair of a line through the Felton Gables gate has it, as one that may be shut (new here, ADR 0150: a locked gate had no waypoint before). A hazard is a tunnel, a railway or a ford, and where each dangerous road or crossing left on the line begins |
| FIT course and TCX | test | `test_export_course.py`, and three plans of 42 to 103 km. For the 200-point limit: dangers, gates and signals to cross at are never dropped; then water, toilets and urgent care, one at a spot; then turns, whole up to a distance the sheet gives (20 to 46 km on those three), with a tenth of the room held for distance markers, of which every one or every second is left; then a bailout every 3 km, for which one file of those three had no room. `--parts auto` keeps every turn and marker and a bailout every 3 km, in 2 to 3 files (ADR 0081, ADR 0142) |
| Sheet as markdown | met | SF |
| Sheet as one HTML file with an embedded map | test | `ui/gestures/sheet.spec.ts`: MapLibre in the file, and a drawn SVG without a network (ADR 0082) |
| Distance, gain, duration, finish | met | LIVE |
| Elevation profile and grades | met | LIVE: a drawn profile, the range, the longest climb and a table of grades |
| Worst N and what was tried | met | BOS |
| Water and toilet gaps, carry | met | SF. With how many taps, toilets and places selling food have no hours on the map, and what the carry is without the shops that have none (new here, ADR 0153) |
| Sun, heat by hour, daylight | met | SF, BOS |
| Start-time table | met | SF, REQ. A column says what each start finds shut, where any start does; the count of places not shut says that it has the toilets in it (new here, ADR 0152). Where the run has a time limit each start says that it is kept, or which one it breaks and by how much, and the coolest and shadiest are of those that keep them. Where none does, it says so. Boston at 16:30, done by 18:00: 17:00 is the coolest, where the sheet had said 19:30. Transit is that of any stop within 1 km of the finish, one question for all the rows: Vancouver's 13 were all "none" and are all "running" (ADR 0146) |
| Trade-offs in one line | met | BOS |
| Bailout and crew points with times | met | SF, BOS. Of more than 12 meet points the table shows some, with the drive between those shown (ADR 0134). Where one is missing, for whatever reason, the table says why (ADR 0154) |
| Cue sheet | met | LIVE: every turn names its street or its kind of way (footpath, sidewalk along ...). 62% to 78% of those in a city have no street name of their own, being on footways |
| Coverage, with confidence | met | SF |
| Warnings | met | LIVE: pacing, sidewalks, who was not asked, a safer way left for its length. Those that say whether to run it at all are above the distance too, traffic, heat and a dry gap past a safety floor among them (ADR 0117): `test_sheet_sections.py`, `test_past_the_floors.py` |
| Manifest | met | SF |
| Stored plan for later refresh and diff | met | EDIT |

## 10. Interfaces

| Clause | State | Evidence |
|---|---|---|
| 10.1 `plan request.yaml` | met | REQ; `minutes` is a key of it too (ADR 0131) |
| 10.1 `repair route.gpx` | met | FIX; `--avoid-name` and `--avoid-polygon` take the line off that ground (ADR 0134) |
| 10.1 `build-region poly.geojson` | met | run to the end on Columbia, Missouri |
| 10.1 `refresh plan.json` | met | the plan's own day and hour without `--date` and `--start`; `test_refresh.py`, `test_doors.py`. `--out` takes a file, or a folder for its `plan.json` and sheet, and writes no sheet for a file of another name, so another plan's is left (a folder named is written in, and a plan there is kept as a version); it did both on a Boston plan (new here, ADR 0149). For every command that writes a plan, a sheet, a course or images, a folder where a file is wanted, or a file where a folder is, is refused before the work and not in a traceback after it |
| 10.1 `export plan.json --fit` | met | EDIT; a course needs `--out` |
| 10.1 Goldens run through the CLI | met | SUITE |
| 10.2 "use B for segment 14" | met | `longrun chat`: "replaces km 0.44 to 0.87 (+88 m), locks it", and the score differences where the map is showing the line or the planner passed over it: a line asked of the router there and then is said to be unscored until it is used; "2B" names a line the planner passed over, as the sheet and the page do |
| 10.2 "avoid Foothill Expressway" | met | the same with "Longfellow Bridge" and `--yes` drew 5.8 km without it. On a line the runner brought the street is kept for the next repair, as a point to go by is, and the answer says that nothing has moved yet: "avoid Van Buren Street" on a 2.4 km line in Phoenix found 1.5 km along it, and the repair left none. A name that is no street there is refused, and a park is kept as its ground (ADR 0144, `test_doors.py`) |
| 10.2 "I don't mind sun when it's cool" | met | in the chat; not through `profile say` without a model, see 6.3 above |
| 10.2 From an MCP client | met | `read_reply`, `edit_plan`, `explain_plan`, `profile_say`. An argument a tool does not know is refused by name, with the one that was likely meant: `arive_by` made a plan with no limit, and `start_time` had `pacing_model` answer for 07:00 (new here, ADR 0138). The server finds the region files, the data and the terrain from whatever folder the client starts it in, and says where it looked when it does not: started in `/`, a Boston route went to the Bay Area's router and a San Francisco plan had no map (new here, ADR 0148; README has the client's settings). A tool given a plan's scratchpad says what that is and names the plan beside it, and a lock or a pin goes to that plan (new here, ADR 0149). A segment goes by its id as the sheet writes it, in `read_reply`, `longrun chat` and the page's chat: "lock s00014", "avoid s00060 to s00092". `explain_plan` takes one. "avoid s00014" was staying off a street of that name; an id the plan has not is said to be that (new here, `test_chat.py`). Other wordings need a model: person |
| 10.3 Map, flags by tier, dashed alternatives, markers, overlays | met | GEST: `layers`, `choose`, `select`; `long` for a 55 km run at 1280 and 390 px |
| 10.3 Choose, drag, lock, draw an area; only what is affected re-runs | met | GEST: `edits`, `drag`, `choose`. A drag or an area on a line drawn here is followed by a re-route, and on one the runner brought by a repair, which moves the line there and keeps the rest (ADR 0144; the browser test stands in for the router, `test_repair_in_place.py` runs the repair itself). A repair scores the line again as a plan does, with every scorer, also where the line did not move. A way passed over that goes against what was asked since (an area or a street to avoid, a point to go by) is not offered, and a line put in by hand through a drawn area says how far and where |
| 10.3 Timeline, all series, scrubbing | met | GEST: `timeline`, `layers` |
| 10.3 Start slider | met | GEST: `drag`; API moved a start in 39 s. An hour that breaks one of the run's time limits says so before it is used, in the table as well, and is not offered as the coolest or the shadiest |
| 10.3 Preference panel | met | value, how strongly a surface is wanted, and on request how much each other entry counts; one that is not the usual is always shown. GEST: `library` |
| 10.3 Chat beside the map | met | GEST: `library`; API answered "why is segment 123 flagged" |
| 10.3 Plan list, refresh, diff, exports | met | GEST: `library` |
| 10.3 Region status | met | GEST: `library`; API. Ages and the graph are worked out when asked, as `longrun region-status` does. It says "not built on this machine" where the manifest is another checkout's |
| 10.3 FastAPI over the async job runner | met | the API's writes are jobs. The CLI and the MCP server do not use the runner, as the scope has it: they run the same `planning.run_plan` and wait for it (ADR 0151) |
| 10.3 The plan schema is the contract | met | GEST: `contract`. A write with a field nobody knows is refused (new here: a misspelled `arrive_by` was dropped) |

## 11. Testing

| Clause | State | Evidence |
|---|---|---|
| Goldens through the CLI, no model | met | ten of them |
| Adapter contract tests on recordings | met | `tests/contract` |
| "Would you run this" labels | met | `tests/eval/cases` has eight labels, all one person's since 1 January 2027: four `yes`, three `no`, one `unsure`. They were judged from the sheet and the map, not by running. They found that a sheet did not say a line was in San Francisco Bay, said "no sidewalk" of a road with one, and had no number for a want of phone signal: all three are changed (ADR 0157). 50 pairs, a person's, are in `tests/eval/pairs` |
| Boston, Phoenix, Ozarks, Kansas City state line, Bay Area | met | a golden each, and LIVE in each and in Portland |
| Phoenix "verifies a `sun.hot > 0` user still gets a sane plan"; Boston's `sun.cool` and darkness tolerance | met | the two goldens' recordings run again with the weight set: every flag and warning of the heat and of the dark is as without it, and the sheet says the sun has a weight. After dark the weight flags nothing: there is neither sun nor shade. `tests/golden/test_sun_seekers.py`; on a stretch half in shade, `test_scorer_heat.py` |

## 12. Known limits

| Clause | State | Evidence |
|---|---|---|
| Missing tags are unknown, and reported | met | SF: "Sidewalk data is missing on 0.5 of 21.9 km (2%) ... unknown, not safe". Lighting has the same warning (ADR 0119), and so has a road with no sidewalk whose shoulder is not mapped: Powisset Street, "Shoulder data is missing on 2.4 of 2.4 km (100%), on roads with no sidewalk". A fountain that does not say it is for drinking is not counted as water (ADR 0078), and the sheet does not mention it: of the 230 in the six regions that say, 228 are not. Opening hours that are missing are counted and said, apart from those that cannot be read (new here, ADR 0153) |
| Local streets default to low volume | met | with no volume, a residential street is LTS 1 and a tertiary 2, at confidence 0.55 (`lts_from_tags`); `test_scorers_lts_extra.py` |
| Unchecked closures reported | met | BOS |
| Extrapolated pace labelled | met | SF, HIST |
| Imagery only as a capped check | test | advisory, changes no flag |

## 13. Regions

| Clause | State | Evidence |
|---|---|---|
| Steps 1 to 5, from a polygon to a region that plans | met | `region-init` stood up Portland; `build-region` ran to the end on Columbia, Missouri. `region-status` lists what each holds, how old it is and who can be asked, counted below |
| California-only code lives in adapters | met | checked by reading every module for place names, coordinates and state codes, not by a text search only. The form opened on San Francisco with a fixed date, three messages named `bayarea`, and departures read one region's feed. All fixed. `test_jurisdiction_code_stays_in_adapters.py` holds it. Credits naming a Californian agency remain in `attribution.py` |

**Whose closures can be asked about.** Every state, county, town and manager of a park that a region meets,
as step 4 of `build-region` counts them. A feed that waits on a key nobody has set is a source, and answers
nothing. A state's feed covers every town in it and holds the state's roads, so check 6 needs the last
column (ADR 0120). Counted 26 December, with Boston wide and the managers of city parks loaded.

| Region | They number | With a closure source | Of those, wait on a key | With one for their own roads |
|---|---|---|---|---|
| Bay Area | 445 | 445 | 165 | 1 |
| Boston | 658 | 658 | 658 | 0 |
| Phoenix | 88 | 88 | 0 | 8 |
| Ozarks | 9 | 9 | 0 | 1 |
| Kansas City | 157 | 157 | 0 | 4 |
| Portland | 1,808 | 1,808 | 1,752 | 1 |

Most of each number are managers of parks: 1,727 of Portland's, of which most are owners' associations with a
piece of open space.

## 14. Licensing

| Clause | State | Evidence |
|---|---|---|
| ODbL for OSM, the LTS table and graphs | met | README "Licensing"; first line of every sheet's attribution |
| Overture by theme, recorded | met | SF's sheet names each theme's licence |
| Public domain sources, Meta/WRI, AirNow, USGS, Nominatim | met | `core/export/attribution.py`; one line per source used. Every source a scorer can record has a row, which `test_verify_export.py` reads off the code; place notes and the pacing model had none. A plan given places by name says once what the geocoder took each for and credits it, from every surface and through every edit; until 26 December none did (ADR 0135) |
| PurpleAir key per user | met | read from the environment only |
| GTFS recorded per feed | met | all 48 feeds, each agency's page read (ADR 0066, ADR 0135): 35 name their terms and 13 say none were found, with the day and where. Sheets, GPX, TCX and the page print them with the credit they ask for. The database holds them once `longrun region-terms` or a build has run |
| Strava and Garmin exports stay local | met | 3.7 |
| README says which outputs are ODbL, and where credit is shown | met | README; API `/attribution`; the page's panel |

## Known, and left as it is

* **A round scores three ways of up to four** that the router offers (`CANDIDATES_PER_ROUND`), and the fourth is
  not on record anywhere.
* **A place listed twice** by OpenStreetMap and Overture takes two of the five marker slots of its kind, and is
  counted twice in "17 more within 2 km".
* **A closure listed twice**, by Phoenix and by Maricopa County, is two flags.
* **Past forty places on one run**, one that nobody is known to publish for is not looked into further. All but a
  few of those are home owners' associations.
* **Long runs stop on the clock** and not because nothing is left to better, so a busy machine leaves more hard
  flags (ADR 0090). The sheet lists those nobody tried to go round.
* **`edit reroute` draws the line again and tries no detours**: a hard flag the rounds had gone round can come back.
  The change report says so, the sheet says nothing was looked for, and `longrun repair plan.json` looks.
* **A lock holds whole segments.** Where a way round joins the line a few metres inside a segment with a hard
  flag, the lock on that way holds the segment too, and no later round asks about it. `kcmetro-leawood-midtown`
  keeps 50 m of trunk road for 2.5 m of it (ADR 0128). The sheet lists the flag.
* **A safer way may lengthen a run a lot** where it leaves ground that is closed (ADR 0097).
* **At 00:30 on a feed's first day** the night before is answered "not served", and just before that day "not
  known". The region panel, MCP `region_status`, `longrun region-status` and the plan each say when a calendar has
  yet to begin.
* **Oregon Health & Science University's emergency room** is missing: OpenStreetMap has it as `emergency=no`,
  and that is an edit for a person to make there.
* **Phoenix's street closures come with codes for text** ("VAN BUREN ST - SE"), several to a corner. That is all
  the city publishes.

## Decisions taken while building that the scope does not have

* Check 6 is `skipped` while any feed for a place on the line has never answered (ADR 0013).
* What a runner says after a run may settle a close call and never raises a flag; finish times are a measurement
  and may move the pace, and with it the flags that read the clock (ADR 0095).
* `maxspeed > 40` is in km/h (ADR 0002).
* The planner never asks a question (ADR 0067), and Strava is out.

## Found wrong while trying, and fixed

On LIVE and OPS, with a test each:

* A redraw through a new point dropped a lock on the first 1.5 km in Phoenix and in Portland: the router went
  round a block between two pins. The locked stretch is now put back.
* "Find other ways" in Portland compared every way without traffic stress, so none could be marked better. The
  plan's own line had been taken for an edited one, and an edited line matched afresh a mile from the edit.
* Hard flags that nobody tried to go round were not said to be so; speeds were in km/h only; the start's
  reason quoted the finish of an earlier line; a road with no name was called "nan".
* New York's and North Carolina's closure feeds had closed to anyone without a key, and the live test called
  that "unreachable". It now fails for a feed that answers with something else, and a plan says "a web page and
  not a feed" and no longer "JSONDecodeError".
* `edit choose` took an alternative that does not reach the line, without a word, and so did the map and MCP
  after it. All of them have the warning now (ADR 0117).
* `edit via` and `edit avoid` on a repaired plan said to re-route, which such a plan cannot. They say what works, and so does check 11 (ADR 0134). For a point that is `longrun repair` since ADR 0140, and Repair on the page since ADR 0144.
* A line given to `edit choose` by its corners failed check 3 along straight streets.

Before that:

* **A supplied GPX was read on the wrong street for a fifth to a third of its length.** At a junction every
  way that meets there is equally near, and the lowest id won. Of four lines our own routers drew, 67% to 81%
  was read on the way it was drawn on. A clean Boston course was flagged private and rerouted off itself. Five
  goldens moved. What is read now depends on how close the points are and how noisy. Share of the length read on
  the right way, for eight drawn lines in each of five cities (lowest to highest city; made-up noise):

  | Points | no noise | 4 m | 8 m |
  |---|---|---|---|
  | the router's own | 96% to 97% | | |
  | every 5 m | 90% to 96% | 62% to 83% | 34% to 63% |
  | every 10 m | 84% to 93% | 60% to 85% | 43% to 72% |
  | every 25 m | 69% to 86% | 56% to 82% | 42% to 72% |
  | simplified to 2 m | 53% to 67% | | |

  The Ozarks, where the next road is far off, is 97% to 100% throughout, on the one line tried there.
* **A noisy watch was called a trespass.** 62 of 84 legal runs, at 10 m and 4 m of noise in all six regions, had a
  hard legality flag; now 1 does. A real trespass can come back "not verified" instead of hard: a review's own
  tracks kept 120 of 131 runs along private and `access=no` ways hard, 56 of 56 along motorways and 39 of 58 along
  `foot=no`, which mostly has a path right beside it. Noise in a tunnel or on a deck does it too. Every one is
  said, on every surface, and check 5 does not pass (ADR 0096).
* **And was put on the avenue beside its street.** 79 of those 84 had a hard traffic flag where there
  was no such road, and it moves the line. Traffic is now asked the same way: 22 do, false hard length fell from
  17.9 to 4.6 km, and 41 of 46 runs along an LTS 4 street are still flagged, the others not verified. Of 29 legal
  lines repaired whole, 22 were moved for traffic before and 7 are now; what all moves added fell from 12.5 to
  3.9 km.
* `route`, `alternatives`, `map_match` and `cue_sheet` asked the Bay Area's router whatever the city.
* Asking for alternatives to a loop lost the plan.
* The rows marked "new here" above.
