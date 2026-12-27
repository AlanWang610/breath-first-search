"""HPMS volumes onto ways (M31): the service's answer read, paged, and matched by geometry.

Coordinates are Kansas City's, so the metric frame `match_section` projects into is the one a
real build uses. A degree of latitude is ~111 km; 0.0001 is ~11 m.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from shapely.geometry import LineString

from longrun.regions import hpms
from longrun.regions.lts import composite_vintage
from longrun.regions.speed_surveys import Candidate

LAT, LON = 39.09, -94.58


def _ns(lon: float, length_deg: float = 0.004) -> LineString:
    """A north-south line at `lon`."""
    return LineString([(lon, LAT), (lon, LAT + length_deg)])


def _ew(lat_offset: float = 0.002) -> LineString:
    """An east-west line crossing the north-south ones."""
    return LineString([(LON - 0.002, LAT + lat_offset), (LON + 0.002, LAT + lat_offset)])


def _section(line: LineString, aadt: float = 12_000, name: str | None = "MAIN ST") -> hpms.Section:
    return hpms.Section(aadt=aadt, line=line, f_system=4, route_id="r1", name=name, year=2025)


def test_a_page_is_read_and_a_section_with_no_volume_is_dropped() -> None:
    page = {
        "features": [
            {
                "properties": {
                    "aadt": 8400,
                    "f_system": 5,
                    "route_id": "7",
                    "route_name": "W 20TH ST",
                    "data_year": 2025,
                },
                "geometry": {"type": "LineString", "coordinates": [[LON, LAT], [LON, LAT + 0.001]]},
            },
            {
                "properties": {"aadt": None},
                "geometry": {"type": "LineString", "coordinates": [[0, 0], [1, 1]]},
            },
            {
                "properties": {"aadt": 0},
                "geometry": {"type": "LineString", "coordinates": [[0, 0], [1, 1]]},
            },
        ]
    }
    [only] = hpms.sections_from_geojson(page)
    assert only.aadt == 8400 and only.f_system == 5 and only.name == "W 20TH ST"
    assert only.year == 2025


def test_a_posted_speed_is_read_where_a_state_gives_one_and_not_from_its_codes() -> None:
    """Scope 5: "posted speed where populated". 999 is the Field Manual's "none posted"."""
    line = {"type": "LineString", "coordinates": [[LON, LAT], [LON, LAT + 0.001]]}
    page = {
        "features": [
            {"properties": {"aadt": 100, "speed_limit": value}, "geometry": line}
            for value in (45, 0, None, 999, "35", 43)
        ]
    }
    found = [s.speed_limit_mph for s in hpms.sections_from_geojson(page)]
    assert found == [45, None, None, None, 35, None]
    assert "speed_limit" in hpms.query_params((0, 0, 1, 1), 0)["outFields"]


def test_the_posted_speed_reaches_the_way_and_the_graph_identity() -> None:
    way = Candidate(way_id=1, tags={"highway": "primary"}, line=_ns(LON))
    [bare] = hpms.match_section(_section(_ns(LON)), [way])
    posted = hpms.Section(aadt=12_000, line=_ns(LON), speed_limit_mph=45)
    [match] = hpms.match_section(posted, [way])
    assert bare.speed_limit_kph is None
    assert match.speed_limit_kph == pytest.approx(72.4)
    assert hpms.vintage_of([match], {"MO": 2025}) != hpms.vintage_of([bare], {"MO": 2025})


def test_a_cached_answer_keeps_its_posted_speed(tmp_path: Path) -> None:
    asked: list[str] = []

    def get(url: str, params: dict[str, str]) -> dict[str, Any]:
        asked.append(url)
        line = {"type": "LineString", "coordinates": [[LON, LAT], [LON, LAT + 0.001]]}
        return {"features": [{"properties": {"aadt": 9, "speed_limit": 30}, "geometry": line}]}

    for _ in range(2):
        [only] = hpms.cached_sections("MO", 2025, (0, 0, 1, 1), root=tmp_path, get=get)
        assert only.speed_limit_mph == 30
    assert len(asked) == 1


