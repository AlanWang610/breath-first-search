"""A prohibited stretch of a supplied line, asked of the router before it is believed (scope 7.6).

Both directions matter as much. A legal run whose watch was a few metres out must not fail, or
be moved, for the private drive beside it; and a run that really was on the private road must
still fail, though the router - whose foot graph has no private road in it - says otherwise.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import LineString
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.data.cache import CacheMiss
from longrun.core.data.file_store import LayerNotFound
from longrun.core.geo.gpx import gpx_read, gpx_write, normalize
from longrun.core.geo.matching import assign_way_ids
from longrun.core.geo.segments import segment_route
from longrun.core.models.geometry import Route
from longrun.core.models.measurement import FlagKind, ScorerResult
from longrun.core.models.plan import Plan
from longrun.core.models.profile import PreferenceProfile
from longrun.core.plan.warnings import explicit_warnings
from longrun.core.preferences.standing import NOTHING_STANDING
from longrun.core.scorers.hostility import segment_hostility
from longrun.core.scorers.legality import legality
from longrun.core.verify.runner import gpx_verify

LAT, LON = 37.7955, -122.41
#: Metres to degrees here, near enough for a street.
N, E = 1 / 111_000, 1 / 88_000

STREET, DRIVE = 1, 2


def _line(*offsets: tuple[float, float]) -> list[tuple[float, float]]:
    """`(metres east, metres north)` as `(lon, lat)`."""
    return [(LON + east * E, LAT + north * N) for east, north in offsets]


def _ways(drive_north_m: float) -> gpd.GeoDataFrame:
    """A street a kilometre long, and a private road beside its middle."""
    return gpd.GeoDataFrame(
        {"way_id": [STREET, DRIVE], "highway": ["residential"] * 2, "access": [None, "private"]},
        geometry=[
            LineString(_line((0, 0), (1000, 0))),
            LineString(_line((300, 0), (300, drive_north_m), (700, drive_north_m), (700, 0))),
        ],
        crs="EPSG:4326",
    )


def _route(north: Callable[[int], float]) -> Route:
    """A point every 10 m, each `north(metres along)` of the street."""
    at = _line(*((m, north(m)) for m in range(0, 1001, 10)))
    return Route(id="given", points=normalize([(lat, lon, None) for lon, lat in at]))


class Matcher:
    """A foot graph with only the street in it, which is every router's answer to a trespass."""

    def __init__(self, ids: int | None = STREET, fails: Exception | None = None) -> None:
        self.asked: list[Route] = []
        self.ids, self.fails = ids, fails

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        self.asked.append(track)
        if self.fails is not None:
            raise self.fails
        points = [p.model_copy(update={"lat": LAT}) for p in track.points]
        return track.model_copy(update={"points": points}), [self.ids] * len(points)


class Layers:
    def __init__(self, ways: gpd.GeoDataFrame) -> None:
        self._ways = ways

    def ways_in_corridor(self, box: Any) -> gpd.GeoDataFrame:
        return self._ways

    def points_in_corridor(self, box: Any, kinds: Any, layer: str = "nodes") -> gpd.GeoDataFrame:
        raise LayerNotFound(f"no {layer} layer")

    def vintage(self, layer: str) -> None:
        return None


def _scored(route: Route, ways: gpd.GeoDataFrame, matcher: Any) -> tuple[ScorerResult, Any]:
    segments = segment_route(route, way_ids=assign_way_ids(route, ways).way_ids)
    return legality(
        route, segments, SimpleNamespace(layers=Layers(ways), matcher=matcher, drawn=False)
    ), segments


def _check_5(route: Route, segments: Any, result: ScorerResult) -> Any:
    from longrun.core.models.request import PlanRequest

    asked = PlanRequest(mode="repair", date=datetime(2026, 3, 15).date())
    report = gpx_verify(route, asked, segments=segments, results=[result])
    return next(check for check in report.results if check.number == 5)


def _wander(m: int) -> float:
    """A watch four metres out one way and then the other, and for 40 m nearer the drive."""
    return 6.5 if 480 <= m <= 520 else 4.0 if m % 100 < 50 else -4.0


