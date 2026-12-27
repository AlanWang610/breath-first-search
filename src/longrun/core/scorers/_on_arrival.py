"""What is shut, or under the tide, when the runner gets there, at any start (ADR 0152).

`access_hours` and `closures` judge a line at one set of arrivals. A start is chosen among many, so
the sweep puts each candidate's own arrivals to both and reads their flags here. Nothing is worked
out from the start the plan has: a gate that is open at eight can lie before one that shuts at nine.

Both are asked in full rather than by a shorter rule of the same gates, so the table and the flags
of the plan that is then made cannot disagree. Neither asks anybody again: what an agency, a feed or
a tide gauge said is held for the pass.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from longrun.core.models.measurement import Flag, FlagKind, Tier
from longrun.core.pacing.model import eta_at_distance

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route, Segment

#: What a start can meet, by the flag that says so.
SHUT: dict[str, str] = {
    "closed_to_pedestrians": "road closed",
    "closed_on_the_line": "road said to be closed",
    "gate_shut_at_eta": "gate shut",
    "gate_closed_at_eta": "park shut",
    "tide_conflict_at_eta": "high water",
}

#: And what nobody could tell. It is no reason to take another start, and no word that it is open.
UNSURE: dict[str, str] = {
    "gate_hours_unread": "gate not known",
    "gate_hours_unknown": "park not known",
    "tide_unknown": "tide not known",
}


@dataclass(frozen=True)
class Met:
    """What one start gets to while it is shut."""

    shut: tuple[Flag, ...] = ()
    unsure: tuple[Flag, ...] = ()

    @property
    def said(self) -> str | None:
        """`gate shut at km 0.4`, one after another, or `None` where nothing is known of."""
        found = [_said(flag) for flag in (*self.shut, *self.unsure)]
        return "; ".join(dict.fromkeys(found)) or None

    @property
    def closed_roads(self) -> int:
        """Closures that fail the plan."""
        return hard_in(self.shut)

    @property
    def tidal(self) -> float:
        """How bad the ground is that the water covers. A beach is not among it (ADR 0042)."""
        return self._severity(True)

    @property
    def severity(self) -> float:
        """How bad all the rest is: gates, parks, beaches, roads that may not fail a plan."""
        return self._severity(False)

    def _severity(self, safety: bool) -> float:
        soft = (flag for flag in self.shut if flag.kind is not FlagKind.HARD)
        return round(sum(f.severity for f in soft if (f.tier is Tier.SAFETY) is safety), 3)

    def of(self, place: str) -> bool:
        """Whether this start finds a place shut, or cannot say that it is open."""
        return any(place_of(flag) == place for flag in (*self.shut, *self.unsure))


def on_arrival(
    route: Route, segments: list[Segment], ctx: ScorerContext, etas: list[datetime]
) -> Met:
    """What a run with these arrivals finds shut."""
    from longrun.core.scorers.access_hours import access_hours
    from longrun.core.scorers.closures import closures

    return met_in(
        [
            flag
            for scorer in (closures, access_hours)
            for flag in scorer(route, segments, ctx, etas).flags
        ]
    )


def met_in(flags: Collection[Flag]) -> Met:
    found = sorted(flags, key=_at)
    return Met(
        shut=tuple(f for f in found if f.reason_code in SHUT),
        unsure=tuple(f for f in found if f.reason_code in UNSURE),
    )


def hard_in(flags: Collection[Flag]) -> int:
    """How many of them fail a plan."""
    return sum(flag.kind is FlagKind.HARD for flag in flags)


def place_of(flag: Flag) -> str:
    """Which gate, stretch or closure a flag is about, the same at any start.

    A closure is known by its record: how much of it is run while it is shut moves with the start.
    The others by where they are, because one park's hours can be asked at two of its gates."""
    if flag.scorer == "closures" and flag.about:
        return flag.about
    return f"{flag.scorer}@{_at(flag):.0f}"


def _at(flag: Flag) -> float:
    return flag.ground_m[0][0] if flag.ground_m else 0.0


def _said(flag: Flag) -> str:
    what = (SHUT | UNSURE)[flag.reason_code]
    if flag.reason_code == "tide_conflict_at_eta":
        what = f"{what} on {'tidal ground' if flag.tier is Tier.SAFETY else 'a beach'}"
    return f"{what} at km {_at(flag) / 1000:.1f}"


def just_open(flag: Flag, route: Route, etas: list[datetime]) -> list[tuple[datetime, timedelta]]:
    """The starts that get past just before it shuts and just as it opens, on the whole minute, and
    the way to go on from there."""
    if flag.holds is None or not flag.ground_m:
        return []
    shut, opens = flag.holds
    minute = timedelta(minutes=1)
    out = []
    if shut is not None:
        at = shut - (eta_at_distance(route, etas, flag.ground_m[-1][1]) - etas[0])
        out.append((at.replace(second=0, microsecond=0), -minute))
    if opens is not None:
        at = opens - (eta_at_distance(route, etas, flag.ground_m[0][0]) - etas[0])
        whole = at.replace(second=0, microsecond=0)
        out.append((whole if whole == at else whole + minute, minute))
    return out


def clear_starts(
    judged: dict[datetime, Met], now: datetime, place: str
) -> tuple[datetime | None, datetime | None]:
    """The nearest starts before and after `now` that have a place open: one that finds everything
    open where there is one, and else one that finds only this open."""

    def nearest(starts: Sequence[datetime]) -> datetime | None:
        opened = [at for at in starts if not judged[at].of(place)]
        return next((at for at in opened if not judged[at].shut), next(iter(opened), None))

    return (
        nearest(sorted((at for at in judged if at < now), reverse=True)),
        nearest(sorted(at for at in judged if at > now)),
    )


__all__ = [
    "SHUT",
    "UNSURE",
    "Met",
    "clear_starts",
    "hard_in",
    "just_open",
    "met_in",
    "on_arrival",
    "place_of",
]
