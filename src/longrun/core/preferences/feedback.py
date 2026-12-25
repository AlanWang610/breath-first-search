"""One runner's account of one run, from any surface, into remarks (scope 6.3, ADR 0095).

`longrun feedback`, the page, the API and the MCP tool each collect the same fields and hand them
here, so a stretch, a finish time and a refusal read the same on all four. `plan_as_run` finds the
plan as it was run, `read` checks what was said against it and changes nothing, and `tell` says
what it comes to, and keeps it when asked to.

Nothing here asks the runner anything (ADR 0067), and nothing here is a label (ADR 0048).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, time, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from longrun.core.models.geometry import LatLon
from longrun.core.preferences.remarks import (
    PACE,
    TOPICS,
    Remark,
    Remarks,
    Said,
    Took,
    add_remark,
    axis_of,
    history_has,
    infer,
    load_remarks,
    reason,
)
from longrun.core.preferences.standing import PlaceNote, add_note, standing_dir
from longrun.core.preferences.store import ProfileError, load_profile
from longrun.core.scorers._common import ROUTE_SUMMARY_ID, segment_at

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.plan import Plan

#: A typed time outside these shares of the plan's is a slip, or half the run typed as the whole.
BELIEVABLE = (0.7, 1.5)

#: A recording shows the run was run, so only a clock gone wrong is refused.
BELIEVABLE_RECORDED = (1 / 3, 3.0)


@dataclass(frozen=True)
class Account:
    """What one runner said about one run, as typed. Every field may be left out."""

    #: Topic to word: `{"hills": "fewer"}`. A list of `{topic, way, km}` says more than one stretch.
    said: Mapping[str, str] | Sequence[Mapping[str, Any]] = field(default_factory=dict)
    #: "3-5": the stretch every topic without its own is about.
    km: str | None = None
    #: The temperature, where the runner knows better than the plan's forecast did.
    temp_c: float | None = None
    #: "3:45" or "3:45:20", start to finish.
    took: str | None = None
    #: A time of day instead, from the plan's start unless `started` is given.
    finished: str | None = None
    started: str | None = None
    #: A file's name and its bytes.
    recording: tuple[str, bytes] | None = None
    ran_on: date | None = None
    words: str | None = None
    note: str | None = None
    note_km: float | None = None
    note_effect: str = "avoid"


@dataclass(frozen=True)
class Heard:
    """An account read against its plan: what `tell` keeps."""

    remark: Remark
    note: dict[str, Any] | None = None


@dataclass(frozen=True)
class Told:
    """What an account came to."""

    remark: Remark
    #: What is inferred of the entries it was about, once it counts.
    changes: list[str]
    #: What does not count, or not yet, and why.
    unmoved: list[str]
    note: PlaceNote | None
    saved: bool


def read(plan: Plan, account: Account, *, today: date) -> Heard:
    """Check an account against its plan. `ProfileError` with the reason when it cannot be one."""
    from longrun.core.plan.alternatives import line_digest

    stretch = _stretch(account.km, plan)
    rows = (
        [{"topic": topic, "way": way} for topic, way in account.said.items()]
        if isinstance(account.said, Mapping)
        else account.said
    )
    said = tuple(_said(plan, row, stretch, account.temp_c) for row in rows)
    for n, each in enumerate(said):
        if any(each.topic == other.topic and each.repeats(other) for other in said[:n]):
            raise ProfileError(f"{each.topic} is said twice about the same stretch")

    took, recorded_on = _took(plan, account)
    ran_on = account.ran_on or recorded_on or plan.request.date
    if ran_on > today:
        raise ProfileError(f"that run is on {ran_on}; say which day it was run on if it was sooner")
    words = (account.words or "").strip() or None
    note = _note(plan, account)
    if not said and took is None and words is None and note is None:
        raise ProfileError("nothing was said about the run")
    remark = Remark(
        plan=plan.id,
        line=line_digest(plan.route),
        length_m=plan.route.length_m,
        ran_on=ran_on,
        said_on=today,
        said=said,
        took=took,
        words=words,
    )
    return Heard(remark, note)


def plan_as_run(path: Path, ran_on: date | None) -> Plan:
    """The stored plan as it stood when a run was run: `ran_on`, or else the plan's own day.

    An edit or a refresh since then left another line, or another day's weather, in the file. What
    was said is about the one that was run, and `plan.versions` kept it.
    """
    from longrun.core.models.plan import Plan
    from longrun.core.plan.versions import list_versions

    def load(at: Path) -> Plan:
        return Plan.model_validate_json(at.read_text(encoding="utf-8"))

    current = load(path)
    day = ran_on or current.request.date
    here = timezone(timedelta(hours=current.request.utc_offset_hours or 0.0))
    for version in list_versions(path):
        replaced = version.written_at.astimezone(here).date()
        if version.current or replaced < day:
            continue
        try:
            then = load(version.path)
        except (OSError, ValueError):  # an earlier build's, which this one cannot read
            continue
        # Replaced on the day itself: by an edit before the run, or by a refresh for the next one.
        if replaced > day or then.request.date == day != current.request.date:
            return then
    return current


def tell(heard: Heard, *, profile_path: Path | None = None, save: bool) -> Told:
    """What an account infers with every remark before it, kept only when `save` is set."""
    where = standing_dir(profile_path)
    remark, note = heard.remark, None
    held = load_remarks(where)
    already = any((r.plan, r.ran_on) == (remark.plan, remark.ran_on) for r in held.remarks)
    if save:
        if heard.note is not None:
            note = add_note(on=remark.said_on, directory=where, **heard.note)
            remark = remark.model_copy(update={"note": note.id, "note_text": note.note})
        remark = add_remark(remark, where)
        held = load_remarks(where)
    else:
        remark = remark.model_copy(update={"id": held.last_id + 1})
        held = held.model_copy(update={"remarks": (*held.remarks, remark)})
    profile = load_profile(profile_path)
    made = infer(profile, held)
    topics = {each.topic for each in remark.said} | ({PACE} if remark.took is not None else set())
    about = [
        each
        for axis in dict.fromkeys(axis_of(t) for t in (*TOPICS, PACE) if t in topics)
        for each in getattr(made.profile, axis).inferred_from
        if each.topic in topics
    ]
    unmoved = [each.text for each in about if not each.counts]
    unmoved += [f"{t}: {made.unmoved[t]}" for t in (*TOPICS, PACE) if t in topics & {*made.unmoved}]
    if remark.took is not None and (old := history_has(profile, remark.ran_on)):
        unmoved.append(f"{PACE}: {old}")
    if already:
        unmoved.append(
            f"the run on {remark.ran_on}: added to what you said of it before, as one run. If this "
            "was another run, delete this and give its own day"
        )
    return Told(
        remark=remark,
        changes=[each.text for each in about if each.counts],
        unmoved=unmoved,
        note=note,
        saved=save,
    )


def spoken(remarks: Remarks, plan: Plan) -> list[str]:
    """Everything said about one plan's runs, a line each."""
    from longrun.core.plan.alternatives import line_digest

    line = line_digest(plan.route)
    return [
        f"{each.ran_on}: {said}" + ("" if each.line == line else " (the line has changed since)")
        for each in remarks.about(plan.id)
        for said in each.lines()
    ]


