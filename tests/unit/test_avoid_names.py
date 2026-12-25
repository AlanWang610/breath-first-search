"""A name the runner wants to stay off becomes an area the router will not enter (scope 6.4).

`PlanRequest.avoid_names` was written by `agent/intent.py` and read by nothing, so "avoid
El Camino" reached the planner, was stored on the request, and changed no route. These are
the tests for the half that was missing, and for the two ways it must decline: no contact
string for the geocoder, and an extent too large to close.

No network: `geocode` is served from the same cache every other external read uses, so a
recorded answer is an ordinary `cache.put`.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from longrun.core.data.cache import STATIC_DAY, SqliteCache, args_hash
from longrun.core.data.geocode import (
    SOURCE,
    USER_AGENT_ENV_VAR,
    Place,
    geocode_args,
    parse_places,
)
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.preferences.store import load_defaults
from longrun.core.routing.avoid import (
    MAX_AREA_KM2,
    MAX_STREET_KM,
    area_for,
    own_rows,
    polygons_for_names,
)

START = datetime(2026, 3, 15, 7, 30)

#: A place name is not date-dependent, so `geocode` keys its day column on `STATIC_DAY` -
#: recording under the plan's date misses, which is how the first draft of these tests
#: failed.
DAY = STATIC_DAY


def _ctx(tmp_path: Path, cache: SqliteCache) -> ScorerContext:
    from longrun.core.data.file_store import FileLayerStore, FileRasterStore

    return ScorerContext(
        layers=FileLayerStore(tmp_path),
        rasters=FileRasterStore(tmp_path),
        cache=cache,
        clock=FrozenClock(START),
        coverage=CoverageManifest(),
        profile=load_defaults(),
        budget=Budget(),
    )


def _record(cache: SqliteCache, query: str, rows: list[dict[str, Any]]) -> None:
    cache.put("nominatim.search", args_hash(geocode_args(query)), DAY, rows)


def _row(**overrides: Any) -> dict[str, Any]:
    row = {
        "display_name": "El Camino Real",
        "lat": "37.4200",
        "lon": "-122.1400",
        "type": "primary",
        "boundingbox": ["37.4190", "37.4260", "-122.1450", "-122.1380"],
    }
    row.update(overrides)
    return row


# --- the bounding box, which is the point ------------------------------------


def test_a_bounding_box_is_kept_because_a_road_is_a_line() -> None:
    """A geocoder's lat/lon is one arbitrary spot on a road. Avoiding a disc around it
    would avoid two hundred metres of a road somebody asked to stay off entirely."""
    place = parse_places([_row()])[0]

    assert place.bbox == (37.4190, 37.4260, -122.1450, -122.1380)


def test_a_box_of_the_wrong_shape_is_dropped_rather_than_guessed_at() -> None:
    assert parse_places([_row(boundingbox=["37.4", "37.5"])])[0].bbox is None
    assert parse_places([_row(boundingbox="nonsense")])[0].bbox is None


def test_an_area_covers_the_extent_it_was_given() -> None:
    from shapely.geometry import shape

    area = area_for(parse_places([_row()])[0])

    assert area is not None
    bounds = shape(area["geometry"]).bounds
    assert bounds[0] <= -122.1450 + 1e-4 and bounds[2] >= -122.1380 - 1e-4
    assert bounds[1] <= 37.4190 + 1e-4 and bounds[3] >= 37.4260 - 1e-4


def test_a_place_with_no_box_gets_a_disc_and_not_nothing() -> None:
    place = Place(name="a corner", lat=37.42, lon=-122.14)

    area = area_for(place)

    assert area is not None
    assert area["geometry"]["type"] == "Polygon"


def test_an_extent_too_large_to_close_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A box around a long expressway is tens of square kilometres, and closing that much
    takes the parallel streets with it - which are the streets a detour was going to use."""
    monkeypatch.setenv(USER_AGENT_ENV_VAR, "longrun test (nobody@example.invalid)")
    huge = Place(
        name="a whole expressway", lat=37.42, lon=-122.14, bbox=(37.0, 37.6, -122.5, -122.0)
    )

    assert area_for(huge) is None

    with SqliteCache() as cache:
        _record(
            cache,
            "a whole expressway",
            [_row(display_name="x", boundingbox=["37.0", "37.6", "-122.5", "-122.0"])],
        )
        ctx = _ctx(tmp_path, cache)
        areas, notes = polygons_for_names(["a whole expressway"], ctx)

    assert areas == []
    assert notes and f"{MAX_AREA_KM2:g} km2" in notes[0]


