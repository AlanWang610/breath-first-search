"""Adapters for sources this install has no key for (scope 7.10, 12; ADR 0006, ADR 0012).

Every tier-2 and tier-3 source this project can reach needs a free key tied to an email
address. Writing them anyway is the settled pattern here, twice over: ADR 0012 kept the HPMS
seam because *"the measurement is not abandoned, it is blocked on a key"*, and ADR 0006
chose Open-Meteo over AirNow because *"a scorer that can only ever say 'not checked' is
honest and useless"* - while insisting the substitution be said out loud on every plan.

So what is tested here is mostly the shape of a refusal. A keyless adapter must **name the
key**, never raise, never claim tier, and never be mistaken for a jurisdiction that had
nothing to report. The suite runs with `LONGRUN_*` cleared by `conftest`, so the no-key path
is the one CI exercises by construction.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from shapely.geometry import box

from longrun.adapters.base import AdapterContext
from longrun.adapters.keys import ALL_KEYS, IDOT, MASSDOT, NPS, ORDOT, SF_BAY_511
from longrun.adapters.portals import nps as nps_portal
from longrun.adapters.wzdx import azdot, ildot, massdot, ordot, sfbay
from longrun.adapters.wzdx import nps as nps_roads
from longrun.core.data.cache import SqliteCache, args_hash
from longrun.core.models.context import Budget

pytestmark = pytest.mark.contract

DAY = date(2026, 9, 15)
CASSETTES = Path(__file__).parent / "cassettes"

#: Adapters that genuinely need a credential. Arizona used to be here and is not: its WZDx
#: endpoint answers unauthenticated, which calling it settled and reading the documentation
#: did not.
KEYED = [
    ("sfbay", sfbay.CLOSURES, SF_BAY_511),
    ("massdot", massdot.CLOSURES, MASSDOT),
    ("ordot", ordot.CLOSURES, ORDOT),
    ("ildot", ildot.CLOSURES, IDOT),
    ("nps_roads", nps_roads.CLOSURES, NPS),
    ("nps", nps_portal.TRAIL_STATUS, NPS),
    ("nps_hours", nps_portal.ACCESS_HOURS, NPS),
]

#: The corridor a live check asks with, where an adapter needs one: the NPS adapters ask per
#: park, and a corridor that meets none is a reason, not an answer (M18).
LIVE_CORRIDORS: dict[str, Any] = {
    "nps": box(-91.6, 37.0, -91.2, 37.3),
    "nps_hours": box(-91.6, 37.0, -91.2, 37.3),
}


def _ctx(cache: Any) -> AdapterContext:
    return AdapterContext(cache=cache, budget=Budget(), offline=True)


# --- the refusal ------------------------------------------------------------


@pytest.mark.parametrize(("short", "adapter", "key"), KEYED, ids=[k[0] for k in KEYED])
def test_a_missing_key_is_a_reason_not_an_exception(short: str, adapter: Any, key: Any) -> None:
    with SqliteCache() as cache:
        result = adapter.fetch(None, DAY, _ctx(cache))
    assert not result.answered
    assert result.reason is not None


@pytest.mark.parametrize(("short", "adapter", "key"), KEYED, ids=[k[0] for k in KEYED])
def test_the_reason_names_the_key_and_where_to_get_it(short: str, adapter: Any, key: Any) -> None:
    """ "closures unavailable" tells a reader nothing they can act on. The env var and the
    registration URL together tell them exactly what to do, and a key dropped into `.env`
    later costs no code change."""
    with SqliteCache() as cache:
        reason = adapter.fetch(None, DAY, _ctx(cache)).reason or ""
    assert key.env_var in reason
    assert "http" in reason, "a reader owed a key is owed the URL for it"


@pytest.mark.parametrize(("short", "adapter", "key"), KEYED, ids=[k[0] for k in KEYED])
def test_a_keyless_adapter_spends_no_budget(short: str, adapter: Any, key: Any) -> None:
    """It must not reach the network to discover it cannot authenticate."""
    with SqliteCache() as cache:
        ctx = _ctx(cache)
        adapter.fetch(None, DAY, ctx)
    assert ctx.budget.api_calls_used == 0


def test_a_keyless_jurisdiction_is_never_reported_as_having_nothing(tmp_path: Any) -> None:
    """The failure this milestone exists to prevent, at the registry level: an adapter that
    could not authenticate must reach the manifest as `checked=False`, not as a county with
    no closures."""
    from longrun.adapters.registry import AdapterRegistry
    from longrun.core.models.jurisdiction import Jurisdiction

    san_francisco = Jurisdiction(id="tiger:county:06075", level="county", name="San Francisco")
    with SqliteCache() as cache:
        registry = AdapterRegistry(cache, Budget(), adapters=[sfbay.CLOSURES])
        found = registry.fetch("closures", [san_francisco], None, DAY)
    answer = found.answers[0]
    assert not answer.checked
    assert answer.tier is None, "an adapter that could not authenticate did not answer"
    assert SF_BAY_511.env_var in (answer.reason or "")


# --- keys are read at call time ---------------------------------------------


def test_a_key_is_read_when_it_is_used_not_when_the_module_loads() -> None:
    """A module-level `os.environ[...]` would make the value a property of when the process
    started. `conftest` clears every `LONGRUN_*` var per test precisely so a suite cannot
    pass or fail on somebody's shell."""
    assert SF_BAY_511.value({}) is None
    assert SF_BAY_511.value({SF_BAY_511.env_var: "abc123"}) == "abc123"


