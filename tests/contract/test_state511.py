"""Tier 2: the 511 platforms and state DOT feeds that are not WZDx (M20, ADR 0059).

No IBI 511 platform's payload can be committed - none carries a redistribution grant, and
no `state511_` family but Caltrans' is in `test_payload_licences.FAMILIES` - so those
parsers are tested against shape fixtures written from each vendor's documentation (ADR
0055): `tests/contract/shapes/state511_*.json`.

Caltrans is tested against both: the shape fixture, and a recorded District 4 file
(`cassettes/state511_caltrans_d4.json`), committed under Caltrans' conditions of use - the
user's call, 2026-10-29 (ADR 0059).
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from shapely.geometry import box

from longrun.adapters.base import AdapterContext
from longrun.adapters.keys import ApiKey
from longrun.adapters.state511 import AWAITING_KEY, caltrans_lcs, ibi_v2, midrive, nmroads
from longrun.adapters.state511.client import EVENTS_PATH, events_args
from longrun.core.data.cache import SqliteCache, args_hash
from longrun.core.models.context import Budget
from longrun.core.scorers.closures import HARD_FLAG_CONFIDENCE, blocks_pedestrians, is_hard

pytestmark = pytest.mark.contract

SHAPES = Path(__file__).parent / "shapes"
DAY = date(2026, 10, 28)


def _shape(name: str) -> Any:
    return json.loads((SHAPES / name).read_text(encoding="utf-8"))["payload"]


def _by_ref(features: list[Any]) -> dict[str, Any]:
    return {f.ref: f for f in features}


# --- IBI Group's event list ---------------------------------------------------


def test_every_placeable_event_becomes_a_tier_two_closure() -> None:
    features = ibi_v2.parse_events(_shape("state511_ga_events.json"), source_url="x")
    by_ref = _by_ref(features)
    assert set(by_ref) == {"9001", "9002", "9004", "9005", "9006"}
    assert all(f.kind == "closures" and f.tier == 2 for f in features)


def test_an_incident_with_no_planned_end_is_dropped() -> None:
    """A crash nobody has scheduled the end of is no place in a plan for a run."""
    assert "9003" not in _by_ref(ibi_v2.parse_events(_shape("state511_ga_events.json")))


def test_a_drawn_event_is_the_road_and_clears_the_hard_flag_line() -> None:
    event = _by_ref(ibi_v2.parse_events(_shape("state511_ga_events.json")))["9001"]
    assert event.geometry["type"] == "LineString"
    assert event.geometry["coordinates"][0] == pytest.approx([-84.3902, 33.7501])
    assert len(event.geometry["coordinates"]) == 4
    assert event.confidence == ibi_v2.DRAWN_CONFIDENCE >= HARD_FLAG_CONFIDENCE


def test_an_event_placed_by_its_ends_is_a_chord_held_below_the_line() -> None:
    event = _by_ref(ibi_v2.parse_events(_shape("state511_ga_events.json")))["9002"]
    assert event.geometry == {
        "type": "LineString",
        "coordinates": [[-84.4, 33.8], [-84.401, 33.802]],
    }
    assert event.confidence == ibi_v2.UNDRAWN_CONFIDENCE < HARD_FLAG_CONFIDENCE


def test_an_event_with_one_point_is_a_point() -> None:
    event = _by_ref(ibi_v2.parse_events(_shape("state511_ga_events.json")))["9005"]
    assert event.geometry == {"type": "Point", "coordinates": [-84.37, 33.76]}
    assert event.confidence == ibi_v2.UNDRAWN_CONFIDENCE


def test_a_full_closure_is_shut_and_anything_else_is_lanes() -> None:
    by_ref = _by_ref(ibi_v2.parse_events(_shape("state511_ga_events.json")))
    assert by_ref["9002"].category == "road-closure" and blocks_pedestrians(by_ref["9002"])
    assert by_ref["9001"].category == "some-lanes-closed"
    assert not blocks_pedestrians(by_ref["9001"])


def test_unix_seconds_are_naive_utc() -> None:
    """ADR 0046: a feature's window is a naive UTC instant. 1793001600 is 08:00 UTC."""
    event = _by_ref(ibi_v2.parse_events(_shape("state511_ga_events.json")))["9001"]
    assert event.start == datetime(2026, 10, 26, 8, 0)
    assert event.end == datetime(2026, 11, 2, 8, 0)
    assert event.start.tzinfo is None


