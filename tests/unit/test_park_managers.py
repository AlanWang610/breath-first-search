"""A park is asked about under whoever manages it, by name (ADR 0121).

A plan from Union Station to Shawnee Mission Park said nobody had checked `Caenen`, a park off
its line, because `pages.yaml` refuses the City of Roeland Park's page about Granada Park. All
three are "a city park in Kansas" to `Mang_Name`, and the id said no more than that.

The names here are PAD-US's own `Loc_Mang` values, read from its service on 2026-12-25.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import box

from longrun.adapters.base import AdapterResult, valid_jurisdiction_id
from longrun.adapters.extraction.pages import default_book
from longrun.adapters.extraction.seam import ExtractionRequest
from longrun.adapters.registry import AdapterRegistry
from longrun.core.data.cache import SqliteCache
from longrun.core.data.jurisdictions import ParkRow, _from_frames, from_padus_row, parks_met
from longrun.core.models.context import Budget
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.jurisdiction import (
    UNNAMED_MANAGER,
    UNPLACED_MANAGER,
    Jurisdiction,
    is_class,
    manager_name,
    padus_id,
)

DAY = date(2026, 12, 28)

#: The box every Kansas City row of `pages.yaml` answers over: it holds parks of a dozen cities
#: in two states.
KANSAS_CITY = box(-94.60, 39.02, -94.58, 39.04)


def _manager(code: str, name: str | None, statefp: str, kind: str = "LOC") -> Jurisdiction:
    found = from_padus_row(code, name, kind, statefp)
    assert found is not None
    return found


def _asked(who: Jurisdiction, kind: Any) -> ExtractionRequest:
    return ExtractionRequest(who, kind, KANSAS_CITY, DAY)


# --- one city's page never speaks for another's park -------------------------


@pytest.mark.parametrize(
    ("code", "name", "statefp"),
    [
        ("CITY", "City of Shawnee", "20"),
        ("CITY", "City of Merriam", "20"),
        ("CITY", "City of Kansas", "20"),
        ("CITY", "City of Independence", "29"),
        ("PVT", "WESTSIDE HOUSING ORGANIZATION", "29"),
        ("NGO", "The Nature Conservancy", "29"),
    ],
)
def test_what_was_decided_about_one_managers_page_is_not_said_of_another(
    code: str, name: str, statefp: str
) -> None:
    """Each of these was refused, or given the Nelson-Atkins' hours, under its class."""
    book = default_book()
    who = _manager(code, name, statefp)
    for kind in ("trail_status", "access_hours"):
        assert not book.select(_asked(who, kind))
        assert not book.decided(_asked(who, kind))
        assert book.reason(_asked(who, kind)) == (
            f"no page in pages.yaml covers {who.id} where this route crosses it"
        )


@pytest.mark.parametrize(
    ("code", "name", "statefp", "kind", "said"),
    [
        ("CITY", "City of Roeland Park", "20", "trail_status", "Granada Park"),
        ("CITY", "City of Roeland Park", "20", "access_hours", "Granada Park"),
        ("CITY", "City of Kansas City", "29", "trail_status", "403"),
        ("CITY", "City of Kansas City", "29", "access_hours", "403"),
        ("PVT", "EWING MARION KAUFFMAN", "29", "trail_status", "private landowner"),
        ("PVT", "EWING MARION KAUFFMAN", "29", "access_hours", "private landowner"),
        ("NGO", "THE NELSON GALLERY FOUNDATION", "29", "trail_status", "museum"),
    ],
)
def test_a_refusal_still_speaks_for_the_park_it_was_made_about(
    code: str, name: str, statefp: str, kind: str, said: str
) -> None:
    reason = default_book().reason(_asked(_manager(code, name, statefp), kind))
    assert reason.startswith("pages.yaml refuses") and said in reason


def test_the_adopted_page_still_answers_for_the_museum_it_was_adopted_for() -> None:
    museum = _manager("NGO", "THE NELSON GALLERY FOUNDATION", "29", "NGO")
    (row,) = default_book().select(_asked(museum, "access_hours"))
    assert row.publisher == "The Nelson-Atkins Museum of Art"


def test_every_row_that_is_not_federal_names_its_manager() -> None:
    book = default_book()
    assert not book.failures
    for row in (*book.adopted, *book.refused):
        assert not is_class(row.jurisdiction) or row.jurisdiction == "padus:OTHF"


