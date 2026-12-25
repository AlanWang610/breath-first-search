"""What a runner says after a run, and what it settles later (scope 6.3, ADR 0095).

"`stated` always overrides `inferred`; `inferred` entries come only from post-run feedback and
carry low weight." A remark is "fewer hills" about one run; this module keeps the remarks and
works out what all of them together infer.

**An inference is a leaning and never a value.** It says which way and how strongly, beside an
entry that stays as it was, so no scorer raises a flag for it and no router draws a line for it.
It settles which of the lines already compared is taken when they are otherwise as good as each
other, and which start hour (`core.plan.leaning`). It takes two runs that agree; one is noted.

**Nothing inferred is written into the profile.** `profile_in_use` puts the leanings beside the
file's entries each time a plan is made, so stating an entry silences the remarks about it at
once, and taking a remark back leaves nothing behind.

**A remark is not a label** (ADR 0022, 0048). It is kept in `remarks.yaml` beside the profile and
never in the ledger. Nothing under `core/labels/`, and not `longrun tune`, reads this module.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from longrun.core.models.profile import (
    InferredFrom,
    PreferenceEntry,
    PreferenceProfile,
    Provenance,
)
from longrun.core.preferences.standing import (
    _write,
    load_notes,
    remove_note,
    standing_dir,
    writing,
)
from longrun.core.preferences.store import ProfileError, load_profile, parts_said

REMARKS_FILE = "remarks.yaml"

#: The file's own version. A file from a later build is left alone rather than half read.
FILE_VERSION = 1

#: What each run counts for beside the one after it. Two runs that agree come to 44% of full
#: strength, three to 58%, and no number of them to all of it.
KEPT_FROM_ONE_RUN_TO_THE_NEXT = 0.75

#: An inference takes this many runs that agree. One is noted.
RUNS_THAT_AGREE = 2

#: Below this strength, remarks cancel: one run each way comes to 0.06.
CANCELLED = 0.1

#: The furthest that finish times move the pacing curve, either way.
PACE_CAP = 0.15

#: The topic finish times are kept under. Not something to pick a direction for.
PACE = "pace"

#: Runs named in one line. The rest are counted.
NAMED_RUNS = 3

#: Air temperatures a run can have been run at.
COLDEST_C, HOTTEST_C = -60.0, 60.0

_ONCE = "noted from one run; it counts once a second run says the same"
_YOURS = "you set this yourself, and that is what plans use"


@dataclass(frozen=True)
class Topic:
    """One thing a runner can remark on, and the entry it is about."""

    key: str
    label: str
    axis: str
    #: The word for more of it, or for minding it less, and its opposite.
    up: str
    down: str
    #: The same two in a sentence.
    up_text: str
    down_text: str
    part: str | None = None
    #: `up` says "I do not mind", which is no reason to choose a line that has more of it. It
    #: only counts against remarks the other way.
    tolerance: bool = False

    def sign(self, way: str) -> int:
        return 1 if way == self.up else -1

    def text(self, way: str) -> str:
        return self.up_text if way == self.up else self.down_text


TOPICS: dict[str, Topic] = {
    t.key: t
    for t in (
        Topic("hills", "Hills", "grade", "more", "fewer", "more hills", "fewer hills",
              part="hills"),
        Topic("traffic", "Traffic", "traffic_tolerance", "busier", "quieter",
              "busier roads are fine", "quieter roads", tolerance=True),
        Topic("surface", "Surface", "surface", "dirt", "paved", "more dirt", "more pavement"),
        Topic("sun", "Sun", "sun", "sun", "shade", "more sun", "more shade"),
        Topic("stops", "Stops", "stops_tolerance", "more", "fewer", "more stops are fine",
              "fewer stops", tolerance=True),
        Topic("darkness", "Darkness", "darkness_tolerance", "dark", "lit",
              "unlit in the dark is fine", "lit in the dark", tolerance=True),
        Topic("detours", "Detours", "detour_tolerance_pct", "more", "fewer",
              "longer detours are fine", "shorter detours", tolerance=True),
        Topic("scenery", "Scenery", "scenery_vs_directness", "scenic", "direct", "more scenic",
              "more direct"),
        Topic("water", "Water", "water_gap_max_min", "later", "sooner",
              "water further apart is fine", "water sooner", tolerance=True),
        Topic("toilets", "Toilets", "toilet_gap_max_min", "later", "sooner",
              "toilets further apart are fine", "toilets sooner", tolerance=True),
        Topic("carry", "Water carried", "carry_capacity_ml", "more", "less", "carry more water",
              "carry less water", tolerance=True),
    )
}  # fmt: skip


class _Kept(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class Said(_Kept):
    """One direction on one topic, for the whole run or for a stretch of it."""

    topic: str
    way: str
    start_m: float | None = Field(default=None, ge=0)
    end_m: float | None = None
    #: The air temperature the plan had there, which says whether this is about sun when it is
    #: hot or when it is cool. `None` where the plan had none and nobody gave one.
    temp_c: float | None = Field(default=None, ge=COLDEST_C, le=HOTTEST_C)

    @model_validator(mode="after")
    def _is_a_remark(self) -> Said:
        topic = TOPICS.get(self.topic)
        if topic is None:
            raise ValueError(f"nothing to say about {self.topic!r}; one of {', '.join(TOPICS)}")
        if self.way not in (topic.up, topic.down):
            raise ValueError(f"{self.topic} takes {topic.down} or {topic.up}, not {self.way!r}")
        if (self.start_m is None) != (self.end_m is None):
            raise ValueError("a stretch has a start and an end")
        if self.start_m is not None and self.end_m is not None and self.end_m <= self.start_m:
            raise ValueError("a stretch ends after it starts")
        return self

    def about(self, length_m: float) -> tuple[float, float]:
        """The share of the run it is about, as where that starts and ends from 0 to 1."""
        if self.start_m is None or self.end_m is None:
            return 0.0, 1.0
        return min(self.start_m / length_m, 1.0), min(self.end_m / length_m, 1.0)

    def repeats(self, other: Said) -> bool:
        """Whether both are about the whole run, or both about a stretch with ground in common.

        A stretch and the whole run are two different things to say, and both are kept.
        """
        if self.start_m is None or self.end_m is None:
            return other.start_m is None
        if other.start_m is None or other.end_m is None:
            return False
        return self.start_m < other.end_m and other.start_m < self.end_m

    def words(self) -> str:
        said = TOPICS[self.topic].text(self.way)
        if self.temp_c is not None:
            said += f" at {self.temp_c:.0f} C"
        if self.start_m is not None and self.end_m is not None:
            said += f", km {self.start_m / 1000:.1f}-{self.end_m / 1000:.1f}"
        return said


class Took(_Kept):
    """How long a stretch of the plan took, beside what the plan gave it."""

    took_s: float = Field(gt=0)
    predicted_s: float = Field(gt=0)
    #: How far the run went, for the longest effort on record.
    distance_m: float = Field(gt=0)
    #: The flat speed of the curve the plan was paced with, so that a remark still means the same
    #: speed once the curve underneath it has moved.
    plan_flat_ms: float = Field(gt=0)
    source: str = "finish time"

    def words(self) -> str:
        return f"{clock(self.took_s)} where the plan gave {clock(self.predicted_s)}"


class Remark(_Kept):
    """What was said about one run, in one go."""

    id: int = 0
    #: The plan's own id, which an edit and a refresh keep.
    plan: str
    #: The line it was about, of all those the plan has had, and how long that is.
    line: str
    length_m: float = Field(gt=0)
    ran_on: date
    said_on: date
    said: tuple[Said, ...] = ()
    took: Took | None = None
    #: What they typed. Kept, and never read into anything without a confirmed proposal.
    words: str | None = None
    #: The place note written with it, and what it says: a note's number is used again once
    #: the note is gone.
    note: str | None = None
    note_text: str | None = None

    def lines(self) -> list[str]:
        out = [each.words() for each in self.said]
        if self.took is not None:
            out.append(self.took.words())
        if self.words:
            out.append(f'"{self.words}"')
        if self.note is not None:
            out.append(f"place note {self.note}: {self.note_text}")
        return out


class Remarks(_Kept):
    """The whole file."""

    version: int = FILE_VERSION
    #: The last id given out. Ids are never used twice, so `undone` keeps its meaning.
    last_id: int = 0
    #: Topic to the last remark an undo set aside. Later remarks count again.
    undone: dict[str, int] = Field(default_factory=dict)
    remarks: tuple[Remark, ...] = ()

    def about(self, plan_id: str) -> list[Remark]:
        return [each for each in self.remarks if each.plan == plan_id]


# --- the file -----------------------------------------------------------------


class _Damaged(Exception):
    """A file no build could have written."""


class _Later(ProfileError):
    """A file from a later build."""


def load_remarks(directory: Path | None = None) -> Remarks:
    """Every remark kept beside the profile, or none where the file cannot be read.

    Remarks are the least a plan is made with, so a file that is damaged stops no plan. It is set
    aside whole, and `unread` says so until the runner mends or deletes it.
    """
    path = (directory or standing_dir()) / REMARKS_FILE
    try:
        return _parse(path)
    except _Damaged:
        with suppress(OSError):  # a directory nothing can be renamed in
            _set_aside(path)
    except (_Later, OSError):
        pass
    return Remarks()


def unread(directory: Path | None = None) -> tuple[str, ...]:
    """What was said after earlier runs and is not being counted, a sentence for each file."""
    where = directory or standing_dir()
    load_remarks(where)
    out = [
        f"what you said after earlier runs could not be read and is not counted: {path} is where "
        f"it was put. Mend it and name it {REMARKS_FILE}, or delete it"
        for path in sorted(where.glob(f"{REMARKS_FILE}.damaged*"))
    ]
    try:
        _parse(where / REMARKS_FILE)
    except (_Damaged, _Later, OSError) as exc:
        out.append(f"what you said after earlier runs is not counted: {exc}")
    return tuple(out)


def _parse(path: Path) -> Remarks:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Remarks()
    except UnicodeDecodeError as exc:
        raise _Damaged(str(exc)) from exc
    try:
        raw = yaml.safe_load(text) or {}
        version = raw.get("version", FILE_VERSION)
        if isinstance(version, int) and version > FILE_VERSION:
            raise _Later(f"{path} is version {version}; this build reads {FILE_VERSION}")
        return Remarks.model_validate(raw)
    except _Later:
        raise
    except (
        Exception
    ) as exc:  # a file edited by hand can fail anywhere in the reader  # noqa: BLE001
        raise _Damaged(str(exc)) from exc


def _set_aside(path: Path) -> None:
    with writing(path.parent):
        try:
            _parse(path)
        except _Damaged:
            taken = len(list(path.parent.glob(f"{path.name}.damaged*")))
            path.replace(path.with_name(f"{path.name}.damaged{taken + 1}"))


def _to_change(directory: Path) -> Remarks:
    """What is there, to be written over. A file from a later build is not to be."""
    path = directory / REMARKS_FILE
    try:
        return _parse(path)
    except (_Damaged, OSError) as exc:  # it broke a moment ago, or could not be set aside
        raise ProfileError(f"{path} could not be read") from exc


def add_remark(remark: Remark, directory: Path | None = None) -> Remark:
    """Keep one more. Nothing already said is changed."""
    where = directory or standing_dir()
    load_remarks(where)
    with writing(where):
        held = _to_change(where)
        kept = remark.model_copy(update={"id": held.last_id + 1})
        _save(held.model_copy(update={"last_id": kept.id, "remarks": (*held.remarks, kept)}), where)
    return kept


def take_back(plan_id: str, directory: Path | None = None) -> tuple[int, list[str]]:
    """Delete everything said about one plan's runs, place notes and all.

    Returns how many remarks that was, and the notes that went with them.
    """
    where = directory or standing_dir()
    load_remarks(where)
    with writing(where):
        held = _to_change(where)
        gone = held.about(plan_id)
        if gone:
            left = tuple(each for each in held.remarks if each.plan != plan_id)
            _save(held.model_copy(update={"remarks": left}), where)
    notes = []
    for remark in gone:
        for note in load_notes(where):
            if (note.id, note.note) == (remark.note, remark.note_text):
                remove_note(note.id, where)
                notes.append(note.id)
    return len(gone), notes


def undo_inferred(what: str | None = None, *, profile_path: Path | None = None) -> list[str]:
    """Set aside what was inferred, of one topic or entry or of all, and return its lines.

    The remarks stay in the file and stop counting. What is said later counts from nothing.
    """
    where = standing_dir(profile_path)
    named = _named(what)
    lines = inferred_lines(profile_in_use(profile_path), only=axes_named(what), noted=True)
    with writing(where):
        held = _to_change(where)
        if held.remarks:
            undone = {**held.undone, **dict.fromkeys(named, held.last_id)}
            _save(held.model_copy(update={"undone": undone}), where)
    return lines


def axes_named(what: str | None) -> set[str]:
    """The entries `undo_inferred` would touch."""
    return {axis_of(topic) for topic in _named(what)}


def _named(what: str | None) -> list[str]:
    named = [t for t in (*TOPICS, PACE) if what in (None, t, axis_of(t))]
    if not named:
        raise ProfileError(f"nothing is inferred about {what!r}; one of {', '.join(TOPICS)}, pace")
    return named


def axis_of(topic: str) -> str:
    return "pacing" if topic == PACE else TOPICS[topic].axis


def _save(remarks: Remarks, directory: Path) -> None:
    _write(
        directory / REMARKS_FILE,
        remarks.model_dump(mode="json", exclude_none=True),
        "What you said after your runs. `longrun feedback` adds to it, `longrun profile undo` "
        "sets it aside. Not a label.",
    )


def reason(exc: ValidationError) -> str:
    first = exc.errors()[0]
    if first["loc"][-1:] == ("temp_c",):
        return f"a temperature is between {COLDEST_C:g} and {HOTTEST_C:g} C"
    return str(first["msg"]).removeprefix("Value error, ")


# --- what they infer ----------------------------------------------------------


@dataclass(frozen=True)
class _Heard:
    """One run's word on one entry: which way, from -1 to 1, and how the runner put it."""

    ran_on: date
    order: int
    value: float
    words: str


