"""The pacing curves a plan runs on (scope 6.2).

Either derived from a user's own history — grade-adjusted pace per 2% grade bin, fatigue
drift from their longest efforts, surface and descent sensitivity — or the population
defaults. The distinction is carried in `provenance` and surfaced in the plan sheet,
because scope 12 requires an extrapolated pace to be labelled as a guess.

`longest_effort_m` is the honesty mechanism: past it, the model is extrapolating beyond
anything the user has actually done, and the plan has to say so.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from longrun.core.pacing.population import (
    DEFAULT_FATIGUE_DRIFT_PCT_PER_10KM,
    DEFAULT_FLAT_SPEED_MS,
    DRIFT_FROM_M,
    FATIGUE_ONSET_M,
    MAX_DRIFT_PCT_PER_10KM,
    fatigue_factor,
    grade_factor,
)

CurveProvenance = Literal["population", "history"]

#: Multiplier applied to sustainable speed on unpaved surfaces, when no history says
#: otherwise. Scope 6.2 derives this per user from surface sensitivity.
DEFAULT_UNPAVED_FACTOR = 0.93


class RunHabits(BaseModel):
    """What a history says about how this runner runs, beyond pace (scope 6.2).

    Each is `None` when too few runs or strides said anything: a habit read off two runs is
    a coincidence, and everything here changes a plan.
    """

    model_config = ConfigDict(frozen=True)

    #: Median local start, "HH:MM", and the middle half of starts either side of it.
    #: `longrun plan` starts at this when nobody names a time.
    typical_start: str | None = None
    usual_starts: tuple[str, str] | None = None
    #: The gentlest climb, in percent, on which most strides were walked, and the median
    #: pace of those walked strides. Caps the climbs no bin measured.
    walks_from_pct: float | None = Field(default=None, gt=0)
    walk_speed_ms: float | None = Field(default=None, gt=0)
    #: Seconds standing per kilometre covered: lights, fountains, laces.
    stopped_s_per_km: float | None = Field(default=None, ge=0)


def start_or_usual(asked: str | None, curves: PacingCurves, default: str) -> tuple[str, str]:
    """The start time a plan uses, and a line saying so when nobody named one (scope 6.2)."""
    if asked:
        return asked, ""
    usual = curves.habits.typical_start
    if usual is None:
        return default, ""
    return usual, f"no start time given: {usual}, when your history says you usually start"


class PacingCurves(BaseModel):
    """Everything the pacing model needs about a particular runner."""

    model_config = ConfigDict(frozen=True)

    flat_speed_ms: float = Field(default=DEFAULT_FLAT_SPEED_MS, gt=0)
    fatigue_drift_pct_per_10km: float = Field(default=DEFAULT_FATIGUE_DRIFT_PCT_PER_10KM, ge=0)
    fatigue_onset_m: float = Field(default=FATIGUE_ONSET_M, ge=0)
    unpaved_factor: float = Field(default=DEFAULT_UNPAVED_FACTOR, gt=0, le=1.0)
    provenance: CurveProvenance = "population"

    #: Descent sensitivity: this runner's measured downhill speed as a multiple of what the
    #: population curve gives them. Applied only to descents no bin measured, so a runner
    #: with a week of gentle downhills is not handed Minetti's bonus on a steep one.
    descent_factor: float = Field(default=1.0, gt=0, le=2.0)

    #: How much faster heart rate climbs than pace falls: percent of speed-per-beat lost per
    #: 10 km on the longest efforts. `None` with no heart rate recorded.
    hr_drift_pct_per_10km: float | None = Field(default=None, ge=0)

    habits: RunHabits = RunHabits()

    #: Longest single effort in the user's history, in metres. None with no history.
    longest_effort_m: float | None = None

    #: Grade-adjusted speed per 2% grade bin, keyed by the bin's lower bound in percent.
    #: When present it overrides the Minetti curve, because a measured curve beats a
    #: population one.
    speed_by_grade_bin: dict[str, float] = Field(default_factory=dict)

    #: The elevation those bins were measured against. A plan grades its route on 3DEP
    #: terrain (scope 7.1), so `terrain` bins mean what they are applied to. `device` is
    #: what a watch recorded, and altimeter noise smears climbs into gentler bins: on a
    #: real archive a +12% climb read as 0.92 of flat speed on device elevation and 0.65
    #: on terrain, at the same stride (ADR 0024). `None` when nothing was binned.
    grade_elevation: Literal["terrain", "device"] | None = None

    #: Runs whose finish time or recording moved this curve (ADR 0095). Zero in every file:
    #: `remarks.profile_in_use` moves the curve again each time. Not written when it is zero, so
    #: a plan nobody has remarked on is stored as it was before there were remarks.
    reported_runs: int = Field(default=0, ge=0, exclude_if=lambda runs: runs == 0)

    def moved_by(self, scale: float, runs: int, longest_m: float) -> PacingCurves:
        """This curve made faster or slower throughout, by what `runs` runs took."""
        return self.model_copy(
            update={
                "flat_speed_ms": self.flat_speed_ms * scale,
                "speed_by_grade_bin": {k: v * scale for k, v in self.speed_by_grade_bin.items()},
                "longest_effort_m": max(self.longest_effort_m or 0.0, longest_m),
                "reported_runs": runs,
            }
        )

    def speed_ms(self, gradient: float, distance_m: float, unpaved: bool = False) -> float:
        """Sustainable speed at a gradient, this far into the run."""
        speed = self._grade_speed(gradient) * self._fatigue(distance_m)
        if unpaved:
            speed *= self.unpaved_factor
        return max(speed, 0.1)

    def _grade_speed(self, gradient: float) -> float:
        """Measured curve where the user has one, Minetti where they do not."""
        if self.speed_by_grade_bin:
            bin_key = f"{int(gradient * 100 // 2) * 2:+d}"
            measured = self.speed_by_grade_bin.get(bin_key)
            if measured is not None:
                return measured
        speed = self.flat_speed_ms * grade_factor(gradient)
        if gradient < 0:
            speed *= self.descent_factor
        walks_from, walking = self.habits.walks_from_pct, self.habits.walk_speed_ms
        if walks_from is not None and walking is not None and gradient * 100 >= walks_from:
            speed = min(speed, walking)
        return speed

    def _fatigue(self, distance_m: float) -> float:
        """Pace drift as far as this runner has been, and the worse of the two drifts beyond.

        Within the longest effort the measured slowdown is what happened. A runner who held
        pace there by working harder shows none, and the cost is in the heart rate - so past
        the distances they have covered, heart-rate drift takes over where it is larger, and it is
        never less there than the population's.
        """
        # Read here as well as where they are measured: a profile keeps the curves it was given.
        long_enough = self.longest_effort_m is None or self.longest_effort_m >= DRIFT_FROM_M
        pace_drift, heart_drift = DEFAULT_FATIGUE_DRIFT_PCT_PER_10KM, 0.0
        if long_enough:
            pace_drift = min(self.fatigue_drift_pct_per_10km, MAX_DRIFT_PCT_PER_10KM)
            heart_drift = min(self.hr_drift_pct_per_10km or 0.0, MAX_DRIFT_PCT_PER_10KM)
        factor = fatigue_factor(
            distance_m, drift_pct_per_10km=pace_drift, onset_m=self.fatigue_onset_m
        )
        # And everybody tires on ground they have never covered: one long run at an even pace took
        # the fatigue out of every longer plan.
        extra = max(heart_drift, DEFAULT_FATIGUE_DRIFT_PCT_PER_10KM) - pace_drift
        if extra <= 0 or self.longest_effort_m is None:
            return factor
        beyond = fatigue_factor(
            distance_m,
            drift_pct_per_10km=extra,
            onset_m=max(self.longest_effort_m, self.fatigue_onset_m),
        )
        return max(factor - (1.0 - beyond), 0.2)

    def extrapolates_beyond_history(self, distance_m: float) -> bool:
        """Whether a plan of this length is past anything the runner has done.

        Scope 6.2 puts the threshold at 50%: with no effort at least half the target
        distance, the extrapolation is unreliable and the plan must say so.
        """
        if self.longest_effort_m is None:
            return True
        if self.provenance == "population" and not self.reported_runs:
            return True
        return self.longest_effort_m < distance_m * 0.5


POPULATION_CURVES = PacingCurves()
