# 0084 — Other ways past a stretch are found when asked, and only what an edit touched is re-scored

Status: **accepted**, scope §10.3, 2026-12-24.

## Context

Scope §10.3 asks for "click a flagged segment → choose an alternative (auto-locks)" and for
"each action re-runs only the affected scorers". Until now the first meant drawing the
alternative by hand, and the second was half true: every edit that re-scored at all re-ran
everything that reads the clock, whether or not the clock or the line had moved, and a new
start hour had no endpoint at all.

## Decision

**Alternatives are a search somebody asks for, not something a plan carries.**
`core.plan.alternatives` cuts the line at the pins either side of the stretch, asks the router
for up to five ways between them, splices each into the whole route and scores it there. The
result is options with a length delta and, per tier, a hard-flag delta and a severity delta -
always *option minus the line as it stands*. `better` is `score_candidate`'s own order, the
one arbitration uses (scope §8.4), so the page never ranks anything itself.

Scored inside the whole route rather than as a fragment, because heat, water gaps and
daylight at kilometre 20 depend on what came before: a detour that adds six minutes moves
every ETA after it, and a fragment's score would not say so.

**A comparison made with less than the plan had says so.** On a server whose store lacks the
plan's layers both lines flag nothing and come out equal, and "scores the same" would read as
a measurement. Sources the plan was scored with and this pass could not read are named beside
the options. Found by looking: the first screenshot of this page said it about three detours
that each add hard safety flags. A scorer that time ran out before, on either line, is left
out of both sides of the comparison and named, and an option compared without it is never
marked better.

**Only scorers that can flag are run for it** (`alternatives.NEVER_FLAG` lists the five that
cannot). A delta is a difference of flags, and the start-time sweep and the crew search took a
quarter of a 20 km pass to say nothing about one.

**They are kept beside the plan, never on it** (`plans/alternatives/{id}.json`). A verdict is
about a plan's exact bytes (ADR 0048), and looking at options is not an edit, so it must not
make a judged plan an unjudged one. The file carries a digest of the line it was found for,
the start it was scored at and a digest of the profile; once any of them has moved on the
server answers `found: null` with the reason. A delta scored for 05:00 beside a plan that now
starts at 14:00 is a number about somebody else's run. What the loop
itself tried and passed over is a different thing, is part of how the plan came about, and
does live on the plan (`Plan.attempts`).

**The capability is in core, then a tool, a command and an endpoint**, in that order:
`plan_alternatives` (MCP), `longrun edit alternatives` (writes `alternative-B.gpx` and prints
the `edit choose` that takes it), `POST /api/plans/{id}/alternatives`.

**`affected_scorers` answers "what did this edit touch?"** by comparing before with after:

| what moved | what runs again |
|---|---|
| nothing (a lock, a via, an area) | nothing: the stored plan comes back as it was |
| the hour or the date | what reads the clock (`rescore_set`), the rest carried |
| the line | everything: every scorer reads the ground |

The third row is not a shortcut. Measurements for untouched ground could be carried across a
moved line (ADR 0032 does it for `rescore`), but every scorer that reads arrival times is
wrong downstream of a detour, and those that do not are cheap next to the ones that do.
"Moved" is a tolerance of two metres, not equality: a line re-read from GPX is not
bit-identical and is not a different line.

**New ground is measured in the same pass.** `splice` keeps the heights of the ground it did
not touch, and a re-route has no such ground, so a line bent on the map came back with no
profile at all and every climb on it paced as flat - with the terrain model it was planned
with sitting beside it. An edited line's unmeasured points, and only those, are now read from
it. Where there is no model they stay unknown and the strip draws a break, as before.

**A re-score cut short is not written over a plan that knows more**
(`versions.store_rescored`, which every command, tool and endpoint that re-scores goes
through). The scorers the clock stopped would read as ground with nothing wrong, and the first
to go is the start-time sweep, so the slider would have nothing left to move the start back
with. The job fails, says what it did not get to, and the plan is as it was. For the same
reason a re-score has ten minutes and not the plan's three (`RESCORE_LATENCY_BUDGET_S`): an
answer thrown away at three minutes is worth less than one that takes four, and the stored
plan can be read meanwhile.

**A line that has not moved keeps its segments** while anything is carried on them. Snapping
it again can cut it elsewhere - another ways layer, or none - and each carried measurement
whose piece is gone goes with it.

`POST /api/plans/{id}/start` takes an hour and not a date. The slider sweeps one day, and
another date is another forecast - `longrun refresh --date` says what that costs.

## Consequences

- One search is a router call and up to five whole-route scorings. On kcmetro, on a loaded
  machine, 3.5 km with three options took about two minutes with a cold cache. The timing at
  20 km is in the task result for the review that asked (#37).
- A plan with a start *window* lost its fixed start time on being re-scored: writing both
  produced a stored plan the schema then refused to load. `rescore_plan` now writes one.
- The router honours "several ways" only between two points, which the two pins are. A
  stretch with a via inside it can therefore be offered a line that drops the via; the via
  is still in the request and a re-route puts it back.
