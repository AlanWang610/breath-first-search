"""Discovery: a model searches the web for a jurisdiction's own page (M22.13, ADR 0064).

ADR 0035 declined a crawler and named what to try first - a list of pages a person already
knows - and `pages.yaml` is that list. This is how the list grows without a person typing
every URL: for each jurisdiction a route sends to tier 4 with no page, a model searches the
web (Anthropic's server-side search, through pydantic-ai's `WebSearch` capability) and
proposes candidates. **A candidate is never a row.** It is written to a file outside the
tree, and a person adopts or refuses it (`longrun pages adopt` / `refuse`, M22.14).

Four rules, each a decision rather than a default:

* **Never at plan time.** A plan has three minutes and a budget of model calls; a search is
  neither, and its answer needs a person anyway. Discovery is a command somebody runs.
* **Its own budget**, never a plan's: one model call per target, a ceiling on targets, and a
  ceiling on searches per call (`MAX_SEARCHES_PER_TARGET`).
* **A URL must have been in the search results.** The model's answer is checked against
  every URL its searches returned; one it composed - a plausible `/alerts` path on the right
  domain - is dropped and reported, because a URL is the one thing on a row a reviewer
  cannot check by reading it.
* **Its results stay in the user's cache** under `discovery.search`, and never in a golden
  cassette (`test_golden_cassette_families`): search results are somebody else's index.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from longrun.agent import prompts
from longrun.agent.model import ModelSettings, settings_from_env, usage_of

if TYPE_CHECKING:  # pragma: no cover
    from longrun.adapters.extraction.pages import Extent
    from longrun.core.models.context import Budget

#: The cache tool a search's answer is kept under - the user's cache only.
DISCOVERY_TOOL = "discovery.search"

#: Web searches one *request* may make - the provider's `max_uses`. Two, because the first
#: live run (M22) showed a manager's own page surfaces in the first queries or not at all:
#: Roeland Park's Granada page came early, and everything after was the model wandering.
MAX_SEARCHES_PER_TARGET = 2

#: Model requests one target's search may make: an answer, and one continuation or retry.
#: The cap the first live run did not have. `max_uses` is per *request*, and pydantic-ai's
#: default `request_limit` is 50, so a search turn that was continued got fresh searches each
#: time - 44 search calls for two targets, and a billed total nobody could state. With this,
#: the worst case per target is fixed: `REQUEST_LIMIT * MAX_SEARCHES_PER_TARGET` searches.
REQUEST_LIMIT = 2


def worst_case(targets: int) -> tuple[int, int]:
    """The most model requests and web searches `targets` searches can cost.

    Counted at the wire: each of `REQUEST_LIMIT` requests may be sent `1 + BOUNDED_RETRIES`
    times, and every attempt can run its own `MAX_SEARCHES_PER_TARGET` server-side searches.
    `BOUNDED_RETRIES` is 0, so this is requests x searches - and it says so in the sum.
    """
    from longrun.agent.model import BOUNDED_RETRIES

    attempts = targets * REQUEST_LIMIT * (1 + BOUNDED_RETRIES)
    return attempts, attempts * MAX_SEARCHES_PER_TARGET


#: What a PAD-US manager code means, for the prompt. A code is opaque to a search engine and
#: `padus:CITY:29`'s `name` is only the first park PAD-US listed under it.
MANAGER_CLASSES: dict[str, str] = {
    "CITY": "the city's parks department",
    "CNTY": "the county's parks department",
    "JNT": "a jointly managed area's managing body",
    "NGO": "a nonprofit land trust or conservancy",
    "PVT": "a private landowner",
    "OTHS": "a state agency (other than parks or wildlife)",
    "SDOL": "the state department of lands",
    "SPR": "the state parks agency",
    "SFW": "the state fish and wildlife agency",
    "SDNR": "the state department of natural resources",
    "NPS": "the National Park Service",
    "USFS": "the US Forest Service",
    "BLM": "the Bureau of Land Management",
    "FWS": "the US Fish and Wildlife Service",
    "USACE": "the US Army Corps of Engineers",
    "OTHF": "a federal agency",
}


class Target(BaseModel):
    """One jurisdiction, on one patch of ground, that needs a page."""

    jurisdiction: str
    name: str | None = None
    kinds: list[str]
    extent: dict[str, Any]
    #: Where it is, in words a search engine knows: the state, the places on the route, the
    #: park units on the ground.
    state: str | None = None
    places: list[str] = Field(default_factory=list)
    parks: list[str] = Field(default_factory=list)

    def manager(self) -> str:
        parts = self.jurisdiction.split(":")
        code = parts[1] if len(parts) > 1 and parts[0] == "padus" else ""
        return MANAGER_CLASSES.get(code, f"the body {self.jurisdiction} names")


class Candidate(BaseModel):
    """One page a search proposed."""

    url: str = Field(description="Copied exactly from a search result. Never constructed.")
    publisher: str = Field(description="Who runs the page.")
    kinds: list[str] = Field(
        default_factory=list,
        description="Which of closures, trail_status, access_hours it states.",
    )
    why: str = Field("", description="One sentence: why this is the manager's own page.")


class Found(BaseModel):
    """What one search answered."""

    candidates: list[Candidate] = Field(default_factory=list)
    none_found: str | None = Field(None, description="Why there is no candidate, if none.")


@dataclass
class Discovery:
    """One target's search, as the review file records it."""

    target: Target
    candidates: list[Candidate] = field(default_factory=list)
    #: URLs the model gave that its own searches never returned - dropped, and said.
    composed: list[str] = field(default_factory=list)
    reason: str | None = None
    #: The search ran out of its requests before it answered. Never "no page": a search
    #: that stopped is not evidence of absence, and `pages refuse` will not take it as such.
    spent: bool = False
    searched: int = 0
    #: Web searches that returned results - what is billed per search.
    searches: int = 0
    #: Search calls the provider refused (past `max_uses`): made, answered with an error,
    #: and not billed as searches. Counted apart so a run's spend can be stated (M22).
    search_errors: int = 0
    #: API requests the run made. One "model call" against the budget can be several
    #: requests - a search turn is continued - and each request carries its own `max_uses`.
    requests: int = 0


