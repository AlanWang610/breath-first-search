# 0144 — A line the runner brought is repaired where it is stored

Status: **accepted**, 2026-12-27. Builds the step whose absence
[ADR 0140](0140-a-line-the-runner-brought-goes-by-a-point-they-add.md) named as its reason to be revisited.
Scope 6.1 and 10.3.

## Context

Scope 10.3 has a drag add a via point and a drawn area to avoid, and "each action re-runs only the affected
scorers". On a line drawn here a re-route follows either one. On a line the runner brought, which 6.1 expects to be
the common case, the page stored the point and nothing moved. Its button was off, and beside it was a shell command.
`longrun repair plan.json` and the MCP `repair` both did what was wanted.

## Decision

**`POST /api/plans/{id}/repair` is `longrun repair plan.json`, and changes the stored plan as `/reroute` does.** The
command, the MCP tool and the endpoint run one function, `planning.run_repair`. The page's button reads Repair where
it read Re-route, and a via or an area is followed by it, unless the box beside it is cleared.

**Each step refuses the other's plan and names the other.** A plan with a start and an end is re-routed. One without
is repaired, because drawing it again would replace the runner's line (ADR 0134). A plan drawn here and then repaired
from a shell still has its ends, so it is re-routed.

What becomes of the plan is what a re-route does to it:

* It keeps its id, so what was said after a run of it is still about it. `longrun repair --out` makes a new plan.
* The plan before it is kept as a version, and the sheet and the course beside it are written again. An export is of
  the new line.
* It keeps its locks, its limits, its preferences for one run and **its hour**. From a shell a start window is chosen in
  again. Here the runner sees an hour, and may have moved it there with the slider.
* Where no router answers, or the time ran out before what the plan already knows was asked again, the job fails
  and the plan is as it was. From a shell a line no router covers is scored as given, which on the page is Refresh.

Three things are not as in a re-route:

* **The preferences are today's**, under the plan's own for that run, and so is the vector. A re-route draws
  with the vector the line was drawn with (ADR 0051). A line nobody drew has none, and a repair is a new search.
  A plan repaired with `--neutral` does not say so, so `neutral` has to be asked for again.
* **What was tried is what this repair tried.** A re-route carries the stored tries, because it makes none.
* **There is no `only`.** Every scorer runs, because the ways past a stretch are told apart by all of them.

`minutes` is as for a plan (ADR 0131), and the page asks for it beside the button.

## Consequences

* In Boston, a line of 4.6 km with its first 900 m locked: a repair took 13 s, and one after an area was drawn
  over it 21 s. The lock stayed.
* A repair also goes on improving what is flagged, and may lengthen a run without a target by 10 % each time it is
  pressed, as the command does. The version before it is there to compare with.
* The chat stores a via for such a line, and on the page the repair follows it too. So it does a street to avoid
  (below).

### "Avoid Van Buren Street" is kept as a via is

The chat refused it at first, and gave two other ways to have it. Now the name is kept on the plan for
its next repair, by `longrun chat`, the page and MCP's `edit_plan` alike. The page follows it with the repair.

* **The line does not move, and the answer says so**, with how many metres of it are along the street and what moves
  it. A repair needs a router and may lengthen the run, so nobody gets one for having said a name. On the page the
  button that keeps the name is followed by the repair, unless check 13 passes the line as it is.
* **The name is looked up when it is stored**, on the plan's own map, as a re-route looks it up. One that is no street
  here is refused with the nearest names, and the plan is as it was.
* **The line is held to it at once.** Check 13 fails where the line is on the street. What an earlier check passed
  is no answer about a name that came later: an edit that reads no map leaves the check "not made" for a name without a
  note of its look-up on the plan.
* **A place is kept as its ground**, like an area drawn round it. By name a repair looks for a street. Given a park's
  name it moved nothing, and check 13 passed a line through the middle of it.
  So is one named to `repair --avoid-name`, to a new plan or to a tool, and one a stored plan still has by name:
  every line that is drawn or repaired turns it into its ground first (`with_places`).
  It goes on being called by its name, in the notes, the warnings and check 13, and `--forget avoid_names` takes it
  off with the names. A refresh draws nothing and leaves a name that an older plan has as it is.

## What would make us revisit it

A runner who drags a point and is surprised that another stretch moved as well. The repair would then need a way to
do only what was asked.
