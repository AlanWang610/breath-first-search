"""Raised floors, place notes and accepted roads, from the file to the flag (6.2, 6.3, 7.8).

Every one of these has to change a plan and has to be unable to weaken a safety limit, so
each is tested at the scorer it reaches rather than at the file it is kept in.
"""

from __future__ import annotations

import dataclasses
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from shapely.geometry import Point
from tests.unit.test_scorers import (
    LON,
    _close_caches,
    _codes,
    _crossing_way,
    _ctx,
    _flag,
    _route,
    _segments,
    _summary,
    _values,
    _write_points,
    _write_ways,
)

from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.measurement import FlagKind, ScorerResult, SegmentMeasurement, Tier
from longrun.core.preferences.floors import FloorViolation, SafetyFloors
from longrun.core.preferences.standing import (
    ACCEPTED_FILE,
    FLOORS_FILE,
    NOTES_FILE,
    PlaceNote,
    Standing,
    add_note,
    load_notes,
    load_standing,
    raise_floor,
    remove_note,
    save_accepted,
    standing_dir,
    standing_for,
)
from longrun.core.preferences.store import ProfileError, load_defaults, state_entry
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.scorers.crossings import crossings
from longrun.core.scorers.grade import grade, sustained_runs
from longrun.core.scorers.hostility import segment_hostility
from longrun.core.scorers.resupply_schedule import refills_needed, resupply_schedule
from longrun.core.scorers.scenery import scenery
from longrun.core.scorers.surface import surface_profile

__all__ = ["_close_caches"]

START = datetime(2026, 9, 4, 7, 0)


def _etas(route: Route, minutes: float) -> list[datetime]:
    n = len(route.points) - 1
    return [START + timedelta(minutes=minutes * i / n) for i in range(n + 1)]


# --- the files --------------------------------------------------------------------


def test_nothing_on_disk_is_nothing_standing() -> None:
    assert load_standing() == Standing()


def test_the_files_live_beside_the_profile_and_read_back(tmp_path: Path) -> None:
    assert standing_dir() == tmp_path / "home"
    raise_floor("dry_gap_hard_min", 100.0)
    added = add_note("overgrown in summer", way_id=7, on=date(2026, 12, 24))
    save_accepted({7: 3, 5: 2}, on=date(2026, 12, 24))

    held = load_standing()
    assert held.floors.dry_gap_hard_min == 100.0
    assert held.notes == (added,)
    assert held.accepted == {5: 2, 7: 3}
    raw = yaml.safe_load((standing_dir() / NOTES_FILE).read_text())
    assert raw["notes"][0]["provenance"] == "stated"


def test_a_floor_is_raised_and_never_lowered() -> None:
    raise_floor("wbgt_hard_c", 27.0)
    with pytest.raises(FloorViolation):
        raise_floor("wbgt_hard_c", 31.0)
    with pytest.raises(ProfileError, match="no floor called heat"):
        raise_floor("heat", 1.0)
    assert load_standing().floors.wbgt_hard_c == 27.0


def test_a_loosened_floor_written_by_hand_is_refused_when_read() -> None:
    standing_dir().mkdir(parents=True)
    (standing_dir() / FLOORS_FILE).write_text("lts_hard: 5\n")
    with pytest.raises(FloorViolation):
        load_standing()


@pytest.mark.parametrize("text", ["ways: [1, 2]", "[1, 2]", "ways: {a: b}", "{"])
def test_a_file_that_will_not_read_is_an_error_and_not_an_empty_one(text: str) -> None:
    standing_dir().mkdir(parents=True)
    (standing_dir() / ACCEPTED_FILE).write_text(text)
    with pytest.raises(ProfileError):
        load_standing()


def test_a_note_is_somewhere_and_ids_are_not_reused_while_held() -> None:
    first, second = add_note("a", way_id=1), add_note("b", way_id=2)
    assert (first.id, second.id) == ("n1", "n2")
    assert remove_note("n1").note == "a"
    assert add_note("c", way_id=3).id == "n3"
    assert [n.id for n in load_notes()] == ["n2", "n3"]
    with pytest.raises(ProfileError, match="n1"):
        remove_note("n1")
    here = LatLon(lat=39.0, lon=-94.0)
    for where in ({}, {"way_id": 1, "area": [here]}, {"area": [here, here]}):
        with pytest.raises(ProfileError):
            add_note("nowhere", **where)
    with pytest.raises(ProfileError):
        add_note("", way_id=1)


