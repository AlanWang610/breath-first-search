"""What changed between two routes, and between two scorings (scope 7.8).

Named in three docstrings since M1 and written nowhere until M5.7. Scope 7.8 says it is
"used for trade-off presentation and iteration review", which is what it is shaped for:
the question a reader has is *where* two routes disagree and by how much, not whether they
are byte-identical.

Distances are measured along each route rather than between corresponding points, because
the two point lists are not corresponding - a reroute changes the count, and a matched
route changes it again.

**`result_diff` is the other half, and it is the one a refresh needs.** `core/plan`'s own
module docstring has described this file as *"route_diff with per-difference score deltas"*
since M1; only the geometry half was ever built. A refresh does not re-route - it passes no
router, so the line is identical by construction - which makes `route_diff` on one provably
vacuous: it returns "same line; +0 m" every time, after comparing every point of one route
against every point of the other. Worse than useless, because a reader who sees "same line"
beside a refresh may conclude nothing changed when the trail has just closed. What a refresh
changes is *time*, so what it reports has to be measured over flags, not over geometry.

**`plan_diff` puts the two together** (M34): each place the lines part company, with what
every scorer says differently *there*. That is scope 7.8's "per-difference score deltas",
and it needs two plans, because a GPX file carries no scores.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import shapely
from numpy.typing import NDArray

from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import FlagKind, ScorerResult, Tier
from longrun.core.models.plan import ScoreDelta, delta_lines
from longrun.core.plan.unverified import UNVERIFIED
from longrun.core.scorers.kept import names_of, renewed, scored, went_silent

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.plan import Plan

#: How far apart two routes must be, laterally, before this calls it a difference. Below
#: this they are the same street: a matched route is snapped to the graph and a routed one
#: is not, so two readings of the same line differ by metres.
SAME_LINE_M = 25.0

_M_PER_DEGREE = 111_195.0


#: How the ground two routes share is run by the second, beside the first.
Order = Literal["same", "other way", "mixed"]

_ORDER_SAID: dict[Order, str] = {
    "same": "",
    "other way": ", run the other way",
    "mixed": ", not run in the same order",
}


@dataclass(frozen=True)
class DiffSpan:
    """One stretch where the two routes are not on the same line."""

    start_m: float
    end_m: float
    max_offset_m: float

    @property
    def length_m(self) -> float:
        return self.end_m - self.start_m


@dataclass(frozen=True)
class Added:
    """Ground only the second route runs, where every point of the first is still on the second.

    An out-and-back to a new waypoint is the common one, and another way home from the turn of
    an out-and-back is the other: the way out covers the way home that was left. No `DiffSpan`
    can show either.
    """

    #: Where on the first route the second leaves it and comes back: one place, for a spur, and
    #: what it runs instead of, for a way home.
    start_m: float
    end_m: float
    #: How much the second runs there.
    length_m: float
    max_offset_m: float

    @property
    def length_delta_m(self) -> float:
        return self.length_m - (self.end_m - self.start_m)

    @property
    def replaces(self) -> bool:
        """Whether it is run instead of a stretch of the first, and not beside all of it."""
        return self.end_m - self.start_m > SAME_LINE_M


@dataclass(frozen=True)
class RouteDiff:
    """Two routes, compared."""

    length_delta_m: float
    spans: list[DiffSpan] = field(default_factory=list)
    #: How much of the first route the second one also runs, 0 to 1.
    shared_fraction: float = 1.0
    added: list[Added] = field(default_factory=list)
    #: Whether the ground both run is run in one order. In `other way`, all of it is run from the
    #: finish to the start, and the second's stretches lie along it in that order. In `mixed`,
    #: some of it is: one loop of two the other way round, or a lap more.
    order: Order = "same"

    @property
    def same_line(self) -> bool:
        """Whether the two are one run, and not only on the same streets."""
        return (
            not self.spans
            and not self.added
            and self.order == "same"
            and abs(self.length_delta_m) <= SAME_LINE_M
        )

    def summary(self) -> str:
        if not self.spans and not self.added:
            # Two laps of one loop are on one line and are not one run.
            same = "same line" if self.same_line else "same streets"
            said = _ORDER_SAID[self.order]
            if self.order == "mixed" and abs(self.length_delta_m) > SAME_LINE_M:
                said = ""  # A lap more says so by its length.
            return f"{same}{said}; {self.length_delta_m:+.0f} m"
        parts = ["run the other way"] if self.order == "other way" else []
        if self.spans:
            over = sum(s.length_m for s in self.spans) / 1000
            parts.append(f"{len(self.spans)} difference(s) over {over:.2f} km")
        if self.added:
            new = sum(s.length_m for s in self.added) / 1000
            parts.append(f"{len(self.added)} stretch(es) added, {new:.2f} km")
        if self.order == "mixed":
            parts.append("the rest not all run in the same order")
        return f"{'; '.join(parts)}; {self.length_delta_m:+.0f} m overall"


def route_diff(a: Route, b: Route, *, tolerance_m: float = SAME_LINE_M) -> RouteDiff:
    """Where `a` and `b` part company, measured along `a`, and what `b` adds beside it."""
    return _compared(a, b, tolerance_m)[0]


#: A stretch of the first route, the stretch of the second that stands in for it, how far
#: apart they are, and whether only the second's side showed it.
_Pair = tuple[float, float, float, float, float, bool]


def _compared(a: Route, b: Route, tolerance_m: float) -> tuple[RouteDiff, list[_Pair]]:
    if _same_points(a, b):
        return RouteDiff(length_delta_m=0.0), []
    lines = _Line(a), _Line(b)
    first, second = _side(*lines, tolerance_m), _side(*lines[::-1], tolerance_m)
    pairs, order = _paired(first, second, tolerance_m)
    diff = RouteDiff(
        length_delta_m=b.length_m - a.length_m,
        spans=first.spans,
        shared_fraction=float(first.on.mean()),
        added=[
            Added(start_m=start, end_m=end, length_m=b_end - b_start, max_offset_m=offset)
            for start, end, b_start, b_end, offset, only_b in pairs
            if only_b
        ],
        order=order,
    )
    return diff, pairs


@dataclass(frozen=True)
class _Side:
    """One of two routes, read against the other."""

    line: _Line
    #: How far each of its points is from the other, and whether that is on it.
    away: NDArray[np.float64]
    on: NDArray[np.bool_]
    #: Every stretch of it that is off the other's line.
    spans: list[DiffSpan]

    @property
    def length_m(self) -> float:
        return float(self.line.along[-1])

    def off_m(self, at: Any) -> Any:
        """How many of its metres up to each of these places are off the other's line."""
        off = ~(self.on[:-1] & self.on[1:])
        return np.interp(at, self.line.along, np.append(0.0, np.cumsum(self.line.metres * off)))

    def within(self, at_m: float) -> bool:
        """Whether a place along it is inside a stretch that is off the other, and not its end."""
        last = bisect_left(self.spans, at_m - 0.01, key=lambda span: span.start_m) - 1
        return last >= 0 and at_m < self.spans[last].end_m - 0.01

    def worst_m(self, start_m: float, end_m: float) -> float:
        """How far from the other the points off it get inside a stretch: 0 where none is off."""
        along = self.line.along
        inside = ~self.on & (along >= start_m) & (along <= end_m)
        return float(self.away[inside].max(initial=0.0))

    def ends(self) -> list[int]:
        """The points its stretches begin and end at, where those are on the other line.

        One at an end of the line that is off the other has no place there.
        """
        at = {m for span in self.spans for m in (span.start_m, span.end_m)}
        return [i for i, m in enumerate(self.line.along.tolist()) if m in at and self.on[i]]


