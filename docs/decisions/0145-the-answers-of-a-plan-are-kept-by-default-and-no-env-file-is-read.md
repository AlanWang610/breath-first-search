# 0145 — A plan's outside answers are kept by default, and no `.env` is read by itself

Status: **accepted**, 2026-12-27. Scope 4.4, 6.4. Amends
[ADR 0059](0059-tier-two-fails-a-route-only-along-a-drawn-line.md) for the three sources that are read live
only, and [ADR 0116](0116-offline-a-plan-reads-this-machines-map.md) for what `--offline` says.

## Context

Scope 4.4 asks for "external API results cached by `(tool, args hash, date)` in SQLite or Redis". They were,
if somebody named a place. With nothing named the cache was in memory: the same 5 km plan in Kansas City
made 39 calls each time, `--offline` straight after exited 5, and its advice, "with the same --cache",
was about an option nobody had used. Two MCP calls shared nothing.

`.env.example` said "Copy to .env", and nothing read a `.env`. Loaded as it stood, it would have sent the address
`you@example.com` to Nominatim and put the cache under whatever folder the command was started in.

## Decision

**With nothing named, answers are kept in `~/.longrun/cache/`, beside the profile.** `cache_path_from_env`
decides it for the command line, the API and the MCP tools. `--cache FILE` goes first, then `LONGRUN_CACHE_DIR`.
`none` for either keeps nothing. The skylines go beside it, as they did for a named cache (ADR 0005).

**The runner's own cache drops an answer 30 days after it was given**, when it is next opened online. Without
an end the file grows for good, and it is a list of the places somebody looked up. A file named with
`--cache` is never swept: it may be a recording.

**An answer that may not be kept is held for the run.** Mi Drive, NMRoads and Oklahoma's closure layer publish no
terms of use, and were said to be read live only while any named cache stored them. The source says so
(`fetch(kept=False)`, `kept: false` in the catalog), so no cache can keep one by mistake, a recording included.
A plan that used one cannot be made again offline, and says that. It is not made without: the closure on the
first sheet would be missing from the second (ADR 0116).

**A cache that cannot be used costs calls and not the plan.** Locked, damaged, full or not writable, it is given
up for the run at the first failure, and the plan says so once. The words leave out the path, which has the
runner's name in it and would be on a sheet they pass on. Files are made for their owner alone (0600).

**The program does not load a `.env`.** A run would depend on the folder it was started in, and a developer's keys
would reach the tests and change what a golden replays. `.env.example`, the README and every reason that names a
missing key say how to give one: `uv run --env-file .env longrun ...`, `UV_ENV_FILE`, an `export`, or an MCP
client's own `env` block. A copy of the file changes nothing until it is edited.

## How old an answer may be, now that the file lives

| Source | Kept under | Asked again |
|---|---|---|
| weather, air, tide predictions, closures, park alerts, city portals | the plan's day | after 3 h. Final once the day is over, if it was given on that day or later |
| NWS warnings | the plan's day | after 30 min |
| live transit | the minute | every minute, so never read again but by the same plan offline |
| NWS zone outlines, a portal's own date | the month, the week | after 3 h until that month or week begins, then once in it |
| place names, NWS grid cells, the list of tide gauges | no day | **after 30 days** (they were kept for good) |
| routes and matches | the graph's name | never: another graph is another question. With no name, always |
| map tiles, the 2021 LTE map, the canopy index | no day | when they are dropped |
| what a model read | the day, or the tile | when it is dropped: it was paid for, and carries its date |

Heights are read from files and no service is asked for them.

**A refresh asks for all of it again at once**, whatever its age, but for what is final or has no day: it is run to
be told of a closure since the plan, and with a cache by default it had answered from the plan's own. An answer from
before is still used, and named, where a service does not reply. An answer given by a clock that was ahead is not
fresh.

Two rules changed with it. *A forecast made before a day is not final once the day is over*: it was read as if
it were. *A feed or a sensor whose key is not set answers only from what is still fresh*: a key given with
`--env-file` one day and not the next would have brought back that day's closures, with nothing to say how old
they were.

## Not changed

Live transit, the text of a page (ADR 0063) and PurpleAir's readings (ADR 0075) are kept out of recordings that are
committed, since they may not be passed on. In a runner's own cache they are for the runner who asked, as those
decisions say.

## What would make us revisit

Michigan, New Mexico or Oklahoma publishing terms. A source whose terms limit how long an answer is kept to less
than 30 days.
