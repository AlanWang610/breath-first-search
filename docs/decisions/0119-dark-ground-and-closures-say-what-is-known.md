# 0119 — Dark ground and closures say what is known of them, and what is not

Status: **accepted**, 2026-12-25. Follows [ADR 0013](0013-closures-may-hard-fail.md).

## Context

A 13 km loop in Phoenix at 19:00 said "of which 0.00 km is on ways tagged unlit". That was true, and
12.9 km had no tag. A sheet in Kansas said "- Closed, Bridge Construction (0 m from the route,
tier 1)" with no road and no dates. The dates are in the feed. The road was blank because the record
is the detour, described in the words of the works it goes round: the street was open.

## Decision

**Dark ground is said in three parts**: lit, unlit, and where the map does not say. Where the last is
50 m or more there is a warning like the one about sidewalks. It is still no flag:
an untagged way has said nothing.

**A closure says its road, how far off it is, and its dates.** The road is the feed's own where it
gives one. Otherwise it is the street the works run along on the map, and the words "by the map" say
so. The dates are on the clock of the place in the season they fall in, so works from 1 July do not
begin on 30 June. A feed that gives no dates is said to give none, and one with no end "no end given".
One from a midnight to the same midnight is for that day: Phoenix's two feeds write a one-day closure so,
and a run on the very morning was told nothing, since it was over as it began.
Prose read from a page has its dates in its words already. A detour is called one, with the road it
goes round.

**On the sheet, flags of one kind on segments in a row are one line** with the worst of them, so five
lines are five places. A crossing, a closure and a runner's note are each about one place and are
never joined. Two records of one closure with the same words are one line. Stretches of one round that
overlap and had no other way are one line too.

## What would make us revisit it

A map that puts the wrong name beside works on parallel roads.
