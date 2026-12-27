# 0148 — Files are found from any folder, and said when they are not

Status: **accepted**, 2026-12-27. Follows [ADR 0026](0026-one-router-per-region.md),
[ADR 0089](0089-a-regions-terrain-and-canopy-are-staged-locally.md) and
[ADR 0090](0090-a-long-plan-reads-the-map-it-is-on-and-stays-inside-its-clock.md). Scope 3.6, 3.9 and 10.2.

## Context

Everything a plan reads from disk was a path relative to the folder the program was started in. At a shell
that is the top of the repository. A chat client starts an MCP server in a folder of its own choosing,
often `/`. Started there:

* a route in Boston was sent to the Bay Area's router, which refused it, with no word of a missing file;
* a plan in San Francisco was drawn, with no legality, stress, crossings, water or transit, and its sheet
  said "no built region contains this route". That was false: no region file had been read;
* `LONGRUN_DATA_DIR`, which README gave as the answer, moved neither the region files nor the terrain.

The command line and the API did the same.

## Decision

**One place decides, `core/data/where.py`, for every door.** The region files, the data folder and the
staged terrain are each found by the first of these that is so:

1. the folder an option names (`--fixtures`, for the layers);
2. the one its variable names: `LONGRUN_REGIONS_DIR` (new), `LONGRUN_FIXTURES` and then
   `LONGRUN_DATA_DIR`, `LONGRUN_TERRAIN_DIR` and then `terrain` in `LONGRUN_DATA_DIR`;
3. the one in the folder it was started in, if that holds any;
4. the one in the checkout the installed package lies in, if there is one and it does.

With none, it is the path of before, and nothing is there.

**A variable is taken at its word.** A folder it names that is empty is not made up for from the checkout.
Whoever set it would be told nothing, and would read a plan made from other files.

**A folder has to hold something of ours to be taken.** `/data` is there on many servers, this one among
them, and a server started in `/` would have stopped looking at it.

**What is written does not move.** Finding the checkout is for reading. Kept as they were:

| Written | Where |
|---|---|
| A plan, `--out`, `out_dir`, a tool's `destination` | where the caller says; a relative one under the folder it is started in |
| The API's plans | `--plans`, else `plans` under the folder it is started in |
| `region-init`, `build-region`, `region-config`, `router-jar`, `router-import`, `router-serve` | beside the spec they are given, and `deploy/` and `data/` under the folder they are started in, which they also read. `LONGRUN_REGIONS_DIR` and `LONGRUN_DATA_DIR` do not move them. From another folder the router commands say to go to the top of the repository |
| Staged terrain | `LONGRUN_TERRAIN_DIR`, else `data/terrain` under that folder |
| `freeze-fixture`, `record-forecasts`, `pages discover` | their own options and defaults |

So with `LONGRUN_DATA_DIR` set to another folder a build stages where it always did and a plan reads the
other. The rest of a build has never gone by that variable, and half of one in each place would be worse.
`LONGRUN_TERRAIN_DIR` moves both.

**What was looked for and not found is said, with the folder and the variable.** A plan's warnings, a
refused route, a tool's reason, `region-status`, a stop asked for by name and `/api/health` all take the
sentence from `where.no_regions` or `where.no_terrain`. "No built region contains this route" is said only
when a region was read. The sentence is put on a refusal as it is handed out and after it is kept for
`--offline`, because it is about the folder of today and not about the route.

`LONGRUN_FIXTURES` was read by the server and the API alone, and is now read by the commands too: one
folder under two doors is what this is for.

## Not done

The labels', goldens' and preference pairs' folders under `tests/`, and `data/pages/candidates.yaml`, are
still relative. They are the repository's own working files, read and written by whoever works in it.

## What would make us revisit it

* A wheel that is given to people with no checkout. It has no region files to find, and would need them
  inside the package or a folder in the home directory.
