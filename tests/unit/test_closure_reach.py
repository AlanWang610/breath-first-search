"""Whose roads a closure source publishes, and what its silence does not say (ADR 0120)."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from longrun.adapters.base import (
    AdapterResult,
    Covers,
    answers_for_own_roads,
    covers_of,
    own_roads_of,
)
from longrun.adapters.portals.catalog import read
from longrun.adapters.registry import AdapterRegistry, discover
from longrun.core.data.cache import SqliteCache
from longrun.core.models.context import Budget
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.jurisdiction import Jurisdiction
from longrun.core.models.measurement import ScorerResult
from longrun.core.verify.runner import _unanswered

DAY = date(2026, 12, 28)
KANSAS = Jurisdiction(id="tiger:state:20", level="state", name="Kansas")
WYANDOTTE = Jurisdiction(
    id="tiger:county:20209", level="county", name="Wyandotte", within=("tiger:state:20",)
)
KCK = Jurisdiction(
    id="tiger:place:2036000",
    level="place",
    name="Kansas City",
    within=("tiger:state:20", "tiger:county:20209"),
)
PARK = Jurisdiction(
    id="padus:CNTY:20:johnson-county",
    level="park",
    name="A park",
    within=("tiger:state:20",),
    source="padus",
)


def _covers(roads: Any, **more: Any) -> Covers:
    return Covers(roads=roads, said="x", at="https://example.gov/x", read_on=DAY, **more)


class Feed:
    kind: Any = "closures"

    def __init__(
        self, name: str, where: str, covers: Covers | None, *, tier: Any = 1, up: bool = True
    ) -> None:
        self.name, self.source, self.tier = name, name.replace(".", "_"), tier
        self.jurisdictions = (where,)
        self.up = up
        if covers is not None:
            self.covers = covers

    def fetch(self, *_: Any) -> AdapterResult:
        return AdapterResult() if self.up else AdapterResult(reason="HTTP 503")


STATE = Feed("wzdx.kdot", "tiger:state:20", _covers("state"))


def _ask(*feeds: Feed, about: tuple[Jurisdiction, ...] = (KANSAS, KCK)) -> list[CoverageEntry]:
    registry = AdapterRegistry(SqliteCache(), Budget(), adapters=list(feeds))
    return registry.fetch("closures", about, None, DAY).coverage("closures")


def _short_of(entries: list[CoverageEntry]) -> list[str]:
    return _unanswered([ScorerResult(name="closures", coverage=entries)], "closures", "closures")


def test_every_closure_source_here_says_whose_roads_it_covers() -> None:
    adapters, failures = discover()
    closures = [a for a in adapters if a.kind == "closures"]
    assert not failures and len(closures) > 40
    assert [a.name for a in closures if covers_of(a) is None] == []
    # A source of a state's roads is registered against a state, or it would clear nothing.
    adrift = [a.name for a in closures if covers_of(a).roads == "state" and not own_roads_of(a)]  # type: ignore[union-attr]
    assert adrift == []


def test_a_states_feed_is_about_the_states_own_roads() -> None:
    kansas, kck, park = _ask(STATE, about=(KANSAS, KCK, PARK))

    assert kansas.own_roads and kansas.reason is None
    assert kck.checked and not kck.own_roads
    assert str(kck) == (
        "closures [Kansas City (tiger:place:2036000)]: checked (tier 1) - "
        "state roads only: its own streets were not looked up"
    )
    assert "its own roads and paths were not looked up" in str(park)
    assert _short_of([kansas]) == []
    assert _short_of([kansas, kck]) == ["state roads only for Kansas City"]


def test_a_citys_own_feed_beside_it_clears_the_city_and_no_other_place() -> None:
    covers = _covers("local", places=("tiger:county:20209", "tiger:place:2036000"))
    city = Feed("portal.arcgis.kck", "tiger:county:20209", covers, tier=3)
    merriam = KCK.model_copy(update={"id": "tiger:place:2046000", "name": "Merriam"})

    answers = _ask(STATE, city, about=(KANSAS, WYANDOTTE, KCK))
    assert all(entry.own_roads for entry in answers) and _short_of(answers) == []
    # A town of the same county that the feed does not name, though the feed answers for it too.
    assert _short_of(_ask(STATE, city, about=(merriam,))) == [
        "state and county roads only for Merriam"
    ]


def test_a_citys_feed_that_is_down_leaves_the_states_roads_only() -> None:
    city = Feed("portal.arcgis.kck", "tiger:place:2036000", _covers("local"), tier=3, up=False)
    said = _short_of(_ask(STATE, city))
    assert "state roads only for Kansas City" in said
    assert "no answer from portal.arcgis.kck" in said


def test_a_source_whose_publisher_leaves_closures_out_clears_nothing() -> None:
    covers = _covers("local", without="its publisher leaves out construction")
    (city,) = _ask(Feed("portal.arcgis.kck", "tiger:place:2036000", covers), about=(KCK,))
    assert city.checked and not city.own_roads
    assert city.reason == "only some closures (its publisher leaves out construction)"
    assert _short_of([city])


class Shared(Feed):
    """A feed of several publishers, of which one has stopped."""

    def __init__(self, stopped: dict[str, str]) -> None:
        sources = {"tiger:county:20209": ("County",), KCK.id: ("City",)}
        super().__init__("wzdx.shared", "tiger:county:20209", _covers("both", sources=sources))
        self.stopped = stopped

    def fetch(self, *_: Any) -> AdapterResult:
        return AdapterResult(lapsed=self.stopped)


def test_a_city_that_stopped_sending_to_a_shared_feed_is_not_covered_by_it() -> None:
    """Tempe was "covered" by records it last sent to Maricopa County's feed in 2024."""
    county, city = _ask(Shared({}), about=(WYANDOTTE, KCK))
    assert county.own_roads and city.own_roads and _short_of([county, city]) == []

    county, city = _ask(
        Shared({KCK.id: "last sent to this feed on 2024-09-18"}), about=(WYANDOTTE, KCK)
    )
    assert county.own_roads and county.reason is None
    assert city.checked and not city.own_roads
    assert city.reason == (
        "county roads only: its own streets are not known to be current: last sent to this feed on "
        "2024-09-18"
    )
    assert _short_of([county, city]) == ["county roads only for Kansas City"]
    # A feed of the city's own beside it still answers for it.
    own = Feed("portal.arcgis.kck", KCK.id, _covers("local"), tier=3)
    (city,) = _ask(Shared({KCK.id: "last sent to this feed on 2024-09-18"}), own, about=(KCK,))
    assert city.own_roads


