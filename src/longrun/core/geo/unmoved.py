"""Which of an old line's ground a new line still runs over, in the same direction (ADR 0090).

The question every stored result has to be asked when the line under it is edited, and it is
about the ground alone. It is not answered by where two segmentations cut: the same street is
cut elsewhere by another ways layer, or by none. Nor by distance along the line, since a detour
at the start moves every kilometre mark after it and none of the streets.

So the answer is a list of `Piece`s: this many metres of the old line are that many metres of
the new one. Both directions are read off it - where a flagged stretch is now, and which of the
new line is ground somebody has looked at.
"""

from __future__ import annotations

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

#: What a metre along the line costs against a metre away from it, as in `geo.follow`: a line
#: that passes a place twice is taken to be on the pass the metres before put it on.
_ALONG_COST = 0.1

#: A stretch of a line, in metres along it.
Span = tuple[float, float]


@dataclass(frozen=True)
class Piece:
    """One run of ground on both lines: metres along the old, and metres along the new."""

    old_start_m: float
    old_end_m: float
    new_start_m: float
    new_end_m: float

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
    looked for anywhere on the new line: a loop started from another corner is the same ground.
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
    pieces: list[Piece] = []
    if head >= 2:
        pieces.append(Piece(a[0], a[head - 1], b[0], b[head - 1]))
    first, last = max(head - 1, 0), len(was) - max(tail, 1)
    if first < last:
        expect = b[head - 1] if head else None
        pieces += _searched(old, new, first, last, expect)
    if tail >= 2:
        pieces.append(Piece(a[-tail], a[-1], b[-tail], b[-1]))
    return tuple(pieces)


def _searched(old: Route, new: Route, first: int, last: int, expect: float | None) -> list[Piece]:
    """The pieces of `old` between two of its points, looked for along all of `new`."""
    import numpy as np
    import shapely
    from pyproj import CRS

    from longrun.core.geo.projections import transformer_to, utm_epsg

    origin = old.points[first]
    project = transformer_to(CRS.from_epsg(utm_epsg(origin.lat, origin.lon)))

    def local(points: Sequence[Any]) -> Any:
        xs, ys = project.transform([p.lon for p in points], [p.lat for p in points])
        return np.column_stack([xs, ys])

    middle = old.points[first : last + 1]
    here, cum = local(middle), np.array([p.cum_dist_m for p in middle])
    there, along = local(new.points), np.array([p.cum_dist_m for p in new.points])

    # Each old edge in equal steps, and each step asked for by its midpoint.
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

    order = np.argsort(asked, kind="stable")
    keep = order[same_way[order]]
    begins = np.searchsorted(asked[keep], np.arange(len(at) + 1))

    out: list[Piece] = []
    open_: list[tuple[float, float, float]] = []

    def close() -> None:
        if open_:
            (was, now, before), (upto, to, after) = open_[0], open_[-1]
            out.append(
                Piece(
                    was - before,
                    upto + after,
                    max(now - before, 0.0),
                    min(to + after, float(along[-1])),
                )
            )
            open_.clear()

    mark = float(cum[0])
    expected = expect if expect is not None else mark
    for i in range(len(at)):
        near = keep[begins[i] : begins[i + 1]]
        if not len(near):
            close()
            continue
        wanted = expected + float(at[i]) - mark
        best = near[np.argmin(away[near] + _ALONG_COST * np.abs(lands[near] - wanted))]
        landed = float(lands[best])
        if open_:
            step = abs((landed - open_[-1][1]) - (float(at[i]) - open_[-1][0]))
            drift = abs((landed - open_[0][1]) - (float(at[i]) - open_[0][0]))
            if step > _SLIP_M or drift > _SLIP_M:
                close()
        open_.append((float(at[i]), landed, float(half[i])))
        mark, expected = float(at[i]), landed
    close()
    return out


def within(pieces: Sequence[Piece], span: Span) -> list[Span]:
    """Where what is left of a stretch of the old line is on the new one, in the old order.

    A stretch with no length is a place, and it is left when a piece reaches it. Any other is
    left where at least `LEFT_M` of it is, or half of it when it is shorter than twice that.
    """
    start, end = span
    if end - start <= 0:
        near = [p for p in pieces if p.old_start_m - 1.0 <= start <= p.old_end_m + 1.0]
        best = min(
            near, key=lambda p: max(p.old_start_m - start, start - p.old_end_m), default=None
        )
        return [] if best is None else [(best.at(start), best.at(start))]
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


__all__ = ["LEFT_M", "UNMOVED_M", "Piece", "Span", "joined", "unmoved_pieces", "within"]
