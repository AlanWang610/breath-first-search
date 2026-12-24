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

**A tap with no hours at all is open.** A drinking fountain in a park usually carries no
`opening_hours` tag because it has none. Reading absence as closure is the same scope 12
mistake in a different coat.

**Thresholds scale down with heat.** Scope §8.3 says the dry-gap limits "both scale down
with WBGT" and does not say by how much. The choice here: no scaling at or below the 26 °C
soft threshold, halved at the 30 °C hard floor, linear between. Stated rather than tuned,
so that when it is wrong it is wrong somewhere legible.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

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
from longrun.core.models.waypoint import PlanWaypoint
from longrun.core.preferences.floors import WBGT_HARD_C
from longrun.core.scorers._common import ROUTE_SUMMARY_ID, RouteFrame, row_tags
from longrun.core.scorers._hours import is_open, sun_at
from longrun.core.scorers.base import record_coverage, unavailable
from longrun.core.scorers.crossings import NODES_LAYER
from longrun.core.scorers.heat import WBGT_SOFT_C
from longrun.core.scorers.services import DEFAULT_BUFFER_M, all_kinds, category_of

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route, Segment
    from longrun.core.scorers._hours import SunOn

name = "resupply_schedule"

#: Thresholds are halved by the time WBGT reaches the hard floor. See the module docstring:
#: scope 8.3 requires the scaling and does not specify it.
HEAT_SCALE_AT_FLOOR = 0.5

#: Millilitres per minute of running, for the carry suggestion. A middle-of-the-road
#: sweat rate; the profile's `carry_capacity_ml` is what decides whether it is enough.
ML_PER_MINUTE = 10.0

#: Confidence for a gap computed with at least one unparseable `opening_hours`.
UNKNOWN_HOURS_CONFIDENCE = 0.6


def heat_scaled(threshold_min: float, wbgt: float | None) -> float:
    """Shrink a dry-gap threshold as WBGT rises (scope 8.3)."""
    if wbgt is None or wbgt <= WBGT_SOFT_C:
        return threshold_min
    span = WBGT_HARD_C - WBGT_SOFT_C
    over = min(max((wbgt - WBGT_SOFT_C) / span, 0.0), 1.0) if span > 0 else 1.0
    return threshold_min * (1.0 - over * (1.0 - HEAT_SCALE_AT_FLOOR))


def _worst_wbgt(prior: list[ScorerResult] | None) -> float | None:
    if not prior:
        return None
    for result in prior:
        if result.name != "heat_stress":
            continue
        for measurement in result.measurements:
            if measurement.segment_id == ROUTE_SUMMARY_ID:
                value = measurement.values.get("max_wbgt_c")
                return float(value) if isinstance(value, int | float) else None
    return None


def _minutes_at(route: Route, etas: list[datetime], cum_m: float) -> float:
    """Elapsed minutes from the start at a distance along the route."""
    for index, point in enumerate(route.points):
        if point.cum_dist_m >= cum_m:
            return (etas[index] - etas[0]).total_seconds() / 60.0
    return (etas[-1] - etas[0]).total_seconds() / 60.0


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

    from longrun.core.geo.segments import corridor

    try:
        points = ctx.layers.points_in_corridor(
            corridor(route, buffer_m=DEFAULT_BUFFER_M), all_kinds()
        )
    except (LayerNotFound, FileNotFoundError):
        return unavailable(name, "no amenities layer: opening hours not established")

    frame = RouteFrame(route)
    sun = _sun(route, etas, ctx)
    open_at: dict[str, list[float]] = {"water": [], "toilet": [], "food": []}
    unknown_hours = 0
    found_places: list[PlanWaypoint] = []

    for _, row in points.iterrows():
        geometry = row.geometry
        if geometry is None or geometry.is_empty:
            continue
        tags = row_tags(row)
        category = category_of(tags)
        if category is None:
            continue
        cum_m, offset_m = frame.locate(geometry.x, geometry.y)
        if offset_m > DEFAULT_BUFFER_M:
            continue

        minutes = _minutes_at(route, etas, cum_m)
        arrival = etas[0] + timedelta(minutes=minutes)
        state = is_open(tags.get("opening_hours"), arrival, sun)
        if state is None:
            unknown_hours += 1
        if state is not False:
            open_at[category].append(minutes)
            # The one place that knows both *where* a service is and *whether it is open
            # when the runner gets there*, which is why `merge_waypoints` prefers this copy
            # over `services_along`'s for the same point.
            found_places.append(
                PlanWaypoint(
                    position=LatLon(lat=geometry.y, lon=geometry.x),
                    kind=category,
                    label=tags.get("name") or category,
                    cum_dist_m=cum_m,
                    scorer=name,
                    offset_m=round(offset_m, 1),
                    eta=arrival,
                    detail="open at arrival" if state else "hours not recorded; may be shut",
                )
            )

    total_min = (etas[-1] - etas[0]).total_seconds() / 60.0
    wbgt = _worst_wbgt(prior)
    water_hard = heat_scaled(ctx.standing.floors.dry_gap_hard_min, wbgt)
    # Never looser than the floor, which a runner may have raised past their own soft line.
    water_soft = min(heat_scaled(float(ctx.profile.water_gap_max_min.value), wbgt), water_hard)
    toilet_soft = heat_scaled(float(ctx.profile.toilet_gap_max_min.value), wbgt)

    gaps = {category: _max_gap_min(sorted(marks), total_min) for category, marks in open_at.items()}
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
                },
                confidence=confidence,
            )
        )

    carry_ml = gaps["water"] * ML_PER_MINUTE
    capacity_ml = float(ctx.profile.carry_capacity_ml.value)
    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "max_dry_gap_min": gaps["water"],
                "max_toilet_gap_min": gaps["toilet"],
                "max_food_gap_min": gaps["food"],
                "suggested_carry_ml": carry_ml,
                "carry_capacity_ml": capacity_ml,
                "refills_needed": refills_needed(open_at["water"], total_min, capacity_ml),
                "water_soft_threshold_min": water_soft,
                "water_hard_threshold_min": water_hard,
                "wbgt_used_c": wbgt,
                "services_with_unreadable_hours": unknown_hours,
            },
            confidence=confidence,
        )
    )

    _flag_gaps(result, segments, gaps, water_soft, water_hard, toilet_soft, wbgt)
    if ctx.profile.carry_capacity_ml.provenance > Provenance.DEFAULT:
        _flag_capacity(result, segments, gaps["water"], carry_ml, capacity_ml)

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