class Old(Feed):
    def fetch(self, *_: Any) -> AdapterResult:
        return AdapterResult(stopped="it was last updated on 2026-09-11")


def test_a_feed_that_stands_still_clears_nothing_of_anywhere() -> None:
    state = Old("wzdx.kdot", "tiger:state:20", _covers("state"))
    kansas, kck = _ask(state)
    assert kansas.checked and not kansas.own_roads
    assert kansas.reason == (
        "only a feed not known to be current: it was last updated on 2026-09-11"
    )
    assert _short_of([kansas, kck]) == [
        "only a feed not known to be current for Kansas and Kansas City"
    ]
    # Beside a live one it adds nothing, and the live one's answer stands.
    city = Feed("portal.arcgis.kck", KCK.id, _covers("local"), tier=3)
    kansas, kck = _ask(state, city)
    assert kck.own_roads and not kansas.own_roads


def test_a_citys_feed_that_stands_still_does_not_clear_it_beside_a_live_one_of_the_states() -> None:
    """The live feed answers for the city too, and with state roads only."""
    city = Old("portal.arcgis.kck", KCK.id, _covers("local"), tier=3)
    kansas, kck = _ask(STATE, city)
    assert kansas.own_roads and not kck.own_roads
    assert kck.reason == (
        "state roads only: its own streets are not known to be current: it was last updated on "
        "2026-09-11"
    )
    assert _short_of([kansas, kck]) == ["state roads only for Kansas City"]


def test_a_feed_that_says_what_it_leaves_out_is_held_to_that_and_not_to_its_envelope() -> None:
    """The National Park Service's is dated January 2024, and its records are of this month."""
    parks = Old("wzdx.nps", KCK.id, _covers("local", without="parks that send it nothing"))
    (answer,) = _ask(parks, about=(KCK,))
    assert answer.reason == "only some closures (parks that send it nothing)"


