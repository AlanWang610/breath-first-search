# 0130 — No run goes by boat

Status: **accepted**, 2026-12-26. Amends [ADR 0001](0001-graphhopper-lts-encoded-value.md) and
[ADR 0021](0021-the-shipped-custom-model-is-neutral.md): a neutral request now has one rule in it.

## Context

GraphHopper's foot profile takes a ferry. A run from Long Wharf to East Boston was 1.8 km, and 0.9 km
of it was the harbour, paced as running at the time of whatever boat there might be. The plan passed
check 5, because `osm.ways` holds no ferries and the scorer that reads it saw nothing. The turn list
said "sign 9". Boston, San Francisco and Portland all have ferries that foot passengers use.

## Decision

**Every request on foot says that a ferry has no priority** (`graphhopper.NO_FERRY`:
`road_environment == FERRY`, times 0). A crew's car may still take one.

* *With the request and not in the router's configuration.* GraphHopper refuses to start on a graph
  imported under another profile ("Profiles do not match"), so a rule in the configuration means
  importing all six regions again. All six graphs have the attribute already.
* *Not in the key of a recorded answer* (`cached._as_keyed`). It is on every request, so it tells no
  two apart, and in the key it would orphan every cassette. An answer kept from before the rule may go
  by boat, which the next paragraph is for.

**A line that has a ferry in its turn list is one not to run.** It says so before its distance, with
the kilometres and the ferry's name, and check 5 fails. That is for a line drawn before this rule, and
read from the plan, so one that is stored already says it as well.

An island with no bridge now has no route: "no pedestrian route for (…) -> (…)", as scope 6.4 asks.

## Measured

On Boston's router: Long Wharf to East Boston 9.95 km by road, no ferry; Long Wharf to Georges Island no
route. A GPX over the East Boston ferry, repaired, was given a line of 10.3 km on land.

## What it does not do

A supplied line that is only scored (`--score-only`) has no turn list, so nothing calls its ferry by
name. Check 2 fails on it, because the water is not beside a way.

## What would make us revisit it

Somebody who wants a run with a ferry in it. That is two runs with a wait between them, and nothing here
could time it.
