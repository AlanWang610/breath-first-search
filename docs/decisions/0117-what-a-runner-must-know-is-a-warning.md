# 0117 — What a runner must know is a warning, and a misspelled street is read as the one it can only be

Status: **accepted**, 2026-12-25. Follows [ADR 0067](0067-the-first-real-plan-and-a-loop-that-never-asked.md).

## Context

`--avoid-name "Ward Parkwy" --set sun.hot=5 --total-budget 0:05` made a plan that ran along Ward
Parkway, ignored the preference and took four times the budget. The terminal said none of it and
exited 0. Two of the three were a phrase at the end of the sheet's manifest, and the web page, which
shows no manifest, had nothing.

`Manifest.degradation` was where everything went that no scorer measures: a photo nobody looked at,
and a street the runner named and did not get.

## Decision

**A note is a warning when the runner asked for something and did not get it, or when something they
rely on was not read.** `core.plan.warnings.runner_must_know` says which, in one place. The rest stay
notes. `build_plan` moves them, so the terminal, both sheets, the page, the API and MCP all have
them from `Plan.warnings`, and each is said once. The terminal prints every warning, not a chosen
few. The page has a panel for the notes that are left.

A note is text, on plans stored years apart, so a warning is known by its words. A mark on the note
itself would be lost when the plan is saved, and old plans would have none. What a mark would have
given is that nobody forgets to decide: `tests/unit/test_notes.py` reads every note out of the source
and fails for one that is on neither side. Going through them moved one: "stopped scoring after 9 of
23" was a note, and a plan that was looked at less has fewer flags, so it is a warning and names what
was not looked at.

**A stretch that does not reach the line is a warning,** wherever it was chosen. Only `longrun edit
choose` looked, so the map and a chat client could store a line with 3.5 km through houses. It says how
far and where, and which metres to replace. It stays until the line is edited again. A gap over 100 m
fails check 3 for as long as it is there.

**A failed check is a warning,** by what the check is for and where it failed. It comes after closed
ground and unread heat and before the rest.

**A name nothing here has is read as another only when it can be no other**: one street within one
letter of it (two, for a name of eight or more), alone in being that near. A number, a compass point
and the kind of street are never read as another: 63rd Street is not 62nd Street spelled wrong. The
plan is made without asking (ADR 0067) and says how the name was read. The request is stored with
the street's own name, so an edit later asks about the street that was closed. For any other name
the warning gives the three nearest.

**The exit code is about the command and not the line.** `plan` exits 0 when it made a plan, also
one that fails a check, as `repair`, `refresh` and `edit` do. A script that wants to stop on a
failed check reads `verify` in `plan.json`. The other codes are in the README.

## What would make us revisit it

A runner who is taken off a street they did not mean, because the one they did mean is not on the
map. Or a list of warnings so long that nobody reads it.
