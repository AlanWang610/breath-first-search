"""Resolving who owns the ground under a route (scope 7.10, 13 step 4).

Hand-built rectangles with known answers, no store and no database - which is the point of
`jurisdictions_from_frames` being a pure function of two frames. The cases worth writing are
the ones where a plausible shortcut gives a wrong answer quietly: a GEOID prefix that looks
like containment, a PAD-US code that names a class of manager rather than a manager, a park
on a state line, and a fixture frozen before a column existed.
"""

from __future__ import annotations

from typing import Any

import pytest

from longrun.core.data.jurisdictions import (
    JurisdictionScan,
    from_padus_row,
    from_tiger_row,
    jurisdictions_from_frames,
    route_jurisdictions,
    unqualified_reason,
)
from longrun.core.models.geometry import Route, RoutePoint


def _frame(rows: list[dict[str, Any]], boxes: list[Any] | None = None) -> Any:
    """A GeoDataFrame, unit-square by default.

    The default overlaps everything, which is what the non-spatial cases want. `boxes` is
    for the cases that *are* spatial: qualifying a park to a state is a point-in-polygon
    test between two frames both already in hand, and it has no other owner. An earlier
    version of this helper asserted "the spatial join is the store's job" - the store joins
    boundaries against the *corridor*, and never answers which state a park is in.
    """
    import geopandas as gpd
    from shapely.geometry import box

    if not rows:
        return gpd.GeoDataFrame({}, geometry=[], crs="EPSG:4326")
    shapes = boxes if boxes is not None else [box(0, 0, 1, 1) for _ in rows]
    return gpd.GeoDataFrame(rows, geometry=shapes, crs="EPSG:4326")


def _boundary(level: str, geoid: str, name: str, statefp: str | None = None) -> dict[str, Any]:
    return {"level": level, "geoid": geoid, "name": name, "statefp": statefp}


# --- TIGER rows -------------------------------------------------------------


def test_a_place_is_told_which_state_it_is_in() -> None:
    """`statefp` is a column on every row, so this is a read. It matters because it is what
    lets a state DOT's adapter answer for a city without anyone doing GEOID arithmetic."""
    kc = from_tiger_row("place", "2938000", "Kansas City", "29")
    assert kc.id == "tiger:place:2938000"
    assert kc.within == ("tiger:state:29",)
    assert "tiger:state:29" in kc.ids


def test_a_state_is_not_inside_itself() -> None:
    missouri = from_tiger_row("state", "29", "Missouri", "29")
    assert missouri.within == ()
    assert missouri.ids == ("tiger:state:29",)


def test_a_place_with_no_statefp_stays_unqualified_rather_than_guessing() -> None:
    """Slicing the state off the front of a place GEOID would work most of the time, and
    "most of the time" is what makes a silent wrong answer rather than a loud one."""
    assert from_tiger_row("place", "2938000", "Kansas City").within == ()


def test_a_county_adapter_does_not_reach_a_place_whose_geoid_extends_it() -> None:
    """The prefix trap, end to end. County `29095` is a lexical prefix of place `2909512`;
    containment comes from geometry, and these two do not overlap."""
    from shapely.geometry import box

    found = jurisdictions_from_frames(
        _frame(
            [
                _boundary("county", "29095", "Jackson County", "29"),
                _boundary("place", "2909512", "Lookalike", "29"),
            ],
            [box(0, 0, 1, 1), box(2, 0, 3, 1)],
        )
    )
    lookalike = next(j for j in found if j.name == "Lookalike")
    assert "tiger:county:29095" not in lookalike.ids


def test_a_place_is_inside_the_counties_it_overlaps() -> None:
    """M17. A county adapter - `wzdx.maricopa`, `wzdx.sfbay` - must answer for the cities
    inside its county. Before this a place recorded its state and nothing else, so San
    Francisco the county and San Francisco the city got two different answers on one piece
    of ground. Kansas City lies in four counties, so more than one is ordinary."""
    from shapely.geometry import box

    found = jurisdictions_from_frames(
        _frame(
            [
                _boundary("county", "29095", "Jackson County", "29"),
                _boundary("county", "29047", "Clay County", "29"),
                _boundary("county", "29165", "Platte County", "29"),
                _boundary("place", "2938000", "Kansas City", "29"),
            ],
            [box(0, 0, 1, 1), box(0, 1, 1, 2), box(1, 2, 2, 3), box(0.2, 0.2, 0.8, 1.5)],
        )
    )
    kc = next(j for j in found if j.name == "Kansas City")
    assert kc.within == ("tiger:state:29", "tiger:county:29047", "tiger:county:29095")


