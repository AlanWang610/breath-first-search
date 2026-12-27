"""The plan list, the preference panel, the chat pane and what was loaded (scope 10.3).

The last four bullets of scope 10.3 as endpoints, kept out of `app.py` for the reason
`planning.py` gives: they are one surface. The same three rules hold. A plan is addressed by
**an id and never a path** (ADR 0036). Anything that changes a plan is a job. And each has a
command already: `longrun refresh`, `versions`, `diff`, `export`, `chat`, `feedback` and
`region-status`.

**Reading a message changes nothing.** `messages` answers with proposals, and a proposal only
does something when it comes back to `actions` - or, for a preference, to `PUT /api/profile`,
which is the runner pressing Save (scope 6.3, ADR 0086). There is no endpoint that does both.
"""

from __future__ import annotations

import json
from datetime import date as date_type
from datetime import time as time_type
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Base64Bytes, BaseModel, Field

from longrun.agent.chat import Proposal, Reply, Selection, Turn

# At module level because FastAPI resolves a handler's annotations from its module's globals.
# Not a cycle: `app.py` imports this module inside `create_app`.
from longrun.api.app import JobView, _plan_path, _receipt
from longrun.api.body import Body
from longrun.core.plan.versions import PlanVersion

if TYPE_CHECKING:  # pragma: no cover
    from fastapi import FastAPI

    from longrun.jobs.runner import JobRunner


class StatedPreference(Body):
    """What one axis becomes. Part of a compound value is enough: `{"cool": 0}` for sun."""

    value: Any
    weight: float | None = Field(default=None, description="Left out, it stays as it is.")


class RefreshRequest(Body):
    date: date_type = Field(description="The day to score the line for.")
    start: time_type | None = Field(default=None, description="HH:MM; the plan's own if absent.")
    every: bool = Field(default=False, description="Re-run every scorer, not the dated ones.")
    saved_profile: bool = Field(
        default=False, description="Score against the profile as it is saved now."
    )


class Message(Body):
    text: str = Field(min_length=1, max_length=2000)
    selection: Selection | None = Field(default=None, description='What "this" means.')
    history: list[Turn] = Field(default_factory=list, max_length=20)


class SaidAbout(Body):
    """One direction on one topic: `GET .../feedback` lists the topics and their two words."""

    topic: str
    way: str
    km: str | None = Field(default=None, description="A stretch, as '3-5'. Absent: the whole run.")
    temp_c: float | None = Field(default=None, description="For sun; the plan's own if absent.")


class Recording(Body):
    name: str = Field(max_length=255, description="With its .fit, .gpx or .tcx ending.")
    #: Base64, so that this is one JSON body like every other. 30 MB of file at the most.
    data: Base64Bytes = Field(max_length=40_000_000)


class RunFeedback(Body):
    """What a runner volunteers about a run (ADR 0095): `longrun feedback`'s options."""

    said: list[SaidAbout] = Field(default_factory=list, max_length=50)
    took: str | None = Field(default=None, description="H:MM or H:MM:SS, start to finish.")
    finished: str | None = Field(default=None, description="HH:MM, instead of `took`.")
    started: str | None = None
    recording: Recording | None = None
    ran_on: date_type | None = Field(default=None, description="The plan's day if absent.")
    words: str | None = Field(default=None, max_length=2000)
    note: str | None = Field(default=None, max_length=2000)
    note_km: float | None = None
    note_effect: Literal["avoid", "good", "note"] = "avoid"


class VersionView(BaseModel):
    """One version of a plan, as the plan list prints it."""

    number: int
    current: bool
    written_at: str
    date: str | None = None
    #: The clock at the start line. Two versions of one line often differ in nothing else.
    start: str | None = None
    length_m: float | None = None
    hard: int = 0
    soft: int = 0
    #: Segments a scorer could not place, which are no flags and must not read as none.
    unverified: int = 0
    readable: bool = True


