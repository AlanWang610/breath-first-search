"""What a cue says of a way nobody named (scope 7.2, ADR 0090)."""

from __future__ import annotations

from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import LineString

from longrun.core.data.file_store import LayerNotFound
from longrun.core.export.course import course_points
from longrun.core.geo.gpx import densify, normalize
from longrun.core.models.geometry import Route
from longrun.core.models.routing import Cue, CueSheet, flag_ambiguity
from longrun.core.plan.unnamed import describe_ways, way_kind


def _at(north: float, east: float = 0.0) -> tuple[float, float]:
    """Metres from a corner in Kansas City, as `(lat, lon)`."""
    return 39.0 + north / 111_195.0, -94.6 + east / (111_195.0 * 0.7771)


def _shape(*corners: tuple[float, float]) -> LineString:
    return LineString([(lon, lat) for lat, lon in (_at(*c) for c in corners)])


def _line(*corners: tuple[float, float]) -> Route:
    return Route(id="r", points=densify(normalize([(*_at(*c), None) for c in corners]), 20.0))


def _cue(cum_m: float, length_m: float, name: str | None = None) -> Cue:
    return Cue(cum_dist_m=cum_m, distance_m=length_m, sign=2, manoeuvre="right", street_name=name)


class _Layers:
    def __init__(self, *rows: tuple[dict[str, Any], LineString]) -> None:
        self.rows = rows

    def ways_in_corridor(self, corridor: Any) -> Any:
        if not self.rows:
            raise LayerNotFound("ways")
        return gpd.GeoDataFrame(
            [{"way_id": i, **tags} for i, (tags, _) in enumerate(self.rows, 1)],
            geometry=[shape for _, shape in self.rows],
            crs="EPSG:4326",
        )


MAIN = ({"highway": "primary", "name": "Main Street"}, _shape((-50, 12), (500, 12)))
OAK = ({"highway": "residential", "name": "Oak Street"}, _shape((300, -200), (300, 200)))
SIDEWALK = ({"highway": "footway", "footway": "sidewalk"}, _shape((0, 0), (290, 0)))
CROSSWALK = ({"highway": "footway", "footway": "crossing"}, _shape((290, 0), (310, 0)))
TRAIL = ({"highway": "path"}, _shape((310, 0), (900, 0)))


def _described(*rows: Any, cues: list[Cue], line: Route | None = None) -> CueSheet:
    sheet = CueSheet(cues=flag_ambiguity(cues), checked=True)
    return describe_ways(line or _line((0, 0), (900, 0)), sheet, _Layers(*rows))  # type: ignore[arg-type]


def test_an_unnamed_way_is_called_what_it_is_and_what_it_runs_along() -> None:
    sheet = _described(
        MAIN,
        OAK,
        SIDEWALK,
        CROSSWALK,
        TRAIL,
        cues=[_cue(0, 290), _cue(290, 20), _cue(310, 590)],
    )
    assert [cue.way for cue in sheet.cues] == [
        "sidewalk along Main Street",
        # The street it crosses and not the one that is nearer and only runs beside it.
        "crossing of Oak Street",
        "path along Main Street",
    ]
    assert all(cue.street_name is None for cue in sheet.cues), "a description is not a name"


def test_a_way_somebody_can_find_is_not_ambiguous_and_an_unnamed_street_still_is() -> None:
    street = ({"highway": "residential"}, _shape((0, 0), (900, 0)))
    found = _described(MAIN, SIDEWALK, cues=[_cue(0, 290)]).cues[0]
    lost = _described(street, cues=[_cue(0, 290)]).cues[0]
    assert not found.ambiguous
    assert lost.way == "unnamed street" and lost.ambiguous


def test_a_named_turn_is_left_alone_and_no_layer_changes_nothing() -> None:
    named = _described(MAIN, SIDEWALK, cues=[_cue(0, 290, name="Elm Street")])
    assert named.cues[0].way is None
    sheet = CueSheet(cues=flag_ambiguity([_cue(0, 290)]), checked=True)
    line = _line((0, 0), (900, 0))
    assert describe_ways(line, sheet, _Layers()) == sheet  # type: ignore[arg-type]
    assert describe_ways(line, sheet, None) == sheet


def test_the_routers_own_way_wins_over_the_nearest_one() -> None:
    """A sidewalk and a cycle path three metres apart are one line to a nearest-way search."""
    lane = ({"highway": "cycleway"}, _shape((0, 3), (900, 3)))
    line = _line((0, 0), (900, 0))
    drawn = line.model_copy(
        update={"points": [p.model_copy(update={"way_id": 2}) for p in line.points]}
    )
    cue = [_cue(0, 290)]
    assert _described(SIDEWALK, lane, cues=cue, line=line).cues[0].way == "sidewalk"
    assert _described(SIDEWALK, lane, cues=cue, line=drawn).cues[0].way == "cycle path"


@pytest.mark.parametrize(
    ("tags", "said"),
    [
        ({"highway": "service", "service": "alley"}, "alley"),
        ({"highway": "service"}, "service road"),
        ({"highway": "steps"}, "steps"),
        ({"highway": "secondary_link"}, "ramp"),
        ({"highway": "tertiary"}, "unnamed street"),
        ({"highway": "proposed"}, None),
        ({}, None),
    ],
)
def test_a_kind_is_said_only_where_the_map_says_it(tags: dict[str, Any], said: str | None) -> None:
    assert way_kind(tags) == said


def test_a_watch_is_given_the_description_where_there_is_no_name() -> None:
    cue = _cue(100, 50).model_copy(update={"way": "sidewalk along Main Street"})
    assert course_points([], [cue])[0].detail == "sidewalk along Main Street"
