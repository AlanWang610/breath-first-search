"""How much of a route is off the street, against `scenery_vs_directness` (scope 6.3, 8.4).

Scope 6.3 gives the axis and 8.4 puts scenery in the comfort tier; neither says what scenery
is. What OSM's ways can say is whether a stretch is a path, a trail or a towpath rather than
a street, so that is what is measured, and it is called `off_street` rather than `scenic`. A
view, a river or a row of old houses is not in any layer this build loads.

At 0 the fraction is reported and costs nothing. Above 0 each stretch of street is a soft
flag in proportion. Below 0 this scorer still says nothing: preferring the direct way is a
preference about length, and `custom_model` puts it to the router, which is where length is.

A sidewalk mapped as its own way is part of its street and does not count as a path.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from longrun.core.data.file_store import LayerNotFound
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.scorers._common import (
    ROUTE_SUMMARY_ID,
    UNKNOWN_WAY_CONFIDENCE,
    WAYS_LAYER,
    segment_tags,
    way_tags_in_corridor,
)
from longrun.core.scorers.base import record_coverage, unavailable

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route, Segment

name = "scenery"

#: `highway` values that are not a street.
OFF_STREET = frozenset({"path", "footway", "cycleway", "bridleway", "track", "pedestrian"})

#: `footway` values that make one part of a street after all.
STREET_FOOTWAYS = frozenset({"sidewalk", "crossing", "traffic_island", "access_aisle"})


def off_street(tags: dict[str, Any]) -> bool:
    highway = str(tags.get("highway") or "").lower()
    return highway in OFF_STREET and str(tags.get("footway") or "").lower() not in STREET_FOOTWAYS


def scenery(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """Off-street fraction, and a soft flag per stretch of street for a runner who minds."""
    try:
        by_way = way_tags_in_corridor(route, ctx)
    except LayerNotFound:
        return unavailable(name, "no ways layer: off-street running not established")

    wanted = float(ctx.profile.scenery_vs_directness.value)
    result = ScorerResult(name=name)
    known_m = off_m = 0.0
    for segment in segments:
        tags = segment_tags(segment, by_way)
        off = None if tags is None else off_street(tags)
        result.measurements.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values={"off_street": off},
                confidence=UNKNOWN_WAY_CONFIDENCE if off is None else 1.0,
            )
        )
        if off is None:
            continue
        known_m += segment.length_m
        off_m += segment.length_m if off else 0.0
        if wanted > 0 and not off:
            result.flags.append(
                Flag(
                    scorer=name,
                    segment_id=segment.id,
                    kind=FlagKind.SOFT,
                    tier=Tier.COMFORT,
                    severity=min(wanted, 1.0),
                    reason_code="street_against_preference",
                    detail=f"on a street, scenery weighted {wanted:+.1f}",
                )
            )

    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "off_street_fraction": off_m / known_m if known_m else None,
                "scenery_vs_directness": wanted,
            },
            confidence=known_m / route.length_m if route.length_m else 0.0,
        )
    )
    record_coverage(
        result, source=WAYS_LAYER, kind="osm_tags", vintage=ctx.layers.vintage(WAYS_LAYER)
    )
    return result


#: The name the scorer registry loads.
score = scenery

__all__ = ["OFF_STREET", "STREET_FOOTWAYS", "name", "off_street", "scenery", "score"]
