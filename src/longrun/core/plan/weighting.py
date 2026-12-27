"""What a flag counts for in a comparison: severity x w(d) x profile weight (scope 8.2, 8.4).

The last factor is the runner's own (`profile_weight`, ADR 0132). The rest of this is about w(d):
hostile conditions late in a run cost more.

w(d) = 1.0 through the first 40% of distance, then rises linearly to 2.0 at the finish.

Three properties of that shape are load-bearing:

* **Piecewise linear, never stepped.** A stepped weight creates a boundary the optimizer
  games — it will shove a hostile segment to just before the step and call the route
  improved. A continuous ramp has no such edge to exploit.
* **It lives in the scoring loop, not the router.** The router cannot know distance-along-
  route before the route exists. So: route with static weights, score with w(d), then
  reroute the segments that came out flagged late.
* **It is not applied to legality.** An illegal segment is illegal at kilometre 2 and at
  kilometre 80. Multiplying a hard safety failure by position would imply it is more
  acceptable early, which it is not.

Heat gets a lower ceiling than hostility because the ETA vector already carries time of
day: a late segment is usually also the hot part of the afternoon, and applying the full
ramp on top would count the same fact twice.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, Tier

#: Fraction of the route over which weight stays flat.
FLAT_FRACTION = 0.4

#: Weight at the finish for hostility.
MAX_WEIGHT = 2.0

#: Lower ceiling for heat, to avoid double-counting time of day.
HEAT_MAX_WEIGHT = 1.5

#: Scorers whose flags are position-weighted, and the ceiling each uses.
POSITION_WEIGHTED: dict[str, float] = {
    "segment_hostility": MAX_WEIGHT,
    "crossings": MAX_WEIGHT,
    "stop_density": MAX_WEIGHT,
    "surface_profile": MAX_WEIGHT,
    # Endured, like a bad surface: the same climb is worse in the last fifth.
    "grade": MAX_WEIGHT,
    "heat_stress": HEAT_MAX_WEIGHT,
    "trail_status": MAX_WEIGHT,
}

#: Scorers that emit no flags at all, so no position weight applies. Not an oversight:
#: `air_quality` is ADR 0006's decision (section 8.3 has no air-quality row, and inventing
#: a threshold would attach a sign to a measurement, which section 3.2 forbids), and the
#: rest measure things the plan sheet reports without ever crossing a threshold.
MEASUREMENT_ONLY = frozenset(
    {
        "air_quality",
        "microclimate",
        "services_along",
        "crew_points",
        "start_time_optimizer",
    }
)

#: Scorers that *do* flag and whose position weighting nobody has chosen, so they take the
#: flat 1.0 default.
#:
#: Listed rather than left to fall through, which is the whole point: an unlisted scorer is
#: indistinguishable from one someone decided about, and `trail_status` sat in that state
#: from M1 until M4 found it. Whether darkness at kilometre 80 should outweigh darkness at
#: kilometre 2 is a real question for tuning - and not one `tuning.py` answers, because it
#: fits the six router `priority` parameters and never position weights. This comment used
#: to call it "a `tuning.py` one (M6)", which read as settled once M6 shipped and was not.
#: So the answer here is still "no, and that was noticed rather than inherited".
FLAT_BY_DEFAULT = frozenset(
    {
        "sun_exposure",
        "lighting",
        "resupply_schedule",
        "transit",
        "bailouts",
        "cell_coverage",
        "scenery",
    }
)

#: Never position-weighted: legality does not become acceptable early in a run.
#:
#: `trail_status` is deliberately absent and belongs in `POSITION_WEIGHTED` instead. The
#: three M4 scorers split on what kind of claim they make: a closed road and a locked gate
#: are categorical facts about the ground, true at kilometre 2 and at kilometre 80 alike,
#: while a trail alert is a *condition you endure* — mud, ice, overgrowth — which compounds
#: with fatigue exactly as `surface_profile` does. Until M4 it was in neither collection and
#: so behaved as never-weighted while being documented as neither, which
#: `test_every_scorer_has_a_declared_weighting` now prevents recurring.
NEVER_WEIGHTED = frozenset({"legality", "hazards", "closures", "access_hours"})


def position_weight(fraction: float, ceiling: float = MAX_WEIGHT) -> float:
    """w(d) for a point at `fraction` of the way along the route.

    `fraction` is clamped, so a caller need not special-case a segment midpoint that
    rounds fractionally past 1.0 on the final segment.
    """
    f = min(max(fraction, 0.0), 1.0)
    if f <= FLAT_FRACTION:
        return 1.0
    progress = (f - FLAT_FRACTION) / (1.0 - FLAT_FRACTION)
    return 1.0 + progress * (ceiling - 1.0)


def weight_for(scorer: str, fraction: float) -> float:
    """The position weight a given scorer's flag receives at a given point."""
    if scorer in NEVER_WEIGHTED:
        return 1.0
    ceiling = POSITION_WEIGHTED.get(scorer)
    if ceiling is None:
        return 1.0
    return position_weight(fraction, ceiling=ceiling)