# --- the id -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "name", "slug"),
    [
        ("City of Shawnee", "City of Shawnee", "city-of-shawnee"),
        ("Alameda, City of", "City of Alameda", "city-of-alameda"),
        ("EVERETT CITY OF", "City of Everett", "city-of-everett"),
        ("Kansas City, City of", "City of Kansas City", "city-of-kansas-city"),
        ("City Of Parkville", "City of Parkville", "city-of-parkville"),
        (
            "CITY & COUNTY OF DENVER",
            "City and County of Denver",
            "city-and-county-of-denver",
        ),
        ("THE NELSON GALLERY FOUNDATION", "Nelson Gallery Foundation", "nelson-gallery-foundation"),
        (" City of San Jose", "City of San Jose", "city-of-san-jose"),
        ("Cañon City", "Cañon City", "canon-city"),
    ],
)
def test_one_name_written_two_ways_is_one_manager(said: str, name: str, slug: str) -> None:
    assert manager_name(said) == name
    found = padus_id("CITY", "20", "LOC", said)
    assert found == f"padus:CITY:20:{slug}"
    assert valid_jurisdiction_id(found) and not is_class(found)


def test_two_names_are_two_managers_even_where_a_reader_knows_better() -> None:
    """Joined, they could give one body's verdict to another. Apart, one goes unanswered."""
    ids = {
        padus_id("CITY", "29", "LOC", name)
        for name in (
            "City of Kansas City",
            "Kansas City Parks & Recreation",
            "City of North Kansas",
        )
    }
    assert len(ids) == 3
    assert padus_id("CITY", "20", "LOC", "Town of X") != padus_id("CITY", "20", "LOC", "City of X")


@pytest.mark.parametrize(
    "said",
    [
        *(None, "", " ", "Unknown", "Unknown Joint Holder", "Private", "12"),
        # A kind of ground, or a department of any city: PAD-US has each in these six regions.
        *("DPW", "RPD", "Mixed Ownership", "PRIVATE LANDOWNER", "County Parks", "Library"),
    ],
)
def test_a_manager_nobody_names_leaves_a_class_that_nothing_may_answer_for(
    said: str | None,
) -> None:
    who = _manager("CITY", said, "04")
    assert (who.id, who.name) == ("padus:CITY:04", UNNAMED_MANAGER)
    assert is_class(who.id)
    assert "manager is not named" in default_book().reason(_asked(who, "trail_status"))


def test_federal_agencies_are_national_and_other_federal_is_not_one_agency() -> None:
    park = _manager("NPS", "Golden Gate National Recreation Area", "06", "FED")
    assert (park.id, park.name) == ("padus:NPS", "National Park Service")
    veterans = _manager("OTHF", "Department of Veterans Affairs", "06", "FED")
    assert veterans.id == "padus:OTHF:department-of-veterans-affairs"
    assert _manager("OTHF", "Unknown Federal Government", "29", "FED").id == "padus:OTHF"


def test_an_adapter_for_a_class_of_managers_does_not_load() -> None:
    from longrun.adapters.registry import _rejected

    class Everyone:
        name, source, tier, kind = "portal.test.everyone", "test", 3, "trail_status"

        def __init__(self, who: str) -> None:
            self.jurisdictions = (who,)

        def fetch(self, polygon: Any, day: Any, ctx: Any) -> AdapterResult:
            return AdapterResult(features=[])

    assert "every manager of a kind" in str(_rejected(Everyone("padus:CITY:20")))
    assert _rejected(Everyone("padus:CITY:20:city-of-shawnee")) is None


def test_every_adopted_dataset_of_a_park_manager_answers_for_the_names_padus_gives_it() -> None:
    """The five that were filed under a class. The names and the state each is met under."""
    from longrun.adapters.portals.catalog import read

    claims = {e.name: {e.jurisdiction, *e.also} for e in read().adopted}
    for row, code, statefp, names in (
        ("raleigh-greenway-closures", "CITY", "37", ["City of Raleigh", "Raleigh, City of"]),
        ("denver-park-trail-closures", "JNT", "08", ["CITY & COUNTY OF DENVER"]),
        (
            "ny-state-park-trail-closures",
            "SPR",
            "36",
            ["NYS Office of Parks, Recreation and Historic Preservation", "NYS OPRHP"],
        ),
        (
            "tn-state-park-trail-closures",
            "OTHS",
            "47",
            ["Tennessee Department of Environment and Conservation"],
        ),
        (
            "king-county-park-alert-lines",
            "CNTY",
            "53",
            ["King County", "King County, WA", "KING COUNTY-PARKS"],
        ),
    ):
        for name in names:
            assert padus_id(code, statefp, "LOC", name) in claims[f"portal.arcgis.{row}"], name
    assert padus_id("CITY", "37", "LOC", "City of Durham") not in {
        i for c in claims.values() for i in c
    }


