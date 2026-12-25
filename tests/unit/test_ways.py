"""A plan scored again keeps the ways it was matched to (review #16, scope 7.8, 10.3).

A drawn plan's way ids come from the router's own match. A refresh and an edit used to lose
them: re-derived from a ways layer where there was one, and gone where there was not, so a
refresh that changed nothing changed the plan's traffic stress, surface and lighting.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from longrun.core.data.cache import CacheMiss, SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.geo.follow import Track
from longrun.core.geo.gpx import normalize
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route
from longrun.core.models.plan import Manifest, Plan
from longrun.core.models.request import PlanRequest
from longrun.core.plan.edits import splice
from longrun.core.plan.pipeline import build_plan, score_once
from longrun.core.plan.refresh import Refreshed, rescore_plan
from longrun.core.preferences.store import load_defaults
from longrun.core.scorers.registry import SCORERS

AT = datetime(2026, 3, 15, 7, 30)
STEP = 0.00114  # 100 m of longitude at this latitude
LAT, LON = 37.7749, -122.4194


def _east(count: int, *, north: float = 0.0, begin: int = 0) -> Route:
    return Route(
        id="r",
        points=normalize([(LAT + north, LON + (begin + i) * STEP, None) for i in range(count)]),
        source="generated",
    )


class Matcher:
    """A router whose graph has one way per 300 m of longitude, and another on the detour.

    It answers with a point list of its own, as `/match` does: twice as many as it was given.
    """

    def __init__(self) -> None:
        self.asked = 0

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        self.asked += 1
        points = []
        for a, b in zip(track.points, track.points[1:], strict=False):
            points += [
                (a.lat, a.lon, None),
                ((a.lat + b.lat) / 2, (a.lon + b.lon) / 2, None),
            ]
        points.append((track.points[-1].lat, track.points[-1].lon, None))
        matched = track.model_copy(update={"points": normalize(points)})
        return matched, [self.way(p.lat, p.lon) for p in matched.points]

    @staticmethod
    def way(lat: float, lon: float) -> int:
        return 900 if lat > LAT + 0.0005 else 100 + int((lon - LON) / STEP + 1e-6) // 3


def _ctx(root: Path) -> ScorerContext:
    return ScorerContext(
        layers=FileLayerStore(root),
        rasters=FileRasterStore(root),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(AT),
        coverage=CoverageManifest(),
        profile=load_defaults(),
        budget=Budget(),
    )


@pytest.fixture
def stored(tmp_path: Path) -> Plan:
    request = PlanRequest(mode="repair", date=AT.date(), start_time=AT.time())
    manifest = Manifest()
    scored = score_once(
        _east(21), request, _ctx(tmp_path), start_at=AT, router=Matcher(), manifest=manifest
    )
    plan = build_plan(
        scored, request, profile=load_defaults(), coverage=scored.coverage, manifest=manifest
    )
    assert {s.way_id for s in plan.segments} == set(range(100, 107)), "the fixture is matched"
    return plan


def _matching(plan: Plan) -> tuple[bool, str]:
    (entry,) = [e for e in plan.coverage.entries if e.source == "way_matching"]
    return entry.checked, entry.reason or ""


def test_a_refresh_that_changes_nothing_keeps_every_way(stored: Plan, tmp_path: Path) -> None:
    """There is no ways layer here, which is where it used to end with no tags at all."""
    out = rescore_plan(stored, _ctx(tmp_path), start_at=AT)

    assert out.plan.segments == stored.segments
    assert _matching(out.plan) == _matching(stored)
    assert out.delta.stopped_answering == ()


def test_the_plans_own_line_scored_again_is_not_taken_for_an_edit(
    stored: Plan, tmp_path: Path
) -> None:
    """What "find other ways" measures the others against. A plan read from a file has no way ids
    on its points, so the line was matched again and one of Portland's stretches cut differently."""
    drawn = stored.model_copy(update={"drawn_on_ways": True})
    router = Matcher()
    out = rescore_plan(
        drawn,
        _ctx(tmp_path),
        start_at=AT,
        route=drawn.route,
        only={"segment_hostility"},
        router=router,
    ).plan
    assert router.asked == 0
    assert out.segments == stored.segments


def _edited(stored: Plan) -> Route:
    """300 m of the line swapped for a street 200 m north of it."""
    return splice(stored.route, 850.0, 1150.0, _east(4, north=0.0018, begin=8))


def _edit(stored: Plan, tmp_path: Path, router: object | None) -> Refreshed:
    return rescore_plan(stored, _ctx(tmp_path), start_at=AT, route=_edited(stored), router=router)


def _ways_at_points(plan: Plan) -> list[int | None]:
    return [
        next(s.way_id for s in plan.segments if s.start_idx <= i < s.end_idx)
        for i in range(len(plan.route.points) - 1)
    ]


def test_an_edited_line_is_matched_and_stays_the_line_it_was(stored: Plan, tmp_path: Path) -> None:
    router = Matcher()
    out = _edit(stored, tmp_path, router).plan

    drawn = _edited(stored).points
    assert [(p.lat, p.lon) for p in out.route.points] == [(p.lat, p.lon) for p in drawn], (
        "the matcher's geometry must not replace the runner's"
    )
    assert router.asked == 1
    assert _ways_at_points(out) == [Matcher.way(p.lat, p.lon) for p in drawn[:-1]]
    assert _matching(out)[0]