def test_a_cache_write_that_dies_leaves_nothing_to_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = Path.write_text

    def dies(self: Path, data: str, **kwargs: Any) -> int:
        whole(self, data[: len(data) // 2], **kwargs)
        raise OSError("the disk filled")

    def get(url: str, params: dict[str, str]) -> dict[str, Any]:
        return {"features": []}

    monkeypatch.setattr(Path, "write_text", dies)
    with pytest.raises(OSError, match="the disk filled"):
        hpms.cached_sections("MO", 2025, (0, 0, 1, 1), root=tmp_path, get=get)
    monkeypatch.undo()
    assert hpms.cached_sections("MO", 2025, (0, 0, 1, 1), root=tmp_path, get=get) == []


def test_the_newest_year_answering_without_a_token_is_used() -> None:
    def probe(url: str) -> dict[str, Any]:
        if "_2025/" in url:
            return {"error": {"code": 499, "message": "Token Required"}}
        return {"type": "Feature Layer"}

    assert hpms.newest_year("MO", probe) == 2024


def test_no_year_answering_is_none() -> None:
    assert hpms.newest_year("MO", lambda url: {"error": {"code": 404}}) is None


def test_an_outage_is_not_a_year_that_is_missing() -> None:
    """On 2026-12-27 every service answered this, inside a 200."""
    down = {"error": {"code": 500, "message": "The connection attempt failed.", "details": []}}

    def probe(url: str) -> dict[str, Any]:
        return down if "_2025/" in url else {"type": "Feature Layer"}

    with pytest.raises(ValueError, match="connection attempt failed"):
        hpms.newest_year("MO", probe)


def test_sections_are_fetched_page_by_page_until_a_short_page() -> None:
    offsets: list[str] = []

    def feature(i: int) -> dict[str, Any]:
        return {
            "properties": {"aadt": 1000 + i},
            "geometry": {"type": "LineString", "coordinates": [[LON, LAT], [LON, LAT + 0.001]]},
        }

    def get(url: str, params: dict[str, str]) -> dict[str, Any]:
        offsets.append(params["resultOffset"])
        start = int(params["resultOffset"])
        count = min(hpms.PAGE, 2500 - start)
        return {"features": [feature(i) for i in range(count)]}

    found = hpms.fetch_sections("MO", 2025, (-94.8, 38.9, -94.4, 39.2), get)
    assert len(found) == 2500
    assert offsets == ["0", "2000"]


def test_a_service_error_is_raised_not_read_as_no_sections() -> None:
    with pytest.raises(ValueError, match="Token Required"):
        hpms.fetch_sections(
            "MO", 2025, (0, 0, 1, 1), lambda url, params: {"error": "Token Required"}
        )


def test_the_way_under_a_section_matches_and_the_cross_street_does_not() -> None:
    section = _section(_ns(LON))
    candidates = [
        Candidate(
            way_id=1, tags={"highway": "primary", "name": "Main Street"}, line=_ns(LON + 0.00005)
        ),
        Candidate(way_id=2, tags={"highway": "residential", "name": "Elm St"}, line=_ew()),
        Candidate(way_id=3, tags={"highway": "primary", "name": "Oak St"}, line=_ns(LON + 0.001)),
    ]
    matches = hpms.match_section(section, candidates)
    assert [m.way_id for m in matches] == [1]
    assert matches[0].name_matched and matches[0].aadt == 12_000


def test_a_name_that_differs_does_not_refuse_a_match_unlike_a_survey() -> None:
    """HPMS writes `US-71` where OSM writes `ref=US 71`: a name gate would refuse arterials."""
    section = _section(_ns(LON), name="US-71")
    candidates = [Candidate(way_id=1, tags={"highway": "trunk", "ref": "US 71 Hwy"}, line=_ns(LON))]
    [match] = hpms.match_section(section, candidates)
    assert not match.name_matched


def test_conflicts_go_to_the_longest_overlap_then_a_name_then_the_higher_volume() -> None:
    def m(way: int, aadt: float, overlap: float, named: bool) -> hpms.VolumeMatch:
        return hpms.VolumeMatch(way, aadt, 4, "r", 2025, overlap, 1.0, 1.0, named)

    rows = hpms.resolve_conflicts(
        [
            m(1, 9_000, 200, False),
            m(1, 4_000, 300, False),
            m(2, 5_000, 100, False),
            m(2, 6_000, 100, False),
            m(3, 9_000, 50, False),
            m(3, 2_000, 50, True),
        ]
    )
    assert {r.way_id: r.aadt for r in rows} == {1: 4_000, 2: 6_000, 3: 2_000}


def test_r2s_match_rate_is_the_share_of_measured_ways() -> None:
    report = hpms.HpmsReport(sections=10, matched=7, measured=8, measured_matched=6)
    assert report.match_rate == 0.75
    assert "R2 match rate 75% of 8" in report.summary()
    assert hpms.HpmsReport().match_rate is None


def test_a_conflated_volume_is_part_of_the_graph_identity() -> None:
    assert composite_vintage("2026-12-17", 1) == "2026-12-17+lts1"
    assert (
        composite_vintage("2026-12-17", 1, None, "KS2025.MO2025")
        == "2026-12-17+lts1+aadtKS2025.MO2025"
    )


def _volume(way: int, aadt: float) -> hpms.VolumeMatch:
    return hpms.VolumeMatch(way, aadt, 4, "r", 2025, 100.0, 1.0, 1.0, False)


def test_the_vintage_moves_with_the_volumes_and_not_only_with_the_year() -> None:
    """Codex on #31: `KS2025.MO2025` alone stayed put while the volumes under it changed, so
    a route cached on the old graph was served as one drawn on the new."""
    years = {"MO": 2025, "KS": 2025}
    rows = [_volume(1, 9_000), _volume(2, 4_000)]
    vintage = hpms.vintage_of(rows, years)

    assert vintage is not None and vintage.startswith("KS2025.MO2025.")
    assert vintage == hpms.vintage_of(rows[::-1], years), "an unchanged rebuild keeps its routes"
    assert vintage != hpms.vintage_of([_volume(1, 9_100), _volume(2, 4_000)], years)
    assert vintage != hpms.vintage_of(rows[:1], years)
    assert vintage != hpms.vintage_of(rows, {"MO": 2025, "KS": 2024})


def test_no_volume_merged_is_no_vintage() -> None:
    assert hpms.vintage_of([], {"KS": 2025}) is None


def test_every_state_and_dc_has_a_service_code() -> None:
    assert len(hpms.USPS) == 52
    assert hpms.USPS["29"] == "MO" and hpms.USPS["20"] == "KS" and hpms.USPS["11"] == "DC"


# --- whose posted speeds are believed (ADR 0088) --------------------------------


def _posted(
    n: int, state: str, mph: float, sign: float | None, *, f_system: int | None = 4, first: int = 0
) -> list[hpms.VolumeMatch]:
    """`n` ways of one state, posted at `mph` by HPMS and signed at `sign` in OSM."""
    line = LineString([(LON, LAT), (LON, LAT + 0.004)])
    tags = {"highway": "secondary"} | ({} if sign is None else {"maxspeed": f"{sign:g} mph"})
    section = hpms.Section(aadt=9_000, line=line, f_system=f_system, speed_limit_mph=mph)
    [match] = hpms.match_section(section, [Candidate(way_id=1, tags=tags, line=line)])
    return [replace(match, way_id=first + i, state=state) for i in range(n)]


def test_a_state_whose_speeds_are_not_the_signs_gives_none_off_the_interstates() -> None:
    """Missouri: a residential street in Kansas City was read at 70 mph, and scored LTS 4."""
    rows = [
        *_posted(60, "MO", 65, 35),
        *_posted(40, "MO", 35, 35, first=100),
        *_posted(5, "MO", 70, None, first=200),
        *_posted(5, "MO", 65, 65, f_system=1, first=300),
        *_posted(60, "KS", 40, 40, first=400),
    ]
    kept, checks = hpms.believed_speeds(rows)

    by_id = {r.way_id: r for r in kept}
    assert all(by_id[i].speed_limit_kph is None for i in (0, 100, 200))
    assert by_id[300].speed_limit_kph == pytest.approx(104.6), "an interstate keeps its own"
    assert by_id[400].speed_limit_kph == pytest.approx(64.4), "and so does the next state"
    assert [r.aadt for r in kept] == [r.aadt for r in rows], "volumes are another field"

    kansas, missouri = checks
    assert kansas.refused is None
    assert (missouri.posted, missouri.compared, missouri.apart) == (105, 100, 60)
    assert "MO not taken off the interstates: 60 of the 100 way(s)" in str(missouri.refused)
    assert hpms.vintage_of(kept, {"MO": 2025}) != hpms.vintage_of(rows, {"MO": 2025})


def test_a_wrong_match_here_and_there_does_not_cost_a_state_its_speeds() -> None:
    """Fifteen miles an hour is apart, whatever rounding to km/h does to it; ten is not."""
    fine = [*_posted(80, "OR", 45, 35), *_posted(20, "OR", 50, 35, first=100)]
    kept, [check] = hpms.believed_speeds(fine)
    assert (check.apart, check.refused) == (20, None) and kept == fine

    _, [check] = hpms.believed_speeds([*fine, *_posted(1, "OR", 20, 35, first=200)])
    assert check.apart == 21 and check.refused


@pytest.mark.parametrize(("signed", "taken"), [(49, False), (50, True)])
def test_speeds_nothing_can_be_held_against_are_not_taken(signed: int, taken: bool) -> None:
    """The Ozarks have nine of Missouri's, and not one of those roads has a sign in OSM."""
    rows = [*_posted(signed, "MO", 40, 40), *_posted(9, "MO", 40, None, first=100)]
    kept, [check] = hpms.believed_speeds(rows)
    assert (check.refused is None) is taken
    assert (kept[-1].speed_limit_kph is not None) is taken
    assert hpms.believed_speeds(_posted(3, "MO", 65, 65, f_system=1))[1] == []