def test_a_roadwork_with_no_planned_end_is_kept_open_ended() -> None:
    event = _by_ref(ibi_v2.parse_events(_shape("state511_ga_events.json")))["9006"]
    assert event.end is None and event.start is not None


def test_a_recurring_event_is_held_below_the_line_even_when_drawn() -> None:
    """Its window is the campaign - three weeks for a closure that holds 9 PM to 5 AM - and
    the schedule is prose this parser does not read. A daytime run must not be failed by a
    night's closure it never meets."""
    event = _by_ref(ibi_v2.parse_events(_shape("state511_ga_events.json")))["9004"]
    assert event.geometry["type"] == "LineString" and event.category == "road-closure"
    assert event.confidence == ibi_v2.UNDRAWN_CONFIDENCE


def test_only_a_drawn_full_closure_can_fail_a_route() -> None:
    """ADR 0059 in one test: the same full closure, drawn and undrawn, at the same moment
    and lying along the route. Only the drawn one clears ADR 0013's five gates."""
    events = _shape("state511_ga_events.json")
    drawn = copy.deepcopy(next(e for e in events if e["ID"] == 9004))
    drawn["Recurrence"] = drawn["RecurrenceSchedules"] = ""
    undrawn = {**drawn, "ID": 9104, "EncodedPolyline": ""}
    by_ref = _by_ref(ibi_v2.parse_events([drawn, undrawn]))
    when = datetime(2026, 10, 27, 12, 0)
    assert is_hard(by_ref["9004"], parallel=True, when=when)
    assert not is_hard(by_ref["9104"], parallel=True, when=when)


def test_a_polyline_that_will_not_decode_falls_back_to_the_ends() -> None:
    event = {**_shape("state511_ga_events.json")[0], "EncodedPolyline": "cy~lEvmab"}
    (feature,) = ibi_v2.parse_events([event])
    assert feature.geometry["coordinates"] == [[-84.3902, 33.7501], [-84.39001, 33.754]]
    assert feature.confidence == ibi_v2.UNDRAWN_CONFIDENCE


def test_a_bad_record_costs_itself_and_nothing_else() -> None:
    good = _shape("state511_ga_events.json")[0]
    backwards = {**good, "ID": 1, "StartDate": good["PlannedEndDate"], "PlannedEndDate": 1}
    unplaced = {**good, "ID": 2, "EncodedPolyline": "", "Latitude": None, "Longitude": None}
    unplaced["LatitudeSecondary"] = unplaced["LongitudeSecondary"] = None
    features = ibi_v2.parse_events([backwards, unplaced, "not an event", good])
    assert [f.ref for f in features] == ["9001"]


@pytest.mark.parametrize("payload", [None, {}, {"Message": "throttled"}, "[]"])
def test_a_payload_that_is_not_an_event_list_parses_to_nothing(payload: Any) -> None:
    assert ibi_v2.parse_events(payload) == []


# --- one platform, as an adapter ---------------------------------------------

KEY = ApiKey(
    env_var="LONGRUN_TEST511_API_KEY",
    service="a test 511 platform",
    register_at="https://511.example.invalid/developers/doc",
)
PLATFORM = ibi_v2.IbiClosures(
    "state511.test", "https://511.example.invalid", ("tiger:state:13",), "state511_test", KEY
)


def _ctx(cache: Any) -> AdapterContext:
    return AdapterContext(cache=cache, budget=Budget(), offline=True)


def test_a_platform_with_no_key_and_nothing_recorded_says_which_key() -> None:
    with SqliteCache() as cache:
        result = PLATFORM.fetch(None, DAY, _ctx(cache))
    assert result.key_missing and KEY.env_var in (result.reason or "")


def test_a_platform_replays_a_recording_with_no_key() -> None:
    with SqliteCache() as cache:
        cache.put(
            "adapter.state511.test",
            args_hash(events_args("state511.test", DAY)),
            DAY.isoformat(),
            _shape("state511_ga_events.json"),
        )
        ctx = _ctx(cache)
        result = PLATFORM.fetch(None, DAY, ctx)
    assert result.answered and result.vintage == "ibi-v2"
    assert len(result.features) == 5
    assert result.source_url == "https://511.example.invalid/api/v2/get/event"
    assert ctx.budget.api_calls_used == 0


