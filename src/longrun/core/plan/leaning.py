"""What a runner's remarks settle between lines already compared (scope 6.3, 8.4; ADR 0095).

An inferred preference raises no flag and draws no line (a finish time does move the pace, which is
not read here). The loop compares lines anyway, and some
comparisons are a draw: every tier above comfort is equal, and comfort is within the margin the
sheet already calls close. Only then does this module say which line is nearer to what the runner
has said after their runs. A stated preference is not read here. It has its flags.

Each topic is one number for a line, about 0 to 1, higher where there is more of what the topic
names. A topic one of the lines has no measurement for decides nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from longrun.core.models.geometry import Segment
from longrun.core.models.measurement import ScorerResult
from longrun.core.models.profile import InferredFrom, PreferenceProfile
from longrun.core.plan.arbitrate import TRADEOFF_MARGIN, Candidate
from longrun.core.scorers._common import ROUTE_SUMMARY_ID

#: A smaller difference than this is noise: about 1% of the line, for two runs that agree.
SETTLES = 0.005

#: Where comfort's weighted sum is in `Candidate.tier_key`. Everything before it comes first.
_COMFORT = 5

#: Stops per km that count as all of it, and minutes of a gap.
_MOST_STOPS_PER_KM = 10.0
_LONGEST_GAP_MIN = 240.0


def leanings(profile: PreferenceProfile) -> list[InferredFrom]:
    """What two or more runs agree on about the lines a runner likes, and not their pace."""
    return [
        each
        for axis in type(profile).model_fields
        if axis not in ("version", "pacing")
        for each in getattr(profile, axis).inferred_from
        if each.counts and each.leaning != 0.0
    ]


def costs(
    profile: PreferenceProfile,
    results: Sequence[ScorerResult],
    segments: Sequence[Segment],
    length_m: float,
    first_m: float,
) -> dict[str, float]:
    """Topic to how far this line goes against what was said. Lower is nearer to it.

    `first_m` is the length of the line the others are compared with, for the topic of detours.
    """
    from longrun.core.preferences.remarks import TOPICS

    line = _Line(profile.sun.value.pivot_c, results, segments, length_m, first_m)
    out: dict[str, float] = {}
    for each in leanings(profile):
        # "I do not mind stops" is no reason to pick the line with more of them.
        if TOPICS[each.topic].tolerance and each.leaning > 0:
            continue
        amount = _AMOUNT[each.topic](line, each.part)
        if amount is not None:
            key = f"sun.{each.part}" if each.topic == "sun" else each.topic
            out[key] = -each.leaning * amount
    return out


def given_up(kept: Candidate, taken: Candidate, present: Candidate, so_far: float) -> float:
    """The comfort remarks have cost once `kept` is the line, against the best without them.

    `taken` is what the tier key chose this round. The `present` line was itself `so_far` worse
    than the best line on record, so that one is still the best unless `taken` beats it. It is kept
    as a difference because a new start hour scores every line again.

    When `taken` is better in a tier above, the line on record is no longer the best, but `taken`
    is a detour from the present one and still carries what that gave up. That can say too much,
    where the detour replaced the very stretch, and then a remark only does less.
    """
    best, here = taken.tier_key(), present.tier_key()
    if best[:_COMFORT] == here[:_COMFORT]:
        comfort = min(best[_COMFORT], here[_COMFORT] - so_far)
    else:
        comfort = best[_COMFORT] - so_far
    return max(0.0, kept.tier_key()[_COMFORT] - comfort)


def settle(
    field: Sequence[Candidate], taken: str, so_far: float = 0.0
) -> tuple[Candidate, str] | None:
    """The line to take instead of `taken`, and the topics that settled it. `None` to keep it.

    `taken` is what the tier key chose, so nothing here can prefer a line with one hard flag more,
    or a worse safety or heat score, or one that is clearly less comfortable. `field` starts with
    the present line, and `so_far` is what `given_up` said of it: the margin is the whole search's,
    so rounds that each give up a little cannot add up to more than one.
    """
    best = next(each for each in field if each.label == taken)
    key = best.tier_key()
    drawn = [
        each
        for each in field
        if each.tier_key()[:_COMFORT] == key[:_COMFORT]
        and given_up(each, best, field[0], so_far) < TRADEOFF_MARGIN
    ]
    if len(drawn) < 2 or best not in drawn:
        return None
    shared = set.intersection(*(set(each.leans) for each in drawn))
    if not shared:
        return None

    def against(line: Candidate) -> float:
        return sum(line.leans[topic] for topic in sorted(shared))

    nearest = min(drawn, key=lambda each: (against(each), each.tier_key(), each.label))
    if against(best) - against(nearest) < SETTLES:
        return None
    for_it = [t for t in sorted(shared) if best.leans[t] - nearest.leans[t] >= SETTLES / 2]
    return nearest, ", ".join(topic.partition(".")[0] for topic in for_it)


class _Line:
    """One line's measurements, by scorer and segment."""

    def __init__(
        self,
        pivot_c: float,
        results: Sequence[ScorerResult],
        segments: Sequence[Segment],
        length_m: float,
        first_m: float,
    ) -> None:
        self.pivot_c = pivot_c
        self.segments = segments
        self.length_m = length_m
        self.first_m = first_m
        self.values = {r.name: {m.segment_id: m.values for m in r.measurements} for r in results}

    def whole(self, scorer: str, name: str, most: float = 1.0) -> float | None:
        """A number for the whole line, as a share of `most`."""
        value: Any = self.values.get(scorer, {}).get(ROUTE_SUMMARY_ID, {}).get(name)
        return None if value is None else min(float(value) / most, 1.0)

    def share(self, of: Callable[[str], float | None]) -> float | None:
        """The mean of a number per segment, over the metres that have one."""
        known = [(value, s.length_m) for s in self.segments if (value := of(s.id)) is not None]
        metres = sum(m for _, m in known)
        return sum(value * m for value, m in known) / metres if metres else None

    def at(self, scorer: str, segment_id: str, name: str) -> Any:
        return self.values.get(scorer, {}).get(segment_id, {}).get(name)


