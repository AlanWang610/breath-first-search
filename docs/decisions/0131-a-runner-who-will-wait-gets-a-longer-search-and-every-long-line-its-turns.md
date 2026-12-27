# 0131 — A runner who will wait gets a longer search, and every long line its turns

Status: **accepted**, 2026-12-26. Follows
[ADR 0129](0129-a-way-its-safety-rules-out-is-not-scored-further.md), which left both questions open.
Keeps [ADR 0090](0090-a-long-plan-reads-the-map-it-is-on-and-stays-inside-its-clock.md)'s one request
for the turns. Scope 6.4, 7.2, 8.2 and 10.1.

## Context

Two things were still missing at 80 to 100 km.

* A plan of 102 km in Boston had no turns, because the router did not answer in its 30 s. The scope
  promises a turn list from 20 to 100 km.
* The clock of 180 s ended 12 of 16 plans while they were still getting better. That budget is the
  scope's and it stays. But a runner who would gladly have waited six minutes could not say so.

## Decision

### The turns: a limit on how far the server looks, and still one request

**What was slow was one place, not the length, and it was a ferry.** Lines of 100 km in three other
regions took 4 s, with as many points and as many turns as the one that took 36. Asked about by the
kilometre, that one took 0.2 s for each, and 12, 5 and 2 s for the three where it left Boston by the boat
to Winthrop. The server tries every street near a point of the line against every street near the next.
Where two of those hardly connect, it walks the whole city to learn it, and again at the next point.

So **[ADR 0130](0130-no-run-goes-by-boat.md) had already cured it for a plan drawn today**: no line goes by
boat, and the same request in Boston now has its turns in 7 s with no limit at all. What is left is a line
that is on the water all the same: a plan stored before that, or a runner's own GPX with the crossing in it.
One of those has no turns after 30 s, and in a repair no way ids after another 30.

For those, `/match` is sent `max_visited_nodes: 1000` with a line whose points are all within 100 m of the
next. Every line a plan draws has one at least every 50 m.

| line | points | without | with | same turns, same line |
|---|---|---|---|---|
| Boston 104 km, by ferry | 3900 | 31 to 41 s | 5 to 7 s | yes |
| Boston 102 km, by ferry | 3805 | 33 s | 6 s | yes |
| Boston 98 km, by land | 4122 | 7 s | 6 s | yes |
| Portland 101 km | 4175 | 4 to 5 s | 3 to 5 s | yes |
| Kansas City 102 km | 3729 | 4 to 5 s | 4 s | yes |
| Bay Area 101 km | 4853 | 4 s | 4 s | yes |

That is point for point and word for word, and it was so for 22 lines of 39 to 104 km as they were
drawn, and for 4 of 5 more with 8 m of noise put on every point, as a watch records them.

**A line as it was drawn gets the same answer with the limit or a refusal.** So did 67 more in four
regions, with loops, out-and-backs and river crossings among them. A noisy recording can get another
line: the server drops a step it cannot make within the limit and takes the next best. That was so for
about 1 or 2 noisy recordings in 100, by up to a tenth of the length, and either answer could be the one
nearer the truth. Turns are asked for of drawn lines, so this meets the import of a runner's history and
the MCP tool `map_match`, and nothing on a plan. The fifth noisy line
was refused. So were lines thinned to a point every 500 m with a limit of 500, and every 1 to 3 km with
one of 3000; at 200 m none was. That is why it is not sent with points far apart, and why a line that is
refused with it is asked about again without it, in what is left of the same time. The second request is
counted against the plan's calls like the first. Where no call is left the sheet has its warning, and
nothing is kept as an answer.

A line drawn straight over open water is refused with the limit and then asked about as before, so it
gains nothing and loses a fraction of a second. Of the 22 lines kept for the bench two have points close
enough to be sent it, and are matched the same.

**Pieces were not needed, and there is no join.** The brief for this was to ask in pieces if one request
could not be had. ADR 0090 found that no join gives the list one request gives, since the server words a
turn by every pass of the corner it knows of. It is still one request, so the list is whole, or it is
absent and the sheet says "NO TURN LIST" and why. It cannot stop half way.