def test_a_blank_or_whitespace_key_counts_as_absent() -> None:
    """`.env.example` ships these blank, and a `.env` copied from it has `KEY=` with nothing
    after it. Treating that as a key produces a 401 instead of an honest reason."""
    assert SF_BAY_511.value({SF_BAY_511.env_var: ""}) is None
    assert SF_BAY_511.value({SF_BAY_511.env_var: "   "}) is None


def test_every_declared_key_appears_blank_in_env_example() -> None:
    """A key the code reads and `.env.example` does not mention is one nobody knows to set.
    Blank, because a committed value in a public repository is a leaked credential."""
    text = (Path(__file__).resolve().parents[2] / ".env.example").read_text(encoding="utf-8")
    for key in ALL_KEYS:
        assert key.env_var in text, f"{key.env_var} is read by the code and undocumented"
        line = next(ln for ln in text.splitlines() if ln.startswith(key.env_var))
        value = line.split("=", 1)[1].split("#")[0].strip()
        assert not value, f"{key.env_var} ships with a value: {value!r}"


def test_every_declared_key_names_where_to_register() -> None:
    for key in ALL_KEYS:
        assert key.register_at.startswith("https://")


# --- NPS alerts, which are prose ---------------------------------------------


def test_an_nps_alert_becomes_a_soft_trail_status_feature() -> None:
    """Tier 3 and confidence 0.7: a park's own alerts page is not an LLM reading one, and it
    is not a structured feed either. `MIN_HARD_FLAG_TIER` forbids tier 3 from hard-flagging
    regardless, which is belt and braces on ADR 0013's reasoning about prose."""
    payload = {
        "total": "2",
        "data": [
            {
                "title": "Trail Closure",
                "description": "The river trail is closed for bridge repair.",
                "category": "Closure",
                "url": "https://www.nps.gov/example",
            },
            {
                "title": "Muddy Conditions",
                "description": "Expect mud after recent rain.",
                "category": "Information",
            },
        ],
    }
    features = nps_portal.parse_alerts(payload)
    assert len(features) == 2
    assert all(f.kind == "trail_status" and f.tier == 3 for f in features)
    assert all(f.jurisdiction == "padus:NPS" for f in features)
    assert features[0].detail and "bridge repair" in features[0].detail


