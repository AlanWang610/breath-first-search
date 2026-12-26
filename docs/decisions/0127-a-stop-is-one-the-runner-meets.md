# 0127 — A stop is one the runner meets, and a junction is one stop

Status: **accepted**, 2026-12-26. Scope 7.2, 8.3. Changes what `stop_density` counts and leaves its
threshold as it was.

## Context

A 15 km plan in San Francisco said 49 stops per km on its first kilometre, on Church Street. A runner
there meets five. The scorer counted every signal and level crossing the map has within 15 m of the line,
and OSM has a node for each approach's signal head, for each crosswalk, and for each place where a tram
track meets a street. Church and Market was twelve stops. Where the tram runs along beside the runner,
each side street it crosses was a gate for them to open.

The tolerance is 3 stops per km, and most of every city was past it. So `stop_density` had 122 of the
plan's 141 flags, and four of its nine tries at another way went to them. The pace model had its own rule for
one junction (40 m from node to node), so the sheet said "120 stops" and "30 signals and gates" of one
line, and even 30 had driveways' gates in it.

## Decision

**A node counts when it stops the runner.** It is on the line or on the way being followed there; or it is
a signal on a road the line crosses within 20 m, since the signal is as often mapped on the road's
approach as on the crossing. A level crossing counts where the line crosses the rails, and nowhere else.
So these are none of the runner's: a crosswalk over another arm of the junction, a signal on the road
beside a path, a gate across somebody's drive, a tram crossing on a side street. A road that goes over or
under the line is not crossed (ADR 0090).

**One junction is one stop.** Nodes up to 40 m from the one before are one, as in the pace model, and a
junction is not longer than 50 m. Without that end, four streets of central Portland, each with a light,
were one junction 104 m long.

**There is one count.** The pace model takes its stops from `stops_on_route` and no longer groups them.

**Where the way under the line is not known**, or there is no map of ways, being within 15 m is still
enough. That is what a stop was before, and nothing says otherwise there.

The tolerance stays 3 per km. It is stated in stops a runner makes, and that is what is counted now. The
page says "Junctions with a signal, and gates, you accept" where it said "Signals and stop signs": a stop
sign has never been counted.

## What it does

The lines of `tests/bench/lines` as handed in, and three plans. Those in the Ozarks have no stops.

| Line | km | Signals and gates | Per km | Worst km | Segments flagged |
|---|---|---|---|---|---|
| `bayarea-san-jose-every-25m` | 7.5 | 73+7 → 19+1 | 10.6 → 2.7 | 24 → 5 | 72 → 16 of 78 |
| `bayarea-san-jose` | 7.7 | 74+7 → 19+1 | 10.6 → 2.6 | 25 → 5 | 95 → 25 of 104 |
| `kcmetro-leawood-midtown` | 12.0 | 77+1 → 22+0 | 6.5 → 1.8 | 27 → 5 | 50 → 10 of 78 |
| `kcmetro-north-out-back` | 17.7 | 64+0 → 24+0 | 3.6 → 1.4 | 12 → 5 | 65 → 31 of 139 |
| `kcmetro-raytown-independence` | 11.6 | 26+7 → 11+3 | 2.9 → 1.2 | 11 → 3 | 19 → 0 of 70 |
| `ordinary-bayarea-golden-gate-park` | 5.3 | 3+1 → 1+0 | 0.8 → 0.2 | 3 → 1 | 0 → 0 of 44 |
| `ordinary-bayarea-oakland-berkeley` | 5.5 | 145+10 → 29+1 | 28.0 → 5.4 | 43 → 8 | 102 → 78 of 102 |
| `ordinary-boston-charles` | 4.8 | 54+4 → 10+1 | 12.2 → 2.3 | 30 → 6 | 53 → 32 of 73 |
| `ordinary-kcmetro-plaza-waldo` | 5.9 | 35+0 → 10+0 | 6.0 → 1.7 | 16 → 4 | 74 → 15 of 102 |
| `ordinary-pdxvan-springwater` | 5.0 | 37+8 → 7+0 | 9.0 → 1.4 | 24 → 3 | 64 → 0 of 77 |
| `ordinary-phoenix-canal` | 10.9 | 36+4 → 8+0 | 3.7 → 0.7 | 14 → 3 | 137 → 0 of 187 |
| `phoenix-camelback` | 10.7 | 120+13 → 24+0 | 12.4 → 2.2 | 67 → 8 | 65 → 34 of 97 |
| `phoenix-north` | 11.9 | 79+4 → 19+0 | 7.0 → 1.6 | 14 → 3 | 157 → 0 of 162 |
| `phoenix-tempe-out-back` | 12.7 | 128+22 → 30+0 | 11.8 → 2.4 | 46 → 8 | 120 → 42 of 147 |
| a plan in Kansas City | 28.0 | 40+23 → 14+2 | 2.3 → 0.6 | 15 → 3 | 114 → 0 of 347 |
| a plan in Portland | 18.5 | 123+27 → 27+2 | 8.1 → 1.6 | 27 → 6 | 194 → 31 of 242 |
| a plan in San Francisco | 15.2 | 88+32 → 16+4 | 7.9 → 1.3 | 49 → 5 | 122 → 70 of 257 |

