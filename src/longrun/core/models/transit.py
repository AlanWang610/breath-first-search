"""A departure board: what leaves a station after a runner reaches it (scope 7.7, ADR 0065).

The answer `transit_at` gives and `transit` and `bailouts` carry. It is read from the
agency's published *schedule* - static GTFS - at the time the runner would arrive, because a
plan is made for a date ahead and a live feed describes the next hour. When the run *is* in
the next two hours and the agency publishes GTFS-realtime, the times are its predictions and
`live_at` says so; its service alerts are read up to two weeks ahead (ADR 0079).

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
    # The date is outside the window the feed's calendar covers, or the one this stop's own
    # services do: expired or not yet valid.
    "date_outside_calendar",
    # The agency's clock is not the route's on that date. Refused, not converted (ADR 0065).
    "timezone_mismatch",
    # The route's own offset is unknown (ADR 0045), so an ETA cannot be compared at all.
    "route_clock_unresolved",
    # Trips defined by headway, in a slice frozen before ADR 0079 expanded them.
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


class ServiceAlert(BaseModel):
    """An agency's own notice about a stop or a line, in force while the runner is there."""

    model_config = ConfigDict(frozen=True)

    header: str
    #: GTFS-realtime's effect in words: "no service", "detour", "unknown".
    effect: str
    #: Local wall-clock time, as every time on a board is. `None` when the agency gave none.
    since: datetime | None = None
    until: datetime | None = None
    url: str | None = None


def bound_for(route: str, headsign: str) -> str:
    """A line and where it goes. Kansas City's headsigns begin with the route's own number, and
    "27 to 27 - 27th Street" is one number too many."""
    rest = headsign.removeprefix(route).lstrip()
    if route and rest != headsign and rest.startswith("-") and rest.strip("- "):
        headsign = rest.lstrip("- ")
    return f"{route} to {headsign}"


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
    #: Minutes late against the schedule, one per entry of `next`: `None` where no prediction
    #: covers that departure and the time is the scheduled one. Empty on a board that no live
    #: feed was read for.
    late_min: list[float | None] = Field(default_factory=list)


#: From this hour a day's last departure is "tonight's", and before this one it still is.
EVENING_FROM, NIGHT_UNTIL = 18, 4


class DepartureBoard(BaseModel):
    """What leaves a station after `arrive_at`, or why that could not be read."""

    model_config = ConfigDict(frozen=True)

    #: The stop the scorer asked about; the board covers its whole station.
    stop_key: str
    #: The stop that was asked about, where the answer is of another agency's stop beside it.
    asked_key: str | None = None
    station: str | None = None
    #: When the runner reaches the stop: the ETA at the route plus the walk to it.
    arrive_at: datetime
    checked: bool
    reason_code: BoardReason | None = None
    reason: str | None = None
    #: A true statement the answer stands beside, such as a date outside the window the
    #: feed *declares* but inside the one its calendar covers (ADR 0065).
    caveat: str | None = None
    #: Why another agency at this pole could not be read, one line each: its buses and trains
    #: are not on this board, and a board that did not say so read as all there is.
    not_read: list[str] = Field(default_factory=list)
    #: At a finish: what was found at the other stops within a walk of it (ADR 0146), such as that
    #: nothing leaves the nearest one then and this board is of the next.
    others: str | None = None
    lines: list[BoardLine] = Field(default_factory=list)
    #: The first departure after the horizon when nothing falls inside it - tonight's last
    #: train, or tomorrow's first - so an empty board still says when the next one is.
    first_after: datetime | None = None
    vintage: str | None = None
    #: The feed's licence and the credit it requires, carried from the region spec through the
    #: slice so a sheet can print them without naming an agency in code (M26.11).
    licence: str | None = None
    #: Where the terms are, for a feed whose region file has a link and no name for them.
    licence_url: str | None = None
    attribution: str | None = None
    #: When the live feed behind these times was written, UTC. `None` for a schedule board.
    live_at: datetime | None = None
    #: Why a live feed that exists and could have spoken for this time was not read.
    live_reason: str | None = None
    #: Departures the agency has cancelled or will run past this stop, as "18:12 Red Line to
    #: Alewife". They are not in `lines`.
    cancelled: list[str] = Field(default_factory=list)
    alerts: list[ServiceAlert] = Field(default_factory=list)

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
            return f"no departures read: {self.reason}{self._notices()}"
        if self.lines:
            parts = [
                f"{bound_for(line.route, line.headsign)} {', '.join(line_times(line))}"
                for line in self.lines[:3]
            ]
            text = "; ".join(parts)
            if self.live_at is not None:
                text = f"live: {text}"
            if self.caveat is not None:
                text = f"{text} ({self.caveat})"
            return f"{text}{self._notices()}"
        return f"{self.nothing()}{self._notices()}"

    def nothing(self) -> str:
        """What a board with no departures on it says, and when the next one is."""
        later = f"; next {self.first_after:%a %H:%M}" if self.first_after is not None else ""
        return f"{self.reason}{later}"

    def notes(self) -> list[str]:
        """Everything true beside the times, one line each, for a sheet or a terminal."""
        said = [self.others] if self.others else []
        said += [self.caveat] if self.caveat else []
        said += [f"not on this board: {why}" for why in self.not_read]
        if self.live_at is not None:
            said.append(f"live times, from the agency's feed of {self.live_at:%H:%M} UTC")
        if self.live_reason is not None:
            said.append(f"scheduled times: {self.live_reason}")
        said += [f"cancelled: {text}" for text in self.cancelled]
        for alert in self.alerts:
            until = f" (until {alert.until:%a %d %b %H:%M})" if alert.until else ""
            said.append(f"service alert: {alert.header}{until}")
        return said

    def _notices(self) -> str:
        """Cancellations and the first alert, which change whether to walk there at all."""
        said = [f"cancelled: {self.cancelled[0]}"] if self.cancelled else []
        if self.alerts:
            more = f" (+{len(self.alerts) - 1} more)" if len(self.alerts) > 1 else ""
            said.append(f"alert: {self.alerts[0].header}{more}")
        return "".join(f"; {text}" for text in said)


def line_times(line: BoardLine) -> list[str]:
    """A line's times as text, with how late a predicted one is running."""
    late: list[float | None] = line.late_min or [None] * len(line.next)
    return [
        f"{when:%H:%M}" + (f" ({minutes:+.0f} min)" if minutes and abs(minutes) >= 1 else "")
        for when, minutes in zip(line.next, late, strict=True)
    ]


def last_said(line: BoardLine) -> str:
    """The last departure of the day, where the board knows it. A bus can stop at nine."""
    if line.last is None or any(when > line.last for when in line.next):
        # A line that runs all night has no last one: at 03:45 the 04:20 came after it.
        return ""
    evening = line.last.hour >= EVENING_FROM or line.last.hour < NIGHT_UNTIL
    return f"last {'tonight' if evening else 'today'} {line.last:%H:%M}"


__all__ = [
    "AnsweredReason",
    "BoardLine",
    "BoardReason",
    "DepartureBoard",
    "ServiceAlert",
    "UnreadReason",
    "last_said",
    "line_times",
]
