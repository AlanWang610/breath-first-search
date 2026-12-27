"""The national sources, minus the network (scope 13 step 2).

`core.data.national` splits the way `core.data.osm` does: the parts that decide *what* gets
loaded and *where it goes* are pure and run in CI, and the parts that fetch 121 MB and talk
to PostGIS are `network`-marked.

The two tests that earn their place are the contract ones. A loader that writes
`tiger.boundary` when the store reads `tiger.boundaries` produces a database full of data
and a scorer that reports `unavailable`, with nothing anywhere raising — the same silent
shape as a kind list that does not match, which `test_osm_vocabulary` guards for OSM.
"""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import LineString, MultiLineString, Polygon

from longrun.core.data.national import (
    NHD,
    NHD_CROSSABLE_FTYPES,
    SOURCES,
    TIGER,
    TIGER_LEVELS,
    TIGER_YEAR,
    _as_multi,
    create_statements,
    normalise_nhd,
    normalise_tiger,
)
from longrun.core.data.postgis import DEFAULT_LAYER_TABLES
from longrun.core.export import attribution

# --- the contracts ----------------------------------------------------------


def test_every_source_writes_the_table_the_store_reads() -> None:
    """The loader's target and the store's source have to be the same string.

    They were written months apart — `DEFAULT_LAYER_TABLES` at M1.4, these loaders at M3 —
    and a mismatch is invisible: the load succeeds, the table fills, and every scorer that
    wants the layer reports `unavailable` because `to_regclass` says the *other* name does
    not exist.
    """
    for spec in SOURCES:
        assert DEFAULT_LAYER_TABLES.get(spec.layer) == spec.qualified, spec.layer


def test_every_source_has_a_licence() -> None:
    """Scope 14 is an obligation, and an unattributed source prints on the sheet."""
    for spec in SOURCES:
        licence = attribution.licence_for(spec.source)
        assert licence is not None, spec.source
        assert licence.licence == spec.licence, (spec.source, licence.licence, spec.licence)


def test_the_layer_names_resolve_to_the_same_licence_as_the_source() -> None:
    """A scorer records the layer it read, not the source, so both have to resolve."""
    for spec in SOURCES:
        by_layer = attribution.licence_for(spec.layer)
        assert by_layer is not None and by_layer.source == spec.source, spec.layer


# --- URLs -------------------------------------------------------------------


def test_the_tiger_year_is_pinned_not_computed() -> None:
    """Scope 6.4 wants two plans comparable. A year derived from today's date changes
    under a plan the day the Census publishes, for no reason the plan records."""
    assert TIGER_YEAR.isdigit() and len(TIGER_YEAR) == 4
    assert TIGER.vintage == f"tiger-{TIGER_YEAR}"


def test_the_tiger_url_is_built_for_each_level() -> None:
    kind, scope = TIGER_LEVELS["county"]
    url = TIGER.url(year=TIGER_YEAR, kind=kind, scope=scope, lower="county")
    assert url.endswith(f"/COUNTY/tl_{TIGER_YEAR}_us_county.zip")


def test_places_are_published_per_state_and_the_table_says_so() -> None:
    """The reason `load_tiger` demands a state list rather than defaulting to the nation."""
    assert TIGER_LEVELS["place"][1] is None
    assert TIGER_LEVELS["state"][1] == "us"


def test_the_nhd_url_is_built_per_watershed() -> None:
    assert NHD.url(huc4="1805").endswith("/NHD_H_1805_HU4_GPKG.zip")


# --- schema -----------------------------------------------------------------


def test_the_ddl_is_idempotent_and_indexed() -> None:
    for spec in SOURCES:
        statements = create_statements(spec)
        assert all("IF NOT EXISTS" in s for s in statements), spec.layer
        joined = " ".join(statements)
        assert f"ON {spec.qualified} USING GIST (geom)" in joined, spec.layer
        assert f"{spec.key} text PRIMARY KEY" in joined, spec.layer


