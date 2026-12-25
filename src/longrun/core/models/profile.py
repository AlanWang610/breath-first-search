"""The preference profile: the only place a sign is attached to a measurement (scope 6.3).

Scorers measure. This is what maps a measurement to a cost, with a user-supplied sign and
weight. Two rules are structural rather than incidental:

* **Sun is not assumed bad.** With both `sun` weights at 0 the shade fraction is reported
  and not scored. Heat stress is scored regardless, because it is physiology, not taste.
* **Safety floors are not in this model at all.** They live in `core.preferences.floors`
  precisely so that no profile edit can reach them; a user may raise a floor, never lower it.

Every entry carries provenance. `stated` beats `inferred` beats `default`, and `inferred`
comes from what a runner did (a history, ADR 0073) or said after a run (ADR 0095), at low
weight — because a preference the user asserted must never be silently overwritten by one the
system guessed.
"""

from __future__ import annotations

from datetime import date
from enum import IntEnum
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_serializer,
    field_validator,
    model_serializer,
)

from longrun.core.pacing.curves import PacingCurves
from longrun.core.routing.custom_model import NEUTRAL, CustomModelParams

#: -1..+1 throughout: negative avoids, positive seeks, 0 reports without scoring.
Weight = Annotated[float, Field(ge=-1.0, le=1.0)]


class Provenance(IntEnum):
    """Higher wins. See `PreferenceEntry.supersedes`."""

    DEFAULT = 0
    INFERRED = 1
    STATED = 2


class InferredFrom(BaseModel):
    """What the runner's own remarks after their runs say about an entry (ADR 0095).

    It never changes the entry's value, so no scorer and no router reads it. Only
    `core.plan.leaning` and the choice of a start hour do, and only to settle a draw.
    """

    model_config = ConfigDict(frozen=True)

    #: A key of `remarks.TOPICS`, or `pace`.
    topic: str
    #: The part of a value that has parts, or `None` for the whole of a plain one.
    part: str | None = None
    #: How many runs agree.
    runs: int = Field(ge=1)
    #: Which way and how strongly, from -1 to 1. 0 is noted and does not count yet.
    leaning: float = Field(default=0.0, ge=-1.0, le=1.0)
    #: Whether a plan was made with it: two runs agree.
    counts: bool = True
    #: The line a sheet, a panel and a terminal all print.
    text: str