def test_a_platform_is_a_tier_two_adapter_by_source_type() -> None:
    from longrun.adapters.base import Adapter

    assert isinstance(PLATFORM, Adapter)
    assert PLATFORM.tier == 2 and PLATFORM.kind == "closures" and PLATFORM.scope == "feed"


# --- Caltrans' Lane Closure System -------------------------------------------

#: Downtown San Francisco, and downtown Los Angeles.
SAN_FRANCISCO = box(-122.42, 37.77, -122.39, 37.80)
LOS_ANGELES = box(-118.26, 34.04, -118.23, 34.06)


def _lcs() -> dict[str, Any]:
    return _by_ref(caltrans_lcs.parse_lcs(_shape("state511_caltrans_lcs.json"), source_url="x"))


def test_every_closure_that_was_not_cancelled_becomes_a_tier_two_record() -> None:
    by_ref = _lcs()
    assert {ref.split("-")[0] for ref in by_ref} == {
        "INV1",
        "INV2",
        "INV4",
        "INV5",
        "INV6",
        "INV7",
        "INV8",
    }, "INV3 was cancelled (code1022) and is dropped"
    assert all(f.tier == 2 and f.kind == "closures" for f in by_ref.values())
    assert all(f.confidence == caltrans_lcs.CALTRANS_CONFIDENCE for f in by_ref.values())


def test_a_closure_is_placed_by_its_ends_and_never_drawn() -> None:
    """Two points: a chord, or a point where they coincide. Both below the hard-flag line
    (ADR 0059) - a straight line between two ends of a coast road crosses the headland."""
    by_ref = _lcs()
    chord = by_ref["INV1-0001-2026-10-28-21:00:00"]
    assert chord.geometry == {
        "type": "LineString",
        "coordinates": [[-122.41, 37.78], [-122.408, 37.784]],
    }
    ramp = by_ref["INV2-0001-2026-10-29-01:00:00"]
    assert ramp.geometry == {"type": "Point", "coordinates": [-122.4, 37.77]}
    assert caltrans_lcs.CALTRANS_CONFIDENCE < HARD_FLAG_CONFIDENCE


def test_pacific_times_are_naive_utc_read_from_the_epoch() -> None:
    """21:00 PDT on 28 October is 04:00 UTC on the 29th."""
    chord = _lcs()["INV1-0001-2026-10-28-21:00:00"]
    assert (chord.start, chord.end) == (datetime(2026, 10, 29, 4, 0), datetime(2026, 10, 29, 12, 0))


def test_a_time_with_no_epoch_is_read_as_pacific_on_its_own_date() -> None:
    """01:30 on 1 November 2026 happens twice; with no epoch to say which, the first (PDT).
    The end, on the 2nd, is in PST - each time converted at its own date (ADR 0046)."""
    record = _lcs()["INV8-0001-2026-11-01-01:30:00"]
    assert record.start == datetime(2026, 11, 1, 8, 30)
    assert record.end == datetime(2026, 11, 2, 17, 0)


def test_a_closure_picked_up_early_ends_when_it_was_picked_up() -> None:
    record = _lcs()["INV4-0001-2026-10-28-21:00:00"]
    assert record.end == datetime(2026, 10, 29, 10, 0), "picked up at 03:00 PDT, not 05:00"


def test_an_indefinite_closure_has_no_end_rather_than_the_year_2999() -> None:
    record = _lcs()["INV5-0001-2026-10-20-09:00:00"]
    assert record.end is None and record.start == datetime(2026, 10, 20, 16, 0)


def test_closure_types_map_onto_what_the_scorer_reads() -> None:
    by_ref = _lcs()
    assert by_ref["INV1-0001-2026-10-28-21:00:00"].category == "some-lanes-closed"
    assert by_ref["INV2-0001-2026-10-29-01:00:00"].category == "road-closure"
    assert by_ref["INV7-0001-2026-11-02-09:00:00"].category == "one-way-traffic"


def test_a_closed_sidewalk_is_a_closed_sidewalk_and_still_cannot_fail_a_route() -> None:
    """The Lane Type Chart's "Sidewalk" is the footway itself. Reported as shut - and held
    below the line all the same, because a chord cannot say it runs along the route."""
    record = _lcs()["INV6-0001-2026-10-30-22:00:00"]
    assert record.category == "sidewalk-closed" and blocks_pedestrians(record)
    assert not is_hard(record, parallel=True, when=datetime(2026, 10, 31, 6, 0))


