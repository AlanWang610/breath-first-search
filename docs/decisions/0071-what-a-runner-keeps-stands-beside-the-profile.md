# 0071 — What a runner keeps stands beside the profile, and only softens what is soft

Status: **accepted**, 2026-12-24

## Context

Scope §6.2 wants the roads a history used *"as a prior, not a constraint"*. §7.8 names
`place_notes`, *"stored as `stated`"* and feeding hostility. §6.3 says safety floors *"can be
raised by the user but not lowered by inference"*. None of the three had anywhere to live: the
accepted set was computed, printed and dropped, `place_notes` answered that it did not exist, and
the floors were constants.

They are not preferences. A profile entry is one value and one weight per axis, and these are a
list of roads, a list of places and a set of limits.

## Decision

**Three files beside `profile.yaml`: `floors.yaml`, `place_notes.yaml`, `accepted_roads.yaml`.**
`core/preferences/standing.py` reads and writes them, `runtime.open_context` loads them, and
scorers read `ctx.standing`. With no files a plan is exactly what it was.

- **A floor is compared with the shipped one, whenever it is read.** A looser value is refused by
  name, on writing and on loading, so editing the file by hand is not a way round it. A runner may
  take back a stricter limit they set themselves. NaN and infinity are refused too: every
  comparison with NaN is false, so it would have passed as "not looser" and switched the flag off.
- **The files follow `--profile`, and floors only tighten.** A plan drawn with another profile
  reads the notes and roads beside that one. Its floors are the stricter of that profile's and the
  runner's own, limit by limit, so naming a file is not a way round a floor either.
- **A golden reads none of it.** `plan` and `repair` take `--no-standing`, and the goldens and the
  gesture seed pass it.
- **No prior reaches a hard flag.** A road run twice or more weighs a soft traffic flag at half,
  and so does a `good` note. LTS 4 stays hard on a road somebody has run fifty times. The LTS
  measurement does not move either: a road is no calmer for being liked.
- **An `avoid` note is a flag of its own, in the runner's words.** It is soft. It steers through
  the loop, which reroutes round flags, and closes nothing.
- **Twice, not once.** One run down a road may have been a wrong turn.

## Consequences

`longrun notes`, `longrun profile floor` and the MCP `place_notes` write these. `ingest-history
--save` writes the accepted roads and nothing about where a run started or ended: 500 m is
trimmed from each end first (§6.2).

A note about a way outlives a rebuild only while OSM keeps the way id. A note about an area does
not have that problem, and the CLI takes either.

**What would change this.** Notes or roads shared between runners, which would need an owner and
a reason to trust them.