The turns are the last thing a plan asks for, and may now take 15 s where the clock has run out, for
the 5 s everything else is held to. 100 km of them took 4 to 8 s with another plan running beside, so 5
would have lost the list of a plan its clock had ended.

### The search: `--minutes`

`longrun plan` and `longrun repair` take `--minutes`, a request file takes `minutes`, and so do
`POST /api/plans` and the MCP `plan` and `repair` tools. The page has "Minutes to search" under
"More". All are read by one function, `planning.budget_for`. Nobody is asked: left out, it is 3.

* **1 to 10.** Under one minute there is hardly a line to score. The longest plan measured was
  through in under seven, on a busy machine with nothing kept from before. Anything else is refused
  before a line is drawn, with the two limits in the sentence.
* **The outside calls grow with it**, 200 for each three minutes: 400 at 6, 667 at 10. Two plans of
  100 km used up 200 after 7 and 10 tries, so more time alone would have bought nothing. A shorter
  search keeps the 200, because the first line costs what it costs. Both are hard caps and both are in
  the manifest. No other cap moves: a longer search looks at no more pictures and asks a model no more.
* **The sheet says how.** Where time or calls ended the search, that sentence now ends "(`--minutes 6`
  gives it longer, or "Minutes to search" under More on the page)": twice what it had, up to 10. At 10
  it says nothing, and for a line of the runner's own it leaves out the page, which has no form for one.
* **A plan made again offline** is found by its minutes too, where they are not 3, as it is by its
  rounds. Plans kept from before are found as they were.

## Measured

`--minutes 6` from an empty cache, two plans at a time on a machine with a load of 14 to 26. All seven
ended by themselves. That is not the same as clean. Some of the flags left had no way round, and some
were never looked at: a search also ends after five rounds, however long it was given (scope 8.1). The
sheet lists those under "Hard flags with no way round looked for", and `longrun repair plan.json` goes
on with them.

| plan | took | tries | calls | turns | hard flags left |
|---|---|---|---|---|---|
| Portland 80 km loop | 164 s | 6 | 135 | 374 | 49 |
| Boston 84 km loop | 193 s | 25 | 159 | 492 | 33 |
| Kansas City 102 km loop | 195 s | 13 | 173 | 387 | 8 |
| Bay Area 87 km | 218 s | 9 | 177 | 490 | 4 |
| Bay Area 102 km loop | 243 s | 8 | 212 | 491 | 5 |
| Boston 98 km | 272 s | 10 | 157 | 453 | 27 |
| Portland 101 km | 274 s | 12 | 125 | 525 | 102 |

One of the seven needed more than 200 calls. The same Boston run in the usual 3 minutes ends at 167 s,
cut short after 3 tries with 28 hard flags, and has its turns: 435, asked for at 158 s and there in 8.

The two Boston plans are not the lines ADR 0129 measured, and have more flags: those went by boat.

## Consequences

* A plan that needs less than it was given stops when it is done, so asking for 6 costs nothing where 3
  would do. It is not the default because the scope says about three, and most runs are shorter than this.
* A caller that puts its own limit on a tool call may give up before a plan of ten minutes is written.
  The page asks how a plan is going every second and a half and has no such limit.
* A line drawn by hand or recorded with points more than 100 m apart is asked about without the limit,
  and over a harbour may still be too slow for its turns. The sheet then says there are none.

## What would make us revisit it

A line that is matched otherwise with the limit than without it. Nothing here showed one; the check is to
ask both ways and compare the points and the instructions.

## Addendum, 2026-12-27: the router's calls grow with the minutes too

"200 for each three minutes" is of outside services. A router on this machine has 1,000 for each three, 2,000 at 6
and 3,333 at 10, and is no longer in the "calls" of the table above, which counted both ([ADR 0154](0154-the-router-on-this-machine-is-no-outside-call.md)).
A second request for a match is counted in the same pool as the first.