def test_the_detail_says_where_and_what_in_the_publishers_words() -> None:
    record = _lcs()["INV1-0001-2026-10-28-21:00:00"]
    assert record.detail == (
        "SR-000 North, Example Ave to Sample St - Pavement Repair; Lane closure; "
        "lanes closed: 1 of 2; Conventional Hwy"
    )


@pytest.mark.parametrize("payload", [None, [], {"data": None}, {"data": ["nope", {}]}])
def test_a_file_that_is_not_a_closure_list_parses_to_nothing(payload: Any) -> None:
    assert caltrans_lcs.parse_lcs(payload) == []


def test_only_the_districts_a_corridor_meets_are_read() -> None:
    assert caltrans_lcs.districts_meeting(SAN_FRANCISCO.bounds) == [4]
    assert caltrans_lcs.districts_meeting(LOS_ANGELES.bounds) == [7]
    assert caltrans_lcs.districts_meeting((-80.0, 25.0, -79.9, 25.1)) == []


def test_every_district_has_a_box_inside_california() -> None:
    assert sorted(caltrans_lcs.DISTRICT_BOXES) == list(range(1, 13))
    for west, south, east, north in caltrans_lcs.DISTRICT_BOXES.values():
        assert -124.5 <= west < east <= -114.1 and 32.5 <= south < north <= 42.1


def _recorded(cache: Any, district: int, payload: Any) -> None:
    cache.put(
        "adapter.state511.caltrans",
        args_hash(caltrans_lcs.lcs_args("state511.caltrans", district, DAY)),
        DAY.isoformat(),
        payload,
    )


def test_caltrans_replays_the_district_a_corridor_meets() -> None:
    with SqliteCache() as cache:
        _recorded(cache, 4, _shape("state511_caltrans_lcs.json"))
        ctx = _ctx(cache)
        result = caltrans_lcs.CLOSURES.fetch(SAN_FRANCISCO, DAY, ctx)
    assert result.answered and result.vintage == "caltrans-lcs"
    assert len(result.features) == 7
    assert result.source_url == caltrans_lcs.URL_TEMPLATE.format(n=4)
    assert ctx.budget.api_calls_used == 0


@respx.mock
def test_a_district_that_is_down_is_a_reason_for_the_whole_corridor() -> None:
    """A corridor across two districts missing one reads exactly like one with fewer
    closures, so the answer is the reason, naming the district."""
    corridor = box(-121.3, 37.0, -121.1, 37.2)  # Districts 4, 5 and 10 meet near here
    assert caltrans_lcs.districts_meeting(corridor.bounds) == [4, 5, 10]
    respx.get(caltrans_lcs.URL_TEMPLATE.format(n=5)).mock(return_value=httpx.Response(503))
    with SqliteCache() as cache:
        _recorded(cache, 4, _shape("state511_caltrans_lcs.json"))
        result = caltrans_lcs.CLOSURES.fetch(corridor, DAY, _ctx(cache))
    assert not result.answered
    assert result.reason == (
        "district 5: FeedRefused: HTTP 503 from cwwp2.dot.ca.gov/data/d5/lcs/lcsStatusD05.json"
    )


def test_no_corridor_is_no_district_to_read() -> None:
    with SqliteCache() as cache:
        result = caltrans_lcs.CLOSURES.fetch(None, DAY, _ctx(cache))
    assert result.reason == caltrans_lcs.NO_DISTRICT_REASON


def test_caltrans_answers_for_california_at_tier_two_with_no_key() -> None:
    from longrun.adapters.base import Adapter, key_of, scope_of
    from longrun.core.export.attribution import licence_for

    adapter = caltrans_lcs.CLOSURES
    assert isinstance(adapter, Adapter)
    assert adapter.jurisdictions == ("tiger:state:06",) and adapter.tier == 2
    assert key_of(adapter) is None
    assert scope_of(adapter) == "polygon", "which files are read depends on the corridor"
    assert licence_for(adapter.source) is not None


