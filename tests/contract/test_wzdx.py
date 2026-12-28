"""WZDx adapters against recorded responses (scope 7.10, 11).

**The `contract` marker's first users.** It has existed since M0 and selected nothing: all
eight files in this directory are `network`-marked and deselected by the gate, so "adapter
contract tests" has meant "tests that do not run in CI". These run in CI, off committed
payloads, which is what `tests/contract/README.md` describes.

The cassettes are real responses, trimmed to a handful of features each, and they are
committed because all three feeds are CC0 - ADR 0006's rule that a non-redistributable
source cannot back a golden or a cassette is what decided which feeds this project uses at
all.

The README names the cases that matter: *"including the failure cases (feed down, schema
drift, empty result) - those are the ones that decide whether the coverage manifest tells
the truth."* Each has a test here. The live-network check is separate and `network`-marked.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from longrun.adapters.base import AdapterContext
from longrun.adapters.wzdx import kdot, maricopa, modot
from longrun.adapters.wzdx.client import fetch_feed, lapsed, wzdx_args
from longrun.adapters.wzdx.feed import (
    _without,
    feed_publisher,
    feed_version,
    parse_timestamp,
    parse_wzdx,
)
from longrun.core.data.cache import SqliteCache, args_hash
from longrun.core.models.context import Budget

pytestmark = pytest.mark.contract

CASSETTES = Path(__file__).parent / "cassettes"
DAY = date(2026, 9, 15)

#: Version, publisher and adapter, as recorded. Pinned so a re-record that quietly changed
#: publisher is visible rather than absorbed.
FEEDS = [
    ("kdot", "4.0", kdot.CLOSURES),
    ("modot", "4.1", modot.CLOSURES),
    ("maricopa", "4.2", maricopa.CLOSURES),
]


def _payload(short: str) -> dict[str, Any]:
    return json.loads((CASSETTES / f"wzdx_{short}.json").read_text(encoding="utf-8"))


def _ctx(cache: Any) -> AdapterContext:
    return AdapterContext(cache=cache, budget=Budget(), offline=True)


# --- the recorded payloads --------------------------------------------------


@pytest.mark.parametrize(("short", "version", "adapter"), FEEDS, ids=[f[0] for f in FEEDS])
def test_each_feed_parses_at_its_own_spec_version(short: str, version: str, adapter: Any) -> None:
    """One parser, three spec versions. This is the claim `feed.py` exists to make good."""
    payload = _payload(short)
    assert feed_version(payload) == version
    features = parse_wzdx(payload)
    assert features, f"{short} parsed to nothing"
    assert all(f.tier == 1 for f in features)
    assert all(f.kind == "closures" for f in features)


def test_a_description_that_begins_with_the_roads_does_not_say_them_twice() -> None:
    """Arizona's do: "MILL AVE and UNIVERSITY DR - MILL AVE and UNIVERSITY DR - road work"."""
    assert _without("MILL AVE and 7TH ST", "MILL AVE and 7TH ST - road work") == "road work"
    assert _without("MILL AVE", "MILL AVE is restricted") == "MILL AVE is restricted"


def test_the_four_zero_feed_uses_the_old_envelope_key() -> None:
    """The bug this caught. 4.1 renamed `road_event_feed_info` to `feed_info`; Kansas still
    publishes the old one, so a reader that knew only the new name declared a live
    480-feature feed to have no envelope and reported a whole state unavailable."""
    payload = _payload("kdot")
    assert "feed_info" not in payload
    assert "road_event_feed_info" in payload
    assert feed_version(payload) == "4.0"
    assert feed_publisher(payload) == "KDOTCastleRock"


def test_core_details_is_nested_at_every_version_this_project_reads() -> None:
    """Written to demonstrate that 4.0 flattens what 4.1 nests, and it demonstrated the
    opposite: `core_details` was introduced in 4.0, so Kansas nests exactly like Missouri.

    Kept as the record of that, because `_detail`'s two-place lookup now reads as defensive
    rather than as the reason one parser covers three versions - and a comment claiming a
    structural difference that does not exist would send the next reader looking for it.
    """
    for short, _, _ in FEEDS:
        properties = _payload(short)["features"][0]["properties"]
        assert "core_details" in properties, f"{short} flattens after all - update _detail"
        assert "road_names" in properties["core_details"]
    assert parse_wzdx(_payload("kdot"))[0].detail, "the description did not survive"


