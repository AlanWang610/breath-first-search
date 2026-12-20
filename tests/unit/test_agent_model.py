"""The five LLM call sites (scope 4.1; ADR 0015, 0019).

No real model, except in the one `network`-marked test at the bottom. `TestModel` and
`FunctionModel` stand in everywhere else, and `conftest._block_model` makes a real call a
loud `RuntimeError` rather than a slow timeout.

What is worth testing here is not what a model says - that is M6's evaluation work - but
what happens when it says nothing, says something wrong, or is not there at all. Every one
of those has to leave a plan standing.
"""

from __future__ import annotations

import os
from datetime import date
from typing import Any

import pytest

pytest.importorskip("pydantic_ai", reason="the `agent` extra is not installed")

from pydantic_ai import models  # noqa: E402
from pydantic_ai.models.function import AgentInfo, FunctionModel  # noqa: E402
from pydantic_ai.models.test import TestModel  # noqa: E402

from longrun.agent import intent, profile_updates, questions  # noqa: E402
from longrun.agent.model import (  # noqa: E402
    KEY_ENV_VAR,
    ModelSettings,
    ModelUnavailable,
    ask,
    build_agent,
    settings_from_env,
)
from longrun.core.models.context import Budget  # noqa: E402
from longrun.core.preferences.store import load_defaults  # noqa: E402

# --- no model at all ---------------------------------------------------------


def test_with_no_key_every_call_site_degrades_rather_than_raises() -> None:
    """ADR 0015: an absent model costs a plan its enrichment, never its plan."""
    assert not settings_from_env({}).available
    assert intent.parse("run me 20k", today=date(2026, 3, 15)) is None
    assert profile_updates.propose("I don't mind sun", load_defaults()) is None

    from longrun.agent.tradeoffs import describer

    assert describer() is None


def test_the_question_writer_falls_back_to_a_template() -> None:
    """The one call site whose deterministic path is prose rather than nothing, and it
    still names the three things scope 6.3 asks for: the option, what differs, the mile."""
    written = questions.write("surface", ["A", "B"], at_km=4.2)

    assert "surface" in written
    assert "4.2 km" in written
    assert "A or B" in written


def test_asking_for_a_model_that_is_not_configured_says_which_variable() -> None:
    with pytest.raises(ModelUnavailable, match=KEY_ENV_VAR):
        build_agent(intent.Intent, "x", ModelSettings(key=None))


# --- a model that misbehaves -------------------------------------------------


def _agent(fn: Any, output_type: Any) -> Any:
    from pydantic_ai import Agent

    return Agent(FunctionModel(fn), output_type=output_type, instructions="x")


def test_a_model_that_raises_costs_the_call_and_not_the_plan() -> None:
    """The budget is charged *before* the call: a call that was made and then failed still
    cost what it cost, and a counter that records only successes understates exactly the
    runs a reader would want to look at."""

    def explode(messages: Any, info: AgentInfo) -> Any:
        raise RuntimeError("the provider fell over")

    budget = Budget()
    with models.override_allow_model_requests(True):
        answer = ask(_agent(explode, intent.Intent), "anything", budget=budget)

    assert answer is None
    assert budget.model_calls_used == 1


def test_a_model_call_past_the_budget_is_simply_not_made() -> None:
    budget = Budget(model_calls_max=0)
    with models.override_allow_model_requests(True):
        from pydantic_ai import Agent

        answer = ask(Agent(TestModel(), output_type=intent.Intent), "x", budget=budget)

    assert answer is None
    assert budget.model_calls_used == 0


def test_a_call_records_the_tokens_the_provider_reported() -> None:
    """A real `pydantic_ai` run, not a stub: the stubs spelled `usage` as a method, the
    library made it a property, and every live plan until M28 recorded zero tokens while
    the tests stayed green. `TestModel` reports usage the way a provider does."""
    from pydantic_ai import Agent

    budget = Budget()
    with models.override_allow_model_requests(True):
        answer = ask(Agent(TestModel(), output_type=intent.Intent), "x", budget=budget)

    assert answer is not None
    assert budget.model_calls_used == 1
    assert budget.model_tokens_used > 0


def test_usage_is_read_whichever_way_the_library_spells_it() -> None:
    from longrun.agent.model import usage_of

    class Usage:
        total_tokens = 7

    class AsMethod:
        def usage(self) -> Usage:
            return Usage()

    class AsProperty:
        usage = Usage()

    class Broken:
        @property
        def usage(self) -> Usage:
            raise RuntimeError("no usage here")

    assert usage_of(AsMethod()).total_tokens == 7
    assert usage_of(AsProperty()).total_tokens == 7
    assert usage_of(Broken()) is None


