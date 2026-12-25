"""Discovery: a search proposes candidates, and only URLs its searches returned (M22.13).

No model and no search here. A fake agent answers with real pydantic-ai message parts - a
`NativeToolReturnPart` is what the web search's results arrive as - so what is under test is
the rule that matters: a candidate URL must have been in the results. The live search is the
`network` test at the bottom, which is billed and skips without a key.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pydantic_ai", reason="the `agent` extra is not installed")

from pydantic_ai.messages import (  # noqa: E402
    ModelResponse,
    NativeToolCallPart,
    NativeToolReturnPart,
    TextPart,
)
from typer.testing import CliRunner  # noqa: E402

from longrun.agent.discovery import (  # noqa: E402
    Candidate,
    Found,
    Target,
    cached_discover,
    discover,
    prompt_for,
    searched_urls,
)
from longrun.cli.main import app  # noqa: E402
from longrun.core.data.cache import SqliteCache  # noqa: E402
from longrun.core.models.context import Budget  # noqa: E402

OFFICIAL = "https://www.nps.gov/ozar/planyourvisit/conditions.htm"
TARGET = Target(
    jurisdiction="padus:NPS",
    name="Ozark National Scenic Riverway",
    kinds=["trail_status", "access_hours"],
    extent={"nps_unit": "ozar"},
    state="Missouri",
    parks=["ozar"],
)


def _results(*urls: str) -> list[Any]:
    return [
        ModelResponse(
            parts=[
                NativeToolCallPart(tool_name="web_search", args={"query": "q"}),
                NativeToolReturnPart(
                    tool_name="web_search",
                    content=[{"type": "web_search_result", "url": u, "title": "t"} for u in urls],
                ),
                TextPart(content="Here is what I found, including https://made-up.example/x"),
            ]
        )
    ]


@dataclass
class _Usage:
    requests: int = 2
    total_tokens: int = 900


@dataclass
class _Run:
    output: Found
    messages: list[Any]
    # A property, as pydantic-ai 2.x has it: the method this stub used to have hid M28's
    # finding that every live run recorded zero requests and zero tokens.
    usage: _Usage = field(default_factory=_Usage)

    def all_messages(self) -> list[Any]:
        return self.messages


@dataclass
class _Agent:
    output: Found
    results: list[str]
    prompts: list[str] = field(default_factory=list)

    def run_sync(self, prompt: str, **kwargs: Any) -> _Run:
        self.prompts.append(prompt)
        return _Run(self.output, _results(*self.results))


def test_only_a_url_the_searches_returned_is_a_candidate() -> None:
    """A URL is the one thing on a row a reviewer cannot check by reading it, so one the
    model composed - a plausible path on the right domain - is dropped and reported. URLs
    in the model's own text do not count as searched."""
    composed = "https://www.nps.gov/ozar/alerts.htm"
    agent = _Agent(
        Found(
            candidates=[
                Candidate(url=OFFICIAL + "#top", publisher="NPS", kinds=["trail_status"]),
                Candidate(url=composed, publisher="NPS"),
                Candidate(url="https://made-up.example/x", publisher="?"),
            ]
        ),
        results=[OFFICIAL + "/", "https://www.nps.gov/ozar/index.htm"],
    )

    budget = Budget()
    found = discover(TARGET, agent, budget)

    assert [c.url for c in found.candidates] == [OFFICIAL + "#top"]
    assert found.composed == [composed, "https://made-up.example/x"]
    assert found.searched == 2
    assert (found.searches, found.search_errors) == (1, 0)
    assert (found.requests, budget.model_tokens_used) == (2, 900)


def test_a_url_counts_as_searched_only_from_a_search_result() -> None:
    """Read from the native tool returns - the results themselves - never from the model's
    own text, which is where a composed URL would come from."""
    seen = searched_urls(_results("https://WWW.NPS.GOV/ozar/", "https://www.nps.gov/ozar/x#y"))

    assert seen == {"https://www.nps.gov/ozar", "https://www.nps.gov/ozar/x"}
    assert "https://made-up.example/x" not in seen


