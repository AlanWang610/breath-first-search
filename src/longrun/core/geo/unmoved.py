"""Which of an old line's ground a new line still runs over, in the same direction (ADR 0092).

The question every stored result has to be asked when the line under it is edited, and it is
about the ground alone. It is not answered by where two segmentations cut: the same street is
cut elsewhere by another ways layer, or by none. Nor by distance along the line, since a detour
at the start moves every kilometre mark after it and none of the streets.

So the answer is a list of `Piece`s: this many metres of the old line are that many metres of
the new one. Both directions are read off it - where a flagged stretch is now, and which of the
new line is ground somebody has looked at.

**A line may run one street many times**, and then the ground alone does not say which time is
which. The order does: the first lap is the first lap still when a block of it is taken out, so
of all the ways to pair the two lines the one kept is the longest that goes forward along both.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.geometry import Route

#: How far apart, in metres, two drawings of a line may be and still be the same line. Far
#: under `diff.SAME_LINE_M`: the question here is not "is this the same street" but "are the
#: stored measurements still about this ground", and the pavement across the road is not.
UNMOVED_M = 2.0

#: How much of a stretch has to be left for what was said of it to be kept, in metres. Below
#: this it is the end of the next street over, or the rounding of where an edit began.
LEFT_M = 5.0

#: How finely the redrawn part of a line is compared.
_STEP_M = 5.0

#: How far two steps along one line may differ from the same two along the other, and how far
#: the difference may add up before the next metre is measured from a new mark.
_SLIP_M = 2.0

#: The cosine of the widest angle between two drawings of one street going one way. Wide,
#: because two drawings of a corner turn at different points and a short step on one of them
#: can lie across it; an out-and-back is the other way entirely.
_SAME_WAY = 0.5

#: What a break in the pairing costs, in metres paired: of two that hold as much ground, the one
#: that stays on a lap is right and the one that hops between laps is not.
_HOP_M = 2.5

#: A stretch of a line, in metres along it.
Span = tuple[float, float]

#: Everywhere something is, in order along a line.
Ground = tuple[Span, ...]


@dataclass(frozen=True)
class Piece:
    """One run of ground on both lines: metres along the old, and metres along the new."""

    old_start_m: float
    old_end_m: float
    new_start_m: float
    new_end_m: float
    #: The new line runs this ground once more than the old one did. What is on the street is
    #: there each time; what was measured was measured on the other.
    again: bool = False

    def at(self, old_m: float) -> float:
        """Where a place on the old line is on the new one."""
        length = self.old_end_m - self.old_start_m
        part = (old_m - self.old_start_m) / length if length > 0 else 0.0
        along = min(max(part, 0.0), 1.0) * (self.new_end_m - self.new_start_m)
        return self.new_start_m + along


def unmoved_pieces(old: Route, new: Route) -> tuple[Piece, ...]:
    """The ground both lines run over in the same direction, in the old line's order.

    An edit leaves the points it did not touch exactly where they were, so the two ends are
    matched point for point and only what is between them has to be searched. That part is
    looked for anywhere on the old line: a loop started from another corner is the same ground.
    No stretch of either line is in two of these, but for those that are there `again`, which
    come last.
    """
    was = [(p.lat, p.lon) for p in old.points]
    now = [(p.lat, p.lon) for p in new.points]
    most = min(len(was), len(now))
    head = 0
    while head < most and was[head] == now[head]:
        head += 1
    tail = 0
    while tail < most - head and was[-1 - tail] == now[-1 - tail]:
        tail += 1

    a = [p.cum_dist_m for p in old.points]
    b = [p.cum_dist_m for p in new.points]
    ends: list[Piece] = []
    if head >= 2:
        ends.append(Piece(a[0], a[head - 1], b[0], b[head - 1]))
    if tail >= 2:
        ends.append(Piece(a[-tail], a[-1], b[-tail], b[-1]))
    first, last = max(head - 1, 0), len(now) - max(tail, 1)
    found = _searched(old, new, first, last, ends) if first < last else []
    return tuple(sorted([*ends, *found], key=lambda p: (p.again, p.old_start_m)))


@dataclass(frozen=True)
class _Pair:
    """One step of the new line, and one place on the old where it is the same ground."""

    step: int
    old_m: float


def _searched(old: Route, new: Route, first: int, last: int, ends: list[Piece]) -> list[Piece]:
    """The pieces of `new` between two of its points, looked for along all of `old`."""
    at, half, pairs = _paired(old, new, first, last)
    out: list[Piece] = []
    for again in (False, True):
        while pairs:
            taken = [] if again else joined([(p.old_start_m, p.old_end_m) for p in (*ends, *out)])
            free = [pair for pair in pairs if not _inside(pair.old_m, taken)]
            chain = _forward(free, at, half)
            if sum(2 * half[pair.step] for pair in chain) < LEFT_M:
                break
            out += _runs(chain, at, half, old.length_m, again)
            done = {pair.step for pair in chain}
            pairs = [pair for pair in pairs if pair.step not in done]
    return out


def _paired(
    old: Route, new: Route, first: int, last: int
) -> tuple[list[float], list[float], list[_Pair]]:
    """The steps of a part of `new`, by their middles and half lengths, and all their pairs."""
    import numpy as np
    import shapely
    from pyproj import CRS

    from longrun.core.geo.projections import transformer_to, utm_epsg

    origin = new.points[first]
    project = transformer_to(CRS.from_epsg(utm_epsg(origin.lat, origin.lon)))

    def local(points: Sequence[Any]) -> Any:
        xs, ys = project.transform([p.lon for p in points], [p.lat for p in points])
        return np.column_stack([xs, ys])

    middle = new.points[first : last + 1]
    here, cum = local(middle), np.array([p.cum_dist_m for p in middle])
    there, along = local(old.points), np.array([p.cum_dist_m for p in old.points])

    # Each new edge in equal steps, and each step asked for by its midpoint.
    drawn = np.linalg.norm(np.diff(here, axis=0), axis=1)
    cuts = np.maximum(np.ceil(drawn / _STEP_M).astype(int), 1)
    edge = np.repeat(np.arange(len(drawn)), cuts)
    part = (np.concatenate([np.arange(n) for n in cuts]) + 0.5) / cuts[edge]
    run = np.diff(cum)[edge]
    at = cum[:-1][edge] + run * part
    half = run / cuts[edge] / 2.0
    heading = np.diff(here, axis=0)[edge]
    middles = here[:-1][edge] + heading * part[:, None]

    steps = np.diff(there, axis=0)
    size = np.maximum(np.linalg.norm(steps, axis=1), 1e-9)
    tree = shapely.STRtree(shapely.linestrings(np.stack([there[:-1], there[1:]], axis=1)))
    asked, found = tree.query(shapely.points(middles), predicate="dwithin", distance=UNMOVED_M)

    along_edge = ((middles[asked] - there[found]) * steps[found]).sum(axis=1) / size[found] ** 2
    along_edge = np.clip(along_edge, 0.0, 1.0)
    away = np.linalg.norm(
        there[found] + steps[found] * along_edge[:, None] - middles[asked], axis=1
    )
    lands = along[found] + np.diff(along)[found] * along_edge
    turn = (heading[asked] * steps[found]).sum(axis=1)
    same_way = turn >= _SAME_WAY * size[found] * np.maximum(drawn[edge][asked], 1e-9)

    # Two edges of the old line that meet beside a step are one place, and the nearer is it.
    pairs: list[_Pair] = []
    nearest = 0.0
    for i in np.lexsort((lands, asked)):
        if not same_way[i]:
            continue
        pair = _Pair(int(asked[i]), float(lands[i]))
        if pairs and pairs[-1].step == pair.step and pair.old_m - pairs[-1].old_m < _STEP_M:
            if away[i] < nearest:
                pairs[-1], nearest = pair, float(away[i])
            continue
        pairs.append(pair)
        nearest = float(away[i])
    return at.tolist(), half.tolist(), pairs


def _follows(pair: _Pair, before: _Pair, at: Sequence[float]) -> bool:
    """Whether two pairs are one run: the next step on both lines, and as long on both."""
    if pair.step != before.step + 1 or pair.old_m <= before.old_m:
        return False
    return abs((pair.old_m - before.old_m) - (at[pair.step] - at[before.step])) <= _SLIP_M


def _forward(pairs: Sequence[_Pair], at: Sequence[float], half: Sequence[float]) -> list[_Pair]:
    """The pairs, in order along both lines, that hold the most ground in the fewest runs."""
    best: list[float] = []
    came: list[int | None] = []
    # The best chain that ends by each place on the old line: both lists go up together.
    ends_at: list[float] = []
    chains: list[int] = []
    group: list[int] = []
    previous: list[int] = []
    there: list[float] = []

    def settle() -> None:
        for i in group:
            to = bisect_left(ends_at, pairs[i].old_m)
            if to and best[chains[to - 1]] >= best[i]:
                continue
            upto = to
            while upto < len(chains) and best[chains[upto]] <= best[i]:
                upto += 1
            ends_at[to:upto], chains[to:upto] = [pairs[i].old_m], [i]

    for i, pair in enumerate(pairs):
        if group and pairs[group[0]].step != pair.step:
            settle()
            previous, group = group, []
            there = [pairs[j].old_m for j in previous]
        most, link = 0.0, None
        if to := bisect_left(ends_at, pair.old_m):
            hop = best[chains[to - 1]] - _HOP_M
            if hop > most:
                most, link = hop, chains[to - 1]
        # The pairs of one step are in order along the old line, and a run comes from about a
        # step back on it. On many laps that is one of them, and not one for every lap.
        back = pair.old_m - (at[pair.step] - at[pairs[previous[0]].step]) if previous else 0.0
        near = slice(
            bisect_left(there, back - 2 * _SLIP_M), bisect_right(there, back + 2 * _SLIP_M)
        )
        for j in previous[near]:
            if best[j] >= most and _follows(pair, pairs[j], at):
                most, link = best[j], j
        best.append(most + 2 * half[pair.step])
        came.append(link)
        group.append(i)

    out: list[_Pair] = []
    last = max(range(len(best)), key=best.__getitem__, default=None)
    while last is not None:
        out.append(pairs[last])
        last = came[last]
    return out[::-1]


def _runs(
    chain: Sequence[_Pair], at: Sequence[float], half: Sequence[float], old_m: float, again: bool
) -> list[Piece]:
    """A chain as the pieces it is made of, each as long on one line as on the other."""
    runs: list[list[_Pair]] = []
    for pair in chain:
        if runs and _follows(pair, runs[-1][-1], at):
            start = runs[-1][0]
            drift = (pair.old_m - start.old_m) - (at[pair.step] - at[start.step])
            if abs(drift) <= _SLIP_M:
                runs[-1].append(pair)
                continue
        runs.append([pair])
    return [
        Piece(
            max(run[0].old_m - half[run[0].step], 0.0),
            min(run[-1].old_m + half[run[-1].step], old_m),
            at[run[0].step] - half[run[0].step],
            at[run[-1].step] + half[run[-1].step],
            again,
        )
        for run in runs
    ]


def _inside(at: float, spans: Sequence[Span]) -> bool:
    """Whether a place is in one of some stretches, which are in order and apart."""
    index = bisect_right(spans, (at, float("inf"))) - 1
    return index >= 0 and at <= spans[index][1]


def within(pieces: Sequence[Piece], span: Span) -> list[Span]:
    """Where what is left of a stretch of the old line is on the new one, in the old order.

    A stretch with no length is a place, and it is left when a piece reaches it: once, and once
    more for each time the new line comes by again. Any other is
    left where at least `LEFT_M` of it is, or half of it when it is shorter than twice that.
    """
    start, end = span
    if end - start <= 0:
        near = [p for p in pieces if p.old_start_m - 1.0 <= start <= p.old_end_m + 1.0]
        near.sort(key=lambda p: (p.again, max(p.old_start_m - start, start - p.old_end_m)))
        return [(p.at(start), p.at(start)) for i, p in enumerate(near) if not i or p.again]
    out: list[Span] = []
    left = 0.0
    for piece in pieces:
        a, b = max(start, piece.old_start_m), min(end, piece.old_end_m)
        if b > a:
            left += b - a
            out.append((piece.at(a), piece.at(b)))
    return out if left >= min(LEFT_M, (end - start) / 2.0) else []


def joined(spans: Sequence[Span], gap_m: float = _SLIP_M) -> list[Span]:
    """Stretches in order, with those that touch made one."""
    out: list[Span] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1] + gap_m:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def shared(some: Sequence[Span], other: Sequence[Span]) -> list[Span]:
    """What is in both. A place, which has no length, is in a stretch that reaches it."""
    out = []
    for a, b in some:
        for c, d in other:
            start, end = max(a, c), min(b, d)
            if end > start or (end == start and (a == b or c == d)):
                out.append((start, end))
    return joined(out)


def without(some: Sequence[Span], other: Sequence[Span]) -> list[Span]:
    """What is in `some` and not in `other`, and is more than the rounding between them."""
    out = []
    for start, end in some:
        rest, at = [], start
        for c, d in joined(other):
            if d < at or c > end:
                continue
            rest.append((at, c))
            at = max(at, d)
        rest.append((at, end))
        whole = end - start
        if whole <= 0:
            out += [] if shared([(start, end)], other) else [(start, end)]
        else:
            out += [(a, b) for a, b in rest if b - a >= min(LEFT_M, whole / 2.0)]
    return out


__all__ = [
    "LEFT_M",
    "UNMOVED_M",
    "Ground",
    "Piece",
    "Span",
    "joined",
    "shared",
    "unmoved_pieces",
    "within",
    "without",
]
