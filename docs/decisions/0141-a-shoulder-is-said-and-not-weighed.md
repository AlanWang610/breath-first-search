# 0141 — A shoulder is said and not weighed

Status: **accepted**, 2026-12-27. Follows
[ADR 0132](0132-a-weight-is-how-much-a-flag-counts-between-two-lines.md) on what a flag counts for. Scope 7.2, 8.4
and 12.

## Context

Scope 7.2 asks `surface_profile` for "flags for sustained shoulder running on crowned roads". The flag of
that name was raised where a road has no sidewalk *and no shoulder*, which is running in the lane. A road
with a shoulder and no sidewalk, the one the scope means, had `on_shoulder: false` and no flag. A kilometre
of the shoulder of Bedford Road (MA 225, 40 mph) said nothing.

## Decision

**Two flags, each in its own words.** `sustained_shoulder_running` is for a road with a shoulder and no
sidewalk. The one there was stays, as `sustained_roadway_running`: same rule, same severity, same words.
Both are soft, in comfort, from 300 m on, one for each run of it, as before.

**Every road for cars is crowned.** OSM has no tag for it. A road is built higher in the middle so that
water runs off, and its shoulder slopes at least as much. Paths, tracks and streets for people on foot are not
in this. The flag says what it does to a runner: one foot lands lower than the other.

**Unknown is unknown.** Both the sidewalk and the shoulder have to be tagged. "No shoulder" on one side says
nothing of the other, and on both sides it is none: it was read as a shoulder. `cycleway=shoulder` says there is
one, unless the shoulder's own tag says there is not. Where the sidewalk is mapped
as a way of its own, nothing says whether the runner is on it, so `on_shoulder` is unknown there.

**It is said and not weighed.** The flag is listed like any other, at half the severity the same length in
the lane has. In a comparison it counts for nothing (`SAID_ONLY` in `core/plan/weighting.py`), and no try
goes to getting round it. Comfort is decided by any flag fewer, however mild, so a low severity would not
have been enough: the count alone would have picked the line. The traffic beside a shoulder is in
`segment_hostility` already. And the tag is there on few roads, so a line would have lost to another for
being on a road somebody had surveyed.

**Comfort, although it is about the body.** The physiological tier is heat and water, which stop a run. A
tier above comfort would have a shoulder outweigh stops, shade and surface together, and no flag there may
count for less than it does.

## What it changes

No line of the ten goldens moved, and no flag. One hash did, `boston-winter`: a stretch of Memorial Drive with
`shoulder=no` was measured as `on_shoulder: true`, and is `false`.

A plan stored before this has the lane's flag under the shoulder's name, with the lane's words. It is
right again when the plan is next scored.

## What would make us look again

A runner's own entry for shoulders, which would give the flag a weight to answer to. Or a survey of cross
slope, which would say which roads are steep enough to matter.
