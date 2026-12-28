"""The scope 6.3 table described for whoever edits it: names, units, ranges, choices.

A panel that shows `water_gap_max_min` and a free text box is a form for the person who wrote
the model. This is the half of the table that is not a number: what each axis means, what it
is measured in and what may be typed. `store.state_entry` decides whether a value is allowed;
nothing here does.

The safety floors are described too, and cannot be edited through any of this (scope 6.3):
they are not in the profile, so there is no key to state.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from longrun.core.preferences.floors import (
    DEFAULT_FLOORS,
    MAX_TRAFFIC_TOLERANCE,
    SafetyFloors,
)
from longrun.core.preferences.store import STATABLE, STATED_RANGE, STATED_SURFACE_WEIGHT
from longrun.core.preferences.wording import WEIGHT_MEANINGS, WEIGHT_ONLY_ADDS


class AxisPart(BaseModel):
    """One control: a number with a range, a choice, or a yes/no."""

    #: The part of a compound value this edits (`cool` in `sun`), or `None` for a plain one.
    part: str | None = None
    label: str
    control: Literal["number", "choice", "toggle"] = "number"
    unit: str | None = None
    low: float | None = None
    high: float | None = None
    step: float | None = None
    choices: list[str] = Field(default_factory=list)


class AxisWeight(AxisPart):
    """How much an entry counts, for one whose weight something reads (ADR 0132)."""

    part: str | None = "weight"
    #: What a value named with no weight is given, where nobody has stated one. Only an entry
    #: whose weight is half of what it says has this, and a panel shows it beside the value.
    starts: float | None = None
    #: Values of the entry that nothing weighs.
    not_for: list[str] = Field(default_factory=list)


class Axis(BaseModel):
    key: str
    label: str
    help: str
    parts: list[AxisPart]
    #: `None` for an entry that takes none: `sun` has its strength in its parts.
    weight: AxisWeight | None = None


class Floor(BaseModel):
    """One limit no preference can loosen."""

    name: str
    text: str


def _weight(part: str, label: str) -> AxisPart:
    return AxisPart(part=part, label=label, step=0.1)


_AXES: dict[str, tuple[str, str, list[AxisPart]]] = {
    "sun": (
        "Sun",
        "-1 avoids sun, 1 seeks it, 0 reports it and scores nothing. Judged by the "
        "temperature when you get there, not the time of day.",
        [
            _weight("cool", "when it is cool"),
            _weight("hot", "when it is hot"),
            AxisPart(part="pivot_c", label="cool turns to hot at", unit="C", step=1),
        ],
    ),
    "water_gap_max_min": (
        "Water",
        "The longest you want to go between refills.",
        [
            AxisPart(
                label="at most",
                unit="min",
                high=DEFAULT_FLOORS.dry_gap_hard_min,
                step=5,
            )
        ],
    ),
    "toilet_gap_max_min": (
        "Toilets",
        "The longest you want to go between toilets.",
        [AxisPart(label="at most", unit="min", step=5)],
    ),
    "carry_capacity_ml": (
        "Water carried",
        "How much you can carry between refills.",
        [AxisPart(label="carry", unit="ml", step=50)],
    ),
    "traffic_tolerance": (
        "Traffic",
        "The busiest road you accept, as a level of traffic stress: 1 is quiet, 3 is busy. "
        "Level 4 is always flagged.",
        [AxisPart(label="up to level", high=MAX_TRAFFIC_TOLERANCE, step=1)],
    ),
    "surface": (
        "Surface",
        "What you would rather run on, and how strongly: 1 is the most, 0 not at all, and below "
        "0 keeps off it. Mixed has no view.",
        [AxisPart(label="prefer", control="choice", choices=["paved", "dirt", "mixed"])],
    ),
    "grade": (
        "Hills",
        "The steepest sustained grades you accept, and whether you look for hills.",
        [
            AxisPart(part="max_climb_pct", label="up at most", unit="%", step=1),
            AxisPart(part="max_descent_pct", label="down at most", unit="%", step=1),
            _weight("hills", "avoid (-1) or seek (1)"),
        ],
    ),
    "detour_tolerance_pct": (
        "Detours",
        "How much longer the run may get to be nicer.",
        [AxisPart(label="up to", unit="%", step=1)],
    ),
    "stops_tolerance": (
        "Stops",
        "Junctions with a signal, and gates, you accept.",
        [AxisPart(label="up to", unit="per km", step=0.5)],
    ),
    "darkness_tolerance": (
        "Darkness",
        "Whether running unlit stretches in the dark is all right.",
        [AxisPart(label="dark is fine", control="toggle")],
    ),
    "scenery_vs_directness": (
        "Scenery",
        "-1 goes direct, 1 goes the scenic way.",
        [AxisPart(label="direct (-1) to scenic (1)", step=0.1)],
    ),
}


def describe_axes() -> list[Axis]:
    """Every axis a runner may state, in the scope 6.3 table's order."""
    return [
        Axis(
            key=key,
            label=_AXES[key][0],
            help=_AXES[key][1],
            parts=[_ranged(key, part) for part in _AXES[key][2]],
            weight=_weight_of(key),
        )
        for key in STATABLE
    ]


def _weight_of(key: str) -> AxisWeight | None:
    if key not in WEIGHT_MEANINGS:
        return None
    low = 0.0 if key in WEIGHT_ONLY_ADDS else -1.0
    if key != "surface":
        return AxisWeight(label="counts", low=low, high=1.0, step=0.1)
    return AxisWeight(
        label="how strongly (-1 to 1)",
        low=low,
        high=1.0,
        step=0.1,
        starts=STATED_SURFACE_WEIGHT,
        not_for=["mixed"],
    )


def _ranged(key: str, part: AxisPart) -> AxisPart:
    """A control with the range `state_entry` enforces, unless a floor has given it a nearer one."""
    name = f"{key}.{part.part}" if part.part else key
    if name not in STATED_RANGE:
        return part
    low, high = STATED_RANGE[name]
    limit = None if high == float("inf") else high
    return part.model_copy(
        update={"low": low, "high": part.high if part.high is not None else limit}
    )


def describe_floors(floors: SafetyFloors = DEFAULT_FLOORS) -> list[Floor]:
    return [
        Floor(name="wbgt_hard_c", text=f"Heat above {floors.wbgt_hard_c:g} C WBGT is flagged"),
        Floor(
            name="lts_hard",
            text=f"A road at traffic stress {floors.lts_hard} is flagged",
        ),
        Floor(
            name="crossing_hard_speed_kph",
            text=(
                f"Crossing a road of {floors.crossing_hard_speed_kph:g} km/h or more with no "
                "signal is flagged"
            ),
        ),
        Floor(
            name="dry_gap_hard_min",
            text=f"More than {floors.dry_gap_hard_min:g} min without water is flagged",
        ),
    ]


__all__ = [
    "Axis",
    "AxisPart",
    "AxisWeight",
    "Floor",
    "describe_axes",
    "describe_floors",
]