def _on_the_drive(m: int) -> float:
    """Along the drive, 30 m from the street, with the same watch."""
    return 30 + _wander(m) / 2 if 300 <= m <= 700 else _wander(m)


def test_a_legal_run_beside_a_private_drive_is_said_to_be_unverified_and_not_flagged() -> None:
    route = _route(_wander)
    result, segments = _scored(route, _ways(12), Matcher())

    doubted = [m for m in result.measurements if m.values.get("unverified")]
    assert doubted and all(m.values["unverified"] == "access_private" for m in doubted)
    assert all(m.values["prohibited"] is False and m.confidence < 0.5 for m in doubted)
    assert result.flags == []
    five = _check_5(route, segments, result)
    assert five.status == "skipped" and "km 0.5" in (five.detail or "")
    said = explicit_warnings([result], segments, SimpleNamespace(entries=[]))  # type: ignore[arg-type]
    assert "may be on a way closed to runners at km 0.5" in said[0]


@pytest.mark.parametrize("noisy", [False, True])
def test_a_run_along_the_private_road_is_a_hard_flag_whatever_the_router_says(noisy: bool) -> None:
    route = _route(_on_the_drive if noisy else lambda m: 30.0 if 300 <= m <= 700 else 0.0)
    matcher = Matcher()
    result, segments = _scored(route, _ways(30), matcher)

    assert matcher.asked, "it was asked, and what it said did not clear the runner"
    hard_m = sum(s.length_m for s in segments if s.id in {f.segment_id for f in result.flags})
    assert hard_m == pytest.approx(460, abs=60)
    assert {(f.kind, f.reason_code) for f in result.flags} == {(FlagKind.HARD, "access_private")}
    assert "not confirmed" not in (result.flags[0].detail or "")
    assert _check_5(route, segments, result).status == "failed"


def test_a_router_that_has_the_way_and_puts_the_line_on_it_confirms_it() -> None:
    result, _ = _scored(_route(_wander), _ways(12), Matcher(ids=DRIVE))
    assert result.flags


@pytest.mark.parametrize(
    ("matcher", "why"),
    [
        (None, "no router was there"),
        (Matcher(ids=None), "the router could not match"),
        (Matcher(fails=RuntimeError("down")), "the router could not match"),
        (Matcher(fails=CacheMiss("graphhopper.map_match", "x", "static")), "offline"),
    ],
)
def test_with_nobody_to_ask_the_flag_stands_and_says_so(matcher: Any, why: str) -> None:
    result, _ = _scored(_route(_wander), _ways(12), matcher)
    assert result.flags
    assert all(f"not confirmed: {why}" in (f.detail or "") for f in result.flags)


def test_a_line_a_router_drew_is_not_asked_about() -> None:
    line = _route(lambda m: 12.0)
    drawn = line.model_copy(
        update={"points": [p.model_copy(update={"way_id": DRIVE}) for p in line.points]}
    )
    matcher = Matcher()
    segments = segment_route(drawn, way_ids=[DRIVE] * len(drawn.points))
    result = legality(
        drawn, segments, SimpleNamespace(layers=Layers(_ways(12)), matcher=matcher, drawn=False)
    )  # type: ignore[arg-type]
    assert matcher.asked == [] and result.flags
    assert "not confirmed" not in (result.flags[0].detail or "")


def test_one_question_is_asked_of_a_stretch_and_its_approaches() -> None:
    """Not of the whole line: a hundred kilometres is a slow match, and a gap ends it."""
    matcher = Matcher()
    long = normalize([(LAT + _wander(m) * N, LON + m * E, None) for m in range(-3000, 4001, 10)])
    _scored(Route(id="given", points=long), _ways(12), matcher)
    assert len(matcher.asked) == 1
    assert 600 <= matcher.asked[0].length_m <= 700


