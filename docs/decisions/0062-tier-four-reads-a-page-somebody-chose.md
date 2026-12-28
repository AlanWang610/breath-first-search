# 0062 — Tier four reads a page somebody chose, and says only that the jurisdiction said it

Status: **accepted**, M22, 2026-12-02. Supersedes ADR 0035 in part.

## Context

ADR 0035 declined tier-4 search because the path it would feed discarded what it found,
and named the cheaper shape to try first: "a link a region author already knows". M22
built that path, and exploring it changed three assumptions.

- **The jurisdictions tier 4 is asked about are not cities.** All forty golden lines were
  PAD-US manager classes: `padus:CITY:29` is every city park in Missouri, and `padus:CITY`
  with no state is every one in the country.
- **Nine latent defects sat on the path**, among them: a page that said nothing reported
  unread; one bad record lost the page; `access_hours` and `speed_survey` always failed;
  the corridor polygon made `closures` drop every record while counting it; dates were
  read as UTC midnight at the start of the day; check 6 could have been *cleared* by a
  model's reading.
- **The first real pages were shells.** Every National Park Service conditions and hours
  page read by hand draws its alerts and hours by script from the NPS data API, and its
  navigation alone clears a length test.

## Decision

1. **A page comes only from `adapters/extraction/pages.yaml`**, adopted or refused per
   jurisdiction **and extent** (a box, or an NPS unit's boxes). A non-federal PAD-US code
   without a state can have no page. Nothing searches at plan time.
2. **A record is about its jurisdiction.** Geometry `{}`: a soft route-level note in
   `closures`, a park-wide alert at the park entry in `trail_status`, a rule at each entry
   in `access_hours`. A record names its publisher, and its URL is one the page states or
   the page itself.
3. **HTML only, refused rather than cut.** No PDFs; past 60,000 characters or under 200, a
   reason. A section the model finds empty or "loading" is a reason
   (`content_missing`), never "nothing closed".
4. **Dates are the page's local days** in the row's zone, converted per ADR 0046.
5. **Its own budget**: six readings a plan, separate from the plan's twelve model calls,
   and a fetch slot only for a request with a page.
6. **Check 6 is neither failed nor cleared by tier 4.** "Read only at tier 4" skips it.
7. **A county's page does not answer for the places inside it**; matching is the exact id.

## Consequences

- Seeding by hand refused every NPS page as `script_rendered` - the NPS data API they draw
  from is already tiers 1 and 3 with a key - and found one readable page on a golden
  route: the Nelson-Atkins' grounds hours.
- `promote-adapter` still takes its URL by hand; drafting from a row is a follow-up.

## What would make us revisit

A county that publishes closures as a page and in no feed, on a route somebody runs - the
case tier 4 exists for, which the goldens do not yet contain. Or a page format worth a
parser (PDF), measured against the refusals it would turn into readings.

## Addendum, 2026-12-24

Where nobody has decided a page, a plan with a key may search for one and read it, marked
unverified (ADR 0080). A page a person adopted or refused is handled as before.

**A PDF's text layer is read** (scope 7.6: "agency pages and PDFs"), in place of rule 3's
"No PDFs". The rest of rule 3 holds: past 60,000 characters or 60 pages, under 200 characters
(a scan), locked, or damaged, it is refused with a reason and never cut. `pypdf` is in the
`agent` extra: BSD-3, no dependencies, and useful only beside a model. No refused row in
`pages.yaml` was refused as `pdf_only`, so no decision there is reopened.

## Addendum, 2026-12-25: the id names the manager

Rule 1's id was a class of managers and the box was all that told one from another. A box round
Kansas City holds a dozen cities' parks, and Roeland Park's refusal was read out over Shawnee's. The id
has the manager's own name now, a class has no page, and the rows here were filed again under the
manager each was decided about, with no verdict changed
([ADR 0121](0121-a-park-is-its-own-managers.md)).
