"""Scope 6.3: a conversational statement becomes a *proposed* profile entry.

Proposed, never applied. Scope 6.3 requires the runner to confirm before anything is
saved, so this module returns a proposal and writes nothing at all. `longrun profile say`
and the `profile_say` tool show one and ask; `state_entry` is what a yes goes through.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from longrun.agent import prompts
from longrun.agent.model import ask, build_agent
from longrun.core.preferences.wording import AXIS_MEANINGS, NO_WEIGHT

if TYPE_CHECKING:  # pragma: no cover
    from pathlib import Path

    from longrun.core.models.context import Budget
    from longrun.core.models.profile import PreferenceProfile

#: The axes a statement may touch. Safety floors are absent on purpose: scope 6.3 puts
#: them outside the profile and `floors.py` refuses to lower them, so a model proposing
#: one would be proposing something the store is built to reject.
SETTABLE = tuple(AXIS_MEANINGS)


class ProposedUpdate(BaseModel):
    """One change, with the words that prompted it."""

    axis: str = Field(description="The profile key this is about.")
    value: Any = Field(description="The value to set, in the shape that key takes.")
    weight: float | None = Field(
        default=None,
        description=(
            "How strongly, from -1 to 1, only when they said so. For surface, traffic_tolerance, "
            "stops_tolerance, darkness_tolerance, grade and the gaps: 1 makes going past it count "
            "double, -1 not at all. Leave out for the rest."
        ),
    )
    because: str = Field(description="The part of what they said that this came from.")


def propose(
    statement: str, profile: PreferenceProfile, *, budget: Budget | None = None
) -> ProposedUpdate | None:
    """Read a statement, or return `None`: nothing in it is a preference, or no model is set.

    Raises `ModelFailed` when a configured model did not answer, which says nothing about
    what the runner said.
    """
    from longrun.agent.model import ModelUnavailable

    try:
        agent = build_agent(ProposedUpdate, prompts.PROFILE_UPDATE)
    except ModelUnavailable:
        return None

    current = "; ".join(
        f"{axis} = {_shape(getattr(profile, axis).value)} ({AXIS_MEANINGS[axis]})"
        for axis in SETTABLE
    )
    answer = ask(
        agent,
        f"Settable axes: {', '.join(SETTABLE)}.\nCurrent: {current}\n\nThey said: {statement}",
        budget=budget,
        must=True,
    )
    if answer is None or answer.axis not in SETTABLE:
        # An axis outside the list is a proposal about something that is not a preference -
        # a safety floor, usually - and the honest answer is no proposal rather than a
        # write the store would refuse three layers down.
        return None
    if answer.axis in NO_WEIGHT:  # its strength is in the value, where the model put it too
        return answer.model_copy(update={"weight": None})
    return answer


def apply(profile: PreferenceProfile, update: ProposedUpdate, *, on: Any) -> PreferenceProfile:
    """The profile a **confirmed** proposal makes, as `stated`. `save_entry` writes it.

    Through `state_entry`, which validates what a model wrote: a value the axis does not
    take is a `ProfileError`, and one past a safety floor is a `FloorViolation`.
    """
    from longrun.core.preferences.store import state_entry

    return state_entry(profile, update.axis, update.value, update.weight, on=on)


@dataclass(frozen=True)
class Read:
    """A sentence read into one proposed change, or why there is none."""

    #: `profile_set`'s arguments, with what the entry was and would be.
    proposal: dict[str, Any] = field(default_factory=dict)
    reason: str | None = None


def read_words(statement: str, *, on: Any, profile_path: Path | None = None) -> Read:
    """`propose` and `apply` for a surface that shows the answer and saves nothing."""
    from longrun.agent.model import ModelFailed, settings_from_env
    from longrun.core.preferences.remarks import profile_in_use
    from longrun.core.preferences.standing import floor_note, standing_dir
    from longrun.core.preferences.store import ProfileError, describe_entry, load_profile

    if not settings_from_env().available:
        return Read(
            reason="no model is configured to read a sentence; `longrun profile set` and "
            "profile_set take the entry itself"
        )
    held = profile_in_use(profile_path)
    try:
        update = propose(statement, held)
    except ModelFailed as exc:
        return Read(reason=f"{exc}; nothing was read")
    if update is None:
        return Read(reason="nothing in that is a profile entry")
    try:
        stated = apply(load_profile(profile_path), update, on=on)
    except (ProfileError, ValueError) as exc:
        return Read(reason=f"read as {update.axis}, which was refused: {exc}")
    now = getattr(stated, update.axis)
    return Read(
        {
            "key": update.axis,
            "value": update.value,
            "weight": update.weight,
            "because": update.because,
            "was": describe_entry(getattr(held, update.axis)),
            "now": describe_entry(now),
            "floor": floor_note(update.axis, now.value, standing_dir(profile_path)),
        }
    )


def _shape(value: Any) -> Any:
    return value.model_dump() if hasattr(value, "model_dump") else value


__all__ = ["SETTABLE", "ProposedUpdate", "Read", "apply", "propose", "read_words"]