def test_the_declared_columns_reach_the_ddl() -> None:
    joined = " ".join(create_statements(NHD))
    for name, sql_type in NHD.columns.items():
        assert f"{name} {sql_type}" in joined, name


# --- geometry promotion -----------------------------------------------------


def test_a_single_geometry_is_promoted_to_its_multi_form() -> None:
    """NHD publishes LineString and MultiLineString in one table, and a typed PostGIS
    column takes one of them. Promoting keeps the type check that catches a polygon
    written into a line layer."""
    line = LineString([(0, 0), (1, 1)])
    promoted = _as_multi(line, "MultiLineString")
    assert promoted is not None and promoted.geom_type == "MultiLineString"
    assert _as_multi(Polygon([(0, 0), (1, 0), (1, 1), (0, 0)]), "MultiPolygon") is not None


def test_a_three_dimensional_geometry_is_flattened() -> None:
    """NHD publishes measured 3D linestrings, and the column is 2D.

    Found by the load failing with "Geometry has Z dimension but column does not" on all
    110,982 Bay Area flowlines. Flattening is deliberate: the z is the stream bed's
    elevation and `hazards` asks a plan-view question - does the route line cross the
    watercourse - so carrying it doubles the column for something nothing reads.
    """
    line = LineString([(0, 0, 5), (1, 1, 7)])
    assert line.has_z
    flattened = _as_multi(line, "MultiLineString")
    assert flattened is not None and not flattened.has_z


def test_an_already_multi_geometry_is_flattened_too() -> None:
    """The early return for a matching type is where a Z would slip through."""
    multi = MultiLineString([[(0, 0, 5), (1, 1, 7)]])
    out = _as_multi(multi, "MultiLineString")
    assert out is not None and not out.has_z


def test_an_already_multi_geometry_keeps_its_coordinates() -> None:
    """Equality, not identity: `force_2d` returns a new object even for a 2D input, and
    asserting identity would fail for a coercion that changed nothing."""
    multi = MultiLineString([[(0, 0), (1, 1)]])
    assert _as_multi(multi, "MultiLineString").equals(multi)


def test_a_geometry_of_the_wrong_family_is_dropped_not_coerced() -> None:
    """A polygon in a flowline frame is a source error, and inventing a line from it would
    put a fictional watercourse across a route."""
    assert _as_multi(Polygon([(0, 0), (1, 0), (1, 1), (0, 0)]), "MultiLineString") is None
    assert _as_multi(None, "MultiLineString") is None


# --- normalisers ------------------------------------------------------------


def _frame(records: list[dict], geometry: list) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(records, geometry=geometry, crs="EPSG:4326")


def test_tiger_columns_are_lowercased_and_the_level_is_stamped() -> None:
    frame = _frame(
        [{"GEOID": "06075", "NAME": "San Francisco", "STATEFP": "06", "LSAD": "06"}],
        [Polygon([(0, 0), (1, 0), (1, 1), (0, 0)])],
    )
    out = normalise_tiger(frame, "county")
    assert out.iloc[0]["geoid"] == "06075"
    assert out.iloc[0]["name"] == "San Francisco"
    assert out.iloc[0]["level"] == "county"


def test_tiger_falls_back_to_namelsad_when_there_is_no_plain_name() -> None:
    frame = _frame(
        [{"GEOID": "06075", "NAMELSAD": "San Francisco County"}],
        [Polygon([(0, 0), (1, 0), (1, 1), (0, 0)])],
    )
    out = normalise_tiger(frame, "county")
    assert out.iloc[0]["name"] == "San Francisco County"


