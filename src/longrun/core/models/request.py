"""What the user asked for (scope 6.1, 6.4).

Constraints are hard and distinct from preferences: a via point or an arrive-by time is
not a matter of taste and cannot be traded away by the arbitration in scope 8.4. Per-run
preference overrides ride along here too, and do not persist unless confirmed (scope 6.3).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from longrun.core.models.geometry import LatLon

EntryMode = Literal["generate", "repair"]

#: Who put a lock on the line. Scope 7.8 lets a runner lock a range and scope 8.4 makes the
#: loop lock one for them when they resolve a trade-off; only the first is theirs to take
#: back, and until M11 the two were told apart by reading `reason` prose.
LockSource = Literal["user", "loop"]


#: The longest window read as running past midnight. "22:00-02:00" is a night; "09:00-06:00"
#: is far more likely to be two hours the wrong way round than a wish to leave any time but
#: breakfast.
LONGEST_NIGHT = timedelta(hours=12)


class TimeWindow(BaseModel):
    """A range of acceptable start times, swept by `start_time_optimizer` (scope 7.7).

    One that ends earlier in the day than it begins runs past midnight, which is how a runner
    leaves the heat behind. Its day is the evening it opens, and that is the plan's date: every
    clock time read back against such a plan goes through `at`, because 00:30 is the next day.
    """

    model_config = ConfigDict(frozen=True)

    earliest: time
    latest: time

    @model_validator(mode="after")
    def _check_order(self) -> TimeWindow:
        first, last = self.on(date(2000, 1, 1))
        if last - first > LONGEST_NIGHT and self.past_midnight:
            raise ValueError("start window ends before it begins")
        return self

    @property
    def past_midnight(self) -> bool:
        return self.latest < self.earliest

    def at(self, day: date, clock: time) -> datetime:
        """The moment a start at `clock` names in the window that opens on `day`."""
        after = self.past_midnight and clock <= self.latest
        return datetime.combine(day + timedelta(days=int(after)), clock)

    def day_of(self, start: datetime) -> date:
        """The day the window that holds `start` opens: the day before, after midnight."""
        after = self.past_midnight and start.time() <= self.latest
        return start.date() - timedelta(days=int(after))

    def on(self, day: date) -> tuple[datetime, datetime]:
        """The first and last starts of the window that opens on `day`."""
        return datetime.combine(day, self.earliest), self.at(day, self.latest)


class TimeConstraints(BaseModel):
    """Hard time limits. Violations are hard flags, never soft ones (scope 8.3)."""

    model_config = ConfigDict(frozen=True)

    arrive_by: datetime | None = None
    earliest_start: datetime | None = None
    total_budget: timedelta | None = None

    @property
    def any(self) -> bool:
        """Whether the runner gave any limit at all; none is not a limit that was met."""
        return any((self.arrive_by, self.earliest_start, self.total_budget))

    def moved(self, by: timedelta) -> TimeConstraints:
        """The same limits on another day: the same time on the clock, that many days on."""
        return self.model_copy(
            update={
                "arrive_by": self.arrive_by and self.arrive_by + by,
                "earliest_start": self.earliest_start and self.earliest_start + by,
            }
        )


#: Two places along a line this near each other are one place, in metres. Distances are summed
#: from the start and rounded at the last bit, so a lock that ends where a stretch begins can say
#: that it ends 5e-12 m into it; and a way round joins the line where its coordinates are
#: rounded, which is centimetres.
TOUCH_M = 0.1


class LockedRange(BaseModel):
    """A stretch the loop may not reroute (scope 6.4).

    Set explicitly, or automatically when the user picks between alternatives — a choice
    already made should not be silently re-opened on the next iteration.
    """

    model_config = ConfigDict(frozen=True)

    start_m: float = Field(ge=0)
    end_m: float = Field(ge=0)
    reason: str | None = None
    #: Who asked for it, so that "unlock what I locked" has something to select on.
    #:
    #: `reason` will not do the job. It is free prose for the sheet - `"round 3: rerouted"`
    #: and `"chose B"` and whatever a user types - and selecting on a string the sheet is
    #: free to rephrase is how an unlock silently starts removing the wrong ranges.
    #:
    #: Defaults to `"user"` because the only place a `LockedRange` is *constructed by a
    #: runner* is `PlanRequest.locked`, which is the request and therefore theirs by
    #: definition. Everything the loop adds says so at its own call site, and there is
    #: exactly one such site - scope 8.4's auto-lock is **not** one of them: ADR 0019 gives
    #: the choice among same-tier alternatives to the runner, so a lock that records their
    #: choice is theirs and they may take it back.
    #:
    #: The residual risk is a scratchpad written before this field existed, which will
    #: rehydrate the loop's own locks as the runner's. Nothing in the tree persists one
    #: across that boundary, and a default of `None` would buy the distinction by making
    #: every consumer handle a third state forever.
    source: LockSource = "user"

    @model_validator(mode="after")
    def _check_order(self) -> LockedRange:
        if self.end_m <= self.start_m:
            raise ValueError("locked range must have positive length")
        return self

    def holds(self, start_m: float, end_m: float) -> bool:
        """Whether some of a stretch is locked. One that only touches the lock's end is not.

        The one place a lock is compared with a stretch (ADR 0123): with bare `<` a lock left by
        the round before held the gap that begins where it ends, and nobody was asked to close it.
        """
        if end_m - start_m <= 2 * TOUCH_M:
            return self.start_m < (start_m + end_m) / 2.0 < self.end_m
        return min(self.end_m, end_m) - max(self.start_m, start_m) > TOUCH_M

    def covers(self, at_m: float) -> bool:
        """Whether a place is in the lock, either end included."""
        return self.start_m - TOUCH_M <= at_m <= self.end_m + TOUCH_M


class PlanRequest(BaseModel):
    """A plan to produce, in either entry mode (scope 6.1)."""

    mode: EntryMode = "generate"
    date: date
    start: LatLon | None = None
    end: LatLon | None = None
    via: list[LatLon] = Field(default_factory=list)
    #: Points the *planner* chose so the line comes out near `target_distance_km` (ADR 0068),
    #: in the order they are run. Never the runner's: a detour may leave one behind, where a
    #: point in `via` may not be. Stored so a redraw of the plan keeps its length.
    shape_via: list[LatLon] = Field(default_factory=list)
    loop: bool = False
    start_time: time | None = None
    #: Hours from UTC at the route's location. Pinned rather than looked up: there is no
    #: timezone database in this project's dependencies, and a scorer that guesses says so.
    utc_offset_hours: float | None = None
    start_window: TimeWindow | None = None
    target_distance_km: float | None = Field(default=None, gt=0)
    distance_tolerance_pct: float = Field(default=10.0, ge=0)
    time_constraints: TimeConstraints = TimeConstraints()
    avoid_names: list[str] = Field(default_factory=list)
    avoid_polygons: list[dict[str, Any]] = Field(default_factory=list)
    locked: list[LockedRange] = Field(default_factory=list)
    overrides: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_mode(self) -> PlanRequest:
        if self.loop and self.end is None:
            # A loop ends where it starts, so naming the end is optional.
            self.end = self.start
        if self.mode == "generate" and (self.start is None or self.end is None):
            raise ValueError("generate mode needs a start and an end")
        if self.start_time and self.start_window:
            raise ValueError("give a start time or a start window, not both")
        return self
