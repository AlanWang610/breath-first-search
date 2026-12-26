# 0117 — What a runner must know is a warning, and a misspelled street is read as the one it can only be

Status: **accepted**, 2026-12-25. Follows [ADR 0067](0067-the-first-real-plan-and-a-loop-that-never-asked.md).
Amended by [ADR 0124](0124-a-line-follows-a-road-or-it-is-a-gap.md).

## Context

`--avoid-name "Ward Parkwy" --set sun.hot=5 --total-budget 0:05` made a plan that ran along Ward
Parkway, ignored the preference and took four times the budget. The terminal said none of it and
exited 0. Two of the three were a phrase at the end of the sheet's manifest, and the web page, which
shows no manifest, had nothing.

`Manifest.degradation` was where everything went that no scorer measures: a photo nobody looked at,
and a street the runner named and did not get.

## Decision

**A note is a warning when the runner asked for something and did not get it, or when something they
rely on was not read.** `core.plan.warnings.runner_must_know` says which, in one place. The rest stay
notes. `build_plan` moves them, so the terminal, both sheets, the page, the API and MCP all have
them from `Plan.warnings`, and each is said once. The terminal prints every warning, not a chosen
few. The page has a panel for the notes that are left.

A note is text, on plans stored years apart, so a warning is known by its words. A mark on the note
itself would be lost when the plan is saved, and old plans would have none. What a mark would have
given is that nobody forgets to decide: `tests/unit/test_notes.py` reads every note out of the source
and fails for one that is on neither side. Going through them moved one: "stopped scoring after 9 of
23" was a note, and a plan that was looked at less has fewer flags, so it is a warning and names what
was not looked at.

**A stretch that does not reach the line is a warning,** wherever it was chosen. Only `longrun edit
choose` looked, so the map and a chat client could store a line with 3.5 km through houses. It says how
far and where, and which metres to replace. It stays while the line still has that jump, through every
edit elsewhere (ADR 0124); it stayed only until the next edit. A gap over 100 m fails check 3 for as long
as it is there, unless its straight line runs along a road.

**A failed check is a warning,** by what the check is for and where it failed. It comes after closed
ground and unread heat and before the rest. Closed ground is said once, by "DO NOT RUN" with the places,
and not again by checks 5 and 6. The checks nobody could make are one line together, less those that
another warning gives the reason of. Closures are among them where only a state's roads were
read (ADR 0120): "Nobody checked road and path closures" is said of places no source answered for, so
of such a town nothing was said.

**A name is read as another only when it can be no other.** All of these have to hold:

* no street on the whole map of the region has the name, by the comparison an avoid is made with, nor
  has it as another name (`alt_name`, `name_1`, `old_name`, `official_name`);
* one name on the ground of the run is near it, and only one;
* one word of it is wrong, of five letters or more with the first letter right, by one letter (two
  in a word of eight or more).

A number, a compass point and the kind of street are never read as another: 63rd Street is not 62nd
Street spelled wrong. The plan is made without asking (ADR 0067), and its warnings give both the name
that was typed and the one it was read as. For any other name the warning gives the three nearest,
and says so where the map has a street of that name further off, or which street has it as another name.
Such a street is not closed: "Howard Street" was the name of South Van Ness Avenue, and is that of another.
A name with no letter or number to search by is said to be that. It answered to every way of the region,
which took a minute.

The first version looked only near the run and allowed two letters over the whole name. Woodland Avenue,
nine kilometres off, was read as Woodend Avenue, and a street nobody had named was closed. Pine is
not Vine, and a town has both. A slip in a short word is now a warning with the right name in it.

**The request keeps what the runner typed.** How it was read is stored beside it (`Plan.avoid_read`)
and made anew for every line that is drawn. That version put the street it had read on the request, so
a later edit that went to Woodland Avenue ran 1.9 km along it. An edit that draws nothing, such as
`choose`, looks no name up: it keeps the reading, which holds because no street has the typed name.

**The exit code is about the command and not the line.** `plan` exits 0 when it made a plan, also
one that fails a check, as `repair`, `refresh` and `edit` do. A script that wants to stop on a
failed check reads `verify` in `plan.json`. The other codes are in the README.

**What comes before the other warnings stands above the distance too** (added when the branches were merged).
On the markdown sheet the Warnings come after the turns: `MADE OFFLINE` was on line 492 of 605. So its Summary
begins with whatever `closed_first` puts before other warnings, in that order: made offline, closed ground, a
road said to be closed, heat nobody read, each check that failed. A line over 200 characters is cut there and
says that the whole of it is under Warnings, where all of them stay. `DO NOT RUN` is never cut. A plan with
none of them has the Summary it had. The HTML sheet has its Warnings right under the distance, so only `DO NOT
RUN` stands above it there, as before.

**A hard flag that still stands when the time ran out says so itself** (2026-12-26). The plan's note, "stopped
improving after 9 stretch(es) tried", is on the last lines of the sheet, and a dangerous crossing on its first
page read as if there were no way round it. On both sheets the flag has "the search for a way round was cut
short by the clock" beside it, after the tries that were made for it, and so has the warning of a failed check
5, 6 or 8. Nothing is said beside a flag no detour is ever drawn for (a time limit, cell coverage), nor when
something other than the clock ended the search. The note stays where it is.

**A place is said by its kilometre** (2026-12-26). A crossing that failed check 8 at 12.13 km was said to
be at km 12.0, where its street begins, and the checklist called it `s00228`. The check now keeps where each
thing it found is (`CheckResult.at_m`), and the warning, both sheets and `gpx_verify` say that. The segments'
ids stay in the plan, for the planner to reroute by. A plan stored before says where the segment begins.

**A finish whose departures could not be read for that day is a warning.** A plan for 4 January had it on
line 161 of its sheet, where the times would have been. It says how far the stop is: in that plan 1.7 km.

**Traffic and heat past a safety floor are warnings** (2026-12-26, first coverage round). No check of the ten
fails for them: they may be run, and nobody should without having been told. Five kilometres at 33 C of WBGT,
and 1.1 km of four-lane road, had a clean Summary, no warning and "7 passed, 0 failed", with the flags under
the tenth heading. Each is one line, `DANGEROUS TRAFFIC` and `DANGEROUS HEAT`, with how far and where, after
heat nobody read and before the failed checks, and so above the distance too. A floor the runner raised counts,
since the flag is as hard. A hard gap in the water had
its own warning already, and stands with them. Less than 25 m of such road is the end of the line on it or a
way over it, and has its flag and no warning. **Heat read for another start is not this one's**: a plan moved past
the forecast says HEAT WAS NOT CHECKED for this start, and what it was when it was read.

**A sun preference nobody could apply is a warning** (the same round). It goes by the temperature, and a run
past the forecast had no sun flag and nothing to say why. It says how much of the run, and stands with the
others: it is a comfort.

## What would make us revisit it

A runner who is taken off a street they did not mean, because the one they did mean is not on the
map. Or a list of warnings so long that nobody reads it.
