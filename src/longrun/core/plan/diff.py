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

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

import numpy as np
import shapely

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
    """Ground only the second route runs, where the first runs straight past it.

    An out-and-back to a new waypoint is the common one. Every point of the first route is
    still on the second, so no `DiffSpan` can show it.
    """

    #: Where on the first route the second leaves it and comes back: one place, for a spur.
    start_m: float
    end_m: float
    #: How much the second runs there.
    length_m: float
    max_offset_m: float


@dataclass(frozen=True)
class RouteDiff:
    """Two routes, compared."""

    length_delta_m: float
    spans: list[DiffSpan] = field(default_factory=list)
    #: How much of the first route the second one also runs, 0 to 1.
    shared_fraction: float = 1.0
    added: list[Added] = field(default_factory=list)

    def summary(self) -> str:
        if not self.spans and not self.added:
            # Two laps of one loop are on one line and are not one run.
            same = "same line" if abs(self.length_delta_m) <= SAME_LINE_M else "same streets"
            return f"{same}; {self.length_delta_m:+.0f} m"
        parts = []
        if self.spans:
            over = sum(s.length_m for s in self.spans) / 1000
            parts.append(f"{len(self.spans)} difference(s) over {over:.2f} km")
        if self.added:
            new = sum(s.length_m for s in self.added) / 1000
            parts.append(f"{len(self.added)} stretch(es) added, {new:.2f} km")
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
    spans, shared = _departures(a, b, tolerance_m)
    pairs = _paired_spans(a, b, spans, _departures(b, a, tolerance_m)[0])
    diff = RouteDiff(
        length_delta_m=b.length_m - a.length_m,
        spans=spans,
        shared_fraction=shared,
        added=[
            Added(start_m=start, end_m=end, length_m=b_end - b_start, max_offset_m=offset)
            for start, end, b_start, b_end, offset, only_b in pairs
            if only_b
        ],
    )
    return diff, pairs


def _departures(a: Route, b: Route, tolerance_m: float) -> tuple[list[DiffSpan], float]:
    """Every stretch of `a` that is off `b`'s line, and how much of `a` is on it."""
    spans: list[DiffSpan] = []
    open_start: float | None = None
    worst = 0.0
    shared = 0
    previous = a.points[0].cum_dist_m

    for point, offset in zip(a.points, _offsets_m(a, b), strict=True):
        if offset > tolerance_m:
            if open_start is None:
                open_start = previous
                worst = offset
            worst = max(worst, offset)
        else:
            shared += 1
            if open_start is not None:
                spans.append(
                    DiffSpan(start_m=open_start, end_m=point.cum_dist_m, max_offset_m=worst)
                )
                open_start = None
        previous = point.cum_dist_m

    if open_start is not None:
        spans.append(
            DiffSpan(start_m=open_start, end_m=a.points[-1].cum_dist_m, max_offset_m=worst)
        )
    return spans, shared / len(a.points) if a.points else 1.0


def _same_points(a: Route, b: Route) -> bool:
    """The same line exactly, which is what most comparisons in a refresh or a list are."""
    return len(a.points) == len(b.points) and all(
        p.lat == q.lat and p.lon == q.lon for p, q in zip(a.points, b.points, strict=True)
    )


def _offsets_m(a: Route, b: Route) -> list[float]:
    """How far each point of `a` lies from the line of `b`.

    From the *line*, not from its nearest point: a hand-drawn GPX with a kilometre between
    points is the same street as the densified copy of it, and point-to-point called every
    metre between two of its points a difference.
    """
    lat0 = a.points[0].lat
    scale = np.array([np.cos(np.radians(lat0)) * _M_PER_DEGREE, _M_PER_DEGREE])
    here = np.array([(p.lon, p.lat) for p in a.points]) * scale
    there = np.array([(p.lon, p.lat) for p in b.points]) * scale
    line = shapely.linestrings(there) if len(there) > 1 else shapely.points(there[0])
    shapely.prepare(line)
    return [float(d) for d in shapely.distance(shapely.points(here), line)]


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
    corners = np.array([(p.lon, p.lat) for p in route.points])
    along = np.array([p.cum_dist_m for p in route.points])
    runs, metres = np.diff(corners, axis=0), np.diff(along)

    def places(lat: float, lon: float) -> list[float]:
        scale = np.array([np.cos(np.radians(lat)) * _M_PER_DEGREE, _M_PER_DEGREE])
        line = (corners - (lon, lat)) * scale
        if len(line) < 2:
            return [float(along[0])] if np.hypot(*line[0]) <= SAME_LINE_M else []
        begins, steps = line[:-1], runs * scale
        lengths = (steps**2).sum(axis=1)
        part = np.clip(-(begins * steps).sum(axis=1) / np.where(lengths > 0, lengths, 1.0), 0, 1)
        away = np.hypot(*(begins + part[:, None] * steps).T)
        at = along[:-1] + part * metres
        near = np.flatnonzero(away <= SAME_LINE_M)
        if not len(near):
            return []
        # Each time the line comes by is a run of edges within reach. The closest it comes there
        # is where the point is; past the turn of an out-and-back that is so twice.
        passes = np.split(near, np.flatnonzero(np.diff(near) > 1) + 1)
        return [float(at[i]) for each in passes for i in each if away[i] <= away[each].min() + 1.0]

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

    def lines(self) -> list[str]:
        rest = "; ".join(delta_lines(self.elsewhere))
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


def _paired_spans(a: Route, b: Route, off_b: list[DiffSpan], off_a: list[DiffSpan]) -> list[_Pair]:
    """Each difference as a stretch of `a` and the stretch of `b` that stands in for it.

    Read from both sides, because a spur only `b` runs is invisible from `a`: every point of
    `a` is still on `b`'s line.
    """
    drift = 0.0
    pairs: list[_Pair] = []
    for span in off_b:
        start = _across(a, b, span.start_m, span.start_m + drift)
        end = max(start, _across(a, b, span.end_m, start + span.length_m))
        drift = end - span.end_m
        pairs.append((span.start_m, span.end_m, start, end, span.max_offset_m, False))
    for span in off_a:
        if any(start < span.end_m and span.start_m < end for _, _, start, end, _, _ in pairs):
            continue
        before = [pair for pair in pairs if pair[3] <= span.start_m]
        drift = before[-1][1] - before[-1][3] if before else 0.0
        start = _across(b, a, span.start_m, span.start_m + drift)
        end = max(start, _across(b, a, span.end_m, start))
        pairs.append((start, end, span.start_m, span.end_m, span.max_offset_m, True))
        pairs.sort(key=lambda pair: pair[2])
    return sorted(pairs)


def _across(route: Route, other: Route, at_m: float, near_m: float) -> float:
    """Where the point `at_m` along `route` falls along `other`.

    A difference at either end of a line has no shared point there, so it runs to the end the
    expected place is nearer.
    """
    point = min(route.points, key=lambda p: abs(p.cum_dist_m - at_m))
    found = place_along(other, point.lat, point.lon, near_m)
    if found is not None:
        return found
    return 0.0 if at_m < route.length_m / 2 else other.length_m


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
