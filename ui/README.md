# Web UI

Scope 10.3, built in M7. React 19 + MapLibre GL over `src/longrun/api/` (FastAPI on the
same job runner the CLI and MCP server use). The plan schema in `core/models` is the API
contract.

```bash
uv sync --extra api
uv run longrun api                  # http://127.0.0.1:8000

cd ui && npm install
npm run dev                         # http://localhost:5173, proxying /api
npm run typecheck                   # tsc --noEmit, over src/ and gestures/
npm test                            # vitest run — the pure functions in src/lib
npm run test:gestures               # playwright — the gestures, in a real browser (M15)
npm run build                       # -> ui/dist
uv run longrun api --ui ui/dist     # one server, API and pages
```

`npm run test:gestures` needs a browser once: `npx playwright install chromium`. It builds
`ui/dist`, starts its own `longrun api` on port 8123 and scores its own plan from a golden,
so it needs no server running and leaves nothing behind in the tree. To run it in shards, or
beside another checkout's, give each run a port and a temporary directory of its own:
`TMPDIR=/tmp/g1 LONGRUN_GESTURES_PORT=8131 npx playwright test -c gestures/playwright.config.ts --shard=1/3 --output=/tmp/g1/out`.

## What it is for

Chat is poor at spatial review and the HTML plan sheet is read-only. This is the editable
version, and it stays small: **every control calls a tool that already works from the CLI**
(scope 3.9), which is why this milestone was last and why it adds no capability.

## What it draws

- **Map**: the route, each segment coloured by its worst flag's **tier**, hover for the
  reasons in prose, each beside its own tier's colour. Tier and not severity — scope 8.4 makes the tiers lexicographic, so a
  gradient over severity would paint a 0.9 comfort flag and a 0.9 safety flag the same
  colour, which is the comparison arbitration exists to refuse.
- **On the map besides** (ADR 0085): water, toilet, food, bailout, crew, hazard and gate
  markers, each kind with a switch; sun exposure and traffic hostility as switchable bands
  *beside* the line, because the line's own colour is a safety reading; other ways past a
  stretch as dashed lines labelled with their length and score deltas; the vias and avoid
  areas the request holds. Zoomed out, the markers are dots under the line, the worst flags are
  drawn last, and a hard flag too short to see has a dot of its own.
- **Timeline**: elevation and flags, air temperature and WBGT, shade, minutes to the next
  open water and toilet, daylight, and distance and clock along the bottom — one lane each,
  because metres and degrees share no axis. The cursor reads all of them out, a drag selects
  a stretch, the arrow keys do both, and there is a table. A series the plan does not carry
  is named as not drawn.
- **When to start**: the hours `start_time_optimizer` swept, on a slider, with what each
  would mean against the hour planned, and any time limit it would break. It ranks nothing;
  **Start at** is the write.
- **Panels**: acceptance metrics, the close calls the planner settled (which route it kept,
  which it passed over, and how they differ), warnings, coverage, and the data the plan was
  made from with its credits (scope 14).
- **Regions**: each region's layers with rows, vintage and resolution, how many of its
  jurisdictions have an adapter, whether its router answers, and how old each source and the
  routing graph are today. One nobody built on this machine is listed as that. `longrun region-status` prints the same.
- **Jobs**: submit a plan and watch its events until it is complete or failed. A job never
  waits on you (ADR 0067): a close call is settled by the tier order and shown in the panel
  above, and disagreeing with one is an edit - **Replace this stretch** on that segment.

## What it edits (M12)

Click a segment to select a stretch, Shift-click to extend it, drag along the timeline, type
two distances or pick a flagged one from the list — the selection is a pair of **distances**, never a
segment id, because `segment_id` is positional and an id read before an edit names
different ground after one (ADR 0032). Then:

- **Lock** / **Unlock mine** the selected stretch. "Mine" leaves the loop's own reroute
  locks standing, which is what `LockedRange.source` was added for.
- **Find other ways**: asks the router for other lines past the stretch and scores each
  inside the whole route (ADR 0084, `longrun edit alternatives`). They appear dashed; **Use B
  and lock it** takes one. Lines the planner itself passed over are drawn the same way, from
  where each leaves the route to where it comes back.
- **Replace this stretch**: click along the line you want instead, and the server splices
  it in, auto-locks it as your choice (ADR 0019), and re-scores in one job.
- **Add a via**: drag the line to where it should pass — on a touch screen hold it first,
  since the same finger pans — or press the button and click, or type a coordinate.
- **Draw an avoid area**: click the corners. The polygon goes up **unrounded** — rounding
  at `AREA_PRECISION` and the 4 km² cap are the server's, in `core.routing.avoid`, because
  an avoid area travels inside `custom_model` and the router's cache key is hashed from it.
  An area over the cap comes back refused with its size, which is something you can act on
  by drawing a smaller one.
