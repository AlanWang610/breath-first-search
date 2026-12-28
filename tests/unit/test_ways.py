"""A plan scored again keeps the ways it was matched to (review #16, scope 7.8, 10.3).

A drawn plan's way ids come from the router's own match. A refresh and an edit used to lose
them: re-derived from a ways layer where there was one, and gone where there was not, so a
refresh that changed nothing changed the plan's traffic stress, surface and lighting.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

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
from longrun.core.plan.ways import with_way_ids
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


# --- a way the match skipped (ADR 0123) --------------------------------------------------


class Skips(Matcher):
    """A graph without the service road the new stretch is on: matched to the street beside it."""

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        matched, ids = super().map_match(track)
        points = [
            p.model_copy(update={"lat": p.lat - 0.0002}) if p.lat > LAT + 0.0005 else p
            for p in matched.points
        ]
        return matched.model_copy(update={"points": points}), ids


def _ways_layer(root: Path, *ways: tuple[int, float, str]) -> None:
    """Streets running east at some latitudes, north of the line's own."""
    import geopandas
    from shapely.geometry import LineString

    lines = [
        LineString([(LON - 0.01, LAT + north), (LON + 0.04, LAT + north)]) for _, north, _ in ways
    ]
    frame = geopandas.GeoDataFrame(
        {"way_id": [w[0] for w in ways], "highway": [w[2] for w in ways]},
        geometry=lines,
        crs="EPSG:4326",
    )
    frame.to_file(root / "ways.gpkg", driver="GPKG")


def _on_network(plan: Plan) -> tuple[str, list[int]]:
    assert plan.verify is not None
    (check,) = [c for c in plan.verify.results if c.name == "on_network"]
    return check.status, check.points


def test_an_edited_line_is_measured_from_the_way_it_is_on_and_not_from_the_match(
    stored: Plan, tmp_path: Path
) -> None:
    """Check 2 failed after `edit choose`, 24 m from a match that had skipped the service road the
    line was on, and passed on the same points after `refresh`."""
    root = tmp_path / "layers"
    root.mkdir()
    _ways_layer(
        root, (1, 0.0, "residential"), (900, 0.0016, "residential"), (55, 0.0018, "service")
    )
    line = _edited(stored)
    router = Skips()
    out = rescore_plan(stored, _ctx(root), start_at=AT, route=line, router=router).plan
    assert router.asked == 1
    assert _on_network(out) == ("passed", [])
    new = [i for i, p in enumerate(out.route.points[:-1]) if p.lat > LAT + 0.0005]
    # Its two corners are near the match, on the way over from the old line.
    assert {_ways_at_points(out)[i] for i in new[1:-1]} == {55}, "and it has that way's tags"
    old = [i for i in range(len(out.route.points) - 1) if i not in new and i + 1 not in new]
    assert all(
        _ways_at_points(out)[i] == Matcher.way(out.route.points[i].lat, out.route.points[i].lon)
        for i in old
    )
    assert _on_network(rescore_plan(out, _ctx(root), start_at=AT).plan) == ("passed", [])


def test_ground_with_no_way_fails_after_the_edit_and_after_the_refresh(
    stored: Plan, tmp_path: Path
) -> None:
    root = tmp_path / "layers"
    root.mkdir()
    _ways_layer(root, (1, 0.0, "residential"), (900, 0.0016, "residential"))
    line = _edited(stored)
    out = rescore_plan(stored, _ctx(root), start_at=AT, route=line, router=Skips()).plan
    status, points = _on_network(out)
    new = [i for i, p in enumerate(out.route.points) if p.lat > LAT + 0.0005]
    assert status == "failed" and points == new

    # With the layer it is measured again; with none it is not cleared by nobody looking.
    for again in (_ctx(root), _ctx(tmp_path)):
        assert _on_network(rescore_plan(out, again, start_at=AT).plan) == ("failed", new)


def test_a_match_that_leaves_ground_the_edit_did_not_touch_fails_nothing_there(
    stored: Plan, tmp_path: Path
) -> None:
    """There is no layer here to ask, and the plan as it was had passed."""

    class Strays(Matcher):
        def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
            matched, ids = super().map_match(track)
            points = [
                p.model_copy(update={"lat": p.lat + 0.0002}) if p.lon > LON + 15 * STEP else p
                for p in matched.points
            ]
            return matched.model_copy(update={"points": points}), ids

    out = _edit(stored, tmp_path, Strays()).plan
    # But for the last point, which nothing leaves.
    assert [i for i in _on_network(out)[1] if i < len(out.route.points) - 1] == []


def _freeway(at_step: float) -> Any:
    """A road straight across the line that shares no point with it, as one overhead does."""
    from shapely.geometry import LineString

    lon = LON + at_step * STEP
    return LineString([(lon, LAT - 0.002), (lon, LAT + 0.002)])


def test_a_stretch_put_in_takes_nothing_from_what_is_known_of_the_rest(
    stored: Plan, tmp_path: Path
) -> None:
    """Choosing another way at km 49 made a freeway overhead at km 18 one to walk across: no
    point of the line knew its way any more, so none of it could be asked (results/175)."""
    from longrun.core.scorers._common import RouteFrame

    drawn = stored.model_copy(update={"drawn_on_ways": True})
    road, lon = _freeway(3.5), LON + 3.5 * STEP
    for router, chosen_is_known in ((Matcher(), True), (None, False)):
        plan = _edit(drawn, tmp_path, router).plan
        assert plan.drawn_on_ways is chosen_is_known
        assert bool(plan.drawn_parts) is not chosen_is_known

        read = with_way_ids(Plan.model_validate_json(plan.model_dump_json()))
        frame = RouteFrame(read.route)
        assert frame.meets_at_a_node(road, lon, LAT) is False, "it passes overhead"
        put_in = next(p for p in read.route.points if p.lat > LAT + 0.0005)
        there = frame.meets_at_a_node(road, put_in.lon, put_in.lat)
        assert there is (False if chosen_is_known else None), "nobody drew that part"


def test_a_line_drawn_by_hand_beside_the_street_is_not_one_the_router_drew(
    stored: Plan, tmp_path: Path
) -> None:
    class Street(Matcher):
        """Puts what is drawn 200 m north on the street it is 5 m off."""

        def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
            matched, ids = super().map_match(track)
            points = [
                p.model_copy(update={"lat": p.lat - 0.000045}) if p.lat > LAT + 0.0005 else p
                for p in matched.points
            ]
            return matched.model_copy(update={"points": points}), ids

    plan = _edit(stored.model_copy(update={"drawn_on_ways": True}), tmp_path, Street()).plan
    assert plan.drawn_on_ways is False
    parts = {i for first, last in plan.drawn_parts for i in range(first, last + 1)}
    by_hand = {i for i, p in enumerate(plan.route.points) if p.lat > LAT + 0.0005}
    assert parts and by_hand and not parts & by_hand
