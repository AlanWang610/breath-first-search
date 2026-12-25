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
        ("Brooksdie Boulevard", "Brookside Boulevard"),
        ("Brokside Blvd", "Brookside Boulevard"),
        ("Brook Side Blvd", "Brookside Boulevard"),
        ("Wornal Rd", "Wornall Road"),
        ("Trost", "Troost"),
        ("Main Stret", "Main Street"),  # Maine Street is a letter further off.
        ("West Wornal Road", "West Wornall Road"),  # It keeps the compass point it was given.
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
        "Wrad Parkway",  # Four letters are too few to tell a slip from another street.
    ],
)
def test_a_street_of_its_own_is_never_read_as_another(asked: str) -> None:
    assert meant(asked, HERE) is None


@pytest.mark.parametrize(
    ("asked", "there"),
    [
        ("Pine Street", "Vine Street"),
        ("Mill Street", "Hill Street"),
        ("Harrison Street", "Garrison Street"),
        ("Lowell Avenue", "Powell Avenue"),
        ("Avenida del Sol", "Avenida del Sur"),
        ("Via Linda", "Via Lido"),
        ("Calle Roja", "Calle Rosa"),
        ("Maple Pass", "Maple Path"),
        ("Cedar Lake", "Cedar Lane"),
        ("Willow Street", "Wilson Street"),
        ("104th Street", "114th Street"),
        ("Broadway", "Roadway"),
        ("Grand Place", "Grand Palace"),  # A kind of street is not a word spelled wrong,
        ("Southeast Vivion Road", "Southwest Vivion Road"),  # nor is a compass point,
        ("West 63rd Stret", "East 63rd Street"),  # nor is one left out to come nearer.
        ("West Maine Street", "East Main Street"),
        ("Kensingten Pk Avenue", "Kensington Pike Avenue"),  # One word may be wrong, not two.
    ],
)
def test_two_streets_a_letter_or_two_apart_are_two(asked: str, there: str) -> None:
    """One such name on the ground of the run and it was closed for the one that was asked."""
    assert meant(asked, [there]) is None


def test_two_names_as_near_are_neither() -> None:
    here = ["Marsha Road", "March Road"]
    assert meant("Marsh Road", here) is None
    assert nearest("Marsh Road", here) == here
    # Not even where one of them is a letter nearer.
    assert meant("Brookside Road", ["Brooksida Road", "Brookseid Road"]) is None


def test_the_nearest_names_are_the_nearest_first_and_each_street_once() -> None:
    here = [*HERE, "North Troost Avenue"]
    assert nearest("Trust Avenue", here)[0] == "Troost Avenue"
    assert len(nearest("Trust Avenue", here)) == len(set(nearest("Trust Avenue", here))) <= 3
    assert nearest("Xyzzy", HERE) == []


def _asked(tmp_path: Path, asked: str, *far: str) -> tuple[list[dict[str, Any]], list[str]]:
    """The areas and notes for one name, `far` being streets 12 km north of the run."""
    import geopandas as gpd
    from shapely.geometry import LineString

    here = ["Ward Parkway", "Main Street", None, *far]
    lines = [
        LineString([(-94.60 - i / 1000, 39.03 + away), (-94.60 - i / 1000, 39.04 + away)])
        for i, away in enumerate([0.0, 0.0, 0.0, *[0.118] * len(far)])
    ]
    gpd.GeoDataFrame(
        {"name": here, "ref": [None] * len(here), "highway": ["road"] * len(here)},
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
    named = [(a["properties"]["asked"], a["properties"]["read_as"]) for a in areas]
    assert set(named) == {("Ward Parkwy", "Ward Parkway")}
    [read] = [n for n in notes if n.startswith("Avoiding 'Ward Parkwy' was read as Ward Parkway")]
    assert "no street on this map has the name you gave" in read
    assert "only name near this run within a letter or two" in read
    assert not any("not honoured" in n for n in notes)


def test_a_street_that_is_elsewhere_on_the_map_is_not_read_as_the_one_here(
    tmp_path: Path,
) -> None:
    """Woodland Avenue is nine kilometres from the run, and Woodend Avenue, which nobody had
    named, was closed for it."""
    areas, [note] = _asked(tmp_path, "Ward Parkwy", "Ward Parkwy")
    assert areas == []
    assert note.startswith("avoid 'Ward Parkwy' was not honoured: no street called Ward Parkwy")
    assert "The map has a street of that name 12 km from this run" in note
    assert "The nearest names here are Ward Parkway" in note


def test_a_name_nothing_here_is_near_is_not_avoided_and_names_what_there_is(
    tmp_path: Path,
) -> None:
    areas, [note] = _asked(tmp_path, "Wart Highway")
    assert areas == []
    assert "so it was not avoided. The nearest names here are " in note and "Ward Parkway" in note
    assert "The map has a street of that name" not in note