def prompt_for(target: Target) -> str:
    """The search request for one target: who, where, and what kind of page."""
    wanted = {
        "closures": "road, trail or area closures",
        "trail_status": "trail and park alerts or conditions",
        "access_hours": "opening hours of the grounds",
    }
    where = [f"in {target.state}" if target.state else ""]
    if target.places:
        where.append("around " + ", ".join(target.places[:4]))
    lines = [
        f"Manager: {target.manager()} ({target.jurisdiction})"
        + (f", which manages land including {target.name}" if target.name else ""),
        "Where: " + " ".join(w for w in where if w).strip(),
    ]
    if target.parks:
        lines.append("Park units on this ground: " + ", ".join(target.parks[:6]))
    lines.append(f"Area (west, south, east, north): {_extent_words(target.extent)}")
    lines.append("Kinds wanted: " + "; ".join(wanted.get(k, k) for k in target.kinds))
    # The cap, said. M31's first live run gave the model no number, and it sent fifteen
    # searches in one turn against a `max_uses` of two: thirteen came back as errors, and the
    # answer was that every search had failed.
    lines.append(
        f"Searches: you have {MAX_SEARCHES_PER_TARGET} web searches in all. Make them one at "
        "a time, and read each result before choosing the next query; any search past the "
        "limit returns an error, not results."
    )
    return "\n".join(lines)


def _extent_words(extent: dict[str, Any]) -> str:
    if extent.get("bbox"):
        return ", ".join(f"{v:.3f}" for v in extent["bbox"])
    return f"National Park Service unit {extent.get('nps_unit')}"


def searched_urls(messages: Any) -> set[str]:
    """Every URL the run's searches returned, normalised for comparison.

    Read from the native tool returns pydantic-ai records - the search results themselves -
    and never from the model's own text, which is where a composed URL would come from.
    """
    found: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "url" and isinstance(item, str):
                    found.add(_normal(item))
                else:
                    walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
        elif hasattr(value, "model_dump"):
            walk(value.model_dump())

    for message in messages or ():
        for part in getattr(message, "parts", ()):
            if type(part).__name__ == "NativeToolReturnPart":
                walk(getattr(part, "content", None))
    return found


def searches_made(messages: Any) -> tuple[int, int]:
    """Web searches that returned results, and search calls answered with an error.

    Counted from the native tool *returns*: a search past `max_uses` is still a call the
    model made, but the provider answers it with an error object rather than a list of
    results, and does not bill it as a search. The first kilometre of M22's first live run
    counted calls, and reported 44 for two targets whose billed searches were far fewer.
    """
    ok = errors = 0
    for message in messages or ():
        for part in getattr(message, "parts", ()):
            if type(part).__name__ != "NativeToolReturnPart":
                continue
            if isinstance(getattr(part, "content", None), list):
                ok += 1
            else:
                errors += 1
    return ok, errors


def _normal(url: str) -> str:
    """A URL as compared: no fragment, no trailing slash, lower-case scheme and host."""
    head, _, _ = url.strip().partition("#")
    scheme, sep, rest = head.partition("://")
    host, slash, path = rest.partition("/")
    return f"{scheme.lower()}{sep}{host.lower()}{slash}{path}".rstrip("/")


