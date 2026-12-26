# 0092 — What could not be checked again is kept, and dated

Status: **accepted**, M34, 2026-12-25.

## Context

A refresh re-runs what goes stale and writes the plan back over the stored one. A scorer that
has no layer, no answer or no time flags nothing, and nothing was what went into the plan.

`repair` the synthetic-hazards golden, then refresh it for another date on a machine with no
map: 27 flags became 15, ten closures and a rail crossing among those lost, and three failed
checks became two. With `--all` it was no flags, no places and no failures. The terminal said
what had not been seen again. The sheet, which is what a runner carries, did not. Less evidence
had made the plan look safer.

ADR 0030 marked what a pass chose not to run. ADR 0032 settled what happens when the ground
moves. Neither covered a scorer that was asked and could not answer.

## Decision

**On ground that has not moved, a scorer that could not run keeps its previous measurement,
flags and failed checks**, marked with when they were measured and why they were not renewed.
`core/scorers/kept.py` is the rule, and `run_scorers` applies it, so a refresh, an edit from
any door and an alternative all pass through the one place.

* **Nothing answered.** The stored result stands whole, with `carried_from` and `not_renewed`.
* **One source of several did not.** The new result stands, and the flags that source raised
  are added to it, each with `measured_for`. See "Whose silence it is".
* **It answered.** The new result stands alone. An old flag goes when something has looked and
  not found it, and never because nobody looked.

**Ground that moved with no new score is not checked.** Nothing is brought across to it, and
the check that reads it is skipped with that reason. It is never passed.

**Not moved is a question about the ground** (`geo/unmoved.py`): the new line runs over the old
one, in the same direction, within two metres. Not where either is cut into segments, which
another ways layer changes, and not how far along it is, which an edit nearer the start changes.
A flag goes with its ground to whichever segment has it now. A measurement is a number for a
whole segment, and stays only where one is the same stretch.

## What a flag says of itself

Four reviews each found another way to lose a hazard, and each was a question put to the wrong
thing: a segment's number, one stretch of several, a jurisdiction, a code. So a flag says three
things, and every rule here is asked of those.

* **`ground_m` is all of the line it is about**: both ways of an out-and-back, each side of a
  street that was left and joined again, everything inside a closed area. It loses the ground an
  edit took and goes when none is left. How near counts is what made the flag: 20 m of a
  closure that is on the route, 60 m of one that is only nearby.
* **`sources` is everybody who said so**, and it only shrinks. A source that answers without the
  thing is taken off, and the flag goes with the last one. Another source saying it as well is
  added. What was read from two layers together was said by neither alone, and is settled when
  both answer in one pass.
* **`about` is which thing it is**: a notice by its content (`Feature.identity`), a gate by its
  agency, name and place, a warning by its own id. "There is a flag of this code now" is no
  match, so a second flood warning for another zone is a second warning. What is read off a map
  has no name, and is known by its code and its ground.

**What is kept, joined with what was read again, is what scoring the line afresh would say.** The
city's closure was kept on 4 m at the corner of a detour while its feed was silent, and the state
gave the same record for a street before it: two flags, because only flags on one piece of ground
were joined. A scorer reads a record for the whole line and at the hours of this run, so a second
publisher's copy answers for the silent one's on all of it. The new flag stands as it is, wherever
on the line it is, and waits for both.

* A closure and a weather warning are one flag each for the whole line, so
  one that is met again kilometres later is still one, with two stretches.
* A trail notice is one by its words, however many pieces of it are met and whoever drew them.
* The closures given as points near one stretch are one note, by whichever sources. When one of them is quiet
  and the other gives some of the same points again, the two notes are one with all of the points counted.
  A point that a detour has come near enough to for a flag of its own is not on the note as well.
* A gate's rules are one flag at each place the line comes to them. They are joined place by place.
* Where the copy read now may not fail a route and the silent one's could, the flag stays hard,
  and says since when. Of two copies in one pass the better placed one is used, not the first.
* Nothing is dropped for being short. What nobody has read again keeps its last few metres.

**A line may run one street many times.** The new line is paired with the old so that both go
forward: with a block taken out of the first lap, the rest of it is still the first lap. Matched
to the nearest pass, it was taken for the last one and what was on it went. Where the new line
runs a street once more than the old, a hazard on that street is on the new time too, and
nothing measured is.

**A check that reads flags has failed exactly when there is a hard flag.** Checks 5, 6 and 8 are
worked out from the flags and from nothing else, so there is never a failure with no hazard
behind it nor a hazard on a route that passed. Check 12 reads the weather warnings the same way. With no hard flag they pass only if everybody
answered, on all of the ground: an edit that re-scored something else leaves its new stretch
unchecked (`Regrounded.new_ground_m`). Check 4 is skipped the same way while any point has no
height.

