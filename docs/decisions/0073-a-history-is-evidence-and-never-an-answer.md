# 0073 — A history is evidence for a fit, and never an answer

Status: **accepted**, 2026-12-24. Applies ADRs 0020, 0022 and 0051.

## Context

§7.1 fits the six routing parameters against *"the user's manual GPX edits … and the accepted-road
set from history"*. `pairs_from_history` could turn two lines into a pair and nothing found it
two lines. §6.2 also wants habits, sensitivities and inferred profile entries from the same upload.

ADR 0022 says a preference label is a person's. A run is a person's act, but it does not say what
they turned down, or that they knew there was another way.

## Decision

**`tune --history SOURCE --router URL` makes pairs, uses them for that fit, and forgets them.**
Each run is cut into 3 km stretches, skipping laps and out-and-backs. The router draws its own
line between the same two points. Where the run used clearly more of the runner's known roads,
that is a pair with the source `history`.

- **They are never written down.** No pair file, no ledger entry, no labeler. `tools/` has no way
  to ask for them.
- **They train and do not vote.** The held-out score and ADR 0051's gates count only pairs somebody
  answered. No amount of history gets a vector saved.

**What an upload writes to the profile is `inferred`, and only where the evidence goes.**
`ingest-history` prints what it found; `--save` writes it.

- A surface only from a lopsided mix (60% or more off pavement, or 5% or less) over 30 km, at
  weight 0.2.
- A grade limit only upward, to a kilometre held on two runs. A flat city is not a dislike of hills.
- Nothing over an entry the runner stated.
- A race the export marks as one, or named with `--race`, is left out of the curve. A run whose
  title only reads like a race is counted, and listed so the runner can say. Each caveat §6.2
  names is printed.
- Heart-rate drift slows only the distance past the longest recorded run. Inside it the pace itself
  was measured, and counting both would slow the runner twice.

## Consequences

The first question this can answer is whether a runner's history and their judged pairs agree; the
fit prints both counts.

A road run often because it is the only one near home looks like a favourite. The pair needs the
router to have drawn something else, which removes the case where there was nothing else, and not
the case where the runner never knew.

The Garmin export reader is written from descriptions of the archive and has not met a real one.
It says so when it runs.

**What would change this.** A runner's history and their own answers disagreeing over enough pairs
to measure: then the history is wrong about that runner, and belongs out of their fit.

## Addendum, 2026-12-25: remarks after a run (ADR 0095)

What a history infers keeps its say: it is a value in the profile, and it flags and routes. What is said
after a run is kept beside it, changes no value, and settles only a draw. A finish time from before the
last upload is not counted, since the history has that run already.