def _side(line: _Line, other: _Line, tolerance_m: float) -> _Side:
    away = other.away_m(line.lonlat)
    on = away <= tolerance_m
    return _Side(line=line, away=away, on=on, spans=_departures(line, away, on))


def _departures(line: _Line, away: NDArray[np.float64], on: NDArray[np.bool_]) -> list[DiffSpan]:
    """Each run of points that are off the other line, from the last on it to the next."""
    spans = []
    off = np.flatnonzero(~on)
    for each in np.split(off, np.flatnonzero(np.diff(off) > 1) + 1) if len(off) else ():
        before, after = max(each[0] - 1, 0), min(each[-1] + 1, len(on) - 1)
        spans.append(
            DiffSpan(
                start_m=float(line.along[before]),
                end_m=float(line.along[after]),
                max_offset_m=float(away[each].max()),
            )
        )
    return spans


def _same_points(a: Route, b: Route) -> bool:
    """The same line exactly, which is what most comparisons in a refresh or a list are."""
    return len(a.points) == len(b.points) and all(
        p.lat == q.lat and p.lon == q.lon for p, q in zip(a.points, b.points, strict=True)
    )


class _Line:
    """A route to measure from: how far a point is from it, and where along it that point is.

    One measure for both. They had each their own scale, so a point 24.9996 m away was on the
    line for one and nowhere along it for the other (ADR 0147).
    """

    def __init__(self, route: Route) -> None:
        lat = route.points[0].lat
        self.scale = np.array([np.cos(np.radians(lat)) * _M_PER_DEGREE, _M_PER_DEGREE])
        self.lonlat = [(p.lon, p.lat) for p in route.points]
        corners = np.array(self.lonlat) * self.scale
        self.along = np.array([p.cum_dist_m for p in route.points])
        self.begins, self.steps = corners[:-1], np.diff(corners, axis=0)
        self.metres = np.diff(self.along)
        lengths = (self.steps**2).sum(axis=1)
        self.lengths = np.where(lengths > 0, lengths, 1.0)
        self.edges = shapely.STRtree(
            shapely.linestrings(np.stack([corners[:-1], corners[1:]], axis=1))
        )

    def away_m(self, lonlat: Sequence[tuple[float, float]]) -> NDArray[np.float64]:
        """How far each `(lon, lat)` is from the line.

        From the *line*, not from its nearest point: a hand-drawn GPX with a kilometre between
        points is the same street as the densified copy of it, and point-to-point called every
        metre between two of its points a difference.
        """
        spots = shapely.points(np.array(lonlat) * self.scale)
        (asked, _), found = self.edges.query_nearest(spots, return_distance=True, all_matches=False)
        away = np.empty(len(lonlat))
        away[asked] = found
        return away

    def places(
        self, lonlat: Sequence[tuple[float, float]], within_m: float = SAME_LINE_M
    ) -> list[list[float]]:
        """For each `(lon, lat)`, every place along the line where it comes by it.

        Whether a point is on the line is for `away_m` to say. One that is has a place here,
        however little is between it and `within_m`.
        """
        out: list[list[float]] = [[] for _ in lonlat]
        if not out:
            return out
        spots = np.array(lonlat) * self.scale
        which, edge = self.edges.query(
            shapely.points(spots), predicate="dwithin", distance=within_m + 0.001
        )
        order = np.lexsort((edge, which))
        which, edge = which[order], edge[order]
        begins, steps = self.begins[edge] - spots[which], self.steps[edge]
        part = np.clip(-(begins * steps).sum(axis=1) / self.lengths[edge], 0, 1)
        away = np.hypot(*(begins + part[:, None] * steps).T)
        at = self.along[edge] + part * self.metres[edge]
        # Each time the line comes by is a run of edges within reach. The closest it comes there
        # is where the point is; past the turn of an out-and-back that is so twice.
        apart = np.flatnonzero((np.diff(which) > 0) | (np.diff(edge) > 1)) + 1
        for each in np.split(np.arange(len(edge)), apart) if len(edge) else ():
            closest = away[each].min() + 1.0
            out[which[each[0]]] += [float(at[i]) for i in each if away[i] <= closest]
        return out


