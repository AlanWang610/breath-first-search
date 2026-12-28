"""Drawing off the streets a runner named, whoever draws (`core/plan/avoided.py`, scope 6.4).

The router here is an answer to "may I": it draws a line and refuses one that a closed area
touches, which is all that GraphHopper does with an area.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
import shapely
from shapely.geometry import LineString, shape

from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.geo.gpx import densify, normalize
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.request import PlanRequest
from longrun.core.plan.avoided import (
    OPENED_NEAR_M,
    OPENED_SAID,
    draw_staying_off,
    policy_for,
    reach_m,
    readings,
)
from longrun.core.plan.scratchpad import Scratchpad
from longrun.core.preferences.store import load_defaults
from longrun.core.routing.avoid import NAME_SEARCH_M, closed_streets
from longrun.core.routing.base import NoRouteError

#: About a metre of longitude at 39 north, and of latitude.
LON, LAT = 1 / 86_500, 1 / 111_000


def _at(x: float, y: float) -> LatLon:
    return LatLon(lat=39.0 + y * LAT, lon=-94.6 + x * LON)


def _line(*metres: tuple[float, float]) -> Route:
    points = [_at(x, y) for x, y in metres]
    return Route(id="r", points=densify(normalize([(p.lat, p.lon, None) for p in points]), 50))


def _ctx(tmp_path: Path, streets: list[tuple[str, list[tuple[float, float]]]]) -> ScorerContext:
    lines = [LineString([(_at(*p).lon, _at(*p).lat) for p in at]) for _, at in streets]
    names = [name for name, _ in streets]
    gpd.GeoDataFrame(
        {"name": names, "ref": [None] * len(names), "highway": ["primary"] * len(names)},
        geometry=lines,
        crs="EPSG:4326",
    ).to_file(tmp_path / "ways.gpkg", driver="GPKG")
    return ScorerContext(
        layers=FileLayerStore(tmp_path),
        rasters=FileRasterStore(tmp_path),
        cache=SqliteCache(offline=True),
        clock=FrozenClock(datetime(2026, 3, 15, 7, 30)),
        coverage=CoverageManifest(),
        profile=load_defaults(),
        budget=Budget(),
    )


class _Ways:
    """The lines there are, shortest first. The first that nothing closed touches is drawn."""

    def __init__(self, *lines: Route) -> None:
        self.lines = lines
        self.asked: list[list[dict[str, Any]] | None] = []

    def __call__(self, areas: list[dict[str, Any]] | None) -> Route:
        self.asked.append(areas)
        shut = [a for a in areas or [] if "multiply_by" not in a["properties"]]
        for line in self.lines:
            path = LineString([(p.lon, p.lat) for p in line.points])
            if not any(shapely.intersects(shape(a["geometry"]), path) for a in shut):
                return line
        ends = self.lines[0].points[0], self.lines[0].points[-1]
        raise NoRouteError(*(LatLon(lat=p.lat, lon=p.lon) for p in ends))


def _pad(names: list[str], line: Route, ctx: ScorerContext, **asked: Any) -> Scratchpad:
    first, last = (LatLon(lat=p.lat, lon=p.lon) for p in (line.points[0], line.points[-1]))
    request = PlanRequest(date=date(2026, 3, 15), start=first, end=last, avoid_names=names, **asked)
    return Scratchpad(plan_id="p", request=request, policy=policy_for(request, None, ctx))


def test_a_street_past_the_first_look_is_closed_where_the_line_goes(tmp_path: Path) -> None:
    """Looked for within 3 km of the start and the finish only, a street further out was open
    to a line that went there."""
    far = (6_000.0, 0.0), (6_000.0, 800.0)
    ctx = _ctx(tmp_path, [("Main Street", [far[0], far[1]])])
    along = _line((0, 0), (6_000, 0), (6_000, 800), (0, 800))
    round_it = _line((0, 0), (5_800, 0), (5_800, 800), (0, 800))
    ways, pad = _Ways(along, round_it), _pad(["Main Street"], along, ctx)
    # Nothing within 3 km is called that, so the geocoder was asked, and could not say.
    assert not closed_streets(pad.policy.avoid_polygons)

    assert draw_staying_off(pad, ways, ctx) is round_it
    assert closed_streets(pad.policy.avoid_polygons) == ["Main Street"]
    assert "Main Street (1 piece)" in pad.policy.notes[0]


def test_a_name_is_looked_up_again_as_it_was_typed_where_the_line_goes(tmp_path: Path) -> None:
    """Spelled wrong, it is read as the one name that is near the line that was drawn."""
    ctx = _ctx(tmp_path, [("Woodland Avenue", [(6_000, 0), (6_000, 800)])])
    along = _line((0, 0), (6_000, 0), (6_000, 800), (0, 800))
    round_it = _line((0, 0), (5_800, 0), (5_800, 800), (0, 800))
    ways, pad = _Ways(along, round_it), _pad(["Woodlnd Avenue"], along, ctx)
    assert readings(pad.policy) == {} and "not honoured" in pad.policy.notes[0]

    assert draw_staying_off(pad, ways, ctx) is round_it
    assert pad.request.avoid_names == ["Woodlnd Avenue"]
    assert readings(pad.policy) == {"Woodlnd Avenue": "Woodland Avenue"}
    [said] = pad.policy.read_as
    assert said.startswith("Avoiding 'Woodlnd Avenue' was read as Woodland Avenue")


def test_the_street_that_was_named_is_closed_where_the_line_comes_to_it(tmp_path: Path) -> None:
    """The one near the start with nearly its name was put on the request in its place, and the
    line ran 1.9 km along the street the runner had named."""
    streets = [
        ("Woodend Avenue", [(500, 300), (500, 900)]),
        ("Woodland Avenue", [(6_000, 0), (6_000, 800)]),
    ]
    ctx = _ctx(tmp_path, [(name, [(float(x), float(y)) for x, y in at]) for name, at in streets])
    along = _line((0, 0), (6_000, 0), (6_000, 800), (0, 800))
    round_it = _line((0, 0), (5_800, 0), (5_800, 800), (0, 800))
    pad = _pad(["Woodland Avenue"], along, ctx)
    assert closed_streets(pad.policy.avoid_polygons) == []
    assert "a street of that name 6 km from this run" in pad.policy.notes[0]

    assert draw_staying_off(pad, _Ways(along, round_it), ctx) is round_it
    assert closed_streets(pad.policy.avoid_polygons) == ["Woodland Avenue"]
    assert readings(pad.policy) == {} and pad.policy.read_as == []


def test_a_line_inside_what_was_looked_over_is_drawn_once(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, [("Main Street", [(500, 0), (500, 900)])])
    line = _line((0, 0), (1_500, 0))
    ways, pad = _Ways(line), _pad(["Main Street"], _line((0, 100), (900, 100)), ctx)

    assert draw_staying_off(pad, ways, ctx) is line
    assert len(ways.asked) == 1


def test_a_run_of_an_asked_for_length_is_looked_along_as_far_as_it_can_go(tmp_path: Path) -> None:
    """A 30 km loop can be 15 km from its start."""
    ctx = _ctx(tmp_path, [("Main Street", [(12_000, 0), (12_000, 800)])])
    loop = _line((0, 0), (100, 0), (0, 0))

    near = _pad(["Main Street"], loop, ctx)
    far = _pad(["Main Street"], loop, ctx, target_distance_km=30.0)

    assert reach_m(near.request) == NAME_SEARCH_M
    assert 15_000 <= reach_m(far.request) <= 17_000
    assert closed_streets(near.policy.avoid_polygons) == []
    assert closed_streets(far.policy.avoid_polygons) == ["Main Street"]


@pytest.fixture
def two_streets(tmp_path: Path) -> ScorerContext:
    """The start is on Main Street, whose next junction is 200 m on. Broad Street is in no
    one's way: it can be gone round."""
    main = [(float(x), 0.0) for x in range(0, 2_001, 200)]
    blocks = [("Main Street", list(pair)) for pair in zip(main, main[1:], strict=False)]
    return _ctx(tmp_path, [*blocks, ("Broad Street", [(1_000, 300), (1_000, 900)])])


