"""What of the runner's own each scorer's answer rests on, and what it was when it answered.

A refresh carries the scorers the date cannot change, and the date is not all that moves: a
floor raised yesterday, a preference stated since, a note on a street. Carried past one of
those, `segment_hostility` went on reporting a road as acceptable that the runner had just been
told is a hard flag on every plan.

So a result keeps the settings it was judged by (`ScorerResult.judged_by`), and a later pass
compares them with today's. Kept on the result and not on the plan, because a result is what was
or was not judged again: one that could not be re-run still says the old floor, and is due again
next time.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

from longrun.core.preferences.standing import NOTHING_STANDING

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.measurement import ScorerResult
    from longrun.core.models.plan import Plan
    from longrun.core.models.profile import PreferenceProfile
    from longrun.core.preferences.standing import Standing

#: The runner's notes and the roads their history accepted, which are not single values.
NOTES = "place_notes"
ROADS = "accepted_roads"

#: Preference axes, safety floors, notes and roads, by the scorer that reads them.
#: `test_freshness.py` reads each scorer's source and fails when this table and it disagree.
RESTS_ON: dict[str, tuple[str, ...]] = {
    "segment_hostility": ("traffic_tolerance", "lts_hard", NOTES, ROADS),
    "crossings": ("crossing_hard_speed_kph",),
    "stop_density": ("stops_tolerance",),
    "surface_profile": ("surface",),
    "grade": ("grade",),
    "scenery": ("scenery_vs_directness",),
    "sun_exposure": ("sun",),
    "heat_stress": ("wbgt_hard_c",),
    "lighting": ("darkness_tolerance",),
    "resupply_schedule": (
        "water_gap_max_min",
        "toilet_gap_max_min",
        "carry_capacity_ml",
        "dry_gap_hard_min",
    ),
}


def judged_by(scorer: str, profile: PreferenceProfile, standing: Standing) -> dict[str, Any]:
    """The settings `scorer` reads, as they stand, in a form a stored plan can hold."""
    return {key: _setting(key, profile, standing) for key in RESTS_ON.get(scorer, ())}


def _setting(key: str, profile: PreferenceProfile, standing: Standing) -> Any:
    # A digest of the two that say where the runner goes: a plan is a thing people send.
    if key == NOTES:
        return _digest([note.model_dump(mode="json") for note in standing.notes])
    if key == ROADS:
        return _digest(sorted(standing.accepted.items()))
    if hasattr(standing.floors, key):
        return getattr(standing.floors, key)
    entry = getattr(profile, key)
    # Not who said it or when: stating what was already the default changes no answer.
    return entry.model_dump(mode="json", include={"value", "weight"})


def _digest(held: list[Any]) -> str | None:
    if not held:
        return None
    return hashlib.sha256(json.dumps(held, sort_keys=True).encode()).hexdigest()[:16]


def _as_judged(result: ScorerResult, stored: Plan) -> dict[str, Any]:
    """What a stored result was judged by. One from before results said is taken to be by the
    plan's own profile, the shipped floors, and no notes but those it flagged."""
    if result.judged_by:
        return result.judged_by
    was = judged_by(result.name, stored.profile, NOTHING_STANDING)
    if any(flag.reason_code == "place_note" for flag in result.flags):
        was[NOTES] = "not recorded"
    return was


def _before_gates(result: ScorerResult) -> bool:
    """Whether this is a stored `legality` that read the ways and no gate (ADR 0150). Carried, it
    passed a line through one that the same refresh's arrival times said was shut."""
    read = {entry.kind for entry in result.coverage if entry.checked}
    said = {entry.kind for entry in result.coverage}
    return result.name == "legality" and "osm_access_tags" in read and "osm_gate_tags" not in said


def out_of_date(stored: Plan, profile: PreferenceProfile, standing: Standing) -> dict[str, str]:
    """Scorers whose stored answer rests on something that has changed: `{scorer: what did}`."""
    out: dict[str, str] = {}
    for result in stored.results:
        was = _as_judged(result, stored)
        now = judged_by(result.name, profile, standing)
        # A setting a later build reads and an earlier one did not is not one that changed.
        changed = [key for key in now if key in was and now[key] != was[key]]
        if _before_gates(result):
            out[result.name] = "it did not look for shut gates on the line yet"
        if changed:
            out[result.name] = ", ".join(_said(key, was[key], now[key]) for key in changed)
    return out


def _said(key: str, was: Any, now: Any) -> str:
    if key == NOTES:
        return "your place notes changed"
    if key == ROADS:
        return "the roads your history accepts changed"
    if isinstance(now, dict):
        return f"your {key} preference changed"
    return f"your floor {key} is {now:g} now, not {was:g}"


__all__ = ["RESTS_ON", "judged_by", "out_of_date"]
