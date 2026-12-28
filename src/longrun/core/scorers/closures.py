"""Street and lane closures overlapping the route (scope 7.6, 7.10).

The first scorer whose data comes from an adapter rather than a layer, and the only one of
M4's three that can fail a route.
[ADR 0013](../../../../docs/decisions/0013-closures-may-hard-fail.md)
is why: a scorer emits hard flags exactly when §7.9 gives it a check, `check_6` exists and
reads hard flags only, so a flagless `closures` would make check 6 pass vacuously wherever
an adapter answered - which is worse than skipping, because it reports a verified pass that
verified nothing.

**Five gates stand between a work zone and a hard flag**, and each of them is here because
of something in real data. Maricopa County's live feed carries 115 work zones; most are lane
closures on highways no pedestrian is on, and one of them runs from 2024 to 2028. A naive
"any work zone in the corridor" rule would hard-flag almost every Phoenix route, which is
indistinguishable from flagging none.

The gate that does the most work is the second: **along the route, not across it.** You can
get across a work zone on a cross-street; you cannot get through four hundred metres of
closed sidewalk. Bearing agreement is what separates the two, and geometry is the only thing
that knows the difference.

**Coverage is per jurisdiction**, one entry each, all of `kind="closures"`. That is what
lets `check_6` tell a route where every jurisdiction answered from one where two of four
did - and it is the first use of `CoverageEntry.jurisdiction`, which has existed since M1.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from longrun.core.data.jurisdictions import route_jurisdictions, unqualified_reason
from longrun.core.geo.segments import DEFAULT_CORRIDOR_BUFFER_M
from longrun.core.geo.unmoved import joined, shared
from longrun.core.models.context import once_a_pass
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, SegmentMeasurement, Tier
from longrun.core.pacing.model import eta_at_distance
from longrun.core.scorers._alongside import along
from longrun.core.scorers._closed_road import Roads
from longrun.core.scorers._closure_said import Teller
from longrun.core.scorers._common import (
    ROUTE_SUMMARY_ID,
    RouteFrame,
    route_frame,
    segment_at,
    vertices,
)

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable, Sequence

    from longrun.core.data.features import RouteFeatures
    from longrun.core.geo.unmoved import Span
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.features import Feature, FeatureKind, FeatureSet
    from longrun.core.models.geometry import Route, Segment

#: Annotated as a `FeatureKind` rather than a bare `str` because it is both the scorer's
#: name and the adapter kind asked for - the two are deliberately the same word, and the
#: annotation is what stops them drifting apart silently.
name: FeatureKind = "closures"

#: ADR 0013 gate 5. Below this tier a closure is real information and not a reason to fail a
#: route: `MAX_EXTRACTION_CONFIDENCE` is 0.5, so a tier-4 extraction provably cannot clear
#: `HARD_FLAG_CONFIDENCE` and provably cannot fail a route. That is the point of both
#: numbers - a verification gate trippable by a model reading a PDF is worse than no gate.
MIN_HARD_FLAG_TIER = 2
HARD_FLAG_CONFIDENCE = 0.8

#: ADR 0013 gate 2. How close a closure has to be to count as being on the route at all.
CLOSURE_BUFFER_M = 20.0

#: ADR 0013 gate 2. How nearly parallel it has to run. A closure crossing the route at right
#: angles is a cross-street, and a runner walks around the end of it.
PARALLEL_BEARING_DEG = 30.0

#: ADR 0013 gate 4. Longer than this and a "closure" is a standing condition - stale, or a
#: permanent reconfiguration OSM has already absorbed - not an event worth rerouting around.
STANDING_CONDITION_DAYS = 180

#: WZDx `vehicle_impact` values, and the categories, that mean the way is actually shut.
IMPASSABLE_IMPACTS = frozenset({"all-lanes-closed", "all-lanes-closed-merge-left"})
IMPASSABLE_CATEGORIES = frozenset({"full-closure", "road-closure", "sidewalk-closed", "closure"})

#: How long after the projected finish works may begin, and before the start have ended, and still
#: be told of: runners are late, and works overrun.
LATE = timedelta(hours=2)
OVERRUN = timedelta(hours=1)

#: The code of a road shut along the line, while the runner is on it, that may not fail a route:
#: by the word of a portal or a page, or for longer than an event lasts.
CLOSED_ON_LINE = "closed_on_the_line"

#: Severity for a closure that does not clear all five gates. Scaled by confidence.
SOFT_SEVERITY = 0.5

#: How far a closure given as one point is told about (ADR 0059): the corridor the adapters
#: are asked for. The point is somewhere on a closed road whose length nobody published, so
#: past `CLOSURE_BUFFER_M * 3` it is no longer evidence about the route, only about the area.
POINT_REACH_M = DEFAULT_CORRIDOR_BUFFER_M

#: Severity for the closures one segment has only that much evidence of, scaled by confidence.
POINT_SEVERITY = 0.2

#: The lowest tier whose records may name a whole jurisdiction rather than a place in it: a
#: portal or a page says "all trails in the county are closed"; a structured feed with no
#: geometry is a fault in the feed (M18).
JURISDICTION_WIDE_MIN_TIER = 3


def runs_along(
    feature: Feature, frame: RouteFrame, roads: Roads | None = None
) -> tuple[tuple[Span, ...], float, float]:
    """ADR 0013 gate 2: does this closure lie along the route, or merely meet it?

    Returns `(stretches, nearest_offset_m, cum_dist_m)`: where the route goes along it, which is
    nowhere for a cross-street, how near it comes, and where the first of that is. A closure with a
    single coordinate has no direction, so it is placed and never along - a point cannot block a
    corridor lengthwise, and treating it as if it could is how a single reported incident
    would shut a route down. With `roads`, one on a motorway or on another level than the run is not
    along it either.
    """
    coords = vertices(feature.geometry)
    if not coords:
        return (), math.inf, 0.0
    cum_m, offset_m = frame.locate_geometry(feature.geometry)
    if len(coords) < 2 or offset_m > CLOSURE_BUFFER_M:
        return (), offset_m, cum_m
    stretches = along(frame, feature.geometry, CLOSURE_BUFFER_M, PARALLEL_BEARING_DEG, roads)
    return stretches, offset_m, stretches[0][0] if stretches else cum_m


def blocks_pedestrians(feature: Feature) -> bool:
    """ADR 0013 gate 1. `some-lanes-closed` is not a closed footway."""
    category = (feature.category or "").strip().lower()
    if category in IMPASSABLE_CATEGORIES:
        return True
    if category in IMPASSABLE_IMPACTS:
        return True
    return _shuts_a_footway(feature)


def _shuts_a_footway(feature: Feature) -> bool:
    """Whether a record says that people on foot are shut out, and not only cars.

    The adapter maps WZDx `vehicle_impact` onto `category`; prose is the fallback for feeds that
    describe a sidewalk closure without having a field for one.
    """
    if (feature.category or "").strip().lower() == "sidewalk-closed":
        return True
    detail = (feature.detail or "").lower()
    return "sidewalk clos" in detail or ("pedestrian" in detail and "clos" in detail)


def is_standing_condition(feature: Feature) -> bool:
    """ADR 0013 gate 4. Open-ended windows count as standing: a closure with no end date is
    a statement that nobody knows when it lifts, which is not an event."""
    if feature.start is None or feature.end is None:
        return True
    return (feature.end - feature.start) > timedelta(days=STANDING_CONDITION_DAYS)


def is_shut(feature: Feature, parallel: bool, when: datetime | None) -> bool:
    """The first three of ADR 0013's gates: what was published shuts the line to this run.

    `when` is the arrival as a naive **UTC** instant - the frame a feature's window is
    stored in (ADR 0046) - or `None` when it cannot be established, which does not excuse a
    closure: a runner whose arrival nobody can place may well meet it.
    """
    return blocks_pedestrians(feature) and parallel and (when is None or feature.active_at(when))


def is_hard(feature: Feature, parallel: bool, when: datetime | None) -> bool:
    """All five gates. The last two are whether such a record may fail a route: not one of a
    standing condition, nor one of a source below tier 2."""
    return (
        is_shut(feature, parallel, when)
        and not is_standing_condition(feature)
        and feature.tier <= MIN_HARD_FLAG_TIER
        and feature.confidence >= HARD_FLAG_CONFIDENCE
    )


def closures(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """Overlaps with active and planned closures, per jurisdiction crossed (scope 7.6)."""
    from longrun.core.data.features import route_features

    result = ScorerResult(name=name)
    scan = route_jurisdictions(route, ctx)

    # A park agency with no resolvable state is a jurisdiction this plan cannot safely match
    # an adapter to. Reported on every run rather than only when nothing resolved: the route
    # around it is fully covered, which is exactly what would make the gap invisible.
    unqualified = unqualified_reason(scan)
    if unqualified:
        result.coverage.append(
            CoverageEntry(source=name, kind=name, checked=False, reason=unqualified)
        )

    if not scan.answered:
        for reason in scan.reasons or ["jurisdictions could not be resolved"]:
            result.coverage.append(
                CoverageEntry(source=name, kind=name, checked=False, reason=reason)
            )
        return _summarise(result, segments, {}, jurisdictions=0)

    # Street closures are published by *DOTs*, which register against census boundaries. A
    # route that resolved its park agencies and not its boundaries has therefore established
    # almost nothing about closures, and must say so rather than let five park entries imply
    # the question was covered. This is the partial-resolution case, and it is the ordinary
    # one for any fixture frozen before M4 added `boundaries` to the frozen layer set.
    #
    # Park agencies publish closures too, and one that was never looked up was never asked: said
    # as well, or its "every trail is shut" goes for good because the park seems left behind.
    for looked_up, layer, who in (
        (scan.boundaries_checked, "boundaries", "state and county adapters"),
        (scan.parks_checked, "parks", "park agencies"),
    ):
        if looked_up:
            continue
        result.coverage.append(
            CoverageEntry(
                source=name,
                kind=name,
                checked=False,
                reason=next(
                    (r for r in scan.reasons if layer in r),
                    f"{layer} unavailable: {who} could not be looked up",
                ),
            )
        )

    if ctx.features is None:
        result.coverage.append(
            CoverageEntry(
                source=name,
                kind=name,
                checked=False,
                reason="no adapter registry configured for this plan",
            )
        )
        return _summarise(result, segments, {}, jurisdictions=len(scan.jurisdictions))

    clock = route_features(name, scan.jurisdictions, route, ctx)
    found: FeatureSet = clock.found
    result.coverage += found.coverage(name)

    frame = route_frame(route, ctx)
    # Where each lies does not move with the clock, and the sweep of start times asks every start.
    teller, placed = once_a_pass(
        ctx,
        route,
        ("closures", id(segments)),
        lambda: _placed(found.features, route, segments, frame, ctx),
    )
    counts: dict[str, dict[str, int]] = {}
    wide = 0
    points: dict[str, list[_Near]] = {}

    for feature, stretches, offset_m, cum_m in placed:
        if not vertices(feature.geometry):
            # A record about a whole jurisdiction ("every trail in the county is closed
            # through the 30th"). It was dropped here as off-route, which made a portal's or
            # a page's answer count as checked while saying nothing (M18).
            if _note_jurisdiction_wide(feature, clock, etas, result, teller):
                wide += 1
            continue
        beside = offset_m > CLOSURE_BUFFER_M * 3
        if beside and not (_is_shut_point(feature) and offset_m <= POINT_REACH_M):
            continue  # not on this route at all; the adapter answered about a polygon
        near_the_run = _by_the_run(feature, clock, etas)
        if near_the_run is None:
            continue
        if met := _met_while_shut(feature, stretches, route, etas, clock):
            stretches, cum_m = met, met[0][0]
        arrival = _eta_for(route, etas, cum_m)
        when = clock.to_utc(arrival) if arrival is not None else None
        segment = segment_at(segments, cum_m)
        segment_id = segment.id if segment is not None else ROUTE_SUMMARY_ID
        if beside:
            if when is None or feature.active_at(when):
                ground = frame.ground(feature.geometry, POINT_REACH_M, cum_m)
                points.setdefault(segment_id, []).append((offset_m, feature, ground))
            continue
        shut, hard = (gates(feature, bool(stretches), when) for gates in (is_shut, is_hard))
        if shut and not hard:
            held = counts.setdefault(segment_id, {})
            held[CLOSED_ON_LINE] = held.get(CLOSED_ON_LINE, 0) + 1
            flag = _shut_flag(segment_id, feature, teller, offset_m, stretches, when)
            result.flags.append(flag)
            continue

        counts.setdefault(segment_id, {})
        code = "closed_to_pedestrians" if hard else "closure_nearby"
        counts[segment_id][code] = counts[segment_id].get(code, 0) + 1
        # The ground this is about, so that an edit round it takes it off and one beside it
        # does not: the works themselves, or as far as they are near enough to be flagged.
        near = CLOSURE_BUFFER_M if offset_m <= CLOSURE_BUFFER_M else CLOSURE_BUFFER_M * 3
        ground = stretches if hard else frame.ground(feature.geometry, near, cum_m)
        told = teller.said(feature) + near_the_run
        holds = teller.hours(feature) if hard else None
        result.flags.append(_flag(segment_id, feature, hard, offset_m, ground, told, holds))

    result.flags += [_point_flag(segment_id, near, teller) for segment_id, near in points.items()]
    return _summarise(
        result,
        segments,
        counts,
        jurisdictions=len(scan.jurisdictions),
        wide=wide,
        points=sum(len(near) for near in points.values()),
    )


def _placed(
    features: Sequence[Feature],
    route: Route,
    segments: list[Segment],
    frame: RouteFrame,
    ctx: ScorerContext,
) -> tuple[Teller, list[_Placed]]:
    """Every record as it was meant, with what `runs_along` says of it, and who says what it is."""
    teller, roads = Teller(route, frame, ctx), Roads(route, frame, segments, ctx)
    out: list[_Placed] = []
    for feature in map(teller.whole_day, features):
        # The map is asked what road it is only where that settles something: a lane is no matter to
        # a runner, and a footway that is said to be shut is shut, whatever road it goes beside.
        by_map = blocks_pedestrians(feature) and not _shuts_a_footway(feature)
        out.append((feature, *runs_along(feature, frame, roads if by_map else None)))
    return teller, out


def _is_shut_point(feature: Feature) -> bool:
    """A road said to be closed, and placed by a single coordinate."""
    return len(vertices(feature.geometry)) == 1 and blocks_pedestrians(feature)


#: How a note on a closure given as a point goes on, after what is closed.
ONE_POINT = " (given as one point"

#: How a note on several points ends.
_MORE = re.compile(r"; \d+ more like it near here\)$")

#: A record, where the route goes along it, how near it comes and where the first of that is.
_Placed = tuple["Feature", "tuple[Span, ...]", float, float]

#: How far off a point closure is, the record, and the ground within reach of it.
_Near = tuple[float, "Feature", "tuple[Span, ...]"]


def _point_flag(segment_id: str, near: list[_Near], teller: Teller) -> Flag:
    """One soft note for the closures a segment has a point near and no more.

    Michigan, New Mexico and Oklahoma give a closed highway as one coordinate. A route that
    crosses that highway 300 m further on used to be told nothing, under a coverage line
    that said the state had been checked. What can be said is what is known: something is
    closed nearby, and how far it runs was not given. One note a segment, because a city's
    permits put a dozen of these beside a downtown block.
    """
    near = sorted(near, key=lambda entry: entry[0])
    offset_m, feature, _ = near[0]
    return Flag(
        scorer=name,
        segment_id=segment_id,
        kind=FlagKind.SOFT,
        tier=Tier.COMFORT,
        severity=round(POINT_SEVERITY * max(f.confidence for _, f, _ in near), 3),
        reason_code="closure_point_nearby",
        detail=of_several(
            f"{teller.said(feature)}{ONE_POINT}, "
            f"{offset_m:.0f} m from the route, tier {feature.tier}; how far the closure runs is "
            "not stated, so it may or may not reach the route)",
            len(near),
        ),
        # Of several records, it stays until every feed that gave one has answered, on whatever is
        # left of the ground near any of them.
        ground_m=tuple(joined([span for *_, ground in near for span in ground])),
        sources=tuple(dict.fromkeys(name for _, f, _ in near for name in f.sources)),
        about="+".join(sorted(f.identity for _, f, _ in near)),
    )


def of_several(detail: str, count: int) -> str:
    """A note on the nearest of some points, saying how many there are."""
    said = _MORE.sub(")", detail)
    return f"{said[:-1]}; {count - 1} more like it near here)" if count > 1 else said


def _note_jurisdiction_wide(
    feature: Feature,
    clock: RouteFeatures,
    etas: list[datetime] | None,
    result: ScorerResult,
    teller: Teller,
) -> bool:
    """A soft, route-level note for a closure that names a jurisdiction and no place in it.

    **Never hard, by construction:** it is a SOFT flag on no segment, so check 6 - which
    reads hard flags - cannot see it, whatever the record's tier or confidence. ADR 0013's
    gates already forbid it in practice, since only tier 3 and 4 sources publish records
    like this, and both sit below `MIN_HARD_FLAG_TIER`. A tier-1 or 2 record with no
    geometry is a feed fault rather than a statement about a jurisdiction, and is dropped
    as before.

    Kept only if its window meets the run - a county-wide closure that ended last week is
    not a note about this morning - and kept when the clock cannot tell.
    """
    if feature.tier < JURISDICTION_WIDE_MIN_TIER:
        return False
    near_the_run = _by_the_run(feature, clock, etas)
    if near_the_run is None:
        return False
    detail = feature.detail or feature.category or "closure"
    if when := teller.dates(feature):
        detail = f"{detail.rstrip('.')}, {when}"
    detail += near_the_run
    result.flags.append(
        Flag(
            scorer=name,
            segment_id=ROUTE_SUMMARY_ID,
            kind=FlagKind.SOFT,
            tier=Tier.COMFORT,
            severity=round(SOFT_SEVERITY * feature.confidence, 3),
            reason_code="closure_jurisdiction_wide",
            detail=f"{detail} (all of {feature.jurisdiction or 'a jurisdiction crossed'}, "
            f"tier {feature.tier})",
            sources=feature.sources,
            about=feature.identity,
        )
    )
    return True


def _by_the_run(feature: Feature, clock: RouteFeatures, etas: list[datetime] | None) -> str | None:
    """What to add of when this is, or `None` where it is no matter to this run.

    Two Phoenix feeds still publish works of September 2024 on Mill Avenue, and a run in
    December 2026 was flagged for each of them. Runners are late, though, and works overrun: one
    that begins or ended close by is told of, with how close.
    """
    if not etas:
        return ""  # with no clock to read it by, it cannot be left out
    start, finish = clock.to_utc(etas[0]), clock.to_utc(etas[-1])
    if start is None or finish is None:
        return ""
    if feature.end is not None and feature.end < start:
        apart = start - feature.end
        near, at, said = apart <= OVERRUN, etas[0] - apart, "ends {} min before the start"
    elif feature.start is not None and feature.start > finish:
        apart = feature.start - finish
        near, at, said = apart <= LATE, etas[-1] + apart, "begins {} min after the finish"
    else:
        return ""
    if not near:
        return None
    return f" - {said.format(max(1, round(apart / timedelta(minutes=1))))}, at {at:%H:%M}"


def _eta_for(route: Route, etas: list[datetime] | None, cum_m: float) -> datetime | None:
    """ADR 0013 gate 3: the arrival time *at the closure*, not the route's date.

    A closure lifting at noon does not block a runner who reaches it at 14:00, and a route
    scored by its start date alone cannot tell the difference. Read at the closure's own
    distance: this used to index the per-point ETAs by segment number (M18).
    """
    return eta_at_distance(route, etas, cum_m) if etas else None


def _met_while_shut(
    feature: Feature,
    stretches: tuple[Span, ...],
    route: Route,
    etas: list[datetime] | None,
    clock: RouteFeatures,
) -> tuple[Span, ...]:
    """What of the stretches along a closure is run while it is shut.

    A street can be gone along twice, before it opens and after, and it can shut and open again
    while the runner is on one long stretch of it. All of them, where nobody can say when.
    """

    def utc(cum_m: float) -> datetime | None:
        at = _eta_for(route, etas, cum_m)
        return clock.to_utc(at) if at is not None else None

    def first(a: float, b: float, reached: Callable[[datetime], bool]) -> float:
        """The first place from a to b where it is so, to a metre. It is so at b."""
        while b - a > 1.0:
            half = (a + b) / 2
            a, b = (a, half) if (t := utc(half)) is None or reached(t) else (half, b)
        return b

    start, end = feature.start, feature.end
    met: list[Span] = []
    for a, b in stretches:
        begins, ends = utc(a), utc(b)
        if begins is None or ends is None:
            met.append((a, b))
            continue
        if (start is not None and ends < start) or (end is not None and begins > end):
            continue
        since = a if start is None or begins >= start else first(a, b, lambda t: t >= start)
        until = b if end is None or ends <= end else first(a, b, lambda t: t > end)
        met.append((since, max(since, until)))
    return tuple(met)


def _flag(
    segment_id: str,
    feature: Feature,
    hard: bool,
    offset_m: float,
    ground: tuple[Span, ...],
    detail: str,
    holds: tuple[datetime | None, datetime | None] | None = None,
) -> Flag:
    where = f"{offset_m:.0f} m from the route"
    if hard:
        return Flag(
            scorer=name,
            segment_id=segment_id,
            kind=FlagKind.HARD,
            tier=Tier.SAFETY,
            severity=1.0,
            reason_code="closed_to_pedestrians",
            detail=f"{detail} ({where}, tier {feature.tier})",
            ground_m=ground,
            holds=holds,
            sources=feature.sources,
            about=feature.identity,
        )
    return Flag(
        scorer=name,
        segment_id=segment_id,
        kind=FlagKind.SOFT,
        tier=Tier.COMFORT,
        # Confidence scales severity, which is the only channel it has: `arbitrate` reads
        # neither `Flag.confidence` (there is none) nor the coverage entry.
        severity=round(SOFT_SEVERITY * feature.confidence, 3),
        reason_code="closure_nearby",
        detail=f"{detail} ({where}, tier {feature.tier})",
        ground_m=ground,
        sources=feature.sources,
        about=feature.identity,
    )


def _shut_flag(
    segment_id: str,
    feature: Feature,
    teller: Teller,
    offset_m: float,
    ground: tuple[Span, ...],
    when: datetime | None,
) -> Flag:
    """A road shut along the line by a record that may not fail a route (gates 4 and 5).

    Soft, so it fails nothing, and with a code of its own, because check 6 may not pass over it
    and the runner has to be told (ADR 0013, third addendum).
    """
    return Flag(
        scorer=name,
        segment_id=segment_id,
        kind=FlagKind.SOFT,
        tier=Tier.COMFORT,
        severity=round(SOFT_SEVERITY * feature.confidence, 3),
        reason_code=CLOSED_ON_LINE,
        detail=f"{teller.said(feature)}{_shut_for(feature, when)} "
        f"({offset_m:.0f} m from the route, tier {feature.tier})",
        ground_m=ground,
        holds=teller.hours(feature),
        sources=feature.sources,
        about=feature.identity,
    )


def _shut_for(feature: Feature, when: datetime | None) -> str:
    """How old it is when the runner gets there, for one shut a year is often open by then."""
    days = (when - feature.start).days if when and feature.start else 0
    return f", shut {days} day{'' if days == 1 else 's'} by then" if days > 0 else ""


def closed_on_line(results: Sequence[ScorerResult]) -> list[str]:
    """Every such closure a plan has, in the order it is met: where, what, when, and by whose word.

    Two sources that say the same of the same ground are one closure. Two closures that say the
    same of different ground are two, and where each is tells them apart.
    """
    found: list[tuple[str, list[Span], list[str]]] = []
    for flag in (flag for result in results if result.name == name for flag in result.flags):
        if flag.reason_code != CLOSED_ON_LINE:
            continue
        # How far off and which tier are for the list of flags.
        said = (flag.detail or "a closure").rpartition(" (")[0] or flag.detail or ""
        ground = list(flag.ground_m)
        same = next((f for f in found if f[0] == said and shared(f[1], ground)), None)
        if same is None:
            found.append((said, ground, list(flag.sources)))
        else:
            same[1].extend(ground)
            same[2].extend(each for each in flag.sources if each not in same[2])
    placed = sorted((min((a for a, _ in ground), default=0.0), s, by) for s, ground, by in found)
    return [
        f"km {at / 1000:.1f}, {said}, by {' and '.join(by) or 'a source not recorded'}"
        for at, said, by in placed
    ]


def _summarise(
    result: ScorerResult,
    segments: list[Segment],
    counts: dict[str, dict[str, int]],
    jurisdictions: int,
    wide: int = 0,
    points: int = 0,
) -> ScorerResult:
    total = 0
    for segment in segments:
        found = counts.get(segment.id, {})
        total += sum(found.values())
        result.measurements.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values={"closures": sum(found.values()), **found},
                confidence=1.0,
            )
        )
    # Only jurisdiction-scoped entries count toward the tally, because the same list also
    # carries statements *about* the scan - boundaries unavailable, no registry configured,
    # a park agency that could not be placed. Counting those made the three numbers fail to
    # add up, which is the loudest possible sign that a count is measuring the wrong thing.
    answered = sum(1 for c in result.coverage if c.checked and c.jurisdiction)
    values: dict[str, float | int | str | bool | None] = {
        "closures": total,
        "jurisdictions_crossed": jurisdictions,
        "jurisdictions_answered": answered,
        "jurisdictions_unanswered": sum(
            1 for c in result.coverage if not c.checked and c.jurisdiction
        ),
    }
    if wide:
        # Present only when there is one, so no plan that met none gains a key - the "no key
        # versus zero" rule `expectation.py` states, and the reason no golden moved.
        values["jurisdiction_wide_closures"] = wide
    if points:
        values["closure_points_nearby"] = points
    result.measurements.append(
        SegmentMeasurement(segment_id=ROUTE_SUMMARY_ID, values=values, confidence=1.0)
    )
    return result


score = closures

__all__ = [
    "CLOSED_ON_LINE",
    "CLOSURE_BUFFER_M",
    "HARD_FLAG_CONFIDENCE",
    "MIN_HARD_FLAG_TIER",
    "PARALLEL_BEARING_DEG",
    "POINT_REACH_M",
    "STANDING_CONDITION_DAYS",
    "blocks_pedestrians",
    "closed_on_line",
    "closures",
    "is_hard",
    "is_shut",
    "is_standing_condition",
    "name",
    "runs_along",
    "score",
]
