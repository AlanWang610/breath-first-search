# 0087 — A stored plan keeps the versions its edits replace

Status: **accepted**, 2026-12-24.

## Context

Scope §10.3's plan list offers "`route_diff` between versions". There were no versions. A lock,
a reroute and a refresh each wrote over `plan.json`, and what the plan said before was gone.

## Decision

**`core/plan/versions.py::store_plan` is how a stored plan is overwritten.** It copies the
bytes it is about to replace to `plan.versions/0001.json` beside the plan, and then writes.
The current plan stays at its own path, because every reader opens `plan.json` and none of
them should have to know that history exists.

* **Bytes that would not change are not a version.** An unlock that released nothing leaves the
  history alone.
* **Twenty are kept.** A 100 km plan is megabytes, and an evening of locks writes one a click.
* **The old bytes are copied, not re-dumped**, so a verdict keyed on them (ADR 0048) still
  names a file somebody can open.
* **The directory ends in `.versions`**, so neither of the plan list's globs can take an old
  version for a plan. No id reaches it over HTTP: a version is a number under a plan's id
  (ADR 0036).

**One orchestration edits a stored plan.** `agent/edits.py` holds what `cli/edit.py` and
`api/app.py` had each written out, and every surface calls it. Writing it once found three
defects, all fixed there:

* A reroute dropped `avoid_names`. The areas they had become were on the loop's scratchpad and
  never on the plan, so "avoid Ward Parkway" was forgotten the first time anything else was
  edited.
* A redraw ignored locks. It now passes through a locked stretch, pinned every 250 m.
* After a splice every lock past the cut named the wrong ground, and the lock on the chosen
  stretch covered the length of the one it replaced.

**Region status is read from the build manifest, not counted.** `regions/status.py` turns what
`build-region` recorded into layers with rows, vintage and resolution, and adapters with
jurisdictions covered. A live count would take seconds and could disagree with the record. The
report is prose in the manifest and is parsed; a line that does not parse is shown as a note
rather than dropped.

## Consequences

* `longrun versions` prints paths that `longrun diff` takes; `plan_versions` does the same for
  MCP.
* Deleting `plan.versions/` loses history and nothing else.
* A plan made before this has one version until something edits it, and the panel says so.