def place_along(route: Route, lat: float, lon: float, near_m: float) -> float | None:
    """Where on `route` a point lies, or `None` when the route does not pass it.

    `near_m` is where it is expected. An out-and-back passes every place twice, and the
    nearest point alone would put the way home on the way out.

    On the line and not at one of its points: in the middle of a long straight bridge there is
    none within reach, and a detour that left from there was said to leave at the start.
    """
    found = places_along(route, lat, lon)
    return min(found, key=lambda place: abs(place - near_m)) if found else None


def places_along(route: Route, lat: float, lon: float) -> list[float]:
    """Every place along `route` where it passes a point: two of them on an out-and-back."""
    return places_on(route)(lat, lon)


def places_on(route: Route) -> Callable[[float, float], list[float]]:
    """`places_along` one route, for asking it of many points: the line is made ready once."""
    line = _Line(route)

    def places(lat: float, lon: float) -> list[float]:
        spot = [(lon, lat)]
        return line.places(spot)[0] if line.away_m(spot)[0] <= SAME_LINE_M else []

    return places


#: How near a line runs to a way that is itself, and not the path beside it or the other kerb. The
#: rounds hold two lines for one by as much.
ITSELF_M = 10.0


def runs(route: Route, points: Sequence[tuple[float, float]]) -> bool:
    """Whether `route` runs these `(lat, lon)` points as a stretch, from the first to the last.

    Being near all of them is not enough: an out-and-back passes every point of a way that would
    turn round sooner, and runs further between its ends.
    """
    if len(points) < 2:
        return False
    scale = np.array([np.cos(np.radians(points[0][0])) * _M_PER_DEGREE, _M_PER_DEGREE])
    way = np.array([(lon, lat) for lat, lon in points]) * scale
    way_m = float(np.hypot(*np.diff(way, axis=0).T).sum())
    if way_m == 0:
        return False
    drawn = shapely.linestrings(way)
    slack_m = max(SAME_LINE_M, way_m / 100)
    along = np.array([p.cum_dist_m for p in route.points])
    line = np.array([(p.lon, p.lat) for p in route.points]) * scale
    for leaves in places_along(route, *points[0]):
        for joins in places_along(route, *points[-1]):
            if joins <= leaves or abs(joins - leaves - way_m) > slack_m:
                continue
            inside = along[(along > leaves) & (along < joins)]
            at = np.concatenate([[leaves], inside, [joins]])
            there = np.column_stack([np.interp(at, along, line[:, i]) for i in (0, 1)])
            if (shapely.distance(shapely.points(there), drawn) <= ITSELF_M).all() and (
                shapely.distance(shapely.points(way), shapely.linestrings(there)) <= ITSELF_M
            ).all():
                return True
    return False