def test_ground_an_edit_did_not_touch_keeps_the_ways_it_was_drawn_on(
    stored: Plan, tmp_path: Path
) -> None:
    class Beside(Matcher):
        """Matched whole, the last third of the line lands on the way beside it."""

        @staticmethod
        def way(lat: float, lon: float) -> int:
            return 7 if lon > LON + 14.5 * STEP else Matcher.way(lat, lon)

    out = _edit(stored, tmp_path, Beside()).plan
    assert _ways_at_points(out) == [Matcher.way(p.lat, p.lon) for p in out.route.points[:-1]]


class Down:
    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        return track, [None] * len(track.points)


class Offline:
    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        raise CacheMiss("graphhopper.map_match", "0" * 64, "static")


@pytest.mark.parametrize(
    ("router", "why"), [(None, "no router"), (Down(), "did not match"), (Offline(), "offline")]
)
def test_with_no_router_the_ground_that_did_not_move_keeps_its_ways(
    stored: Plan, tmp_path: Path, router: object | None, why: str
) -> None:
    out = _edit(stored, tmp_path, router).plan

    for point, way in zip(out.route.points, _ways_at_points(out), strict=False):
        assert way == (None if point.lat > LAT + 0.0005 else Matcher.way(point.lat, point.lon))
    checked, reason = _matching(out)
    assert checked and "new ground" in reason and why in reason

    again = rescore_plan(out, _ctx(tmp_path), start_at=AT).plan
    assert again.segments == out.segments, "and a refresh after that still knows them"


def test_a_plan_no_router_matched_is_snapped_as_it_was_the_first_time(tmp_path: Path) -> None:
    """Repair mode asks no router (scope 6.1), so an edit to one does not start to."""
    request = PlanRequest(mode="repair", date=AT.date(), start_time=AT.time())
    manifest = Manifest()
    scored = score_once(_east(21), request, _ctx(tmp_path), start_at=AT, manifest=manifest)
    plan = build_plan(
        scored, request, profile=load_defaults(), coverage=scored.coverage, manifest=manifest
    )
    router = Matcher()
    out = _edit(plan, tmp_path, router).plan
    assert router.asked == 0
    assert not _matching(out)[0]


def test_a_repaired_plan_keeps_the_pieces_its_carried_results_were_measured_on(
    stored: Plan, tmp_path: Path
) -> None:
    """Snapped to a layer when it was made, and scored again where there is none: the line has
    not moved, so cutting it afresh would only lose what was measured on the old pieces."""
    entries = [
        entry.model_copy(update={"reason": "snapped to the ways layer"})
        if entry.source == "way_matching"
        else entry
        for entry in stored.coverage.entries
    ]
    repaired = stored.model_copy(update={"coverage": CoverageManifest(entries=entries)})
    assert len(repaired.segments) > 2, "the ways are what cut this line"

    out = rescore_plan(repaired, _ctx(tmp_path), start_at=AT.replace(hour=14))
    assert out.plan.segments == repaired.segments
    assert out.delta.regrounded == ()
    before = {r.name: r for r in repaired.results}
    for result in out.plan.results:
        if result.carried:
            assert result.measurements == before[result.name].measurements

    # Nothing is carried on purpose here, and still there is no layer to cut it better with. A
    # scorer that turns out to have nothing to read keeps what it found on these pieces.
    afresh = rescore_plan(repaired, _ctx(tmp_path), start_at=AT, only=set(SCORERS)).plan
    assert afresh.segments == repaired.segments


# --- following a line -----------------------------------------------------------------


def _there_and_back(steps: int = 20) -> Route:
    lons = [*range(steps + 1), *range(steps - 1, -1, -1)]
    return Route(id="oab", points=normalize([(LAT, LON + i * STEP, None) for i in lons]))


def test_an_out_and_back_passes_a_place_twice() -> None:
    line = _there_and_back()
    found = Track(line).passes(line.points[5], 25.0)
    assert found == pytest.approx([line.points[5].cum_dist_m, line.points[35].cum_dist_m])


def test_the_way_home_is_followed_on_the_way_home() -> None:
    line = _there_and_back()
    home = line.points[30:36]
    marks = Track(line).follow(home, home[0].cum_dist_m, 25.0, 250.0)
    assert [m.at_m for m in marks] == pytest.approx([p.cum_dist_m for p in home])


def test_a_line_that_leaves_is_picked_up_where_it_comes_back() -> None:
    line = _east(21)
    away = splice(line, 550.0, 1450.0, _east(10, north=0.01, begin=5))
    marks = Track(line).follow(away.points, 0.0, 2.0, 250.0)
    for point, mark in zip(away.points, marks, strict=True):
        if point.lat > LAT + 0.005:
            assert mark.at_m is None and mark.gap_m > 500
        else:
            same = next(p for p in line.points if p.lon == point.lon)
            assert mark.at_m == pytest.approx(same.cum_dist_m, abs=1)