def test_a_county_that_only_touches_a_place_does_not_contain_it() -> None:
    """By area, not `intersects`: a city that shares an edge with the next county is not
    in it, and TIGER draws both from one topology so the shared edge has zero area."""
    from shapely.geometry import box

    found = jurisdictions_from_frames(
        _frame(
            [
                _boundary("county", "06075", "San Francisco County", "06"),
                _boundary("county", "06081", "San Mateo County", "06"),
                _boundary("place", "0667000", "San Francisco", "06"),
            ],
            [box(0, 0, 1, 1), box(0, -1, 1, 0), box(0, 0, 1, 1)],
        )
    )
    sf = next(j for j in found if j.id == "tiger:place:0667000")
    assert "tiger:county:06075" in sf.within
    assert "tiger:county:06081" not in sf.within


# --- the state line ---------------------------------------------------------


def test_a_state_line_route_resolves_both_states() -> None:
    """Scope 11 region 4's whole purpose: two DOTs, two adapter sets, one route."""
    found = jurisdictions_from_frames(
        _frame(
            [
                _boundary("state", "29", "Missouri", "29"),
                _boundary("state", "20", "Kansas", "20"),
                _boundary("county", "29095", "Jackson County", "29"),
                _boundary("county", "20209", "Wyandotte County", "20"),
            ]
        )
    )
    assert {j.id for j in found if j.level == "state"} == {"tiger:state:29", "tiger:state:20"}
    jackson = next(j for j in found if j.name == "Jackson County")
    wyandotte = next(j for j in found if j.name == "Wyandotte County")
    assert "tiger:state:29" in jackson.ids and "tiger:state:20" not in jackson.ids
    assert "tiger:state:20" in wyandotte.ids


def test_two_cities_of_the_same_name_stay_distinct() -> None:
    """There is a Kansas City in each state and they share a border."""
    found = jurisdictions_from_frames(
        _frame(
            [
                _boundary("place", "2938000", "Kansas City", "29"),
                _boundary("place", "2036000", "Kansas City", "20"),
            ]
        )
    )
    assert len({j.id for j in found}) == 2


# --- PAD-US rows ------------------------------------------------------------


def test_a_federal_agency_resolves_without_a_state() -> None:
    park = from_padus_row("NPS", "NPS", "FED", "06")
    assert park is not None and park.id == "padus:NPS"
    assert park.level == "park" and park.agency == "NPS"


def test_a_city_managed_park_carries_its_state_and_its_city() -> None:
    """`CITY` names a class of manager. Without the state this one id would claim every
    municipal park in America, and without the city every one in California."""
    park = from_padus_row("CITY", "San Francisco, City and County of", "LOC", "06")
    assert park is not None and park.id == "padus:CITY:06:city-and-county-of-san-francisco"
    assert park.name == "City and County of San Francisco"


def test_one_agency_on_two_state_lines_sits_in_both_states() -> None:
    """M17. One record per id is right - `padus:NPS` is one agency - but it used to keep
    only the first row's state, so the Kansas unit of a Missouri-and-Kansas route was never
    put to Kansas's feed."""
    from shapely.geometry import box

    found = jurisdictions_from_frames(
        _frame(
            [
                _boundary("state", "29", "Missouri", "29"),
                _boundary("state", "20", "Kansas", "20"),
            ],
            [box(0, 0, 1, 1), box(1, 0, 2, 1)],
        ),
        _frame(
            [
                {"agency": "NPS", "name": "First Unit", "agency_type": "FED"},
                {"agency": "NPS", "name": "Second Unit", "agency_type": "FED"},
            ],
            [box(0.2, 0.2, 0.4, 0.4), box(1.2, 0.2, 1.4, 0.4)],
        ),
    )
    nps = [j for j in found if j.id == "padus:NPS"]
    assert len(nps) == 1
    assert nps[0].name == "National Park Service"
    assert set(nps[0].within) == {"tiger:state:29", "tiger:state:20"}


def test_the_source_s_own_manager_type_decides_who_is_federal() -> None:
    """`Mang_Type` is PAD-US saying so; the code list is the fallback for a fixture frozen
    without the column. A code the list has never heard of is still national when the row
    says `FED`."""
    federal = from_padus_row("BOEM", None, "FED", "12")
    assert federal is not None and federal.id == "padus:BOEM"
    corps = from_padus_row("USACE", None, None, "29")
    assert corps is not None and corps.id == "padus:USACE"


