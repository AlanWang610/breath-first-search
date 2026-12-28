# 0138 — A tool refuses an argument it does not know

Status: **accepted**, 2026-12-27. Follows
[ADR 0117](0117-what-a-runner-must-know-is-a-warning.md). Scope 3.9, 6.4 and 10.2.

## Context

The command line, a request file and the API refuse a field they do not know. The MCP server did not:
`mcp` builds a model of each tool's arguments and drops the rest. A `plan` called with `arive_by: 09:05`
answered `checked: true`, and the plan had no time limit. `pacing_model` called with `start_time: 16:30`
answered for 07:00. The caller there is a model, which guesses names, and the runner it speaks for sees
neither the call nor what was dropped from it.

## Decision

**Refused by name, for every tool, in one place.** `tools/server.py` compares what was sent with the
tool's schema before the tool runs. The refusal is an error of the call, as a value of the wrong type is,
and not a `checked: false`: that says what a tool could not find out, and here it was never asked. It
gives the argument that was likely meant and lists the ones there are. Each schema says
`additionalProperties: false`, so a client that reads schemas knows before it calls. An unknown argument
that is null is refused too, as an empty key in a request file is.

**The hour keeps its two names.** It is `start_time` where `start` is a place (`plan`, `repair`) or
could be read as a distance (`edit_plan`), and `start` in the tools that measure a line. One name would
break every client that has the other, and in `plan` it would name two things. Taking both would put two
arguments for one hour in some thirty schemas. The refusal names the right one, whatever the spelling
says: `start_time` is spelled most like `start_m`.

**An argument that is known and would not be used is refused as well.** `edit_plan` took a date for every
operation and used it for `refresh`. It now says which operation reads what it was given. `edit choose`
and `edit reroute` take `--date` on the command line; in a chat that is a `refresh` after the edit, which
is one more call and leaves a version between the two. `distance_markers` on a stored plan, and a window
beside a start, are refused for the same reason.

**A proposal goes back as it came.** `read_reply` leaves out what is empty, and `edit_plan` takes the
`summary` it does not read, or this rule would have refused the planner's own words.

## What would make us revisit it

* `mcp` refusing unknown arguments itself. The names it should have been are still ours to give.
* A client that adds arguments of its own to every call. It would be refused everywhere.
