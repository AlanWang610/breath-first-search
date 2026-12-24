# 0064 — Discovery searches from a CLI, and what it finds is a candidate a person adopts

Status: **accepted**, M22, 2026-12-02.

## Context

`pages.yaml` grows one row at a time, and somebody has to find each page. ADR 0035
declined a crawler; a model with web search can find a manager's own page quickly, and can
also compose a plausible URL that was never in its results.

## Decision

- **`longrun pages discover` is a command, never a plan step.** It finds the route's tier-4
  jurisdictions with no decided page - no stateless code, nothing a keyless tier 1-3
  adapter covers - and searches for each, on its own budget: one model call per target,
  ten targets by default, five web searches per call.
- **A candidate URL must appear in the search results the run returned.** Read from the
  native tool returns, never the model's text; a composed URL is dropped and reported.
- **A candidate is never a row.** It goes to gitignored `data/pages/candidates.yaml`;
  `pages show` reads it with a plan's reader, and `pages adopt` / `refuse` write the row,
  validated and appended as text. A hand mode adopts or refuses without a search.
- **Billed, so refused offline or without a key**, with `--dry-run` to list targets free.
  Results stay in the user's cache (`discovery.search`), never a golden.
- Search uses pydantic-ai's `WebSearch` capability with a `PromptedOutput`, because a forced
  tool output is what the newer models refuse.

## Consequences

The first seeding was done entirely by hand (GETs only). Three qualified jurisdictions on
the goldens - kc-stateline's `padus:CITY:20` and `padus:OTHS:20`, ozarks-thin's
`padus:NGO:29` - wait on a discovery run.

## What would make us revisit

Discovery proposing official pages a GET then shows are script-drawn, often enough that a
search is mostly wasted - at which point the prompt should ask for the page's content, not
its existence.

## Addendum, 2026-12-24

"Never a plan step" is amended by ADR 0080: a plan may make one search per kind and use what
it finds for that plan only. This command is still the only way a page becomes a row.