def temperature(
    plan: Plan, start_m: float | None = None, end_m: float | None = None
) -> float | None:
    """The mean air temperature the plan had on a stretch, at the time it would be run."""
    for name in ("microclimate", "heat_stress"):
        result = plan.result(name)
        if result is None:
            continue
        by_segment = {
            m.segment_id: m.values.get("temp_c")
            for m in result.measurements
            if m.segment_id != ROUTE_SUMMARY_ID
        }
        total = metres = 0.0
        for segment in plan.segments:
            temp = by_segment.get(segment.id)
            low = max(segment.cum_start_m, start_m or 0.0)
            high = min(segment.cum_end_m, plan.route.length_m if end_m is None else end_m)
            if isinstance(temp, int | float) and high > low:
                total += float(temp) * (high - low)
                metres += high - low
        if metres:
            return round(total / metres, 1)
    return None


def place_on_plan(plan: Plan, at_m: float) -> dict[str, Any]:
    """Where a place note goes: the way under a distance, or the spot where none is known."""
    segment = segment_at(plan.segments, at_m)
    if not 0 <= at_m <= plan.route.length_m + 1.0 or segment is None:
        raise ProfileError(f"that plan is {plan.route.length_m / 1000:.2f} km long")
    if segment.way_id is not None:
        return {"way_id": int(segment.way_id)}
    nearest = min(plan.route.points, key=lambda p: abs(p.cum_dist_m - at_m))
    return {"area": [LatLon(lat=nearest.lat, lon=nearest.lon)]}


def _said(
    plan: Plan, row: Mapping[str, Any], stretch: tuple[float, float] | None, temp_c: float | None
) -> Said:
    own = _stretch(row.get("km"), plan) or stretch
    start, end = own or (None, None)
    topic, way = str(row.get("topic", "")), str(row.get("way", ""))
    if topic == "sun":
        given = row.get("temp_c")
        temp_c = given if given is not None else temp_c
        temp_c = temperature(plan, start, end) if temp_c is None else temp_c
    else:
        temp_c = None
    try:
        return Said(topic=topic, way=way, start_m=start, end_m=end, temp_c=temp_c)
    except ValidationError as exc:
        raise ProfileError(reason(exc)) from exc