def test_the_loader_keeps_the_managers_name() -> None:
    from longrun.core.data.padus import FIELDS, PADUS, _normalise

    assert "Loc_Mang" in FIELDS and "manager" in PADUS.columns
    row = {"Unit_Nm": "Caenen", "Mang_Name": "CITY", "Mang_Type": "LOC"}
    assert _normalise({**row, "Loc_Mang": "City of Shawnee"}, KANSAS_CITY)["manager"] == (
        "City of Shawnee"
    )
    assert _normalise({**row, "Loc_Mang": " "}, KANSAS_CITY)["manager"] is None


# --- the parks a line enters --------------------------------------------------


def _line() -> Route:
    """10 km due east along y = 0.5, from x = 0 to x = 1."""
    return Route(
        id="r",
        points=[RoutePoint(lat=0.5, lon=i / 10, cum_dist_m=i * 1000.0) for i in range(11)],
    )


def _parks(*rows: tuple[str, str | None, Any]) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(
        [{"name": n, "manager": m, "agency": "CITY", "agency_type": "LOC"} for n, m, _ in rows],
        geometry=[g for *_, g in rows],
        crs="EPSG:4326",
    )


KANSAS = gpd.GeoDataFrame(
    [{"level": "state", "geoid": "20", "name": "Kansas", "statefp": "20"}],
    geometry=[box(-1, -1, 2, 2)],
    crs="EPSG:4326",
)


def test_the_park_a_run_ends_in_is_named_first_and_one_beside_the_line_is_kept_apart() -> None:
    parks = _parks(
        ("Beside", "City of Shawnee", box(0.3, 0.6, 0.4, 0.7)),
        ("Early", "City of Shawnee", box(0.12, 0.4, 0.18, 0.6)),
        ("Finish", "City of Shawnee", box(0.9, 0.4, 1.1, 0.6)),
        ("Middle", "City of Shawnee", box(0.45, 0.4, 0.55, 0.6)),
        ("Elsewhere", "City of Merriam", box(0.7, 0.6, 0.8, 0.7)),
    )
    _, rows = _from_frames(KANSAS, parks)
    met = parks_met(_line(), rows)
    # `Early` lies between two of the line's points, and the line still goes through it.
    shawnee, merriam = (met[f"padus:CITY:20:city-of-{city}"] for city in ("shawnee", "merriam"))
    assert (shawnee.entered, shawnee.beside) == (("Finish", "Early", "Middle"), ("Beside",))
    assert (merriam.entered, merriam.beside) == ((), ("Elsewhere",))


@pytest.mark.parametrize(
    ("named", "said"),
    [
        ("Shawnee Mission Park", "Shawnee Mission Park"),
        ("Local Government 6", "a park with no name"),
        ("Unknown Park", "a park with no name"),
        ("Unnamed Site - Fremont, City of", "a park with no name"),
        ("unnamed", "a park with no name"),
        ("Public Privately-owned open space or common area", "a private open space"),
        ("King City Condo Owners Privately-owned natural area", "a private open space"),
        # A number does not make a name nobody's, nor does a word that is in one of those.
        ("Pocket Park No. 15", "Pocket Park No. 15"),
        ("Local Government Plaza", "Local Government Plaza"),
        ("Unknown Soldier Park", "Unknown Soldier Park"),
    ],
)
def test_a_park_nobody_named_is_not_called_by_its_row_in_the_table(named: str, said: str) -> None:
    met = parks_met(_line(), [ParkRow(box(-94.71, 38.99, -94.69, 39.01), "padus:CITY:20", named)])
    [parks] = met.values()
    assert (parks.entered or parks.beside) == (said,)


