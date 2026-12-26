# 0120 — A closure source says whose roads it covers

Status: **accepted**, 2026-12-25. Follows
[ADR 0013](0013-closures-may-hard-fail.md) and its addendum,
[ADR 0047](0047-the-ladder-is-per-claimant-and-falls-through-on-failure.md) and
[ADR 0060](0060-tier-three-is-a-catalog-of-portal-datasets.md).

## Context

A run from Union Station in Kansas City to Shawnee Mission Park crosses six cities in two states
(results/21, finding 5). The sheet said `checked (tier 1)` of each of them, and check 6 passed. Two
feeds had been read, Missouri's and Kansas's. Both are of state highways, and 28 km of city streets
had been looked up by nobody.

A state's feed is asked for every county and town inside the state, which is what makes a plan two
requests and not twelve. The registry took "the feed that covers this place answered" for "this
place's closures were read". 9,952 places counted as covered, and 16 of them have a source for their
own streets.

## Decision

**Every closure source declares what it covers**: `Covers`, on the adapter or in its catalog row.
`roads` is `state`, `local` or `both`. `said` is the publisher's own words, with the address they were
read at and the day. `places` lists whose own streets are in it, where that is not what it is
registered against: Nashville's list is Davidson County's too. Where a publisher says nothing of its reach, what counts is whom its payload names as the source of
its records. Where that is one state agency, it is `state`. That is the claim that clears least, so a
wrong one costs a skipped check and never a false pass. A test holds every source to a declaration.

**What a publisher says it leaves out is kept too** (`without`). Seattle's street closures have no
construction in them, San Francisco's are one department's, and 511 SF Bay's are of the jurisdictions
that take part, which it does not list. Such a source is read and shown, and clears nowhere.

**In a feed several publishers share, each counts only while it is still sending.** Maricopa County's
has ten, and dates each (`data_sources[].update_date`). On 2026-12-25 eight had been updated within
three days, over Christmas. Peoria's date was 2025-12-23 and Tempe's 2024-09-18, neither had a record in
force, and both had been declared covered here because their names were in the list. So `sources` says
which of a feed's sources is each place's own, and a place counts while that one's date is **at most 14
days** before the feed was read. After that, or when the source is gone from the list, the line says
`county roads only: its own streets are not known to be current: they were last sent on 2024-09-18`. The
records are still read, and one in force still counts against the route.

**A date that is missing, that nobody can read, or that is more than a day ahead is not a recent one.** A
publisher that stops dating a dead source would else be believed for ever.

**A whole feed is held to the same 14 days, by its own `update_date`.** One that stands still answered for
its state for as long as it was served. It is still read and shown, and its silence clears nowhere: `only a
feed not known to be current: it was last updated on 2026-09-11`. All 19 feeds that need no key were dated
that day or the one before.

Fourteen days is several times the longest quiet spell of a publisher that is alive, and a city with
street works and none begun, changed or ended in a fortnight is rare. The two mistakes are not alike:
too short skips a check, too long passes one over streets nobody reports on. So it errs short.

**The dates a state's feed gives its own sources are not looked at.** Washington's two are of 2022 and
2025, over records changed this month, and Illinois's five are of midnight on a day in January or February.
They are metadata nobody keeps, and the rule would have dropped two working feeds. Nor is the National Park
Service's envelope, dated January 2024 over records of the same month they are read: that feed says what it
leaves out, so it clears nowhere already, and that is the reason given.

**What the payload shows is not enough where it shows something else.** Arizona's feed names Tucson as
a source, and it was declared for Tucson's streets. It had 14 records under that name, 8 of them begin
outside the city, and its date is the feed's own clock. No page of the city or of ADOT says that the city
reports its closures there. Tucson is not declared. Nor does the National Park Service's list answer for
every park: thirteen use it, so an empty answer for another is no news.

**An answer says whether the body's own roads were read.** For a state, any state source is that. For
a county, a town or a park's manager it is a source that publishes theirs. Where none answered, the
coverage line says `state roads only: its own streets were not looked up`. An adapter from elsewhere
that declares nothing is named as one that does not say.

**Check 6 is `skipped` there, and not a pass with a caveat.** ADR 0013 settles it: partial coverage
skips, a pass over ground nobody looked at is the vacuous pass the check exists to avoid, and its
addendum says that one feed does not answer for another. The reason names the places and what is
missing: `not checked for every closure: state roads only for Merriam and Shawnee, and the county of
Johnson, and the parks of City of Shawnee`. The ids are in the coverage list, where every place is; the
reason counts what is past six of a sort. A hard closure still fails
first, whoever found it. So check 6 is skipped on most routes through towns, and ADR 0013 expected
that: it passes only where every town on the line publishes, as Phoenix does, and the manager of every
park the line enters. A park it only goes past is asked about and listed, and does not count, for the
runner stands on none of it. Counted, it skipped 32 of 120 lines round Phoenix on its own account.

**A plan stored before this does not say whose roads were read**, and `None` is not `yes`. Its stored
report is shown as it was. When check 6 is made again from its stored coverage, it is skipped and says
that whose roads were read was not recorded.

**The build and `adapter-coverage` count the two apart**: how many places have a source, and how many
have one for their own roads. A source with no key set is not counted as either.

**Kansas City.** The cities were looked at once more on 2026-12-25.

* **Kansas City, Kansas** publishes. The Unified Government's road closures layer has lines, a lane
  impact and a window on every row, and was edited a week before. It is adopted for Wyandotte County
  and the city. The permit layer beside it carries applicants' addresses and is not read.
* **Kansas City, Missouri** has none. None of the 1,128 services of its ArcGIS organisation is of
  closures, and its web page answers 403.
* **Overland Park** has the right layer, and its firewall answers a query for the days of a run with
  a 403 page, while it serves a read of the whole layer. Asking in another form to get past a block is
  not ours to decide, so it is refused as `refused_us`, a new reason.
* **Olathe** answers 403 to everything. **Lenexa** publishes a start and no end.

## What would make us revisit

A city whose streets the state's feed does carry, by the state's own word. Overland Park saying
yes to being read. Or a route where the skipped check hides more than it tells: then the thing to
change is the wording, and not the pass.