@pytest.mark.parametrize("short", ["kdot", "modot"], ids=["kdot", "modot"])
def test_a_fully_closed_road_is_categorised_so_gate_one_can_see_it(short: str) -> None:
    """ADR 0013 gate 1 reads `Feature.category`, so `all-lanes-closed` has to arrive there
    intact or no closure can ever hard-flag."""
    from longrun.core.scorers.closures import blocks_pedestrians

    features = parse_wzdx(_payload(short))
    closed = [f for f in features if f.category == "all-lanes-closed"]
    assert closed, f"{short}'s cassette carries no fully-closed record to test with"
    assert all(blocks_pedestrians(f) for f in closed)


@pytest.mark.parametrize("short", ["kdot", "modot"], ids=["kdot", "modot"])
def test_a_partly_closed_road_does_not_block_pedestrians(short: str) -> None:
    """Most of every feed. Treating these as impassable would flag nearly every route,
    which is indistinguishable from flagging none."""
    from longrun.core.scorers.closures import blocks_pedestrians

    partial = [f for f in parse_wzdx(_payload(short)) if f.category == "some-lanes-closed"]
    assert partial, f"{short}'s cassette carries no partly-closed record"
    assert not any(blocks_pedestrians(f) for f in partial)


def test_maricopa_declines_to_state_impact_and_that_is_reported_not_guessed() -> None:
    """A finding about the publisher, not the parser. MCDOT publishes
    `vehicle_impact: "unknown"` on every one of its ~2,626 features, so no Phoenix work zone
    clears gate 1 *on that field*.

    The qualifier is load-bearing and this test originally lacked it. Against the whole live
    feed, 11 MCDOT work zones do clear gate 1 - `blocks_pedestrians` falls back to the
    description when the impact field says nothing, and a handful of MCDOT descriptions name
    a sidewalk closure. Asserting "none of them ever" on a nine-feature cassette would have
    frozen a claim the full feed contradicts.

    What is actually pinned here: an uninformative impact must not *become* the category.
    """
    payload = _payload("maricopa")
    impacts = {(f["properties"] or {}).get("vehicle_impact") for f in payload["features"]}
    assert impacts == {"unknown"}
    features = parse_wzdx(payload)
    assert all(f.category == "work-zone" for f in features), (
        "an uninformative impact must fall back to the event type, not become the category "
        "'unknown' - which reads like a classification rather than a refusal"
    )


def test_every_parsed_feature_carries_prose_a_reader_can_act_on() -> None:
    """The flag detail, and the only signal left where `vehicle_impact` says nothing."""
    for short, _, _ in FEEDS:
        features = parse_wzdx(_payload(short))
        assert all(f.detail for f in features), f"{short} lost its descriptions"


def test_timestamps_survive_every_format_the_feeds_use() -> None:
    """Maricopa emits seven fractional digits with a numeric offset; others use `Z`."""
    assert parse_timestamp("2024-10-22T06:59:00.0000000-07:00") is not None
    assert parse_timestamp("2026-09-15T12:00:00Z") is not None
    assert parse_timestamp("2026-09-15T12:00:00+00:00") is not None
    assert parse_timestamp("") is None
    assert parse_timestamp("not a date") is None
    assert parse_timestamp(None) is None


def test_every_parsed_record_keeps_its_publisher_id() -> None:
    """`Feature.ref` traces a flag back to its row. WZDx requires an `id` on every feature."""
    for short in ("kdot", "modot", "maricopa"):
        features = parse_wzdx(_payload(short))
        assert features and all(f.ref for f in features), short


def test_a_parsed_time_is_naive_utc_so_two_feeds_share_one_clock() -> None:
    """ADR 0046. Naive, because comparing an aware datetime against a naive one raises;
    UTC, because Maricopa publishes `-07:00` and Missouri publishes `Z`, and stripping both
    offsets put two clocks in one list. 06:59 at -07:00 is 13:59 UTC."""
    parsed = parse_timestamp("2024-10-22T06:59:00.0000000-07:00")
    assert parsed == datetime(2024, 10, 22, 13, 59)
    assert parsed is not None and parsed.tzinfo is None
    assert parse_timestamp("2026-09-15T12:00:00Z") == datetime(2026, 9, 15, 12, 0)


# --- the failure cases the README names -------------------------------------


READ = datetime(2026, 9, 11, 1)


def _lapsed(payload: dict[str, Any], places: dict[str, tuple[str, ...]], at: datetime) -> Any:
    return lapsed(payload["feed_info"], places, at)