def _sunlit(line: _Line, part: str | None) -> float | None:
    """Ground in the sun at the temperatures the remark was about, of the whole line."""

    def lit(segment_id: str) -> float | None:
        shaded = line.at("sun_exposure", segment_id, "shaded_fraction")
        temp = line.at("microclimate", segment_id, "temp_c")
        if shaded is None or temp is None:
            return None
        return 1.0 - float(shaded) if (temp > line.pivot_c) == (part == "hot") else 0.0

    return line.share(lit)


def _stress(line: _Line, part: str | None) -> float | None:
    def level(segment_id: str) -> float | None:
        lts = line.at("segment_hostility", segment_id, "lts")
        return None if lts is None else (float(lts) - 1.0) / 3.0

    return line.share(level)


def _unlit(line: _Line, part: str | None) -> float | None:
    """Ground in the dark that is not known to be lit."""

    def unlit(segment_id: str) -> float | None:
        dark = line.at("lighting", segment_id, "dark_fraction")
        if dark is None:
            return None
        return 0.0 if line.at("lighting", segment_id, "lit") is True else float(dark)

    return line.share(unlit)


def _dry(line: _Line, part: str | None) -> float | None:
    return line.whole("resupply_schedule", "max_dry_gap_min", _LONGEST_GAP_MIN)


_AMOUNT: dict[str, Callable[[_Line, str | None], float | None]] = {
    "hills": lambda line, _: line.whole("grade", "hilly_m", line.length_m),
    "traffic": _stress,
    "surface": lambda line, _: line.whole("surface_profile", "unpaved_fraction"),
    "sun": _sunlit,
    "stops": lambda line, _: line.whole("stop_density", "stops_per_km", _MOST_STOPS_PER_KM),
    "darkness": _unlit,
    "detours": lambda line, _: line.length_m / line.first_m,
    "scenery": lambda line, _: line.whole("scenery", "off_street_fraction"),
    "water": _dry,
    "toilets": lambda line, _: line.whole(
        "resupply_schedule", "max_toilet_gap_min", _LONGEST_GAP_MIN
    ),
    "carry": _dry,
}

__all__ = ["SETTLES", "costs", "leanings", "settle"]
