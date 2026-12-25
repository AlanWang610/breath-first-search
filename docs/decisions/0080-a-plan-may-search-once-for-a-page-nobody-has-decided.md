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

## Corrected after review (2026-12-24)

- **The mark is on the sheet.** It was only in the vintage, which no sheet prints, so the line
  read "checked (tier 4)". It is now the coverage line's own reason, and each record's name and
  detail begin "Unverified web page".
- **Silence is not checked.** A page a person adopted that states no closure is an answer. The
  same silence from a page nobody has looked at may only mean it was the wrong page, so the
  kind stays "not checked" and says why.
- **Readings have a pool of their own**, three a plan, and a search takes no fetch slot. Read
  first in route order, searched pages had left none for a page a person adopted.
- **Only our words stand outside the data markers.** The publisher's name comes from a model
  that has just read web results, so it goes inside with the page. Bracket runs that could
  close the markers are thinned, and names, details and reasons are cut to one line, so none
  can start a heading on the sheet.
- **Every redirect is checked**, not only the first address: https, no credentials, and a host
  whose every address is public. The connection goes to the address that was checked, under the
  host's own certificate name. A proxy set in the environment is given that address and never
  the name, and `SSL_CERT_FILE` and `SSL_CERT_DIR` say whose certificates are trusted. A proxy
  that allows connections by name only will refuse these pages, and the sheet says why.
- **Every checked address is tried**, sharing one connection timeout, so a host whose first
  address cannot be reached from here is still read at its second.

## Not verified

No live search has been made from a plan: this machine has no key. The tests use pydantic-ai's
own message parts and a scripted reader. The first live run should check the wall-clock figures.

## What would make us revisit

Live runs that find the 100 s reserve wrong, or a page misread often enough that a plan is
better with silence.
