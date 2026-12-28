# 0086 — A message is read into proposals, and a button does them

Status: **accepted**, 2026-12-24. Answers ADR 0044, which had left the chat pane unbuilt.

## Context

Scope §10.2 wants a runner's reply — "use B for segment 14", "avoid Foothill Expressway", "I
don't mind sun when it's cool" — to become a lock, a constraint or a confirmed profile entry.
§10.3 wants that next to the map, wired to the same agent. ADR 0044 declined it with two
objections: there was no agent to be the same as, and a conversational call site had no meter.

Both have an answer now, and neither needed an MCP session in the browser.

## Decision

**The same agent is the same functions.** `agent/chat.py::read_message` reads a message and
`agent/chat.py::apply` does one proposal through `agent/edits.py`, the orchestration the map's
buttons call. The web pane, `longrun chat` and the MCP tools `read_reply` and `edit_plan` are
three callers of those two functions. Nothing is a second agent, so nothing can disagree with
the plan: the plan on disk is the only state, and each message reads it again.

**Reading changes nothing.** A message returns an answer and a list of `Proposal`s. A proposal
carries everything needed to do it, the alternative's own points included, and a sentence that
says what it will do. It happens when it comes back: `POST /api/plans/{id}/actions` for a
plan. There is no endpoint that reads and acts. A proposal that names a stretch also names
the line it was measured on, and is refused if that line has been redrawn since.

**A preference is saved by its own button and nothing else.** `actions` refuses one. It goes to
`PUT /api/profile/{key}`, as the preference panel's edits do; at the shell `--yes` does not
cover it and `--save` does; over MCP `edit_plan` refuses it
and `profile_set` saves nothing without `confirmed=true`. All of them end in `state_entry`, which refuses a safety floor (§6.3).

**The exact forms are read first, and need no model.** A small grammar covers lock, unlock,
use B, avoid, via, reroute, refresh, set, and "I don't mind / like / hate". ADR 0015 asks each
call site for a deterministic answer; this one's is the grammar, and past it a sentence saying
no model is configured and listing what can be read. A compound sentence is not half-read:
"avoid Ward Parkway and lock segment 3" goes to the model or is declined.

**What the model returns is names and numbers.** It gets the plan's facts and answers with
operations such as `{lock, segment 14}`. The same resolvers the grammar uses turn them into
proposals, so a segment that does not exist is refused in the same words either way.

**The meter is per message.** ADR 0044 asked for a ceiling that could be defended. One message
may spend two calls (`MODEL_CALLS_PER_MESSAGE`): one to read it, one to turn a statement into a
profile entry through the call site §6.3 already had. A session costs at most twice what the
runner typed, and a message the grammar reads costs nothing.

**A preference proposal carries only what was said.** "I love the sun when it is cool" is
`{"cool": 1.0}` and no more, so a second proposal on the sun, read before the first was saved,
does not put the first one back. A unit the axis does not have is refused by name: "2 gallons"
is not 2 ml.

**"Avoid" is three different things.** A stretch of the plan ("avoid segment 14", "avoid this")
is a line that leaves the whole of it. Hills, the sun and the dark have an axis, so they are a
preference. Only what is left is looked up as a place, and a kind of ground with no name in it
("avoid busy roads") is not: a geocoder would find a road called that, somewhere.

**"B" is what the runner can see.** The lines the map last drew for that stretch, else the ones
the plan recorded and the sheet prints, else the router's, lettered as `longrun edit
alternatives` letters them. A router that cannot be asked is said to be that, and
not reported as a stretch with no other line.

## Consequences

* A sixth model call site exists, outside a plan's budget and inside its own. No plan's cost
  changed.
* There is no streaming and no session. History is the client's last six turns, sent with the
  message, so a restart loses nothing the server had.
* A preference saved here changes no plan on the page: a plan keeps the profile it was scored
  with. The panel says which axes differ and offers to score the plan again
  (`longrun refresh --saved-profile`). *Amended 2026-12-25: saving still changes no plan, but
  the next refresh does.* A refresh by any door scores against the profile, floors and place notes
  as they stand, re-runs what a changed one reaches, and says so; an override the request made
  still holds. `--saved-profile` re-runs every scorer and is no longer needed for that.
* Not checked: the model's half against a live model. It is tested with pydantic-ai's
  `FunctionModel`, since no key is configured here and no billed call may be made.

## Amendment, 2026-12-26

A proposal to use a line gives its score differences beside its length, since the length alone
is no reason to take it. "2B" is a line the planner passed over, lettered as on the sheet and the
map. A question about water answers with the longest gap and what is to be carried, also when
nothing passed a threshold.
