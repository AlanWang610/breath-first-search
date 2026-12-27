# 0152 — A start is judged by what is shut when the runner gets there

Status: **accepted**, 2026-12-27. Follows [ADR 0013](0013-closures-may-hard-fail.md),
[ADR 0042](0042-a-tide-conflict-is-soft-and-safety-tier.md), [ADR 0069](0069-the-planner-takes-an-hour-from-the-window-and-says-why.md)
and [ADR 0150](0150-a-gate-is-read-where-the-line-goes-through-it.md). Scope 7.6, 7.7, 8.1 step 7, 8.3, 8.4.

## Context

A gate is soft, and in the comfort tier, because the clock can open it (ADR 0013). Nothing looked at the clock for
one. The sweep of start times read the sun, the heat, the shops and the trains, and `choose_start` ranked those. Given
06:00 to 09:30 on the Cowell-Purisima trail, whose gate opens at 08:00, the planner took 06:00 and flagged the gate it
had chosen to stand at. The same went for a tide, and for a closure that fails the plan and lifts at eight. The
start that would open the gate was worked out, stored and read by nobody, and four records said that it was read.

## Decision

**Each candidate is judged by its own arrivals, by the scorers that raise the flags.** The sweep calls `closures` and
`access_hours` at every start and reads their flags (`core/scorers/_on_arrival.py`). The shift that `access_hours` works
out is not used: it is one number, from one start, and a later start that opens one gate can find the next one shut. A
tide's wait to low water is not a shift of the start (ADR 0042).

**The order**, each before all that follow:

1. clear of a flood or red-flag warning (ADR 0112);
2. minutes past a time limit;
3. closures that fail the plan;
4. `tidal=yes` ground near high water;
5. WBGT over the hard floor, the runner's own where they raised it, and then the minutes past the hard limit without
   open water, in quarters of an hour;
6. what else is shut: gates, parks, beaches near high water, and closures that may not fail a plan, by severity;
7. soft heat, the dark, the last train, the shops, the sun, as before.

The first four are the safety tier and the fifth is physiological, as scope 8.4 has them. **The sixth is the one that is
not where its tier is.** Under soft heat and the dark, a gate would be stood at for a degree or for ten minutes of dusk,
and the reason it is in the comfort tier at all is that this is where it is solved. It weighs by severity, so a rule
that was read off a page counts for half a gate on the map.

**Water is weighed in minutes past its limit, and not in how many stretches there are.** The first build counted
them. With one tap half way, open from eight, a start at five had one stretch of 336 minutes and was taken over a start
at half past seven with two of 159 and 177. The reason says so where this settled it.

Hours nobody can read, or a gauge that gave no answer, settle nothing. They are named in the table beside what is shut.

What is of the safety tier is settled before hours are set aside for being measured less (ADR 0090). A clear hour past the
end of the forecast is better than a closed road with one.

**The reason says it only where it settled it**: "clear of what a start at 06:00 would meet: gate shut at km 0.4". It
says when every start meets something, and, where a start was taken that does, why each clear one was worse.

**The table has a column for it only where some start meets something.** So do the rows. A plan with nothing to say of
this has the rows it had.

**A flag says when it opens, and a warning says what start finds it open.** The scorer knows the first. The second is the
sweep's, which looks at the starts in its table and, to the minute, at the one that arrives as it opens and the one that
is through before it shuts, each judged like the rest. Whether the runner may take it is asked where the request is known
(`core/plan/opening.py`): a start outside the window, past a limit or out in a weather warning is said to be that, and not
offered. One in dangerous heat is offered only with those words, and one past the hours of the table with the words
that its heat was not looked at. No start is moved that the runner named.

**The hours on a flag are for saying when it opens, and not for softening it.** A weather warning kept from an earlier pass
is hard or soft by the hours it holds; a closure kept from one stays what it was (ADR 0092), hours or not.

**Nobody is asked again.** What an agency, a feed or a gauge said, or that it said nothing, is held for the pass.
Where each closure lies does not move with the clock, and is worked out once.

## What it costs

San Francisco, 40 km, nine starts, 53 records of closures: 20 ms a start for what is shut, where asking the closures
afresh was 200, and 60 ms for the dry gaps, which are asked for only in a window. In all 0.7 s of each pass.

## Consequences

* Cowell-Purisima now starts at 08:00. With a window that ends at 07:30 it starts at 06:00, says that every start finds the
  gate shut, and that 07:58 is outside the hours given.
* The recorded Kansas City plan `kc-say` moved. A park on it is shut until sunrise, and five of its thirteen starts are
  before that. No other did.
* A choice with a dry stretch past its hard limit at some hours is not the choice it was.

## What it leaves

* A trail notice with hours of its own, high wind and the hourly air are still not compared across starts.
* Candidates are half an hour apart. A window in which only ten minutes between two of them are clear is given another
  start, and the warning names the clear one.
* A waypoint of a shut gate on a watch still has no opening time.

## What would make us revisit it

A runner who would sooner climb a gate at six than run at eight. The order is one tuple.

## Addendum, 2026-12-27: a start is not said to be clear of a beach

A start that finds a gate open, or tidal ground clear, is said to. Of a beach nobody knows how far up the tide comes, so a
start is said to get there "away from high water" ([ADR 0156](0156-the-tide-is-asked-of-the-ground-the-line-is-on.md)).