def test_a_publisher_that_stopped_sending_to_a_shared_feed_is_seen_to_have() -> None:
    """Maricopa's envelope is dated the day it is read, whoever has stopped. As recorded on
    2026-09-11, Peoria had last sent anything on 2025-12-23 and Tempe on 2024-09-18."""
    payload = _payload("maricopa")
    ten = {each["data_source_id"]: each for each in payload["feed_info"]["data_sources"]}
    places = {f"tiger:place:{i:07d}": (name,) for i, name in enumerate(sorted(ten))}
    names = {place: name for place, (name,) in places.items()}
    out = {names[place]: why for place, why in _lapsed(payload, places, READ).items()}
    assert out == {
        "Peoria": "they were last sent on 2025-12-23",
        "Tempe": "they were last sent on 2024-09-18",
    }
    # A feed frozen whole is dated by when it was read, and then everybody has lapsed.
    assert len(_lapsed(payload, places, datetime(2026, 12, 25))) == len(ten)
    # One it no longer lists has gone.
    payload["feed_info"]["data_sources"].remove(ten["Phoenix"])
    assert _lapsed(payload, {"tiger:place:0455000": ("Phoenix",)}, READ) == {
        "tiger:place:0455000": "they are no longer sent to this feed as Phoenix"
    }


@pytest.mark.parametrize(
    ("given", "why"),
    [
        (None, "the feed says nowhere when they were last sent"),
        ("", "the feed says nowhere when they were last sent"),
        (
            "12/24/2024",
            "the feed says in a way nobody can read (12/24/2024) when they were last sent",
        ),
        ("2030-01-01T00:00:00Z", "they were last sent on 2030-01-01"),
        ("2026-09-12T00:59:00Z", None),
        ("2026-08-28T01:00:00Z", None),
        ("2026-08-28T00:59:59Z", "they were last sent on 2026-08-28"),
    ],
)
def test_only_a_recent_date_says_that_a_publisher_is_still_sending(
    given: str | None, why: str | None
) -> None:
    payload = _payload("maricopa")
    for each in payload["feed_info"]["data_sources"]:
        if each["data_source_id"] == "Phoenix":
            each["update_date"] = given
    found = _lapsed(payload, {"tiger:place:0455000": ("Phoenix",)}, READ)
    assert found.get("tiger:place:0455000") == why


def _put(cache: SqliteCache, short: str, payload: dict[str, Any]) -> None:
    key = args_hash(wzdx_args(f"wzdx.{short}", DAY))
    cache.put(f"adapter.wzdx.{short}", key, str(DAY), payload)


def test_the_adapter_holds_each_publisher_to_when_the_feed_was_read() -> None:
    with SqliteCache() as cache:
        _put(cache, "maricopa", _payload("maricopa"))
        found = maricopa.CLOSURES.fetch(None, DAY, _ctx(cache))
    # Stored now and recorded in September, so all of it is old.
    assert found.answered and set(found.lapsed) == set(maricopa.CLOSURES.covers.sources)


def test_a_whole_feed_is_held_to_its_own_date_and_a_states_sources_are_not() -> None:
    """Washington's two sources are dated 2022 and 2025, over records changed this month."""
    now = datetime.now(UTC)
    payload = _payload("kdot")
    info = payload["road_event_feed_info"]
    info["data_sources"][0]["update_date"] = "2022-06-14T00:00:00Z"
    with SqliteCache() as cache:
        info["update_date"] = f"{now - timedelta(days=13):%Y-%m-%dT%H:%M:%SZ}"
        _put(cache, "kdot", payload)
        live = kdot.CLOSURES.fetch(None, DAY, _ctx(cache))
        info["update_date"] = "2026-09-11T00:49:59Z"
        _put(cache, "kdot", payload)
        old = kdot.CLOSURES.fetch(None, DAY, _ctx(cache))
    assert (live.stopped, live.lapsed) == (None, {})
    assert old.stopped == "it was last updated on 2026-09-11"
    assert old.answered and old.features, "what it has is still shown"


def test_a_feed_replayed_for_want_of_a_key_is_held_to_its_date_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from longrun.adapters.wzdx import ildot

    monkeypatch.delenv(ildot.CLOSURES.key.env_var, raising=False)
    payload = json.loads((CASSETTES / "cwz_ildot.json").read_text(encoding="utf-8"))
    with SqliteCache() as cache:
        _put(cache, "ildot", payload)
        found = ildot.CLOSURES.fetch(None, DAY, _ctx(cache))
    assert found.answered and found.stopped == "it was last updated on 2026-10-28"


