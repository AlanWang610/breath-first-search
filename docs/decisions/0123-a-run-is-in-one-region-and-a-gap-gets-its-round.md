# 0123 — A run is in one region, and a gap in the line gets its round

Status: **accepted**, 2026-12-25. Amends
[ADR 0067](0067-the-first-real-plan-and-a-loop-that-never-asked.md),
[ADR 0070](0070-one-way-into-a-plan-and-a-loop-that-moves-only-what-is-wrong.md) and
[ADR 0090](0090-a-long-plan-reads-the-map-it-is-on-and-stays-inside-its-clock.md).

## Context

A review of the merged line (results/20) found six faults of one kind: a rule that was right for the
first case it met and was read in the order things happened to come.

`stop:Harvard` was Felton St & Harvard St in San Francisco, because regions were searched by name and
`bayarea` comes first. After a Boston point it was Harvard, and before one it was San Francisco. A
supplied line with two gaps kept one: a lock that a round had left ended 5e-12 m into the gap, so the
gap was "locked", and the round asked about the road after it. The sheet said the router had no other
way. Four places with no way off closed ground could take all four rounds, and then nothing said that
a gap was never asked about.

## Decision

**A request is placed as a whole, and in one region** (`regions/placing.py`). The region holding most
of the request's points is taken: coordinates first, then stops, then place names, or the one named
with `--region`. The order they are given in does not count. Among regions that hold as many, whole
names beat parts of names. So `stop:Harvard` is Boston's by itself. `stop:Alewife` with
a point in San Jose is refused, and told that there is one in Boston.

**What is left is settled, and said.** Where whole names are left in several regions, the one with
the most stops of that name is taken; for a place name, the one the geocoder puts first; and then the
first by the region's name. The sheet says which was taken, and where the others are, with
coordinates to give instead. Of several stops of one name in the region the run takes the nearest to its
other points, once what the feeds know of them leaves them alike
([ADR 0146](0146-a-stop-is-the-one-that-serves-and-the-one-that-was-meant.md)). This record said that the
sheet names that stop. Until 2026-12-27 it did so only for a name in more than one region. It names every
one now. `--region` counts for the places in a sentence too. It is never a question (ADR 0067).

**A place name is asked for once more where the run is.** The geocoder lists five places for the whole
world. "Union Station" with a stop in Portland listed none in Portland. A name with nothing in the
region is looked up again inside that region's box.

**Two places on a line within 0.1 m of each other are one place.** Distances are sums, and differ in
their last bit. A way round that is joined where its coordinates are rounded differs by more: 3 cm in the
`kc-say` golden, whose second detour now leaves from the point its first one ends at. `LockedRange.holds` and `covers` are what compare a lock with a stretch or a point,
wherever locks are made, moved, released or read. A stretch that only touches a lock is not in it. The
figure is far below any point spacing and above any rounding. Messages give a lock in whole metres, so
an unlock that leaves less than 1 m of one leaves nothing.

**A gap is one step of the line, and is judged as one.** Check 3 names the segment with that step and
not the one after it. A gap is locked if a lock is on the gap, not if one is on the start of its
segment, and closing one of two in a segment counts as mending. It is remembered as a step one way, and forgotten once it is closed: the two points of a gap
are at another gap on the way home, and on the next lap. The runner's own lock on a gap is respected: no round is spent on it, and check 3 gives the
lock and says that unlocking it lets the gap be closed.

**A way across a gap is not turned down for a timetable.** ADR 0090 lets a way off closed ground pass
with no answer from a timetable. A line that nobody can follow is worse than one with a stop whose
calendar has not begun. This is for a gap (check 3) and not for a line off the network, which can be
followed: there a silent timetable still needs better ground, as in ADR 0090.

**A way across that only joins the way out to the way home is a turn.** With a gap at the far end of an
out-and-back, the router goes from one side to the other along the street the line is on, and the line went
on to the far pin and back for nothing. It now turns where it was left.

**Each kind of failure has a round**, inside the clock: a round is still not begun that could not be
scored in time, and the sheet says which gaps that left. Closed ground still goes first. When as many rounds are left as
there are kinds that have had none, the next of those has its turn. The rounds go from four to five,
which is how many checks fail on a place (2, 3, 5, 6 and 8). A gap that no round came to is listed
under "What was tried", with why.

**After an edit, a point is measured from the ways and not only from the router's match.** A match can
skip a way that the line is on. A point more than 15 m from the match is measured from the ways layer
where there is one. Ground the edit did not touch passes check 2 if it passed before, and only then: a
refresh used to clear a real failure by writing zero for every point.

**Every source a scorer records has a licence row**, and a test reads the calls in the code to hold it.
Two had none: a runner's place notes and the pacing model.

## What it costs

A repair may take one more round, inside the same clock. A place name that is not in the run's region
costs one more lookup, which is kept.

## Revisit when

A run is meant to cross from one built region into another. Its two ends are then in two regions, and
the second is refused, as the router would refuse it.