def test_an_alert_carries_no_window_rather_than_an_invented_one() -> None:
    """The API publishes `lastIndexedDate` and nothing bounding when an alert applies.
    `None` reads as unbounded, which is right: a standing alert with no stated end is one
    nobody can say has lifted, and inventing a window invents the fact that it expires."""
    features = nps_portal.parse_alerts({"data": [{"title": "Closure", "category": "Closure"}]})
    assert features[0].start is None and features[0].end is None


def test_an_empty_alert_record_is_dropped_not_carried_as_a_blank_flag() -> None:
    payload = {"data": [{"title": "", "description": ""}, "not a record", {"title": "Real"}]}
    assert len(nps_portal.parse_alerts(payload)) == 1


def test_a_payload_that_is_not_an_alert_list_parses_to_nothing() -> None:
    for payload in ({"error": "bad key"}, {"data": "not a list"}, [], None, "html"):
        assert nps_portal.parse_alerts(payload) == []


def test_the_nps_cache_key_is_stable_and_provider_scoped() -> None:
    assert args_hash(nps_portal.nps_args(None, DAY)) == args_hash(
        {"adapter": "portal.nps", "parks": [], "day": "2026-09-15"}
    )
    assert nps_portal.nps_args(["yose"], DAY) != nps_portal.nps_args(["acad"], DAY)


# --- tiers and registration --------------------------------------------------


def test_phoenix_is_asked_of_both_arizona_feeds_because_they_are_peers() -> None:
    """Two tier-1 WZDx feeds with **disjoint `data_sources`**: MCDOT carries county roads,
    AZDOT carries state highways. Neither subsumes the other, so the ladder - which exists to
    stop a jurisdiction paying for a worse *tier* - must not pick between them.

    It nearly did, by sort order. And the accident mattered: MCDOT publishes
    `vehicle_impact: "unknown"` on every one of its features while AZDOT states it properly,
    so whichever name sorted first decided whether an Arizona closure could ever clear
    ADR 0013's gate 1.
    """
    from longrun.adapters.registry import AdapterRegistry
    from longrun.adapters.wzdx import maricopa
    from longrun.core.models.jurisdiction import Jurisdiction

    phoenix = Jurisdiction(
        id="tiger:place:0455000",
        level="place",
        name="Phoenix",
        within=("tiger:county:04013", "tiger:state:04"),
    )
    tucson = Jurisdiction(
        id="tiger:place:0477000",
        level="place",
        name="Tucson",
        within=("tiger:county:04019", "tiger:state:04"),
    )
    with SqliteCache() as cache:
        registry = AdapterRegistry(cache, Budget(), adapters=[maricopa.CLOSURES, azdot.CLOSURES])
        assert sorted(a.name for a in registry.adapters_for("closures", phoenix)) == [
            "wzdx.azdot",
            "wzdx.maricopa",
        ]
        asked = registry.fetch("closures", [phoenix, tucson], None, DAY).answers
    by_id = {a.jurisdiction: a for a in asked}
    assert sorted(a.adapter for a in by_id[phoenix.id].attempts[:2]) == [
        "wzdx.azdot",
        "wzdx.maricopa",
    ]
    # Tucson is outside Maricopa County, so only the statewide feed covers it.
    assert [a.adapter for a in by_id[tucson.id].attempts if a.tier == 1] == ["wzdx.azdot"]


def test_arizona_needs_no_key_at_all() -> None:
    """The correction the whole of this file's Arizona half used to encode the opposite of.

    `LONGRUN_AZ511_API_KEY` sat in `.env.example` for a feed that answers unauthenticated -
    asking a reader to register for nothing, in the one file whose purpose is telling them
    what they must do.
    """
    assert not any("AZ511" in key.env_var for key in ALL_KEYS)
    assert azdot.CLOSURES.tier == 1