@dataclass(frozen=True)
class Inference:
    """The profile with what the remarks infer beside it, and why any of them infers nothing."""

    profile: PreferenceProfile
    #: Topic to the reason. Only topics something was said about, and not one that is noted.
    unmoved: dict[str, str]


def profile_in_use(path: Path | None = None) -> PreferenceProfile:
    """What a plan is made with: the profile file, and what the runner's remarks infer.

    `store.load_profile` is the file alone, which is what a stated change is written over. Every
    preference has the same value in both. The pace may not: it is a measurement.
    """
    return infer(load_profile(path), load_remarks(standing_dir(path))).profile


def infer(profile: PreferenceProfile, remarks: Remarks) -> Inference:
    """What every remark so far comes to, for each part of an entry nobody stated."""
    said: dict[str, list[InferredFrom]] = {}
    unmoved: dict[str, str] = {}
    for key, topic in TOPICS.items():
        entry: PreferenceEntry[Any] = getattr(profile, topic.axis)
        shipped = type(profile).model_fields[topic.axis].default
        for part, runs in _heard(topic, remarks, profile).items():
            if part == _NO_TEMPERATURE:
                unmoved[key] = "the plan had no temperature there; say it with the remark"
            elif _is_stated(entry, part, shipped):
                unmoved[key] = _YOURS
            elif isinstance(found := _weighed(topic, part, runs), str):
                unmoved[key] = found
            else:
                said.setdefault(topic.axis, []).append(found)

    update: dict[str, PreferenceEntry[Any]] = {
        axis: getattr(profile, axis).model_copy(update={"inferred_from": tuple(lines)})
        for axis, lines in said.items()
    }
    if times := _times(remarks, profile):
        if profile.pacing.provenance >= Provenance.STATED:
            unmoved[PACE] = _YOURS
        elif isinstance(paced := _paced(profile, times), str):
            unmoved[PACE] = paced
        else:
            update["pacing"] = paced
    return Inference(profile.model_copy(update=update), unmoved)