def test_a_park_managed_by_nobody_is_not_a_jurisdiction() -> None:
    """PAD-US spells "unknown" several ways. Carrying them would put `padus:UNK` in every
    coverage manifest in the country, next to a reason nobody can act on."""
    for code in ("UNK", "UNKL", "unknown", "", None):
        assert from_padus_row(code, "Somewhere") is None, code


def test_parks_take_the_state_of_the_route_when_there_is_only_one() -> None:
    found = jurisdictions_from_frames(
        _frame([_boundary("state", "06", "California", "06")]),
        _frame([{"agency": "CITY", "name": "Golden Gate Park", "agency_type": "LOC"}]),
    )
    assert any(j.id == "padus:CITY:06" for j in found)


def test_a_park_on_a_two_state_route_stays_unqualified_rather_than_picking_one() -> None:
    """The honest degradation. With Missouri and Kansas both in play, a `CITY` park whose
    own state is unknown cannot be assigned to either, and guessing would file a Kansas
    park under a Missouri adapter."""
    found = jurisdictions_from_frames(
        _frame(
            [
                _boundary("state", "29", "Missouri", "29"),
                _boundary("state", "20", "Kansas", "20"),
            ]
        ),
        _frame([{"agency": "CITY", "name": "Riverfront Park"}]),
    )
    assert any(j.id == "padus:CITY" for j in found)
    assert not any(j.id in ("padus:CITY:29", "padus:CITY:20") for j in found)


def test_a_park_on_a_two_state_route_is_qualified_by_the_state_it_sits_in() -> None:
    """The Kansas City case, and the one the fallback could never answer.

    `padus.units` carries no `statefp`, so before this the only source of a park's state was
    "the route's state, if it has exactly one" - which a state-line route by definition does
    not. Four KC parks came back as `padus:CITY`, claiming every city park in America. Both
    frames are in hand and the answer is a point-in-polygon test.
    """
    from shapely.geometry import box

    found = jurisdictions_from_frames(
        _frame(
            [
                _boundary("state", "29", "Missouri", "29"),
                _boundary("state", "20", "Kansas", "20"),
            ],
            boxes=[box(0, 0, 1, 1), box(2, 0, 3, 1)],
        ),
        _frame(
            [{"agency": "CITY", "name": "Westport Park"}],
            boxes=[box(0.2, 0.2, 0.4, 0.4)],  # inside Missouri, nowhere near Kansas
        ),
    )
    assert any(j.id == "padus:CITY:29" for j in found), [j.id for j in found]
    assert not any(j.id == "padus:CITY" for j in found)


def test_a_park_straddling_the_state_line_stays_unqualified() -> None:
    """Two adapters own it and naming either half would be wrong."""
    from shapely.geometry import box

    found = jurisdictions_from_frames(
        _frame(
            [
                _boundary("state", "29", "Missouri", "29"),
                _boundary("state", "20", "Kansas", "20"),
            ],
            boxes=[box(0, 0, 1, 1), box(1, 0, 2, 1)],
        ),
        _frame([{"agency": "CITY", "name": "State Line Park"}], boxes=[box(0.9, 0.2, 1.1, 0.4)]),
    )
    assert any(j.id == "padus:CITY" for j in found)


def test_a_federal_agency_is_never_split_by_state() -> None:
    """`padus:NPS` is the National Park Service everywhere; qualifying it per state would
    fragment one body into fifty and ask each of them separately."""
    from shapely.geometry import box

    found = jurisdictions_from_frames(
        _frame([_boundary("state", "29", "Missouri", "29")], boxes=[box(0, 0, 1, 1)]),
        _frame([{"agency": "NPS", "name": "A Battlefield"}], boxes=[box(0.2, 0.2, 0.4, 0.4)]),
    )
    assert any(j.id == "padus:NPS" for j in found)


def test_a_park_agency_with_no_resolvable_state_is_reported_not_hidden() -> None:
    """An id claiming national scope has to reach the manifest, or a plan silently lets one
    state's city-parks adapter answer for another's.

    The gap is invisible precisely when everything else worked: the route's own boundaries
    resolve, the DOT feeds answer, and one park beside the route sits in a county the route
    never entered. So the reason is emitted on every run, not only when nothing resolved.
    """
    assert unqualified_reason(JurisdictionScan()) is None

    reason = unqualified_reason(JurisdictionScan(unqualified_agencies=["CITY"]))
    assert reason is not None
    # The agency *code* is what claims national scope, so it is what gets named - a park
    # name standing in for it would tell a reader nothing about which adapter is at risk.
    assert "CITY" in reason and "state" in reason


