# 0150 — A gate is read where the line goes through it

Status: **accepted**, 2026-12-27. Follows [ADR 0052](0052-a-gate-is-judged-on-all-its-rules-and-a-park-wide-rule-where-the-route-enters.md),
[ADR 0096](0096-a-supplied-line-is-asked-about-before-it-is-called-a-trespass.md) and
[ADR 0127](0127-a-stop-is-one-the-runner-meets.md). Scope 7.1, 7.6, 7.9 check 5 and 9.

## Context

`legality` read the tags of ways. A gate is a node, and what shuts it is written on the node, so a line
through a locked one was on legal ways from end to end: "7 passed, 0 failed", no flag, no warning, no
waypoint, and 10 seconds for opening it. Seen on a brought line through a homeowners' gate in Atherton and
one of Harvard Yard's.

The router does read these tags. GraphHopper closes a shut gate in the middle of a way. It ignores one where
ways meet, by design, so a line it draws can go through those as well. In Boston it lets a line over 44 such
nodes, and in Phoenix 83.

Many barriers so tagged do not stop a runner. Most `access=private` is a bar over a service road.

## Decision

**The router and its graphs stay as they are.** The scorer reads the node (`core/scorers/_gates.py`).

**`foot` is read first, as the router reads it.** `yes`, `designated`, `permissive`, `destination`, `official`
or `customers` opens the gate whatever else is on it.

| Answer | When | What follows |
|---|---|---|
| shut | `foot=no` or `private`; `locked=yes`, `access=private` or `no` on a gate where only footways meet that do not say they are open on foot | a hard flag, check 5 fails, a warning first of all, a `gate` waypoint |
| in doubt | the same on a lift gate, swing gate, bollard, cycle barrier, chain or block; `access` or a lock on a road, a track or a cycleway, or where a way through is open by `foot`, or by `access` where it has no `foot`, in the words that open a gate; `permit` and the like; locked with `access=yes` | a warning with the kilometre and the tags. Check 5 is skipped, undecided. Nothing is moved |
| the runner's own | shut, and the only way out of where the run begins or ends | a warning. Check 5 passes |

**A lock is not enough where the map says walkers use the way.** It was at first, and the review of this found
four paths open on foot by their own tags, two of them trails of a park district, that a brought line was told
not to run, and led 0.6 km round, for a lock that is as likely on the bar for cars. Of 1,745 locked gates on
ways, 1,302 are on a road, a track or a cycleway. The two tags contradict each other and nothing here can say
which is right, so both are said, with the kilometre, a `gate` waypoint to look out for, and check 5 undecided.
The Atherton gate is such a one: it is on a way tagged `foot=designated`. A mapper's `note` on a gate in doubt is
quoted, and that one says it is for members only. Harvard Yard's still fails.

A lock on a lift gate or a bollard is in doubt and not shut: it is the bar that is locked, and people walk
round it.

**A gate counts when the line goes through it**: it comes to the node on one way out of it and leaves by
another. Being near is not enough, nor is ending there or turning round. At a corner of three ways the gate
is that of the one that leads off, so going straight on past it is in doubt and turning in is not. A brought
line that goes by within 10 m and not over the node is in doubt too, since a watch is a few metres out.

**A run is not failed for its own gate.** Behind the gate the ways are followed for 600 m, not through other
shut gates. If none gets out, the run begins inside somebody's property, there is no way round to look for,
and it is most often the runner's. If one does, the gate is judged like any other.

**The way round is asked for with the gate closed and nothing else.** A stretch to leave is closed with 60 m
about it, and the public way past a gate is nearer than that.

**A gate with `opening_hours` is `access_hours`' to judge**, at the arrival, by the parser there is. Shut then
is soft, as a park's gate is, and says when it opens. The start is chosen by it, and what start would find it
open is said, since [ADR 0152](0152-a-start-is-judged-by-what-is-shut-when-the-runner-gets-there.md): until then it was a number in `plan.json` that nothing read. Hours nobody can read are said to be
unread. One that is `locked=yes` as well is locked outside its hours; `locked=yes` with `24/7` contradicts
itself, and is said unless `access` shuts it too.

**A stored plan from before this has its gates read at its next refresh.** `legality` does not depend on the
date and was carried, "0 failed", beside a new line that said a gate was shut.

**Not read is said.** A plan with no layer of nodes, or one whose nodes have no tags, has a row in its manifest
that says so, and check 5 is of the ways alone.

## What it measured

Runs drawn at random by the live routers, 2.5 to 6 km apart, and the same with 4 m of made-up watch noise:

| | Boston | Phoenix |
|---|---|---|
| Runs, km | 29, 172 | 43, 258 |
| Closed gates within 15 m of a drawn line (26 and 38 runs) | 5, on 3 runs | 4, on 3 runs |
| Flagged or said, drawn and noisy | 0 and 0 | 0 and 0 |
| Runs with both ends beside a closed gate | 62 | 92 |
| Flagged, drawn and noisy | 0 and 0 | 0 and 0 |
| Said, drawn and noisy | 1 and 4 | 1 and 2 |

And the other way about, a line drawn over each closed gate itself, to see whether one is missed. Most are where
nothing goes on or where the router has them shut. It went through 7 of the 402 asked in Boston and 6 of 956 in
Phoenix. Going through the way the gate shuts was flagged at 3 and 1 of them, the others were said or taken for
the runner's own, and one was missed: a gate mapped 5 cm off its footway and not joined to it.

## Consequences

* The tags are as good as the map. A gate on a footway that stands open and is tagged locked fails a plan, and the warning
  says which tag it was.
* A gate that a noisy watch track really went through is said and not failed.
* A gate that is not a corner of its way is not told: 37 of the 8,855 closed ones on ways in the six regions.
  Taking one from how near it is would take the gates beside pavements too.
* Kinds not loaded before (chain, block, turnstile, sliding gate, fence and others) are read once a region's
  nodes are loaded again. Until then nothing says that they were not looked for.
* A property more than 600 m across has its own gate judged like any other.