def test_only_the_street_that_shuts_the_start_in_is_opened_and_only_near_it(
    two_streets: ScorerContext,
) -> None:
    """All of every named street used to be opened for thirteen metres of one."""
    along = _line((0, 0), (2_000, 0))
    off_at_once = _line((0, 0), (200, 0), (200, 600), (900, 600), (2_000, 600), (2_000, 0))
    names = ["Main Street", "Broad Street"]
    ways = _Ways(along, off_at_once, _line((0, 0), (200, 0), (200, 1_200), (2_000, 1_200)))
    pad = _pad(names, along, two_streets)
    pad.request = pad.request.model_copy(update={"end": _at(2_000, 1_200)})

    line = draw_staying_off(pad, ways, two_streets)

    assert line is ways.lines[2], "the line that goes round Broad Street and leaves Main at once"
    # Main Street is still closed beyond, and Broad Street everywhere.
    assert closed_streets(pad.policy.avoid_polygons) == names
    said = pad.policy.opened or ""
    assert said.startswith(f"{OPENED_SAID}Main Street the whole way") and "Broad" not in said
    assert f"within {OPENED_NEAR_M:.0f} m" in said


def test_a_street_with_no_way_off_it_is_opened_all_along(two_streets: ScorerContext) -> None:
    along = _line((0, 0), (2_000, 0))
    pad = _pad(["Main Street"], along, two_streets)

    assert draw_staying_off(pad, _Ways(along), two_streets) is along
    assert closed_streets(pad.policy.avoid_polygons) == []
    assert "as little of it as it can" in (pad.policy.opened or "")


def test_no_way_through_at_all_is_still_no_route(two_streets: ScorerContext) -> None:
    ring = shapely.geometry.mapping(shapely.box(-94.61, 38.99, -94.5, 39.01))
    drawn = {"type": "Feature", "id": "b", "properties": {}, "geometry": ring}
    pad = _pad(["Main Street"], _line((0, 0), (2_000, 0)), two_streets, avoid_polygons=[drawn])

    with pytest.raises(NoRouteError):
        draw_staying_off(pad, _Ways(_line((0, 0), (2_000, 0))), two_streets)
    assert pad.policy.opened is None


def test_a_request_that_names_nothing_is_asked_once_and_as_it_came(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, [("Main Street", [(0, 0), (900, 0)])])
    line = _line((0, 0), (9_000, 0))
    ways, pad = _Ways(line), _pad([], line, ctx)

    assert draw_staying_off(pad, ways, ctx) is line
    assert ways.asked == [None]


def test_a_name_with_no_map_to_look_it_up_on_is_said_not_to_be_honoured(tmp_path: Path) -> None:
    request = PlanRequest(mode="repair", date=date(2026, 3, 15), avoid_names=["Main Street"])

    policy = policy_for(request, None, None)

    assert policy.areas is None and "'Main Street' was not honoured" in policy.notes[0]