@dataclass(frozen=True)
class ScorerDelta:
    """One scorer's flags, before and after a re-scoring."""

    name: str
    #: Whether the "after" result was carried rather than measured. A carried scorer cannot
    #: have moved, and saying so is the point: "no change" and "not re-checked" are
    #: different claims, and a refresh that rendered them identically would be the failure
    #: `carried_from` exists to prevent.
    carried: bool = False
    hard_before: int = 0
    hard_after: int = 0
    soft_before: int = 0
    soft_after: int = 0
    #: Reason codes flagged after and not before, and vice versa.
    appeared: tuple[str, ...] = ()
    resolved: tuple[str, ...] = ()
    #: Which scoring did not measure this at all: `before`, `after`, `both`, or neither.
    unscored: str = ""
    #: Sources that answered before and were asked again without an answer. A flag missing
    #: after that is not known to be gone.
    silent: tuple[str, ...] = ()
    #: The start an unscored "after" was last measured for, when the plan kept that result.
    kept_from: datetime | None = None

    @property
    def compared(self) -> bool:
        return not self.unscored

    #: Segments the scorer could not place (`plan.unverified`). Not flags, and a flag that turned
    #: into one of these is not gone.
    unverified_before: int = 0
    unverified_after: int = 0

    @property
    def moved(self) -> bool:
        return self.compared and self._differs

    @property
    def _differs(self) -> bool:
        return bool(self.appeared or self.resolved) or (
            self.hard_before,
            self.soft_before,
            self.unverified_before,
        ) != (self.hard_after, self.soft_after, self.unverified_after)

    def line(self) -> str:
        if self.unscored == "both":
            return f"{self.name}: not scored either time"
        if self.unscored == "after":
            had = self.hard_before + self.soft_before
            tail = f", so its {had} flag(s) may still be there" if had else ""
            if self.kept_from is not None:
                tail = f"; what was found for {self.kept_from:%Y-%m-%d %H:%M} is kept"
                tail += f", {self.hard_after + self.soft_after} flag(s)" if had else ""
            return f"{self.name}: not scored the second time{tail}"
        if self.unscored:
            now = f"{self.hard_after} hard, {self.soft_after} soft"
            found = f" ({', '.join(self.appeared)})" if self.appeared else ""
            return f"{self.name}: not scored the first time; now {now}{found}"
        parts: list[str] = []
        if self.hard_after != self.hard_before:
            parts.append(f"{self.hard_after - self.hard_before:+d} hard")
        if self.soft_after != self.soft_before:
            parts.append(f"{self.soft_after - self.soft_before:+d} soft")
        if self.unverified_after != self.unverified_before:
            parts.append(f"{self.unverified_after - self.unverified_before:+d} unverified")
        if self.appeared:
            parts.append(f"new: {', '.join(self.appeared)}")
        if self.resolved:
            word = "not seen again" if self.silent else "gone"
            parts.append(f"{word}: {', '.join(self.resolved)}")
        if self.silent and parts:
            parts.append(f"no answer this time from {', '.join(self.silent)}")
        return f"{self.name}: {'; '.join(parts) if parts else 'unchanged'}"