def test_parks_in_no_known_state_are_one_class_and_carry_no_managers_name() -> None:
    """One id for the whole country's, so a name would be one manager's said of them all."""
    parks = _parks(
        ("Pier", "DPW", box(0.2, 0.4, 0.3, 0.6)),
        ("Jefferson Square", "City of San Francisco", box(0.5, 0.4, 0.6, 0.6)),
    )
    records, _ = _from_frames(None, parks)
    assert [(j.id, j.name) for j in records] == [("padus:CITY", UNPLACED_MANAGER)]


def test_a_region_loaded_before_the_names_were_read_asks_about_a_class() -> None:
    parks = _parks(("Caenen", None, box(0.2, 0.4, 0.3, 0.6))).drop(columns="manager")
    records, _ = _from_frames(KANSAS, parks)
    (park,) = [j for j in records if j.source == "padus"]
    assert (park.id, park.name) == ("padus:CITY:20", UNNAMED_MANAGER)


@pytest.mark.parametrize(
    ("parks", "order"),
    [
        # Lenexa's second park is past the finish and no part of the run. It was the furthest
        # ground of either city's, so Lenexa was asked before the city the run ends in.
        (
            [
                ("Early", "City of Lenexa", box(0.05, 0.4, 0.1, 0.6)),
                ("Beyond", "City of Lenexa", box(1.001, 0.4, 1.1, 0.6)),
                ("Finish", "City of Shawnee", box(0.9, 0.4, 1.0005, 0.6)),
            ],
            ["City of Shawnee", "City of Lenexa"],
        ),
        # And those between were asked about last to first.
        (
            [
                ("Past", "City of Olathe", box(0.3, 0.6, 0.4, 0.7)),
                ("First", "City of Lenexa", box(0.12, 0.4, 0.18, 0.6)),
                ("Second", "City of Merriam", box(0.5, 0.4, 0.55, 0.6)),
                ("Finish", "City of Shawnee", box(0.9, 0.4, 1.1, 0.6)),
            ],
            ["City of Shawnee", "City of Lenexa", "City of Merriam", "City of Olathe"],
        ),
    ],
)
def test_the_manager_of_the_park_a_run_ends_in_is_asked_first_and_then_in_running_order(
    parks: list[Any], order: list[str]
) -> None:
    """A plan asks about forty places and searches the web for one."""
    from types import SimpleNamespace

    from longrun.core.data.jurisdictions import _scan

    layers = SimpleNamespace(
        lines_crossing=lambda *_: KANSAS, polygons_intersecting=lambda *_: _parks(*parks)
    )
    asked = _scan(_line(), None, SimpleNamespace(layers=layers)).jurisdictions
    assert [j.name for j in asked] == ["Kansas", *order]


# --- what a sheet says --------------------------------------------------------


def _entry(who: Jurisdiction, **more: Any) -> CoverageEntry:
    return CoverageEntry(
        source="trail_status",
        kind="trail_status",
        checked=False,
        jurisdiction=f"{who.name} ({who.id})",
        reason="no page",
        **more,
    )


def test_a_coverage_line_names_the_manager_and_every_park_of_its_the_line_enters() -> None:
    shawnee = _manager("CITY", "City of Shawnee", "20")
    entry = _entry(shawnee, parks=("Shawnee Mission", "Early"), beside=("A", "B", "C", "D", "E"))
    assert str(entry) == (
        "trail_status [City of Shawnee (padus:CITY:20:city-of-shawnee)] for Shawnee Mission and "
        "Early, and beside A, B, C and 2 more: NOT CHECKED - no page"
    )
    assert str(_entry(shawnee, beside=("Caenen",))).startswith(
        "trail_status [City of Shawnee (padus:CITY:20:city-of-shawnee)] beside Caenen: NOT"
    )
    assert "Shawnee Mission" not in entry.subject, "an edit that leaves a park is no new subject"


def test_the_warning_names_the_finish_park_first_and_never_a_park_only_passed() -> None:
    from longrun.core.plan.warnings import _jurisdictions

    entries = [
        _entry(_manager("CITY", "City of Shawnee", "20"), parks=("Shawnee Mission",)),
        _entry(
            _manager("CITY", "City of Kansas City", "29"),
            parks=("Penn Valley Park",),
            beside=("Hospital Hill Park",),
        ),
        _entry(_manager("PVT", "WESTSIDE HOUSING ORGANIZATION", "29"), beside=("3000 Holly",)),
    ]
    assert _jurisdictions(CoverageManifest(entries=entries), []) == [
        "Nobody checked trail conditions in Shawnee Mission, Penn Valley Park and 2 parks beside "
        "the line. Coverage says why."
    ]