def test_the_scan_names_which_park_agencies_could_not_be_placed() -> None:
    """Derived from the resolved set rather than counted, so the sheet can name them."""
    from shapely.geometry import box

    boundaries = _frame(
        [
            _boundary("state", "29", "Missouri", "29"),
            _boundary("state", "20", "Kansas", "20"),
        ],
        boxes=[box(0, 0, 1, 1), box(2, 0, 3, 1)],
    )
    placed = jurisdictions_from_frames(
        boundaries, _frame([{"agency": "CITY", "name": "Placed"}], boxes=[box(0.2, 0.2, 0.4, 0.4)])
    )
    assert any(j.id == "padus:CITY:29" for j in placed)

    stranded = jurisdictions_from_frames(
        boundaries, _frame([{"agency": "CITY", "name": "Stranded"}], boxes=[box(9, 9, 10, 10)])
    )
    assert any(j.id == "padus:CITY" for j in stranded)


def test_a_fixture_frozen_before_the_agency_column_existed_reads_as_unknown() -> None:
    """`synthetic-hazards/fixtures/parks.geojson` has `unit_id` and `name` and nothing else,
    because it was hand-written before PAD-US loaded. It must not crash the scorer."""
    found = jurisdictions_from_frames(None, _frame([{"unit_id": 501, "name": "Synthetic Commons"}]))
    assert found == []


def test_one_agency_managing_many_parks_is_one_jurisdiction() -> None:
    """PAD-US explodes aggregates into thousands of parts, and a corridor meeting forty NPS
    polygons is still one body to ask. Deduplication here is what keeps the fan-out from
    becoming forty fetches."""
    found = jurisdictions_from_frames(
        None,
        _frame([{"agency": "NPS", "name": f"Unit {i}", "agency_type": "FED"} for i in range(40)]),
    )
    assert [j.id for j in found] == ["padus:NPS"]


# --- where a park is along the route (M18) ----------------------------------


def _east(lons: list[float]) -> Route:
    """A route along latitude 0.5, one point per longitude, a kilometre apart."""
    return Route(
        id="east",
        points=[RoutePoint(lat=0.5, lon=lon, cum_dist_m=i * 1000.0) for i, lon in enumerate(lons)],
    )


def _nps(boxes: list[Any]) -> Any:
    return _frame(
        [{"agency": "NPS", "name": f"Unit {i}", "agency_type": "FED"} for i in range(len(boxes))],
        boxes,
    )


def test_two_units_of_one_agency_are_one_record_with_two_spans() -> None:
    """`_merged` keeps one `padus:NPS` - and so loses where each unit is. The spans are the
    part it cannot keep: a park-wide rule is read where the route enters *a* park, not at
    0 m (M18)."""
    from shapely.geometry import box

    from longrun.core.data.jurisdictions import _from_frames, park_spans

    route = _east([i / 10 for i in range(11)])
    records, rows = _from_frames(None, _nps([box(0.15, 0, 0.45, 1), box(0.65, 0, 0.85, 1)]))
    assert [j.id for j in records] == ["padus:NPS"]
    assert park_spans(route, rows) == {"padus:NPS": ((2000.0, 4000.0), (7000.0, 8000.0))}


def test_a_park_beside_the_route_is_placed_at_its_nearest_point() -> None:
    """The parks layer is asked with a 500 m corridor, so a park the route only passes is
    on its way and its gate still matters; it gets a run of no length."""
    from shapely.geometry import box

    from longrun.core.data.jurisdictions import _from_frames, park_spans

    route = _east([i / 10 for i in range(11)])
    _, rows = _from_frames(None, _nps([box(0.48, 0.6, 0.52, 0.7)]))
    assert park_spans(route, rows) == {"padus:NPS": ((5000.0, 5000.0),)}


def test_a_loop_through_a_park_twice_is_two_runs() -> None:
    from shapely.geometry import box

    from longrun.core.data.jurisdictions import _from_frames, park_spans

    out_and_back = _east([0.0, 0.1, 0.2, 0.3, 0.4, 0.3, 0.2, 0.1, 0.0])
    _, rows = _from_frames(None, _nps([box(0.05, 0, 0.15, 1)]))
    assert park_spans(out_and_back, rows) == {"padus:NPS": ((1000.0, 1000.0), (7000.0, 7000.0))}