@dataclass(frozen=True)
class ResultDiff:
    """Two scorings of the same route, compared."""

    scorers: tuple[ScorerDelta, ...] = ()

    @property
    def moved(self) -> tuple[ScorerDelta, ...]:
        return tuple(delta for delta in self.scorers if delta.moved)

    def summary(self) -> str:
        moved = self.moved
        said = (
            f"{len(moved)} scorer(s) changed: " + "; ".join(d.line() for d in moved)
            if moved
            else "no scorer changed its flags"
        )
        return "; ".join([said, *self.apart()])

    def apart(self) -> list[str]:
        """What could not be compared. Said wherever `moved` is, or it reads as no difference."""
        unscored = [d for d in self.scorers if not d.compared]
        out = [d.line() for d in unscored if d.unscored != "both"]
        if neither := [d.name for d in unscored if d.unscored == "both"]:
            out.append(f"not scored either time: {', '.join(neither)}")
        return out


_UNSCORED = {
    (True, True): "",
    (False, True): "before",
    (True, False): "after",
    (False, False): "both",
}


def result_diff(before: Sequence[ScorerResult], after: Sequence[ScorerResult]) -> ResultDiff:
    """What two scorings of one route disagree about.

    Keyed on `reason_code` alone rather than on `(reason_code, segment_id)`. Segment ids are
    stable across a refresh in practice - segmentation is deterministic from the route and
    its way ids, and a refresh does not move the route - but they *shift* if the ways layer
    was reloaded underneath, which is exactly the case where you least want the report to
    dissolve into a list of every segment renumbering. The code says what changed; the flags
    themselves carry the segment.
    """
    older = {result.name: result for result in before}
    newer = {result.name: result for result in after}
    # `after`'s order first, because it is the order the plan now holds; anything only the
    # older scoring had is appended rather than dropped, since a scorer that has stopped
    # reporting is itself a change worth seeing.
    names = list(newer) + [name for name in older if name not in newer]

    deltas: list[ScorerDelta] = []
    for name in names:
        was, now = older.get(name), newer.get(name)
        codes_before = {f.reason_code for f in was.flags} if was else set()
        codes_after = {f.reason_code for f in now.flags} if now else set()
        deltas.append(
            ScorerDelta(
                name=name,
                carried=bool(now and now.carried),
                hard_before=_count(was, FlagKind.HARD),
                hard_after=_count(now, FlagKind.HARD),
                soft_before=_count(was, FlagKind.SOFT),
                soft_after=_count(now, FlagKind.SOFT),
                appeared=tuple(sorted(codes_after - codes_before)),
                resolved=tuple(sorted(codes_before - codes_after)),
                unscored=_UNSCORED[scored(was), renewed(now)],
                silent=tuple(names_of(went_silent(was, now), was)) if was and now else (),
                kept_from=now.carried_from if now and now.kept else None,
                unverified_before=_unsettled(was),
                unverified_after=_unsettled(now),
            )
        )
    return ResultDiff(scorers=tuple(deltas))


def _unsettled(result: ScorerResult | None) -> int:
    held = result.measurements if result else ()
    return sum(1 for m in held if m.values.get(UNVERIFIED) is not None)


def not_compared(kept: Sequence[ScorerResult], option: Sequence[ScorerResult]) -> list[str]:
    """Scorers that measured one of two lines and not the other.

    One that measured neither is not news about the difference: the coverage section has it.
    Unless that is all of them, when nothing at all was compared.
    """
    a, b = ({r.name for r in results if renewed(r)} for results in (kept, option))
    named = dict.fromkeys(r.name for results in (kept, option) for r in results)
    return [name for name in named if (name in a) != (name in b) or not a & b]


def score_deltas(
    kept: Sequence[ScorerResult],
    option: Sequence[ScorerResult],
    *,
    kept_on: Collection[str] | None = None,
    option_on: Collection[str] | None = None,
) -> list[ScoreDelta]:
    """What `option` flags differently from `kept`, per scorer and tier: option minus kept.

    Only scorers that measured both lines: one that never ran flags nothing, and its silence
    is not a safer road. `kept_on` and `option_on` keep to those segments.

    Only what moved. Most important tier first, then by scorer, so the first line is the one
    arbitration would have read first (scope 8.4).
    """
    apart = set(not_compared(kept, option))
    totals: dict[tuple[Tier, str], list[float]] = {}
    for sign, results, on in ((-1, kept, kept_on), (1, option, option_on)):
        for flag in (f for r in results if r.name not in apart for f in r.flags):
            if on is not None and flag.segment_id not in on:
                continue
            total = totals.setdefault((flag.tier, flag.scorer), [0, 0, 0.0])
            total[0 if flag.kind is FlagKind.HARD else 1] += sign
            total[2] += sign * flag.severity
    return [
        ScoreDelta(
            scorer=scorer,
            tier=tier,
            hard=int(hard),
            soft=int(soft),
            severity=round(severity, 4),
        )
        for (tier, scorer), (hard, soft, severity) in sorted(totals.items())
        if hard or soft or abs(severity) >= 0.00005
    ]