def test_every_wzdx_feed_is_tier_one_whether_or_not_it_needs_a_key() -> None:
    """Scope 7.10 assigns the tier by *source type*: "1 WZDx, 2 511 API, 3 open-data portal,
    4 LLM extraction". Two adapters shipped at tier 2 because they needed a credential, which
    confuses a reason a fetch failed with what kind of source it is.

    Not cosmetic. `MIN_HARD_FLAG_TIER` is 2, so the tier decides which sources are permitted
    to fail a route - a mis-tiered WZDx feed is one silently barred from hard-flagging.
    """
    from longrun.adapters.wzdx import kdot, maricopa, modot

    for adapter in (
        modot.CLOSURES,
        kdot.CLOSURES,
        maricopa.CLOSURES,
        azdot.CLOSURES,
        sfbay.CLOSURES,
    ):
        assert adapter.tier == 1, f"{adapter.name} is a WZDx feed and must be tier 1"


def test_the_bay_area_adapter_does_not_answer_for_the_whole_state() -> None:
    """MTC's remit is the region; Caltrans' is the state. Claiming `tiger:state:06` would
    have this adapter answer for San Diego."""
    assert "tiger:state:06" not in sfbay.CLOSURES.jurisdictions
    assert "tiger:county:06075" in sfbay.CLOSURES.jurisdictions
    assert len(sfbay.CLOSURES.jurisdictions) == 9


@pytest.mark.parametrize(("short", "adapter", "key"), KEYED, ids=[k[0] for k in KEYED])
def test_every_keyed_adapter_is_well_formed(short: str, adapter: Any, key: Any) -> None:
    from longrun.adapters.base import Adapter, valid_jurisdiction_id
    from longrun.core.export.attribution import licence_for

    assert isinstance(adapter, Adapter)
    assert all(valid_jurisdiction_id(i) for i in adapter.jurisdictions)
    assert licence_for(adapter.source) is not None, adapter.source


def test_every_registered_adapter_is_discovered_and_licensed() -> None:
    """The whole set, through entry points rather than by import - which is how the plan
    reaches them."""
    from longrun.adapters.registry import discover
    from longrun.core.export.attribution import licence_for

    found, failures = discover()
    assert not failures, failures
    assert {a.name for a in found} >= {
        "wzdx.modot",
        "wzdx.kdot",
        "wzdx.maricopa",
        "wzdx.azdot",
        "wzdx.sfbay",
        "portal.nps",
    }
    assert all(licence_for(a.source) is not None for a in found)


def test_tiers_are_ordered_best_first_after_discovery() -> None:
    """`_plan` relies on it: it takes the first adapter that matches, so the sort is what
    makes "best tier wins" true rather than "whichever entry point loaded first"."""
    from longrun.adapters.registry import discover

    found, _ = discover()
    assert [a.tier for a in found] == sorted(a.tier for a in found)


# --- live, and separate ------------------------------------------------------


@pytest.mark.network
@pytest.mark.parametrize(("short", "adapter", "key"), KEYED, ids=[k[0] for k in KEYED])
def test_the_live_endpoint_answers_when_a_key_is_present(
    short: str, adapter: Any, key: Any
) -> None:
    """Skipped unless the key is set, which for a fresh clone is always. This suite will not
    invent a credential or borrow anybody's - the same refusal `test_forecast_providers`
    makes about the NWS user agent."""
    import os

    if not key.value(dict(os.environ)):
        pytest.skip(f"{key.env_var} is not set")

    from datetime import date as calendar

    corridor = LIVE_CORRIDORS.get(short)
    with SqliteCache() as cache:
        result = adapter.fetch(
            corridor, calendar.today(), AdapterContext(cache=cache, budget=Budget())
        )
    assert result.answered, result.reason