class StreetEngine:
    """GraphHopper with one street, on a server that is never reached."""

    detours = 0

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def paths(self, body: dict[str, Any], waypoints: Any) -> list[dict[str, Any]]:
        StreetEngine.detours += 1
        coords = [[p.lon, LAT - 60 * N] for p in waypoints]
        return [{"points": {"coordinates": coords}, "distance": 1.0, "time": 1, "details": {}}]

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        return Matcher().map_match(track)

    def match_path(self, track: Route) -> dict[str, Any]:
        return {"points": {"coordinates": [[p.lon, p.lat] for p in track.points]}}


@pytest.mark.parametrize(("north", "off"), [(_wander, False), (_on_the_drive, True)])
def test_a_repair_moves_a_line_only_for_a_way_it_is_confirmed_to_be_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, north: Any, off: bool
) -> None:
    monkeypatch.setattr("longrun.core.routing.graphhopper.GraphHopperRouter", StreetEngine)
    monkeypatch.setattr("longrun.planning._answers", lambda url: True)
    monkeypatch.setattr(StreetEngine, "detours", 0)
    monkeypatch.setenv("LONGRUN_GRAPHHOPPER_URL", "http://router.invalid")
    monkeypatch.setenv("LONGRUN_CACHE_DIR", str(tmp_path / "cache"))
    root = tmp_path / "fixtures"
    root.mkdir()
    _ways(30 if off else 12).to_file(root / "ways.geojson", driver="GeoJSON")
    route = _route(north)
    given = tmp_path / "given.gpx"
    gpx_write(route, given)

    out = tmp_path / "out"
    said = CliRunner().invoke(
        app,
        ["repair", str(given), "--date", "2026-03-15", "--utc-offset", "-7"]
        + ["--fixtures", str(root), "--out", str(out), "--rounds", "2"],
    )

    assert said.exit_code == 0, said.output
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    five = next(c for c in plan.verify.results if c.number == 5)  # type: ignore[union-attr]
    assert (StreetEngine.detours > 0) is off
    if not off:
        assert five.status == "skipped"
        assert any("may be on a way closed to runners" in text for text in plan.warnings)
        assert len(plan.route.points) == len(gpx_read(given).points)
    assert json.loads(plan.model_dump_json())["warnings"] == plan.warnings


def test_every_door_has_the_regions_router_to_ask_and_never_another_citys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The context is opened in one place, so a refresh, an edit and a tool all ask it."""
    from longrun.core.data.cache import CacheMiss
    from longrun.core.models.plan import SnapshotPins
    from longrun.core.models.profile import PreferenceProfile
    from longrun.regions.routers import REGISTRY_PATH
    from longrun.runtime import open_context

    if not REGISTRY_PATH.exists():
        pytest.skip("no deploy tree in this checkout")
    monkeypatch.delenv("LONGRUN_GRAPHHOPPER_URL", raising=False)

    def matcher(lat: float, lon: float, *, offline: bool = False) -> Any:
        line = Route(id="r", points=normalize([(lat, lon, None), (lat, lon + 0.01, None)]))
        with open_context(
            route=line,
            root=tmp_path,
            snapshot=SnapshotPins(),
            start_at=datetime(2026, 3, 15, 7),
            profile=PreferenceProfile(),
            offline=offline,
        ) as ctx:
            assert ctx.router is None, "nobody drew it"
            if offline and ctx.matcher is not None:
                with pytest.raises(CacheMiss):  # what is kept answers, and no server
                    ctx.matcher.map_match(line)
            return ctx.matcher

    assert matcher(LAT, LON) is not None
    assert matcher(39.7392, -104.9903) is None, "Denver is in no region"
    assert matcher(LAT, LON, offline=True) is not None, "a match kept from before is read"
    (tmp_path / "ways.geojson").write_text("{}", encoding="utf-8")
    assert matcher(LAT, LON, offline=True) is None, "a recording is replayed with none (ADR 0116)"


def test_an_exact_run_through_a_tunnel_is_not_the_footways_over_it() -> None:
    """The Harvard busway, `access=no`: the footways above wind to within two metres of it."""
    ways = gpd.GeoDataFrame(
        {"way_id": [STREET, DRIVE], "highway": ["footway", "busway"], "access": [None, "no"]},
        geometry=[
            LineString(_line(*((m, 1.8) for m in range(0, 1001, 100)))),
            LineString(_line((0, 0), (1000, 0))),
        ],
        crs="EPSG:4326",
    )

    class Above(Matcher):
        def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
            points = [p.model_copy(update={"lat": LAT + 1.8 / 111_000}) for p in track.points]
            return track.model_copy(update={"points": points}), [STREET] * len(points)

    route = _route(lambda m: 0.0)
    segments = segment_route(route, way_ids=assign_way_ids(route, ways).way_ids)
    ctx = SimpleNamespace(layers=Layers(ways), matcher=Above(), drawn=False)
    assert {f.reason_code for f in legality(route, segments, ctx).flags} == {"access_no"}


# --- traffic ----------------------------------------------------------------------


def _avenue(north_m: float) -> gpd.GeoDataFrame:
    """The same street, and in the drive's place an avenue no runner should be on."""
    ways = _ways(north_m).assign(access=None, lanes=[None, "5"], maxspeed=[None, "50 mph"])
    ways["highway"] = ["residential", "primary"]
    return ways