def test_tiger_supplies_the_declared_columns_even_when_the_source_omits_them() -> None:
    """A source that stops publishing a column must not become a table of NULLs.

    `_rows` reads each declared column with `Series.get`, which answers None for a label
    that is not there - so the load succeeds and the first sign of the loss is a plan
    sheet naming an unnamed jurisdiction. Filling the columns in the normaliser puts the
    absence in one place, before anything is written.
    """
    frame = _frame([{"GEOID": "06"}], [Polygon([(0, 0), (1, 0), (1, 1), (0, 0)])])
    out = normalise_tiger(frame, "state")
    for column in TIGER.columns:
        assert column in out.columns, column


def test_nhd_keeps_only_the_water_a_runner_could_have_to_cross() -> None:
    """A pipeline is not a ford and a coastline is not a crossing. Keeping them would put
    a water-crossing hazard on every waterfront path in the country."""
    frame = _frame(
        [
            {"permanent_identifier": "a", "ftype": 460, "fcode": 46006},  # stream/river
            {"permanent_identifier": "b", "ftype": 428, "fcode": 42800},  # pipeline
            {"permanent_identifier": "c", "ftype": 566, "fcode": 56600},  # coastline
        ],
        [LineString([(0, 0), (1, 1)])] * 3,
    )
    out = normalise_nhd(frame, "1805")
    assert list(out["permanent_identifier"]) == ["a"]
    assert out.iloc[0]["huc4"] == "1805"


def test_the_kept_feature_types_include_the_ordinary_stream() -> None:
    """460 is StreamRiver. If this ever falls out of the set, every water crossing in the
    country stops being reported and nothing else changes."""
    assert 460 in NHD_CROSSABLE_FTYPES


@pytest.mark.parametrize("excluded", [428, 420, 566])
def test_the_excluded_feature_types_stay_excluded(excluded: int) -> None:
    assert excluded not in NHD_CROSSABLE_FTYPES


# --- PAD-US -----------------------------------------------------------------


def test_padus_writes_the_table_the_store_reads() -> None:
    from longrun.core.data.padus import PADUS

    assert DEFAULT_LAYER_TABLES["parks"] == PADUS.qualified


def test_the_padus_query_names_the_input_projection() -> None:
    """The quiet failure: without `inSR` the server reads a WGS84 envelope in the *layer's*
    projection, which for California selects a box in the Pacific and returns zero features
    rather than an error."""
    from longrun.core.data.padus import query_params
    from longrun.core.models.geometry import BBox

    params = query_params(BBox(min_lon=-122.5, min_lat=37.7, max_lon=-122.3, max_lat=37.9))
    assert params["inSR"] == "4326"
    assert params["outSR"] == "4326"
    assert params["geometry"] == "-122.5,37.7,-122.3,37.9"
    assert params["geometryType"] == "esriGeometryEnvelope"


def test_the_padus_query_is_sorted_so_paging_is_defined() -> None:
    """ArcGIS documents `resultOffset` as requiring a sort; without one a second page may
    repeat or skip rows from the first."""
    from longrun.core.data.padus import query_params
    from longrun.core.models.geometry import BBox

    params = query_params(BBox(min_lon=-1.0, min_lat=1.0, max_lon=1.0, max_lat=2.0), offset=1000)
    assert params["orderByFields"]
    assert params["resultOffset"] == 1000


def test_the_agency_columns_are_requested() -> None:
    """`Mang_Name` is what resolves a park to an adapter (scope 13 step 4). Without it the
    layer answers containment and nothing else."""
    from longrun.core.data.padus import query_params
    from longrun.core.models.geometry import BBox

    fields = query_params(BBox(min_lon=-1.0, min_lat=1.0, max_lon=1.0, max_lat=2.0))["outFields"]
    assert "Mang_Name" in fields
    assert "Unit_Nm" in fields


def test_an_aggregate_row_is_split_into_its_parts() -> None:
    """The defect the first real corridor produced: two unnamed `CITY` rows of 15,243 and
    18,573 parts were 19.7 MB of a 19.9 MB fixture holding 106 features.

    Kept whole, such a row answers a corridor query with "somewhere inside this blob there
    is a park near you" and costs a point-in-polygon test against all of it.
    """
    from shapely.geometry import MultiPolygon, Polygon

    from longrun.core.data.padus import _parts

    a = Polygon([(0, 0), (1, 0), (1, 1), (0, 0)])
    b = Polygon([(5, 5), (6, 5), (6, 6), (5, 5)])
    assert len(_parts(MultiPolygon([a, b]))) == 2
    assert len(_parts(a)) == 1


