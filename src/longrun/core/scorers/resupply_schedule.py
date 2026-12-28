"""What is actually open when you get there, in minutes (scope 7.5, 8.3).

`services_along` measures distance to the next water. This measures the thing a runner can
act on: **minutes**, at the hour they will arrive, counting only what is open then. A
fountain 400 m ahead and a café 400 m ahead are the same distance and not the same fact at
06:30.

Three deliberate choices.

**Unparseable opening hours are unknown, never closed.** OSM `opening_hours` is a small
language with a long tail — `Mo-Fr 07:00-19:00; Sa 08:00-17:00; PH off`, seasonal rules,
sunset-relative times. `_hours` reads most of it (M18) and returns `None` for the rest, and
a `None` counts as *available* while lowering confidence. Treating an unrecognised string as
closed would manufacture dry gaps out of syntax nobody here speaks.

**A place with no hours on the map counts, and is not called open** (ADR 0153). Reading absence
as closure is the same scope 12 mistake in a different coat: no tap has hours, and a rule that
wanted them would make one dry gap of every run. But a shop nobody has written the hours of is
shut at three in the morning like the one next to it, so each such place says that its hours are
not on the map, how many there are is counted, and food has a second figure that leaves them out.

**Thresholds scale down with heat.** Scope §8.3 says the dry-gap limits "both scale down
with WBGT" and does not say by how much. The choice here: no scaling at or below the 26 °C
soft threshold, halved at the 30 °C hard floor, linear between. Stated rather than tuned,
so that when it is wrong it is wrong somewhere legible. Each gap is scaled by the heat met
**during that gap** (ADR 0074): a hot last hour does not make a cool first one drier.

**A tap says its season too.** One that is on in `spring;summer;autumn` is shut in January, and
one that says only that it is seasonal is shut from November to March. A private one is not a
service at all (`services.category_of`).

A gap past its limit says where the nearest open place *off* the line is (ADR 0137). `off_the_line`
finds it, and is what the planner chooses from when it tries a way past water.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, NamedTuple

from longrun.core.data.file_store import LayerNotFound
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.geometry import LatLon
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.profile import Provenance
from longrun.core.models.waypoint import PlanWaypoint, WaypointKind
from longrun.core.preferences.floors import WBGT_HARD_C
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.scorers.base import record_coverage, unavailable
from longrun.core.scorers.crossings import NODES_LAYER
from longrun.core.scorers.heat import WBGT_SOFT_C
from longrun.core.scorers.services import (
    DEFAULT_BUFFER_M,
    MEDICAL_REACH_M,
    Service,
    find_services,
    for_customers,
    hours_said,
    no_hours,
    open_when,
    sun_over,
)

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Mapping
    from typing import Any

    from longrun.core.geo.unmoved import Span
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route, Segment

name = "resupply_schedule"

#: Thresholds are halved by the time WBGT reaches the hard floor. See the module docstring:
#: scope 8.3 requires the scaling and does not specify it.
HEAT_SCALE_AT_FLOOR = 0.5

#: Millilitres per minute of running, for the carry suggestion. A middle-of-the-road
#: sweat rate; the profile's `carry_capacity_ml` is what decides whether it is enough.
ML_PER_MINUTE = 10.0

#: Confidence for a gap computed with at least one unparseable `opening_hours`.
UNKNOWN_HOURS_CONFIDENCE = 0.6

#: How much longer the run goes between places known to be open to eat at than between those and
#: the ones with no hours, before the sheet gives both. At noon on four city runs it was 0 to 4.
FOOD_DIFFERS_MIN = 15.0

#: How far off the line the nearest place is looked for when a gap is past its limit. As far as
#: urgent care is, so that the map around the line has been read that wide already.
LOOK_M = MEDICAL_REACH_M

#: The flags that say how long the run goes with nothing open, and with nothing of what.
GAP_CODES: dict[str, WaypointKind] = {
    "dry_gap_above_hard_floor": "water",
    "dry_gap_above_tolerance": "water",
    "toilet_gap_above_tolerance": "toilet",
}


def heat_scaled(threshold_min: float, wbgt: float | None) -> float:
    """Shrink a dry-gap threshold as WBGT rises (scope 8.3)."""
    if wbgt is None or wbgt <= WBGT_SOFT_C:
        return threshold_min
    span = WBGT_HARD_C - WBGT_SOFT_C
    over = min(max((wbgt - WBGT_SOFT_C) / span, 0.0), 1.0) if span > 0 else 1.0
    return threshold_min * (1.0 - over * (1.0 - HEAT_SCALE_AT_FLOOR))


class Limits(NamedTuple):
    """How many minutes with nothing open are too many."""

    soft: float
    #: `None` for toilets, which are a matter of comfort and have no floor.
    hard: float | None
    #: The minutes at which it is as bad as it is counted.
    full: float


def limits_of(category: WaypointKind, ctx: ScorerContext, wbgt: float | None = None) -> Limits:
    """The limits on a gap in water or toilets, for the hottest of it."""
    if category == "toilet":
        # Never under zero: a profile may set a tolerance of none at all.
        soft = heat_scaled(max(float(ctx.profile.toilet_gap_max_min.value), 0.0), wbgt)
        return Limits(soft, None, soft * 2.0)
    floor = ctx.standing.floors.dry_gap_hard_min
    # Never looser than the floor, which a runner may have raised past their own soft line.
    soft = max(min(float(ctx.profile.water_gap_max_min.value), floor), 0.0)
    hard = heat_scaled(floor, wbgt)
    return Limits(heat_scaled(soft, wbgt), hard, hard)


def judged(minutes: float, limits: Limits) -> tuple[FlagKind, float] | None:
    """What a gap of so many minutes is flagged as and how severely, or `None` within its limit."""
    if minutes <= limits.soft:
        return None
    hard = limits.hard is not None and minutes > limits.hard
    return FlagKind.HARD if hard else FlagKind.SOFT, min(minutes / max(limits.full, 1.0), 1.0)


class _Gap(NamedTuple):
    """A stretch with nothing open, in minutes from the start, and the hottest of it."""

    start_min: float
    end_min: float
    wbgt: float | None

    @property
    def minutes(self) -> float:
        return self.end_min - self.start_min


def _wbgt_by_minute(
    prior: list[ScorerResult] | None, segments: list[Segment], etas: list[datetime]
) -> list[tuple[float, float, float]]:
    """`(from, to, wbgt)` for every segment `heat_stress` could measure."""
    heat = next((r for r in prior or [] if r.name == "heat_stress"), None)
    if heat is None:
        return []
    measured = {m.segment_id: m.values.get("wbgt_c") for m in heat.measurements}
    out: list[tuple[float, float, float]] = []
    for segment in segments:
        value = measured.get(segment.id)
        if isinstance(value, int | float):
            start, end = (
                (etas[min(i, len(etas) - 1)] - etas[0]).total_seconds() / 60.0
                for i in (segment.start_idx, segment.end_idx)
            )
            out.append((start, end, float(value)))
    return out


def _minutes_at(route: Route, etas: list[datetime], cum_m: float) -> float:
    """Elapsed minutes from the start at a distance along the route."""
    index = bisect_left(route.points, cum_m, key=lambda p: p.cum_dist_m)
    return (etas[min(index, len(etas) - 1)] - etas[0]).total_seconds() / 60.0


def hottest(
    prior: list[ScorerResult] | None,
    segments: list[Segment],
    etas: list[datetime],
    start_min: float,
    end_min: float,
) -> float | None:
    """The highest WBGT `heat_stress` measured between two minutes of the run."""
    return _hottest(_wbgt_by_minute(prior, segments, etas), start_min, end_min)


def _hottest(heat: list[tuple[float, float, float]], start: float, end: float) -> float | None:
    return max((wbgt for lo, hi, wbgt in heat if hi > start and lo < end), default=None)


def dry_past_limit_min(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime],
    prior: list[ScorerResult] | None = None,
) -> float:
    """The minutes past the hard limit of every stretch with no open water, added up (scope 8.3).

    By the same places, hours and limits as the flags, for comparing one start with another. Not
    how many stretches there are: one of six hours is not better than two of three.
    """
    try:
        taps = find_services(route, ctx, categories=("water",))
    except (LayerNotFound, FileNotFoundError):
        return 0.0
    sun = sun_over(route, etas, ctx)
    marks = []
    for tap in taps:
        minutes = _minutes_at(route, etas, tap.cum_m)
        if open_when(tap.tags, etas[0] + timedelta(minutes=minutes), sun) is not False:
            marks.append(minutes)
    total_min = (etas[-1] - etas[0]).total_seconds() / 60.0
    over = 0.0
    for gap in _gaps(sorted(marks), total_min, _wbgt_by_minute(prior, segments, etas)):
        hard = limits_of("water", ctx, gap.wbgt).hard
        assert hard is not None
        over += max(gap.minutes - hard, 0.0)
    return over


def off_the_line(
    route: Route,
    etas: list[datetime],
    ctx: ScorerContext,
    ground: Span,
    category: WaypointKind,
    within_m: float = LOOK_M,
    *,
    customers: bool = False,
) -> list[Service]:
    """Places of a kind too far off a stretch of the line to count as on it, the nearest first,
    and open when the run comes by or not said to be shut (scope 8.1 step 6; ADR 0137). None that
    is for customers, unless asked for: that is counted where the run goes by it, and is no reason
    to go there."""
    sun = sun_over(route, etas, ctx)
    found = find_services(route, ctx, buffer_m=within_m, categories=(category,), ground=ground)
    return sorted(
        (
            each
            for each in found
            if each.offset_m > DEFAULT_BUFFER_M
            and (customers or not for_customers(each.tags))
            and open_when(
                each.tags,
                etas[0] + timedelta(minutes=_minutes_at(route, etas, each.cum_m)),
                sun,
            )
            is not False
        ),
        key=lambda each: (each.offset_m, each.cum_m, each.lat, each.lon),
    )


def resupply_schedule(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
    prior: list[ScorerResult] | None = None,
) -> ScorerResult:
    """Open services at arrival, the longest dry and toilet gaps, and a carry suggestion."""
    if not etas:
        return unavailable(name, "no ETA vector: opening hours are only defined at a time")

    try:
        services = find_services(route, ctx)
    except (LayerNotFound, FileNotFoundError):
        return unavailable(name, "no amenities layer: opening hours not established")

    sun = sun_over(route, etas, ctx)
    open_at: dict[WaypointKind, list[float]] = {"water": [], "toilet": [], "food": []}
    #: The marks of food whose hours are known, and of food whose are not.
    food_open: list[float] = []
    food_unsure: list[float] = []
    #: Every place that counts, once however often the run goes by, and whether it has no hours.
    counted: dict[WaypointKind, dict[tuple[float, float], bool]] = {c: {} for c in open_at}
    unknown_hours = 0
    found_places: list[PlanWaypoint] = []

    for service in services:
        category, cum_m = service.category, service.cum_m
        minutes = _minutes_at(route, etas, cum_m)
        arrival = etas[0] + timedelta(minutes=minutes)
        state = open_when(service.tags, arrival, sun)
        unlisted = no_hours(service.tags)
        if state is None and not unlisted:
            unknown_hours += 1
        if state is not False:
            open_at[category].append(minutes)
            counted[category][service.lat, service.lon] = unlisted
            if category == "food":
                (food_open if state else food_unsure).append(minutes)
            # The one place that knows both *where* a service is and *whether it is open
            # when the runner gets there*, which is why `merge_waypoints` prefers this copy
            # over `services_along`'s for the same point.
            found_places.append(
                PlanWaypoint(
                    position=LatLon(lat=service.lat, lon=service.lon),
                    kind=category,
                    label=service.label,
                    cum_dist_m=cum_m,
                    scorer=name,
                    offset_m=round(service.offset_m, 1),
                    eta=arrival,
                    detail=hours_said(service.tags, state, "open at arrival")
                    + ("; for customers" if for_customers(service.tags) else ""),
                )
            )

    total_min = (etas[-1] - etas[0]).total_seconds() / 60.0
    heat = _wbgt_by_minute(prior, segments, etas)
    gaps = {name: _gaps(sorted(marks), total_min, heat) for name, marks in open_at.items()}
    longest = {name: max(found, key=lambda g: g.minutes) for name, found in gaps.items()}
    water_max, water_hard, _ = limits_of("water", ctx)
    assert water_hard is not None
    toilet_max = limits_of("toilet", ctx).soft
    # The gap nearest its own limit, which in the heat need not be the longest.
    tightest = max(
        gaps["water"], key=lambda g: g.minutes / max(heat_scaled(water_max, g.wbgt), 1.0)
    )
    confidence = UNKNOWN_HOURS_CONFIDENCE if unknown_hours else 1.0

    result = ScorerResult(name=name, waypoints=found_places)
    for segment in segments:
        start_min = _minutes_at(route, etas, segment.cum_start_m)
        result.measurements.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values={
                    "minutes_to_open_water": _next_ahead(open_at["water"], start_min),
                    "minutes_to_open_toilet": _next_ahead(open_at["toilet"], start_min),
                    "minutes_to_open_food": _next_ahead(open_at["food"], start_min),
                    "minutes_to_food_known_open": _next_ahead(food_open, start_min),
                },
                confidence=confidence,
            )
        )

    carry_ml = longest["water"].minutes * ML_PER_MINUTE
    capacity_ml = float(ctx.profile.carry_capacity_ml.value)
    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "max_dry_gap_min": longest["water"].minutes,
                "max_toilet_gap_min": longest["toilet"].minutes,
                "max_food_gap_min": longest["food"].minutes,
                "max_food_gap_known_open_min": max(
                    gap.minutes for gap in _gaps(sorted(food_open), total_min, [])
                ),
                "food_known_open": len(food_open),
                "suggested_carry_ml": carry_ml,
                "carry_capacity_ml": capacity_ml,
                "refills_needed": refills_needed(open_at["water"], total_min, capacity_ml),
                "water_soft_threshold_min": heat_scaled(water_max, tightest.wbgt),
                "water_hard_threshold_min": heat_scaled(water_hard, tightest.wbgt),
                "wbgt_used_c": tightest.wbgt,
                "services_with_unreadable_hours": unknown_hours,
                **{f"{kind}_places": len(places) for kind, places in counted.items()},
                **{f"{kind}_without_hours": sum(p.values()) for kind, p in counted.items()},
            },
            confidence=confidence,
        )
    )

    _flag_gaps(
        result,
        route,
        segments,
        etas,
        gaps["water"],
        gaps["toilet"],
        sorted(open_at["food"]),
        food_unsure=food_unsure,
        water_max=water_max,
        water_hard=water_hard,
        toilet_max=toilet_max,
        beside=lambda ground, category: _nearest_off(route, etas, ctx, ground, category),
    )
    if ctx.profile.carry_capacity_ml.provenance == Provenance.STATED:
        _flag_capacity(result, segments, longest["water"].minutes, carry_ml, capacity_ml)

    record_coverage(
        result, source=NODES_LAYER, kind="opening_hours", vintage=ctx.layers.vintage(NODES_LAYER)
    )
    if unknown_hours:
        result.coverage.append(
            CoverageEntry(
                source=NODES_LAYER,
                kind="opening_hours",
                checked=False,
                reason=(
                    f"{unknown_hours} service(s) carry opening_hours this parser does not "
                    "read; counted as available rather than closed"
                ),
            )
        )
    return result


def _gaps(
    marks: list[float], total_min: float, heat: list[tuple[float, float, float]]
) -> list[_Gap]:
    """Every stretch with nothing open in it, start and finish included."""
    bounds = [0.0, *marks, total_min]
    out: list[_Gap] = []
    for start, end in zip(bounds[:-1], bounds[1:], strict=True):
        out.append(_Gap(start, end, _hottest(heat, start, end)))
    return out


def refills_needed(water: list[float], total_min: float, capacity_ml: float) -> int | None:
    """Fewest refills that get a runner carrying `capacity_ml` to the finish, or `None`.

    Scope 6.3: the capacity "converts gaps to refill needs". Start full, run to the last
    water the bottle reaches, fill, repeat. `None` is that no choice of stops does it: some
    gap is longer than the bottle lasts.
    """
    lasts = capacity_ml / ML_PER_MINUTE
    at, refills = 0.0, 0
    while total_min - at > lasts:
        reachable = [mark for mark in water if at < mark <= at + lasts]
        if not reachable:
            return None
        at = max(reachable)
        refills += 1
    return refills


def _stretch(gap: _Gap, route: Route, etas: list[datetime]) -> Span:
    """A gap in metres along the route, from the last place open to the next."""
    start, end = (
        min(bisect_left(etas, etas[0] + timedelta(minutes=minutes)), len(route.points) - 1)
        for minutes in (gap.start_min, gap.end_min)
    )
    return route.points[start].cum_dist_m, route.points[end].cum_dist_m


def _flag_capacity(
    result: ScorerResult,
    segments: list[Segment],
    gap_min: float,
    needed_ml: float,
    capacity_ml: float,
) -> None:
    """A dry stretch longer than the bottle lasts, for a runner who said what they carry.

    Only then. The shipped 500 ml is a placeholder, and flagging nearly every long run on a
    number nobody gave would teach a runner to skip the line.
    """
    if needed_ml <= capacity_ml or not segments:
        return
    result.flags.append(
        Flag(
            scorer=name,
            segment_id=segments[0].id,
            kind=FlagKind.SOFT,
            tier=Tier.PHYSIOLOGICAL,
            severity=min(1.0 - capacity_ml / needed_ml, 1.0),
            reason_code="carry_capacity_short",
            detail=(
                f"{gap_min:.0f} min without open water needs about {needed_ml:.0f} ml and you "
                f"carry {capacity_ml:.0f}"
            ),
            ground_m=((0.0, segments[-1].cum_end_m),),
        )
    )


def _next_ahead(marks: list[float], from_min: float) -> float | None:
    ahead = [m for m in marks if m >= from_min]
    return min(ahead) - from_min if ahead else None


def _flag_gaps(
    result: ScorerResult,
    route: Route,
    segments: list[Segment],
    etas: list[datetime],
    water: list[_Gap],
    toilet: list[_Gap],
    food: list[float],
    *,
    water_max: float,
    water_hard: float,
    toilet_max: float,
    food_unsure: Sequence[float] = (),
    beside: Callable[[Span, WaypointKind], str] = lambda ground, category: "",
) -> None:
    """One flag per exceeded gap, about the stretch that is dry.

    Scope 8.4 puts the dry gap in the physiological tier - the same tier as heat, and for
    the same reason. `beside` says what there is off the line, for a gap that is flagged.
    """
    if not segments:
        return

    def starts_in(gap: _Gap) -> str:
        at = etas[0] + timedelta(minutes=gap.start_min)
        ahead = (s.id for s in segments if etas[min(s.end_idx, len(etas) - 1)] > at)
        return next(ahead, segments[-1].id)

    for gap in water:
        soft, hard_limit = (heat_scaled(limit, gap.wbgt) for limit in (water_max, water_hard))
        if (said := judged(gap.minutes, Limits(soft, hard_limit, hard_limit))) is None:
            continue
        kind, severity = said
        hard = kind is FlagKind.HARD
        ground = _stretch(gap, route, etas)
        limit = f", over the hard limit of {hard_limit:.0f}" if hard else f" against {soft:.0f}"
        note = f" (scaled for WBGT {gap.wbgt:.1f} C)" if gap.wbgt and soft < water_max else ""
        result.flags.append(
            Flag(
                scorer=name,
                segment_id=starts_in(gap),
                kind=kind,
                tier=Tier.PHYSIOLOGICAL,
                severity=severity,
                reason_code="dry_gap_above_hard_floor" if hard else "dry_gap_above_tolerance",
                detail=(
                    f"{gap.minutes:.0f} min without open water{limit} min{note}, "
                    f"from {gap.start_min:.0f} min in{_sold_on_the_way(gap, food, food_unsure)}"
                    f"{beside(ground, 'water')}"
                ),
                ground_m=(ground,),
            )
        )
    for gap in toilet:
        soft = heat_scaled(toilet_max, gap.wbgt)
        if (said := judged(gap.minutes, Limits(soft, None, soft * 2.0))) is None:
            continue
        kind, severity = said
        ground = _stretch(gap, route, etas)
        result.flags.append(
            Flag(
                scorer=name,
                segment_id=starts_in(gap),
                kind=kind,
                tier=Tier.COMFORT,
                severity=severity,
                reason_code="toilet_gap_above_tolerance",
                detail=f"{gap.minutes:.0f} min without an open toilet, from {gap.start_min:.0f} "
                f"min in{beside(ground, 'toilet')}",
                ground_m=(ground,),
            )
        )


def _nearest_off(
    route: Route, etas: list[datetime], ctx: ScorerContext, ground: Span, category: WaypointKind
) -> str:
    """Where the nearest place off the line is that would break a gap, or that none is mapped.

    What a runner told to carry 1.6 L asks next, whether or not the planner found a way there.
    """
    what = f"open {category}"
    near = next(iter(off_the_line(route, etas, ctx, ground, category)), None)
    if near is None:
        if for_buyers := off_the_line(route, etas, ctx, ground, category, customers=True):
            what = what if _is_open(for_buyers[0], route, etas, ctx) else category
            return f"; the only {what} mapped within {LOOK_M / 1000:g} km of it is for customers"
        return f"; no {what} is mapped within {LOOK_M / 1000:g} km of it"
    known = _is_open(near, route, etas, ctx)
    return (
        f"; the nearest {what if known else category} off the line is {near.offset_m:.0f} m from "
        f"it, at km {near.cum_m / 1000:.1f}"
        + ("" if known else f" ({hours_said(near.tags, None, '')})")
    )


def _is_open(place: Service, route: Route, etas: list[datetime], ctx: ScorerContext) -> bool:
    """Whether a place is known to be open when the run comes by."""
    at = etas[0] + timedelta(minutes=_minutes_at(route, etas, place.cum_m))
    return open_when(place.tags, at, sun_over(route, etas, ctx)) is True


def _sold_on_the_way(gap: _Gap, food: list[float], unsure: Sequence[float] = ()) -> str:
    """Where water could be bought in a gap that no tap interrupts, or nothing to add.

    The limit stays on taps: a shop may be shut and sells rather than gives. But ten hours
    "without open water" over a line with a shop every half hour reads as a day to call off,
    and the runner needs both numbers to tell that from one that is (ADR 0090). `unsure` are those
    of them whose hours are not known, which is what the second number then rests on.
    """
    inside = [m for m in food if gap.start_min < m < gap.end_min]
    if not inside:
        return ""
    marks = [gap.start_min, *inside, gap.end_min]
    longest = max(b - a for a, b in zip(marks[:-1], marks[1:], strict=True))
    places = "place" if len(inside) == 1 else "places"
    said = f"; {len(inside)} {places} selling food on the way, at most {longest:.0f} min apart"
    if not (doubted := sum(gap.start_min < m < gap.end_min for m in unsure)):
        return said
    known = len(inside) - doubted
    return (
        f"{said} if all are open, and {known or 'none'} {'are' if known > 1 else 'is'} known to be"
    )


def _amount(values: Mapping[str, Any], key: str) -> float | None:
    value = values.get(key)
    return float(value) if isinstance(value, int | float) else None


def food_gap_said(values: Mapping[str, Any]) -> str | None:
    """The longest the run goes with nothing to eat at, for a reader, from the route's summary.

    One figure where the places with no hours hardly change it, and both where they do: at night a
    street of cafes is nine minutes between them, and half an hour between those that are open.
    """
    gap = _amount(values, "max_food_gap_min")
    if gap is None:
        return None
    known = _amount(values, "max_food_gap_known_open_min")
    if known is None or known - gap < FOOD_DIFFERS_MIN:
        return f"{gap:.0f} min"
    if not values.get("food_known_open"):
        return (
            f"{gap:.0f} min if the places whose hours are not known are open; none on the way is "
            "known to be open when you pass"
        )
    return (
        f"{known:.0f} min counting the places known to be open, {gap:.0f} min if those whose "
        "hours are not known are open too"
    )


#: One of each kind counted, and several.
_CALLED: dict[WaypointKind, tuple[str, str]] = {
    "water": ("tap", "taps"),
    "toilet": ("toilet", "toilets"),
    "food": ("place selling food", "places selling food"),
}


def without_hours_said(values: Mapping[str, Any]) -> str | None:
    """How many of the places counted have no hours on the map, or nothing where all have them."""
    said = []
    for kind, (one, several) in _CALLED.items():
        missing, of = (int(values.get(f"{kind}_{key}") or 0) for key in ("without_hours", "places"))
        if missing:
            said.append(f"{missing} of {of} {one if of == 1 else several}")
    if not said:
        return None
    return (
        f"No hours on the map for {', '.join(said)}: they may be shut, and are counted as open "
        "except where this says otherwise"
    )


score = resupply_schedule

__all__ = [
    "GAP_CODES",
    "HEAT_SCALE_AT_FLOOR",
    "FOOD_DIFFERS_MIN",
    "LOOK_M",
    "ML_PER_MINUTE",
    "Limits",
    "heat_scaled",
    "food_gap_said",
    "hottest",
    "judged",
    "limits_of",
    "name",
    "off_the_line",
    "refills_needed",
    "resupply_schedule",
    "score",
    "without_hours_said",
]
