"""Saying what a stored plan holds, in sentences, with no model (scope 10.2, 10.3).

Scope 10.3 wants explanations "next to the map rather than instead of it", and an explanation
is only worth having if it is what the plan actually recorded. So the facts come from here:
every line below is read off a `Plan`, names the segment ids the sheet and the map use, and
says "nothing recorded" rather than reaching for a plausible reason. A model, when there is
one, is handed these lines and may word a reply around them (`agent/chat.py`); with none,
they are the reply.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

from longrun.core.models.measurement import FlagKind, Tier
from longrun.core.models.profile import Provenance
from longrun.core.plan.unverified import sentences, unverified, unverified_in
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.scorers.resupply_schedule import food_gap_said, without_hours_said

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.geometry import Segment
    from longrun.core.models.measurement import Flag, ScorerResult
    from longrun.core.models.plan import Plan
    from longrun.core.models.profile import PreferenceProfile

#: What a runner calls a scorer's subject. The keys of `SCORERS` are ours, not theirs.
TOPICS: dict[str, tuple[str, ...]] = {
    "heat_stress": ("heat", "hot", "wbgt", "temperature"),
    "sun_exposure": ("sun", "shade", "shady", "sunny"),
    "resupply_schedule": ("water", "toilet", "toilets", "food", "refill", "carry"),
    "segment_hostility": ("traffic", "hostile", "hostility", "lts", "stress", "sidewalk"),
    "crossings": ("crossing", "crossings", "junction"),
    "stop_density": ("stops", "lights", "signals"),
    "surface_profile": ("surface", "dirt", "paved", "gravel"),
    "lighting": ("dark", "darkness", "daylight", "lighting", "lit"),
    "bailouts": ("bailout", "bailouts", "bail", "quit"),
    "transit": ("transit", "train", "bus"),
    "crew_points": ("crew", "meet"),
    "closures": ("closure", "closures", "closed", "roadworks", "construction"),
    "trail_status": ("trail",),
    "access_hours": ("hours", "gate", "gates"),
    "legality": ("legal", "private", "access"),
    "hazards": ("hazard", "hazards", "flood", "tide", "railway"),
    "air_quality": ("air", "smoke", "aqi"),
    "cell_coverage": ("cell", "signal", "phone"),
    "start_time_optimizer": ("start",),
}

_KIND = {FlagKind.SOFT: "soft", FlagKind.HARD: "hard"}


def topic_of(text: str) -> str | None:
    """The scorer a question is about, or `None`. The first topic word in it decides."""
    for word in re.findall(r"[a-z]+", text.lower()):
        for scorer, words in TOPICS.items():
            if word in words:
                return scorer
    return None


def find_segment(plan: Plan, token: str) -> Segment | None:
    """The segment a runner means by `14`, `#14`, `s14` or `s00014`."""
    match = re.fullmatch(r"[#s]?0*(\d+)", token.strip().lower())
    if match is None:
        return None
    index = int(match.group(1))
    return next((s for s in plan.segments if s.index == index), None)


def explain_plan(plan: Plan, worst: int = 5) -> list[str]:
    """The plan in a few lines: how long, when it ends, what is wrong with it, what was missed."""
    km = plan.route.length_m / 1000
    lines = [f"{km:.2f} km on {plan.request.date.isoformat()}"]
    if plan.etas:
        lines[0] += f", {plan.etas[0]:%H:%M} to {plan.etas[-1]:%H:%M}"
    if plan.elevation is not None and plan.elevation.has_elevation:
        lines[0] += f", {plan.elevation.gain_m:.0f} m up and {plan.elevation.loss_m:.0f} m down"
    if plan.manifest.drawn_with is not None:
        lines.append(plan.manifest.drawn_with.text)

    flags = _ranked(flag for result in plan.results for flag in result.flags)
    if not flags:
        lines.append("Nothing is flagged on it.")
    else:
        counts = [
            f"{sum(1 for f in flags if f.tier is tier)} {tier.name.lower()}"
            for tier in Tier
            if any(f.tier is tier for f in flags)
        ]
        lines.append(f"{len(flags)} flag(s): {', '.join(counts)}. The worst:")
        lines.extend(f"- {_flag_line(flag)}" for flag in _one_per_reason(flags)[:worst])
    lines.extend(sentences(unverified_in(plan)))
    lines.extend(explain_close_calls(plan) if plan.trade_offs else [])
    if plan.verify is not None:
        lines.append(f"Verification: {plan.verify.summary()}.")
    if unchecked := plan.coverage.unchecked():
        lines.append(
            f"{len(unchecked)} source(s) could not be checked; the Coverage panel says why."
        )
    lines.extend(plan.pacing_caveats)
    return lines


def explain_segment(plan: Plan, segment: Segment) -> list[str]:
    """Everything the plan recorded about one segment."""
    start, end = segment.cum_start_m, segment.cum_start_m + segment.length_m
    where = f"{segment.id}: {start / 1000:.2f} to {end / 1000:.2f} km"
    if plan.etas and segment.start_idx < len(plan.etas):
        where += f", reached about {plan.etas[segment.start_idx]:%H:%M}"
    lines = [where]
    flags = _ranked(f for r in plan.results for f in r.flags if f.segment_id == segment.id)
    lines.extend(f"- {_flag_line(flag, name_segment=False)}" for flag in flags)
    doubts = [each for each in unverified_in(plan) if segment.id in each.segment_ids]
    lines.extend(f"- {each.line}" for each in doubts)
    if not flags and not doubts:
        lines.append("Nothing is flagged here.")
    for lock in plan.request.locked:
        if lock.holds(start, end):
            who = "you" if lock.source == "user" else "the planner"
            lines.append(f"Locked by {who}{f' ({lock.reason})' if lock.reason else ''}.")
    for trade in plan.trade_offs:
        if trade.segment_id == segment.id:
            lines.append(_close_call(trade))
    return lines


def explain_topic(plan: Plan, scorer: str, worst: int = 5) -> list[str]:
    """What one scorer said, or that it said nothing, or that it could not look."""
    result = plan.result(scorer)
    name = scorer.replace("_", " ")
    if result is None:
        return [f"This plan holds no {name} result."]
    doubts = unverified([result], plan.segments)
    lines: list[str] = sentences(doubts)
    if result.flags:
        lines.append(f"{name}: {len(result.flags)} flag(s). The worst:")
        lines.extend(f"- {_flag_line(flag)}" for flag in result.worst(worst))
    elif result.measurements and not doubts:
        lines.append(f"{name}: measured, and nothing passed a threshold.")
    if scorer == "resupply_schedule":
        lines.extend(_resupply_lines(result, plan.profile))
    for entry in result.coverage:
        if not entry.checked:
            lines.append(f"Not checked: {entry.source} ({entry.reason or 'no reason recorded'}).")
    if result.carried_from is not None:
        lines.append(f"Measured for {result.carried_from:%Y-%m-%d %H:%M} and carried since.")
    if result.not_renewed is not None:
        old = "" if result.kept else f" for {len(result.old_flags)} of these flag(s)"
        lines.append(f"Not measured again{old}: {result.not_renewed}.")
    return lines or [f"{name}: nothing was measured."]


def _resupply_lines(result: ScorerResult, profile: PreferenceProfile) -> list[str]:
    """How far apart the taps are: "how is the water" asks that whether or not it is flagged."""
    route = next((m.values for m in result.measurements if m.segment_id == ROUTE_SUMMARY_ID), {})
    out = []
    for what, key in (
        ("open water", "max_dry_gap_min"),
        ("an open toilet", "max_toilet_gap_min"),
    ):
        if isinstance(gap := route.get(key), int | float):
            out.append(f"Longest without {what}: {gap:.0f} min.")
    if (food := food_gap_said(route)) is not None:
        out.append(f"Longest without food: {food}.")
    if (unlisted := without_hours_said(route)) is not None:
        out.append(f"{unlisted}.")
    carry, holds = route.get("suggested_carry_ml"), route.get("carry_capacity_ml")
    if isinstance(carry, int | float):
        held = isinstance(holds, int | float)
        # A default is nobody's own figure, and nothing is flagged on it.
        own = profile.carry_capacity_ml.provenance != Provenance.DEFAULT
        whose = "you carry" if own else "you have not said what you carry, and the default is"
        out.append(
            f"The driest stretch takes about {carry:.0f} ml"
            + (f"; {whose} {holds:.0f} ml." if held else ".")
        )
    return out


def explain_close_calls(plan: Plan) -> list[str]:
    if not plan.trade_offs:
        return ["No close calls: every choice the planner made was clear by its ranking."]
    return ["Close calls the planner settled:", *(f"- {_close_call(t)}" for t in plan.trade_offs)]


def _close_call(trade: object) -> str:
    chosen, passed = getattr(trade, "chosen", None), getattr(trade, "passed_over", None)
    said = str(getattr(trade, "comparison", ""))
    kept = f"kept {chosen} over {passed}" if chosen and passed else "which was kept is not recorded"
    return f"{getattr(trade, 'segment_id', '')}: {kept}. {said}"


def _flag_line(flag: Flag, *, name_segment: bool = True) -> str:
    where = f"{flag.segment_id} " if name_segment else ""
    return (
        f"{where}{flag.scorer.replace('_', ' ')}, {_KIND[flag.kind]} {flag.tier.name.lower()}: "
        f"{flag.detail or flag.reason_code.replace('_', ' ')}"
    )


def _ranked(flags: Iterable[Flag]) -> list[Flag]:
    return sorted(flags, key=lambda f: (int(f.tier), -int(f.kind), -f.severity, f.segment_id))


def _one_per_reason(flags: list[Flag]) -> list[Flag]:
    """Sixty-three segments over one heat threshold are one thing to tell a runner."""
    seen: set[tuple[str, str]] = set()
    out: list[Flag] = []
    for flag in flags:
        key = (flag.scorer, flag.reason_code)
        if key not in seen:
            seen.add(key)
            out.append(flag)
    return out


__all__ = [
    "TOPICS",
    "explain_close_calls",
    "explain_plan",
    "explain_segment",
    "explain_topic",
    "find_segment",
    "topic_of",
]
