# 0080 — A plan may search once per kind for a page nobody has decided, and reads it as unverified

Status: **accepted**, 2026-12-24. Amends ADR 0035, ADR 0062 and ADR 0064.

## Context

Scope §7.10: "Missing adapter → generic tier-4 search-and-extract with confidence ≤0.5 and a
manifest entry marked unverified." The extract half was built (ADR 0062) over a list of pages a
person adopts, and searching was a command (`pages discover`, ADR 0064) because a plan has three
minutes and a found page needs a person. So a plan through a place nobody had looked at said
only that no page covered it, which is not what the scope asks for.

The two reasons still hold, and they bound the answer rather than forbid it.

## Decision

**Where no adapter answers and `pages.yaml` decides nothing, a plan searches for the
jurisdiction's own page and reads one.**

- **Unverified, and says so.** Every answer's vintage begins "UNVERIFIED page found by a web
  search and reviewed by nobody". Records stay at tier 4 and at most 0.5, so none can be a hard
  flag or clear a route (ADR 0035).
- **It adopts nothing.** The page is used for this plan and its reading sits in the user's
  cache. `pages.yaml` is still written only by a person.
- **A person's refusal stands.** A place decided in `pages.yaml`, either way, is not searched.
- **An allowance of its own**: three searches a plan, one started per kind, so closures cannot
  spend the trail search. One search covers all three kinds for its jurisdiction. Each request
  gives up after 35 s, and none starts with under 100 s of the plan left.
- **A URL must have been in the search's results** (ADR 0064's rule, the same code).
- **Off without a key, off offline, and off in a cassette recording.** What the plan says then
  is word for word what it said before, so no golden moves.

## Not verified

No live search has been made from a plan: this machine has no key. The tests use pydantic-ai's
own message parts and a scripted reader. The first live run should check the wall-clock figures.

## What would make us revisit

Live runs that find the 100 s reserve wrong, or a page misread often enough that a plan is
better with silence.