def test_a_search_whose_every_url_was_composed_says_so() -> None:
    agent = _Agent(Found(candidates=[Candidate(url="https://x.example/a", publisher="x")]), [])

    found = discover(TARGET, agent, Budget())

    assert not found.candidates
    assert found.reason == "every URL the model gave was missing from its search results"


def test_discovery_spends_its_own_budget_before_the_call() -> None:
    agent = _Agent(Found(none_found="the park posts alerts only on social media"), [])
    budget = Budget(model_calls_max=1)

    first = discover(TARGET, agent, budget)
    second = discover(TARGET, agent, budget)

    assert first.reason == "the park posts alerts only on social media"
    assert second.reason and "budget exhausted" in second.reason
    assert len(agent.prompts) == 1


def test_a_search_that_fails_is_the_targets_reason() -> None:
    class Failing:
        def run_sync(self, prompt: str, **kwargs: Any) -> Any:
            raise RuntimeError("overloaded")

    assert discover(TARGET, Failing(), Budget()).reason == "RuntimeError: overloaded"


def test_a_second_run_the_same_day_replays_from_the_users_cache() -> None:
    agent = _Agent(Found(candidates=[Candidate(url=OFFICIAL, publisher="NPS")]), results=[OFFICIAL])
    cache = SqliteCache()

    cached_discover(TARGET, agent, Budget(), cache, model="m", today=date(2026, 12, 5))
    again = cached_discover(TARGET, agent, Budget(), cache, model="m", today=date(2026, 12, 5))

    assert [c.url for c in again.candidates] == [OFFICIAL]
    assert len(agent.prompts) == 1


def test_the_prompt_says_who_and_where_in_words_a_search_engine_knows() -> None:
    """A PAD-US code is opaque to a search engine, which knows the manager by name and its
    parks by theirs."""
    prompt = prompt_for(
        Target(
            jurisdiction="padus:CITY:29:city-of-kansas-city",
            name="City of Kansas City",
            kinds=["access_hours"],
            extent={"bbox": [-94.66, 39.01, -94.55, 39.08]},
            state="Missouri",
            places=["Kansas City"],
            parks=["Penn Valley Park"],
        )
    )

    assert "parks department (padus:CITY:29:city-of-kansas-city): City of Kansas City" in prompt
    assert "Park units on this ground: Penn Valley Park" in prompt
    assert "in Missouri around Kansas City" in prompt
    assert "opening hours" in prompt


def test_the_prompt_says_how_many_searches_there_are() -> None:
    """M31's first live run: no number in the prompt, fifteen searches in one turn against
    a `max_uses` of two, and an answer that every search had failed."""
    from longrun.agent.discovery import MAX_SEARCHES_PER_TARGET

    prompt = prompt_for(
        Target(
            jurisdiction="padus:NGO:29:nelson-gallery-foundation", kinds=["trail_status"], extent={}
        )
    )

    assert f"you have {MAX_SEARCHES_PER_TARGET} web searches in all" in prompt
    assert "one at a time" in prompt


# --- the command --------------------------------------------------------------

runner = CliRunner()


