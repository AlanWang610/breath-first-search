"""Tier-4 extraction's model call: the fifth call site, made from the layer that owns them.

Scope 4.1 puts the model at fixed points in `agent/`, and `model.py` is "one place where a
model is built, and one place where a call is charged for". Tier 4 was the exception:
`adapters/extraction/model.py` imported `longrun.agent` itself, an upward import from the
adapter layer that no test watched. Since M22.6 it is handed a reader instead - built here,
injected by `runtime.plan_extractor` - and `test_layering` holds `adapters/` to it.

`None` when no model is configured, which the extractor reports as a skip (ADR 0047 §4):
nothing was tried, nothing was spent, and a recorded reading still replays.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from longrun.adapters.extraction.model import Extraction
from longrun.agent import prompts
from longrun.agent.model import ModelSettings, ModelUnavailable, ask, build_agent, settings_from_env

if TYPE_CHECKING:  # pragma: no cover
    from longrun.adapters.extraction.model import Reader


def page_reader(settings: ModelSettings | None = None, *, agent: Any = None) -> Reader | None:
    """A `read(prompt, budget)` for `ModelExtractor`, or `None` with no model configured.

    `agent` is for a test handing in a `TestModel` or `FunctionModel` agent; production
    builds one from `settings`, which default to the environment. The reader charges tier
    4's own pool (`ask(site="extraction")`, M22.2) and says which model it is, so a recorded
    reading can say which model and which wording read it (M22.10).
    """
    settings = settings or settings_from_env()
    if agent is None:
        if not settings.available:
            # Asked before `build_agent`, which imports pydantic-ai first: every plan asks
            # for a reader (M22.11), and one with no key should not pay for the import.
            return None
        try:
            # Bounded: a recording states its readings up front, and an SDK retry would
            # be a second reading nothing counted (M22).
            agent = build_agent(Extraction, prompts.EXTRACTION, settings, bounded=True)
        except ModelUnavailable:
            return None

    def read(prompt: str, budget: Any) -> Extraction | None:
        answer = ask(agent, prompt, budget=budget, site="extraction")
        return answer if isinstance(answer, Extraction) else None

    read.model = settings.name  # type: ignore[attr-defined]
    read.prompt_version = prompts.VERSION  # type: ignore[attr-defined]
    return read


def unavailable_reason(settings: ModelSettings | None = None) -> str:
    """Why tier 4 cannot read a page in this process, for the extractor's skip."""
    return (settings or settings_from_env()).missing_reason


__all__ = ["page_reader", "unavailable_reason"]
