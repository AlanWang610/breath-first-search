# 0090 — What could not be checked again is kept, and dated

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
A flag records the stretch it is about in `span_m` and goes to whichever segment has it now. A
measurement is a number for a whole segment, and stays only where one is the same stretch.

## Whose silence it is

Every flag names what raised it in `sources`, and every coverage entry names who `answered` and
who was `silent`. **A flag goes when what raised it has answered and no longer says it.** Asked
of the jurisdiction, which has several feeds, it was wrong both ways: a state's feed cleared a
closure only the city publishes, and one agency's silence held a closure another said was over.

* An adapter is known by its name, and a page read by the model by its jurisdiction too. A layer
  or a forecast is known by the question, which has one answer whichever service gives it.
* A record two feeds publish names both, and goes when both have dropped it.
* **A lookup of whose ground this is that failed is silence from every agency it would have
  named.** They were not asked, and not because they had nothing to do with the line.
* Check 6 cannot pass while a feed that answered before is silent, whether or not it had
  flagged anything.
* A plan stored before this names neither. A feed that fails now, and that the old answer does
  not name among its failures, may have raised any of that place's flags, so they all stay.

The rule holds for `repair --out` too, when the folder has a plan of the same line in it.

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
* Readings of the weather are not mixed into a new table. Kept whole, they are dated.
* Two lines are not compared on a scorer that did not look at both. An alternative names it and
  is not called better, and a comparison of two plans says which side was not scored.

## Consequences

A flag can outlive the thing it was about, for as long as nothing answers. A closure that ended
stays on the sheet with its date until the feed that published it says otherwise. That is the
side to be wrong on, and there are places where it shows:

* A flag raised by a lower tier stays while a better tier answers in its place, since nobody
  asked the lower one again.
* In a plan stored before `span_m`, a stretch of several segments is known by its first. An edit
  that replaces only that one takes the flag with it.
* A line turned round keeps nothing. The side of the road, the hours and the light all differ.

Arrivals at kept places are worked out for the new start. Anything the old text said about
being open is marked with the start it was true for.

`Flag.measured_for`, `ScorerResult.not_renewed` and `ScorerResult.unrenewed` are new in
`plan.json`, and absent in a first pass, so a stored plan reads as it did and no golden moved.
`Flag.sources`, `Flag.span_m`, `CoverageEntry.answered` and `CoverageEntry.silent` are written
by every pass. `tests/unit/test_kept_sources.py` asks the rule as a property: every combination
of silent sources, over a line edited at its start, its middle, its end and not at all.