def test_tier_four_reads_with_no_model_when_none_is_configured() -> None:
    """`None` is the reader, and the extractor reports it as a skip (ADR 0047 §4)."""
    from longrun.agent.extraction import page_reader, unavailable_reason

    assert page_reader(ModelSettings(key=None)) is None
    assert KEY_ENV_VAR in unavailable_reason(ModelSettings(key=None))


def test_a_page_reading_charges_tier_fours_own_pool() -> None:
    """M22.2's pool, reached through M22.6's reader: a reading is never one of the plan's
    twelve calls, and the reader says which model it is so a recorded reading can too."""
    from pydantic_ai import Agent

    from longrun.adapters.extraction.model import Extraction
    from longrun.agent.extraction import page_reader

    budget = Budget()
    read = page_reader(
        ModelSettings(name="test-model", key="k"),
        agent=Agent(TestModel(), output_type=Extraction),
    )
    assert read is not None
    with models.override_allow_model_requests(True):
        answer = read("Publisher: x <<<PAGE nothing PAGE>>>", budget)

    assert isinstance(answer, Extraction)
    assert (budget.extraction_calls_used, budget.model_calls_used) == (1, 0)
    assert read.model == "test-model"  # type: ignore[attr-defined]


def test_a_proposal_about_a_safety_floor_is_refused() -> None:
    """Scope 6.3 puts floors outside the profile, and `floors.py` refuses to lower them.

    A model proposing one is proposing something the store is built to reject, so this
    drops it here rather than writing something three layers down will refuse - and
    `SETTABLE` is the list, which is why it has no heat threshold in it.
    """
    assert "wbgt_hard_c" not in profile_updates.SETTABLE
    assert "traffic_tolerance" in profile_updates.SETTABLE


def test_an_unreadable_start_time_becomes_no_start_time() -> None:
    """Better a default start the sheet states than an hour invented from a typo."""
    parsed = intent.Intent(start_name="a", end_name="b", start_time="half seven")
    request = intent.to_request(parsed, _resolver(), today=date(2026, 3, 15))

    assert request.start_time is None


def _resolver() -> Any:
    from longrun.core.models.geometry import LatLon

    return lambda name: LatLon(lat=37.77, lon=-122.41) if name else None


def test_a_name_that_does_not_resolve_leaves_the_request_in_repair_mode() -> None:
    """`PlanRequest` requires both endpoints in generate mode, so a request whose names did
    not resolve must not be built as one - it would fail validation with a message about a
    field the runner never mentioned."""
    parsed = intent.Intent(start_name="somewhere unfindable", end_name="also unfindable")
    request = intent.to_request(parsed, lambda name: None, today=date(2026, 3, 15))

    assert request.mode == "repair"
    assert request.start is None


def test_a_loop_request_ends_where_it_started() -> None:
    parsed = intent.Intent(start_name="home", loop=True, target_km=20.0)
    request = intent.to_request(parsed, _resolver(), today=date(2026, 3, 15))

    assert request.loop is True
    assert request.start == request.end


# --- the live wire -----------------------------------------------------------


@pytest.mark.network
@pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="no ANTHROPIC_API_KEY")
def test_a_real_model_reads_a_real_request() -> None:
    """One live call, run once, because a path that is written and never executed is the
    M0 mistake - "gates green" meaning "green on my laptop"."""
    parsed = intent.parse(
        "I want to run about 25 km from the Ferry Building to Ocean Beach on 15 March 2026, "
        "starting at 7am, avoiding the Great Highway.",
        today=date(2026, 3, 1),
    )

    assert parsed is not None
    assert parsed.target_km == pytest.approx(25.0, abs=2.0)
    assert parsed.start_name and "ferry" in parsed.start_name.lower()
    assert parsed.date == date(2026, 3, 15)


def test_a_bounded_client_never_retries_and_gives_up_after_its_timeout() -> None:
    """M22's second live discovery timed out after ten minutes, and the SDK's two default
    retries - below where pydantic-ai counts requests - meant its cost could not be
    stated. Discovery and tier-4 reading run on a client with neither."""
    from longrun.agent.discovery import search_agent
    from longrun.agent.model import BOUNDED_RETRIES, BOUNDED_TIMEOUT_S, bounded_model

    settings = ModelSettings(name="anthropic:claude-sonnet-5", key="k")
    model = bounded_model(settings)
    assert (model.client.max_retries, model.client.timeout) == (0, 180.0)
    assert (BOUNDED_RETRIES, BOUNDED_TIMEOUT_S) == (0, 180.0)

    searcher = search_agent(settings).model
    assert (searcher.client.max_retries, searcher.client.timeout) == (0, 180.0)

    reader = build_agent(intent.Intent, "x", settings, bounded=True).model
    assert (reader.client.max_retries, reader.client.timeout) == (0, 180.0)
