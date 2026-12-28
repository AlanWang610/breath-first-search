"""Scope 6.3 in chat: read the profile, propose a change, save one the runner confirmed.

A sentence becomes a *proposal* and nothing else. `profile_set` writes, and only with
`confirmed=true`, which a client sets after the runner has seen the change and said yes -
without it the same call answers what would change. No tool here lowers a safety floor:
`traffic_tolerance` 4 and a water gap past the hard limit are refused by the store.

`feedback` keeps what a runner says after a run (ADR 0095): too hilly, more shade, how long it
took. It counts once two runs agree, and only to settle a draw. That is not a label. A label is a
person's verdict on a *plan* or a choice between two lines, it is kept in another place, and this
layer never has a tool for one (ADR 0048).
"""

from __future__ import annotations

from datetime import date
from typing import Any

from longrun.tools.base import ToolSettings, unavailable


def register(server: Any, settings: ToolSettings) -> None:
    @server.tool(name="profile", description="Scope 6.3: what the planner knows you prefer.")
    def profile() -> dict[str, Any]:
        from longrun.core.preferences.remarks import inferred_lines, profile_in_use
        from longrun.core.preferences.standing import load_standing
        from longrun.core.preferences.store import describe_entry
        from longrun.core.preferences.wording import AXIS_MEANINGS, WEIGHT_MEANINGS, WEIGHT_SCALE

        held = profile_in_use()
        standing = load_standing()
        return {
            "name": "profile",
            "entries": {
                key: {
                    **getattr(held, key).model_dump(mode="json"),
                    "text": describe_entry(getattr(held, key)),
                    "meaning": meaning,
                    "weight_means": WEIGHT_MEANINGS.get(key),
                }
                for key, meaning in AXIS_MEANINGS.items()
            },
            "weights": f"How much each counts {WEIGHT_SCALE}.",
            "pacing_from": held.pacing.value.provenance,
            "inferred_from_remarks": inferred_lines(held),
            "noted_from_remarks": [
                line
                for line in inferred_lines(held, noted=True)
                if line not in inferred_lines(held)
            ],
            "unread": list(standing.unread),
            "habits": held.pacing.value.habits.model_dump(mode="json"),
            "safety_floors": standing.floors.model_dump(mode="json"),
            "accepted_roads": len(standing.accepted),
            "place_notes": len(standing.notes),
        }

    @server.tool(
        name="profile_set",
        description=(
            "Scope 6.3: set one profile entry as stated. `weight`, -1 to 1, is how much going past "
            "it counts between two lines (`profile` says for which entries). Answers what would "
            "change; writes only with confirmed=true, after the runner has said yes to that change."
        ),
    )
    def profile_set(
        key: str, value: Any, weight: float | None = None, confirmed: bool = False
    ) -> dict[str, Any]:
        from longrun.core.preferences.remarks import profile_in_use
        from longrun.core.preferences.standing import floor_note
        from longrun.core.preferences.store import (
            ProfileError,
            describe_entry,
            load_profile,
            save_stated,
            state_entry,
        )

        try:
            held = profile_in_use()
            if confirmed:
                stated = save_stated(key, value, weight, on=date.today())
            else:
                stated = state_entry(load_profile(), key, value, weight, on=date.today())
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
        name="profile_keep",
        description=(
            'Scope 6.3, "keep that": make the preferences one stored plan was run with, for that '
            "run only, the runner's standing ones. Answers what would change; writes only with "
            "confirmed=true, after the runner has said yes to that change."
        ),
    )
    def profile_keep(plan_path: str, confirmed: bool = False) -> dict[str, Any]:
        from pathlib import Path

        from longrun.agent.edits import load_plan
        from longrun.core.preferences.remarks import profile_in_use
        from longrun.core.preferences.standing import floor_note
        from longrun.core.preferences.store import (
            describe_entry,
            load_profile,
            save_entry,
            state_overrides,
        )

        try:
            held = profile_in_use()
            overrides = load_plan(Path(plan_path)).request.overrides
            stated, kept = state_overrides(load_profile(), overrides, on=date.today())
            for key in kept if confirmed else ():
                save_entry(key, getattr(stated, key))
        except (OSError, ValueError) as exc:
            return unavailable("profile_keep", str(exc))
        return {
            "name": "profile_keep",
            "checked": True,
            "changes": [
                {
                    "key": key,
                    "was": describe_entry(getattr(held, key)),
                    "now": describe_entry(getattr(stated, key)),
                    "floor": floor_note(key, getattr(stated, key).value),
                }
                for key in kept
            ],
            "saved": confirmed and bool(kept),
        }

    @server.tool(
        name="profile_floor",
        description=(
            "Scope 6.3: make one safety floor stricter on every plan: wbgt_hard_c, lts_hard, "
            "crossing_hard_speed_kph or dry_gap_hard_min. A stricter limit is a lower number, and "
            "one that would loosen it is refused. Answers what would change; writes only with "
            "confirmed=true, after the runner has said yes: no tool takes it back."
        ),
    )
    def profile_floor(name: str, value: float, confirmed: bool = False) -> dict[str, Any]:
        from longrun.core.preferences.floors import past_a_floor
        from longrun.core.preferences.standing import load_floors, raise_floor
        from longrun.core.preferences.store import load_profile

        try:
            was = load_floors()
            now = raise_floor(name, value, save=confirmed)
            held = load_profile()
        except (OSError, ValueError) as exc:
            return unavailable("profile_floor", str(exc))
        said = [
            past_a_floor(key, getattr(held, key).value, now)
            for key in ("water_gap_max_min", "traffic_tolerance")
        ]
        return {
            "name": "profile_floor",
            "checked": True,
            "floor": name,
            "was": getattr(was, name),
            "now": getattr(now, name),
            "saved": confirmed,
            "preferences": [line for line in said if line],
        }

    @server.tool(
        name="profile_say",
        description=(
            "Scope 6.3: read what the runner said into one proposed profile change. Saves "
            "nothing: show it to them, and call profile_set with confirmed=true on a yes."
        ),
    )
    def profile_say(statement: str) -> dict[str, Any]:
        from longrun.agent.profile_updates import read_words

        read = read_words(statement, on=date.today())
        if read.reason is not None:
            return unavailable("profile_say", read.reason)
        return {"name": "profile_say", "checked": True, "saved": False, **read.proposal}

    @server.tool(
        name="feedback",
        description=(
            "Scope 6.3: what the runner volunteered about a run they did from a stored plan; "
            "never ask for it. `said` maps a topic to a word: " + _vocabulary() + ". What is said "
            "raises no flag. Two finish times that agree do move the pace, and flags that read "
            "the clock can follow. Answers "
            "what it would infer and what was said before; saves only with confirmed=true, after "
            "the runner has said yes."
        ),
    )
    def feedback(
        plan_path: str,
        said: dict[str, str] | None = None,
        km: str | None = None,
        temp_c: float | None = None,
        took: str | None = None,
        finished: str | None = None,
        started: str | None = None,
        recording_path: str | None = None,
        ran_on: date | None = None,
        words: str | None = None,
        note: str | None = None,
        note_km: float | None = None,
        note_effect: str = "avoid",
        confirmed: bool = False,
    ) -> dict[str, Any]:
        """`km` is a stretch such as "3-5"; `took` is H:MM, `finished` and `started` HH:MM."""
        from pathlib import Path

        from longrun.agent.edits import load_plan
        from longrun.agent.profile_updates import read_words
        from longrun.core.preferences.feedback import Account, plan_as_run, read, spoken, tell
        from longrun.core.preferences.remarks import load_remarks
        from longrun.runtime import today_at

        try:
            plan = load_plan(Path(plan_path))
            before = spoken(load_remarks(), plan)
            file = None
            if recording_path is not None:
                file = (Path(recording_path).name, Path(recording_path).read_bytes())
            account = Account(
                said=said or {},
                km=km,
                temp_c=temp_c,
                took=took,
                finished=finished,
                started=started,
                recording=file,
                ran_on=ran_on,
                words=words,
                note=note,
                note_km=note_km,
                note_effect=note_effect,
            )
            if account == Account():
                return {"name": "feedback", "checked": True, "saved": False, "said_before": before}
            then = plan_as_run(Path(plan_path), ran_on)
            told = tell(read(then, account, today=today_at(plan.route.points[0])), save=confirmed)
        except (OSError, ValueError) as exc:
            return unavailable("feedback", str(exc))
        out: dict[str, Any] = {
            "name": "feedback",
            "checked": True,
            "saved": told.saved,
            "heard": told.remark.lines(),
            "infers": told.changes,
            "not_counted": told.unmoved,
            "note": None if told.note is None else told.note.id,
            "said_before": before,
        }
        if words:
            # A change read from words is stated, so it is `profile_set`'s to save.
            found = read_words(words, on=today_at(plan.route.points[0]))
            out["proposed"] = found.proposal or None
            out["words"] = found.reason
        return out

    @server.tool(
        name="undo_inferred",
        description=(
            "Scope 6.3: take back what was inferred from the runner's remarks after runs, for one "
            "entry or topic or for all. Writes only with confirmed=true."
        ),
    )
    def undo_inferred(what: str | None = None, confirmed: bool = False) -> dict[str, Any]:
        from longrun.core.preferences import remarks

        try:
            lines = (
                remarks.undo_inferred(what)
                if confirmed
                else remarks.inferred_lines(
                    remarks.profile_in_use(), only=remarks.axes_named(what), noted=True
                )
            )
        except ValueError as exc:
            return unavailable("undo_inferred", str(exc))
        return {"name": "undo_inferred", "checked": True, "saved": confirmed, "undone": lines}


def _vocabulary() -> str:
    from longrun.core.preferences.remarks import TOPICS

    return ", ".join(f"{t.key} ({t.down} or {t.up})" for t in TOPICS.values())


__all__ = ["register"]