def _sun(route: Route, etas: list[datetime], ctx: ScorerContext) -> SunOn:
    """The day's sun at the start, for hours written as `sunrise-sunset`.

    One place for the whole route: a park's dawn-to-dusk fountain fifteen kilometres on
    sees the same sunrise to within a minute, and the events are computed only if some
    service's hours actually mention the sun.
    """
    from longrun.core.geo.solar import utc_offset_for

    lat, lon = route.points[0].lat, route.points[0].lon
    offset, _ = utc_offset_for(lat, lon, etas[0], ctx.utc_offset_hours)
    return sun_at(lat, lon, offset)


def _max_gap_min(marks: list[float], total_min: float) -> float:
    """Longest stretch with nothing open ahead, start and finish included."""
    bounds = [0.0, *marks, total_min]
    return max(b - a for a, b in zip(bounds[:-1], bounds[1:], strict=True))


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
        )
    )


def _next_ahead(marks: list[float], from_min: float) -> float | None:
    ahead = [m for m in marks if m >= from_min]
    return min(ahead) - from_min if ahead else None


def _flag_gaps(
    result: ScorerResult,
    segments: list[Segment],
    gaps: dict[str, float],
    water_soft: float,
    water_hard: float,
    toilet_soft: float,
    wbgt: float | None,
) -> None:
    """One flag per exceeded gap, on the segment the gap starts in.

    Scope 8.4 puts the dry gap in the physiological tier — the same tier as heat, and for
    the same reason.
    """
    if not segments:
        return
    heat_note = f" (thresholds scaled for WBGT {wbgt:.1f} C)" if wbgt else ""

    if gaps["water"] > water_soft:
        hard = gaps["water"] > water_hard
        result.flags.append(
            Flag(
                scorer=name,
                segment_id=segments[0].id,
                kind=FlagKind.HARD if hard else FlagKind.SOFT,
                tier=Tier.PHYSIOLOGICAL,
                severity=min(gaps["water"] / max(water_hard, 1.0), 1.0),
                reason_code="dry_gap_above_hard_floor" if hard else "dry_gap_above_tolerance",
                detail=(
                    f"{gaps['water']:.0f} min without open water against "
                    f"{water_soft:.0f} min{heat_note}"
                ),
            )
        )
    if gaps["toilet"] > toilet_soft:
        result.flags.append(
            Flag(
                scorer=name,
                segment_id=segments[0].id,
                kind=FlagKind.SOFT,
                tier=Tier.COMFORT,
                severity=min(gaps["toilet"] / max(toilet_soft * 2.0, 1.0), 1.0),
                reason_code="toilet_gap_above_tolerance",
                detail=f"{gaps['toilet']:.0f} min without an open toilet",
            )
        )


score = resupply_schedule

__all__ = [
    "HEAT_SCALE_AT_FLOOR",
    "ML_PER_MINUTE",
    "heat_scaled",
    "is_open",
    "name",
    "refills_needed",
    "resupply_schedule",
    "score",
]
