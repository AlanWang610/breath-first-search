# 0140 — A line the runner brought goes by a point they add

Status: **accepted**, 2026-12-27. Does for a point to pass what
[ADR 0134](0134-a-supplied-line-is-taken-off-what-the-runner-asked-to-avoid.md) did for ground to avoid, with the
way there drawn as [ADR 0137](0137-a-long-dry-stretch-is-tried-past-water-near-it.md) draws one past water.
Replaces what ADR 0134 has check 11 say. Scope 6.1, 6.4, 7.8, 8.1, 10.2 and 10.3.

## Context

Scope 6.4 has pinned waypoints become via points, 7.8 has `pin_waypoint`, and 10.3 a drag that adds one. On a
line drawn here all three work: a redraw goes through them. On a line the runner brought, which 6.1 expects to be
the common case, a point could be added and nothing went by it. `edit via` then `repair plan.json` in Boston tried
nine stretches, none for the point, and check 11 failed by 368 m. `edit reroute` refuses such a plan, because it has
no start and end. The one way was to draw a second line by hand and put it in with `edit choose`.

## Decision

**The stretch nearest the point is replaced by one that goes by it, and the rest stays the runner's.** Drawing the
line anew between its ends would do it too, and would throw away what they brought.

* **Where the line is left.** Where it comes nearest the point, between the points before and after it in the
  request that the line does go by. On an out-and-back that says which of the two ways it is on. Points given to
  `repair` go in where each falls along the line, as `edit via` puts them.
* **How it is drawn.** Twice: from 250 m either side, which is there and back, and from 1500 m, or further for a
  point further off, which finds a street that goes by it. Of the two that may be taken, the best by its flags.
* **When.** Before any flag and after avoided ground, so that the way begins and ends off that. One round for each
  point, in their order. Up to half of the rounds are kept for points while there is avoided ground to leave.

**A point is a limit and not a price**, so whether to go is not weighed against comfort or safety. A way by it is
not taken when:

* it would move a stretch the runner locked. The line is then left at the end of the lock. A lock the loop made
  itself is no hindrance;
* every way there runs through an avoided area or street. A line drawn here opens a named street near a point on
  it. This one does not: the two are said to be against each other, and the runner says which goes;
* it takes the run off a distance that was asked for. With none asked for, there is no limit on its length, as there is
  none on a way off avoided ground. The 10 % that a run may grow without a target is what a *danger* may cost. The
  Boston point is 368 m off a run of 6.4 km and costs 12 %, so that limit would refuse most points on short runs;
* it fails a check the line passes, but for a crossing, or a scorer had no answer for it.

**What it brought is said**: the metres and each new hard flag, by name. New is by place: a danger that came
is not made up for by one of its kind that went. With such a flag it is a warning. Without one
it is a note, because the runner asked for the metres.

**Where the line cannot go by it, check 11 fails and says why**: none was found, the line is locked, the way
failed a named check, the distance, the rounds or the clock.

**An edit stores the point, and the next repair goes there.** `edit via`, the page's drag and its "Add a via", the
chat's "add a via at", MCP `pin_waypoint` and `edit_plan` do this, and each answer has the command with the plan's
path. The chat and `edit_plan` used to refuse. `repair` takes `--via`, and `via` on MCP. The API had no repair until
[ADR 0144](0144-a-line-the-runner-brought-is-repaired-where-it-is-stored.md), and there it goes by the points the plan has.

## Consequences

* The Boston case: 6.4 km to 7.1, 1.1 km of it new, check 11 passed, no new hard flag.
* No recorded plan has a point on a line that was brought, so none moved.
* Check 11 passes a point within 150 m, as it always has. That judges a line and is no reason to leave it: 112 m on
  the page is a drag to the next street. So a line further than 25 m from a point is taken nearer where a way comes
  at least 10 m nearer. Where none does, the line stays, the check passes, and a warning says how far off it is and why.
  Such a point is only gone to from 250 m either side of it, and not where the line there is locked. The wider
  way was often the shorter, and four of 28 short drags in Boston took one to two kilometres of the line with them
  (review #289).

## What would make us revisit it

A page or API that can repair a plan: a point dragged there should then be gone by at once. That is so since ADR
0144. Or a runner who puts a
point in the wrong place and has their line follow it: there is no command to take a point out of a plan.
