"""Scope 6.3 in chat: read the profile, propose a change, save one the runner confirmed.

A sentence becomes a *proposal* and nothing else. `profile_set` writes, and only with
`confirmed=true`, which a client sets after the runner has seen the change and said yes -
without it the same call answers what would change. No tool here lowers a safety floor:
`traffic_tolerance` 4 and a water gap past the hard limit are refused by the store.

Nothing here records what a runner thinks of a *route*. That is a label, and this layer never
has a tool for one (ADR 0048).
"""

from __future__ import annotations

from datetime import date
from typing import Any

from longrun.tools.base import ToolSettings, unavailable


def register(server: Any, settings: ToolSettings) -> None:
    @server.tool(name="profile", description="Scope 6.3: what the planner knows you prefer.")
    def profile() -> dict[str, Any]:
        from longrun.core.preferences.standing import load_standing
        from longrun.core.preferences.store import describe_entry, load_profile
        from longrun.core.preferences.wording import AXIS_MEANINGS

        held = load_profile()
        standing = load_standing()
        return {
            "name": "profile",
            "entries": {
                key: {
                    **getattr(held, key).model_dump(mode="json"),
                    "text": describe_entry(getattr(held, key)),
                    "meaning": meaning,
                }
                for key, meaning in AXIS_MEANINGS.items()
            },
            "pacing_from": held.pacing.value.provenance,
            "habits": held.pacing.value.habits.model_dump(mode="json"),
            "safety_floors": standing.floors.model_dump(mode="json"),
            "accepted_roads": len(standing.accepted),
            "place_notes": len(standing.notes),
        }

    @server.tool(
        name="profile_set",
        description=(
            "Scope 6.3: set one profile entry as stated. Answers what would change; writes "
            "only with confirmed=true, after the runner has said yes to that change."
        ),
    )
    def profile_set(
        key: str, value: Any, weight: float | None = None, confirmed: bool = False
    ) -> dict[str, Any]:
        from longrun.core.preferences.standing import floor_note
        from longrun.core.preferences.store import (
            ProfileError,
            describe_entry,
            load_profile,
            save_entry,
            state_entry,
        )

        try:
            held = load_profile()
            stated = state_entry(held, key, value, weight, on=date.today())
            if confirmed:
                save_entry(key, getattr(stated, key))
        except (ProfileError, ValueError) as exc:
            return unavailable("profile_set", str(exc))
        return {
            "name": "profile_set",
            "checked": True,
            "key": key,
            "was": describe_entry(getattr(held, key)),
            "now": describe_entry(getattr(stated, key)),
            "saved": confirmed,
            "floor": floor_note(key, getattr(stated, key).value),
        }

    @server.tool(
        name="profile_say",
        description=(
            "Scope 6.3: read what the runner said into one proposed profile change. Saves "
            "nothing: show it to them, and call profile_set with confirmed=true on a yes."
        ),
    )
    def profile_say(statement: str) -> dict[str, Any]:
        from longrun.agent.model import ModelFailed, settings_from_env
        from longrun.agent.profile_updates import apply, propose
        from longrun.core.preferences.standing import floor_note
        from longrun.core.preferences.store import ProfileError, describe_entry, load_profile

        held = load_profile()
        if not settings_from_env().available:
            return unavailable(
                "profile_say",
                "no model is configured to read a sentence; profile_set takes the entry itself",
            )
        try:
            update = propose(statement, held)
        except ModelFailed as exc:
            return unavailable("profile_say", f"{exc}; nothing was read")
        if update is None:
            return unavailable("profile_say", "nothing in that is a profile entry")
        try:
            stated = apply(held, update, on=date.today())
        except (ProfileError, ValueError) as exc:
            return unavailable("profile_say", f"read as {update.axis}, which was refused: {exc}")
        return {
            "name": "profile_say",
            "checked": True,
            "key": update.axis,
            "value": update.value,
            "weight": update.weight,
            "because": update.because,
            "was": describe_entry(getattr(held, update.axis)),
            "now": describe_entry(getattr(stated, update.axis)),
            "saved": False,
            "floor": floor_note(update.axis, getattr(stated, update.axis).value),
        }


__all__ = ["register"]