def test_no_source_here_claims_a_place_its_publisher_does_not_report_on() -> None:
    """Peoria and Tempe send nothing now. Tucson's records in the state's feed are not said to
    be its street closures, and more than half begin outside it. Thirteen parks use the NPS's."""
    adapters, _ = discover()
    closures = [a for a in adapters if a.kind == "closures"]
    clears = {w for a in closures for w in own_roads_of(a) if answers_for_own_roads(a, w)}
    assert "tiger:place:0455000" in clears
    assert not clears & {"tiger:place:0454050", "tiger:place:0473000", "tiger:place:0477000"}
    assert "padus:NPS" not in clears


# --- a park beside the line --------------------------------------------------


def _park(**more: Any) -> CoverageEntry:
    return CoverageEntry(
        source="closures",
        kind="closures",
        jurisdiction="City of Kansas (padus:CITY:20:city-of-kansas)",
        **{"checked": True, "tier": 1, "own_roads": False, "reason": "state roads only: x", **more},
    )


@pytest.mark.parametrize("unheard", [{}, {"checked": False, "tier": None, "own_roads": None}])
def test_only_the_parks_a_line_enters_count_against_it(unheard: dict[str, Any]) -> None:
    """32 of 120 lines round Phoenix were not passed for a park they went past, and no more."""
    town = _ask(Feed("portal.arcgis.kck", KCK.id, _covers("local"), tier=3), about=(KCK,))
    past = _park(beside=("Rosedale Park",), **unheard)
    assert _short_of([*town, past]) == []
    assert "beside Rosedale Park" in str(past), "the coverage list still has it"
    (said,) = _short_of([*town, past.model_copy(update={"parks": ("Pierson Park",)})])
    assert said.endswith("for the parks of City of Kansas")


def test_nor_does_one_that_was_beside_it_and_was_not_asked_again() -> None:
    town = _ask(Feed("portal.arcgis.kck", KCK.id, _covers("local"), tier=3), about=(KCK,))
    old = _park(own_roads=True, reason=None, answered=("portal.arcgis.parks",))

    def short(**more: Any) -> list[str]:
        gone = [old.model_copy(update=more)]
        kept = ScorerResult(name="closures", coverage=town, unrenewed=gone)
        return _unanswered([kept], "closures", "closures")

    assert short(beside=("Rosedale Park",)) == []
    assert short(parks=("Pierson Park",)) != []


# --- how long the reason is --------------------------------------------------


def test_a_reason_names_bodies_and_tells_two_of_one_name_apart() -> None:
    """Union Station to Shawnee Mission Park: 1,100 characters, most of them ids."""
    missouri = Jurisdiction(id="tiger:state:29", level="state", name="Missouri")
    kcmo = KCK.model_copy(update={"id": "tiger:place:2938000", "within": ("tiger:state:29",)})
    johnson = Jurisdiction(
        id="tiger:county:20091", level="county", name="Johnson", within=("tiger:state:20",)
    )
    modot = Feed("wzdx.modot", "tiger:state:29", _covers("state"))
    asked = (KANSAS, missouri, johnson, KCK, kcmo, PARK)
    assert _short_of(_ask(STATE, modot, about=asked)) == [
        "state roads only for Kansas City (Kansas) and Kansas City (Missouri), and the county of "
        "Johnson, and the parks of A park"
    ]


def test_a_park_nobody_names_the_manager_of_is_not_called_by_that() -> None:
    from longrun.core.models.jurisdiction import UNNAMED_MANAGER

    unnamed = PARK.model_copy(update={"id": "padus:CITY:20", "name": UNNAMED_MANAGER})
    assert _short_of(_ask(STATE, about=(KANSAS, unnamed))) == [
        "state roads only for parks in Kansas whose manager is not named"
    ]


def test_a_manager_with_brackets_in_its_name_is_still_a_manager() -> None:
    department = PARK.model_copy(
        update={
            "id": "padus:CNTY:20:department-of-parks-and-recreation-dpr",
            "name": "Department of Parks and Recreation (DPR)",
        }
    )
    assert _short_of(_ask(STATE, about=(department,))) == [
        "state roads only for the parks of Department of Parks and Recreation (DPR)"
    ]


