# 0063 — A tier-four cassette holds the facts read, never the page

Status: **accepted**, M22, 2026-12-02. **The user's call**, recorded as such, in the line of
ADR 0059's Caltrans exception.

## Context

A golden replays offline and without a key, so a tier-4 answer in a golden has to come
from its cassette. ADR 0038 commits a payload only when it declares its own licence, and a
county's web page declares none. Two things could be recorded: the page's text, or what a
model read off it.

## Decision

- **The page's text is never committed.** It lives under `extraction.page` in the user's
  own cache, and `test_golden_cassette_families` forbids that tool in any golden.
- **A reading of any adopted page may be committed**, under `extraction.read`: the page's
  URL, kind and publisher, when it was read, the model and prompt version that read it, a
  hash and length of the text, and the records. Nothing else (`READING_FIELDS`), and no
  string past 400 characters. The user decided this on the view that the facts are not the
  page; the planner offered "public-domain pages only" as the narrower alternative.
- **A row still records its licence basis** (`public_domain` or `none`), so the decision
  can be narrowed later without re-reading every page.
- Readings are keyed by page, kind, publisher and day - not model or prompt version, which
  go in the value - so a golden recorded on a past date stays replayable.

## Applied

The first reading committed under this decision is `kc-reading`'s (M22): the Nelson-Atkins'
visit page, a private site whose row records licence basis `none` - committable only
because of this decision, and recorded as such. The reading holds one rule and one quoted
sentence of the page ("free to visit and open from sunrise to sundown"); the page's 6,584
characters are represented only by their hash and length.

## Consequences

`freeze-cassette --with-extraction` records readings and routes page text to a scratch
cache. A golden's tier-4 lines can show a real reading, which is what tier 4 needed to be
testable at all.

## What would make us revisit

A publisher asking for its readings to be removed, or a reading recorded that copies prose
rather than stating facts - the 400-character ceiling is the guard against the second.