Repaired again with the old count and the new, on one day and one set of graphs:

| Line | km | Line drawn | Hard places | Tries for stops | Rerouted |
|---|---|---|---|---|---|
| `bayarea-san-jose-every-25m` | 8.22 → 8.22 | the same | 2 → 2 | 4 → 3 | 1 → 1 |
| `bayarea-san-jose` | 8.32 → 8.32 | the same | 2 → 2 | 4 → 3 | 1 → 1 |
| `kcmetro-leawood-midtown` | 12.60 → 12.55 | another | 1 → 2 | 5 → 0 | 4 → 5 |
| `kcmetro-north-out-back` | 18.75 → 18.75 | the same | 4 → 4 | 0 → 0 | 4 → 4 |
| `kcmetro-raytown-independence` | 12.94 → 12.94 | the same | 1 → 1 | 2 → 0 | 2 → 2 |
| `ordinary-bayarea-golden-gate-park` | 5.33 → 5.33 | the same | 0 → 0 | 0 → 0 | 0 → 0 |
| `ordinary-bayarea-oakland-berkeley` | 5.53 → 5.94 | another | 0 → 0 | 2 → 2 | 0 → 2 |
| `ordinary-boston-charles` | 4.76 → 5.09 | another | 1 → 1 | 2 → 1 | 0 → 1 |
| `ordinary-kcmetro-plaza-waldo` | 6.25 → 6.28 | another | 0 → 0 | 3 → 0 | 1 → 1 |
| `ordinary-pdxvan-springwater` | 5.11 → 5.27 | another | 0 → 0 | 3 → 0 | 1 → 2 |
| `ordinary-phoenix-canal` | 11.93 → 11.84 | another | 0 → 0 | 3 → 0 | 2 → 2 |
| `phoenix-camelback` | 11.46 → 11.46 | the same | 6 → 6 | 0 → 0 | 5 → 5 |
| `phoenix-north` | 16.47 → 16.47 | the same | 7 → 7 | 0 → 0 | 5 → 5 |
| `phoenix-tempe-out-back` | 14.90 → 14.90 | the same | 6 → 6 | 0 → 0 | 5 → 5 |

The tries that went to stops go to other flags now. That was not always for the better:
`kcmetro-leawood-midtown` had two hard places where it had one. With the old count, a way round "too many
stops" between 2.6 and 4.6 km also left most of a road with LTS 4.

**Pieces of dangerous road near each other are asked about together, when none had a way round alone.** The
LTS 4 road there is three pieces, at 2.87 to 3.03, 3.50 to 3.60 and 3.71 to 4.62 km. Each was asked about
alone and "the router had no other", because the way round one comes back to the line where the way round the
next has to leave it. The try for stops had asked about all of it. Closed ground was already asked about
joined (ADR 0097); dangerous road never was. Now pieces that are up to 500 m apart are, once, after each has
been tried and before anything that is not a hard flag about safety. They are also when the scorer has had its
three misses, because three pieces with a useless way each are three misses. 500 m is twice as far as a way
round may begin from what it is for; at 200 m, the figure for closed ground, this one is not found. The line
then has no hard place left, for 313 m more: 12.7 km, from two places and 1036 m. (ADR 0128 now chooses
another way earlier on this line, and 50 m of a trunk road stay.) A dangerous crossing is not joined to
another. The two are not left by one way round for being near.

## What it costs

A lookup of the ways each node is on: 0.2 to 0.8 s for a line, read from the database with nothing held.

## What would make us revisit

A tolerance people set themselves and find too high or too low, now that the number is a real one. Weights
fitted to a person's labels before this (`longrun tune`) were fitted to the old count.
