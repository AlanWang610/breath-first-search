"""What a runner says after a run, and the little it moves their profile (scope 6.3, ADR 0095).

"`stated` always overrides `inferred`; `inferred` entries come only from post-run feedback and
carry low weight." A remark is "fewer hills" about one run; this module keeps the remarks and
works out what all of them together infer.

**Nothing inferred is written into the profile.** The profile file holds what the runner stated
and what a history measured. `profile_in_use` puts the remarks on top of it each time a plan is
made, so stating an entry silences the remarks about it at once, and taking a remark back leaves
nothing behind.

**A remark is not a label** (ADR 0022, 0048). It is kept in `remarks.yaml` beside the profile and
never in the ledger. Nothing under `core/labels/`, and not `longrun tune`, reads this module.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from threading import Lock
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from longrun.core.models.profile import (
    InferredFrom,
    PreferenceEntry,
    PreferenceProfile,
    Provenance,
)
from longrun.core.preferences.floors import MAX_TRAFFIC_TOLERANCE, SafetyFloors
from longrun.core.preferences.inferred import INFERRED_WEIGHT
from longrun.core.preferences.standing import _read, _write, load_standing, standing_dir
from longrun.core.preferences.store import STATED_RANGE, ProfileError, load_profile

REMARKS_FILE = "remarks.yaml"

#: The file's own version. A file from a later build is refused rather than half read.
FILE_VERSION = 1

#: What each run counts for beside the one after it. One run moves an axis a quarter of the way
#: to its cap, two that agree 44%, three 58%, and no number of them all the way.
KEPT_FROM_ONE_RUN_TO_THE_NEXT = 0.75

#: Below this share of the cap, remarks cancel: one run each way comes to 0.06.
CANCELLED = 0.1

#: A level or a yes/no cannot move a little, so it moves once, when three runs agree.
ENOUGH_FOR_A_WHOLE_STEP = 0.5

#: The furthest that finish times move the pacing curve, either way.
PACE_CAP = 0.15

#: The topic finish times are kept under. Not something to pick a direction for.
PACE = "pace"

#: Runs named in one line. The rest are counted.
NAMED_RUNS = 3


@dataclass(frozen=True)
class Topic:
    """One thing a runner can remark on, and the entry it moves."""

    key: str
    label: str
    axis: str
    #: The word that moves the entry up, and the one that moves it down.
    up: str
    down: str
    #: The same two in a sentence.
    up_text: str
    down_text: str
    #: The most that remarks ever move the entry from what it is without them.
    cap: float
    #: What a moved number is rounded to.
    step: float = 0.01
    unit: str = ""
    part: str | None = None

    def sign(self, way: str) -> int:
        return 1 if way == self.up else -1

    def text(self, way: str) -> str:
        return self.up_text if way == self.up else self.down_text


TOPICS: dict[str, Topic] = {
    t.key: t
    for t in (
        Topic("hills", "Hills", "grade", "more", "fewer", "more hills", "fewer hills", 0.3,
              part="hills"),
        Topic("traffic", "Traffic", "traffic_tolerance", "busier", "quieter",
              "busier roads are fine", "quieter roads", 1.0, step=1.0),
        Topic("surface", "Surface", "surface", "dirt", "paved", "more dirt", "more pavement",
              INFERRED_WEIGHT),
        Topic("sun", "Sun", "sun", "sun", "shade", "more sun", "more shade", 0.3),
        Topic("stops", "Stops", "stops_tolerance", "more", "fewer", "more stops are fine",
              "fewer stops", 1.0, step=0.05, unit=" per km"),
        Topic("darkness", "Darkness", "darkness_tolerance", "dark", "lit",
              "unlit in the dark is fine", "lit in the dark", 1.0),
        Topic("detours", "Detours", "detour_tolerance_pct", "more", "fewer",
              "longer detours are fine", "shorter detours", 5.0, step=0.25, unit="%"),
        Topic("scenery", "Scenery", "scenery_vs_directness", "scenic", "direct", "more scenic",
              "more direct", 0.3),
        Topic("water", "Water", "water_gap_max_min", "later", "sooner",
              "water further apart is fine", "water sooner", 20.0, step=1.0, unit=" min"),
        Topic("toilets", "Toilets", "toilet_gap_max_min", "later", "sooner",
              "toilets further apart are fine", "toilets sooner", 30.0, step=1.0, unit=" min"),
        Topic("carry", "Water carried", "carry_capacity_ml", "more", "less", "carry more water",
              "carry less water", 150.0, step=10.0, unit=" ml"),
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
    temp_c: float | None = None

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

    def overlaps(self, other: Said) -> bool:
        if self.start_m is None or self.end_m is None:
            return True
        if other.start_m is None or other.end_m is None:
            return True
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
    ran_on: date
    said_on: date
    said: tuple[Said, ...] = ()
    took: Took | None = None
    #: What they typed. Kept, and never read into anything without a confirmed proposal.
    words: str | None = None

    def lines(self) -> list[str]:
        out = [each.words() for each in self.said]
        if self.took is not None:
            out.append(self.took.words())
        if self.words:
            out.append(f'"{self.words}"')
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

#: The API saves from a thread pool, and a remark is a read, a change and a write.
_WRITING = Lock()


def load_remarks(directory: Path | None = None) -> Remarks:
    """Every remark kept beside the profile. A missing file is none; a broken one is an error."""
    path = (directory or standing_dir()) / REMARKS_FILE
    raw = _read(path)
    if (written := raw.get("version", FILE_VERSION)) != FILE_VERSION:
        raise ProfileError(f"{path} is version {written}; this build reads {FILE_VERSION}")
    try:
        return Remarks.model_validate(raw)
    except ValidationError as exc:
        raise ProfileError(f"{path}: {reason(exc)}") from exc


def add_remark(remark: Remark, directory: Path | None = None) -> Remark:
    """Keep one more. Nothing already said is changed."""
    with _WRITING:
        held = load_remarks(directory)
        kept = remark.model_copy(update={"id": held.last_id + 1})
        _save(
            held.model_copy(update={"last_id": kept.id, "remarks": (*held.remarks, kept)}),
            directory,
        )
    return kept


def take_back(plan_id: str, directory: Path | None = None) -> int:
    """Delete everything said about one plan's runs, and say how many remarks that was."""
    with _WRITING:
        held = load_remarks(directory)
        gone = len(held.about(plan_id))
        if gone:
            left = tuple(each for each in held.remarks if each.plan != plan_id)
            _save(held.model_copy(update={"remarks": left}), directory)
    return gone


