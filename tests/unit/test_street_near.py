"""A street's name spelled wrong is read as the one it can only be (ADR 0117)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import LatLon
from longrun.core.preferences.store import load_defaults
from longrun.core.routing.avoid import polygons_for_names
from longrun.core.routing.street_near import meant, nearest

HERE = [
    "Ward Parkway",
    "West 62nd Street",
    "West 63rd Street",
    "Oak Drive",
    "Main Street",
    "Maine Street",
    "Brookside Boulevard",
    "Wornall Road",
    "Elm Street",
    "Troost Avenue",
    "Northeast Vivion Road",
]


@pytest.mark.parametrize(
    ("asked", "street"),
    [
        ("Ward Parkwy", "Ward Parkway"),
        ("Wrad Parkway", "Ward Parkway"),
        ("Brokside Blvd", "Brookside Boulevard"),
        ("Brook Side Blvd", "Brookside Boulevard"),
        ("Wornal Rd", "Wornall Road"),
        ("Trost", "Troost"),
        ("Main Stret", "Main Street"),  # Maine Street is a letter further off.
    ],
)
def test_a_name_with_a_letter_or_two_wrong_is_the_street_it_can_only_be(
    asked: str, street: str
) -> None:
    found = meant(asked, HERE)
    assert found is not None and found.name == street


@pytest.mark.parametrize(
    "asked",
    [
        "64th Street",  # A number is never another one spelled wrong.
        "Oak Court",  # Nor is a court a drive,
        "Southeast Vivion Road",  # nor the south-east the north-east.
        "Elk",  # A name of three letters is one letter from half a town.
        "Highway 19",
        "Rainbow Boulevard",
    ],
)
def test_a_street_of_its_own_is_never_read_as_another(asked: str) -> None:
    assert meant(asked, HERE) is None


def test_two_names_as_near_are_neither() -> None:
    assert meant("Marsh Road", ["Harsh Road", "March Road"]) is None
    assert nearest("Marsh Road", ["Harsh Road", "March Road"]) == ["Harsh Road", "March Road"]


def test_the_nearest_names_are_the_nearest_first_and_each_street_once() -> None:
    here = [*HERE, "North Troost Avenue"]
    assert nearest("Trust Avenue", here)[0] == "Troost Avenue"
    assert len(nearest("Trust Avenue", here)) == len(set(nearest("Trust Avenue", here))) <= 3
    assert nearest("Xyzzy", HERE) == []


def _asked(tmp_path: Path, asked: str) -> tuple[list[dict[str, Any]], list[str]]:
    import geopandas as gpd
    from shapely.geometry import LineString

    lines = [LineString([(-94.60 - i / 1000, 39.03), (-94.60 - i / 1000, 39.04)]) for i in range(3)]
    gpd.GeoDataFrame(
        {"name": ["Ward Parkway", "Main Street", None], "ref": [None] * 3, "highway": ["road"] * 3},
        geometry=lines,
        crs="EPSG:4326",
    ).to_file(tmp_path / "ways.gpkg", driver="GPKG")
    with SqliteCache(offline=True) as cache:
        ctx = ScorerContext(
            layers=FileLayerStore(tmp_path),
            rasters=FileRasterStore(tmp_path),
            cache=cache,
            clock=FrozenClock(datetime(2026, 3, 15, 7, 30)),
            coverage=CoverageManifest(),
            profile=load_defaults(),
            budget=Budget(),
        )
        near = [LatLon(lat=39.03, lon=-94.60), LatLon(lat=39.04, lon=-94.61)]
        return polygons_for_names([asked], ctx, near=near)


def test_the_street_meant_is_closed_and_the_plan_says_how_the_name_was_read(
    tmp_path: Path,
) -> None:
    areas, notes = _asked(tmp_path, "Ward Parkwy")
    named = [(a["properties"]["asked"], a["properties"]["typed"]) for a in areas]
    assert set(named) == {("Ward Parkway", "Ward Parkwy")}
    [read] = [n for n in notes if n.startswith("Avoiding 'Ward Parkwy' was read as Ward Parkway")]
    assert "only name here within a letter or two" in read
    assert not any("not honoured" in n for n in notes)


def test_a_name_nothing_here_is_near_is_not_avoided_and_names_what_there_is(
    tmp_path: Path,
) -> None:
    areas, [note] = _asked(tmp_path, "Wart Highway")
    assert areas == []
    assert "so it was not avoided. The nearest names here are " in note and "Ward Parkway" in note
