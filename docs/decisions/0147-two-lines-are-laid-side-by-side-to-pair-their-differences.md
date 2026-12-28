# 0147 — Two lines are laid side by side to pair their differences

Status: **accepted**, 2026-12-27. Scope 7.8, `route_diff`.

## Context

A difference is a stretch of one line and the stretch of the other that stands in for it. The two ends of
each were looked for one at a time, on the other line, near where the difference before had left off. On a
20 km Boston loop with one stretch drawn again that gave "3.46-4.05 km (+3245 m)", where the loop as a
whole was 35 m shorter. Two things were wrong.

* Whether a point is on the other line, and where along it, were two functions with two scales. A point
  24.9996 m away was on the line for one and nowhere for the other, and a place that was not found was
  taken to be the start or the finish.
* On an out-and-back with another way home, the way out still covers the old way home, so only the second
  line shows the difference. The end of it was looked for near its beginning, and both ends of the old way
  home are at the turn or beside it: +4555 m, where it is +599 m.

A loop run the other way had each of its differences paired with nothing, twice.

## Decision

**One thing measures.** `_Line` says how far a point is from a line and where along it that is. A point
that is on the line has a place on it, however little it is within the 25 m.

**The two lines are laid side by side, in the order they are run, so that the most metres are run
together.** Points both lines pass, about every 50 m and at each end of a difference, are paired with each
place the other line passes them, and the best order through those pairs is found. What is between is the
difference. So the stretches are in order on both lines and none is used twice, and each begins and ends
where the lines are near each other. Only a difference that runs to the start or the finish of a line ends
there.

**The other way round is tried where less than half of the shared ground is run together.** If it is better
by more than a twentieth, the second line is said to be "run the other way", and its stretches are then in
that order. An out-and-back is itself the other way round, and stays as it is.

**Ground both run and not together is not a difference of its own.** A lap more, or one loop of two turned
round, has no place where the lines part. The summary says so, and "on the rest of the line" says how many
metres it is. Where such a lap touches a difference, it is part of that one.

`RouteDiff.spans` is what it was: the stretches of the first line that are off the second. The check of the
locks, the lengths and the review page read those.

## What would make us revisit it

A line with thousands of differences, where the search, which grows with the square of the points it pairs,
would be slow. On 20 km with eight of them a comparison takes less time than before, because distances are
now read from an index of the line's edges.