#: Scope 8.4's third factor: the profile entry a soft flag answers to, by scorer and reason. Its
#: part in a comparison is `1 + weight` of that entry (ADR 0132).
#:
#: By reason, because a scorer may answer to two entries or raise flags that no entry is about: a
#: place note has the severity the runner gave it. **Left out because the strength is in the
#: severity already, and would count twice**: `surface_profile`, whose severity is times the
#: entry's weight; `sun_exposure` and `scenery`, whose value is a strength; and of `grade` the
#: flags for hills, which `hills` scales.
ANSWERS_TO: dict[tuple[str, str], str] = {
    ("segment_hostility", "lts_2"): "traffic_tolerance",
    ("segment_hostility", "lts_3"): "traffic_tolerance",
    ("stop_density", "stops_per_km_above_tolerance"): "stops_tolerance",
    ("grade", "sustained_climb"): "grade",
    ("grade", "sustained_descent"): "grade",
    ("lighting", "unlit_in_darkness"): "darkness_tolerance",
    ("resupply_schedule", "dry_gap_above_tolerance"): "water_gap_max_min",
    ("resupply_schedule", "carry_capacity_short"): "carry_capacity_ml",
    ("resupply_schedule", "toilet_gap_above_tolerance"): "toilet_gap_max_min",
}

#: Flags that are said and never weighed, by scorer and reason: no way is taken or left for one, and
#: no try goes to getting round it. A shoulder is a fact about the ground for the runner to know of.
#: What is wrong with a road that has one is in `segment_hostility` already (ADR 0141).
SAID_ONLY = frozenset({("surface_profile", "sustained_shoulder_running")})


def profile_factor(weight: float) -> float:
    """What an entry's weight multiplies by: as it was at 0, double at 1, nothing at -1."""
    return 1.0 + weight


def profile_weight(flag: Flag, judged_by: Mapping[str, Any]) -> float:
    """How much the runner's own weight makes of one flag, from what its scorer was judged by.

    A hard flag is never touched, and one in the safety or physiological tier never counts for
    less than it did: a floor is raised and not lowered (scope 6.3), whatever a file says.
    """
    axis = ANSWERS_TO.get((flag.scorer, flag.reason_code))
    if axis is None or flag.kind is FlagKind.HARD:
        return 1.0
    entry = judged_by.get(axis)
    factor = profile_factor(float(entry["weight"])) if isinstance(entry, Mapping) else 1.0
    return factor if flag.tier is Tier.COMFORT else max(1.0, factor)


def _counts(flag: Flag, judged_by: Mapping[str, Any]) -> float:
    """What a flag's severity is multiplied by in a comparison, before where on the run it is."""
    if (flag.scorer, flag.reason_code) in SAID_ONLY:
        return 0.0
    return profile_weight(flag, judged_by)


def as_counted(results: Sequence[ScorerResult]) -> list[ScorerResult]:
    """The results with each flag as severe as the runner has it count, and without those that
    count for nothing. For telling two lines apart; what a sheet says is what was measured."""
    out = []
    for result in results:
        factors = [_counts(flag, result.judged_by) for flag in result.flags]
        if any(factor != 1.0 for factor in factors):
            flags = [
                flag.model_copy(update={"severity": flag.severity * factor})
                for flag, factor in zip(result.flags, factors, strict=True)
                if factor
            ]
            result = result.model_copy(update={"flags": flags})
        out.append(result)
    return out


#: What the flags that answer to an entry are about, for a sentence.
_ABOUT = {
    "traffic_tolerance": "busy roads",
    "stops_tolerance": "stops",
    "grade": "climbs and descents",
    "darkness_tolerance": "unlit stretches",
    "water_gap_max_min": "dry stretches",
    "carry_capacity_ml": "carrying too little water",
    "toilet_gap_max_min": "stretches with no toilet",
}


def weights_said(*lines: Sequence[ScorerResult]) -> str | None:
    """That flags of these lines count for more or less as the runner weighs them, and by how much,
    or `None` where none does. A way with 26 flags fewer that "scores no better" is otherwise a
    riddle."""
    factors: dict[str, float] = {}
    for result in (each for results in lines for each in results):
        for flag in result.flags:
            if (factor := profile_weight(flag, result.judged_by)) != 1.0:
                factors[_ABOUT[ANSWERS_TO[(flag.scorer, flag.reason_code)]]] = factor
    if not factors:
        return None
    counted = [
        f"{about} {f'{factor:.3g} times over' if factor else 'not at all'}"
        for about, factor in sorted(factors.items())
    ]
    return f"The weights in your preferences decided too. They count {', '.join(counted)}."


def weighted_severity(
    flag: Flag, fraction: float, judged_by: Mapping[str, Any] | None = None
) -> float:
    """A flag's severity after position weighting and the profile's own weight.

    Deliberately not clamped back into [0, 1]: the weighted value is a ranking quantity,
    and squashing it at 1.0 would erase the distinction the weighting exists to create.
    """
    return flag.severity * weight_for(flag.scorer, fraction) * _counts(flag, judged_by or {})