# --- what happens when it cannot answer --------------------------------------


def test_without_a_contact_string_nothing_is_fetched_and_the_variable_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The NWS rule, which `geocode` already keeps: no contact string, no call. The avoid
    is then reported as not honoured rather than silently dropped."""
    monkeypatch.delenv(USER_AGENT_ENV_VAR, raising=False)

    with SqliteCache(offline=True) as cache:
        ctx = _ctx(tmp_path, cache)
        areas, notes = polygons_for_names(["El Camino Real"], ctx)

    assert areas == []
    assert notes and USER_AGENT_ENV_VAR in notes[0]
    assert any(entry.source == SOURCE and not entry.checked for entry in ctx.coverage.entries)


def test_a_name_with_no_match_is_said_to_be_unhonoured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(USER_AGENT_ENV_VAR, "longrun test (nobody@example.invalid)")
    with SqliteCache() as cache:
        _record(cache, "nowhere at all", [])
        ctx = _ctx(tmp_path, cache)
        areas, notes = polygons_for_names(["nowhere at all"], ctx)

    assert areas == []
    assert notes and "not honoured" in notes[0]


def test_more_names_than_the_lookup_cap_says_how_many_went_unasked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.core.data.geocode import MAX_LOOKUPS_PER_PLAN

    monkeypatch.setenv(USER_AGENT_ENV_VAR, "longrun test (nobody@example.invalid)")

    names = [f"place {i}" for i in range(MAX_LOOKUPS_PER_PLAN + 3)]
    with SqliteCache() as cache:
        for name in names:
            _record(cache, name, [_row()])
        ctx = _ctx(tmp_path, cache)
        areas, notes = polygons_for_names(names, ctx)

    assert len(areas) == MAX_LOOKUPS_PER_PLAN
    assert any("not looked up" in note for note in notes)


#: The whole way through the loop is `test_loop.py::
#: test_an_avoided_name_reaches_the_router_as_an_area`, where the loop's own fixtures live.


# --- M28: a street is looked for where the run is, before the geocoder --------

#: The run: two endpoints a few hundred metres apart, as in the first real plan.
NEAR = [(39.0405, -94.6169), (39.0449, -94.5809)]


def _ways(tmp_path: Path, rows: list[tuple[str, str | None, list[tuple[float, float]]]]) -> None:
    import geopandas as gpd
    from shapely.geometry import LineString

    gpd.GeoDataFrame(
        {
            "name": [name for name, _, _ in rows],
            "ref": [ref for _, ref, _ in rows],
            "highway": ["primary"] * len(rows),
        },
        geometry=[LineString(coords) for _, _, coords in rows],
        crs="EPSG:4326",
    ).to_file(tmp_path / "ways.gpkg", driver="GPKG")


def _closes(areas: list[dict[str, Any]], edge: list[tuple[float, float]]) -> bool:
    """Whether the router drops this edge: it does when a closed area touches it anywhere."""
    from shapely.geometry import LineString, shape

    return any(
        shape(area["geometry"]).intersects(LineString(edge))
        for area in areas
        if "multiply_by" not in area["properties"]
    )


def _near() -> list[Any]:
    from longrun.core.models.geometry import LatLon

    return [LatLon(lat=lat, lon=lon) for lat, lon in NEAR]


def test_a_street_near_the_run_is_closed_along_its_length_not_where_a_geocoder_put_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M28's first real plan: "staying off Ward Parkway" geocoded to a *neighbourhood* of
    that name five kilometres south, and the boulevard was never closed. Its ways are in
    the layer the scorers read, so that is where the name is looked for first - and the
    geocoder is not asked at all (no contact string here, so asking would be a note)."""
    monkeypatch.delenv(USER_AGENT_ENV_VAR, raising=False)
    _ways(
        tmp_path,
        [
            ("Ward Parkway", None, [(-94.6000, 39.0300), (-94.5950, 39.0380)]),
            ("ward  parkway", None, [(-94.5950, 39.0380), (-94.5880, 39.0408)]),
            ("Ward Parkway Frontage Road", None, [(-94.6100, 39.0300), (-94.6100, 39.0400)]),
            # Topeka's, a hundred kilometres west: the same name, not the runner's street.
            ("Ward Parkway", None, [(-95.7340, 39.0402), (-95.7305, 39.0438)]),
        ],
    )

    with SqliteCache(offline=True) as cache:
        ctx = _ctx(tmp_path, cache)
        areas, notes = polygons_for_names(["Ward Parkway"], ctx, near=_near())

    assert notes == [
        "avoid 'Ward Parkway': closed to running along it, not to crossing it: "
        "Ward Parkway (2 pieces)"
    ]
    assert _closes(areas, [(-94.6000, 39.0300), (-94.5950, 39.0380)])
    assert _closes(areas, [(-94.5950, 39.0380), (-94.5880, 39.0408)])  # spelled loosely
    assert not _closes(areas, [(-94.6100, 39.0300), (-94.6100, 39.0400)])  # the frontage road
    assert not _closes(areas, [(-95.7340, 39.0402), (-95.7305, 39.0438)])  # and Topeka's
    assert not ctx.coverage.entries  # no geocoder call was made or refused


