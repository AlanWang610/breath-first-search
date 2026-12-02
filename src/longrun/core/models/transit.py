"""A departure board: what leaves a station after a runner reaches it (scope 7.7, ADR 0065).

The answer `transit_at` gives and `transit` and `bailouts` carry. It is read from the
agency's published *schedule* - static GTFS - at the time the runner would arrive, because a
plan is made for a date ahead and a live feed describes the next hour. GTFS-RT is not built
(ADR 0043, amended by 0065).

**A board is an answer with a reason, never a bare list.** An empty list means two different
things - "this timetable runs nothing here that day" and "this build could not read a
timetable for that date" - and a reader who cannot tell them apart will arrange a lift they
did not need or wait for a train that is not coming. So every board carries `checked` and a
`reason_code` from a closed set, the same shape `JurisdictionAnswer` gives a closure source,
and that is what lets a scorer record coverage from it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

#: Why a board could not be read. `checked=False` on every one of these.
UnreadReason = Literal[
    # No timetable file beside the fixtures: nothing was frozen for this corridor.
    "no_timetable",
    # The stop's feed is not in the timetable, though the stop layer has it.
    "feed_not_in_timetable",
    # The feed is there and this stop is not.
    "stop_not_in_timetable",
    # The date is outside the window the feed's calendar covers: expired or not yet valid.
    "date_outside_calendar",
    # The agency's clock is not the route's on that date. Refused, not converted (ADR 0065).
    "timezone_mismatch",
    # The route's own offset is unknown (ADR 0045), so an ETA cannot be compared at all.
    "route_clock_unresolved",
    # Trips defined by headway in `frequencies.txt`, which this reader does not expand.
    "frequency_based",
    # Stop times with no time, which GTFS allows for interpolation and this does not do.
    "untimed_departures",
]

#: A board that was read and has something other than departures to say. `checked=True`.
AnsweredReason = Literal[
    # Nothing at this station runs on this date at all: a confident zero.
    "no_service_on_date",
    # Service runs, and nothing leaves within the horizon of the arrival.
    "nothing_within_horizon",
]

BoardReason = UnreadReason | AnsweredReason


class BoardLine(BaseModel):
    """One route and direction at a station, and when it next leaves."""

    model_config = ConfigDict(frozen=True)

    route: str
    mode: str
    headsign: str
    #: The next departures within the horizon, earliest first, local wall-clock time.
    next: list[datetime] = Field(default_factory=list)
    #: The last departure tonight, so "the next train is in 12 minutes" also says whether it
    #: is the last one. `None` when nothing remains today after the arrival.
    last: datetime | None = None


class DepartureBoard(BaseModel):
    """What leaves a station after `arrive_at`, or why that could not be read."""

    model_config = ConfigDict(frozen=True)

    #: The stop the scorer asked about; the board covers its whole station.
    stop_key: str
    station: str | None = None
    #: When the runner reaches the stop: the ETA at the route plus the walk to it.
    arrive_at: datetime
    checked: bool
    reason_code: BoardReason | None = None
    reason: str | None = None
    #: A true statement the answer stands beside, such as a date outside the window the
    #: feed *declares* but inside the one its calendar covers (ADR 0065).
    caveat: str | None = None
    lines: list[BoardLine] = Field(default_factory=list)
    #: The first departure after the horizon when nothing falls inside it - tonight's last
    #: train, or tomorrow's first - so an empty board still says when the next one is.
    first_after: datetime | None = None
    vintage: str | None = None
    #: The feed's licence and the credit it requires, carried from the region spec through the
    #: slice so a sheet can print them without naming an agency in code (M26.11).
    licence: str | None = None
    attribution: str | None = None

    @property
    def next_in_min(self) -> float | None:
        """Minutes from arrival to the soonest departure on the board, or `None`."""
        soonest = [line.next[0] for line in self.lines if line.next]
        if not soonest:
            return None
        return round((min(soonest) - self.arrive_at).total_seconds() / 60.0, 1)

    def summary(self) -> str:
        """One line, for a waypoint's `detail` and a sheet cell."""
        if not self.checked:
            return f"no departures read: {self.reason}"
        if self.lines:
            parts = []
            for line in self.lines[:3]:
                times = ", ".join(f"{t:%H:%M}" for t in line.next)
                parts.append(f"{line.route} to {line.headsign} {times}")
            text = "; ".join(parts)
            return text if self.caveat is None else f"{text} ({self.caveat})"
        later = f"; next {self.first_after:%a %H:%M}" if self.first_after is not None else ""
        return f"{self.reason}{later}"


__all__ = ["AnsweredReason", "BoardLine", "BoardReason", "DepartureBoard", "UnreadReason"]