def test_an_empty_result_is_an_answer_not_a_failure() -> None:
    """A feed read with nothing in it is evidence. The registry turns this into
    `checked=True` with no features, which is what lets check 6 pass honestly."""
    with SqliteCache() as cache:
        cache.put(
            "adapter.wzdx.modot",
            args_hash(wzdx_args("wzdx.modot", DAY)),
            DAY.isoformat(),
            {"feed_info": {"version": "4.1"}, "type": "FeatureCollection", "features": []},
        )
        result = fetch_feed(modot.URL, "wzdx.modot", DAY, _ctx(cache))
    assert result.answered and result.features == []
    assert result.vintage == "wzdx-4.1"


def test_schema_drift_drops_the_broken_records_and_keeps_the_rest() -> None:
    """A publisher mid-upgrade must not cost a route every closure in the state."""
    payload = {
        "feed_info": {"version": "4.2"},
        "type": "FeatureCollection",
        "features": [
            {"properties": {"core_details": {"event_type": "work-zone"}}},  # no geometry
            "not a feature at all",
            {"geometry": {"type": "Point", "coordinates": [-94.6, 39.1]}},  # no properties
            {
                "geometry": {"type": "Point", "coordinates": [-94.6, 39.1]},
                "properties": {"vehicle_impact": "all-lanes-closed"},
            },
        ],
    }
    features = parse_wzdx(payload)
    assert len(features) == 1 and features[0].category == "all-lanes-closed"


def test_an_end_before_its_start_is_dropped_rather_than_raised() -> None:
    """`Feature` rejects it, and feeds do publish them."""
    payload = {
        "feed_info": {"version": "4.2"},
        "features": [
            {
                "geometry": {"type": "Point", "coordinates": [-94.6, 39.1]},
                "properties": {
                    "start_date": "2026-09-20T00:00:00Z",
                    "end_date": "2026-09-10T00:00:00Z",
                },
            }
        ],
    }
    assert parse_wzdx(payload) == []


def test_a_feed_that_is_down_becomes_a_reason() -> None:
    """Offline with nothing recorded is the cassette-miss path, which is also what a dead
    feed looks like from the scorer's side: a reason, never an exception."""
    with SqliteCache(offline=True) as cache:
        result = fetch_feed(modot.URL, "wzdx.modot", DAY, _ctx(cache))
    assert not result.answered
    assert result.reason == "not in the cassette"
    assert "adapter" not in (result.reason or ""), "a reason must not leak the cache key"


def test_a_two_hundred_carrying_something_that_is_not_wzdx_is_not_an_answer() -> None:
    with SqliteCache() as cache:
        cache.put(
            "adapter.wzdx.kdot",
            args_hash(wzdx_args("wzdx.kdot", DAY)),
            DAY.isoformat(),
            {"error": "service unavailable"},
        )
        result = fetch_feed(kdot.URL, "wzdx.kdot", DAY, _ctx(cache))
    assert not result.answered and result.reason


def test_a_cache_hit_costs_no_budget() -> None:
    """Spent inside the producer, as `forecast.py` does, so replaying a cassette is free -
    which is what keeps a golden route inside scope 6.4's three minutes."""
    with SqliteCache() as cache:
        cache.put(
            "adapter.wzdx.kdot",
            args_hash(wzdx_args("wzdx.kdot", DAY)),
            DAY.isoformat(),
            _payload("kdot"),
        )
        ctx = _ctx(cache)
        fetch_feed(kdot.URL, "wzdx.kdot", DAY, ctx)
    assert ctx.budget.api_calls_used == 0


def test_the_cache_key_is_provider_scoped_and_stable() -> None:
    """Two feeds must not share a key, and the hash must not move between machines -
    a cassette recorded on one and replayed on another depends on it."""
    assert wzdx_args("wzdx.modot", DAY) != wzdx_args("wzdx.kdot", DAY)
    assert args_hash(wzdx_args("wzdx.modot", DAY)) == args_hash(
        {"adapter": "wzdx.modot", "day": "2026-09-15"}
    )


def test_the_key_carries_no_coordinates() -> None:
    """The fetch is a whole statewide feed, so a bbox in the key would make two routes in
    one state miss each other's cassette for no reason."""
    assert set(wzdx_args("wzdx.modot", DAY)) == {"adapter", "day"}


# --- the registered adapters ------------------------------------------------


