# 0142 — A watch's places go to dangers, water and turns before bus stops

Status: **accepted**, 2026-12-27. Changes the order in
[ADR 0081](0081-one-export-behind-every-door-and-the-turns-are-read-last.md), "A course is chosen for the watch, not cut by
it". The rest of that section stands. Scope 7.8 and 9.

## Context

Scope 7.8 asks for a "FIT course file with course points (turns, water, markers) for Garmin turn-by-turn".
A watch shows 200. ADR 0081 put bailouts with water, ahead of every turn, and in a city there is a bus stop
every 300 m. The default file of a 103 km Boston loop had 97 bailouts and none of its 413 turns or 20
distance markers. Streams that "may be culverted" took 35 more places, because the point is a `hazard` and
no hazard gives way. `--parts auto` kept every bus stop, so it wrote eight files. "On a watch" printed 177
distances in one bullet.

## Decision

When everything does not fit, the places go in this order.

1. **Dangerous roads and crossings, fords somebody has tagged, warnings, railways and every other hazard
   but one; locked gates; signals to cross at.** All of them, even past the limit, as before.
2. **Water, then toilets and urgent care, one of a kind at a spot.** Three taps at a park's gate are one
   alert. A spot is 50 m of the line. The one kept is the one with nothing against it (hours nobody
   recorded, for customers, for children), and then the nearest. Water is thinned only when it does not fit
   by itself.
3. **Turns, complete up to a distance and then none.** That is ADR 0081's rule and its reason holds: a turn
   missing here and there is an alert nobody knows not to expect. A tenth of the room is held for distance
   markers, every second or every fifth of them, so the ones left are round.
4. **Bailouts, one every 3 km.**
5. **`possible_water_crossing`**, the one hazard that is a guess.
6. **Food and meeting points**, and then the other bus stops, if places are left.

**`--parts auto` is the fewest files that keep all of 1 to 4**: a bailout every 3 km and not every one. The
rest fills what room each part has.

**A list of distances longer than twelve is given by its first and last.** The sheet and the GPX have each.

One function chooses, so the FIT, the TCX, the sheet's "On a watch", the page and the MCP `export` changed
together.

## What it does

Kept of 200 in the one default file, before and after, on the same three plans:

| Line | Turns | Complete to | Markers | Water | Dangers, gates, signals | Bailouts | Possible culverts | Parts |
|---|---|---|---|---|---|---|---|---|
| Phoenix, 41.6 km | 28 then **164** of 278 | 1.4 then **19.7** km | 2 then **8** of 8 | 13 of 13, both | 9 of 9, both | 129 then 0 of 129 | 12 then 0 | 3 then **2** |
| Kansas City, 79.0 km | 90 then **154** of 262 | 26.1 then **45.6** km | 7 then **15** of 15 | 8 of 8, both | 16 of 16, both | 36 then 0 of 36 | 35 then 0 | 3 then **2** |
| Boston, 103.1 km | 0 then **129** of 413 | none then **25.5** km | 0 then **10** of 20 | 39, then 33 spots of 33 | 13 of 13, both | 97 then 0 of 274 | 35 then 0 | 8 then **3** |

## What it costs

**One file of a long run through a city has no bailout on it.** Its turns alone are more than the room, so
the fourth in the list gets nothing. The file's note and the sheet say "every bailout", the sheet has the
table of them with times, the GPX has every one, and the parts have one every 3 km. Holding a few places for
them, as for markers, would end the turns a few kilometres sooner. The scope names turns, water and markers.

## Revisit when

A runner who used one file on a long run says which they missed. Or when watches that show more than 200
are the common ones: `--course-points` already says otherwise.
