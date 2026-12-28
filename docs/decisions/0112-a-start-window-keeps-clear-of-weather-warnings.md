# 0112 — A start window keeps clear of weather warnings

Status: **accepted**, 2026-12-25. Follows [ADR 0069](0069-the-planner-takes-an-hour-from-the-window-and-says-why.md).

## Context

With a window of 06:00 to 12:00 and a flood warning from 11:00 to 14:00, the planner chose 12:00 for
its sun and warmth. Check 12 then failed, and the flag said to pick another day.

## Decision

**The hours under a warning are set aside before any are compared.** One is chosen only when every
start in the window is under one, and then the reason says so. This comes before a time limit too:
scope 8.4 has both in the safety tier, and a late finish is not a flood.

The hours are those the plan flags. So a warning at another hour of the window is a note on the
sheet even when it falls on the next day, as it does in a window over midnight.

**The advice is "pick another hour, another day or another place"** where a run as long as this one
fits in the same day before the warning begins or after it ends. Otherwise it is still "another day
or another place". It is said of each warning alone: two that leave no hour between them each say it.

The planner does not ask (ADR 0067).