#: The scope's own example: one street, whose name a town prefixes with a compass point.
CAMINO = [
    ("El Camino Real", None, [(-94.6100, 39.0300), (-94.6100, 39.0340)]),
    ("South El Camino Real", None, [(-94.6100, 39.0340), (-94.6100, 39.0380)]),
    ("West El Camino Real", None, [(-94.6100, 39.0380), (-94.6100, 39.0420)]),
    ("El Camino Way", None, [(-94.6000, 39.0300), (-94.6000, 39.0600)]),
    ("El Camino del Mar", None, [(-94.5900, 39.0300), (-94.5900, 39.0320)]),
]


REAL = ["El Camino Real", "South El Camino Real", "West El Camino Real"]


@pytest.mark.parametrize(
    ("asked", "closed_at", "said"),
    [
        ("El Camino Real", REAL, "it: El Camino Real (3 pieces)"),
        ("West El Camino Real", REAL[2:], "it: El Camino Real (1 piece)"),
        ("El Camino", [*REAL, "El Camino Way"], "Way (1 piece) and El Camino Real (3 pieces), 2 "),
    ],
)
def test_a_street_is_closed_in_every_town_that_puts_a_compass_point_on_it(
    tmp_path: Path, asked: str, closed_at: list[str], said: str
) -> None:
    """A plan from San Francisco to San Jose told to avoid El Camino Real ran 16 km beside
    the South, West and East of it."""
    _ways(tmp_path, CAMINO)
    with SqliteCache(offline=True) as cache:
        areas, notes = polygons_for_names([asked], _ctx(tmp_path, cache), near=_near())

    assert [name for name, _, line in CAMINO if _closes(areas, line)] == closed_at
    [note] = notes
    assert said in note


def test_a_lane_of_the_very_name_does_not_leave_the_long_road_open(tmp_path: Path) -> None:
    """Larkspur has two lanes called El Camino and nothing else. From there to San Jose, "avoid
    El Camino" closed one of them, left forty kilometres of El Camino Real open and said nothing.
    """
    lane = [(-94.6000, 39.0300), (-94.6000, 39.0310)]
    _ways(tmp_path, [("El Camino", None, lane), *CAMINO[:3]])
    with SqliteCache(offline=True) as cache:
        areas, notes = polygons_for_names(["El Camino"], _ctx(tmp_path, cache), near=_near())

    assert all(_closes(areas, line) for line in [lane, *(line for _, _, line in CAMINO[:3])])
    assert "El Camino Real (3 pieces) and El Camino (1 piece), 2 separate streets" in notes[0]


def test_one_name_in_several_towns_is_closed_in_all_and_said(tmp_path: Path) -> None:
    towns = [[(-94.62 + x, 39.03), (-94.62 + x, 39.04)] for x in (0.0, 0.02, 0.04)]
    _ways(tmp_path, [("Main Street", None, line) for line in towns])
    with SqliteCache(offline=True) as cache:
        areas, notes = polygons_for_names(["Main Street"], _ctx(tmp_path, cache), near=_near())

    assert all(_closes(areas, line) for line in towns)
    assert "Main Street (3 pieces), 3 separate streets" in notes[0]


@pytest.mark.parametrize(
    ("asked", "called", "same"),
    [
        ("Central Park", "Central Park West", False),
        ("Washington Square", "Washington Square North", False),
        ("Loose Park", "Loose Park Drive", False),
        ("Ward Parkway", "Ward Parkway Frontage Road", False),
        ("Ward Parkway", "Ward Parkway Terrace", False),
        ("Hawthorne", "Southeast Hawthorne Boulevard", True),
        ("Hawthorne Blvd.", "Southeast Hawthorne Boulevard", True),
        ("Main Street", "Main Avenue", False),
        ("Main St", "North Main", True),
        ("7th Avenue", "7th Avenue South", True),
        ("7th Ave S", "7th Avenue", True),
        ("West 63rd Street", "East 63rd Street", False),
        ("Embarcadero", "The Embarcadero", True),
        ("North Avenue", "South Avenue", False),
    ],
)
def test_a_name_is_matched_the_way_a_runner_says_it(asked: str, called: str, same: bool) -> None:
    from shapely.geometry import LineString

    shapes = [LineString([(-94.61, 39.03), (-94.61, 39.04)])]

    assert own_rows(asked, [{"name": called}], shapes)[0].tolist() == [same]