def test_an_empty_part_is_dropped_rather_than_written() -> None:
    from shapely.geometry import Polygon

    from longrun.core.data.padus import _parts

    assert _parts(Polygon()) == []


def test_every_part_of_an_aggregate_keeps_its_agency_and_gets_its_own_id() -> None:
    """An aggregate row is one *manager*, not one place - so the agency is copied to every
    part, and the id has to distinguish them or the upsert keeps only the last."""
    from shapely.geometry import box

    from longrun.core.data.padus import _normalise

    properties = {"Unit_Nm": "", "Mang_Name": "CITY", "Mang_Type": "LOC"}
    first = _normalise(properties, box(0, 0, 1, 1))
    second = _normalise(properties, box(2, 0, 3, 1))
    assert first["agency"] == second["agency"] == "CITY"
    assert first["unit_id"] != second["unit_id"]


def test_a_park_id_is_its_ground_and_not_its_place_in_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`padus.units` holds every region and each region's answer starts at row 0, so an id
    made from the row number was one park in Kansas City and another in Portland (ADR 0088).
    The same park met by two overlapping regions must still be one row."""
    from longrun.core.data import national
    from longrun.core.data.padus import fetch_units
    from longrun.core.models.geometry import BBox

    def square(west: float) -> dict[str, object]:
        ring = [[west, 0.0], [west + 0.1, 0.0], [west + 0.1, 0.1], [west, 0.1], [west, 0.0]]
        return {
            "geometry": {"type": "Polygon", "coordinates": [ring]},
            "properties": {"Unit_Nm": None, "Mang_Name": None},
        }

    def ids(*wests: float) -> list[str]:
        payload = {"features": [square(w) for w in wests]}
        monkeypatch.setattr(national, "get_json", lambda *a, **k: payload)
        frame = fetch_units(BBox(min_lon=0, min_lat=0, max_lon=10, max_lat=1))
        return list(frame["unit_id"])

    assert ids(1.0) != ids(5.0)
    assert ids(1.0, 5.0)[1] == ids(5.0)[0]


def test_a_part_of_an_aggregate_outside_the_box_is_not_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from longrun.core.data import national
    from longrun.core.data.padus import fetch_units
    from longrun.core.models.geometry import BBox

    def ring(west: float) -> list[list[list[float]]]:
        return [[[west, 0.0], [west + 0.1, 0.0], [west + 0.1, 0.1], [west, 0.0]]]

    payload = {
        "features": [
            {
                "geometry": {"type": "MultiPolygon", "coordinates": [ring(1.0), ring(80.0)]},
                "properties": {"Mang_Name": "CITY"},
            }
        ]
    }
    monkeypatch.setattr(national, "get_json", lambda *a, **k: payload)
    assert len(fetch_units(BBox(min_lon=0, min_lat=0, max_lon=10, max_lat=1))) == 1


def test_a_row_with_no_name_is_still_loaded() -> None:
    """PAD-US publishes protected land with no name and no manager recorded. It is still
    protected land, and `services_along` asks only whether a point is inside it."""
    from shapely.geometry import box

    from longrun.core.data.padus import _normalise

    row = _normalise({}, box(0, 0, 1, 1))
    assert row["name"] == "unnamed"
    assert row["agency"] == "unknown"
    assert row["unit_id"]


# --- FCC BDC: a loader for a file nobody here has held (M13.4) --------------
#
# The download needs no credential and its CDN 403s every non-browser request, so nothing
# in this project will ever fetch one. What that means for a test suite is that these are
# the *only* check on the loader until somebody runs the errand, and they are written for
# that: the column aliases are a guess off the published field list, and the behaviour
# pinned hardest is what happens when the guess is wrong.


def _bdc_frame(
    *, provider_column: str = "provider", id_column: str = "provider_id"
) -> gpd.GeoDataFrame:
    """Two polygons for one carrier and one for another, in one state's file."""
    from shapely.geometry import Polygon

    def box(x: float) -> Polygon:
        return Polygon([(x, 37.0), (x + 0.1, 37.0), (x + 0.1, 37.1), (x, 37.1)])

    return gpd.GeoDataFrame(
        {
            provider_column: ["Big Telco", "Big Telco", "Small Telco"],
            id_column: ["130077", "130077", "131425"],
            "technology": ["400", "400", "300"],
            "geometry": [box(-91.5), box(-91.3), box(-91.5)],
        },
        crs="EPSG:4326",
    )