def undo_inferred(what: str | None = None, *, profile_path: Path | None = None) -> list[str]:
    """Set aside what was inferred, of one topic or entry or of all, and return its lines.

    The remarks stay in the file and stop counting. What is said later counts from nothing.
    """
    where = standing_dir(profile_path)
    named = _named(what)
    lines = inferred_lines(profile_in_use(profile_path), only=axes_named(what))
    with _WRITING:
        held = load_remarks(where)
        # With nothing inferred yet there may still be two runs waiting for a third.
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


def _save(remarks: Remarks, directory: Path | None) -> None:
    _write(
        (directory or standing_dir()) / REMARKS_FILE,
        remarks.model_dump(mode="json", exclude_none=True),
        "What you said after your runs. `longrun feedback` adds to it, `longrun profile undo` "
        "sets it aside. Not a label.",
    )


def reason(exc: ValidationError) -> str:
    first = exc.errors()[0]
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
    """The profile with the remarks on top, and why any of them moved nothing."""

    profile: PreferenceProfile
    #: Topic to the reason it moved nothing. Only topics something was said about.
    unmoved: dict[str, str]


def profile_in_use(path: Path | None = None) -> PreferenceProfile:
    """What a plan is made with: the profile file, and what the runner's remarks infer.

    `store.load_profile` is the file alone, which is what a stated change is written over.
    """
    where = standing_dir(path)
    return infer(load_profile(path), load_remarks(where), load_standing(where).floors).profile


def infer(profile: PreferenceProfile, remarks: Remarks, floors: SafetyFloors) -> Inference:
    """Move each entry nobody stated by what every remark so far comes to. Writes nothing."""
    moved: dict[str, PreferenceEntry[Any]] = {}
    unmoved: dict[str, str] = {}
    for key, topic in TOPICS.items():
        by_part = _heard(topic, remarks, profile)
        if not by_part:
            continue
        held: PreferenceEntry[Any] = moved.get(topic.axis, getattr(profile, topic.axis))
        if held.provenance >= Provenance.STATED:
            unmoved[key] = "you set this yourself, and that is what plans use"
            continue
        for part, runs in by_part.items():
            if part == _NO_TEMPERATURE:
                unmoved[key] = "the plan had no temperature there; say it with the remark"
                continue
            leaning = _leaning([run.value for run in runs])
            entry, why = _step(topic, part, held, leaning, runs, floors)
            if why is not None:
                unmoved[key] = why
            else:
                held = moved[topic.axis] = entry
                unmoved.pop(key, None)

    times = _times(remarks, profile)
    if times:
        if profile.pacing.provenance >= Provenance.STATED:
            unmoved[PACE] = "you set this yourself, and that is what plans use"
        else:
            moved["pacing"] = _paced(profile, times)
    return Inference(profile.model_copy(update=moved), unmoved)


