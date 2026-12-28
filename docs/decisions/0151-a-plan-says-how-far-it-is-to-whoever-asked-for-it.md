# 0151 — A plan says how far it is to whoever asked for it

Status: **accepted**, 2026-12-27. Follows [ADR 0016](0016-jobs-are-threads-not-asyncio.md) on where a plan runs.
Scope 4.4 and 10.3.

## Context

Scope 4.4 has plans "run as async jobs with progress events", and 10.3 an API over "the same jobs the CLI and MCP
server use". The API has the jobs. The MCP `plan` sent no progress: a call of 30 s, or of ten minutes with `minutes`,
was silent to its end, and a client that gives up on a silent call lost the answer. `jobs/` said that all three
surfaces share it, and only the API does. On every surface the longest part, the improving, said nothing.

## Decision

**What is shared is `planning.run_plan` and its lines, not the job runner.** A job is for a page, which cannot hold one
request open for minutes. A shell and an MCP client are waiting already. Around a call that waits, a job would add a
second thread, a store and a poll, and nothing a runner sees.

**The loop says each try as it begins**, with its kilometres and what it is for, and that it scores the first line. It
is one hook, `plan_route(report=...)`. So the terminal, the API's events and MCP have the same lines.

**The MCP tools send each line as progress**, and still return them as `log`. `tools.base.reporting` does it from the
tool's own thread. The tools stay synchronous: tier 4 reads a page with a call that fails inside a running loop.

**Nobody who listens can stop a plan or slow it.** A client that gave no token is sent nothing. One that hung up, or that
takes more than a second over a line, is told no more of that call. The plan is finished and written to `out_dir`.

There is no total. How many tries a plan makes depends on what each finds and on the clock, so a percentage would be made up.

## Consequences

* Phoenix, 3.7 km, `minutes=1`, over `longrun serve`: eight lines in 22 s. The longest silence was the first pass, 14 s.
* A client that closed the connection after the third line, and one that cancelled the call, each left a whole plan on disk.
* The first pass is one line, and then silence for as long as it takes, which is longer for a longer run.

## What would make us revisit it

A client that times out during that first pass. Each scorer would then say its name.