def test_a_note_covers_a_way_a_circle_or_a_polygon() -> None:
    route = _route(5)
    mid = route.points[2]
    box = [(-1, -1), (-1, 1), (1, 1), (1, -1)]
    ring = [LatLon(lat=mid.lat + a * 1e-4, lon=mid.lon + b * 1e-4) for a, b in box]
    way = PlaceNote(id="n1", note="x", way_id=9)
    circle = PlaceNote(id="n2", note="x", area=[LatLon(lat=mid.lat, lon=mid.lon)], radius_m=20)
    polygon = PlaceNote(id="n3", note="x", area=ring)

    assert way.covers(9, []) and not way.covers(None, route.points)
    for note in (circle, polygon):
        assert note.covers(None, route.points[1:4])
        assert not note.covers(None, route.points[:2])

    # Its corners in an order whose edges cross: all it encloses, and not one side of it.
    crossed = PlaceNote(id="n4", note="x", area=[ring[i] for i in (0, 1, 3, 2)])
    for off in (-0.8e-4, 0.8e-4):
        assert crossed.covers(None, [mid.model_copy(update={"lat": mid.lat + off})]), off
    # Gone round twice in the middle, which is no hole in it.
    twice = [(-2, -2), (-2, 2), (2, 2), (2, -2), (-1, -2.5), (-1, 1), (1, 1), (1, -1)]
    area = [LatLon(lat=mid.lat + a * 1e-4, lon=mid.lon + b * 1e-4) for a, b in twice]
    assert PlaceNote(id="n5", note="x", area=area).covers(None, [mid])


# --- the hostility priors ---------------------------------------------------------


@pytest.fixture
def busy(tmp_path: Path) -> tuple[Path, Route, list[Any]]:
    """LTS 3 on way 1, LTS 4 on way 2."""
    route = _route(21)
    way_ids = [1] * 10 + [2] * 11
    road = {"lanes": "2", "maxspeed": "35 mph", "highway": "secondary"}
    fast = {"lanes": "4", "maxspeed": "50 mph", "highway": "primary"}
    _write_ways(tmp_path, route, way_ids, {1: road, 2: fast})
    return tmp_path, route, _segments(route, way_ids)


def _with(root: Path, **standing: Any) -> Any:
    return dataclasses.replace(_ctx(root), standing=Standing(**standing))


def _score(busy: tuple[Path, Route, list[Any]], **standing: Any) -> ScorerResult:
    root, route, segments = busy
    return segment_hostility(route, segments, _with(root, **standing))


def test_a_road_run_before_halves_the_soft_flag_and_not_the_hard_one(busy: Any) -> None:
    before, after = _score(busy), _score(busy, accepted={1: 4, 2: 9})

    assert _codes(before) == _codes(after) == ["lts_3", "lts_4"]
    assert _flag(after, "lts_3").severity == _flag(before, "lts_3").severity / 2
    assert "run before" in _flag(after, "lts_3").detail
    assert _flag(after, "lts_4") == _flag(before, "lts_4")
    # The measurement is of the road: a remembered one is no calmer.
    first = busy[2][0].id
    assert _values(after, first)["lts"] == _values(before, first)["lts"] == 3
    assert _values(after, first)["familiar_runs"] == 4
    assert "familiar_runs" not in _values(before, first)


def test_a_note_to_avoid_is_a_soft_flag_in_the_runners_own_words(busy: Any) -> None:
    note = PlaceNote(id="n1", note="loose dogs", way_id=2, severity=0.8)
    result = _score(busy, notes=(note,))

    flag = _flag(result, "place_note")
    assert (flag.kind, flag.tier, flag.severity) == (FlagKind.SOFT, Tier.COMFORT, 0.8)
    assert "loose dogs" in flag.detail
    assert _flag(result, "lts_4").kind is FlagKind.HARD


def test_a_good_note_softens_a_soft_flag_and_can_never_touch_a_hard_one(busy: Any) -> None:
    notes = tuple(PlaceNote(id=f"n{w}", note="fine", way_id=w, effect="good") for w in (1, 2))
    before, after = _score(busy), _score(busy, notes=notes)

    assert _flag(after, "lts_3").severity == _flag(before, "lts_3").severity / 2
    assert _flag(after, "lts_4") == _flag(before, "lts_4")
    assert "place_note" not in _codes(after)


def test_a_note_reaches_a_stretch_with_no_way_at_all(tmp_path: Path) -> None:
    route = _route(5)
    _write_ways(tmp_path, route, [1] * 5, {1: {"highway": "path"}})
    segments = _segments(route, [None] * 5)  # type: ignore[list-item]
    here = route.points[2]
    note = PlaceNote(
        id="n1", note="washed out", area=[LatLon(lat=here.lat, lon=here.lon)], radius_m=30
    )
    result = segment_hostility(route, segments, _with(tmp_path, notes=(note,)))
    assert _codes(result) == ["place_note"]