def test_a_park_with_no_geometry_places_nothing_rather_than_failing() -> None:
    from shapely.geometry import Polygon

    from longrun.core.data.jurisdictions import ParkRow, park_spans

    rows = [ParkRow(None, "padus:NPS"), ParkRow(Polygon(), "padus:NPS")]
    assert park_spans(_east([0.0, 0.1]), rows) == {}


# --- absence ----------------------------------------------------------------


def test_no_frames_at_all_is_no_jurisdictions_rather_than_an_error() -> None:
    assert jurisdictions_from_frames(None, None) == []


def test_empty_frames_resolve_to_nothing() -> None:
    assert jurisdictions_from_frames(_frame([]), _frame([])) == []


def test_a_row_missing_its_level_or_geoid_is_skipped_not_guessed() -> None:
    found = jurisdictions_from_frames(
        _frame(
            [
                {"level": "county", "geoid": None, "name": "Nameless", "statefp": "29"},
                {
                    "level": "borough",
                    "geoid": "12345",
                    "name": "Not a TIGER level",
                    "statefp": "02",
                },
                _boundary("county", "29095", "Jackson County", "29"),
            ]
        )
    )
    assert [j.id for j in found] == ["tiger:county:29095"]


def test_a_scan_that_could_ask_nobody_is_not_a_scan_that_found_nobody() -> None:
    """The distinction the whole coverage manifest rests on, at this level."""
    assert not JurisdictionScan().answered
    assert JurisdictionScan(boundaries_checked=True).answered


# --- through a store --------------------------------------------------------


def _route() -> Route:
    return Route(
        id="r",
        points=[
            RoutePoint(lat=37.79, lon=-122.40, cum_dist_m=0.0),
            RoutePoint(lat=37.80, lon=-122.40, cum_dist_m=1112.0),
        ],
    )


def test_a_fixture_with_no_boundaries_layer_produces_a_reason_not_an_exception(
    tmp_path: Any,
) -> None:
    """Every golden route committed before M4 is in exactly this state, so this is the
    ordinary path rather than an edge case."""
    from datetime import datetime

    from longrun.core.data.cache import SqliteCache
    from longrun.core.data.file_store import FileLayerStore, FileRasterStore
    from longrun.core.models.context import FrozenClock, ScorerContext
    from longrun.core.models.coverage import CoverageManifest
    from longrun.core.models.profile import PreferenceProfile

    with SqliteCache() as cache:
        ctx = ScorerContext(
            layers=FileLayerStore(tmp_path),
            rasters=FileRasterStore(tmp_path),
            cache=cache,
            clock=FrozenClock(datetime(2026, 9, 15, 7, 0)),
            coverage=CoverageManifest(),
            profile=PreferenceProfile(),
        )
        scan = route_jurisdictions(_route(), ctx)

    assert scan.jurisdictions == []
    assert not scan.answered
    assert scan.reasons, "an absent layer has to say so"
    # M2 shipped a coverage reason carrying a Windows drive letter into a golden
    # expectation, which passed locally and failed on CI. `LayerNotFound` interpolates an
    # absolute path and must never be formatted into a reason verbatim.
    for reason in scan.reasons:
        assert "\\" not in reason and "/" not in reason, reason
        assert not any(f"{d}:" in reason for d in "CDEF"), reason


@pytest.mark.parametrize("reason", ["no boundaries layer", "no parks layer"])
def test_both_layers_are_reported_separately(reason: str, tmp_path: Any) -> None:
    """Boundaries and parks answer different questions - who governs, and who manages - so
    a route that resolved one and not the other must not read as having resolved neither."""
    from datetime import datetime

    from longrun.core.data.cache import SqliteCache
    from longrun.core.data.file_store import FileLayerStore, FileRasterStore
    from longrun.core.models.context import FrozenClock, ScorerContext
    from longrun.core.models.coverage import CoverageManifest
    from longrun.core.models.profile import PreferenceProfile

    with SqliteCache() as cache:
        ctx = ScorerContext(
            layers=FileLayerStore(tmp_path),
            rasters=FileRasterStore(tmp_path),
            cache=cache,
            clock=FrozenClock(datetime(2026, 9, 15, 7, 0)),
            coverage=CoverageManifest(),
            profile=PreferenceProfile(),
        )
        scan = route_jurisdictions(_route(), ctx)
    assert any(r.startswith(reason) for r in scan.reasons), scan.reasons