@pytest.mark.parametrize(("short", "version", "adapter"), FEEDS, ids=[f[0] for f in FEEDS])
def test_each_adapter_declares_a_well_formed_jurisdiction(
    short: str, version: str, adapter: Any
) -> None:
    """A typo here is the adapter bug with no symptom: it loads, matches nothing, and every
    jurisdiction reports "no adapter" exactly as it did before."""
    from longrun.adapters.base import valid_jurisdiction_id

    assert adapter.jurisdictions
    assert all(valid_jurisdiction_id(i) for i in adapter.jurisdictions)
    assert adapter.tier == 1 and adapter.kind == "closures"


def test_the_two_kansas_city_adapters_do_not_overlap() -> None:
    """Scope 11 region 4 needs two adapter sets on one route, which only works if each
    answers for its own state and neither claims the other's."""
    assert set(modot.CLOSURES.jurisdictions).isdisjoint(kdot.CLOSURES.jurisdictions)


def test_every_adapter_source_has_a_licence() -> None:
    """Scope 14. The sheet prints `LICENCE NOT RECORDED` otherwise, which is what an unmet
    attribution obligation looks like."""
    from longrun.core.export.attribution import licence_for

    for _, _, adapter in FEEDS:
        assert licence_for(adapter.source) is not None, adapter.source


# --- live, and separate -----------------------------------------------------


def reads(payload: Any) -> bool:
    """Whether a live feed was read: its list is there, and what is in it parsed.

    A state with no work zones today publishes an empty list, and that is an answer. Records
    that parse to nothing are not: they would look exactly like it.
    """
    listed = payload.get("features") if isinstance(payload, dict) else None
    return isinstance(listed, list) and (not listed or bool(parse_wzdx(payload)))


def test_an_empty_feed_is_read_and_an_unreadable_one_is_not() -> None:
    zone = {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [-75.5, 39.1]},
        "properties": {"core_details": {"event_type": "work-zone", "road_names": ["US 13"]}},
    }
    assert reads({"type": "FeatureCollection", "features": []})
    assert reads({"type": "FeatureCollection", "features": [zone]})
    assert not reads({"type": "FeatureCollection", "features": [{"id": "moved to v5"}]})
    assert not reads({"error": "maintenance"})
    assert not reads("<html>")


@pytest.mark.network
@pytest.mark.parametrize(("short", "version", "adapter"), FEEDS, ids=[f[0] for f in FEEDS])
def test_the_live_feed_still_answers_at_the_recorded_version(
    short: str, version: str, adapter: Any
) -> None:
    """What the cassettes cannot tell you: whether the feed is still there.

    A version bump is not a failure - it is the thing this test exists to report, since one
    parser covering 4.0 through 4.2 is a claim with a shelf life.
    """
    import httpx

    try:
        response = httpx.get(_url(short), timeout=30.0, follow_redirects=True)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # noqa: BLE001 - an unreachable feed is a skip, not a failure
        pytest.skip(f"{short} unreachable: {exc}")

    assert reads(payload), f"{short} returned a payload that parsed to nothing"
    live = feed_version(payload)
    assert live == version, (
        f"{short} moved from WZDx {version} to {live}; re-record the cassette and check "
        f"`feed._detail` still finds what it needs"
    )


def _url(short: str) -> str:
    return {"kdot": kdot.URL, "modot": modot.URL, "maricopa": maricopa.URL}[short]


def test_a_detour_is_said_to_be_the_way_round_and_of_which_road() -> None:
    """Kansas, 25 December: the detour of a closed bridge has the bridge's own words and a blank
    road, and the sheet said "Closed, Bridge Construction" of the street that was open."""

    def record(id_: str, **core: Any) -> dict[str, Any]:
        said = {"description": "Closed, Bridge Construction", **core}
        shape = {"type": "LineString", "coordinates": [[-94.65, 39.07], [-94.65, 39.08]]}
        return {"id": id_, "geometry": shape, "properties": {"core_details": said}}

    detour: dict[str, Any] = {"event_type": "detour", "road_names": [""]}
    features = [
        record("1", event_type="work-zone", road_names=["US 69"]),
        record("D1", **detour, relationship={"parents": ["1", "2"]}),
        record("D2", **detour),
    ]
    works, named, unnamed = parse_wzdx({"features": features})
    assert works.detail == "US 69 - Closed, Bridge Construction"
    assert named.detail == "Detour round the works on US 69 - Closed, Bridge Construction"
    assert unnamed.detail == "Detour round works - Closed, Bridge Construction"