# --- raised floors ----------------------------------------------------------------


def test_a_raised_lts_floor_makes_a_soft_flag_hard(busy: Any) -> None:
    result = _score(busy, floors=SafetyFloors(lts_hard=3))
    assert _flag(result, "lts_3").kind is FlagKind.HARD
    assert _flag(result, "lts_3").tier is Tier.SAFETY


def test_a_raised_crossing_floor_catches_a_slower_road(tmp_path: Path) -> None:
    route = _route(11)
    primary = {"highway": "primary", "maxspeed": "35"}
    _write_ways(
        tmp_path,
        route,
        [1] * 11,
        {1: {"highway": "path"}},
        extra=[(5, primary, _crossing_way(route, 5))],
    )
    _write_points(tmp_path, [{"kind": "bench"}], [Point(LON + 0.01, 37.0)])
    segments = _segments(route, [1] * 11)

    shipped = crossings(route, segments, _ctx(tmp_path))
    raised = crossings(
        route, segments, _with(tmp_path, floors=SafetyFloors(crossing_hard_speed_kph=30.0))
    )
    assert _codes(shipped) == ["unsignalized_primary_crossing_low_speed"]
    assert _codes(raised) == ["unsignalized_primary_crossing"]
    assert raised.flags[0].kind is FlagKind.HARD


def test_a_raised_dry_gap_floor_is_hard_below_the_runners_own_soft_line(tmp_path: Path) -> None:
    """A 70 min gap, soft line 90. With the floor at 60 it must not fall between the two."""
    route = _route(11)
    _write_points(tmp_path, [{"kind": "bench"}], [Point(LON, 37.0)])
    segments = _segments(route, [1] * 11)
    etas = _etas(route, 70)

    assert resupply_schedule(route, segments, _ctx(tmp_path), etas).flags == []
    ctx = _with(tmp_path, floors=SafetyFloors(dry_gap_hard_min=60.0))
    assert _codes(resupply_schedule(route, segments, ctx, etas)) == ["dry_gap_above_hard_floor"]


def test_a_raised_heat_floor_is_hard_even_below_the_shipped_soft_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from longrun.core.scorers import heat

    route = _route(5)
    segments = _segments(route, [1] * 5)
    reading = SimpleNamespace(
        temp_c=20.0, relative_humidity_pct=50.0, wind_speed_ms=1.0, cloud_cover_pct=100.0
    )
    forecast = SimpleNamespace(
        answered=True,
        utc_offset_hours=-7.0,
        for_segments=lambda segments, etas=None: [reading for _ in segments],
        at_distance=lambda *_: reading,
        coverage=lambda: [],
    )
    monkeypatch.setattr(heat, "route_forecast", lambda *_, **__: forecast)
    monkeypatch.setattr(heat, "window_gap_entry", lambda *_: None)

    cool = heat.heat_stress(route, segments, _ctx(tmp_path), _etas(route, 10))
    measured = min(float(m.values["wbgt_c"]) for m in cool.measurements if "wbgt_c" in m.values)
    assert measured < heat.WBGT_SOFT_C and cool.flags == []

    ctx = _with(tmp_path, floors=SafetyFloors(wbgt_hard_c=measured - 1.0))
    flags = heat.heat_stress(route, segments, ctx, _etas(route, 10)).flags
    assert {(f.kind, f.severity) for f in flags} == {(FlagKind.HARD, 1.0)}


# --- carrying water ---------------------------------------------------------------


def test_refills_are_the_fewest_that_reach_the_finish() -> None:
    # 500 ml lasts 50 min at 10 ml a minute.
    assert refills_needed([], 45.0, 500.0) == 0
    assert refills_needed([20.0, 40.0, 60.0, 85.0], 120.0, 500.0) == 2
    assert refills_needed([20.0], 120.0, 500.0) is None