@pytest.mark.network
def test_a_live_test_keeps_the_keys_it_needs(pytestconfig: pytest.Config) -> None:
    """The conftest clears every `LONGRUN_*` variable - except, for a `network` test, the
    keys in `ALL_KEYS`. If it did not, the live check above could never run anywhere."""
    # By its path: `sys.modules["conftest"]` is whichever conftest was imported last.
    root = Path(__file__).parents[1] / "conftest.py"
    conftest: Any = pytestconfig.pluginmanager.get_plugin(str(root))
    assert conftest is not None, "pytest names a conftest by its path"
    assert conftest.live_test_credentials() == {k.env_var for k in ALL_KEYS}


def test_every_key_this_module_defines_is_in_all_keys() -> None:
    """`ALL_KEYS` is a hand-maintained tuple, and every test in this file that keeps a key
    honest iterates it. So a key added without being listed is a key with no contract test
    - blank in `.env.example`, a followable registration URL, none of it checked.

    That is exactly what happened to `MASSDOT`: written, wired, registered as an entry
    point, and invisible to this file until the tuple was updated by hand. The same shape
    as `FORBIDDEN_FROM_CORE` in the layering test, which M5.1 had to extend for `jobs/`
    after the same omission.
    """
    from longrun.adapters import keys as keys_module

    defined = {
        value
        for name, value in vars(keys_module).items()
        if isinstance(value, keys_module.ApiKey) and not name.startswith("_")
    }

    assert defined == set(ALL_KEYS), (
        "every ApiKey defined in adapters/keys.py must be in ALL_KEYS; missing: "
        f"{sorted(key.env_var for key in defined - set(ALL_KEYS))}"
    )


# --- a missing key replays before it refuses (M17) ---------------------------


@pytest.mark.parametrize(("short", "adapter", "key"), KEYED, ids=[k[0] for k in KEYED])
def test_a_missing_key_with_nothing_recorded_is_marked_as_never_tried(
    short: str, adapter: Any, key: Any
) -> None:
    """`key_missing` is what lets the registry treat this as a rung nobody climbed - no fetch
    slot spent, and the next tier asked - rather than as a source that failed."""
    with SqliteCache() as cache:
        result = adapter.fetch(None, DAY, _ctx(cache))
    assert result.key_missing
    assert getattr(adapter, "key", None) is key, "the adapter declares the key it needs"


def test_a_keyed_feed_replays_its_cassette_with_no_key() -> None:
    """A cassette recorded by somebody with the key must replay for everybody without it -
    which is every CI run. Refusing before looking made such a cassette unreplayable."""
    from longrun.adapters.wzdx.client import wzdx_args

    payload = {
        "type": "FeatureCollection",
        "feed_info": {"version": "4.2", "publisher": "511 SF Bay"},
        "features": [],
    }
    with SqliteCache() as cache:
        cache.put(
            "adapter.wzdx.sfbay",
            args_hash(wzdx_args("wzdx.sfbay", DAY)),
            DAY.isoformat(),
            payload,
        )
        ctx = _ctx(cache)
        result = sfbay.CLOSURES.fetch(None, DAY, ctx)
    assert result.answered and not result.key_missing
    assert result.vintage == "wzdx-4.2"
    assert ctx.budget.api_calls_used == 0


#: A corridor box around the Ozark National Scenic Riverways and nothing else (M18).
OZARKS = box(-91.6, 37.0, -91.2, 37.3)


def test_nps_replays_its_cassette_with_no_key() -> None:
    """Alerts are US public domain, so an NPS payload is the one keyed recording this
    project may commit - and it has to replay in keyless CI to be worth committing. Since
    M18 a recording is per park, keyed by the park the corridor meets."""
    payload = {"data": [{"id": "a1", "title": "Trail closed", "category": "Park Closure"}]}
    with SqliteCache() as cache:
        cache.put(
            "adapter.portal.nps",
            args_hash(nps_portal.nps_args(["ozar"], DAY)),
            DAY.isoformat(),
            payload,
        )
        result = nps_portal.TRAIL_STATUS.fetch(OZARKS, DAY, _ctx(cache))
    assert result.answered and [f.ref for f in result.features] == ["a1"]