class PreferenceEntry[T](BaseModel):
    """One profile axis, with where its value came from."""

    model_config = ConfigDict(frozen=True)

    value: T
    weight: Weight = 0.0
    provenance: Provenance = Provenance.DEFAULT
    updated: date | None = None
    #: Which parts of a `value` that has parts the runner named. Stating one part makes the
    #: whole entry `stated`, and the others are still nobody's word. Empty when not recorded.
    stated_parts: tuple[str, ...] = ()
    #: What remarks after runs say about this entry. Never in the runner's file:
    #: `remarks.profile_in_use` works it out again each time.
    inferred_from: tuple[InferredFrom, ...] = ()

    @model_serializer(mode="wrap")
    def _only_when_recorded(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """An entry with neither recorded is written as it was before there was a record."""
        written: dict[str, Any] = handler(self)
        for name in ("stated_parts", "inferred_from"):
            if not getattr(self, name):
                written.pop(name, None)
        return written

    @field_validator("provenance", mode="before")
    @classmethod
    def _name_or_number(cls, value: object) -> object:
        """Accept `stated` as well as `2`.

        Profiles are hand-edited YAML — the golden routes pin one, and scope 6.3 expects a
        user to keep their own. A file that has to say `provenance: 2` is a file whose
        diffs cannot be reviewed.
        """
        if isinstance(value, str) and not value.isdigit():
            try:
                return Provenance[value.strip().upper()]
            except KeyError:
                names = ", ".join(p.name.lower() for p in Provenance)
                raise ValueError(f"unknown provenance {value!r}; expected one of {names}") from None
        return value

    @field_serializer("provenance")
    def _as_name(self, value: Provenance) -> str:
        """Write the name, symmetrically with `_name_or_number` reading it.

        The reader has accepted `stated` since M1 and the writer emitted `2` regardless, so
        every `plan.json` this project has produced records provenance as an integer — and
        `Plan.profile`, `Scratchpad.profile` and `GET /api/profile` all carry it. A UI
        rendering "which of these did you say yourself" got a `0`, which is the shape scope
        6.3's whole distinction collapses to when nobody can read it.

        `Provenance` stays an `IntEnum` because `supersedes` compares it and the ordering
        *is* the rule. Only the serialisation changes.
        """
        return value.name.lower()

    def supersedes(self, other: PreferenceEntry[T]) -> bool:
        """Whether this entry may overwrite `other` (scope 6.3)."""
        return self.provenance >= other.provenance


class SunPreference(BaseModel):
    """Weight applied below/above `pivot_c`, using temperature at ETA (scope 6.3).

    Deliberately not split by time of day: "sun in the morning" means "sun when it is
    cool", and the temperature at arrival is already known from pacing + microclimate.
    Seasonal and heat-acclimation cases fit the same three numbers.
    """

    model_config = ConfigDict(frozen=True)

    cool: Weight = 0.0
    hot: Weight = 0.0
    pivot_c: float = 22.0


class GradePreference(BaseModel):
    """Sustained grade limits in percent, plus whether hills are sought or avoided."""

    model_config = ConfigDict(frozen=True)

    max_climb_pct: float = Field(default=10.0, gt=0)
    max_descent_pct: float = Field(default=10.0, gt=0)
    hills: Weight = 0.0


SurfaceKind = Literal["paved", "dirt", "mixed"]


class FittedRouting(BaseModel):
    """Scope 7.1's six multipliers as fitted to one runner's answers, and what they beat.

    The vector is the routing half of a preference; the rest is the record a plan sheet
    needs to say where it came from. `longrun tune --save` writes it, and only when every
    gate ADR 0051 sets has passed, so a profile holding a non-neutral vector is one a
    person chose to adopt - a fit never adopts itself.

    The date is the entry's `updated`, not a field here: one date, kept where every other
    axis keeps its own.
    """

    model_config = ConfigDict(frozen=True)

    params: CustomModelParams = NEUTRAL
    #: Whose answers. ADR 0021: a vector is fitted for one runner, never globally.
    labeler: str | None = None
    #: Real pairs the fit saw.
    pairs: int = 0
    #: Held-out agreement, the fit's and NEUTRAL's on the same folds, with the 95% Wilson
    #: interval on the fit's. ADR 0021's bar is the interval's floor above NEUTRAL.
    held_out: float | None = None
    held_out_interval: tuple[float, float] | None = None
    neutral_held_out: float | None = None
    #: ADR 0020's deferred pass, run before saving: pairs re-drawn with this vector, and how
    #: many came back on the line the runner chose and on the one they turned down.
    rerouted: int | None = None
    followed_chosen: int | None = None
    followed_rejected: int | None = None


class PreferenceProfile(BaseModel):
    """The scope 6.3 table. Persisted as versioned YAML at ~/.longrun/profile.yaml."""

    version: int = 1
    sun: PreferenceEntry[SunPreference] = PreferenceEntry(value=SunPreference())
    water_gap_max_min: PreferenceEntry[float] = PreferenceEntry(value=90.0)
    toilet_gap_max_min: PreferenceEntry[float] = PreferenceEntry(value=150.0)
    carry_capacity_ml: PreferenceEntry[float] = PreferenceEntry(value=500.0)
    traffic_tolerance: PreferenceEntry[int] = PreferenceEntry(value=2)
    surface: PreferenceEntry[SurfaceKind] = PreferenceEntry(value="mixed", weight=0.1)
    grade: PreferenceEntry[GradePreference] = PreferenceEntry(value=GradePreference())
    detour_tolerance_pct: PreferenceEntry[float] = PreferenceEntry(value=10.0)
    stops_tolerance: PreferenceEntry[float] = PreferenceEntry(value=3.0)
    darkness_tolerance: PreferenceEntry[bool] = PreferenceEntry(value=False)
    scenery_vs_directness: PreferenceEntry[float] = PreferenceEntry(value=0.0)
    #: Scope 6.3's table has listed this since the first draft and the model has never had
    #: it, so a history-derived curve had nowhere to live and `pacing_model`'s `curves`
    #: argument was never passed by anything.
    #:
    #: Two provenance vocabularies meet here and they answer different questions.
    #: `PacingCurves.provenance` is "population" or "history" - *what measured this*.
    #: `PreferenceEntry.provenance` is DEFAULT/INFERRED/STATED - *who said so*. A measured
    #: curve is INFERRED on the outside and "history" on the inside: derived, and therefore
    #: overridable by a runner who says otherwise, which is scope 6.3's rule that `stated`
    #: always beats `inferred`.
    pacing: PreferenceEntry[PacingCurves] = PreferenceEntry(value=PacingCurves())
    #: The vector the router draws this runner's lines with (scope 7.1). NEUTRAL until a
    #: fit is saved, which is ADR 0021's "the default for the runner it was fitted for" and
    #: the only way a non-neutral vector reaches a plan without a flag asking for one.
    #: `inferred` when `tune --save` writes it: derived from the runner's answers, like the
    #: pacing curve above, and so overridden by anything they state.
    routing: PreferenceEntry[FittedRouting] = PreferenceEntry(value=FittedRouting())

    @property
    def scores_sun(self) -> bool:
        """False when both weights are 0: shade is then reported, never costed."""
        return self.sun.value.cool != 0.0 or self.sun.value.hot != 0.0