def test_a_stated_capacity_flags_the_gap_it_cannot_cover(tmp_path: Path) -> None:
    route = _route(11)
    _write_points(tmp_path, [{"kind": "bench"}], [Point(LON, 37.0)])
    segments, etas = _segments(route, [1] * 11), _etas(route, 80)

    shipped = resupply_schedule(route, segments, _ctx(tmp_path), etas)
    assert shipped.flags == [], "nobody said they carry 500 ml"
    assert _summary(shipped)["refills_needed"] is None

    small = _ctx(tmp_path, state_entry(load_defaults(), "carry_capacity_ml", 400))
    flag = _flag(resupply_schedule(route, segments, small, etas), "carry_capacity_short")
    assert (flag.kind, flag.tier) == (FlagKind.SOFT, Tier.PHYSIOLOGICAL)
    big = _ctx(tmp_path, state_entry(load_defaults(), "carry_capacity_ml", 1000))
    assert resupply_schedule(route, segments, big, etas).flags == []


# --- surface strength -------------------------------------------------------------


def test_surface_weight_scales_the_flag_and_its_sign_turns_it_round(tmp_path: Path) -> None:
    route = _route(41)
    _write_ways(tmp_path, route, [1] * 41, {1: {"highway": "residential", "surface": "asphalt"}})
    segments = _segments(route, [1] * 41)

    def flags(value: str, weight: float) -> list[tuple[str, float]]:
        ctx = _ctx(tmp_path, state_entry(load_defaults(), "surface", value, weight=weight))
        return [
            (f.reason_code, round(f.severity, 3))
            for f in surface_profile(route, segments, ctx).flags
            if "shoulder" not in f.reason_code
        ]

    assert flags("dirt", 1.0) == [("sustained_paved", 1.0)]
    assert flags("dirt", 0.25) == [("sustained_paved", 0.25)]
    assert flags("dirt", 0.0) == []
    assert flags("dirt", -0.5) == [], "avoiding dirt, pavement is no offence"
    assert flags("paved", -0.5) == [("sustained_paved", 0.5)]


# --- grade ------------------------------------------------------------------------


def _climb(pct: float, dip_at: int | None = None) -> Route:
    """2 km flat, 2 km at `pct`, 2 km flat, with one point that dips if asked."""
    route = _route(61)
    rise = [min(max(p.cum_dist_m - 2000.0, 0.0), 2000.0) * pct / 100.0 for p in route.points]
    if dip_at is not None:
        rise[dip_at] = rise[dip_at - 1] - 1.0
    points = [
        p.model_copy(update={"ele_m": 100.0 + r}) for p, r in zip(route.points, rise, strict=True)
    ]
    return route.model_copy(update={"points": points})


def _grade(tmp_path: Path, route: Route, **preference: float) -> ScorerResult:
    ctx = _ctx(tmp_path, state_entry(load_defaults(), "grade", preference))
    return grade(route, _segments(route, [1] * 61, max_len_m=500.0), ctx)


def test_a_kilometre_past_the_limit_is_flagged_once_dip_or_no_dip(tmp_path: Path) -> None:
    for route in (_climb(12.0), _climb(12.0, dip_at=30)):
        result = _grade(tmp_path, route)
        assert _codes(result) == ["sustained_climb"]
        assert result.flags[0].severity == pytest.approx(0.6, abs=0.07)
        assert result.flags[0].kind is FlagKind.SOFT
    assert _codes(_grade(tmp_path, _climb(12.0), max_climb_pct=15)) == []
    assert _codes(_grade(tmp_path, _climb(-12.0))) == ["sustained_descent"]
    assert _codes(_grade(tmp_path, _climb(9.0))) == []


def test_a_wall_shorter_than_a_kilometre_is_not_sustained() -> None:
    route = _route(61)
    steep = [min(p.cum_dist_m, 500.0) * 0.15 for p in route.points]
    assert sustained_runs(route, list(steep), 10.0, climbing=True) == []


def test_hills_are_costed_only_with_a_sign_and_in_its_direction(tmp_path: Path) -> None:
    route = _climb(6.0)
    assert _grade(tmp_path, route).flags == []
    avoiding = _grade(tmp_path, route, hills=-0.5)
    seeking = _grade(tmp_path, route, hills=0.5)
    assert set(_codes(avoiding)) == {"hilly_against_preference"}
    assert set(_codes(seeking)) == {"flat_against_preference"}
    assert max(f.severity for f in avoiding.flags) == pytest.approx(0.3, abs=0.02)
    assert not {f.segment_id for f in avoiding.flags} & {f.segment_id for f in seeking.flags}


def test_no_terrain_is_not_flat(tmp_path: Path) -> None:
    route = _route(61)
    result = grade(route, _segments(route, [1] * 61), _ctx(tmp_path))
    assert result.measurements == []
    assert not result.coverage[0].checked


# --- scenery ----------------------------------------------------------------------


