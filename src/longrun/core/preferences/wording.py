"""What each profile axis means, in the words a runner and a prompt both read (scope 6.3).

Also the list of axes a person may set: `pacing` is measured and `routing` is fitted, so
neither is here, and a safety floor is not a preference at all.
"""

from __future__ import annotations

#: What each axis means and which way its numbers run.
AXIS_MEANINGS: dict[str, str] = {
    "sun": "weights -1 seeks shade to +1 seeks sun, below and above pivot_c; 0 is no view",
    "water_gap_max_min": "longest stretch without water, in minutes",
    "toilet_gap_max_min": "longest stretch without a toilet, in minutes",
    "carry_capacity_ml": "water carried, in ml",
    "traffic_tolerance": "highest traffic stress accepted without a flag, 1 to 3",
    "surface": "paved, dirt or mixed; its weight is how strongly",
    "grade": "limits in percent held over a kilometre; hills -1 avoids to +1 seeks",
    "detour_tolerance_pct": "extra distance accepted to clear a soft flag, in percent",
    "stops_tolerance": "signalized stops per km before a flag",
    "darkness_tolerance": "whether unlit running in the dark is accepted",
    "scenery_vs_directness": "+1 seeks paths over streets, -1 the shortest way",
}

#: What counts for more or less by an entry's `weight`, for each that has one (ADR 0132), and by
#: how much. `core.plan.weighting` does it, and for surface the router and the scorer.
WEIGHT_SCALE = "when two lines are compared: once at 0, double at 1, not at all at -1"
WEIGHT_MEANINGS: dict[str, str] = {
    "water_gap_max_min": "dry stretches past this, never less than once",
    "toilet_gap_max_min": "stretches past this",
    "carry_capacity_ml": "dry stretches past what you carry, never less than once",
    "traffic_tolerance": "roads busier than this, short of the highest level",
    "surface": "how strongly you want it, and unlike the others below 0 avoids it",
    "grade": "climbs and descents past the limits; hills have their own number",
    "stops_tolerance": "stretches with more stops than this",
    "darkness_tolerance": "unlit stretches in the dark",
}

#: Why the other entries have none.
NO_WEIGHT: dict[str, str] = {
    "sun": "cool and hot are how strongly already",
    "detour_tolerance_pct": "it is a limit on the length, and raises no flag",
    "scenery_vs_directness": "its value is how strongly already",
}

#: Entries whose flags are about water, which may count for more and never for less.
WEIGHT_ONLY_ADDS = ("water_gap_max_min", "carry_capacity_ml")

__all__ = ["AXIS_MEANINGS", "NO_WEIGHT", "WEIGHT_MEANINGS", "WEIGHT_ONLY_ADDS", "WEIGHT_SCALE"]
