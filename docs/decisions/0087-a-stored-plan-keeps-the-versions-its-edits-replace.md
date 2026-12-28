# 0087 — A stored plan keeps the versions its edits replace

Status: **accepted**, 2026-12-24.

## Context

Scope §10.3's plan list offers "`route_diff` between versions". There were no versions. A lock,
a reroute and a refresh each wrote over `plan.json`, and what the plan said before was gone.

## Decision

**`core/plan/versions.py::store_plan` is how a stored plan is overwritten.** It copies the
bytes it is about to replace to `plan.versions/0001.json` beside the plan, and then writes.
`plan`, `repair` and `metrics --write` go through it as well, since `--out` may name a directory
that already holds a plan. The current plan stays at its own path, because every reader opens `plan.json` and none of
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
* A lock is carried onto the new line by following it in order and direction. Looking for the
  nearest point put a lock on the way home of an out-and-back on the way out, and dropped it.
* After a splice every lock past the cut named the wrong ground, and the lock on the chosen
  stretch covered the length of the one it replaced.

**An edited line keeps the ways the router matched.** A re-score used to have none, and snapped
to whatever layer it could reach, so a refresh that changed nothing changed the traffic stress.
`core/plan/ways.py` keeps the stored match where the line has not moved and asks the router
again where it has. If the router cannot answer, the ground that did not move keeps its ways and
the coverage says the rest has none.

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

## Amendment, 2026-12-26: ages are worked out when asked

The manifest also held how old each source was and whether the graph was current, on the day of
the build, and the web panel and MCP `region_status` showed them as today's for ever after. Rows,
vintages, resolution and adapters are still read from it. The ages, the graph and the calendars'
warnings now come from `region_now`, which the web panel, MCP and `longrun region-status` share,
dated with the day they were asked. The build's own age and graph lines are not shown. With no
database the panel says the ages could not be read, and does not fall back on the build's.