def test_one_carrier_service_becomes_one_row_whatever_the_file_split_it_into() -> None:
    """The decision `normalise_fcc_bdc` exists to make.

    A BDC state file publishes many polygons per provider and gives no stable per-polygon
    id, so a key built from a row ordinal changes when the file is downloaded again in a
    different order - and `load_frame`'s upsert would then write a second copy of the state
    beside the first rather than replacing it. Unioning by (provider, technology) makes the
    key a fact about the filing, and loses nothing the scorer asks: "is this point inside
    anybody's polygon" and "whose" both survive a union.
    """
    from longrun.core.data.national import normalise_fcc_bdc

    out = normalise_fcc_bdc(_bdc_frame(), "29")

    assert len(out) == 2, "the two Big Telco polygons should have dissolved into one row"
    assert set(out["coverage_id"]) == {"29:130077:400", "29:131425:300"}
    assert set(out["statefp"]) == {"29"}
    big = out[out["provider_id"] == "130077"].iloc[0]
    # Both original polygons are still in there; the union is the row, not a replacement.
    assert big.geometry.covers(_bdc_frame().geometry.iloc[0].centroid)
    assert big.geometry.covers(_bdc_frame().geometry.iloc[1].centroid)


def test_the_id_does_not_depend_on_the_order_the_rows_arrived_in() -> None:
    """The property the dissolve was chosen for, asserted rather than assumed.

    Re-downloading the same state has to upsert onto the same rows. A key that moved with
    row order would double the table on every refresh, silently, and a scorer would still
    answer correctly - which is why this is worth a test and not a comment.
    """
    from longrun.core.data.national import normalise_fcc_bdc

    forward = normalise_fcc_bdc(_bdc_frame(), "29")
    backward = normalise_fcc_bdc(_bdc_frame().iloc[::-1].reset_index(drop=True), "29")

    assert set(forward["coverage_id"]) == set(backward["coverage_id"])


def test_a_shapefile_spelling_is_read_as_readily_as_a_geopackage_one() -> None:
    """A Shapefile truncates field names to ten characters, so the same FCC dataset has two
    spellings depending on which format somebody clicked. Both are the same download."""
    from longrun.core.data.national import normalise_fcc_bdc

    out = normalise_fcc_bdc(_bdc_frame(id_column="provider_i"), "29")

    assert set(out["coverage_id"]) == {"29:130077:400", "29:131425:300"}


def test_a_file_whose_columns_we_guessed_wrong_fails_by_name() -> None:
    """The assertion that makes writing this loader in advance honest.

    `_lowercased` materialises every declared column, so a missing one would otherwise read
    as NULL on every row: the table would load, `cell_coverage` would answer the "is it
    covered" question correctly, and the carrier list would be empty with nothing anywhere
    saying why. `FCC_COLUMN_ALIASES` was read off the published field list and has never met
    a real file, so the wrong-guess path is the likely one and it has to be loud.
    """
    from longrun.core.data.national import UnknownSourceColumns, normalise_fcc_bdc

    with pytest.raises(UnknownSourceColumns) as caught:
        normalise_fcc_bdc(_bdc_frame(provider_column="carrier_marketing_name"), "29")

    message = str(caught.value)
    assert "'provider'" in message, "the missing column has to be named"
    assert "carrier_marketing_name" in message, "so does what the file actually carried"
    assert "FCC_COLUMN_ALIASES" in message, "and where to fix it"