def _stretch(text: Any, plan: Plan) -> tuple[float, float] | None:
    """`3-5`, in kilometres of this plan."""
    if text is None or not str(text).strip():
        return None
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*", str(text))
    if match is None:
        raise ProfileError(f"could not read the stretch {text!r}; expected 3-5, in km")
    start, end = float(match[1]) * 1000.0, float(match[2]) * 1000.0
    length = plan.route.length_m
    # A stretch read off a sheet is rounded, and may end a few metres past the finish.
    if end <= start or start >= length or end > length + 100.0:
        raise ProfileError(f"{text} is not a stretch of a plan {length / 1000:.2f} km long")
    return start, min(end, length)


def _took(plan: Plan, account: Account) -> tuple[Took | None, date | None]:
    given = [account.took, account.finished, account.recording]
    if all(each is None for each in given):
        if account.started is not None:
            raise ProfileError("a start time goes with a finish time")
        return None, None
    if sum(each is not None for each in given) > 1:
        raise ProfileError("give one of how long it took, when it finished, or a recording")
    if len(plan.etas) < 2:
        raise ProfileError("that plan has no arrival times to compare a run with")
    if account.recording is not None:
        return _recorded(plan, *account.recording)
    planned = (plan.etas[-1] - plan.etas[0]).total_seconds()
    if account.took is not None:
        took_s = _duration(account.took)
    else:
        started = _clock(account.started) if account.started else plan.etas[0].time()
        took_s = (_seconds(_clock(str(account.finished))) - _seconds(started)) % 86_400
    return _believed(plan, took_s, planned, plan.route.length_m, "finish time"), None


def _recorded(plan: Plan, name: str, data: bytes) -> tuple[Took, date]:
    from longrun.core.pacing.after import NotThisRun, local_date, time_on_line
    from longrun.core.pacing.history import read_activity

    try:
        run = read_activity(name, data)
    except ImportError as exc:
        raise ProfileError(f"reading {name} needs the `history` extra: {exc}") from exc
    except Exception as exc:  # each reader raises its own library's errors  # noqa: BLE001
        raise ProfileError(f"could not read {name}: {exc}") from exc
    if run is None:
        raise ProfileError(f"{name} holds no recorded track with times")
    try:
        took_s, planned = time_on_line(plan.route, plan.etas, run)
    except NotThisRun as exc:
        raise ProfileError(f"{name}: {exc}") from exc
    return _believed(plan, took_s, planned, run.distance_m, "recording"), local_date(run)


def _believed(plan: Plan, took_s: float, planned: float, distance_m: float, source: str) -> Took:
    recorded = source == "recording"
    low, high = BELIEVABLE_RECORDED if recorded else BELIEVABLE
    if took_s <= 0 or planned <= 0 or not low <= took_s / planned <= high:
        raise ProfileError(
            f"{timedelta(seconds=round(took_s))} is too far from the "
            f"{timedelta(seconds=round(planned))} the plan gave to be that run"
            + ("" if recorded else "; if it is right, a recording of the run shows it")
        )
    return Took(
        took_s=round(took_s),
        predicted_s=round(planned),
        distance_m=round(distance_m),
        plan_flat_ms=plan.profile.pacing.value.flat_speed_ms,
        source=source,
    )


def _duration(text: str) -> float:
    match = re.fullmatch(r"\s*(\d{1,2}):([0-5]\d)(?::([0-5]\d))?\s*", text)
    if match is None:
        raise ProfileError(f"could not read {text!r}; expected how long it took as H:MM")
    return int(match[1]) * 3600.0 + int(match[2]) * 60.0 + int(match[3] or 0)


def _clock(text: str) -> time:
    try:
        return time.fromisoformat(text.strip().zfill(5))
    except ValueError as exc:
        raise ProfileError(f"could not read {text!r}; expected a time of day as HH:MM") from exc


def _seconds(at: time) -> float:
    return at.hour * 3600.0 + at.minute * 60.0 + at.second


def _note(plan: Plan, account: Account) -> dict[str, Any] | None:
    if account.note is None or not account.note.strip():
        if account.note_km is not None:
            raise ProfileError("a place takes a note")
        return None
    if account.note_km is None or not math.isfinite(account.note_km):
        raise ProfileError("say where the note is about, in km along the plan")
    if account.note_effect not in ("avoid", "good", "note"):
        raise ProfileError(f"a note is avoid, good or note, not {account.note_effect!r}")
    where = place_on_plan(plan, account.note_km * 1000.0)
    return {"note": account.note.strip(), "effect": account.note_effect, **where}


__all__ = [
    "Account",
    "Heard",
    "Told",
    "place_on_plan",
    "plan_as_run",
    "read",
    "spoken",
    "tell",
    "temperature",
]