def inferred_lines(
    profile: PreferenceProfile, only: Iterable[str] | None = None, *, noted: bool = False
) -> list[str]:
    """Every line a profile carries about what remarks infer; with `noted`, what does not count
    yet as well."""
    wanted = set(type(profile).model_fields if only is None else only) - {"version"}
    return [
        each.text
        for axis in type(profile).model_fields
        if axis in wanted
        for each in getattr(profile, axis).inferred_from
        if each.counts or noted
    ]


def history_has(profile: PreferenceProfile, ran_on: date) -> str | None:
    """Why a finish time says nothing new, or `None` when it does."""
    since = profile.pacing.updated
    if since is None or ran_on >= since:
        return None
    return (
        f"the run on {ran_on} is from before your history was last read, on {since}, and your "
        "pace comes from that"
    )


def _is_stated(entry: PreferenceEntry[Any], part: str | None, shipped: Any) -> bool:
    """Whether the runner has said this themselves: this part of it, where it has parts."""
    if entry.provenance < Provenance.STATED:
        return False
    return part is None or part in parts_said(entry, shipped)


def _leaning(newest_first: Sequence[float]) -> float:
    """Every run's word as one number from -1 to 1, the newest counting most."""
    kept = KEPT_FROM_ONE_RUN_TO_THE_NEXT
    return (1.0 - kept) * sum(value * kept**age for age, value in enumerate(newest_first))


