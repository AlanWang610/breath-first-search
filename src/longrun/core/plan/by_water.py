"""A way past water, for a run that goes too long without it (scope 8.1 step 6, 8.3; ADR 0137).

Every other flag is about ground, and what helps is to stay off it. A gap in the water is about
what the line does not pass, so closing the street it begins on helps nobody: the line has to go
*to* something. This module says what to: the mapped place, open when the run gets there, that
breaks the gap best for the metres it takes. The router then draws the line through it, and the
arbitration of scope 8.4 decides as it does of any other way.

Whether a stop is worth trying is asked of the scorer's own limits (`limits_of`, `judged`), so
nothing is scored that could not take the flag off or make it milder. Whether it did is asked of
the scorer again, on the new line. A gap longer than twice its limit has no single stop that
brings both halves under it, and none that the scorer would call better; such a gap is asked to go
by two or three at once, each its own short way off the line and back, scored as one line.

Toilets are the same question with another limit, and are answered by the same code.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely

from longrun.core.data.cache import CacheMiss
from longrun.core.geo.gpx import haversine_m, off_line_m
from longrun.core.models.geometry import LatLon, Pin, Route
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult
from longrun.core.models.plan import TOO_SMALL_TO_SAY, Attempt
from longrun.core.routing.avoid import drawn_ground
from longrun.core.routing.base import NoRouteError, RouterUnavailable
from longrun.core.routing.spurs import without_spurs
from longrun.core.scorers.resupply_schedule import (
    GAP_CODES,
    Limits,
    hottest,
    judged,
    limits_of,
    off_the_line,
)
from longrun.core.scorers.services import DEFAULT_BUFFER_M

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.waypoint import WaypointKind
    from longrun.core.plan.scratchpad import Scratchpad
    from longrun.core.routing.base import CostingModel, Router
    from longrun.core.scorers.services import Service

#: How far off the line a stop may be, in a straight line. There and back by the streets that is
#: up to three kilometres, and nobody goes further out of their way for a drink.
REACH_M = 1000.0

#: How many stops one way may go by, where fewer do not help. Three break a gap four times
#: the limit.
MOST_AT_ONCE = 3

#: How much of a gap may be left in one piece by a stop that takes no flag off and only makes them
#: milder. A toilet 1.5 km into 39 in the Ozarks cost three passes to find that out (ADR 0137).
LEFT_WHOLE = 0.75

#: Metres by the streets for each metre in a straight line, to tell how long the trip takes
#: before anything is drawn. Nine taps in Phoenix were 1.0 to 2.6 (ADR 0137).
BY_STREET = 1.5

#: How far either side of where the line is nearest a stop it is asked to leave and join again,
#: beside the margin every way has. At nothing, the answer is out to the stop and back. At this,
#: a street over that goes by it: 726 m off a line in Phoenix, the one added 1,795 m and the
#: other 478.
LEAVES_WITHIN_M = (0.0, 1250.0)

#: How far apart along the line two stops of one way are at least, so that the way off for the one
#: has ended before the other's begins: the wider reach of each, and the margin.
APART_M = 2 * LEAVES_WITHIN_M[-1] + 1000.0


@dataclass(frozen=True)
class Stop:
    """A place to go by, and the gap it is for."""

    flag: Flag
    place: Service
    #: Where on the line it is left for the stop, and how far that is in a straight line.
    at_m: float
    off_m: float

    @property
    def position(self) -> LatLon:
        return LatLon(lat=self.place.lat, lon=self.place.lon)

    @property
    def text(self) -> str:
        """`water 289 m off the line at km 17.9`, for the sheet."""
        return f"{self.place.category} {self.off_m:.0f} m off the line at km {self.at_m / 1000:.1f}"


#: What tells one place from another.
_Key = tuple[str, float, float]


def said(stops: Sequence[Stop]) -> str | None:
    """What a way goes by, for the sheet, or `None` where it goes by nothing."""
    return " and ".join(stop.text for stop in stops) or None


def is_gap(flag: Flag) -> bool:
    return flag.reason_code in GAP_CODES and len(flag.ground_m) == 1


@dataclass
class Stops:
    """What one plan has asked about, so that no stop is asked for twice."""

    ctx: ScorerContext
    asked: set[_Key] = field(default_factory=set)
    #: What there was for each gap of the line as it stands.
    _found: dict[Any, tuple[list[tuple[Stop, ...]], str | None]] = field(default_factory=dict)
    _on: Route | None = None

    def next_for(self, flag: Flag, pad: Scratchpad) -> tuple[Stop, ...]:
        """The best stop nobody has asked for that would break this gap, in the order of the line
        where it takes several. Empty with none left."""
        if not is_gap(flag) or pad.route is None:
            return ()
        ways, _ = self._stops(flag, pad, frozenset(self.asked))
        return next(iter(ways), ())

    def has_asked(self, category: WaypointKind) -> bool:
        return any(kind == category for kind, *_ in self.asked)

    def ask(self, stops: Iterable[Stop]) -> None:
        self.asked.update(_key_of(stop.place) for stop in stops)

    def forget(self) -> None:
        """At another hour other places are open."""
        self.asked.clear()
        self._on = None

    def none_for(self, pad: Scratchpad, *, round: int) -> list[Attempt]:
        """A record for each gap of the line as it is that there is no stop for, of those that
        nothing was tried on. One there was no time or no try left for has a stop, and is not here.
        """
        out: list[Attempt] = []
        for flag in (f for r in pad.results for f in r.flags if is_gap(f)):
            if pad.route is None or tried_for(flag, [*pad.attempts, *out]):
                continue
            ways, best = self._stops(flag, pad, frozenset())
            if not ways:
                start_m, end_m = flag.ground_m[0]
                out.append(
                    Attempt(
                        round=round,
                        segment_id=flag.segment_id,
                        start_m=start_m,
                        end_m=end_m,
                        scorer=flag.scorer,
                        reason_code=flag.reason_code,
                        tier=flag.tier,
                        outcome="no_stop",
                        past=best,
                    )
                )
        return out

    def _stops(
        self, flag: Flag, pad: Scratchpad, but: AbstractSet[_Key]
    ) -> tuple[list[tuple[Stop, ...]], str | None]:
        if self._on is not pad.route:
            self._found.clear()
            self._on = pad.route
        # The locks too: a round locks what it moved.
        locks = tuple((k.start_m, k.end_m) for k in pad.locked)
        key = (flag.reason_code, flag.ground_m, locks, but)
        if key not in self._found:
            self._found[key] = _worth_trying(flag, pad, self.ctx, but)
        return self._found[key]


def _key_of(place: Service) -> _Key:
    return place.category, place.lat, place.lon


def _worth_trying(
    flag: Flag, pad: Scratchpad, ctx: ScorerContext, but: AbstractSet[_Key]
) -> tuple[list[tuple[Stop, ...]], str | None]:
    """The stops near a gap that would leave it fewer or milder flags, the best first. Where none
    does alone, the fewest that do together. Where nothing does, what splits the gap best anyway:
    the sheet names it, because a runner may want half of five hours when no rule is met by it.

    Best is the shortest wait for water that is left, with the minutes the trip takes added: a tap
    in the very middle and a kilometre off is no better than one nearby ten minutes from it.
    """
    route, etas = pad.route, pad.etas
    assert route is not None
    category = GAP_CODES[flag.reason_code]
    start_m, end_m = flag.ground_m[0]
    cum = [p.cum_dist_m for p in route.points]

    def minutes(at_m: float) -> float:
        at = min(bisect_left(cum, at_m), len(etas) - 1)
        return (etas[at] - etas[0]).total_seconds() / 60.0

    start_min, end_min = minutes(start_m), minutes(end_m)
    if end_min <= start_min or end_m <= start_m:
        return [], None
    wbgt = hottest(pad.results, pad.segments, etas, start_min, end_min)
    limits = limits_of(category, ctx, wbgt)
    gap = end_min - start_min
    hard_now, flags_now, severity_now = _weight([gap], limits)
    metres_a_minute = (end_m - start_m) / gap
    held = [(lock.start_m, lock.end_m) for lock in pad.locked]
    closed = [drawn_ground(area) for area in pad.request.avoid_polygons]

    def helps(parts: Sequence[float]) -> bool:
        hard, flags, severity = _weight(parts, limits)
        fewer = hard < hard_now or (hard == hard_now and flags < flags_now)
        milder = hard == hard_now and severity < severity_now - TOO_SMALL_TO_SAY
        return fewer or (milder and max(parts) <= LEFT_WHOLE * gap)

    #: Each with the minutes into the gap it is left at, and how long it takes to walk over.
    near: list[tuple[float, float, Stop]] = []
    for place in off_the_line(route, etas, ctx, flag.ground_m[0], category, REACH_M):
        if _key_of(place) in but or any(
            shapely.intersects_xy(ground, place.lon, place.lat) for ground in closed
        ):
            continue
        for at_m, off_m in _leaves_at(place, route, held, start_m, end_m):
            walk = off_m * BY_STREET / metres_a_minute
            near.append((minutes(at_m) - start_min, walk, Stop(flag, place, at_m, off_m)))
    near.sort(key=lambda each: (each[0], each[1], each[2].place.lat, each[2].place.lon))
    alone = [
        (max(parts) + 2 * walk, max(parts), stop, helps(parts))
        for at_min, walk, stop in near
        for parts in [(at_min + walk, gap - at_min + walk)]
    ]
    alone.sort(key=lambda each: each[0])
    ways: list[tuple[Stop, ...]] = [(stop,) for _, _, stop, better in alone if better]
    if ways:
        return ways, None
    for wanted in range(2, MOST_AT_ONCE + 1):
        parts, together = _together(near, gap, wanted)
        if together and helps(parts):
            return [together], None
    if alone and alone[0][1] <= LEFT_WHOLE * gap:
        _, left, stop, _ = alone[0]
        return [], f"{stop.text}, which leaves {left:.0f} min"
    return [], None


def _together(
    near: Sequence[tuple[float, float, Stop]], gap: float, wanted: int
) -> tuple[list[float], tuple[Stop, ...]]:
    """So many stops that leave the shortest longest wait, with the waits, or nothing.

    `near` is in the order of the line. Two whose ways off it would run into each other are no two
    stops: they are at least a way's own reach apart.
    """
    # For each place, the best way to have got there with so many stops made: its longest wait and
    # the metres it is off the line, then the waits, then the stops.
    Best = tuple[float, float, list[float], tuple[Stop, ...]]
    best: list[Best | None] = [(at + walk, walk, [at + walk], (s,)) for at, walk, s in near]
    for _ in range(wanted - 1):
        after: list[Best | None] = []
        for at, walk, stop in near:
            ways: list[Best] = []
            for (from_min, back, last), before in zip(near, best, strict=True):
                if before is None or stop.at_m - last.at_m < APART_M:
                    continue
                wait = at - from_min + back + walk
                longest, walked, waits, stops = before
                ways.append((max(longest, wait), walked + walk, [*waits, wait], (*stops, stop)))
            after.append(min(ways, key=lambda each: each[:2], default=None))
        best = after
    ends: list[Best] = []
    for (at, walk, _), way in zip(near, best, strict=True):
        if way is not None:
            left = gap - at + walk
            ends.append((max(way[0], left), way[1], [*way[2], left], way[3]))
    if not ends:
        return [], ()
    _, _, waits, stops = min(ends, key=lambda each: each[:2])
    return waits, stops


def _weight(gaps: Iterable[float], limits: Limits) -> tuple[int, int, float]:
    """The hard flags these gaps would have, how many in all, and how severe together."""
    flags = [each for gap in gaps if (each := judged(gap, limits)) is not None]
    hard = sum(kind is FlagKind.HARD for kind, _ in flags)
    return hard, len(flags), sum(severity for _, severity in flags)


def _leaves_at(
    place: Service, route: Route, held: Sequence[tuple[float, float]], start_m: float, end_m: float
) -> list[tuple[float, float]]:
    """Where the line may be left for a place, and how far off that is: where it is nearest, or
    the ends of the locked range that is there."""
    inside = [lock for lock in held if lock[0] < place.cum_m < lock[1]]
    if not inside:
        return [(place.cum_m, place.offset_m)]
    ends = [min(a for a, _ in inside), max(b for _, b in inside)]
    out = []
    for at_m in ends:
        if not start_m < at_m < end_m or any(a < at_m < b for a, b in held):
            continue
        lat, lon = _place_on(route, at_m)
        off_m = haversine_m(lat, lon, place.lat, place.lon)
        if off_m <= REACH_M:
            out.append((at_m, off_m))
    return out


def _place_on(route: Route, at_m: float) -> tuple[float, float]:
    cum = [p.cum_dist_m for p in route.points]
    lat = float(np.interp(at_m, cum, [p.lat for p in route.points]))
    return lat, float(np.interp(at_m, cum, [p.lon for p in route.points]))


def drawn_through(
    router: Router,
    between: Route,
    stop: Stop,
    areas: list[dict[str, Any]],
    costing: CostingModel | None,
    ctx: ScorerContext,
) -> list[Route]:
    """The router's way from one end of `between` to the other by the stop, or none.

    A dead end up to the stop is the point of it and stays. None where the way ends further from
    the place than the scorer counts, which is what a tap inside a fence looks like.
    """
    first, last = between.points[0], between.points[-1]
    ends = [Pin(lat=p.lat, lon=p.lon) for p in (first, last)]
    try:
        way = router.route(
            [ends[0], stop.position, ends[1]], avoid_polygons=areas or None, custom_model=costing
        )
    except (NoRouteError, RouterUnavailable):
        return []
    except CacheMiss:
        # Offline on the runner's own cache a plan is followed or fails (ADR 0116). A recording
        # from before there was such a question has no answer to it, and is no worse for that.
        if ctx.from_own_cache:
            raise
        return []
    near = min(way.points, key=lambda p: haversine_m(p.lat, p.lon, *_at(stop)))
    if off_line_m(way.points, *_at(stop)) > DEFAULT_BUFFER_M:
        return []
    return [without_spurs(way, keep=[LatLon(lat=near.lat, lon=near.lon)])]


def _at(stop: Stop) -> tuple[float, float]:
    return stop.place.lat, stop.place.lon


# --- what the sheet says -----------------------------------------------------


def of_a_gap(attempt: Attempt) -> bool:
    """Whether a try was for a gap, and so for none of the other flags on those kilometres."""
    return attempt.reason_code in GAP_CODES


def tried_for(flag: Flag, attempts: Iterable[Attempt]) -> list[Attempt]:
    """The tries on a gap: for the same thing, and on ground the gap is still over."""
    if not is_gap(flag):
        return []
    (start_m, end_m), category = flag.ground_m[0], GAP_CODES[flag.reason_code]
    return [
        each
        for each in attempts
        if GAP_CODES.get(each.reason_code or "") == category
        and each.start_m is not None
        and each.end_m is not None
        and each.start_m < end_m
        and each.end_m > start_m
    ]


#: How the line about a way past water that was not taken begins, and is found again.
NOT_TAKEN_SAID = "No way past water was taken"


def water_not_taken(results: Iterable[ScorerResult], attempts: Sequence[Attempt]) -> list[str]:
    """For each stretch past the hard limit without water, what came of looking for a way by some.

    Beside the warning that says how long it is and where the nearest is. Read off the line as it
    is, like the ways round that were too long (`lengths.not_taken`).
    """
    out = []
    for flag in (f for r in results for f in r.flags):
        if not is_gap(flag) or flag.kind is not FlagKind.HARD:
            continue
        tried = [each for each in tried_for(flag, attempts) if each.outcome != "rerouted"]
        if not tried:
            continue
        start_m, end_m = flag.ground_m[0]
        came_of = "; ".join(dict.fromkeys(_came_of(each) for each in tried))
        where = f"km {start_m / 1000:.1f} to {end_m / 1000:.1f}"
        out.append(f"{NOT_TAKEN_SAID} for {where}: {came_of}.")
    return out


def _came_of(attempt: Attempt) -> str:
    if attempt.outcome == "no_stop":
        return no_stop_said(attempt)
    by = f"by {attempt.past}" if attempt.past else "one way"
    if not attempt.options:
        return f"{by}, the router had none"
    option = attempt.options[0]
    return f"{by} the run is {option.length_delta_m:+.0f} m and {option.difference}"


def no_stop_said(attempt: Attempt) -> str:
    """Why nothing was tried on a gap that was looked at. How far the nearest is, the flag says."""
    why = (
        f"no stop within {REACH_M / 1000:g} km of the line, open when the run gets there, brings "
        f"it under the limit, nor up to {MOST_AT_ONCE} together"
    )
    return f"{why}; the best split is {attempt.past}" if attempt.past else why


__all__ = [
    "LEAVES_WITHIN_M",
    "MOST_AT_ONCE",
    "NOT_TAKEN_SAID",
    "REACH_M",
    "Stop",
    "Stops",
    "drawn_through",
    "is_gap",
    "no_stop_said",
    "of_a_gap",
    "said",
    "tried_for",
    "water_not_taken",
]