def _both(north_m: float) -> gpd.GeoDataFrame:
    """The drive's place, private and fast: one stretch both scorers have something to say of."""
    ways = _avenue(north_m)
    ways["access"] = [None, "private"]
    return ways


def _hostility(
    route: Route, ways: gpd.GeoDataFrame, matcher: Any, *, drawn: bool = False
) -> ScorerResult:
    ctx = SimpleNamespace(
        layers=Layers(ways),
        matcher=matcher,
        drawn=drawn,
        profile=PreferenceProfile(),
        standing=NOTHING_STANDING,
    )
    return segment_hostility(
        route, segment_route(route, way_ids=assign_way_ids(route, ways).way_ids), ctx
    )


def _hard(result: ScorerResult) -> list[Any]:
    return [flag for flag in result.flags if flag.kind is FlagKind.HARD]


def test_a_quiet_street_beside_an_avenue_is_unverified_and_not_a_flag_of_any_kind() -> None:
    result = _hostility(_route(_wander), _avenue(12), Matcher())

    doubted = [m for m in result.measurements if m.values.get("unverified")]
    assert doubted and {m.values["unverified"] for m in doubted} == {"lts_4"}
    assert all(m.confidence <= 0.3 for m in doubted)
    assert result.flags == [], "a soft flag moves the line as well as a hard one"
    total = next(m for m in result.measurements if m.segment_id == "route")
    assert total.values["lts4_count"] == 0 and total.values["unverified_m"] > 0
    assert total.values["fraction_lts3_plus"] == 0, "neither calm nor stressful is not stressful"


def test_a_run_along_the_avenue_is_a_hard_flag_with_the_same_watch() -> None:
    result = _hostility(_route(_on_the_drive), _avenue(30), Matcher())
    assert {flag.reason_code for flag in _hard(result)} == {"lts_4"}
    assert not any(m.values.get("unverified") for m in result.measurements)


def test_the_router_on_the_avenue_elsewhere_does_not_put_the_runner_on_it_here() -> None:
    """Every road is in the foot graph, so its line may touch the avenue anywhere."""

    class Crosses(Matcher):
        def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
            matched, ids = super().map_match(track)
            return matched, [DRIVE, *ids[1:]]

    assert _hard(_hostility(_route(_wander), _avenue(12), Crosses())) == []


def test_with_no_router_traffic_is_flagged_as_it_was_and_says_so() -> None:
    result = _hostility(_route(_wander), _avenue(12), None)
    assert _hard(result)
    assert all("not confirmed: no router was there" in (f.detail or "") for f in _hard(result))


def test_a_plan_a_router_drew_is_not_asked_about_after_an_edit_either() -> None:
    """An edit hands the line on without the ways it was drawn on."""
    matcher = Matcher()
    result = _hostility(_route(_wander), _avenue(12), matcher, drawn=True)
    assert matcher.asked == []
    assert _hard(result) and "not confirmed" not in (_hard(result)[0].detail or "")