- **Re-route**: draw the whole line again through the request as it now stands — the
  gesture that makes a via and an avoid area count (M32, below). It follows either one by
  itself, unless the box beside it is cleared.
- **Repair**: the same button on a line you brought (ADR 0144). The line is taken by the
  points and off the areas where there is a way, improved where it is flagged, and kept
  everywhere else. "Minutes for the repair" gives a long run more than the usual three.
- **Start at HH:MM**: move the plan's start to the slider's hour. Only what reads the clock is
  scored again; a lock, a via or an area re-scores nothing, and a moved line re-scores
  everything (ADR 0084).

Every one of those is a `POST /api/plans/{id}/...` that wraps the same `core.plan.edits`
function `longrun edit` calls, and every one takes an **id and never a path** (ADR 0036).
Each returns a job, so an edit polls exactly the way a plan does.

**A via and an avoid area do not move the line, and the panel says so.** `RoutingPolicy` is
frozen and resolved once, persisted so an edit in another process cannot compute a
different one; patching an area into the policy the first half of a line was drawn under
would buy a line that is half one thing and half another. The honest option is a whole
re-route, which is a routing call: **Re-route** (M32), which draws the whole line again
through the request as it now stands — with the vector the plan was drawn with, not
whatever fit has been saved since (ADR 0051) — and re-scores it in the same job, as
`longrun edit reroute` does from a shell. It routes on the API's own router
(`LONGRUN_GRAPHHOPPER_URL`, else the region the points fall in); the body names no URL,
because a browser that could point the server at one would not be making a gesture. A
repaired plan has no start and end to draw between, and drawing it again would replace your
own line, so there the button is **Repair**: `longrun repair plan.json`, on the stored plan.

## Ask or change: the chat pane (ADR 0086)

Type a question or an instruction beside the map. `why is this flagged` answers from what the
plan recorded, and the segment ids in an answer select themselves on the map. `use B for segment
14`, `avoid Main Street` and `I don't mind sun when it's cool` come back as
**proposals**, each saying what it would do, and nothing happens until its button is pressed.

- **"This" is the selected stretch**, and "B" is the B on the map, else the B on the sheet.
  "2B" is a line the planner passed over, as the map and the sheet both letter it.
- **A preference has its own Save.** It is written to your profile as `stated`, never as a side
  effect of changing the plan.
- **With no `ANTHROPIC_API_KEY` the pane says so** and reads the exact forms it lists. With one,
  a message costs at most two calls.

`longrun chat plan.json "lock segment 14"` is the same thing at a shell, with `--yes` for the
plan and `--save` for the profile.

## Stored plans

The open plan has three things under it in the list. **Refresh** scores the same line for
another day (`longrun refresh`). **Compare** diffs it against a version an edit replaced, or
against another plan, place by place (`longrun versions`, `longrun diff`; ADR 0087). **Export**
saves the sheet or a course; what a format could not hold is printed under the buttons.

## Preferences

Every axis of scope 6.3 with who said it, editable in place: a save is `stated`. The panel shows
your **saved** profile. A plan keeps the one it was scored with, so when they differ the panel
names the axes and offers to score the plan again. The safety floors are listed below as text.
They are not in the profile, so there is nothing to edit, and a value that would reach past one
is refused with the reason.

What you said after your runs is shown under the entry it is about, with the runs, and **Undo what
was inferred** sets it aside. Stating that part of the entry does too. The entry's own value does not
change.

## After a run (ADR 0095)

"Say how it went" under a stored plan is closed until you open it, and nothing asks. Each line is a
direction, and pressing it again takes it off. It can be about the selected stretch only. A finish time
or a GPX or FIT is about your pace, a note goes to your place notes, and words are read by a model if
there is one, into a proposal with its own Save. One run is noted. Once a second run agrees it settles
close calls between lines and start hours, and flags nothing. Finish times are the exception: two that
agree move your pace, and flags that read the clock can follow. "Delete what I said" takes the place
note with it. None of it is a verdict, and none of it goes to the ledger below.

## What it records about you (M23)

The **Judge** panel records whether you would run the plan on screen — a verdict, into your
own ledger at `~/.longrun/labels/` (ADR 0048). It is the one panel that records something
about a *person* rather than a route, and three rules follow:

- **The server decides whether a verdict stands.** `POST /api/plans/{id}/verdict` answers
  with `check_verdict`'s own sentences, one per line — "a 'no' has to breach one of its own
  bounds" arrives while the route is still on the screen. `lib/verdict.ts` checks only what
  was typed.
- **A limit starts empty.** Each metric's value for this plan is shown beside the box and
  never copied into it: a limit pre-filled from the plan makes a `no` breach itself.
- **It is not a job.** A verdict changes no plan and has no scratchpad to return, so it is a
  synchronous `201` — an addendum to ADR 0036, which is otherwise unchanged.

