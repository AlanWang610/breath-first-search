# Roadmap: M27–M32

Status: **live**, written 2026-12-18 after M22 and M26 merged (#24, #25). Following
`roadmap-m11-m13.md`'s convention: committed because a plan that lives in a conversation
evaporates with it, and amended in place as milestones correct it.
Amended 2026-12-19 with where each milestone ended (below the order).

## Where the scope stands

The *checklist* of the scope is met. Against §7 the tool surface is complete — 21 of 21
scorers, all 10 `gpx_verify` checks, all 12 of §9's plan-sheet contents — and M14–M26 took
the adapter tiers from one feed to a national catalog.

The *goal* behind the checklist is not met. §1 promises that a natural-language request
anywhere in the US becomes a verified route a runner would run. Three things stand between
the repository and that sentence:

1. **It has never been shown working.** No commit records a sentence becoming a plan with a
   real model in the loop. No ADR records an end-to-end plan timed against §6.4's ~180 s
   budget; the budget is cited per component (ADR 0003, 0005, 0033). Zero of five eval
   verdicts are a person's (ADR 0022).
2. **"Anywhere in the US" is five hand-built regions.** Standing up a region takes a
   hand-written spec, an OSM extract clipped by a separate script, declared HUC4 codes,
   hand-downloaded GTFS zips, a hand-downloaded FCC file and a hand-picked `routers.yaml`
   port. (The GraphHopper config is already generated: `longrun region-config`, ADR 0026.)
3. **Coverage is thin where it matters most.** Tier 4 has one adopted page and fifteen
   refused; discovery has not been run against the regions' jurisdictions; FCC coverage has
   never been downloaded; HPMS has no public endpoint (ADR 0012).

And one fact about the machine, which comes before all three: **the repository was built on
Windows and the development machine is now Ubuntu 24.04.** The router launcher, the LTS
import and the region resolver are PowerShell (`deploy/graphhopper/*.ps1`) with a Windows JDK
path baked in; `data/` is empty; there is no JDK, Maven, Docker or `uv` on the host. Nothing
that needs a live router can run until that changes.

## Order

```
M27 it runs here ──► M28 one real plan ──► M31 depth where routes go
        │                                          ▲
        └────────► M30 a region from one command ──┘
M29 the person's evidence runs alongside, at the person's pace
M32 the deferred surfaces, only if M28 says they are wanted
```

## Where each milestone ended (2026-12-19)

| | State | What is left, and whose |
|---|---|---|
| M27 | Done | - |
| M28 | Done | `needs_input` was never reached by a real plan (ADR 0067). The person decided the planner never asks, and M33 removed the pause |
| M29 | Not started | All of it, and it is the person's |
| M30 | Done | FCC coverage is still an errand, as planned |
| M31 | Done but one item | The FCC download is the person's, and so is adopting the three candidates discovery wrote |
| M32 | Done | Re-route was built. The other three were checked and stay unbuilt, each with its reason |

- **M27.** `longrun router-import`/`router-serve`/`router-jar` replaced the PowerShell launchers
  (ADR 0026, amended). Kansas City was rebuilt from nothing on this host, served, and
  verified. The first live router found that GraphHopper 11 refuses a hyphen in an avoid
  area's id, which had broken every avoid sent to a live router (M27.2). The hermetic suite,
  the golden tier and the PostGIS contract tier pass on Linux.
- **M28.** `longrun plan --say` reads a sentence and resolves its places through Nominatim. It
  was run once with a model and recorded as golden `kc-say`. The run turned up five faults,
  all fixed in M28.2:
  - token counts read as zero;
  - an avoid-by-name closed a neighbourhood 5 km off instead of the street;
  - a detour note contradicted itself;
  - a recorded geocode refused to replay without a contact string;
  - a "no route" answer was never recorded.

  The plan took 23.2 s, or 28.9 s with both model calls live, against §6.4's ~180 s.
  `needs_input` was asked **zero** times in 73 arbitrations over 48 plans. ADR 0067 explains
  why: the margin is absolute against comfort sums in the tens, and every field holds two
  routes. It lays out the options and changes nothing, because when to interrupt a runner is
  the person's decision.
- **M29.** Untouched, as the roadmap says it must be.
- **M30.** `longrun region-init` derives the spec, extract, HUC4, GTFS candidates, port and
  graph config from a polygon. A region across a state line merges the clipped states.
  Portland–Vancouver was stood up from its polygon: 98% of 3,869 arterials matched an HPMS
  volume, and `verify_lts_routing` found that LTS steers every pair. Its `verify_pairs`
  block is hand-written for the verifier; the build does not read it.
- **M31.** HPMS volumes are conflated at build time (ADR 0012, amended with the measured
  rates). A resumed build now re-runs what a late-arriving extract unblocks. `pages
  discover` ran live over the two targets the goldens leave, after a fix to its search
  prompt. It found three Kansas Historical Society pages and a reasoned "none" for the Ozarks
  parcel. They are in `data/pages/candidates.yaml`, unreviewed. One reading was drafted into
  an adapter with `promote-adapter`, and a PAD-US-class draft now has to carry an extent.
- **M32.**
  - The re-route endpoint and its UI button were built, with a contract test against a live
    router (M32.1).
  - ADR 0044's "cheap experiment", the question panel, had existed since M7.2. What it waits
    on is use.
  - The vision spot-check (ADR 0037) and GTFS-RT departures (ADR 0043) were checked against
    their revisit conditions. Neither condition was met, so both stay unbuilt, with dated
    addenda.

Model spend across M28–M31 was at most $3.84 of the $40 the person allowed. That figure
prices every token at the output rate, so the true spend is lower.

**After the roadmap: M33 (2026-12-20).** The one item M28 left was answered: the planner
never stops to ask. A close call is settled by the tier key and recorded on the sheet under
"Close calls the planner settled" with what was kept and what was passed over. The pause is
removed rather than left idle: the `needs_input` status, `longrun resume` and `longrun jobs`,
`POST /api/jobs/{id}/resume`, the Job panel's question, and in-context elicitation. ADR 0067
records the decision; 0015, 0019 and 0044 carry addenda. No model was called for it.

---

## M27 — It runs here

**Thesis.** Every later milestone needs a live router and a live PostGIS. The hermetic suite
passing on Windows says nothing about a Linux host.

- A JDK 21, Maven, `uv` and PostGIS 17 + PostGIS 3.5 (CI's `postgis/postgis:17-3.5`) on the
  host. Docker where it can be installed; anything that serves the same image's versions on
  `127.0.0.1:5432` otherwise.
- `run.ps1`, `import-lts.ps1` and `registry.ps1` get a cross-platform equivalent that reads
  `JAVA_HOME` rather than a hard-coded `C:\Program Files\...` path, and resolves the region
  through `regions/routers.py` rather than a second resolver in another language. *(Done:
  `longrun router-import`/`router-serve`/`router-jar`. The scripts were retired once the
  replacement had tests, rather than kept as a second resolver - ADR 0026, amended.)*
- One region rebuilt from nothing on this host — Kansas City, because it is the state-line
  region (§11's region 4) and both DOTs publish keyless WZDx — through `build-region`,
  `add_lts_tags.py`, the LTS import and `verify_lts_routing.py`.
- The hermetic suite, the golden tier and the PostGIS contract tier green on Linux.

**Done when** `longrun plan` on one of kc-stateline's requests draws a route against a router
this host built, and the suites pass here.

## M28 — One real plan, from a sentence

**Thesis.** §1's first sentence, run once for real. Every golden route runs without a model
(ADR 0015), which is right for a regression suite and means the headline path has never been
exercised.

- A sentence through intent → geocode → route → loop → plan sheet, with a model, in the
  rebuilt region. Recorded with `freeze-cassette` so it replays offline as a golden.
- The `needs_input` path driven once: a same-tier trade-off asked and answered, the answer
  auto-locking (ADR 0019).
- Wall-clock timing per loop step against §6.4's ~180 s, written down whatever it says.
- Whatever breaks is fixed in M28, before anything new is built.

**Needs from the person:** an `ANTHROPIC_API_KEY` and a spend allowance, stated before any
billed call — the same rule M22's readings ran under.

## M29 — The person's evidence

**Thesis.** The one input this project cannot generate (CLAUDE.md, ADR 0022, ADR 0048). An
agent builds and fixes the doors; it does not walk through them.

- Verdicts on the five eval cases — `by: human`, through `longrun label` or the Review tab.
- One planned route run for real, and judged.
- Pairs weighted toward thin-network regions, where `docs/tuning.md` shows one pair carries
  the most signal; the Ozarks is the first.
- The `longrun tune --save` decision. `~/.longrun/` does not exist on this host, so any
  labels or saved vector from the Windows machine have to be carried over by the person.

**An agent's part** is limited to tooling the person asks for and bugs they report.

## M30 — A region from one command

**Thesis.** §13 says `build_region(polygon)`. Today the polygon is the smallest of seven
inputs a person prepares by hand.

- Derive what is derivable: the OSM extract (Geofabrik's index → download → clip), HUC4 from
  the Watershed Boundary Dataset, GTFS candidates from the Mobility Database (adopted per
  feed under ADR 0066's grant rule, not loaded blindly), and the `routers.yaml` port — then
  hand off to the `region-config` that already exists.
- Report what is not: FCC coverage stays a manual errand, and the build says so in one line.
- Proved on a region the project has never built. §11 names Portland–Vancouver as the other
  state-line candidate.

**Done when** `longrun build-region <polygon>` plus the LTS import and serve stands up an
unseen region with no hand-written file but the polygon.

## M31 — Depth where routes go

**Thesis.** Tier 4 is wired end to end and has read one page. The gap is breadth, and
breadth is a person's decisions fed by searches a model makes.

- `longrun pages discover` run live over the built regions' jurisdictions, under a stated
  spend allowance (ADR 0064's per-target cap). Candidates are written; **adoption is the
  person's** (`pages adopt`/`refuse`).
- §7.10's promotion path exercised once: a successful reading drafted into an adapter for
  review (`promote.draft_adapter`).
- FCC mobile coverage downloaded by the person for the states the built regions touch
  (`deploy/README.md`).
- HPMS's endpoints re-checked and ADR 0012 amended with the date, whatever they say.

## M32 — The deferred surfaces

**Thesis.** Four things were declined, each with a written reason. M28 is the first evidence
of whether a runner misses them; build only what it shows is wanted.

- **Chat pane** (ADR 0044): first the cheap experiment it names — a question panel over the
  existing `needs_input` state, no new integration and no model call.
- **Re-route endpoint** (`ui/README.md`): needs a router in the test tier, which M27 makes
  possible on Linux CI.
- **Vision spot-check** (ADR 0037).
- **GTFS-RT departures** (ADR 0043, amended by ADR 0065).

## What no milestone here does

- Record an eval verdict, a preference pair or a label of any kind, run `label publish`, or
  run `tune --save` (CLAUDE.md).
- Adopt or refuse a tier-4 page on a person's behalf.
- Make a billed model call outside an allowance the person stated first.
