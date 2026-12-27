# 0149 — A lock or a pin is written to the plan, whichever file it is given

Status: **accepted**, 2026-12-27. Follows [ADR 0092](0092-what-could-not-be-checked-again-is-kept-and-dated.md) and
[ADR 0138](0138-a-tool-refuses-an-argument-it-does-not-know.md). Scope 4.4, 6.4, 7.8, 10.1 and 10.2.

## Context

`plan` and `repair` leave two files in a folder, `plan.json` and `scratchpad.json`, and as tools they return
both paths. `lock_segment` and `pin_waypoint` called their argument `scratchpad_path`, so a chat client gave
them the scratchpad. They wrote the lock or the point there and answered success. Nothing reads that file
again: every edit, repair, refresh and export reads `plan.json`. The next reroute drew over the locked
stretch and past the point, and nobody was told.

The other tools refused the scratchpad with "id: Field required", and `plan_versions` listed it as a plan.

## Decision

**`plan.json` is the stored plan, and an edit goes to it.** Given a scratchpad, the two tools do what they
were asked to the `plan.json` beside it, the way they do it to a plan: refused past the finish, the version
before kept, the sheet and the course written again. `written` in the answer names the file.

**Only where the two are one plan's.** The plan's `id` has to be the scratchpad's `plan_id`. At a
shell, a repair that only scores writes no scratchpad and leaves the one that was there, which is then
another plan's. There, and where no `plan.json` is, the tool refuses and says what to give.

**Nothing is copied from the scratchpad.** It is the loop's record of the run that made the plan. No edit
writes it, so after a reroute it holds the line of before.

**The argument is `plan_path`.** `scratchpad_path` is still taken by these two, and no schema lists it.

**Every other tool says what the file is and names the plan beside it**, from one place in
`tools/server.py`. They do not go on to use that plan. A lock is lost if nothing is done; a question asked
of the wrong file is only asked again, and the client learns which file is the plan.

**A sheet belongs to the `plan.json` it is beside.** ADR 0092 had an edit write it again for a plan of that
name alone. `refresh` and `edit choose` and `reroute` with `--out` also wrote one beside a plan under any
other name, over the sheet of the plan that was there. They go by the same rule now.

**Where an answer is to go is looked at before the work** (`core/plan/whole.py`, `unwritable`). `--out` for a
plan may be a folder that is there, and means the `plan.json` in it, as for `plan` and `repair`. An export
has no one name in a folder, so it is refused.

## Consequences

* A lock or a pin lost to a scratchpad before this is still in that file, and is not looked for. It has to be
  asked for again.
* `--out NAME`, where nothing is called that yet, is still a file for `refresh` and `edit`, and a folder for
  `plan` and `repair`.
* The command line refuses a scratchpad too, with the validation error it had. No command hands its path out.