"Read the plan sheet" opens `GET /api/plans/{id}/sheet`, rendered from the plan as it stands.
The server records under `LONGRUN_LABELER`, and without it the panel says so and does not
submit. A verdict with no golden stays in the ledger; `longrun label publish` is the only way
anything reaches `tests/eval`, and you run it.

## Review: which of two lines would you rather run? (M23)

The **Review** tab answers preference pairs (ADR 0049) - two lines the router drew between
the same ends, queued by `longrun label seed` while the region's router runs. It has its own
map (`PairMap`), because nothing about planning belongs on the page a person chooses on, and
`MapView`'s camera rules and gesture handlers are a risk to share.

- **Blind, and numbers after.** `GET /api/labels/tasks/{id}` sends two lines, their lengths
  and where they part - never which vector drew them, and no shares of LTS 3+, unpaved or
  path until the task has an answer. The server enforces both; the page cannot show what it
  was not sent.
- **Four answers.** A or B with a strength (slightly = weight 0.5, clearly = 1.0), no
  preference, or can't judge. The last two are kept and counted, and are never a pair.
- **A first answer stands.** A second look is a probe the queue asks later, A and B swapped.
- The lines are offset a few pixels each way, so a shared stretch reads as two lines side by
  side, and the stretches where they part are drawn heavier.

Answers go to `~/.longrun/labels/`; a choice is a tune-format pair there at once
(`longrun tune --pairs ~/.longrun/labels/pairs`).

## Two decisions worth knowing

**The basemap is USGS The National Map, drawn as a layer under the route** (ADR 0023).
Public domain and keyless, so there is no scope 14 obligation to manage and no key to leak
into the bundle. The provider comes from the API (`GET /api/basemap`), so there is one
setting for the map and for `imagery_tile`:

```bash
LONGRUN_TILE_PROVIDER=usgs-topo uv run longrun api --ui ui/dist   # or usgs-imagery (default), none
```

It is added as a raster *layer* on top of an inline blank style, never loaded as the style
itself. A style that cannot be fetched leaves MapLibre with nothing, route included; a layer
that cannot be fetched leaves the dark ground with the route still drawn on it. Coverage is
the US, and tiles stop at zoom 16 — past that MapLibre scales the last real tile up.

A keyed street-map provider works through `LONGRUN_TILE_PROVIDER=custom` with
`LONGRUN_TILE_URL` and `LONGRUN_TILE_ATTRIBUTION`. Its key reaches the browser, so restrict
it to your own domain.

**Absence is rendered as absence.** `detour_ratio: null` reads "not measured", never `0`
and never `1.0`. A coverage entry that was not checked is listed with its reason. The
preference table shows which axes a runner stated, which history inferred, and which are
still defaults — `stated` outranks the other two, and no write may lower it. The
backend spends real effort keeping unknown and absent apart, and a UI is the last place
that work can be quietly thrown away.

## What is verified, and what is not

Two suites, and they are deliberately separate (ADR 0040).

**`npm test` — the node tier (M12.8).** The functions in `src/lib/plan.ts`: everything that
is a function of a plan and returns a value, with the series, overlays, slider rows,
alternatives and request body beside it in `strip.test.ts`. Flag ordering, tier colour, segment→`(start_m,
end_m)`, the elevation runs that keep an unmeasured stretch from being drawn as flat ground,
and the shape of a drawn polygon. `environment: "node"` and `include: ["src/**/*.test.ts"]`
are unchanged from M12, so a component still cannot reach this tier and masquerade as
gesture coverage.

**`npm run test:gestures` — the browser tier (M15).** Playwright and headless Chromium
against a real page, a real `longrun api` and a real MapLibre canvas, driving the plan it
scores for itself from `tests/golden/routes/` (ADR 0041 — nothing is committed under
`plans/` or here). It covers:

| gesture | what is checked |
|---|---|
| **click to select** | `queryRenderedFeatures` resolves the click, and the panel shows the stretch **in metres** — the range a write will carry, not just the id |
| **hover** | the popup names the scorer, kind and tier in words with a detail after them; bare ground shows nothing |
| **lock** | the clicked segment's own start and end reach `request.locked`, with `source: "user"` |
| **unlock mine** | the lock the map set is released, and the server's sentence about which one appears |
| **via** | one click, one via, inserted in route order, with the frozen-policy note |
| **avoid** | corners counted as they are placed; the polygon stored and numbered by the server; an over-cap area refused **in the server's own words with its size** |
| **choose** | a drawn line spliced in, auto-locked as the runner's, re-scored offline against the golden's fixtures, its heights read from the golden's terrain model |
| **timeline scrub** | the distance named, the cursor drawn, the map marker walking the route, and all of it cleared on leaving the strip |
| **draw with** | the vector choice the form offers with and without a saved fit (written to the suite's own profile), and the two flags each choice sends — read off an intercepted `POST /api/plans`; a plan with no recorded vector says so |
| **drag for a via** | a press on the line and a drop off it store one via there, the map does not pan, Escape undoes it; a finger has to hold first, and moving at once pans; the re-route after it is sent on a routable plan, and the repair on a repaired one, and neither when switched off |
| **overlays, places, alternatives** | each is off or on as its switch says, read back through the hover off the rendered frame; an option seeded beside the plan is labelled, used, locked, and gone once the line has moved; a line passed over comes out as long as its card says |
| **a slow basemap, small screens** | the plan is drawn while tiles are still coming, and every key and tick beside the strip can be read at 1280 and 390 px |
| **the strip** | every series read out at the cursor against the plan's own measurements; a drag selects; the same with the keyboard alone, through to a lock |
| **after a run** | "fewer hills" is noted from one run and inferred from two, the entry keeps its value, no label is written, and one press on the profile undoes it |
| **the start slider** | an hour's outcomes against the sweep's row, and using it moves the plan's start, carrying what does not read the clock |
| **the form** | a loop, a window, a range of distances, vias, streets and limits in the body as the server spells them; a validation refusal shown as its sentence |
| **preferences for one run** | a change on the form goes out as an override and the saved profile is untouched; a surface goes with how strongly |
| **a long run** | a 55 km line at 1280 and 390 px: unbroken, red above the rest, a 48 m hard crossing visible, places as dots; the frame follows the map's size until the map is moved |
| **a phone** | 390 px wide: map first, nothing off the side, a tap selects |
| **re-route, repair** | a repaired plan has Repair and no Re-route; a point is dragged, Repair is pressed and the line on the map runs by it, with a job of the server's standing in for the router; the redraw and the repair themselves are the API tests' (stubbed router), and the contract tier has the redraw on a live one |
| **chat** | a message changes nothing until its button is pressed; a preference is saved only by its own button; "this" is the selection; the no-key notice |
| **preferences** | an edit saved as `stated`; how strongly a surface is wanted, and how much another entry counts, with none offered where it takes none; a floor refused in the server's words; the plan re-scored against the saved profile |
| **plan list** | an edit leaves a version and the two compare; each export button downloads its file |
| **the camera across a write** | a pan survives a lock, its poll and its re-render; `Fit to route` brings it back; a different plan still refits |

The last row is the one M12 flagged as the reason M12.4 exists and nothing checked.

**What is still hand-driven only.** `POST /api/plans` reaching the server — the submit
form's *body* is checked (above), its plan is not. It needs a GraphHopper server, which the hermetic suite does not have and must not reach, and driving
it against whatever a developer happens to have running is the difference between a test and
a coincidence. **Find other ways** needs the same server: the suite seeds what it would have
stored, `test_alternatives.py` scores against a stub router and
`tests/contract/test_reroute_live.py` asks a real one. The map's own MapLibre controls (zoom buttons, scroll zoom, double-click
zoom) are also uncovered: they are the library's behaviour rather than this project's, and
the one thing that depends on them — that a camera the user moved stays moved — is covered
above by dragging the canvas.

**A finding worth keeping.** The first browser test that opened a real plan found that the
map drew nothing at all: `BLANK_STYLE` carried `glyphs: undefined`, MapLibre's style
validator rejected the key, `Style._load` returned early, and `load` never fired — so no
route, no basemap note, and every click and hover a silent no-op. `tsc` could not see it
(the property is optional) and the node tier could not either (nothing there constructs a
map). The second found that `Flag.tier` and `Flag.kind` are `IntEnum`s on the wire while
this client compared them to strings, so every segment on every map was painted comfort
blue. Both are fixed; neither was reachable without a browser.

## Not built

Nothing on scope 10.3's list. **The chat pane** was the last of it, declined four times and
built as ADR 0086, which says what changed.

**A re-route endpoint** was listed here until M32, as a write path the hermetic suite could
not reach. It reaches it the way `_run_plan` is reached — `GraphHopperRouter` stubbed where
it is imported from, in `tests/unit/test_api.py` — and `tests/contract/test_reroute_live.py`
draws through a real router once one is served (M27 made that possible on this host).

The earlier version of this section said `api/` exposed no write path and that "what is
missing is the endpoints and the map interactions, not the capability". **That sentence
was optimistic when it was written.** It held for lock and mostly for avoid polygons; the
rest had no capability behind them — unlocking a range did not exist, a via point had no
owner that could edit a stored request, and *"each action re-runs only the affected
scorers"* could not be done honestly at all, because `segment_id` is positional and every
carried measurement downstream of an edit silently re-pointed at different ground (ADR
0032). M11 made it true from a command and M12 is the endpoints and the interactions it
promised.
