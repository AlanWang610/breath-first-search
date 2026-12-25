"""A long line matched a piece at a time (ADR 0090).

A match is worked out point by point along the line, on one processor, in one request with one
time limit. Over 82 km of a nine-county graph that was 79 s, so the plan had no turns and a
long GPX to repair had no way ids. The pieces of it answer side by side in 24.

Each piece laps over its neighbours, and two are joined at a corner both drew. A match is least
sure at its ends, where it has seen the line on one side only, so neither end of a piece is used.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import accumulate, pairwise
from typing import Any

from longrun.core.geo.gpx import haversine_m
from longrun.core.models.geometry import Route

#: How much of a line one request matches, and the longest it takes whole.
PIECE_M = 10_000.0
WHOLE_M = 15_000.0

#: How far a piece runs past where it is meant to end, and how much of its own end is unused.
LAP_M = 400.0
_LOOSE_END_M = 100.0

#: How many are asked for at once. The server works each on a thread of its own.
AT_ONCE = 8


@dataclass(frozen=True)
class Piece:
    """Part of a line, and where along it the part meets the ones either side."""

    track: Route
    #: Metres from the piece's own start; 0 and its length at the ends of the line.
    from_m: float
    to_m: float


def requests_for(length_m: float) -> int:
    """How many requests a line of this length is matched with."""
    return 1 if length_m <= WHOLE_M else round(length_m / PIECE_M)


def split(track: Route) -> list[Piece]:
    count = requests_for(track.length_m)
    if count == 1:
        return [Piece(track, 0.0, track.length_m)]
    marks = [p.cum_dist_m for p in track.points]
    size = track.length_m / count
    pieces = []
    for index in range(count):
        start, end = index * size, (index + 1) * size
        first = bisect_left(marks, start - LAP_M) if index else 0
        last = bisect_left(marks, end + LAP_M) if index < count - 1 else len(marks) - 1
        points = track.points[first : min(last, len(marks) - 1) + 1]
        origin = points[0].cum_dist_m
        pieces.append(
            Piece(track.model_copy(update={"points": points}), start - origin, end - origin)
        )
    return pieces


def match_in_pieces(track: Route, ask: Callable[[Route], dict[str, Any]]) -> dict[str, Any]:
    """`ask`'s answer about `track`, put together from its pieces when it is long.

    Raises what `ask` raised: a line matched in part would read as one with no turns there.
    """
    pieces = split(track)
    if len(pieces) == 1:
        return ask(track)
    with ThreadPoolExecutor(AT_ONCE) as pool:
        paths = list(pool.map(ask, [piece.track for piece in pieces]))
    return join(pieces, paths)


def join(pieces: list[Piece], paths: list[dict[str, Any]]) -> dict[str, Any]:
    """One path with the points, turns and details of all of them, in the server's own shape."""
    coordinates = [path["points"]["coordinates"] for path in paths]
    marks = [_marks(each) for each in coordinates]
    begins = [0] * len(paths)
    ends = [len(each) - 1 for each in coordinates]
    for index in range(len(paths) - 1):
        ends[index], begins[index + 1] = _shared_corner(
            (coordinates[index], marks[index], pieces[index].to_m),
            (coordinates[index + 1], marks[index + 1], pieces[index + 1].from_m),
        )

    points: list[Any] = []
    turns: list[dict[str, Any]] = []
    details: dict[str, list[list[Any]]] = {}
    for index, path in enumerate(paths):
        begin, end = begins[index], max(ends[index], begins[index])
        shift = (len(points) - 1 if points else 0) - begin
        points.extend(coordinates[index][begin + (1 if points else 0) : end + 1])
        last = index == len(paths) - 1
        for turn in path.get("instructions") or []:
            at, to = turn["interval"]
            if at < begin or (at >= end and not last) or (index and at == 0):
                continue
            turns.append({**turn, "interval": [at + shift, min(to, end) + shift]})
        for name, spans in (path.get("details") or {}).items():
            details.setdefault(name, []).extend(
                [max(a, begin) + shift, min(b, end) + shift, value]
                for a, b, value in spans
                if min(b, end) > max(a, begin)
            )
    whole: dict[str, Any] = {"points": {"coordinates": points}}
    if any("instructions" in path for path in paths):
        whole["instructions"] = turns
    if any("details" in path for path in paths):
        whole["details"] = details
    return whole


def _marks(coordinates: list[Any]) -> list[float]:
    steps = (haversine_m(a[1], a[0], b[1], b[0]) for a, b in pairwise(coordinates))
    return list(accumulate(steps, initial=0.0))


def _shared_corner(
    before: tuple[list[Any], list[float], float], after: tuple[list[Any], list[float], float]
) -> tuple[int, int]:
    """An index into each of two overlapping paths, at a corner both of them drew."""

    def near(path: tuple[list[Any], list[float], float]) -> list[int]:
        _, marks, at_m = path
        reach = LAP_M - _LOOSE_END_M
        found = [i for i, mark in enumerate(marks) if abs(mark - at_m) <= reach]
        # A straight road has no corner in reach: the point nearest where the two should meet.
        return found or [min(range(len(marks)), key=lambda i: abs(marks[i] - at_m))]

    def apart(pair: tuple[int, int]) -> tuple[float, float]:
        a, b = before[0][pair[0]], after[0][pair[1]]
        gap = haversine_m(a[1], a[0], b[1], b[0])
        return round(gap), abs(before[1][pair[0]] - before[2])

    return min(((i, j) for i in near(before) for j in near(after)), key=apart)


__all__ = [
    "AT_ONCE",
    "PIECE_M",
    "WHOLE_M",
    "Piece",
    "join",
    "match_in_pieces",
    "requests_for",
    "split",
]