def test_a_missing_download_names_the_errand_rather_than_the_file() -> None:
    """ "You have not run an errand" and "the code is broken" are different answers, and a
    bare `FileNotFoundError` on a path is indistinguishable from the second."""
    from pathlib import Path

    from longrun.core.data.national import FCC_DOWNLOAD_PAGE, load_fcc_bdc

    with pytest.raises(FileNotFoundError) as caught:
        load_fcc_bdc(None, "ozarks", {"29": Path("data/does-not-exist.gpkg")})

    assert FCC_DOWNLOAD_PAGE in str(caught.value)


def test_the_fcc_source_is_the_one_with_no_fetchable_url() -> None:
    """Every other `NationalSource` carries a template `download()` calls. This one carries
    a page a person opens, and the difference is the whole of M13.4's blocker."""
    from longrun.core.data.national import FCC_BDC, FCC_DOWNLOAD_PAGE

    assert FCC_BDC.url() == FCC_DOWNLOAD_PAGE
    assert ".zip" not in FCC_BDC.url_template and "{" not in FCC_BDC.url_template


# --- M30: a paged query is asked again when the network drops it -------------


class _Answer:
    def __init__(self, status: int, body: object) -> None:
        import httpx

        self.status_code = status
        self._body = body
        self.request = httpx.Request("GET", "https://example.invalid/query")

    def raise_for_status(self) -> None:
        import httpx

        if self.status_code >= 400:
            raise httpx.HTTPStatusError("bad", request=self.request, response=self)  # type: ignore[arg-type]

    def json(self) -> object:
        return self._body


def _serve(monkeypatch: pytest.MonkeyPatch, *answers: object) -> list[int]:
    """`httpx.get` answering in turn: an exception is raised, anything else returned."""
    import httpx

    calls: list[int] = []
    queue = list(answers)

    def fake_get(url: str, **_: object) -> object:
        calls.append(1)
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(httpx, "get", fake_get)
    return calls


def test_a_page_cut_off_mid_body_is_asked_for_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Portland-Vancouver build lost twenty-one minutes of loading to one PAD-US page
    cut off at 8 of 24.7 MB: `peer closed connection without sending complete message
    body`. That is the network, not the service's answer, and the page is asked again."""
    import httpx

    from longrun.core.data.national import get_json

    calls = _serve(
        monkeypatch,
        httpx.RemoteProtocolError("peer closed connection without sending complete message body"),
        _Answer(502, {}),
        _Answer(200, {"features": [1]}),
    )

    assert get_json("https://example.invalid/query", {"f": "geojson"}) == {"features": [1]}
    assert len(calls) == 3