def test_a_long_list_is_counted_and_not_recited() -> None:
    towns = tuple(
        KCK.model_copy(update={"id": f"tiger:place:20{i:05d}", "name": f"Town {i}"})
        for i in range(9)
    )
    (said,) = _short_of(_ask(STATE, about=towns))
    assert said == (
        "state roads only for Town 0, Town 1, Town 2, Town 3, Town 4, Town 5 and 3 more"
    )


def test_a_source_that_does_not_say_clears_nothing() -> None:
    (city,) = _ask(Feed("other.kck", "tiger:place:2036000", None), about=(KCK,))
    assert "only other.kck, which does not say whose roads it covers" in (city.reason or "")
    assert _short_of([city])


def test_a_plan_stored_before_it_was_asked_is_not_taken_to_be_clear() -> None:
    stored = CoverageEntry.model_validate(
        {
            "source": "closures",
            "kind": "closures",
            "checked": True,
            "tier": 1,
            "jurisdiction": "Kansas City (tiger:place:2036000)",
        }
    )
    assert _short_of([stored]) == ["whose roads were read was not recorded for Kansas City"]


def test_the_two_publishers_that_say_what_they_leave_out_are_held_to_it() -> None:
    """Seattle's dataset has no construction in it and San Francisco's has one department's."""
    rows = {e.jurisdiction: e.covers for e in read().adopted if e.kind == "closures"}
    assert "construction" in (rows["tiger:place:5363000"].without or "")  # type: ignore[union-attr]
    assert "other city departments" in (rows["tiger:place:0667000"].without or "")  # type: ignore[union-attr]


def test_a_city_that_is_its_county_answers_for_the_county_too() -> None:
    davidson = Jurisdiction(id="tiger:county:47037", level="county", name="Davidson")
    adapters, _ = discover()
    registry = AdapterRegistry(SqliteCache(), Budget(), adapters=adapters)
    (nashville,) = registry.adapters_for("closures", davidson)
    assert nashville.name == "portal.arcgis.nashville-road-closures" and nashville.own_roads


def test_the_count_of_places_covered_says_how_many_have_a_source_of_their_own() -> None:
    from longrun.regions.build import adapter_coverage, own_roads_coverage
    from longrun.regions.coverage import coverage_table, load_table, summarise

    table = load_table()
    closures = summarise(coverage_table([STATE], table, ["closures"]), table)["closures"]
    assert closures["places_covered"] > 500
    assert closures["own_roads"] == {"state": 1, "county": 0, "place": 0}

    merriam = KCK.model_copy(update={"id": "tiger:place:2046000", "name": "Merriam"})
    covered, _ = adapter_coverage([KANSAS, WYANDOTTE, KCK, merriam])
    assert (len(covered), own_roads_coverage(covered)) == (4, 3)


def test_a_source_with_no_key_is_not_counted_as_one_for_a_places_own_roads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It is asked for nothing, and the count was of places somebody could clear."""
    from longrun.regions.build import own_roads_coverage

    parks = Jurisdiction(id="padus:TEST", level="park", name="Parks")
    key = SimpleNamespace(env="LONGRUN_TEST_API_KEY", value=lambda: None)
    keyed = Feed("wzdx.keyed", parks.id, _covers("local"))
    keyed.key = key  # type: ignore[attr-defined]
    monkeypatch.setattr("longrun.adapters.registry.discover", lambda: ([keyed], []))
    assert own_roads_coverage([parks]) == 0
    key.value = lambda: "k"
    assert own_roads_coverage([parks]) == 1


@pytest.mark.parametrize(
    "bad", [{"said": ""}, {"at": "http://example.gov"}, {"places": ("kansas city",)}]
)
def test_a_declaration_quotes_a_page_and_names_real_places(bad: dict[str, Any]) -> None:
    good = {"roads": "local", "said": "x", "at": "https://example.gov", "read_on": "2026-12-25"}
    Covers.model_validate(good)
    with pytest.raises(ValidationError):
        Covers.model_validate({**good, **bad})
