"""One place where a model is built, and one place where a call is charged for.

Scope 4.1: "the LLM is called at fixed points with structured outputs (Pydantic schemas,
or Pydantic AI as the call wrapper)". Pydantic AI, for the reason ADR 0015 gives - it
carries `TestModel`, `FunctionModel` and a global `ALLOW_MODEL_REQUESTS` that makes "a test
called a model" a loud, specific failure rather than a slow one.

Every call site goes through `ask`, which does three things and nothing else: charge the
budget *before* the call, run it, and turn any failure into `None`. `None` is what every
call site degrades on, and ADR 0015 requires each of them to have somewhere to degrade to -
so a model that is absent, refusing, over budget or wrong costs a plan its enrichment and
never its plan.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from longrun.core.models.coverage import HOW_TO_SET

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import Budget

#: Read at call time, never at import - `conftest._clear_longrun_env`'s rule, and the
#: reason `adapters/keys.py` gives: a module-level read makes the value a property of when
#: the process started.
MODEL_ENV_VAR = "LONGRUN_MODEL"
KEY_ENV_VAR = "ANTHROPIC_API_KEY"

#: Tier-4 extraction does not get a better model, because it does not get a better
#: outcome: `MAX_EXTRACTION_CONFIDENCE = 0.5` caps what any model may claim there.
DEFAULT_MODEL = "anthropic:claude-sonnet-5"

#: The SDK retries a billed call is allowed, for the two sites whose spend is stated up
#: front - discovery and tier-4 reading (M22). None: the Anthropic SDK retries a timed-out
#: request twice by default, below where pydantic-ai counts requests, and each retry can run
#: its own server-side searches. M22's second live discovery timed out after ten minutes,
#: and what it cost could not be stated because of exactly this.
BOUNDED_RETRIES = 0

#: Seconds one bounded request may take before it fails. Long enough for a search turn of
#: two searches or a reading of a 60,000-character page; short enough that a hung request
#: fails in three minutes instead of the SDK's ten.
BOUNDED_TIMEOUT_S = 180.0


class ModelUnavailable(RuntimeError):
    """No model is configured, and the caller asked for one anyway."""


class ModelFailed(RuntimeError):
    """A configured model was asked and gave no answer. Not the same as answering "nothing"."""


@dataclass(frozen=True)
class ModelSettings:
    """What to call and whether it can be called at all."""

    name: str = DEFAULT_MODEL
    key: str | None = None

    @property
    def available(self) -> bool:
        return bool(self.key)

    @property
    def missing_reason(self) -> str:
        # Five: `intent`, `tradeoffs`, `profile_updates`, tier-4 `extraction`, and since M34
        # the imagery `spot_check` (ADR 0083), whose deterministic path is not to look. Scope
        # §4.1's fifth, `questions`, wrote the in-context preference question, and went when
        # the runner decided the planner never asks (ADR 0067). The count is printed on every
        # plan produced without a key, so it has to be counted again whenever one changes.
        return (
            f"{KEY_ENV_VAR} is not set; the five LLM call sites degrade to their "
            f"deterministic paths (ADR 0015); {HOW_TO_SET}"
        )


def settings_from_env(env: dict[str, str] | None = None) -> ModelSettings:
    source = os.environ if env is None else env
    return ModelSettings(
        name=source.get(MODEL_ENV_VAR, "").strip() or DEFAULT_MODEL,
        key=source.get(KEY_ENV_VAR, "").strip() or None,
    )


def build_agent[T](
    output_type: type[T],
    instructions: str,
    settings: ModelSettings | None = None,
    *,
    bounded: bool = False,
) -> Any:
    """A pydantic-ai agent with a structured output type.

    Imported inside the function: `pydantic-ai` is the `agent` extra and `core/` must
    import on a bare `uv sync`, so nothing above may pay for it at import time either.

    `bounded` gives the agent a client with no SDK retries and a fixed timeout
    (`bounded_model`) - for a site whose worst-case spend is stated before it runs.
    """
    from pydantic_ai import Agent

    settings = settings or settings_from_env()
    if not settings.available:
        raise ModelUnavailable(settings.missing_reason)
    model = bounded_model(settings) if bounded else settings.name
    return Agent(model, output_type=output_type, instructions=instructions)


def bounded_model(settings: ModelSettings, timeout_s: float = BOUNDED_TIMEOUT_S) -> Any:
    """The configured model on a client that never retries and gives up after a timeout.

    Only an Anthropic model is bounded here - it is the only provider this project names.
    Another provider's model is returned as its name, unbounded, and the caller's stated
    worst case would then not hold; `is_bounded` says which.
    """
    if not settings.name.startswith("anthropic:"):
        return settings.name
    from anthropic import AsyncAnthropic
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.providers.anthropic import AnthropicProvider

    client = AsyncAnthropic(api_key=settings.key, max_retries=BOUNDED_RETRIES, timeout=timeout_s)
    return AnthropicModel(
        settings.name.removeprefix("anthropic:"),
        provider=AnthropicProvider(anthropic_client=client),
    )


def ask(
    agent: Any,
    prompt: str | Sequence[Any],
    *,
    budget: Budget | None = None,
    site: Literal["plan", "extraction", "spot_check"] = "plan",
    must: bool = False,
) -> Any | None:
    """Run one call at a fixed call site, or return `None`.

    The budget is charged **before** the call, not after: a call that was made and then
    failed still cost what it cost, and a counter that only records successes understates
    exactly the runs a reader would want to look at.

    `site` says which pool pays (M22.2). Tier-4 extraction has its own, so a route through
    four uncovered parks cannot spend the calls the trade-off sentences need, and so has the
    imagery spot-check (ADR 0083); the plan's own sites share the other. A `prompt` is text,
    or text and a picture in the sequence pydantic-ai takes.

    `must` raises `ModelFailed` instead, for a caller with nothing to say but the answer.
    """
    from longrun.core.models.context import BudgetExceeded

    if budget is not None:
        try:
            if site == "extraction":
                budget.spend_extraction_call()
            elif site == "spot_check":
                budget.spend_spot_check()
            else:
                budget.spend_model_call()
        except BudgetExceeded:
            return None
    try:
        result = agent.run_sync(prompt)
    except Exception as exc:  # noqa: BLE001 - an enrichment may not take a plan down
        if must:
            raise ModelFailed(f"the model did not answer ({type(exc).__name__})") from exc
        return None
    if budget is not None:
        budget.model_tokens_used += _tokens(result)
    return result.output


def usage_of(result: Any) -> Any | None:
    """A run's usage record, or `None`.

    pydantic-ai has spelled this both ways: `result.usage()` before 2.x and a `usage`
    property since. Calling the property raised a `TypeError` that the old `_tokens`
    swallowed, so every live plan until M28 recorded `model_tokens_used: 0` - and the
    stubs in the tests were methods, so nothing noticed.
    """
    try:
        usage = result.usage
        return usage() if callable(usage) else usage
    except Exception:  # noqa: BLE001 - usage reporting is not worth a failed plan
        return None


def _tokens(result: Any) -> int:
    """Whatever the provider reported, or nothing. Recorded, never capped.

    Refusing a long answer halfway through is a worse failure than an expensive one, so
    this is a number for the manifest rather than a limit for the loop.
    """
    return int(getattr(usage_of(result), "total_tokens", 0) or 0)


__all__ = [
    "BOUNDED_RETRIES",
    "BOUNDED_TIMEOUT_S",
    "DEFAULT_MODEL",
    "KEY_ENV_VAR",
    "MODEL_ENV_VAR",
    "ModelFailed",
    "ModelSettings",
    "ModelUnavailable",
    "ask",
    "bounded_model",
    "build_agent",
    "settings_from_env",
    "usage_of",
]
