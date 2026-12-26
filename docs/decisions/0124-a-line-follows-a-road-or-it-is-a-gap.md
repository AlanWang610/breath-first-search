# 0124 — A line follows a road or it is a gap, and a jump is looked for in the line

Status: **accepted**, 2026-12-25. Amends
[ADR 0070](0070-one-way-into-a-plan-and-a-loop-that-moves-only-what-is-wrong.md) and
[ADR 0117](0117-what-a-runner-must-know-is-a-warning.md).

## Context

Two points in Kansas City, 511 m apart with 186 m of that inside buildings, were chosen into a plan. It
passed every check and no warning said anything. A supplied line gets points put in where two of its
own are far apart on a straight road (ADR 0070), and "on a road" was: each point put in is within 15 m
of some way. In a town that is so of many lines that follow none, because each point is near another
street. Check 2 asks the same, so it passed as well.

The warning that a chosen stretch jumps was text that the next edit took off, wherever on the line that
was. The jump stayed.

## Decision

**A gap is filled only where the straight line runs along one way, or ways that meet, from end to end**
(`geo.followed`). The ways are cut to a band around it, what is left is joined where it meets, and
one joined piece has to reach from one end to the other. A street that is only crossed is a short piece
joined to nothing.

**The band is 8 m to either side.** Measured in five cities (San Francisco, Boston, Kansas City,
Portland, Phoenix) against `osm.ways` and `overture.buildings`:

| within | 5,000 random lines of 150-500 m that pass | of those, over 15 m in buildings | thinned to its turns | the same, 5 m to the side | each point off by 3 m (sigma) | middle of a divided road |
|---|---|---|---|---|---|---|
| 15 m of any way (before) | 782 | 572 | 97-100% | 97-100% | 97-100% | 100% |
| 5 m | 14 | 2 | 97-100% | 26-45% | 82-87% | 14-53% |
| 6 m | 27 | 3 | 97-100% | 82-90% | 91-94% | 27-70% |
| **8 m** | 46 | 11 | 97-100% | 97-100% | 96-99% | 55-100% |
| 10 m | 78 | 29 | 97-100% | 97-100% | 97-100% | 74-100% |
| 15 m | 163 | 79 | 97-100% | 97-100% | 97-100% | 100% |

(Counted before the ends were given the same 8 m. As built it is 48 and 12.) "Thinned to its turns" is 150 lines a router drew, 426 km, of which only the corners were kept. Why 3% do not pass
in Boston was not looked into. A point every 300 m passes wherever the road is
within 5 m of straight between two of them. Where it bends more, the straight line leaves the road and
is a gap: with a router it is closed along the road. Of the 750 segments the fault was found with, 123
passed and 3 do; one of them has more than 15 m (25 m) in a building.

A gap that is not filled fails check 3, so the cost of a wrong "no" is a round with the router. The cost
of a wrong "yes" is a line nobody can follow, with nothing said.

**A line through buildings is a warning, whatever its points are** (`plan.buildings`). Check 2 looks at
points and check 3 at how far apart they are. A line with a point every 25 m straight through the blocks,
or one that hops 90 m from street to street, passes both. So the line itself is held against the ways, at
15 m since a watch wanders, and against the footprints: where no way runs along it for 60 m and more than
15 m of it is inside buildings, the plan says how much and where. It is asked of every line a router did
not draw: a supplied one, an edited one, a refreshed one, and by MCP's `gpx_verify`. Of random lines with
over 15 m in buildings that pass checks 2 and 3 it finds 54-75% (four of the cities); the rest run beside a street for most of
their way. Where a gap is in such a stretch, only the gap is left to check 3. Where there is no map of the ways or of
the buildings, the plan says that nobody looked. No line drawn on the ways is said to, 2 of 32 are with a watch's noise of 4 m (sigma), 10 of 32
with 6 m and 28 of 32 with 10 m. Those tracks do go through buildings, and the warning says that the watch may have been off.

It is no failed check: scope 7.9 says what the checks are, and a round would take a recorded track apart
for its noise. Against the live map some goldens are such lines: `bay-urban`, `kc-stateline`, `kc-reading` and
`synthetic-hazards`. Their expectations hold no warnings.

**The plan keeps where a chosen stretch jumps, and each pass looks whether the line still does**
(`Plan.loose`, `plan.jumps`). The jump is a straight run between two places. It is still there while the
line runs along half of it, whatever was edited elsewhere, and its metres are those the line now has. Where
the line comes by that place more than once, it is the pass nearest to where it last was. `repair` of a
stored plan takes the jumps over as every edit does. One goes when the line no longer makes it, when the
runner replaces that stretch, and when the run is along a street: then nothing is jumped, which is also how
a straight street mends one.

**An edit that begins or ends on a jump is measured against where the jump starts or ends** (2026-12-26,
review #145). It was measured against the straight run itself, on which the line has no ground: with the
new stretch 90 m from the next point of the line nothing was said, and what was left of an earlier one
was told to be replaced from past its own jump. The range a plan names now always holds every jump it
names. Checked with 5,500 random edits on a straight line, an out and back and a loop run three times:
of some 11,500 jumps the lines had, 993 went unsaid before and 2 do now, both on a line that turns back
on itself on the spot; 127 were outside the range named for them, and none is.

## What would make us revisit it

A map whose streets are more than 8 m off, or ways that do not meet where the street goes on. Or tracks
from a watch that are warned of so often that nobody reads it.