def test_one_warning_says_what_nobody_checked_of_the_same_ground() -> None:
    """Trail conditions and opening hours are asked of the same managers, and the sentence of
    690 characters that named them and their parks came twice."""
    from longrun.core.plan.warnings import _jurisdictions

    asked = [
        _entry(_manager("CITY", f"City of {name}", "20"), parks=(f"{name} Park",))
        for name in ("Shawnee", "Lenexa")
    ]
    hours = [e.model_copy(update={"source": "access_hours", "kind": "access_hours"}) for e in asked]
    said = _jurisdictions(CoverageManifest(entries=[*asked, *hours]), [])
    assert said == [
        "Nobody checked trail conditions or opening hours in Shawnee Park and Lenexa Park. "
        "Coverage says why."
    ]
    # A state is asked about closures and not about trails: its towns are said apart, and the
    # parks silent about all three are read out once.
    shut = [e.model_copy(update={"source": "closures", "kind": "closures"}) for e in asked]
    town = shut[0].model_copy(update={"jurisdiction": "Gresham (4131250)", "parks": ()})
    assert _jurisdictions(CoverageManifest(entries=[*shut, town, *asked, *hours]), []) == [
        "Nobody checked road and path closures, trail conditions or opening hours in Shawnee "
        "Park and Lenexa Park. Coverage says why.",
        "Nobody checked road and path closures in Gresham. Coverage says why.",
    ]
    # Where they differ, each is said of its own ground.
    assert len(_jurisdictions(CoverageManifest(entries=[*asked, hours[0]]), [])) == 2


def test_the_registry_carries_the_parks_to_the_coverage_line() -> None:
    who = _manager("CITY", "City of Shawnee", "20").model_copy(
        update={"parks": ("Shawnee Mission",), "beside": ("Caenen",)}
    )
    found = AdapterRegistry(SqliteCache(), Budget(), adapters=[]).fetch(
        "trail_status", [who], KANSAS_CITY, DAY
    )
    (entry,) = found.coverage("trail_status")
    assert (entry.parks, entry.beside) == (("Shawnee Mission",), ("Caenen",))


# --- a plan stored before -----------------------------------------------------


def _read(who: str, label: str, checked: bool) -> Any:
    from longrun.core.models.measurement import ScorerResult

    name = (f"extraction:{who}",)
    return ScorerResult(
        name="access_hours",
        coverage=[
            CoverageEntry(
                source="access_hours",
                kind="access_hours",
                checked=checked,
                jurisdiction=f"{label} ({who})",
                answered=name if checked else (),
                silent=() if checked else name,
            )
        ],
    )


def test_a_plan_stored_under_a_class_is_answered_by_the_managers_it_held() -> None:
    """What was read for `padus:NGO:29` is what is read for the museum now. The old plan's word
    goes when the museum has answered, and stays, and is not "left behind", while it has not."""
    from longrun.core.scorers.kept import _left_behind, heard, went_silent

    was = _read("padus:NGO:29", "The Nelson-Atkins Museum Of Art", True)
    museum = "padus:NGO:29:nelson-gallery-foundation"
    again = _read(museum, "Nelson Gallery Foundation", True)
    assert "extraction:padus:NGO:29" in heard(again)
    assert went_silent(was, again, unmoved=True) == []
    quiet = _read(museum, "Nelson Gallery Foundation", False)
    assert [e.heard for e in went_silent(was, quiet)] == [("extraction:padus:NGO:29",)]
    assert _left_behind(was, quiet) == set()
    elsewhere = _read("padus:NGO:20:some-land-trust", "Some Land Trust", False)
    assert _left_behind(was, elsewhere) == {"extraction:padus:NGO:29"}


def test_a_plan_stored_before_parks_were_named_still_opens() -> None:
    old = {
        "source": "trail_status",
        "kind": "trail_status",
        "checked": False,
        "jurisdiction": "Caenen (padus:CITY:20)",
        "reason": "no page",
    }
    entry = CoverageEntry.model_validate(old)
    assert str(entry) == "trail_status [Caenen (padus:CITY:20)]: NOT CHECKED - no page"
