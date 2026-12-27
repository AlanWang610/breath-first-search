# 0135 — A feed says its terms or that it publishes none, and a plan says what it looked up

Status: **accepted**, 2026-12-26. Follows
[ADR 0066](0066-gtfs-is-recorded-per-feed-and-committed-only-on-a-grant.md) and
[ADR 0018](0018-nominatim-for-geocoding.md). Scope 3.6 and 14.

## Context

Scope 14 asks for a record per GTFS feed, and for a credit to every source a plan used. Two of those were
missing.

* 43 of the 48 feeds had no licence in their region file. The sheet said "terms not recorded", for nine of
  them beside a link in the file that nobody printed. It read as if the agency had said nothing, when
  nobody had looked.
* A plan whose start, end or via was given as a name never said it had asked Nominatim. The lookup
  happens before there is a line, and a plan's coverage is written while a line is scored.

## Decision: the terms

**A region file records what the agency's own page says, or that it publishes no terms, with the day and
the places they were looked for.** Both go in `licence`, which a sheet prints as it is. "The agency
publishes no terms; looked for on 2026-12-26 at ..." is something a person found out. "Terms not recorded"
is now only for a feed nobody has looked up. A feed with a link and no name prints the link, which is what
`region-init` writes from the Mobility Database.

All 43 were read on 2026-12-26. Where an agency's page refuses a program, the Internet Archive's copy was
read and the file gives its date. No terms were accepted, and nothing was signed up for.

| what was found | feeds |
|---|---|
| terms that ask for a credit | 12: ODC-BY for four, CC BY for one, SFMTA's and C-TRAN's notices, Massport's, MassDOT's for four regional authorities |
| terms that ask for none | 18: thirteen under Oregon GTFS's guidelines, VTA, SolTrans, Capitol Corridor, TriMet, and Stanford's for its websites |
| none published | 13, one of them (Mission Bay) with a page that could not be read |

* **`redistribution` was added to none of them.** Eleven have terms that would support it. It is still a
  grant the repository's owner makes by name (ADR 0066), and that line is what lets a slice be committed.
* **Three have terms that may not allow this use, and a person should read them**: Stanford's website terms
  (personal, non-commercial), VTA's (no changes, nothing passed to a third party) and TriMet's, whose leave
  to redistribute names its web services and not the timetable file.
* A notice the terms give word for word is printed word for word, long as it is.
* **A credit goes where the times go.** A GPX and a TCX carry an agency's departures, so they carry its
  credit: in the GPX's description and not in `<copyright>`, which names one licence, the map's. A FIT
  carries no departures and no credit.
* `longrun region-terms` writes a region file's terms over the loaded ones. A build does too, but it loads
  every timetable again to do it. Since 2026-12-27 it writes where each feed publishes GTFS-realtime as
  well (ADR 0079).

ADR 0066 says GTFS has nowhere to carry a licence. The standard still has not, and two of these files try:
San Francisco Bay Ferry's has a `licenses.txt`, and Trillium's have an empty `feed_license` column. The
region file stays the record. Read a feed's own statement when more than one makes it.

## Decision: the places

**The budget keeps what was looked up, and the plan says it once.** Every lookup is made with a plan's
budget, from the sentence before there is a request to the street a redraw is to avoid, and `geocode`
itself writes there. A new way to ask for a place cannot forget to.

* One coverage entry holds all the names that were found and one all those that were not. An entry a
  name would have made the geocoder look like several sources.
* Each name says what it was taken for: "'Union Square' is Union Square, San Francisco, chosen from 5
  matches". A name that failed says why.
* **An edit, a refresh and a repair of a stored plan carry it on.** The line still runs between those
  places. What is stored is what was asked, so a via that is later taken out is still named.
* The name is as the runner typed it. It is on the sheet they may hand to somebody, beside a line that
  starts there.
* A plan made from coordinates says nothing, though a chat may have had them from the `geocode` tool. That
  tool's answer carries the credit itself.

The golden that starts from a sentence, kc-say, gains the entry. No other plan recorded here looks up a
name.

## What would change this

* Terms change and some are revocable. The day each was read is in the file; read them again when a feed
  is replaced or an agency writes.
* An agency that publishes none may answer if asked. That is a letter for a person to send.