def test_caltrans_is_discovered_and_the_bay_area_still_asks_its_own_feed() -> None:
    """Separate claimants climb separate ladders (ADR 0047): 511 SF Bay claims the nine
    counties and Caltrans the state, so a San Francisco route asks both. Measured on
    2026-10-28 they are complements, not substitutes - see `state511/__init__.py`."""
    from longrun.adapters.registry import discover
    from longrun.adapters.wzdx import sfbay

    found, failures = discover()
    assert not failures
    assert "state511.caltrans" in {a.name for a in found}
    assert "tiger:state:06" not in sfbay.CLOSURES.jurisdictions


# --- Caltrans, recorded ------------------------------------------------------

CASSETTES = Path(__file__).parent / "cassettes"


def _recorded_d4() -> Any:
    return json.loads((CASSETTES / "state511_caltrans_d4.json").read_text(encoding="utf-8"))


def test_a_recorded_district_file_parses_in_full_but_for_its_cancellations() -> None:
    """33 records chosen from the live District 4 file on 2026-10-29, verbatim - two of each
    kind the parser treats differently - of which two were cancelled."""
    payload = _recorded_d4()
    cancelled = [
        r for r in payload["data"] if r["lcs"]["closure"]["code1022"]["isCode1022"] == "true"
    ]
    features = caltrans_lcs.parse_lcs(payload, source_url="x")
    assert len(payload["data"]) == 33 and len(cancelled) == 2
    assert len(features) == 31
    assert {f.category for f in features} == {
        "road-closure",
        "some-lanes-closed",
        "sidewalk-closed",
        "one-way-traffic",
        "alternating-lanes",
        "moving",
    }


def test_every_recorded_closure_lies_in_district_four_and_reads_forwards() -> None:
    west, south, east, north = caltrans_lcs.DISTRICT_BOXES[4]
    for feature in caltrans_lcs.parse_lcs(_recorded_d4()):
        points = feature.geometry["coordinates"]
        for lon, lat in points if feature.geometry["type"] == "LineString" else [points]:
            assert west <= lon <= east and south <= lat <= north, feature.ref
        assert feature.start is not None and feature.start.tzinfo is None
        assert feature.end is None or feature.end >= feature.start
        assert feature.confidence == caltrans_lcs.CALTRANS_CONFIDENCE < HARD_FLAG_CONFIDENCE


def test_recorded_epochs_and_pacific_wall_clocks_agree() -> None:
    """Measured on all 25,107 times in the twelve files on 2026-10-28; held here for the
    ones committed, which is what lets the parser read the epoch and trust it."""
    from zoneinfo import ZoneInfo

    zone = ZoneInfo(caltrans_lcs.ZONE)
    for record in _recorded_d4()["data"]:
        stamps = record["lcs"]["closure"]["closureTimestamp"]
        for side in ("Start", "End"):
            day = stamps[f"closure{side}Date"]
            if day.startswith("2999"):
                continue
            local = datetime.fromisoformat(f"{day}T{stamps[f'closure{side}Time']}")
            assert int(local.replace(tzinfo=zone).timestamp()) == int(
                stamps[f"closure{side}Epoch"]
            ), record["lcs"]["index"]


def test_a_recorded_closure_picked_up_early_ends_when_it_was() -> None:
    picked = [
        r for r in _recorded_d4()["data"] if r["lcs"]["closure"]["code1098"]["isCode1098"] == "true"
    ]
    assert picked
    by_ref = _by_ref(caltrans_lcs.parse_lcs({"data": picked}))
    for record in picked:
        ended = record["lcs"]["closure"]["code1098"]["code1098Timestamp"]["code1098Epoch"]
        feature = by_ref[record["lcs"]["index"]]
        assert feature.end is not None
        assert feature.end <= datetime.fromtimestamp(int(ended), UTC).replace(tzinfo=None)


# --- traveller maps read as their own page reads them (Michigan, New Mexico) --


def _midrive_row(**changes: Any) -> dict[str, Any]:
    """Invented values in the layout the construction page's list has."""
    return {
        "route": "EB M-1",
        "description": (
            "EB M-1 from First St to Second St total closure <br/><br/> Detour: Third &amp; "
            'Fourth <a href="/MiDrive/map?constZone=true&lat=42.5&lon=-83.5&zoom=15&id=ETX-1"'
            'target="_blank">Go to</a>'
        ),
        "type": "unknown",
        "startDate": "<span class='data-table-hidden-date'>20261116</span>11/16/2026",
        "endDate": "<span class='data-table-hidden-date'>20270115</span>01/15/2027",
        "county": "Wayne",
    } | changes