def test_a_dry_run_lists_its_targets_and_searches_nothing() -> None:
    """Explicit, so the test does not count targets the seeding is meant to decide - the
    golden form of it pinned ozarks-thin's three, and M22.16 then decided two."""
    result = runner.invoke(
        app,
        [
            "pages",
            "discover",
            "--jurisdiction",
            "padus:CITY:20:city-of-roeland-park",
            "--bbox",
            "-94.66,39.01,-94.55,39.08",
            "--name",
            "Granada",
            "--dry-run",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "padus:CITY:20:city-of-roeland-park (Granada)" in result.output
    assert "1 target(s); --dry-run searched none" in result.output


def test_a_goldens_targets_are_what_a_plan_would_send_to_tier_four() -> None:
    """ozarks-thin against an empty list: the Riverways under NPS, per park unit. Not the same
    land under a federal agency PAD-US does not name, since a page has to be somebody's. The
    NGO fee area in the route's bounding box is not on the way, and a page
    nobody needs is one nobody should be asked to read."""
    from longrun.adapters.extraction.pages import PageBook
    from longrun.cli.pages import _route_inputs, route_targets

    route, root, pins = _route_inputs("ozarks-thin", None, None, None)
    found = route_targets(route, root, pins, ["trail_status", "access_hours"], PageBook())

    assert sorted((t.jurisdiction, str(t.extent.get("nps_unit"))) for t in found) == [
        ("padus:NPS", "ozar"),
    ]


def test_a_jurisdiction_a_page_already_answers_for_is_not_a_target() -> None:
    from longrun.adapters.extraction.pages import Extent, PageBook, PageLicence, PageRow
    from longrun.cli.pages import _route_inputs, route_targets

    route, root, pins = _route_inputs("ozarks-thin", None, None, None)
    adopted = PageRow(
        status="adopted",
        jurisdiction="padus:NPS",
        extent=Extent(nps_unit="ozar"),
        publisher="NPS",
        url=OFFICIAL,
        kinds=("trail_status", "access_hours"),
        zone="America/Chicago",
        licence=PageLicence(basis="public_domain", evidence=OFFICIAL, read_on=date(2026, 12, 5)),
        read_on=date(2026, 12, 5),
        found_by="hand",
    )

    found = route_targets(
        route, root, pins, ["trail_status", "access_hours"], PageBook(adopted=[adopted])
    )

    assert found == []


def test_discovery_does_not_run_offline_or_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    args = ["pages", "discover", "--jurisdiction", "padus:NPS", "--bbox", "-91.5,37.1,-91.3,37.2"]

    no_key = runner.invoke(app, args)
    assert no_key.exit_code == 2 and "ANTHROPIC_API_KEY" in no_key.output

    monkeypatch.setenv("LONGRUN_OFFLINE", "1")
    offline = runner.invoke(app, args)
    assert offline.exit_code == 2 and "does not run offline" in offline.output


# --- the live search: billed, and only with a key ----------------------------


@pytest.mark.network
def test_a_live_search_finds_the_riverways_own_page(tmp_path: Path) -> None:
    """One real search for a park whose page is not in doubt - at most `REQUEST_LIMIT`
    requests of `MAX_SEARCHES_PER_TARGET` searches each, the cap a live run did not have
    the first time. Skips without a key, and is never part of the hermetic suite."""
    from pydantic_ai import models

    from longrun.agent.discovery import search_agent
    from longrun.agent.model import settings_from_env

    settings = settings_from_env()
    if not settings.available or not os.environ.get("ANTHROPIC_API_KEY"):
        pytest.skip("ANTHROPIC_API_KEY is not set")
    with models.override_allow_model_requests(True):
        found = discover(TARGET, search_agent(settings), Budget(model_calls_max=1))

    assert found.candidates, found.reason
    assert all("nps.gov" in c.url for c in found.candidates)


def test_a_search_refused_past_max_uses_is_counted_apart_from_a_search() -> None:
    """The first live run counted calls: 44 for two targets, most of them the provider's
    "max uses exceeded" answers, which are not billed as searches."""
    from longrun.agent.discovery import searches_made

    refused = ModelResponse(
        parts=[
            NativeToolReturnPart(
                tool_name="web_search", content={"error_code": "max_uses_exceeded"}
            )
        ]
    )

    assert searches_made([*_results(OFFICIAL), refused, refused]) == (1, 2)


# --- the cap (M22 correction) -------------------------------------------------


def test_a_search_that_keeps_asking_stops_at_the_request_cap_and_is_not_no_page() -> None:
    """A model that answers with another search every time it is asked - a `NativeToolCall`
    and an answer that will not parse, so pydantic-ai asks again - is stopped at
    `REQUEST_LIMIT` requests. pydantic-ai's default was 50, and each request carried its own
    `max_uses`. The run is reported as having spent its allowance, never as "no page"."""
    from pydantic_ai import Agent, PromptedOutput, models
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from longrun.agent.discovery import REQUEST_LIMIT

    asked: list[int] = []

    def keeps_searching(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        asked.append(1)
        return ModelResponse(
            parts=[
                NativeToolCallPart(tool_name="web_search", args={"query": "more"}),
                TextPart(content="still searching, not an answer"),
            ]
        )

    agent = Agent(FunctionModel(keeps_searching), output_type=PromptedOutput(Found), retries=10)
    with models.override_allow_model_requests(True):
        found = discover(TARGET, agent, Budget())

    assert len(asked) == REQUEST_LIMIT
    assert found.spent and not found.candidates
    assert found.reason and "not evidence of no page" in found.reason


def test_the_worst_case_is_fixed_and_printed_before_anything_is_called() -> None:
    from longrun.agent.discovery import MAX_SEARCHES_PER_TARGET, REQUEST_LIMIT, worst_case

    assert worst_case(3) == (3 * REQUEST_LIMIT, 3 * REQUEST_LIMIT * MAX_SEARCHES_PER_TARGET)
    result = runner.invoke(
        app,
        [
            "pages",
            "discover",
            "--jurisdiction",
            "padus:CITY:20:city-of-roeland-park",
            "--bbox",
            "-94.66,39.01,-94.55,39.08",
            "--dry-run",
        ],
    )
    assert "worst case: 1 target(s)" in result.output


def test_more_targets_than_allowed_is_refused_not_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Which targets a capped run would drop is a decision about spend, so it is refused."""
    monkeypatch.setattr("longrun.cli.pages.route_targets", lambda *a, **k: [TARGET, TARGET])

    result = runner.invoke(
        app, ["pages", "discover", "--golden", "kc-stateline", "--max-targets", "1"]
    )

    assert result.exit_code == 2
    assert "past --max-targets 1" in result.output


def test_a_spent_search_is_not_refused_as_no_page_without_evidence(tmp_path: Path) -> None:
    from longrun.agent.discovery import Discovery
    from longrun.cli.pages import write_candidates

    path = tmp_path / "candidates.yaml"
    write_candidates(path, [Discovery(target=TARGET, spent=True, reason="spent")])

    result = runner.invoke(
        app,
        [
            "pages",
            "refuse",
            str(path),
            "--reason",
            "no_page",
            "--note",
            "x",
            "--pages",
            str(tmp_path / "p.yaml"),
        ],
    )

    assert result.exit_code == 2
    assert "not evidence of no page" in result.output


def test_a_second_search_keeps_the_first_searchs_candidates(tmp_path: Path) -> None:
    """M31: `--golden kc-stateline` then `--golden ozarks-thin`, and the second file replaced
    the first - three unreviewed candidates gone. Entries merge by jurisdiction: a target
    searched again is replaced, and every other target's entry stays."""
    import yaml

    from longrun.agent.discovery import Discovery
    from longrun.cli.pages import write_candidates

    path = tmp_path / "candidates.yaml"
    other = Target(
        jurisdiction="padus:OTHS:20:kansas-state-historical-society",
        name="Shawnee Indian Mission",
        kinds=["access_hours"],
        extent={},
    )
    first = Candidate(url="https://www.kshs.org/shawnee", publisher="Kansas Historical Society")
    write_candidates(path, [Discovery(target=other, candidates=[first])])
    write_candidates(path, [Discovery(target=TARGET, reason="none found")])
    write_candidates(path, [Discovery(target=TARGET, reason="searched again")])

    targets = yaml.safe_load(path.read_text(encoding="utf-8"))["targets"]
    assert [t["target"]["jurisdiction"] for t in targets] == [
        "padus:OTHS:20:kansas-state-historical-society",
        "padus:NPS",
    ]
    assert targets[0]["candidates"][0]["url"] == "https://www.kshs.org/shawnee"
    assert targets[1]["reason"] == "searched again"