def test_a_service_that_refuses_the_query_is_not_asked_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 4xx is the service's answer - a field it does not have, a bad box - and asking
    again would only repeat it three times."""
    import httpx

    from longrun.core.data.national import get_json

    calls = _serve(monkeypatch, _Answer(400, {}), _Answer(200, {}))

    with pytest.raises(httpx.HTTPStatusError):
        get_json("https://example.invalid/query")
    assert len(calls) == 1


_DOWN = {"error": {"code": 500, "message": "The connection attempt failed.", "details": []}}


def test_an_error_inside_a_200_is_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """How ArcGIS says that it is down, or that a query is wrong. Read as an answer it had no
    features, and a build in that hour put a region with no parks in place of the one it had."""
    from longrun.core.data.national import DOWNLOAD_ATTEMPTS, get_json
    from longrun.core.data.padus import fetch_units
    from longrun.core.models.geometry import BBox

    calls = _serve(monkeypatch, _Answer(200, _DOWN), _Answer(200, {"features": [1]}))
    assert get_json("https://example.invalid/query") == {"features": [1]}
    assert len(calls) == 2, "an outage is asked again"

    refused = {"error": {"code": 400, "message": "Invalid field"}}
    calls = _serve(monkeypatch, _Answer(200, refused), _Answer(200, {"features": []}))
    with pytest.raises(ValueError, match="Invalid field"):
        get_json("https://example.invalid/query")
    assert len(calls) == 1, "and a refusal is not"

    box = BBox(min_lat=37.0, min_lon=-122.0, max_lat=37.1, max_lon=-121.9)
    _serve(monkeypatch, *[_Answer(200, _DOWN)] * DOWNLOAD_ATTEMPTS)
    with pytest.raises(RuntimeError, match="connection attempt failed"):
        fetch_units(box)


def test_a_query_that_never_answers_says_how_many_times_it_was_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from longrun.core.data.national import DOWNLOAD_ATTEMPTS, get_json

    _serve(monkeypatch, *[httpx.ConnectError("refused")] * DOWNLOAD_ATTEMPTS)

    with pytest.raises(RuntimeError, match=f"in {DOWNLOAD_ATTEMPTS} attempts"):
        get_json("https://example.invalid/query")


def test_nhd_is_dated_by_the_file_inside_its_archive(tmp_path: Path) -> None:
    """One S3 key rewritten in place, so `nhd-hu4` alone pinned nothing (scope 6.4)."""
    import zipfile

    from longrun.core.data.national import nhd_vintage

    path = tmp_path / "NHD_H_1805_HU4_GPKG.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(zipfile.ZipInfo("NHD_H_1805_HU4_GPKG.xml", (2026, 1, 1, 0, 0, 0)), "x")
        archive.writestr(zipfile.ZipInfo("NHD_H_1805_HU4_GPKG.gpkg", (2025, 3, 9, 0, 0, 0)), "x")
    assert nhd_vintage(path) == "nhd-hu4@2025-03-09"


def test_overture_releases_are_read_from_the_bucket_listing() -> None:
    """The pinned release was deleted from the bucket within four months of being pinned."""
    from longrun.core.data.overture import releases_in

    listing = (
        "<Prefix>release/</Prefix><Prefix>release/2026-12-16.0/</Prefix>"
        "<Prefix>release/2026-11-18.0/</Prefix><Prefix>release/notes/</Prefix>"
    )
    assert releases_in(listing) == ["2026-11-18.0", "2026-12-16.0"]


def test_a_building_under_a_licence_the_sheet_does_not_credit_is_said() -> None:
    """Scope 14: Overture's licence is checked per theme at ingest."""
    from collections import Counter

    from longrun.core.data.overture import BuildingsLoad
    from longrun.core.export.attribution import licence_for

    usual = BuildingsLoad(3, Counter({"ODbL-1.0": 3})).licence_line()
    assert usual == "overture buildings licence: ODbL-1.0 3"
    esri = BuildingsLoad(3, Counter({"ODbL-1.0": 2, "CC-BY-4.0": 1})).licence_line()
    assert "NOT COVERED" not in esri
    assert "Esri Community Maps" in licence_for("overture").line()  # type: ignore[union-attr]
    # A public-domain footprint, of which Portland has 121,086, asks for no credit. It is counted.
    free = Counter({"ODbL-1.0": 3, "LicenseRef-Public-Domain-US": 1})
    line = BuildingsLoad(3, free).licence_line()
    assert line.endswith("ODbL-1.0 3, LicenseRef-Public-Domain-US 1")
    odd = BuildingsLoad(3, Counter({"ODbL-1.0": 2, "CC-BY-SA-4.0": 1})).licence_line()
    assert odd.endswith("NOT COVERED by the sheet's credit: CC-BY-SA-4.0")