def register(app: FastAPI, jobs: JobRunner, plans: Path) -> None:
    """Add these routes to `app`. Called by `create_app`, before the page is mounted at `/`."""
    import anyio
    from fastapi import HTTPException, Response
    from fastapi.responses import JSONResponse

    async def off_loop(work: Any, *args: Any) -> Any:
        return await anyio.to_thread.run_sync(work, *args)

    def _stored_at(plan_id: str) -> Path:
        path = _plan_path(plans, plan_id)
        if path is None:
            raise HTTPException(status_code=404, detail=f"no stored plan {plan_id!r}")
        return path

    def _started(plan_id: str, path: Path, work: Any) -> JobView:
        job_id = jobs.submit(work, changes=str(path))
        return JobView(job_id=job_id, status=jobs.status(job_id), plan_id=plan_id)

    # --- the preference panel -------------------------------------------------------

    @app.get("/api/profile/axes")
    async def read_axes() -> dict[str, Any]:
        """What each preference means and may be, and the floors none of them can loosen."""
        from longrun.core.preferences.describe import describe_axes, describe_floors
        from longrun.core.preferences.standing import load_floors

        return {
            "axes": [axis.model_dump() for axis in describe_axes()],
            "floors": [floor.model_dump() for floor in describe_floors(load_floors())],
        }

    @app.put("/api/profile/{key}", response_model=None)
    async def state_preference(key: str, stated: StatedPreference) -> JSONResponse:
        """Save one preference as `stated`, and return the profile as it now is.

        `X-Longrun-Notes` says when one of the runner's own floors is stricter than it.
        """
        from longrun.core.preferences.floors import FloorViolation
        from longrun.core.preferences.store import ProfileError

        try:
            saved, said = await off_loop(_state, key, stated)
        except (FloorViolation, ProfileError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return JSONResponse(saved, headers={"X-Longrun-Notes": json.dumps([said] if said else [])})

    @app.delete("/api/profile/inferred")
    async def undo_inferred(what: str | None = None) -> dict[str, Any]:
        """Take back what remarks after runs inferred, for one entry or for all (ADR 0095)."""
        from longrun.core.preferences.store import ProfileError

        try:
            undone: dict[str, Any] = await off_loop(_undo_inferred, what)
        except ProfileError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return undone

    # --- after a run ----------------------------------------------------------------

    @app.get("/api/plans/{plan_id}/feedback")
    async def read_feedback(plan_id: str) -> dict[str, Any]:
        """What can be said about a run of this plan, and what was."""
        found: dict[str, Any] = await off_loop(_feedback, _stored_at(plan_id))
        return found

    @app.post("/api/plans/{plan_id}/feedback", status_code=201)
    async def give_feedback(plan_id: str, given: RunFeedback) -> dict[str, Any]:
        """Keep what the runner said, and say what it comes to.

        `words` come back as a `proposal`, which is saved by `PUT /api/profile/{key}` and not here.
        """
        path = _stored_at(plan_id)
        try:
            told: dict[str, Any] = await off_loop(_give_feedback, path, given)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return told

    @app.delete("/api/plans/{plan_id}/feedback")
    async def delete_feedback(plan_id: str) -> dict[str, Any]:
        """Delete everything said about this plan's runs."""
        from longrun.core.preferences.store import ProfileError

        path = _stored_at(plan_id)
        try:
            left: dict[str, Any] = await off_loop(_delete_feedback, path)
        except ProfileError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return left

    # --- the plan list --------------------------------------------------------------

    @app.post("/api/plans/{plan_id}/refresh", status_code=202)
    async def refresh_plan(plan_id: str, asked: RefreshRequest) -> JobView:
        """Re-score a stored plan for a day, keeping its line."""
        path = _stored_at(plan_id)
        return _started(plan_id, path, lambda report: _refresh(path, plan_id, asked, report))

    @app.get("/api/plans/{plan_id}/versions")
    async def read_versions(plan_id: str) -> list[VersionView]:
        """Every kept version, oldest first; the last is the plan itself."""
        views: list[VersionView] = await off_loop(_versions, _stored_at(plan_id))
        return views

    @app.get("/api/plans/{plan_id}/diff")
    async def diff_plan(
        plan_id: str, a: int | None = None, b: int | None = None, other: str | None = None
    ) -> dict[str, Any]:
        """`route_diff` between two versions, or between this plan and another one.

        With nothing named, the version before the current one against the current one. With
        `other`, that plan is the second side.
        """
        first = _stored_at(plan_id)
        second = _stored_at(other) if other else first
        try:
            compared: dict[str, Any] = await off_loop(_diff, first, second, a, b)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return compared

    @app.get("/api/plans/{plan_id}/export/{fmt}")
    async def export(
        plan_id: str,
        fmt: Literal["md", "html", "gpx", "fit", "tcx"],
        version: int | None = None,
        parts: Literal["1", "auto"] = "1",
    ) -> Any:
        """The plan as a file to keep: a sheet, or a course for a watch. `parts=auto` is a FIT or
        TCX in as many files as keep every turn, zipped where that is more than one."""
        path = _stored_at(plan_id)
        try:
            made = await off_loop(_export, path, fmt, version, parts)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return Response(
            content=made.body,
            media_type=made.media_type,
            headers={
                "Content-Disposition": f'attachment; filename="{made.filename}"',
                # What the file could not hold - "this course has no turns" - which a download
                # would otherwise swallow. JSON because a header is one line of ASCII.
                "X-Longrun-Notes": json.dumps(list(made.notes)),
            },
        )

    @app.get("/api/plans/{plan_id}/attribution")
    async def attribution(plan_id: str) -> dict[str, Any]:
        """What the plan was made from, and what is owed for it (scope 14)."""
        read: dict[str, Any] = await off_loop(_attribution, _stored_at(plan_id))
        return read

    # --- the chat pane --------------------------------------------------------------

    @app.get("/api/chat")
    async def chat_status() -> dict[str, Any]:
        """Whether a model will read what is typed, and what works either way."""
        from longrun.agent.chat import HELP, no_model_note
        from longrun.agent.model import settings_from_env

        available = settings_from_env().available
        return {"model": available, "note": None if available else no_model_note(), "help": HELP}

    @app.post("/api/plans/{plan_id}/messages")
    async def read_reply(plan_id: str, message: Message) -> Reply:
        """Answer one message and say what it would do. Changes no plan and no profile."""
        path = _stored_at(plan_id)
        reply: Reply = await off_loop(_answer, path, _kept_at(plans, plan_id), message)
        return reply

    @app.post("/api/plans/{plan_id}/actions", status_code=202)
    async def act(plan_id: str, proposal: Proposal) -> JobView:
        """Do one proposed change to a plan: the runner pressed its button."""
        if proposal.operation == "preference":
            raise HTTPException(
                status_code=422, detail="a preference is saved to the profile, not to a plan"
            )
        path = _stored_at(plan_id)
        return _started(plan_id, path, lambda report: _act(path, plan_id, proposal, report))


def _kept_at(plans: Path, plan_id: str) -> Path:
    from longrun.api.planning import _kept_at as kept_at

    return kept_at(plans, plan_id)


def _state(key: str, stated: StatedPreference) -> tuple[dict[str, Any], str | None]:
    from longrun.core.preferences.remarks import profile_in_use
    from longrun.core.preferences.standing import floor_note
    from longrun.core.preferences.store import load_profile, save_entry, state_entry

    profile = state_entry(
        load_profile(None), key, stated.value, weight=stated.weight, on=date_type.today()
    )
    save_entry(key, getattr(profile, key))
    said = floor_note(key, getattr(profile, key).value)
    return profile_in_use().model_dump(mode="json"), said


def _undo_inferred(what: str | None) -> dict[str, Any]:
    from longrun.core.preferences.remarks import profile_in_use, undo_inferred

    return {"undone": undo_inferred(what), "profile": profile_in_use().model_dump(mode="json")}


def _feedback(path: Path) -> dict[str, Any]:
    from longrun.agent.edits import load_plan
    from longrun.core.preferences.feedback import spoken
    from longrun.core.preferences.remarks import TOPICS, load_remarks, unread
    from longrun.runtime import today_at

    plan = load_plan(path)
    day = plan.request.date
    return {
        "topics": [
            {
                "key": t.key,
                "label": t.label,
                "ways": [{"way": w, "text": t.text(w)} for w in (t.down, t.up)],
            }
            for t in TOPICS.values()
        ],
        "said": spoken(load_remarks(), plan),
        "unread": list(unread()),
        # A plan for next week that was run today has no day to offer.
        "ran_on": day.isoformat() if day <= today_at(plan.route.points[0]) else None,
    }


def _give_feedback(path: Path, given: RunFeedback) -> dict[str, Any]:
    from longrun.agent.edits import load_plan
    from longrun.agent.profile_updates import read_words
    from longrun.core.plan.alternatives import line_digest
    from longrun.core.preferences.feedback import Account, plan_as_run, read, spoken, tell
    from longrun.core.preferences.remarks import load_remarks, profile_in_use
    from longrun.core.preferences.store import ProfileError
    from longrun.runtime import today_at

    plan = load_plan(path)
    fields = given.model_dump(exclude={"recording", "said"})
    account = Account(
        said=[each.model_dump() for each in given.said],
        recording=(given.recording.name, given.recording.data) if given.recording else None,
        **fields,
    )
    today = today_at(plan.route.points[0])
    then = plan_as_run(path, given.ran_on)
    where = given.note_km is not None or any(each.km for each in given.said)
    if where and line_digest(then.route) != line_digest(plan.route):
        # The page's stretch is on the line it shows, and that is not the one that was run.
        raise ProfileError(
            f"the line has changed since {given.ran_on or plan.request.date}, so a stretch of this "
            "one is not a stretch of that run; say it of the whole run"
        )
    told = tell(read(then, account, today=today), save=True)
    words = read_words(told.remark.words, on=today) if told.remark.words else None
    return {
        "said": spoken(load_remarks(), plan),
        "changes": told.changes,
        "unmoved": told.unmoved,
        "note": None if told.note is None else told.note.id,
        "proposal": (words.proposal or None) if words else None,
        "words": words.reason if words else None,
        "profile": profile_in_use().model_dump(mode="json"),
    }


def _delete_feedback(path: Path) -> dict[str, Any]:
    from longrun.agent.edits import load_plan
    from longrun.core.preferences.remarks import profile_in_use, take_back

    gone, notes = take_back(load_plan(path).id)
    return {"deleted": gone, "notes": notes, "profile": profile_in_use().model_dump(mode="json")}


def _refresh(path: Path, plan_id: str, asked: RefreshRequest, report: Any) -> Any:
    from longrun.agent import edits
    from longrun.core.plan.edits import scored_at
    from longrun.core.preferences.remarks import profile_in_use
    from longrun.tools.base import ToolSettings

    stored = edits.load_plan(path)
    plan = edits.refresh(
        path,
        scored_at(stored, on=asked.date, at=asked.start),
        ToolSettings.from_env(),
        report,
        every=asked.every,
        profile=profile_in_use() if asked.saved_profile else None,
    )
    return _receipt(plan_id, plan)


def _versions(path: Path) -> list[VersionView]:
    from longrun.core.plan.versions import list_versions

    return [_version_view(version) for version in list_versions(path)]


def _version_view(version: PlanVersion) -> VersionView:
    """Read as JSON, not as a `Plan`: a list of twenty is not worth twenty validations, and
    a version some earlier build wrote may no longer be one."""
    from longrun.api.app import _length_of, _read_json
    from longrun.core.plan.unverified import UNVERIFIED

    view = VersionView(
        number=version.number,
        current=version.current,
        written_at=version.written_at.isoformat(),
    )
    try:
        data = _read_json(version.path)
        kinds = [flag["kind"] for result in data["results"] for flag in result["flags"]]
        view.unverified = sum(
            m["values"].get(UNVERIFIED) is not None
            for result in data["results"]
            for m in result.get("measurements", [])
        )
        view.date = data["request"]["date"]
        view.start = data["etas"][0][11:16] if data.get("etas") else None
        view.length_m = _length_of(data)
    except (OSError, ValueError, KeyError, TypeError):
        view.readable = False
        return view
    from longrun.core.models.measurement import FlagKind

    view.hard = sum(kind == int(FlagKind.HARD) for kind in kinds)
    view.soft = sum(kind == int(FlagKind.SOFT) for kind in kinds)
    return view


def _version_of(path: Path, number: int | None) -> PlanVersion:
    from longrun.core.plan.versions import list_versions

    found = list_versions(path)
    match = found[-1] if number is None else next((v for v in found if v.number == number), None)
    if match is None:
        raise LookupError(f"there is no version {number}; versions kept: {len(found)}")
    return match


def _diff(first: Path, second: Path, a: int | None, b: int | None) -> dict[str, Any]:
    from longrun.agent.edits import load_plan
    from longrun.core.models.plan import delta_lines
    from longrun.core.plan.diff import plan_diff

    after = _version_of(second, b)
    if a is None and first == second:
        if after.number < 2:
            raise LookupError("this plan has no earlier version to compare with")
        before = _version_of(first, after.number - 1)
    else:
        before = _version_of(first, a)
    found = plan_diff(load_plan(before.path), load_plan(after.path))
    return {
        "a": before.number,
        "b": after.number,
        "lines": found.lines(),
        "length_delta_m": found.geometry.length_delta_m,
        "shared_fraction": found.geometry.shared_fraction,
        "spans": [
            {
                "start_m": span.start_m,
                "end_m": span.end_m,
                "b_start_m": span.b_start_m,
                "b_end_m": span.b_end_m,
                "length_delta_m": span.length_delta_m,
                "scores": delta_lines(span.scores),
            }
            for span in found.spans
        ],
        "elsewhere": found.rest(),
        "same_line": found.geometry.same_line,
        "order": found.geometry.order,
        "scorers": [*(delta.line() for delta in found.results.moved), *found.results.apart()],
    }


def _export(path: Path, fmt: Any, version: int | None, parts: str) -> Any:
    from longrun.agent.edits import load_plan
    from longrun.core.export.formats import export_plan, export_zip

    plan = load_plan(_version_of(path, version).path)
    return export_zip(plan, fmt) if parts == "auto" else export_plan(plan, fmt)


def _attribution(path: Path) -> dict[str, Any]:
    from longrun.agent.edits import load_plan
    from longrun.core.export.attribution import attributions_for, sources_of, unattributed
    from longrun.core.export.departures import feed_credits

    plan = load_plan(path)
    sources = sources_of(plan)
    owed = attributions_for(sources)
    return {
        "sources": [
            {"text": licence.line(), "share_alike": licence.share_alike} for licence in owed
        ],
        "credits": list(feed_credits(plan)),
        "unrecorded": unattributed(sources),
        "snapshot": {
            key: value
            for key, value in plan.manifest.snapshot.model_dump(mode="json").items()
            if value not in (None, {}, [])
        },
    }


def _answer(path: Path, kept: Path, message: Message) -> Reply:
    from longrun.agent.chat import read_message, router_offers
    from longrun.agent.edits import load_plan
    from longrun.core.plan.alternatives import StretchAlternatives, stale
    from longrun.core.preferences.remarks import profile_in_use
    from longrun.runtime import today_at
    from longrun.tools.base import ToolSettings

    plan = load_plan(path)
    shown = None
    if kept.is_file():
        shown = StretchAlternatives.model_validate_json(kept.read_text(encoding="utf-8"))
        # The page has stopped drawing these, so "use B" cannot mean one of them.
        shown = None if stale(shown, plan) else shown
    return read_message(
        message.text,
        plan,
        profile_in_use(),
        today=today_at(plan.route.points[0]),
        selection=message.selection,
        history=message.history,
        shown=shown,
        offers=router_offers(path, ToolSettings.from_env()),
    )


def _act(path: Path, plan_id: str, proposal: Proposal, report: Any) -> Any:
    from longrun.agent import chat
    from longrun.tools.base import ToolSettings

    return _receipt(plan_id, chat.apply(proposal, path, ToolSettings.from_env(), report))


__all__ = [
    "Message",
    "RefreshRequest",
    "RunFeedback",
    "StatedPreference",
    "VersionView",
    "register",
]
