# 0146 — A stop is the one that serves the run, and the one that was meant

Status: **accepted**, 2026-12-27. Amends
[ADR 0113](0113-what-is-said-of-a-stop-comes-from-its-date.md) and
[ADR 0123](0123-a-run-is-in-one-region-and-a-gap-gets-its-round.md). Follows
[ADR 0135](0135-a-feed-says-its-terms-or-that-it-publishes-none-and-a-plan-says-what-it-looked-up.md).
Scope 6.1, 7.7 and 9.

## Context

Two faults of one kind: the nearest stop was taken for the right one.

A run into downtown Vancouver on a Tuesday was told "nothing leaves Esther Short Commons SHS within
120 min of 17:48", with a flag of 0.80 and "none" at each of thirteen starts. That stop is a school's.
Six lines called 73 m further on, until 00:40. Of points on streets with a stop within a kilometre,
2 to 11% had a silent nearest stop and a running one beside it (review #273): the running one was
between the 5th and the 15th nearest, and as far as the 29th.

`stop:Palo Alto` was the veterans' hospital, five kilometres from the station, because it begins with
the words and was nearest to the run's other end. Quincy was a street in Cambridge, and Mountain View
a crossing in another town. Nothing the runner kept said so.

## Decision: the stop an end goes by

**An end of the line goes by the nearest stop within 1 km that something leaves** in a board's two
hours. That is the board, `finish_served`, the flag, the start-time table and the hour chosen by it.
At a start, something called there in the two hours before the walk from it.

* **"Nothing" is said when nothing leaves any stop in reach**, and the flag and the sheet say how many
  others were asked. Where none leaves and one could not be read, it is "not known", from that one.
* **The sheet says that the nearest was passed by**, in one line under the board, since the runner will
  come to it first. Not where both have one name.
* **A stop whose departures are all cancelled is passed by.** The board of the stop that is used has the
  live times, as before, and those of the others are not asked for. A "no service" alert is still a flag
  and removes no stop (ADR 0079).
* **The nearest stop's board is read first and is the answer when it has a line on it.** So another
  agency's stop at the same pole counts as it did (ADR 0113), and a plan by day asks nothing more.
* **All the others are asked in one question**, for every hour of the table together.
* `transit_at` lists the nearest five stations. Where nothing leaves any of them, it lists the nearest
  that something does leave as well.

1 km is what a finish was held to already. A stop farther off is reported for its distance, and does not
serve the finish.

**"Within 1 km" is a straight line, and the walk is the router's.** Looking further out than the nearest
stop, the first version of this took a stop 365 m from a finish on Swan Island at 00:38 and said that its
last buses could be caught. It is up a bluff, four kilometres on foot (review #282). So:

* **The walk to each stop is asked of the router the plan has**, or of the one that knows its line, and
  one over 1.5 km is not in reach. Streets make about 1.3 km of a kilometre, so what that leaves out is
  a stop over a river, up a bluff or round a railway yard. Twenty stops are asked in one request.
* **Nearest is nearest on foot**, and the board, the flag and the start-time table go by the hour the
  runner is there. The sheet gives the distance "on foot".
* **Where nothing leaves any stop in reach, the sheet names the one that is near on a map** and says how
  far it is on foot, since the runner may see it there and set off.
* **With no router, or none that answers, it is the straight line and is called that**, with the time as
  "at the soonest". A plan recorded before this is made again so.

The stops along the way (`bailouts`) and `transit_at` still go by the straight line. The sheet's table
says so. A route has dozens of the first, and each would be a request.

## Decision: the stop a name means

**What a feed knows of a place ranks it, and in one town distance comes last** (`regions/stops.py`):

1. A stop or a station whose name it is, whole or but for the words that say it is a station or whose:
   "Quincy Center", "Metro Castro Station/Downtown", "Gateway/NE 99th Ave TC". Of those, a station first.
   Either half of a name in two parts counts; of one with a street in it, only the first, and only where it
   is called a station: "Buckeye/Central Ave" is at two streets. A word that every city has ("Airport",
   "Downtown", "University") is no place's own name but where it is all of it. "St", "Ave" and
   "Blvd" are read as Street, Avenue and Boulevard.
   Whose station it is ("Caltrain", "MBTA") is read from what the feeds are loaded as, not listed here.
2. A station before a stop: rail, a tram or a boat calls there, its feed gives it a `parent_station`, or
   it is called one. TriMet's bus stations have no `parent_station`, so the name has to do for those.
3. A stop before a street corner, or a street of that name.
4. A name that begins with the words before one that has them further on.
5. One that is no airport, where the words do not say airport. From Daly City, San Francisco was SFO.
   An airport is no better than a station that has the words further on.
6. The nearest to the run's other points, and any no more than 10 km further off. None of what follows is
   enough to go to another town for: `stop:Civic Center` from San Francisco was San Jose's, 66 km away,
   because the near one is "Civic Center / UN Plaza" (review #293). A station at a street of the name does
   not count as the nearest: Phoenix has a Glendale Avenue, and Glendale is past it.
7. Of stations within 10 km of each other, those with more than half as many lines as the busiest. This
   is what tells Tempe's transportation centre from its shopping centre. Farther apart it says nothing:
   Portland's airport has one line, and an airfield 28 km from it is on two (review #282).
8. The one whose name says it is the middle, then one not called after a crossing, then the nearest to
   the run's other points.

Stations within 150 m of each other are one place, as on a board: a railway's and the bus station beside
it are two in the feeds. The same order compares the best of one region with the best of another.

A name is matched from where a word begins, so SFO is not the Salesforce Transit Center.

**The plan says what each `stop:` was taken for**, start, end or via, as it says it of an address: the
stop, its coordinates, up to three others of as good a name, and how far it is from the line if that is
10 m or more. It is a coverage entry of the stop layer, so it is on every sheet and page and in
`plan.json`, and edits, repairs and refreshes carry it on.

**Whatever is not of the first kind is a guess, and the plan warns that it is one.** Six reviews of this list
each found a short name it got wrong, and mending one broke another. The feeds have no Phoenix but the zoo, no
Boston but the university, and from Beaverton either of Portland's two airports is "the airport". So the plan
says at its top that the words are not a station's whole name, which one it took, up to three others that have
them, and to give the place or more of the name (reviews #296, #297). A name that is a station's is taken
without a word, but where another town has one as well, over 10 km from it and no more than twice as far from
the run's other points. Then it names both.

**A name that is only a street's is a warning too.** Olathe, Kansas has no stop with its name in the
feeds, and Olathe Boulevard is 25 km from it. The stop there is taken, since the planner never asks
(ADR 0067).

It is not in the request. A plan made again offline is found by its request, and one more field in it
would have lost every plan kept before.

## Cost

One or two more questions of the database where the nearest stop is silent, and none where it is not. One
request of the router for each end, answered in 0.2 s, and up to eight where no stop is in reach. The
transit scorer and the table's column took no longer than before, within what the machine varies.

An offline replay of a plan made before this comes out with the new board where that is all that differs.
It says that the plan cannot be made again, as for any change of longrun (ADR 0116), where the table
chooses another hour or the live answer for the stop now used was not kept.

## Revisit when

A feed gives its stops a rank of their own, or a runner says that a kilometre is too far to walk to a
train at the end of a run. That would be a preference, and there is none for it.