def test_a_mi_drive_row_becomes_a_dated_closure_at_its_link() -> None:
    (feature,) = midrive.parse_construction([_midrive_row()], source_url="x")
    assert feature.geometry == {"type": "Point", "coordinates": [-83.5, 42.5]}
    assert feature.detail == (
        "EB M-1 from First St to Second St total closure Detour: Third & Fourth"
    )
    # Whole days in Detroit: midnight to the midnight after the last one, in UTC.
    assert (feature.start, feature.end) == (datetime(2026, 11, 16, 5), datetime(2027, 1, 16, 5))
    assert feature.ref == "ETX-1" and feature.tier == 2
    assert feature.confidence < HARD_FLAG_CONFIDENCE


def test_mi_drives_unknown_is_read_from_its_own_description() -> None:
    total, alternating, lanes = midrive.parse_construction(
        [
            _midrive_row(),
            _midrive_row(description=_midrive_row()["description"].replace("total", "alternating")),
            _midrive_row(type="some-lanes-closed"),
        ]
    )
    assert total.category == "road-closure" and blocks_pedestrians(total)
    assert alternating.category == "unknown" and not blocks_pedestrians(alternating)
    assert lanes.category == "some-lanes-closed"


def test_a_mi_drive_page_that_changed_is_a_reason_and_not_an_empty_state() -> None:
    changed = [_midrive_row(description="EB M-1 total closure, no link")]
    with SqliteCache() as cache, respx.mock:
        respx.get(midrive.URL).mock(return_value=httpx.Response(200, json=changed))
        result = midrive.CLOSURES.fetch(None, DAY, _ctx(cache))
    assert not result.answered and "the page has changed" in (result.reason or "")


def test_a_traveller_map_says_its_closures_are_single_points() -> None:
    """Its line on the sheet said "checked" while a closure 300 m along the road from its
    one coordinate was dropped (ADR 0059)."""
    from longrun.adapters.base import POINTS_NOTE

    with SqliteCache() as cache, respx.mock:
        respx.get(midrive.URL).mock(return_value=httpx.Response(200, json=[_midrive_row()]))
        respx.get(url__startswith=nmroads.URL.partition("?")[0]).mock(
            return_value=httpx.Response(200, json={"events": [_nm_event()]})
        )
        for module in (midrive, nmroads):
            result = module.CLOSURES.fetch(None, DAY, _ctx(cache))
            assert result.features and result.note == POINTS_NOTE


def _nm_event(**changes: Any) -> dict[str, Any]:
    """Invented values in the layout NMRoads' event service has."""
    return {
        "GUID": "g-1",
        "eventType": 5,
        "title": "Closure, NM 1 northbound from mile marker 6 to mile marker 13.",
        "description": "Rock fall.<autodescriptiondelimiter>Detour &amp; delays.",
        "routeNumber": "1",
        "latitude": 4163881.1,
        "longitude": -11800329.6,
        "geometryType": "polyline",
        "enteredDate": "12/22/2026 0:5:9 PM",
        "expirationDate": "12/31/2099 0:0:0 AM",
    } | changes


def test_an_nmroads_closure_is_placed_from_web_mercator_and_has_no_end() -> None:
    (feature,) = nmroads.parse_events({"events": [_nm_event()]}, source_url="x")
    assert feature.geometry["coordinates"] == pytest.approx([-106.0043, 35.0], abs=1e-3)
    assert feature.start == datetime(2026, 12, 22, 19, 5, 9)
    assert feature.end is None, "an expiry the service sets itself is not when the road opens"
    assert feature.category == "road-closure"
    assert (feature.detail or "").endswith("mile marker 13. Rock fall. Detour & delays.")
    assert feature.confidence < HARD_FLAG_CONFIDENCE


def test_an_nmroads_record_already_in_degrees_is_placed_too() -> None:
    event = _nm_event(latitude=35.1, longitude=-106.7, routeNumber="", eventType=9)
    (feature,) = nmroads.parse_events({"events": [event]})
    assert feature.geometry["coordinates"] == [-106.7, 35.1]
    assert "Rock fall" in (feature.detail or ""), "its title names no road"


def test_an_nmroads_crash_and_a_record_outside_the_state_are_dropped() -> None:
    events = [_nm_event(eventType=6), _nm_event(latitude=0.0, longitude=0.0), "not an event"]
    assert nmroads.parse_events({"events": events}) == []