def _limits() -> Any:
    """The per-target request cap, as pydantic-ai takes it."""
    from pydantic_ai.usage import UsageLimits

    return UsageLimits(request_limit=REQUEST_LIMIT)


def search_agent(settings: ModelSettings | None = None) -> Any:
    """The agent a target is searched with: the model, web search, and a prompted output.

    `PromptedOutput` rather than a tool output: pydantic-ai forces `tool_choice` for a tool
    output, which the newer Opus and Sonnet models refuse with a 400, and a search run that
    must also end in a forced tool call is the combination least worth discovering live.
    """
    from pydantic_ai import Agent, PromptedOutput
    from pydantic_ai.capabilities import WebSearch

    from longrun.agent.model import bounded_model

    settings = settings or settings_from_env()
    return Agent(
        # No SDK retries and a 180-second timeout, so the worst case printed before a run is
        # the worst case at the wire (M22).
        bounded_model(settings),
        output_type=PromptedOutput(Found),
        instructions=prompts.DISCOVERY,
        capabilities=[WebSearch(max_uses=MAX_SEARCHES_PER_TARGET)],
    )


def discover(target: Target, agent: Any, budget: Budget) -> Discovery:
    """Search for one target's page. Never raises: a failure is the discovery's reason.

    Charged to the discovery's own budget before the call, as `ask` charges a plan's: a
    call that was made and then failed still cost what it cost.
    """
    from longrun.core.models.context import BudgetExceeded

    found = Discovery(target=target)
    try:
        budget.spend_model_call()
    except BudgetExceeded as exc:
        found.reason = str(exc)
        return found
    try:
        run = agent.run_sync(prompt_for(target), usage_limits=_limits())
    except Exception as exc:  # noqa: BLE001 - one target's failure is that target's reason
        if type(exc).__name__ == "UsageLimitExceeded":
            found.spent = True
            found.requests = REQUEST_LIMIT
            found.reason = (
                f"spent its allowance ({REQUEST_LIMIT} requests, {MAX_SEARCHES_PER_TARGET} "
                "searches each) before it answered - not evidence of no page"
            )
        else:
            found.reason = f"{type(exc).__name__}: {exc}"
        return found
    output: Found = run.output
    seen = searched_urls(run.all_messages())
    found.searched = len(seen)
    found.searches, found.search_errors = searches_made(run.all_messages())
    usage = usage_of(run)
    found.requests = int(getattr(usage, "requests", 0) or 0)
    budget.model_tokens_used += int(getattr(usage, "total_tokens", 0) or 0)
    for candidate in output.candidates[:3]:
        if _normal(candidate.url) in seen:
            found.candidates.append(candidate)
        else:
            found.composed.append(candidate.url)
    if not found.candidates:
        found.reason = output.none_found or (
            "every URL the model gave was missing from its search results"
            if found.composed
            else "the search proposed nothing"
        )
    return found


def cached_discover(
    target: Target,
    agent: Any,
    budget: Budget,
    cache: Any,
    *,
    model: str,
    today: date,
) -> Discovery:
    """`discover`, through the user's cache under `discovery.search` for today.

    A second run the same day - after adopting half the candidates, say - replays rather than
    searching again. A failed search is not cached, so it is tried again.
    """
    from longrun.core.data.cache import args_hash, peek

    args = {
        "jurisdiction": target.jurisdiction,
        "extent": target.extent,
        "kinds": sorted(target.kinds),
        "model": model,
        "prompt_version": prompts.VERSION,
    }
    recorded = peek(cache, DISCOVERY_TOOL, args, today)
    if recorded is not None:
        return Discovery(
            target=target,
            candidates=[Candidate.model_validate(c) for c in recorded["candidates"]],
            composed=list(recorded["composed"]),
            reason=recorded.get("reason"),
            searched=int(recorded.get("searched", 0)),
            searches=0,
        )
    found = discover(target, agent, budget)
    if found.candidates or found.composed:
        cache.put(
            DISCOVERY_TOOL,
            args_hash(args),
            today.isoformat(),
            {
                "candidates": [c.model_dump() for c in found.candidates],
                "composed": found.composed,
                "reason": found.reason,
                "searched": found.searched,
                "searches": found.searches,
            },
        )
    return found


def extent_dict(extent: Extent) -> dict[str, Any]:
    """An `Extent` as the plain mapping a target and a row both carry."""
    return extent.model_dump(exclude_none=True, mode="json")


__all__ = [
    "DISCOVERY_TOOL",
    "MANAGER_CLASSES",
    "MAX_SEARCHES_PER_TARGET",
    "REQUEST_LIMIT",
    "Candidate",
    "Discovery",
    "Found",
    "Target",
    "cached_discover",
    "discover",
    "extent_dict",
    "prompt_for",
    "search_agent",
    "searched_urls",
    "searches_made",
    "worst_case",
]
