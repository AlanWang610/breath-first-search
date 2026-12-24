"""The scope 6.3 table described for whoever edits it: names, units, ranges, choices.

A panel that shows `water_gap_max_min` and a free text box is a form for the person who wrote
the model. This is the half of the table that is not a number: what each axis means, what it
is measured in and what may be typed. `store.state_entry` decides whether a value is allowed;
nothing here does.

The safety floors are described too, and cannot be edited through any of this (scope 6.3):
they are not in the profile, so there is no key to state.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from longrun.core.preferences.floors import (
    DEFAULT_FLOORS,
    MAX_TRAFFIC_TOLERANCE,
    SafetyFloors,
)
from longrun.core.preferences.store import STATABLE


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


class Axis(BaseModel):
    key: str
    label: str
    help: str
    parts: list[AxisPart]


class Floor(BaseModel):
    """One limit no preference can loosen."""

    name: str
    text: str


def _weight(part: str, label: str) -> AxisPart:
    return AxisPart(part=part, label=label, low=-1, high=1, step=0.1)


_AXES: dict[str, tuple[str, str, list[AxisPart]]] = {
    "sun": (
        "Sun",
        "-1 avoids sun, 1 seeks it, 0 reports it and scores nothing. Judged by the "
        "temperature when you get there, not the time of day.",
        [
            _weight("cool", "when it is cool"),
            _weight("hot", "when it is hot"),
            AxisPart(
                part="pivot_c", label="cool turns to hot at", unit="C", low=0, high=40, step=1
            ),
        ],
    ),
    "water_gap_max_min": (
        "Water",
        "The longest you want to go between refills.",
        [
            AxisPart(
                label="at most",
                unit="min",
                low=1,
                high=DEFAULT_FLOORS.dry_gap_hard_min,
                step=5,
            )
        ],
    ),
    "toilet_gap_max_min": (
        "Toilets",
        "The longest you want to go between toilets.",
        [AxisPart(label="at most", unit="min", low=1, step=5)],
    ),
    "carry_capacity_ml": (
        "Water carried",
        "How much you can carry between refills.",
        [AxisPart(label="carry", unit="ml", low=0, step=50)],
    ),
    "traffic_tolerance": (
        "Traffic",
        "The busiest road you accept, as a level of traffic stress: 1 is quiet, 3 is busy. "
        "Level 4 is always flagged.",
        [AxisPart(label="up to level", low=1, high=MAX_TRAFFIC_TOLERANCE, step=1)],
    ),
    "surface": (
        "Surface",
        "What you would rather run on.",
        [AxisPart(label="prefer", control="choice", choices=["paved", "dirt", "mixed"])],
    ),
    "grade": (
        "Hills",
        "The steepest sustained grades you accept, and whether you look for hills.",
        [
            AxisPart(part="max_climb_pct", label="up at most", unit="%", low=1, high=40, step=1),
            AxisPart(
                part="max_descent_pct", label="down at most", unit="%", low=1, high=40, step=1
            ),
            _weight("hills", "avoid (-1) or seek (1)"),
        ],
    ),
    "detour_tolerance_pct": (
        "Detours",
        "How much longer the run may get to be nicer.",
        [AxisPart(label="up to", unit="%", low=0, high=100, step=1)],
    ),
    "stops_tolerance": (
        "Stops",
        "Signals and stop signs you accept.",
        [AxisPart(label="up to", unit="per km", low=0, step=0.5)],
    ),
    "darkness_tolerance": (
        "Darkness",
        "Whether running unlit stretches in the dark is all right.",
        [AxisPart(label="dark is fine", control="toggle")],
    ),
    "scenery_vs_directness": (
        "Scenery",
        "-1 goes direct, 1 goes the scenic way.",
        [AxisPart(label="direct (-1) to scenic (1)", low=-1, high=1, step=0.1)],
    ),
}


def describe_axes() -> list[Axis]:
    """Every axis a runner may state, in the scope 6.3 table's order."""
    return [
        Axis(key=key, label=_AXES[key][0], help=_AXES[key][1], parts=_AXES[key][2])
        for key in STATABLE
    ]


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


def describe_entry(key: str, value: Any) -> str:
    """`water gap max min: 60`, with units, for a terminal."""
    label, _, parts = _AXES[key]
    shown = []
    for part in parts:
        held = value.get(part.part) if part.part and isinstance(value, dict) else value
        text = ("yes" if held else "no") if isinstance(held, bool) else str(held)
        shown.append(f"{part.label} {text}{f' {part.unit}' if part.unit else ''}")
    return f"{label}: {', '.join(shown)}"


__all__ = [
    "Axis",
    "AxisPart",
    "Floor",
    "describe_axes",
    "describe_entry",
    "describe_floors",
]