## Whose silence it is

Every flag names what raised it in `sources`, and every coverage entry names who `answered` and
who was `silent`. **A flag goes when what raised it has answered and no longer says it.** Asked
of the jurisdiction, which has several feeds, it was wrong both ways: a state's feed cleared a
closure only the city publishes, and one agency's silence held a closure another said was over.

* An adapter is known by its name, and a page read by the model by its jurisdiction too. A layer
  or a forecast is known by the question, which has one answer whichever service gives it.
* Warnings are given for a zone, so each weather point asked is a source of its own.
* **A lookup of whose ground this is that failed is silence from every agency it would have
  named.** They were not asked, and not because they had nothing to do with the line. They are
  waited for until it answers, however many passes fail for the same reason.
* A source can answer and have nothing for one street. That ground is `unread_m`, and an old
  flag there stays.
* Check 6 cannot pass while a feed that covers the route is silent, whether or not it had
  flagged anything, and whether or not it has ever answered (ADR 0013, addendum).
* A plan stored before this names neither. A feed that fails now, and that the old answer does
  not name among its failures, may have raised any of that place's flags, so they all stay.
  Another feed's record that reads the same does not take such a flag over: both are listed,
  the old one on all of that record's ground, until everybody has answered.

The rule holds for `repair --out` too, when the folder has a plan over some of the same ground in
it, and inside the planning loop, where each scoring stands on the one before. The sheet and the course beside a `plan.json` are written again with it, whichever command changed
it: a runner opens those, and they described the line before the edit.

**An old answer can fail a check and cannot pass one.** A motorway on an unmoved line is still
there. A road that was open last month has not been seen open for this one. A check that failed
on something that can no longer be read stays failed.

**The coverage manifest is about this pass.** A kept result does not count as an answer in it,
so the sheet's "not checked" list is the same as if nothing had been kept.

**The sheet has a section for it**, "Not checked again": what was kept, from when and why, and
what was lost with the ground it was on. Every kept flag carries its date where it is listed.

**A stored plan is not replaced by one that ran out of time** unless the runner says `--replace`
or names another file with `--out`. A scorer cut short is the budget's doing and trying again
is free, where a missing layer will be missing next time too.

## What is not kept

* `heat_stress` is not shown a kept `sun_exposure`: the shade of a September morning says
  nothing of a December one. The dry-gap limits are shown kept heat, because all it can do to
  them is shorten them.
* An unlit street is dropped when the sun, worked out again, is up for all of it.
* A weather warning is read against the hours of the new start (`Flag.holds`): hard if they meet, a
  note if it is only on that day, and gone if it is on another (ADR 0011).
* Readings of the weather are not mixed into a new table. Kept whole, they are dated.
* Two lines are not compared on a scorer that did not look at both. An alternative names it and
  is not called better, and a comparison of two plans says which side was not scored.

## Consequences

A flag can outlive the thing it was about, for as long as nothing answers. A closure that ended
stays on the sheet with its date until the feed that published it says otherwise. That is the
side to be wrong on, and there are places where it shows:

* A flag raised by a lower tier stays while a better tier answers in its place, since nobody
  asked the lower one again.
* In a plan stored before `ground_m`, a stretch of several segments is known by its first. An
  edit that replaces only that one takes the flag with it.
* A closure or a gate met twice is tested at the hour of the nearer pass alone.
* The distances written in a kept flag's `detail` are those of the line it was found on.
* A line turned round keeps nothing. The side of the road, the hours and the light all differ.

Arrivals at kept places are worked out for the new start. Anything the old text said about
being open is marked with the start it was true for.

`Flag.measured_for`, `ScorerResult.not_renewed` and `ScorerResult.unrenewed` are new in
`plan.json`, and absent in a first pass, so a stored plan reads as it did and no golden moved.
`Flag.sources`, `Flag.ground_m`, `Flag.about`, `CoverageEntry.answered` and
`CoverageEntry.silent` are written by every pass. Two tests ask the rule as a property.
`tests/unit/test_kept_sources.py` tries every combination of silent sources over one edit.
`tests/unit/test_kept_sequences.py` draws whole histories - feeds going quiet by turns, closures
opened and lifted, blocks and laps rerouted, added and dropped - and keeps beside each plan, by
other means, what every source last said of every block. `tests/unit/test_kept_afresh.py` scores
the same line from nothing beside each plan, and asks for each thing as often and where that has it.

## Addendum, 2026-12-26: a time limit goes with the run

"Home by 09:00" and "not before 06:00" are of the day of the run. A refresh to another day moved
the date and left both where they were, so the next day's run was a day late, and an earlier
day's could not be. They move by as many days as the run does.
