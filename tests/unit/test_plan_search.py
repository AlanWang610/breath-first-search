"""Scope 7.10's generic tier-4 search-and-extract, inside a plan (ADR 0080).

No model and no search: a fake agent answers with pydantic-ai's own message parts, as
`test_discovery.py` has it, and a scripted reader reads. What is under test is the scope's own
sentence - confidence at most 0.5 and a manifest entry marked unverified - and the allowance.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pydantic_ai", reason="the `agent` extra is not installed")

from shapely.geometry import box  # noqa: E402
from tests.unit.test_discovery import _Agent  # noqa: E402

from longrun.adapters.extraction.model import (  # noqa: E402
    UNVERIFIED,
    ExtractedClosure,
    Extraction,
    ModelExtractor,
)
from longrun.adapters.extraction.pages import PageBook, PageRefusal  # noqa: E402
from longrun.adapters.registry import AdapterRegistry  # noqa: E402
from longrun.agent.discovery import (  # noqa: E402
    PLAN_SEARCH_NEEDS_S,
    Candidate,
    Found,
    PlanSearcher,
    plan_searcher,
)
from longrun.agent.model import ModelSettings  # noqa: E402
from longrun.core.data.cache import SqliteCache  # noqa: E402
from longrun.core.models.context import Budget  # noqa: E402
from longrun.core.models.jurisdiction import Jurisdiction  # noqa: E402

DAY = date(2026, 12, 26)
CORRIDOR = box(-94.65, 39.01, -94.58, 39.06)
PAGE = "https://parks.example.gov/alerts"


def _place(n: int) -> Jurisdiction:
    return Jurisdiction(id=f"tiger:place:29{n:05d}", level="place", name=f"Town {n}")


def _agent(url: str = PAGE, returned: str = PAGE, kinds: tuple[str, ...] = ("closures",)) -> _Agent:
    page = Candidate(url=url, publisher="Town parks", kinds=list(kinds))
    return _Agent(Found(candidates=[page]), [returned])


class _World:
    """A registry over nothing but tier 4, and what it was asked."""

    def __init__(
        self,
        agent: Any,
        *,
        budget: Budget | None = None,
        cache: SqliteCache | None = None,
        book: PageBook | None = None,
        confidence: float = 0.9,
    ) -> None:
        self.budget = budget or Budget()
        self.fetched: list[str] = []
        said = Extraction(
            closures=[
                ExtractedClosure(what="Bridge closed", category="closure", confidence=confidence)
            ]
        )

        def fetch(row: Any, request: Any, ctx: Any) -> str:
            self.fetched.append(row.url)
            return "Bridge closed until further notice."

        self.registry = AdapterRegistry(
            cache or SqliteCache(),
            self.budget,
            adapters=[],
            extractor=ModelExtractor(
                book,
                fetch=fetch,
                read=lambda prompt, budget: said,
                search=PlanSearcher(agent, model="test"),
            ),
        )

    def ask(self, *places: Jurisdiction, kind: Any = "closures") -> Any:
        return self.registry.fetch(kind, list(places), CORRIDOR, DAY)


def test_a_place_with_no_adapter_is_searched_for_and_read_as_unverified() -> None:
    world = _World(_agent())
    found = world.ask(_place(1))
    (answer,), (feature,) = found.answers, found.features
    assert world.fetched == [PAGE]
    assert feature.tier == 4 and feature.confidence == 0.5, "a model's 0.9 is capped"
    assert answer.checked and answer.tier == 4
    assert answer.vintage.startswith(UNVERIFIED) and PAGE in answer.vintage
    assert world.budget.search_calls_used == 1 and world.budget.model_calls_used == 0


def test_a_url_the_search_did_not_return_is_never_fetched() -> None:
    world = _World(_agent(url="https://parks.example.gov/made-up"))
    (answer,) = world.ask(_place(1)).answers
    assert world.fetched == [] and not answer.checked
    assert "found no page to read" in answer.reason and "pages.yaml" in answer.reason


def test_a_person_who_refused_a_page_is_not_overruled() -> None:
    place = _place(1)
    refusal = PageRefusal(
        status="refused",
        jurisdiction=place.id,
        kind="closures",
        reason="no_page",
        checked=["https://town.example"],
        read_on=date(2026, 12, 2),
        note="posts none",
    )
    agent = _agent()
    (answer,) = _World(agent, book=PageBook(refused=[refusal])).ask(place).answers
    assert agent.prompts == [] and "refuses" in answer.reason


def test_one_search_is_started_per_kind_and_a_jurisdiction_is_searched_once() -> None:
    agent = _agent(kinds=("closures", "trail_status"))
    world = _World(agent)
    first, second = world.ask(_place(1), _place(2)).answers
    assert first.checked and not second.checked
    assert "one search for closures" in second.reason
    assert world.ask(_place(1), kind="trail_status").answers[0].checked
    assert len(agent.prompts) == 1, "one search answers for every kind"
    assert world.ask(_place(3), kind="trail_status").answers[0].checked
    assert world.budget.search_calls_used == 2


def test_a_page_that_does_not_state_the_kind_is_not_read_for_it() -> None:
    world = _World(_agent(kinds=("access_hours",)))
    (answer,) = world.ask(_place(1)).answers
    assert world.fetched == [] and "does not state closures" in answer.reason


def test_no_search_starts_late_in_a_plan() -> None:
    agent = _agent()
    late = Budget(latency_budget_s=PLAN_SEARCH_NEEDS_S - 1)
    (answer,) = _World(agent, budget=late).ask(_place(1)).answers
    assert agent.prompts == [] and "too little of the plan's time" in answer.reason


def test_offline_neither_searches_nor_changes_what_is_said(tmp_path: Path) -> None:
    """Every golden's manifest carries this sentence."""
    agent = _agent()
    world = _World(agent, cache=SqliteCache(offline=True))
    (answer,) = world.ask(_place(1)).answers
    assert agent.prompts == []
    assert answer.reason.endswith(
        "no page in pages.yaml covers tiger:place:2900001 where this route crosses it"
    )


def test_a_failed_search_is_a_reason() -> None:
    class _Broken:
        def run_sync(self, prompt: str, **kwargs: Any) -> Any:
            raise TimeoutError("slow")

    (answer,) = _World(_Broken()).ask(_place(1)).answers
    assert not answer.checked and "TimeoutError" in answer.reason


def test_there_is_no_search_without_a_key_and_none_in_a_recording() -> None:
    assert plan_searcher(ModelSettings(key=None)) is None
    from longrun.runtime import plan_extractor

    assert plan_extractor().search is None, "a cassette is committed, and nobody reviewed these"