@dataclass(frozen=True)
class SpanDelta:
    """One place two plans part company, and what each scorer says differently there."""

    #: Along the first plan's line, then along the second's. A stretch only one of them runs
    #: has no length on the other.
    start_m: float
    end_m: float
    b_start_m: float
    b_end_m: float
    max_offset_m: float
    scores: tuple[ScoreDelta, ...] = ()
    #: Whether every scorer measured both plans, so that silence means no difference.
    complete: bool = True

    @property
    def length_delta_m(self) -> float:
        return (self.b_end_m - self.b_start_m) - (self.end_m - self.start_m)

    def line(self) -> str:
        same = "no scorer differs" if self.complete else "no scorer that ran on both differs"
        scores = "; ".join(delta_lines(self.scores)) or same
        return (
            f"{self.start_m / 1000:.2f}-{self.end_m / 1000:.2f} km "
            f"({self.length_delta_m:+.0f} m, up to {self.max_offset_m:.0f} m apart): {scores}"
        )


@dataclass(frozen=True)
class PlanDiff:
    """Two plans, compared: the line, the whole-route scores, and each difference's own."""

    geometry: RouteDiff
    results: ResultDiff
    spans: tuple[SpanDelta, ...] = ()
    #: What the whole route's flags differ by that no span has: a road both plans run, reached
    #: at another time. With the spans it makes the whole, so no part reads as more than it is.
    elsewhere: tuple[ScoreDelta, ...] = ()

    @property
    def elsewhere_m(self) -> float:
        """How much longer the second is on ground no span has: a lap more of it, mostly."""
        return self.geometry.length_delta_m - sum(span.length_delta_m for span in self.spans)

    def rest(self) -> list[str]:
        """What differs on the ground no span has. With no span its length is the whole's."""
        longer = [f"{self.elsewhere_m:+.0f} m"] if abs(self.elsewhere_m) > SAME_LINE_M else []
        return [*(longer if self.spans else []), *delta_lines(self.elsewhere)]

    def lines(self) -> list[str]:
        rest = "; ".join(self.rest())
        return [
            f"line: {self.geometry.summary()}",
            *(span.line() for span in self.spans),
            *([f"on the rest of the line: {rest}"] if rest else []),
            f"whole route: {self.results.summary()}",
        ]


def plan_diff(a: Plan, b: Plan) -> PlanDiff:
    """Scope 7.8's `route_diff` in full: "geometry plus per-difference score deltas"."""
    geometry, pairs = _compared(a.route, b.route, SAME_LINE_M)
    complete = not not_compared(a.results, b.results)
    spans = []
    for start, end, b_start, b_end, offset, _ in pairs:
        kept_on, option_on = _ids_on(a, start, end), _ids_on(b, b_start, b_end)
        if not kept_on and not option_on:
            # Shorter than half a segment of either plan.
            kept_on, option_on = _ids_within(a, start, end), _ids_within(b, b_start, b_end)
        spans.append(
            SpanDelta(
                start_m=start,
                end_m=end,
                b_start_m=b_start,
                b_end_m=b_end,
                max_offset_m=offset,
                complete=complete,
                scores=tuple(
                    score_deltas(a.results, b.results, kept_on=kept_on, option_on=option_on)
                ),
            )
        )
    whole = score_deltas(a.results, b.results) if spans else []
    return PlanDiff(
        geometry=geometry,
        results=result_diff(a.results, b.results),
        spans=tuple(spans),
        elsewhere=_left_of(whole, [delta for span in spans for delta in span.scores]),
    )


def _left_of(whole: Sequence[ScoreDelta], parts: Sequence[ScoreDelta]) -> tuple[ScoreDelta, ...]:
    """`whole` less `parts`, per scorer and tier, where a flag is left over."""
    totals: dict[tuple[Tier, str], list[float]] = {}
    for sign, deltas in ((1, whole), (-1, parts)):
        for delta in deltas:
            total = totals.setdefault((delta.tier, delta.scorer), [0, 0, 0.0])
            for i, value in enumerate((delta.hard, delta.soft, delta.severity)):
                total[i] += sign * value
    return tuple(
        ScoreDelta(
            scorer=scorer, tier=tier, hard=int(hard), soft=int(soft), severity=round(severity, 4)
        )
        for (tier, scorer), (hard, soft, severity) in sorted(totals.items())
        if hard or soft
    )


