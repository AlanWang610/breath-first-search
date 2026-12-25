"""Per-segment traffic stress (scope 7.2, 8.3).

The measurement is an LTS level from `core.routing.lts`; this module does not decide
whether that level is acceptable. Two thresholds sit on top of it and they come from
different places on purpose:

* the **soft** flag is `ctx.profile.traffic_tolerance` — the user's own line, and a
  comfort-tier concern (scope 8.4 calls an LTS 2 to 3 trade against shade a same-tier
  trade, which it could not be if soft hostility were a safety flag);
* the **hard** flag is LTS 4, a safety floor, or lower where the runner raised it.
  `traffic_tolerance` is capped at 3 by `core.preferences.floors`, but this module does not
  lean on that cap: the hard test is written against the floor directly, so a hand-built
  profile cannot silence it.

**A supplied line is not known to be on the road it was snapped to.** A watch a few metres out puts
a stretch of a quiet street on the avenue beside it, and each hard flag moved the runner's line. A
stretch past the floor is asked of the router's map match first, as `legality` asks (`confirm`):
where another way fits the line as well there is no flag and the measurement says `unverified`,
which the plan's warnings say in words. Where nobody can be asked the flag stands and says so.

Two priors move the **soft** flags and never the hard one (ADR 0071). Roads the runner's
history used twice or more weigh half, because they have run them knowing what they are. A
note the runner wrote on a way or an area is a flag of its own where it says to avoid, and
halves the traffic flag where it says the place is good. The LTS itself is untouched by
either: it is a measurement of a road, and a road is no calmer for being liked.

Missing tags lower `confidence` and never manufacture a level (scope 12). `lts_from_tags`
already returns a weaker claim for a road with no `maxspeed`, and that weakened confidence
is carried straight through to the measurement rather than being rounded away.

**Coverage is returned, not published.** Scope 4.1 makes every scorer a pure function of
its inputs, so none of these mutate `ctx.coverage`; the scoring loop copies the returned
entries into the plan-wide manifest (`base.publish` is there for exactly that). A scorer
that published its own would double every line of the sheet's coverage section when the
loop copies them too.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from longrun.core.data.file_store import LayerNotFound
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.preferences.floors import LTS_HARD
from longrun.core.preferences.standing import NOTES_FILE, PlaceNote
from longrun.core.routing.lts import (
    SURVEY_SOURCE_COLUMN,
    lts_for_way,
    survey_speed_of,
)
from longrun.core.scorers._common import (
    ROUTE_SUMMARY_ID,
    UNKNOWN_WAY_CONFIDENCE,
    WAYS_LAYER,
    aadt_of,
    segment_tags,
    way_tags_in_corridor,
)
from longrun.core.scorers.base import record_coverage, unavailable
from longrun.core.scorers.confirm import UNVERIFIED_CONFIDENCE, confirmed

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext

name = "segment_hostility"

#: What a soft traffic flag is worth on a road the runner has run before, and again where
#: they wrote that the place is good. Halved rather than dropped: a prior, not a pardon.
FAMILIAR_FACTOR = 0.5
GOOD_NOTE_FACTOR = 0.5

# --- the scorer -------------------------------------------------------------


def severity_for_level(level: int) -> float:
    """Severity rising with the level: 0 at LTS 1, 1.0 at the hard level (scope 8.3)."""
    return min(max((level - 1) / (LTS_HARD - 1), 0.0), 1.0)


def segment_hostility(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """LTS 1-4 per segment, with severity and soft/hard flags (scope 7.2).

    `etas` is accepted and ignored by design: traffic stress is a property of the road,
    not of the hour, so this scorer is time-independent and its golden output stable.
    """
    try:
        by_way = way_tags_in_corridor(route, ctx)
    except LayerNotFound:
        return unavailable(name, "no ways layer: traffic stress not established")

    tolerance = int(ctx.profile.traffic_tolerance.value)
    floor = ctx.standing.floors.lts_hard
    result = ScorerResult(name=name)

    scored_m = 0.0
    high_stress_m = 0.0
    hard_count = 0
    unverified_m = 0.0
    past = [
        segment
        for segment in segments
        if (known := segment_tags(segment, by_way)) is not None
        and lts_for_way(known).level >= floor
    ]
    on = {s.id: stretch for stretch in confirmed(route, past, ctx) for s in stretch.segments}

    for segment in segments:
        notes = _notes_on(route, segment, ctx)
        prior, factor = _prior(segment, notes, ctx)
        _flag_notes(result, segment, notes)
        tags = segment_tags(segment, by_way)
        if tags is None:
            result.measurements.append(
                SegmentMeasurement(
                    segment_id=segment.id,
                    values={"lts": None, "lts_confidence": None, "aadt": None, **prior},
                    confidence=UNKNOWN_WAY_CONFIDENCE,
                )
            )
            continue

        lts = lts_for_way(tags)
        severity = severity_for_level(lts.level)
        values: dict[str, float | int | str | bool | None] = {
            "lts": lts.level,
            "lts_confidence": lts.confidence,
            "lts_reasons": ",".join(lts.reasons),
            "aadt": aadt_of(tags),
            "severity": severity,
            **prior,
        }
        surveyed = survey_speed_of(tags)
        if surveyed is not None:
            # Only where a region build merged a survey onto the way (M18), so no plan on
            # a region without one gains a key - which is why adding this moved no golden.
            values["speed_85_kph"] = surveyed
            values["speed_source"] = str(tags.get(SURVEY_SOURCE_COLUMN) or "survey")

        stretch = on.get(segment.id)
        if stretch is not None and not stretch.on_it:
            # Neither calm nor stressful: out of the share of length at LTS 3 altogether, and no
            # soft flag in place of the hard one, since either of them moves the line.
            values["unverified"] = f"lts_{lts.level}"
            unverified_m += segment.length_m
            result.measurements.append(
                SegmentMeasurement(
                    segment_id=segment.id,
                    values=values,
                    confidence=min(lts.confidence, UNVERIFIED_CONFIDENCE),
                )
            )
            continue

        result.measurements.append(
            SegmentMeasurement(segment_id=segment.id, values=values, confidence=lts.confidence)
        )

        scored_m += segment.length_m
        if lts.level >= 3:
            high_stress_m += segment.length_m

        # Tested against the floor, not the profile, so no profile value — however it was
        # constructed — can suppress it (scope 6.3).
        if lts.level >= floor:
            hard_count += 1
            unasked = stretch.unasked if stretch is not None else None
            result.flags.append(
                Flag(
                    scorer=name,
                    segment_id=segment.id,
                    kind=FlagKind.HARD,
                    tier=Tier.SAFETY,
                    # 1.0 as every hard flag is, where the runner raised the floor too.
                    severity=1.0,
                    reason_code=f"lts_{lts.level}",
                    detail=f"LTS {lts.level} ({'; '.join(lts.reasons)})"
                    + (f"; not confirmed: {unasked}" if unasked else ""),
                )
            )
        elif lts.level > tolerance:
            result.flags.append(
                Flag(
                    scorer=name,
                    segment_id=segment.id,
                    kind=FlagKind.SOFT,
                    tier=Tier.COMFORT,
                    severity=severity * factor,
                    reason_code=f"lts_{lts.level}",
                    detail=(
                        f"LTS {lts.level} above a tolerance of {tolerance}"
                        + (", on a road you have run before" if "familiar_runs" in prior else "")
                    ),
                )
            )

    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "length_m": route.length_m,
                "scored_m": scored_m,
                "fraction_lts3_plus": (high_stress_m / scored_m) if scored_m else None,
                "lts4_count": hard_count,
                "traffic_tolerance": tolerance,
                **({"unverified_m": unverified_m} if unverified_m else {}),
            },
            confidence=1.0 if scored_m else 0.0,
        )
    )

    record_coverage(
        result, source=WAYS_LAYER, kind="osm_tags", vintage=ctx.layers.vintage(WAYS_LAYER)
    )
    if ctx.standing.notes:
        record_coverage(result, source=NOTES_FILE, kind="place_notes")
    return result


def _notes_on(route: Route, segment: Segment, ctx: ScorerContext) -> list[PlaceNote]:
    if not ctx.standing.notes:
        return []
    points = route.points[segment.start_idx : segment.end_idx + 1]
    way_id = None if segment.way_id is None else int(segment.way_id)
    return [note for note in ctx.standing.notes if note.covers(way_id, points)]


def _prior(
    segment: Segment, notes: list[PlaceNote], ctx: ScorerContext
) -> tuple[dict[str, float | int | str | bool | None], float]:
    """What is remembered about this stretch, and what it leaves of a soft traffic flag.

    The measurement keys appear only where there is something to say, so a runner with no
    history and no notes gets the measurement they always got.
    """
    values: dict[str, float | int | str | bool | None] = {}
    factor = 1.0
    runs = 0 if segment.way_id is None else ctx.standing.accepted.get(int(segment.way_id), 0)
    if runs:
        values["familiar_runs"] = runs
        factor *= FAMILIAR_FACTOR
    if notes:
        values["place_notes"] = "; ".join(note.note for note in notes)
        if any(note.effect == "good" for note in notes):
            factor *= GOOD_NOTE_FACTOR
    return values, factor


def _flag_notes(result: ScorerResult, segment: Segment, notes: list[PlaceNote]) -> None:
    """One flag for the worst thing the runner wrote about a stretch, in their words."""
    avoid = [note for note in notes if note.effect == "avoid" and note.severity > 0]
    if not avoid:
        return
    worst = max(avoid, key=lambda note: note.severity)
    result.flags.append(
        Flag(
            scorer=name,
            segment_id=segment.id,
            kind=FlagKind.SOFT,
            tier=Tier.COMFORT,
            severity=worst.severity,
            reason_code="place_note",
            detail=f"your note {worst.id}: {worst.note}",
        )
    )


#: The name the scorer registry loads. Aliased so a caller can dispatch on
#: `module.score` without knowing which scope tool this module implements.
score = segment_hostility
