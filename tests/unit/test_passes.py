"""A long run goes past the same place twice, and both times count (ADR 0090)."""

from __future__ import annotations

import numpy as np
import pytest
import shapely

from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.models.measurement import ScorerResult
from longrun.core.models.waypoint import PlanWaypoint
from longrun.core.plan.pipeline import merge_waypoints
from longrun.core.scorers._common import RouteFrame

STEP_DEG = 0.0009  # 100 m of latitude


def _line(steps: list[int]) -> Route:
    """A run up and down one meridian, at 100 m a step."""
    points, cum = [], 0.0
    for index, step in enumerate(steps):
        cum += abs(step - steps[index - 1]) * 100.0 if index else 0.0
        points.append(RoutePoint(lat=39.0 + step * STEP_DEG, lon=-94.5, cum_dist_m=cum))
    return Route(id="out-and-back", points=points)


def test_an_out_and_back_meets_a_tap_twice() -> None:
    frame = RouteFrame(_line([*range(0, 31), *range(29, -1, -1)]))
    tap = 39.0 + 10.4 * STEP_DEG

    met = frame.passes(-94.5 + 0.0002, tap, 100.0)

    assert [cum for cum, _ in met] == pytest.approx([1040.0, 4960.0], abs=5.0)
    assert all(offset == pytest.approx(17.3, abs=1.0) for _, offset in met)
    assert frame.locate(-94.5 + 0.0002, tap)[0] == pytest.approx(met[0][0], abs=1.0)


def test_a_turnaround_beside_a_tap_is_one_visit() -> None:
    frame = RouteFrame(_line([*range(0, 31), *range(29, -1, -1)]))
    assert len(frame.passes(-94.5, 39.0 + 29 * STEP_DEG, 50.0)) == 1


def test_a_place_out_of_reach_is_not_passed() -> None:
    assert RouteFrame(_line([0, 1, 2])).passes(-94.49, 39.0, 400.0) == []


def test_both_visits_reach_the_course_and_two_scorers_naming_one_do_not() -> None:
    def tap(scorer: str, cum: float) -> PlanWaypoint:
        return PlanWaypoint(
            position=LatLon(lat=39.0, lon=-94.5),
            kind="water",
            label="tap",
            cum_dist_m=cum,
            scorer=scorer,
        )

    merged = merge_waypoints(
        [
            ScorerResult(name=scorer, waypoints=[tap(scorer, 1040.0), tap(scorer, 4960.0)])
            for scorer in ("services_along", "resupply_schedule")
        ]
    )
    assert [(w.cum_dist_m, w.scorer) for w in merged] == [
        (1040.0, "resupply_schedule"),
        (4960.0, "resupply_schedule"),
    ]


def test_the_index_finds_every_edge_that_measuring_them_all_would() -> None:
    """`beside` asks an index which edges come near; it may not lose or reorder one."""
    frame = RouteFrame(_line([*range(41), *range(39, -1, -1)]))
    shapes = [
        shapely.Point(frame.xy[7]),
        shapely.LineString([frame.xy[3] + 20.0, frame.xy[30] - 20.0]),
        shapely.box(*(frame.xy[12] - 30.0), *(frame.xy[12] + 30.0)),
        shapely.Point(frame.xy[0] + 1e5),
    ]
    for shape in shapes:
        for within_m in (0.0, 15.0, 120.0):
            measured = np.flatnonzero(shapely.dwithin(frame._edges, shape, within_m))
            assert frame._edges_within(shape, within_m).tolist() == measured.tolist()