#: How far apart, at the least, the points are that two lines are laid side by side at, and how
#: many of them there are on a long line.
_MARK_EVERY_M = 50.0
_MARKS = 150

#: A place on the first line and the place on the second it is laid beside, in metres along each.
_Beside = tuple[float, float]
#: What is between two of those: ground run `together`, a difference seen from the `first` line or
#: only from the `second`, or `left`, which is on both lines and is not run together.
_Step = tuple[_Beside, _Beside, Literal["together", "first", "second", "left"]]


def _paired(a: _Side, b: _Side, tolerance_m: float) -> tuple[list[_Pair], Order]:
    """Each difference as a stretch of `a` and the stretch of `b` that stands in for it.

    Read from both sides, because a spur only `b` runs is invisible from `a`: every point of
    `a` is still on `b`'s line.

    The two are laid side by side in the order they are run, so that as much of them as can be
    is run together, and a difference is what is left between (ADR 0147). Each end of a
    difference was looked for by itself, near where the one before it put it. Where a line comes
    by a place twice, or the place was not found at all, that was another part of the line.
    """
    marks = _marks(a)
    if not a.spans and not b.spans and _abreast(a, b, marks):
        return [], "same"
    beside = list(
        zip(marks, b.line.places([a.line.lonlat[i] for i in marks], tolerance_m), strict=True)
    )
    ends = b.ends()
    theirs = list(
        zip(ends, a.line.places([b.line.lonlat[i] for i in ends], tolerance_m), strict=True)
    )
    shared_m = a.length_m - a.off_m(a.length_m)
    steps, together_m = _side_by_side(a, b, beside, theirs)
    turned = False
    if together_m < shared_m / 2:
        # Every out-and-back is itself the other way round, so it has to be better by something.
        back, back_m = _side_by_side(a, b, beside, theirs, turned=True)
        if back_m > together_m + max(4 * SAME_LINE_M, shared_m / 20):
            steps, turned = back, True
    pairs = _pairs_of(a, b, steps, turned)
    if turned:
        return pairs, "other way"
    left = [max(q[0] - p[0], q[1] - p[1]) for p, q, kind in steps if kind == "left"]
    return pairs, "mixed" if max(left, default=0.0) > 4 * SAME_LINE_M else "same"


def _abreast(a: _Side, b: _Side, marks: Sequence[int]) -> bool:
    """Whether two lines of one length are near each other the same way along at every mark.

    What most comparisons are of, a line and its own redraw, and there is nothing to search for.
    """
    if abs(a.length_m - b.length_m) > SAME_LINE_M:
        return False
    here = np.array(a.line.lonlat)[marks]
    at = a.line.along[marks] * (b.length_m / (a.length_m or 1.0))
    there = np.array([np.interp(at, b.line.along, each) for each in np.array(b.line.lonlat).T]).T
    return bool((np.hypot(*((here - there) * a.line.scale).T) <= 2 * SAME_LINE_M).all())