def _weighed(topic: Topic, part: str | None, runs: list[_Heard]) -> InferredFrom | str:
    """What the runs come to on one part of an entry, or why they come to nothing."""
    leaning = round(_leaning([run.value for run in runs]), 2)
    agree = [run for run in runs if run.value * leaning > 0]
    label = "sun when it is " + part if topic.axis == "sun" and part else topic.label.lower()
    listed = _listed([run.words for run in runs])
    if len(runs) < RUNS_THAT_AGREE:
        return InferredFrom(
            topic=topic.key, part=part, runs=1, counts=False, text=f"{label}: {_ONCE}: {listed}"
        )
    if abs(leaning) < CANCELLED:
        if any(run.value > 0 for run in runs) and any(run.value < 0 for run in runs):
            return "your remarks about this cancel out"
        return "they are about too little of those runs to count yet"
    way = topic.up_text if leaning > 0 else topic.down_text
    if len(agree) < RUNS_THAT_AGREE:
        return InferredFrom(
            topic=topic.key, part=part, runs=1, counts=False, text=f"{label}: {_ONCE}: {listed}"
        )
    count = f"{len(runs)} runs" if len(agree) == len(runs) else f"{len(agree)} of {len(runs)} runs"
    idle = ", and settles nothing by itself" if topic.tolerance and leaning > 0 else ""
    return InferredFrom(
        topic=topic.key,
        part=part,
        runs=len(agree),
        leaning=leaning,
        text=f"{label}: {way}, at {abs(leaning):.0%} strength{idle}: inferred from {count}: "
        + listed,
    )