def test_streets_are_flagged_for_a_runner_who_wants_paths(tmp_path: Path) -> None:
    route = _route(31)
    way_ids = [1] * 10 + [2] * 10 + [3] * 11
    _write_ways(
        tmp_path,
        route,
        way_ids,
        {
            1: {"highway": "residential"},
            2: {"highway": "path"},
            3: {"highway": "footway", "footway": "sidewalk"},
        },
    )
    segments = _segments(route, way_ids)

    def run(value: float) -> ScorerResult:
        profile = state_entry(load_defaults(), "scenery_vs_directness", value)
        return scenery(route, segments, _ctx(tmp_path, profile))

    assert _summary(run(0.0))["off_street_fraction"] == pytest.approx(1 / 3, abs=0.02)
    assert run(0.0).flags == run(-1.0).flags == []
    flagged = run(0.6).flags
    assert [f.severity for f in flagged] == [0.6, 0.6]
    assert segments[1].id not in {f.segment_id for f in flagged}


def test_a_route_summary_measurement_type_is_unchanged(busy: Any) -> None:
    """The priors add keys to a segment and never to the route's own totals."""
    plain: SegmentMeasurement = next(
        m for m in _score(busy).measurements if m.segment_id == ROUTE_SUMMARY_ID
    )
    noted = _score(busy, accepted={1: 2})
    assert _summary(noted) == plain.values


# --- what review #11 found ----------------------------------------------------------


@pytest.mark.parametrize("floor", ["wbgt_hard_c", "crossing_hard_speed_kph", "dry_gap_hard_min"])
@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_a_floor_that_is_not_a_number_is_refused_typed_or_written(floor: str, value: str) -> None:
    """Every comparison with NaN is false, so as a floor it passed and then flagged nothing."""
    with pytest.raises(ProfileError, match="finite"):
        raise_floor(floor, float(value))
    assert not (standing_dir() / FLOORS_FILE).exists()
    standing_dir().mkdir(parents=True)
    (standing_dir() / FLOORS_FILE).write_text(f"{floor}: {value.replace('nan', '.nan')}\n")
    if value != "nan":
        (standing_dir() / FLOORS_FILE).write_text(f"{floor}: {value.replace('inf', '.inf')}\n")
    with pytest.raises(ProfileError, match="finite"):
        load_standing()


def test_two_floors_raised_at_once_are_both_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from longrun.core.preferences import standing

    tightened = standing._tightened

    def slowly(raw: dict[str, Any], path: Path) -> SafetyFloors:
        time.sleep(0.05)
        return tightened(raw, path)

    monkeypatch.setattr(standing, "_tightened", slowly)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(raise_floor, ["wbgt_hard_c", "dry_gap_hard_min"], [27.0, 40.0]))
    held = standing.load_floors()
    assert (held.wbgt_hard_c, held.dry_gap_hard_min) == (27.0, 40.0)


def test_a_note_takes_no_infinite_radius() -> None:
    here = [LatLon(lat=39.0, lon=-94.0)]
    with pytest.raises(ProfileError, match="finite"):
        add_note("everywhere", area=here, radius_m=float("inf"))


def test_another_profile_brings_its_own_notes_and_never_a_looser_floor(tmp_path: Path) -> None:
    raise_floor("wbgt_hard_c", 27.0)
    add_note("mine", way_id=1)
    save_accepted({1: 5})
    other = tmp_path / "other"
    raise_floor("wbgt_hard_c", 29.0, other)
    raise_floor("dry_gap_hard_min", 90.0, other)
    add_note("theirs", way_id=2, directory=other)

    held = standing_for(other / "profile.yaml")
    assert [note.note for note in held.notes] == ["theirs"]
    assert held.accepted == {}
    assert (held.floors.wbgt_hard_c, held.floors.dry_gap_hard_min) == (27.0, 90.0)
    assert standing_for(None).notes[0].note == "mine"
    assert standing_for(None, leave_out=True) == Standing()


def test_a_hard_flag_is_severity_one_where_the_floor_was_raised_too(tmp_path: Path) -> None:
    ctx = dataclasses.replace(_ctx(tmp_path), standing=Standing(floors=SafetyFloors(lts_hard=2)))
    route = _route(5)
    _write_ways(tmp_path, route, [1] * 5, {1: {"highway": "tertiary", "maxspeed": "25 mph"}})
    result = segment_hostility(route, _segments(route, [1] * 5), ctx)
    hard = [flag for flag in result.flags if flag.kind is FlagKind.HARD]
    assert hard and hard[0].reason_code == "lts_2"
    assert {flag.severity for flag in hard} == {1.0}
