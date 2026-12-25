"""Whose roads a closure source publishes, and what its silence does not say (ADR 0120)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from longrun.adapters.base import AdapterResult, Covers, covers_of, own_roads_of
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
    assert _short_of([kansas, kck]) == ["state roads only for Kansas City (tiger:place:2036000)"]


def test_a_citys_own_feed_beside_it_clears_the_city_and_no_other_place() -> None:
    covers = _covers("local", places=("tiger:county:20209", "tiger:place:2036000"))
    city = Feed("portal.arcgis.kck", "tiger:county:20209", covers, tier=3)
    merriam = KCK.model_copy(update={"id": "tiger:place:2046000", "name": "Merriam"})

    answers = _ask(STATE, city, about=(KANSAS, WYANDOTTE, KCK))
    assert all(entry.own_roads for entry in answers) and _short_of(answers) == []
    # A town of the same county that the feed does not name, though the feed answers for it too.
    assert _short_of(_ask(STATE, city, about=(merriam,))) == [
        "state and county roads only for Merriam (tiger:place:2046000)"
    ]


def test_a_citys_feed_that_is_down_leaves_the_states_roads_only() -> None:
    city = Feed("portal.arcgis.kck", "tiger:place:2036000", _covers("local"), tier=3, up=False)
    said = _short_of(_ask(STATE, city))
    assert "state roads only for Kansas City (tiger:place:2036000)" in said
    assert "no answer from portal.arcgis.kck" in said


def test_a_source_whose_publisher_leaves_closures_out_clears_nothing() -> None:
    covers = _covers("local", without="its publisher leaves out construction")
    (city,) = _ask(Feed("portal.arcgis.kck", "tiger:place:2036000", covers), about=(KCK,))
    assert city.checked and not city.own_roads
    assert city.reason == "only some closures (its publisher leaves out construction)"
    assert _short_of([city])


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
    assert _short_of([stored]) == [
        "whose roads were read was not recorded for Kansas City (tiger:place:2036000)"
    ]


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


@pytest.mark.parametrize(
    "bad", [{"said": ""}, {"at": "http://example.gov"}, {"places": ("kansas city",)}]
)
def test_a_declaration_quotes_a_page_and_names_real_places(bad: dict[str, Any]) -> None:
    good = {"roads": "local", "said": "x", "at": "https://example.gov", "read_on": "2026-12-25"}
    Covers.model_validate(good)
    with pytest.raises(ValidationError):
        Covers.model_validate({**good, **bad})
