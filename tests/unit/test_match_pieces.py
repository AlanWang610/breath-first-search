"""A long line is matched in pieces, and nobody can tell from the answer (ADR 0090)."""

from __future__ import annotations

from typing import Any

import pytest

from longrun.core.geo.gpx import densify, normalize
from longrun.core.models.geometry import Route
from longrun.core.routing.base import RouterUnavailable
from longrun.core.routing.graphhopper import cue_sheet_of, path_to_route
from longrun.core.routing.pieces import PIECE_M, WHOLE_M, match_in_pieces, requests_for, split

STEP_DEG = 900.0 / 111_195.0


def _staircase(steps: int) -> Route:
    """North 900 m, east 700 m, and again: a turn at every corner."""
    raw, lat, lon = [], 39.0, -94.6
    for index in range(steps + 1):
        raw.append((lat, lon, None))
        if index % 2:
            lon += STEP_DEG
        else:
            lat += STEP_DEG
    return Route(id="stairs", points=densify(normalize(raw), 20.0))


class _Server:
    """Matches a line to itself: its corners, a turn at each, and one way per block."""

    def __init__(self) -> None:
        self.asked: list[float] = []

    def __call__(self, track: Route) -> dict[str, Any]:
        self.asked.append(track.points[-1].cum_dist_m - track.points[0].cum_dist_m)
        points = [(p.lon, p.lat) for p in track.points]
        corners = [
            i
            for i in range(1, len(points) - 1)
            if (abs(points[i][0] - points[i - 1][0]) < 1e-9)
            != (abs(points[i + 1][0] - points[i][0]) < 1e-9)
        ]
        kept = [0, *corners, len(points) - 1]
        ways = [round((points[i][0] + points[i][1]) * 1e4) for i in kept[1:]]
        return {
            "points": {"coordinates": [list(points[i]) for i in kept]},
            "instructions": [
                {"sign": 0, "text": "Continue", "interval": [0, 1]},
                *(
                    {"sign": 2, "text": f"Turn {n}", "interval": [n, n + 1]}
                    for n in range(1, len(kept) - 1)
                ),
                {"sign": 4, "text": "Arrive", "interval": [len(kept) - 1, len(kept) - 1]},
            ],
            "details": {"osm_way_id": [[n, n + 1, way] for n, way in enumerate(ways)]},
        }


def test_pieces_answer_what_the_whole_line_would_have() -> None:
    line = _staircase(60)
    assert line.length_m > 3 * PIECE_M
    server = _Server()
    joined, whole = match_in_pieces(line, server), _Server()(line)
    assert len(server.asked) == requests_for(line.length_m) == len(split(line)) > 3
    assert max(server.asked) < WHOLE_M

    def turns(path: dict[str, Any]) -> list[tuple[Any, ...]]:
        return [
            (round(c.cum_dist_m), c.manoeuvre, round(c.lat, 6), round(c.lon, 6))
            for c in cue_sheet_of(path).cues
        ]

    assert turns(joined) == turns(whole)
    ways = [
        [p.way_id for p in path_to_route(path, route_id="r").points] for path in (joined, whole)
    ]
    # The block two pieces both drew part of is one block, whichever of them named it.
    assert len(ways[0]) == len(ways[1]) and sum(a != b for a, b in zip(*ways, strict=True)) == 0


def test_a_line_that_fits_one_request_is_one_request() -> None:
    line, server = _staircase(10), _Server()
    assert match_in_pieces(line, server) == _Server()(line)
    assert len(server.asked) == requests_for(line.length_m) == 1


def test_a_piece_that_fails_fails_the_match() -> None:
    """A line matched in part would read as one with no turns in the rest of it."""
    server, line = _Server(), _staircase(60)

    def ask(track: Route) -> dict[str, Any]:
        if len(server.asked) == 2:
            raise RouterUnavailable("down")
        return server(track)

    with pytest.raises(RouterUnavailable):
        match_in_pieces(line, ask)