def inferred_lines(profile: PreferenceProfile, only: Iterable[str] | None = None) -> list[str]:
    """Every line a plan's profile carries about what remarks moved."""
    wanted = set(type(profile).model_fields if only is None else only) - {"version"}
    return [
        each.text
        for axis in type(profile).model_fields
        if axis in wanted
        for each in getattr(profile, axis).inferred_from
    ]


def _leaning(newest_first: Sequence[float]) -> float:
    """Every run's word as one number from -1 to 1, the newest counting most."""
    kept = KEPT_FROM_ONE_RUN_TO_THE_NEXT
    return (1.0 - kept) * sum(value * kept**age for age, value in enumerate(newest_first))


#: Where a remark about sun goes when nothing says how warm it was.
_NO_TEMPERATURE = "?"


def _heard(
    topic: Topic, remarks: Remarks, profile: PreferenceProfile
) -> dict[str | None, list[_Heard]]:
    """What each run said on a topic, newest run first, by the part of the entry it is about.

    A run counts once however much was said of it. A later word on a stretch replaces an earlier
    one on the same ground, and stretches that disagree meet in the middle.
    """
    by_run: dict[tuple[str, date], list[tuple[int, Said]]] = {}
    for remark in remarks.remarks:
        if remark.id <= remarks.undone.get(topic.key, 0):
            continue
        said = [each for each in remark.said if each.topic == topic.key]
        if not said:
            continue
        run = by_run.setdefault((remark.plan, remark.ran_on), [])
        run[:] = [(n, old) for n, old in run if not any(old.overlaps(new) for new in said)]
        run.extend((remark.id, each) for each in said)

    parts: dict[str | None, list[_Heard]] = {}
    for (_, ran_on), run in by_run.items():
        split: dict[str | None, list[tuple[int, Said]]] = {}
        for number, each in run:
            split.setdefault(_part(topic, each, profile), []).append((number, each))
        for part, about in split.items():
            parts.setdefault(part, []).append(
                _Heard(
                    ran_on=ran_on,
                    order=max(number for number, _ in about),
                    value=sum(topic.sign(each.way) for _, each in about) / len(about),
                    words=f"{'; '.join(each.words() for _, each in about)} on {ran_on}",
                )
            )
    for runs in parts.values():
        runs.sort(key=lambda run: (run.ran_on, run.order), reverse=True)
    return parts


def _part(topic: Topic, said: Said, profile: PreferenceProfile) -> str | None:
    """Sun has two weights, and the temperature says which one a remark is about."""
    if topic.axis != "sun":
        return topic.part
    if said.temp_c is None:
        return _NO_TEMPERATURE
    return "hot" if said.temp_c > profile.sun.value.pivot_c else "cool"


def _step(
    topic: Topic,
    part: str | None,
    held: PreferenceEntry[Any],
    leaning: float,
    runs: list[_Heard],
    floors: SafetyFloors,
) -> tuple[PreferenceEntry[Any], str | None]:
    """The entry moved, or the reason it stays."""
    if abs(leaning) < CANCELLED:
        return held, "your remarks about this cancel out"
    was = getattr(held.value, part) if part else held.value
    weight = held.weight
    now: Any
    if topic.key == "surface":
        was, now, weight = _surface(held, leaning * topic.cap)
    elif isinstance(was, bool) or topic.step == 1.0 == topic.cap:
        if abs(leaning) < ENOUGH_FOR_A_WHOLE_STEP:
            return held, "this moves a whole step at a time, once three runs agree"
        up = 1 if leaning > 0 else -1
        now = up > 0 if isinstance(was, bool) else was + up
    else:
        now = round(round((was + leaning * topic.cap) / topic.step) * topic.step, 4)
    if topic.key != "surface" and not isinstance(was, bool):
        now = _allowed(topic, part, was, now, floors)
    if now == was:
        return held, "it is already as far that way as a remark or a safety floor lets it go"

    label = "sun when it is " + part if topic.axis == "sun" and part else topic.label.lower()
    count = f"{len(runs)} run{'' if len(runs) == 1 else 's'}"
    line = InferredFrom(
        part=part,
        runs=len(runs),
        text=f"{label} {_shown(now, topic)}, not {_shown(was, topic)}: "
        f"inferred from {count}: {_listed([run.words for run in runs])}",
    )
    value: Any = now
    if topic.key == "surface":
        value = now.partition(" ")[0]
    elif part:
        value = held.value.model_copy(update={part: now})
    entry = held.model_copy(
        update={
            "value": value,
            "weight": weight,
            "provenance": Provenance.INFERRED,
            "updated": max([run.ran_on for run in runs] + ([held.updated] if held.updated else [])),
            "inferred_from": (*held.inferred_from, line),
        }
    )
    return entry, None


