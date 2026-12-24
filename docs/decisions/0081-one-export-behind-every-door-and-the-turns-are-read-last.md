# 0081 — One export behind every door, and the turns are read off the finished line

Status: **accepted**, M34, 2026-12-24.

## Context

Scope 9 lists what a plan sheet holds and scope 7.8 what an export carries. Checked clause by
clause against a real plan, a good deal of it was built and did not arrive:

* `Plan.cues` had a model, a parser, a sheet section and a course-point type, and nothing
  ever filled it. Every sheet said turns were "not requested" and named a flag that does not
  exist.
* A FIT and a TCX course carried no turns, no distance markers, and arrivals written as local
  time with a `Z` on the end, so a 07:00 start in California reached the watch as midnight.
* `Plan.warnings` was declared in M1, printed by both sheets and the UI, and written by nothing.
* What the loop tried on a segment, and the lines it passed over, were thrown away. Scope 9
  asks for both.
* The HTML sheet had its own copy of every section and had lost eight of them.

## Decision

**One function chooses a writer.** `core/export/formats.py::export_plan` is what `longrun
export`, the MCP `export` tool, the API's download and the files a plan leaves behind all
call. A second copy of the choice is how one door comes to leave the turns out.

**One reading of a plan.** `sheet_md.sections` returns the sheet as named sections of
markdown, and the HTML sheet converts them, except where a page can do better than a list.
The two formats cannot now disagree about a plan.

**The turns are read last.** `core/plan/cues.py::cues_for` matches the finished line to the
graph and asks for instructions, after the loop has stopped moving it. Asking on every route
call would have been free and wrong: the line a round is handed is a splice, and the turns of
the piece that was spliced in are not the turns of the whole. The match with instructions has
its own cache key, so no recording was invalidated.

**An attempt is a record of a round** (`Plan.attempts`): the stretch, the reason, the outcome,
and each line passed over with its points and what every scorer said of it against the line
that was kept. A later round moves the ground under it, so its stretch is carried by the
points it was about and not by its distances; when that ground is gone the record says so.

**A warning is what no flag can say.** `core/plan/warnings.py` writes two: roads whose
sidewalk OpenStreetMap does not record, with their length, and jurisdictions nobody asked. A
refresh writes its own, because a warning is about what was read.

**Markers are synthesised on export**, as ADR 0027 said they would be: every 5 km unless
`--markers` says `1mi`, `10km` or `none`, with the arrival at each.

**Budgets are recorded with their caps.** "7 external API calls" does not say whether that was
nearly all of them.

## Consequences

A plan's `plan.json` grows by the passed-over stretches: a few kilobytes a round. A golden's
digest does not read attempts, cues or warnings, so none moved.

`route_diff` compares point to line, so two drawings of one street are one line. With two
plans it also gives each scorer's change place by place; with a GPX on either side there are
no scores and it says so.

## Revisit when

A device is found that shows a course point's `Notes`: a turn's street name is cut to the
format's name length today and kept whole only there.