#: Where a remark about sun goes when nothing says how warm it was.
_NO_TEMPERATURE = "?"


def _heard(
    topic: Topic, remarks: Remarks, profile: PreferenceProfile
) -> dict[str | None, list[_Heard]]:
    """What each run said on a topic, newest run first, by the part of the entry it is about.

    A run counts once however much was said of it, and a run is a plan on a day. Each part of the
    route takes the last word on that stretch, or else the last on the whole run.
    """
    by_run: dict[tuple[str, date], list[tuple[Remark, Said]]] = {}
    for remark in remarks.remarks:
        if remark.id <= remarks.undone.get(topic.key, 0):
            continue
        said = [(remark, each) for each in remark.said if each.topic == topic.key]
        if said:
            by_run.setdefault((remark.plan, remark.ran_on), []).extend(said)

    parts: dict[str | None, list[_Heard]] = {}
    for (_, ran_on), run in by_run.items():
        split: dict[str | None, list[tuple[Remark, Said, float]]] = {}
        for remark, each, share in _shares(run):
            split.setdefault(_part(topic, each, profile), []).append((remark, each, share))
        for part, about in split.items():
            parts.setdefault(part, []).append(
                _Heard(
                    ran_on=ran_on,
                    order=max(remark.id for remark, _, _ in about),
                    value=sum(topic.sign(each.way) * share for _, each, share in about),
                    words=f"{'; '.join(each.words() for _, each, _ in about)} on {ran_on}",
                )
            )
    for runs in parts.values():
        runs.sort(key=lambda run: (run.ran_on, run.order), reverse=True)
    return parts


def _shares(run: list[tuple[Remark, Said]]) -> list[tuple[Remark, Said, float]]:
    """Each thing said of one run that something later did not replace, and its share of it."""
    placed = [(remark, each, each.about(remark.length_m)) for remark, each in run]
    marks = sorted({mark for _, _, stretch in placed for mark in stretch})
    share = [0.0] * len(placed)
    for low, high in zip(marks, marks[1:], strict=False):
        over = [
            (each.start_m is not None, n)
            for n, (_, each, (start, end)) in enumerate(placed)
            if start <= low and high <= end
        ]
        if over:
            share[max(over)[1]] += high - low
    return [(r, each, part) for (r, each, _), part in zip(placed, share, strict=True) if part > 0]