def _surface(held: PreferenceEntry[Any], by: float) -> tuple[str, str, float]:
    """Dirt and paved as one line through `mixed`, so a remark can weaken what a history found."""
    toward = {"dirt": 1.0, "paved": -1.0}.get(held.value, 0.0) * held.weight
    now = round(min(max(toward + by, -INFERRED_WEIGHT), INFERRED_WEIGHT), 3)
    # Under a tenth of the most it can be, it is no preference: the shipped entry again.
    kind, weight = "dirt" if now > 0 else "paved", abs(now)
    if weight < CANCELLED * INFERRED_WEIGHT:
        kind, weight = "mixed", 0.1
    return f"{held.value} (weight {held.weight:g})", f"{kind} (weight {weight:g})", weight


def _allowed(topic: Topic, part: str | None, was: float, now: float, floors: SafetyFloors) -> float:
    """A moved number inside what the runner may state, and never past one of their floors.

    A floor stops a loosening. It does not pull back an entry that is already past it: a plan
    uses the floor there whatever the entry says.
    """
    low, high = STATED_RANGE[f"{topic.axis}.{part}" if part else topic.axis]
    if topic.axis == "water_gap_max_min":
        high = min(high, floors.dry_gap_hard_min)
    elif topic.axis == "traffic_tolerance":
        high = min(high, MAX_TRAFFIC_TOLERANCE, floors.lts_hard - 1)
    bounded = min(max(now, min(low, was)), max(high, was))
    return int(bounded) if isinstance(was, int) else bounded


def _shown(value: Any, topic: Topic) -> str:
    if isinstance(value, bool):
        return "accepted" if value else "not accepted"
    return value if isinstance(value, str) else f"{value:g}{topic.unit}"


def _listed(words: list[str]) -> str:
    more = len(words) - NAMED_RUNS
    return "; ".join(words[:NAMED_RUNS]) + (f"; and {more} more" if more > 0 else "")


def _times(remarks: Remarks, profile: PreferenceProfile) -> list[tuple[Remark, Took]]:
    """The last word on how long each run took, newest run first.

    A run from before the history was read is left to the history, which has it already.
    """
    since = profile.pacing.updated
    by_run: dict[tuple[str, date], tuple[Remark, Took]] = {}
    for remark in remarks.remarks:
        if remark.took is None or remark.id <= remarks.undone.get(PACE, 0):
            continue
        if since is not None and remark.ran_on < since:
            continue
        by_run[(remark.plan, remark.ran_on)] = (remark, remark.took)
    return sorted(by_run.values(), key=lambda each: (each[0].ran_on, each[0].id), reverse=True)


def _paced(profile: PreferenceProfile, times: list[tuple[Remark, Took]]) -> PreferenceEntry[Any]:
    """The pacing curve moved towards what the runs took."""
    held = profile.pacing
    ratios = [
        took.predicted_s / took.took_s * took.plan_flat_ms / held.value.flat_speed_ms - 1.0
        for _, took in times
    ]
    scale = 1.0 + round(min(max(_leaning(ratios), -PACE_CAP), PACE_CAP), 3)
    curves = held.value.moved_by(scale, len(times), max(took.distance_m for _, took in times))
    change = f"{abs(scale - 1.0):.1%} {'faster' if scale > 1.0 else 'slower'}"
    count = f"{len(times)} run{'' if len(times) == 1 else 's'}"
    line = InferredFrom(
        runs=len(times),
        text=f"pace {'unchanged' if scale == 1.0 else change}: inferred from {count}: "
        + _listed([f"{took.words()} on {remark.ran_on}" for remark, took in times]),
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
    "infer",
    "inferred_lines",
    "load_remarks",
    "profile_in_use",
    "take_back",
    "undo_inferred",
]