def test_nps_asks_only_for_the_parks_the_corridor_meets() -> None:
    """Until M18 it asked for no park, got the first fifty alerts in the country, and every
    one of them was read as being about whatever NPS route had asked (ADR 0054)."""
    assert nps_portal.park_codes(OZARKS) == ["ozar"]
    assert nps_portal.park_codes(box(-122.43, 37.80, -122.40, 37.81)) == ["goga", "safr"]
    # Sequoia and Kings Canyon are two boundary units and one API park.
    assert nps_portal.park_codes(box(-118.9, 36.4, -118.6, 36.8)) == ["seki"]
    assert nps_portal.park_codes(None) == []


def test_a_corridor_meeting_no_park_box_is_a_reason_not_an_empty_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PAD-US said NPS land and no unit's box met the corridor: nobody was asked."""
    monkeypatch.setenv(nps_portal.NPS.env_var, "test-key")
    with SqliteCache() as cache:
        result = nps_portal.TRAIL_STATUS.fetch(box(-100.0, 40.0, -99.99, 40.01), DAY, _ctx(cache))
    assert result.reason == nps_portal.NO_UNIT_REASON and not result.key_missing


@respx.mock
def test_nps_asks_one_park_per_request_and_pages_rather_than_truncating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The API reads only the first code of `parkCode=a,b` (checked 2026-10-23), so one
    request per park; and a park with more pages than `MAX_PAGES` is refused, not cut."""
    monkeypatch.setenv(nps_portal.NPS.env_var, "test-key")
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        code = request.url.params["parkCode"]
        asked.append(code)
        start = int(request.url.params["start"])
        total = 3 if code == "goga" else 999
        data = [{"id": f"{code}-{start}", "title": "t"}] if start < total else []
        return httpx.Response(200, json={"total": str(total), "data": data})

    respx.get(nps_portal.URL).mock(side_effect=answer)
    with SqliteCache() as cache:
        golden_gate = nps_portal.per_park("portal.nps", nps_portal.URL, ["goga"], DAY, _ctx(cache))
        busy = nps_portal.per_park("portal.nps", nps_portal.URL, ["busy"], DAY, _ctx(cache))
    assert isinstance(golden_gate, list) and len(golden_gate[0]["data"]) == 3
    assert asked.count("goga") == 3, "one page per request, three records"
    assert isinstance(busy, nps_portal.AdapterResult) and "more than" in (busy.reason or "")


def test_peek_is_none_on_a_miss_even_offline() -> None:
    """The caller never meant to fetch, so an offline "not in the cassette" would misstate
    why nothing came back - the key is why."""
    from longrun.core.data.cache import peek

    with SqliteCache(offline=True) as cache:
        assert peek(cache, "adapter.anything", {"a": 1}, DAY) is None


# --- NPS park hours, for access_hours (M18) ---------------------------------


@pytest.mark.parametrize(
    ("published", "rule"),
    [
        ("All Day", "00:00-24:00"),
        ("Closed", "off"),
        ("Sunrise to Sunset", "sunrise-sunset"),
        ("10:00AM - 5:00PM", "10:00-17:00"),
        ("12:30PM - 3:30PM", "12:30-15:30"),
        ("6:00AM - Sunset", "06:00-sunset"),
        ("12:00AM - 11:59PM", "00:00-23:59"),
        ("By reservation", "unknown"),
        (None, "unknown"),
    ],
)
def test_an_nps_day_reads_as_an_opening_hours_selector(published: Any, rule: str) -> None:
    """Every form ten parks posted on 2026-10-23, and the one thing anything else becomes:
    `unknown`, which `_hours` reads as not understood rather than closed."""
    assert nps_portal.nps_day_hours(published) == rule


def _park(**overrides: Any) -> dict[str, Any]:
    week = {
        d: "All Day"
        for d in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    }
    park: dict[str, Any] = {
        "parkCode": "ozar",
        "fullName": "Ozark National Scenic Riverways",
        "latitude": "37.14",
        "longitude": "-91.26",
        "url": "https://www.nps.gov/ozar/index.htm",
        "operatingHours": [
            {"name": "Ozark National Scenic Riverways", "standardHours": week, "exceptions": []},
            {"name": "Alley Mill", "standardHours": {"monday": "9:00AM - 4:00PM"}},
        ],
    }
    park.update(overrides)
    return park


def test_a_park_posts_its_own_hours_and_a_facilitys_are_not_the_gates() -> None:
    features = nps_portal.parse_park_hours({"data": [_park()]})
    assert [f.detail for f in features] == ["standard hours"]
    [standing] = features
    assert standing.kind == "access_hours" and standing.geometry == {}
    assert standing.name == "Ozark National Scenic Riverways"
    assert standing.hours is not None and standing.hours.startswith(
        "Mo 00:00-24:00; Tu 00:00-24:00"
    )
    assert standing.start is None and standing.end is None


def test_a_dated_exception_holds_for_its_local_days_as_utc_instants() -> None:
    """Thanksgiving in the Ozarks is a Central-time day: 06:00Z to 05:59:59Z next day."""
    from datetime import datetime

    closed = {
        "name": "Thanksgiving",
        "startDate": "2026-11-26",
        "endDate": "2026-11-26",
        "exceptionHours": {},
    }
    park = _park()
    park["operatingHours"][0]["exceptions"] = [closed]
    standing, exception = nps_portal.parse_park_hours({"data": [park]})
    assert exception.hours == "off" and exception.detail == "Thanksgiving"
    assert exception.start == datetime(2026, 11, 26, 6, 0)
    assert exception.end == datetime(2026, 11, 27, 5, 59, 59)
    assert standing.name == exception.name, "one gate, so access_hours judges them together"


def test_north_cascades_posts_its_hours_under_the_complex_name() -> None:
    park = _park(fullName="North Cascades National Park")
    park["operatingHours"][0]["name"] = "North Cascades National Park Service Complex"
    assert len(nps_portal.parse_park_hours({"data": [park]})) == 1


def test_park_hours_replay_from_a_weekly_cassette_with_no_key() -> None:
    """Hours change by season, so a week of plans asks once - keyed by the Monday."""
    monday = date(2026, 9, 14)
    with SqliteCache() as cache:
        cache.put(
            "adapter.portal.nps_hours",
            args_hash(nps_portal.nps_args(["ozar"], monday, "portal.nps_hours")),
            monday.isoformat(),
            {"data": [_park()]},
        )
        wednesday = nps_portal.ACCESS_HOURS.fetch(OZARKS, date(2026, 9, 16), _ctx(cache))
    assert wednesday.answered and [f.name for f in wednesday.features] == [
        "Ozark National Scenic Riverways"
    ]


def test_a_week_of_nps_hours_reads_back_through_the_parser_access_hours_uses() -> None:
    from datetime import datetime

    from longrun.core.scorers._hours import is_open, read_hours

    rule = nps_portal.nps_hours_rule(
        {
            "monday": "Closed",
            "tuesday": "10:00AM - 5:00PM",
            "wednesday": "All Day",
            "thursday": "6:00AM - Sunset",
            "friday": "Sunrise to Sunset",
            "saturday": "By reservation",
            "sunday": "All Day",
        }
    )
    assert read_hours(rule).unread == 0
    assert is_open(rule, datetime(2026, 9, 14, 12)) is False  # Monday, closed
    assert is_open(rule, datetime(2026, 9, 15, 18)) is False  # Tuesday after 17:00
    assert is_open(rule, datetime(2026, 9, 16, 3)) is True  # Wednesday, all day
    assert is_open(rule, datetime(2026, 9, 19, 12)) is None  # Saturday, unknown