def test_a_park_is_not_taken_for_the_street_named_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(USER_AGENT_ENV_VAR, "longrun test (nobody@example.invalid)")
    _ways(tmp_path, [("Loose Park Drive", None, [(-94.6100, 39.0300), (-94.6100, 39.0400)])])
    with SqliteCache() as cache:
        _record(cache, "Loose Park", [_row(display_name="Loose Park")])
        ctx = _ctx(tmp_path, cache)
        areas, notes = polygons_for_names(["Loose Park"], ctx, near=_near())

    assert len(areas) == 1 and notes == []
    assert any(entry.source == SOURCE for entry in ctx.coverage.entries)


def test_a_street_is_matched_by_its_ref_as_well_as_its_name(tmp_path: Path) -> None:
    _ways(tmp_path, [("Mission Road", "K 10", [(-94.6100, 39.0300), (-94.6100, 39.0400)])])

    with SqliteCache(offline=True) as cache:
        areas, notes = polygons_for_names(["k 10"], _ctx(tmp_path, cache), near=_near())

    assert len(areas) == 1 and "Mission Road (1 piece)" in notes[0]


def test_a_name_no_street_near_the_run_has_goes_to_the_geocoder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A park, a neighbourhood, a landmark: what the geocoder is for."""
    monkeypatch.setenv(USER_AGENT_ENV_VAR, "longrun test (nobody@example.invalid)")
    _ways(tmp_path, [("Main Street", None, [(-94.6100, 39.0300), (-94.6100, 39.0400)])])

    with SqliteCache() as cache:
        _record(cache, "Loose Park", [_row(display_name="Loose Park")])
        ctx = _ctx(tmp_path, cache)
        areas, notes = polygons_for_names(["Loose Park"], ctx, near=_near())

    assert len(areas) == 1 and notes == []
    assert any(entry.source == SOURCE for entry in ctx.coverage.entries)


def test_a_street_too_long_to_close_is_refused_by_name_with_its_size(tmp_path: Path) -> None:
    """The refusal says so rather than falling through to a geocoder's smaller guess."""
    _ways(
        tmp_path,
        [("Interstate", None, [(-94.6100, 39.0300), (-94.6100, 39.0400), (-87.2000, 39.0400)])],
    )

    with SqliteCache(offline=True) as cache:
        areas, notes = polygons_for_names(["Interstate"], _ctx(tmp_path, cache), near=_near())

    assert areas == []
    assert notes and "not honoured" in notes[0] and f"the {MAX_STREET_KM:g} km" in notes[0]


def test_too_much_of_a_street_over_a_long_reach_is_closed_near_the_run_and_said(
    tmp_path: Path,
) -> None:
    """A wide look may find more than can be closed. That is no reason to close none of it."""
    _ways(
        tmp_path,
        [
            ("Interstate", None, [(-94.6100, 39.0300), (-94.6100, 39.0400)]),
            ("Interstate", None, [(-94.6100, 39.1100), (-87.2000, 39.1100)]),
        ],
    )

    with SqliteCache(offline=True) as cache:
        ctx = _ctx(tmp_path, cache)
        areas, notes = polygons_for_names(["Interstate"], ctx, near=_near(), reach_m=12_000)

    assert areas and "not honoured" not in notes[0]
    assert f"the {MAX_STREET_KM:g} km" in notes[0] and "within 3 km" in notes[0]


def test_a_recorded_place_replays_without_a_contact_string(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The contact string is for the request, and a recording makes none. Refusing before
    looking made kc-say's cassette unreplayable in CI, which has no contact string by
    design - the rule `cache.peek` already states for a keyless adapter (M28)."""
    from longrun.core.data.geocode import geocode

    monkeypatch.delenv(USER_AGENT_ENV_VAR, raising=False)
    with SqliteCache() as cache:
        _record(cache, "El Camino Real", [_row()])
        found = geocode("El Camino Real", _ctx(tmp_path, cache))

    assert found.reason is None
    assert found.best is not None and found.best.lat == 37.42