def _marks(side: _Side) -> list[int]:
    """The points of a line to lay it beside the other by: some of those that are on both, with
    each end of a difference among them."""
    on = np.flatnonzero(side.on)
    if not len(on):
        return []
    every = max(_MARK_EVERY_M, side.length_m / _MARKS)
    _, first = np.unique(side.line.along[on] // every, return_index=True)
    return sorted({*on[first].tolist(), int(on[-1]), *side.ends()})


def _side_by_side(
    a: _Side,
    b: _Side,
    marks: Sequence[tuple[int, list[float]]],
    theirs: Sequence[tuple[int, list[float]]],
    *,
    turned: bool = False,
) -> tuple[list[_Step], float]:
    """`a` and `b` from start to finish, with the most metres run together, and how many.

    `marks` are points of `a` with their places on `b`, `theirs` the ends of `b`'s differences
    with their places on `a`. `turned` reads `b` from its finish.
    """
    whole = b.length_m
    ends = set(a.ends())
    found = {(0.0, 0.0): 0.0, (a.length_m, whole): 0.0}
    for i, places in marks:
        # The middle of a difference is no place to join it, unless `a` ends one of its own there:
        # two streets that cross are two differences.
        found |= {
            (float(a.line.along[i]), whole - at if turned else at): float(i in ends)
            for at in places
            if i in ends or not b.within(at)
        }
    for i, places in theirs:
        at = float(b.line.along[i])
        found |= {
            (place, whole - at if turned else at): 1.0 for place in places if not a.within(place)
        }
    beside = sorted(found)
    x, y = np.array(beside).T
    worth = np.array([found[each] for each in beside])
    off_a, off_b = a.off_m(x), b.off_m(whole - y if turned else y)
    marked = a.line.along[[i for i, _ in marks]]
    # A mark this near a place is at it: a difference ends some metres apart on the two lines.
    reach = 2 * SAME_LINE_M
    upto = np.searchsorted(marked, x + reach, "right")
    before = np.searchsorted(marked, x - reach, "left")

    best, came = np.zeros(len(x)), np.full(len(x), -1)
    run_m = np.zeros(len(x))
    for q in range(1, len(x)):
        dx, dy = x[q] - x[:q], y[q] - y[:q]
        uneven = np.abs(dx - dy)
        # Together is from one mark to the next, with no difference between them and about as far
        # on both lines. Past a mark that has no place in the order, it is something else.
        run = np.where(
            (before[q] <= upto[:q])
            & (np.abs(off_a[q] - off_a[:q]) < 0.01)
            & (np.abs(off_b[q] - off_b[:q]) < 0.01),
            np.maximum(np.minimum(dx, dy) - uneven, 0.0),
            0.0,
        )
        # Then the most ends of differences that have a place, then stretches of like length.
        score = np.where(dy >= 0, best[:q] + run - 1e-5 * uneven, -np.inf)
        came[q] = p = int(score.argmax())
        best[q], run_m[q] = score[p] + worth[q], run[p]

    steps: list[_Step] = []
    q = len(x) - 1
    while q > 0:
        p = int(came[q])
        kind: Literal["together", "first", "second", "left"] = "left"
        if run_m[q] > 0:
            kind = "together"
        elif abs(off_a[q] - off_a[p]) >= 0.01:
            kind = "first"
        elif abs(off_b[q] - off_b[p]) >= 0.01:
            kind = "second"
        if steps and kind in ("second", "left") and steps[-1][2] == kind:
            steps[-1] = (beside[p], steps[-1][1], kind)
        else:
            steps.append((beside[p], beside[q], kind))
        q = p
    steps.reverse()
    return steps, sum(min(q[0] - p[0], q[1] - p[1]) for p, q, k in steps if k == "together")


def _pairs_of(a: _Side, b: _Side, steps: Sequence[_Step], turned: bool) -> list[_Pair]:
    """The steps that are differences, each with how far apart the lines are in it."""
    pairs: list[_Pair] = []
    for at, (p, q, kind) in enumerate(steps):
        if kind not in ("first", "second"):
            continue
        b_start, b_end = (b.length_m - q[1], b.length_m - p[1]) if turned else (p[1], q[1])
        offset = b.worst_m(b_start, b_end)
        if kind == "second":
            # Where one difference begins a few metres apart on the two lines, those are of it.
            beside_one = any(step[2] == "first" for step in steps[max(at - 1, 0) : at + 2])
            short = max(q[0] - p[0], q[1] - p[1]) <= 2 * SAME_LINE_M
            if not offset or (beside_one and short):
                continue
        else:
            offset = a.worst_m(p[0], q[0])
        pairs.append((p[0], q[0], b_start, b_end, offset, kind == "second"))
    return pairs


def _ids_on(plan: Plan, start_m: float, end_m: float) -> set[str]:
    """The segments that have their middle on a stretch.

    Not every one that reaches into it. A segment of the first plan that ends 20 m into a
    difference is on ground both plans run, and its crossing was said to be gone.
    """
    return {s.id for s in plan.segments if start_m <= s.cum_start_m + s.length_m / 2 <= end_m}


def _ids_within(plan: Plan, start_m: float, end_m: float) -> set[str]:
    return {s.id for s in plan.segments if _overlaps(s, start_m, end_m)}


def _overlaps(segment: Segment, start_m: float, end_m: float) -> bool:
    return segment.cum_start_m < end_m and segment.cum_start_m + segment.length_m > start_m


def _count(result: ScorerResult | None, kind: FlagKind) -> int:
    return sum(1 for flag in result.flags if flag.kind is kind) if result else 0


__all__ = [
    "SAME_LINE_M",
    "Added",
    "DiffSpan",
    "PlanDiff",
    "ResultDiff",
    "RouteDiff",
    "ScorerDelta",
    "SpanDelta",
    "not_compared",
    "place_along",
    "places_along",
    "places_on",
    "plan_diff",
    "result_diff",
    "route_diff",
    "runs",
    "score_deltas",
    "scored",
]
