# 0121 — A park is its own manager's, and the id says whose

Status: **accepted**, 2026-12-25. Follows
[ADR 0062](0062-tier-four-reads-a-page-somebody-chose.md), whose key it changes, and
[ADR 0077](0077-trail-status-reads-what-an-agency-publishes-as-data.md).

## Context

A plan to Shawnee Mission Park said nobody had checked `Caenen`, a park off the line, because "the
City of Roeland Park's own page for Granada Park" states no hours (results/21, finding 6). It did not
name the park the run ends in. Three parks of two cities were one thing to it, `padus:CITY:20`, which
is every city park in Kansas, and the record took the name of whichever came first.

ADR 0062 knew that a class is not a manager, and gave each page a box on the map. The box is
11 km across and holds parks of a dozen cities in two states. So one city's refusal was given as the
reason nobody looked at another's park, and the Nelson-Atkins' hours would have been given for any
nonprofit's land in it.

`Mang_Name` is a code. PAD-US writes who the manager is in `Loc_Mang`, and we did not load it.

## Decision

**`Loc_Mang` is loaded**, as `padus.units.manager`, and it is part of the id of every manager that is
not a federal agency: `padus:CITY:20:city-of-shawnee`. Federal codes stay national. `OTHF` is "another
federal agency", so there the name goes in too: Veterans Affairs is not NASA.

**The name is matched as it is written**, but for case, punctuation, a leading "the" and the order of
"Alameda, City of". PAD-US has the city's parks under `City of Kansas City` and under `Kansas City
Parks & Recreation`, and those are two managers here. A rule that joined them would sooner or later
join two bodies that are not one. Kept apart, the second goes without a verdict that was the first's:
an answer is lost and none is borrowed. A catalog row lists the other names of its publisher in
`also`, read off the service.

**A park whose manager is not named has a class id and nothing answers for it.** That is `Unknown`,
`Private` or a blank in PAD-US, 261 city parks round Phoenix among them, and any park in a region
loaded before this. An adapter that claims a class does not load, a page cannot be adopted or refused
for one, and discovery does not search for one. Nor is a kind of ground a name, or a department that any city
has: `Mixed Ownership`, `PRIVATE LANDOWNER`, `DPW`, `County Parks`. Each of those is in PAD-US in the
six regions, and as an id it would join bodies that are not one. A refusal for `padus:OTHF` is the one exception: that
somebody looked at federal land whose agency nobody names is worth saying, and no page is adopted by
it.

**The rows we had are filed under the manager they were decided about.** Only the key changed, and no
verdict:

| was | is | rows |
|---|---|---|
| `padus:CITY:29` | `padus:CITY:29:city-of-kansas-city` | 2 refusals |
| `padus:PVT:29` | `padus:PVT:29:ewing-marion-kauffman` | 2 refusals |
| `padus:NGO:29` | `padus:NGO:29:nelson-gallery-foundation` | 1 adopted, 1 refusal |
| `padus:CITY:20` | `padus:CITY:20:city-of-roeland-park` | 2 refusals |

The box stays: a manager can hold ground anywhere in its state, and a page is about some of it. The
five park datasets of the catalog that were filed under a class are the publisher's now: the state
parks of Tennessee and New York, Raleigh, Denver and King County. Until now Raleigh's list of
greenways answered for a park in Cary.

**A record is called by its manager, and the parks are listed beside it.** Every park the line enters
is named, the one the run ends in first and then in the order they are met. Parks within 500 m that
the line only passes are said to be beside it. The parks are not in the label, which later passes
compare: leaving one park of a city is not a new city. The manager of the park the run ends in is asked
first, then the others in the order the line enters their parks, then those it only passes, since a plan
asks about forty places and searches the web for one. It goes by the parks the line enters and not by
the furthest ground a manager has, which can be past the finish.

The warning names the parks and not their managers, and is said once where trail conditions and opening
hours are missing for the same ground. Who manages what is in the coverage list, on the sheet and on
the page.

**A park with a name that is none is said to have none** (added 2026-12-26). 2,706 units of the six
regions are called `Local Government 6`, `Unknown Park`, or `Public Privately-owned open space or common
area`, and a warning listed them between Penn Valley Park and Mill Creek Park. They are "a park with no
name" and "a private open space" now (`park_name`). The coverage line has the manager beside it, where
there is one.

**A candidate found before this** waits for a person under its class, and no page may be adopted for
one. `pages show`, `adopt` and `refuse` look up who runs the park, by its name and box, and file it under
that manager where PAD-US has exactly one. The file is not written and nothing is decided. Where there
are several, none is named, or no park there has that name, the id stays and the command says why. It needs the region to be loaded
with its managers' names.

**Loading.** The column is added to the table by the next load of any region, and each region's names
come when that region is loaded: `longrun build-region deploy/regions/NAME.yaml --refresh padus`. A
region nobody has reloaded still plans. Its parks are asked about by class and say their manager is
not named.

**A stored plan** opens as it was, with its old labels. Edited, it asks under the new ids. What an old
plan had read for a class counts as answered when every manager on the line that the class held has
answered, and waits while one of them has not, so an old warning neither stays for good nor goes
unheard.

## What it costs

More managers are asked than classes were: a line through Kansas City's suburbs has one entry for
each city's parks. They cost nothing until a page is adopted for them. Kansas City's own refusal no
longer covers the eight parks PAD-US files under `Kansas City Parks & Recreation`, which now say that no page
covers them.

## What would make us revisit

PAD-US giving managers an identifier. Or enough spellings of one body on real routes that a table of
who is who, kept by a person, would earn its keep.
