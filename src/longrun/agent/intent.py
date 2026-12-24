"""Scope 8.1 step 1: a sentence becomes structured constraints.

The one call site with no deterministic fallback, and ADR 0015 says so plainly: a
structured request works without a model, and a sentence does not. That is degrading to
*less*, honestly, rather than to something invented.

Place names are left as names. This call site does not know where anything is, and a model
guessing coordinates would produce a plan for somewhere nobody asked about - `geocode`
resolves them afterwards, and can say when it could not. `planning.read_say` turns the
result into the same fields a request file has, so a sentence and a flag are read alike.
"""

from __future__ import annotations

from datetime import date as date_type
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from longrun.agent import prompts
from longrun.agent.model import ask, build_agent

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import Budget


class Override(BaseModel):
    """One preference the request changes for this run and no other (scope 6.1, 6.3)."""

    axis: str = Field(description="The preference, or one part of it, like `sun.hot`.")
    value: float | bool | str = Field(description="What it is for this run.")


class Intent(BaseModel):
    """What a request said, before anything is resolved or defaulted.

    Every field is optional, and that is the point: an unstated constraint must arrive as
    `None` and not as a plausible default, because a default invented here becomes a
    constraint the runner never asked for and will not see.
    """

    start_name: str | None = Field(None, description="Where the run starts, as written.")
    end_name: str | None = Field(None, description="Where it ends, as written.")
    via_names: list[str] = Field(default_factory=list)
    loop: bool = Field(False, description="True when it returns to the start.")
    date: date_type | None = None
    start_time: str | None = Field(None, description="HH:MM, only if the request said one.")
    start_window: str | None = Field(
        None, description="HH:MM-HH:MM, when the request gave a range of start times."
    )
    earliest_start: str | None = Field(
        None, description="HH:MM: the run may not start before this."
    )
    arrive_by: str | None = Field(
        None, description="HH:MM, or YYYY-MM-DDTHH:MM when it falls on another day."
    )
    total_budget_min: int | None = Field(
        None, gt=0, description="Minutes the whole run may take, only if the request said."
    )
    target_km: float | None = None
    min_km: float | None = Field(None, description="Lower end, when a range was given.")
    max_km: float | None = Field(None, description="Upper end, when a range was given.")
    overrides: list[Override] = Field(
        default_factory=list, description="Preferences the request changes for this run."
    )
    avoid: list[str] = Field(default_factory=list, description="Named things to keep off.")
    notes: str | None = Field(None, description="Anything said that no field above holds.")

    @property
    def distance(self) -> str | None:
        """The distance as `planning.build_request` reads one: `30`, or `28-32`."""
        if self.min_km is not None and self.max_km is not None:
            return f"{self.min_km:g}-{self.max_km:g}"
        target = self.target_km or self.max_km or self.min_km
        return None if target is None else f"{target:g}"

    @property
    def override_values(self) -> dict[str, float | bool | str]:
        return {each.axis: each.value for each in self.overrides}


def parse(text: str, *, today: date_type, budget: Budget | None = None) -> Intent | None:
    """Read a request, or return `None` when there is no model to read it with."""
    from longrun.agent.model import ModelUnavailable

    try:
        agent = build_agent(Intent, prompts.INTENT)
    except ModelUnavailable:
        return None
    return ask(agent, f"Today is {today.isoformat()}.\n\nRequest: {text}", budget=budget)


__all__ = ["Intent", "Override", "parse"]