def _part(topic: Topic, said: Said, profile: PreferenceProfile) -> str | None:
    """Sun has two weights, and the temperature says which one a remark is about."""
    if topic.axis != "sun":
        return topic.part
    if said.temp_c is None:
        return _NO_TEMPERATURE
    return "hot" if said.temp_c > profile.sun.value.pivot_c else "cool"


def _listed(words: list[str]) -> str:
    more = len(words) - NAMED_RUNS
    return "; ".join(words[:NAMED_RUNS]) + (f"; and {more} more" if more > 0 else "")


def _times(remarks: Remarks, profile: PreferenceProfile) -> list[tuple[Remark, Took]]:
    """The last word on how long each run took, newest run first.

    A run from before the history was read is left to the history, which has it already.
    """
    by_run: dict[tuple[str, date], tuple[Remark, Took]] = {}
    for remark in remarks.remarks:
        if remark.took is None or remark.id <= remarks.undone.get(PACE, 0):
            continue
        if history_has(profile, remark.ran_on) is None:
            by_run[(remark.plan, remark.ran_on)] = (remark, remark.took)
    return sorted(by_run.values(), key=lambda each: (each[0].ran_on, each[0].id), reverse=True)


def _paced(
    profile: PreferenceProfile, times: list[tuple[Remark, Took]]
) -> PreferenceEntry[Any] | str:
    """The pacing entry with the curve moved towards what the runs took, once two agree.

    Each run counts for no more than the cap, so one far-off time is one run's word. A run
    within a tenth of the cap of its plan agrees with the curve as it is.
    """
    held = profile.pacing
    words = _listed([f"{took.words()} on {remark.ran_on}" for remark, took in times])
    offs = [
        min(
            max(
                took.predicted_s / took.took_s * took.plan_flat_ms / held.value.flat_speed_ms - 1.0,
                -PACE_CAP,
            ),
            PACE_CAP,
        )
        / PACE_CAP
        for _, took in times
    ]

    def noted(runs: int) -> PreferenceEntry[Any]:
        line = InferredFrom(topic=PACE, runs=runs, counts=False, text=f"pace: {_ONCE}: {words}")
        return held.model_copy(update={"inferred_from": (line,)})

    leaning = _leaning(offs)
    if len(times) < RUNS_THAT_AGREE:
        return noted(1)
    if all(abs(off) < CANCELLED for off in offs):
        leaning, agree = 0.0, len(offs)
    elif abs(leaning) < CANCELLED:
        return "the times you gave cancel out"
    else:
        agree = sum(off * leaning > 0 and abs(off) >= CANCELLED for off in offs)
        if agree < RUNS_THAT_AGREE:
            return noted(1)
    scale = 1.0 + round(leaning * PACE_CAP, 3)
    curves = held.value.moved_by(scale, len(times), max(took.distance_m for _, took in times))
    change = f"{abs(scale - 1.0):.1%} {'faster' if scale > 1.0 else 'slower'}"
    count = f"{len(times)} runs" if agree == len(times) else f"{agree} of {len(times)} runs"
    line = InferredFrom(
        topic=PACE,
        runs=agree,
        leaning=round(leaning, 2),
        text=f"pace {'as it was' if scale == 1.0 else change}: inferred from {count}: {words}",
    )
    return held.model_copy(
        update={
            "value": curves,
            "provenance": Provenance.INFERRED,
            "updated": times[0][0].ran_on,
            "inferred_from": (line,),
        }
    )


def clock(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{rest:02d}"


__all__ = [
    "PACE",
    "PACE_CAP",
    "REMARKS_FILE",
    "TOPICS",
    "Inference",
    "Remark",
    "Remarks",
    "Said",
    "Took",
    "Topic",
    "add_remark",
    "axes_named",
    "axis_of",
    "clock",
    "history_has",
    "infer",
    "inferred_lines",
    "load_remarks",
    "profile_in_use",
    "take_back",
    "undo_inferred",
    "unread",
]
