# 0118 — A lock is kept before a point, and the plan says by how much it misses

Status: **accepted**, 2026-12-25.

## Context

Kansas City, 28 December: a lock on 200 to 600 m, then a via point on another street, then
`edit reroute`. The router went to the point. The locked stretch was put back over the way there, so
the line was the one there had been, and the command said "same line", 8 checks passed. The line
passes the point at 645 m. Check 11 looks for that, but a line that had not moved was handed back
with its old report.

## Decision

**The checks that read the request are made again whenever the request changes** (7, 9 and 11), also
when nothing moved and before any redraw. They read no source, so it costs nothing. An `edit via`
now says at once that the line does not go there yet.

**The lock wins.** It is ground the runner said to keep, and the point can still be had by
unlocking. The plan warns "Not both could be kept", names the point, how far the line passes from
it and where, and says what to do. A point is said to be lost to a lock when the line is 25 m
further from it than the router's own was. The warning goes when that lock is released or the point
is dropped, also where another lock is left.

A lock lost to ground closed since is a warning as well, and was only a line on the terminal.

What an `unlock` leaves of a lock is dropped when it is under a metre. A lock moves to the line's own
metres at every redraw, so "200 to 600" left a lock from 600.0 to 600.0.

## What would make us revisit it

Runners who add a point and expect the lock to give way, because the point is newer.