@pytest.mark.parametrize("module", [midrive, nmroads])
def test_a_keyless_traveller_map_is_a_licensed_tier_two_claimant(module: Any) -> None:
    from longrun.adapters.base import Adapter, key_of
    from longrun.adapters.registry import discover
    from longrun.core.export.attribution import licence_for

    adapter = module.CLOSURES
    assert isinstance(adapter, Adapter) and adapter.tier == 2 and key_of(adapter) is None
    assert licence_for(adapter.source) is not None
    assert adapter.name in {a.name for a in discover()[0]}


@pytest.mark.network
@pytest.mark.parametrize("module", [midrive, nmroads])
def test_a_live_traveller_map_still_parses(module: Any) -> None:
    """Neither page documents its list, so this is how a change to one is noticed."""
    with SqliteCache() as cache:
        result = module.CLOSURES.fetch(None, date.today(), _ctx(cache))
    assert result.answered, result.reason
    assert result.features


# --- the survey, as data -----------------------------------------------------


def test_nothing_is_both_waiting_for_a_key_and_adopted() -> None:
    """The day a key arrives, the platform moves from the list to the registry in the same
    commit - or this fails."""
    from longrun.adapters.registry import discover

    found, _ = discover()
    adopted = {a.name for a in found}
    claimed_at_two = {
        claim
        for a in found
        if int(a.tier) == 2 and a.kind == "closures"
        for claim in a.jurisdictions
    }
    for entry in AWAITING_KEY:
        assert entry.name not in adopted, entry.name
        assert f"tiger:state:{entry.statefp}" not in claimed_at_two, entry.name


def test_every_platform_waiting_for_a_key_says_where_to_get_one() -> None:
    names = [entry.name for entry in AWAITING_KEY]
    assert len(names) == len(set(names))
    for entry in AWAITING_KEY:
        assert entry.name.startswith("state511.")
        assert entry.register_at.startswith("https://") and entry.url.startswith("https://")
        assert entry.url.endswith(EVENTS_PATH), "every IBI platform serves the same endpoint"
        assert len(entry.statefp) == 2 and entry.statefp.isdigit()


# --- live --------------------------------------------------------------------


@pytest.mark.network
@pytest.mark.parametrize("entry", AWAITING_KEY, ids=[e.name for e in AWAITING_KEY])
def test_every_platform_waiting_for_a_key_is_still_there_and_still_keyed(entry: Any) -> None:
    """Asked with no key, an IBI platform refuses - 400 with "Invalid Key" on 2026-10-28, or
    403 from Utah to everything. A 200 would mean it opened up, and a 404 that it moved;
    either way the list is wrong."""
    response = httpx.get(entry.url, params={"format": "json"}, timeout=30, follow_redirects=True)
    assert response.status_code in (400, 401, 403), (entry.name, response.status_code)


def _paths(node: Any, prefix: str = "") -> set[str]:
    """Every key path in a document, lists collapsed: `data[].lcs.closure.facility`."""
    if isinstance(node, dict):
        out = set()
        for key, value in node.items():
            out.add(f"{prefix}.{key}".lstrip("."))
            out |= _paths(value, f"{prefix}.{key}".lstrip("."))
        return out
    if isinstance(node, list):
        out = set()
        for item in node:
            out |= _paths(item, f"{prefix}[]")
        return out
    return set()


@pytest.mark.network
def test_a_live_caltrans_file_still_has_every_key_the_shape_fixture_does() -> None:
    """ADR 0055's live half: the fixture was written from documentation, and this is what
    notices the day the file and the documentation part ways. District 9, the smallest."""
    from longrun.adapters.http import get_json

    url = caltrans_lcs.URL_TEMPLATE.format(n=9)
    with SqliteCache() as cache:
        live = get_json(url, AdapterContext(cache=cache, budget=Budget()))
    missing = _paths(_shape("state511_caltrans_lcs.json")) - _paths(live)
    assert not missing, sorted(missing)
    west, south, east, north = caltrans_lcs.DISTRICT_BOXES[9]
    for record in caltrans_lcs.parse_lcs(live):
        points = record.geometry["coordinates"]
        lon, lat = points[0] if record.geometry["type"] == "LineString" else points
        assert west <= lon <= east and south <= lat <= north, record.ref
