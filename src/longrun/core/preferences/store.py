"""Loading, saving and overriding the preference profile (scope 6.3).

Two rules the storage layer is responsible for:

* **Per-run overrides do not persist** unless the user confirms. `apply_overrides`
  returns a new profile and never writes; `save_profile` is a separate, explicit call.
  A conversational "let's avoid dirt today" must not silently become a standing
  preference.
* **`stated` beats `inferred` beats `default`.** `merge` refuses to let a lower-provenance
  entry overwrite a higher one, so an inference drawn from post-run feedback cannot
  quietly replace something the user said.

Safety floors are checked on the way in, not on the way out: a profile that would
suppress a hard flag is rejected at load and at override, so no downstream scorer has to
remember to re-check.
"""

from __future__ import annotations

import math
import os
from collections.abc import Iterator, Mapping
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from longrun.core.models.profile import PreferenceEntry, PreferenceProfile, Provenance
from longrun.core.plan.whole import read_whole, write_whole
from longrun.core.preferences.alone import alone_in
from longrun.core.preferences.floors import (
    FloorViolation,
    check_traffic_tolerance,
    check_water_gap,
)
from longrun.core.preferences.wording import NO_WEIGHT, WEIGHT_MEANINGS, WEIGHT_ONLY_ADDS

DEFAULTS_PATH = Path(__file__).with_name("defaults.yaml")

#: Where a user's profile lives when the caller does not say (scope 6.3).
USER_PROFILE_PATH = Path.home() / ".longrun" / "profile.yaml"

#: Overrides `USER_PROFILE_PATH`. `.env.example` has documented it since the scaffold and
#: nothing read it, which did not matter while a profile changed only thresholds. Since M24
#: a profile can hold a fitted routing vector, and a test that loaded the runner's own file
#: would route with it - a cache miss in every cassette, on one machine and not in CI.
PROFILE_PATH_ENV_VAR = "LONGRUN_PROFILE_PATH"


def profile_path_from_env(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    configured = source.get(PROFILE_PATH_ENV_VAR, "").strip()
    return Path(configured).expanduser() if configured else USER_PROFILE_PATH


class ProfileError(ValueError):
    """A profile file could not be read or was not valid."""


def load_defaults() -> PreferenceProfile:
    """The shipped scope 6.3 table, every entry with provenance `default`."""
    raw = yaml.safe_load(DEFAULTS_PATH.read_text(encoding="utf-8"))
    return PreferenceProfile.model_validate(raw)


def load_profile(path: Path | None = None) -> PreferenceProfile:
    """Load a user profile, falling back to the shipped defaults.

    A missing file is normal, not an error: a first-time user has no profile and scope
    6.3 forbids an up-front questionnaire to create one.
    """
    target = path or profile_path_from_env()
    if not target.exists():
        return load_defaults()

    try:
        raw = yaml.safe_load(read_whole(target)) or {}
    except yaml.YAMLError as exc:
        raise ProfileError(f"could not parse profile at {target}: {exc}") from exc

    merged = load_defaults().model_dump()
    merged.update(_somebody_s(raw))
    profile = PreferenceProfile.model_validate(merged)
    return _check_floors(profile)


def _somebody_s(raw: dict[str, Any]) -> dict[str, Any]:
    """The file's entries, with one that does not say who said it taken as `stated`.

    Everything this project writes says so, so an entry that does not was typed by the runner,
    and the parts of it they typed are the parts they stated.
    """
    out = dict(raw)
    for key, entry in raw.items():
        if key in STATABLE and isinstance(entry, dict) and "provenance" not in entry:
            value = entry.get("value")
            parts = {"stated_parts": tuple(value)} if isinstance(value, dict) else {}
            out[key] = {**entry, "provenance": Provenance.STATED, **parts}
    return out


def save_profile(profile: PreferenceProfile, path: Path | None = None) -> Path:
    """Persist a profile. Called only after the user confirms a change (scope 6.3)."""
    target = path or profile_path_from_env()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        yaml.safe_dump(profile.model_dump(mode="json"), sort_keys=False),
        encoding="utf-8",
    )
    return target


def save_entry(
    key: str,
    entry: PreferenceEntry[Any],
    path: Path | None = None,
    *,
    comment: str | None = None,
) -> Path:
    """Write one axis into a profile file and leave every other line of it as it was.

    `save_profile` dumps the whole model, which is right for a file this project wrote and
    wrong for one a runner keeps by hand: their comments go, and every default they never
    stated is written out as though they had. So this replaces the one top-level block for
    `key` - its line and the indented lines under it - or appends it, with `comment` above
    it, when the file has none. Everything else is copied byte for byte.

    Checked before it lands: the new text must load as a profile, pass the safety floors,
    and read back `entry` for `key`. Written through a temporary file, so a failure leaves
    the old one whole, and alone with it, so that two axes saved at once are both kept.
    """
    if key not in PreferenceProfile.model_fields or key == "version":
        raise ProfileError(f"unknown preference {key!r}")
    target = path or profile_path_from_env()
    with alone_in(target.parent):
        _put_entry(key, entry, target, comment)
    return target


def save_stated(
    key: str,
    value: Any,
    weight: float | None = None,
    on: date | None = None,
    path: Path | None = None,
) -> PreferenceProfile:
    """`state_entry` on the profile as it is on disk, and `save_entry`, as one step.

    `{"cool": 0}` keeps the other parts of its axis from the file. Read before another save and
    written after it, they would undo what that one said.
    """
    target = path or profile_path_from_env()
    with alone_in(target.parent):
        stated = state_entry(load_profile(target), key, value, weight, on)
        _put_entry(key, getattr(stated, key), target)
    return stated


def _put_entry(
    key: str, entry: PreferenceEntry[Any], target: Path, comment: str | None = None
) -> None:
    """What `save_entry` does, for a caller that is `alone_in` the folder."""
    import re

    existing = read_whole(target) if target.exists() else ""
    block = yaml.safe_dump({key: entry.model_dump(mode="json")}, sort_keys=False)

    lines = existing.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if re.match(rf"{key}\s*:", line)), None)
    if start is None:
        gap = "" if not existing.strip() else ("\n" if existing.endswith("\n") else "\n\n")
        header = "".join(f"# {line}".rstrip() + "\n" for line in (comment or "").splitlines())
        text = existing + gap + header + block
    else:
        end = start + 1
        # The block is its own line and everything indented under it. A comment or a key
        # back at column 0 is the next entry's, and so are the blank lines before it.
        while end < len(lines) and (not lines[end].strip() or lines[end][0] in " \t"):
            end += 1
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
        text = "".join(lines[:start]) + block + "".join(lines[end:])

    try:
        raw = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:  # pragma: no cover - the block is safe_dump's own output
        raise ProfileError(f"writing {key} would leave {target} unreadable: {exc}") from exc
    merged = load_defaults().model_dump()
    merged.update(raw)
    written = _check_floors(PreferenceProfile.model_validate(merged))
    if getattr(written, key) != entry:
        raise ProfileError(f"writing {key} into {target} would not read back what was written")

    write_whole(target, text)


#: A surface preference said out loud and given no strength. The shipped entry's 0.1 belongs
#: to `mixed`, which flags nothing; carried onto "I like dirt" it would weigh a tenth of it.
STATED_SURFACE_WEIGHT = 0.5


def _surface_weight(current: PreferenceEntry[Any], value: Any) -> float:
    """The strength of a surface somebody names without one, for a run or for good."""
    if current.provenance >= Provenance.STATED:
        return current.weight
    return 0.1 if value == "mixed" else STATED_SURFACE_WEIGHT


#: What each number may be when somebody states it, a part of an axis under its dotted name.
#: The model accepts any float, so a file kept by hand still loads; a value typed at a prompt
#: is worth refusing with a reason. `describe` prints these beside each control, so what a
#: panel says may be typed is what is accepted.
STATED_RANGE: dict[str, tuple[float, float]] = {
    "water_gap_max_min": (1.0, float("inf")),
    "toilet_gap_max_min": (1.0, float("inf")),
    "carry_capacity_ml": (0.0, float("inf")),
    "traffic_tolerance": (1.0, float("inf")),
    "detour_tolerance_pct": (0.0, 100.0),
    "stops_tolerance": (0.0, float("inf")),
    "scenery_vs_directness": (-1.0, 1.0),
    "sun.cool": (-1.0, 1.0),
    "sun.hot": (-1.0, 1.0),
    "sun.pivot_c": (0.0, 40.0),
    "grade.max_climb_pct": (1.0, 40.0),
    "grade.max_descent_pct": (1.0, 40.0),
    "grade.hills": (-1.0, 1.0),
}


#: The scope 6.3 axes a runner may state. `pacing` is measured from runs and `routing` is
#: fitted by `longrun tune --save`; neither is something a person types.
STATABLE = (
    "sun",
    "water_gap_max_min",
    "toilet_gap_max_min",
    "carry_capacity_ml",
    "traffic_tolerance",
    "surface",
    "grade",
    "detour_tolerance_pct",
    "stops_tolerance",
    "darkness_tolerance",
    "scenery_vs_directness",
)


def _numbers(value: Any) -> Iterator[tuple[str, float]]:
    """Every number in an entry's value, with the name of the part it is."""
    parts = value.model_dump() if hasattr(value, "model_dump") else {"": value}
    for name, part in parts.items():
        if isinstance(part, float):
            yield (f".{name}" if name else ""), part


def _check_weight(key: str, weight: Any) -> None:
    """Refuse a weight that nothing would read, or that would count a safety matter for less."""
    if not isinstance(weight, int | float) or weight == 0:
        return  # nothing given, or for the model to refuse
    if key not in WEIGHT_MEANINGS and key not in NO_WEIGHT:
        raise ProfileError(f"{key} is measured or fitted, and takes no weight")
    if key in NO_WEIGHT:
        raise ProfileError(f"{key} takes no weight: {NO_WEIGHT[key]}")
    if key in WEIGHT_ONLY_ADDS and weight < 0:
        raise FloorViolation(
            f"{key} takes a weight from 0 to 1, not {weight:g}: going without water is a safety "
            "matter, and can be made to count for more and never for less"
        )


def parts_said(entry: PreferenceEntry[Any], shipped: PreferenceEntry[Any]) -> set[str]:
    """The parts of an entry somebody named. One stated before parts were recorded, or by hand,
    named the parts that are not the shipped ones, as far as anybody can tell."""
    if entry.stated_parts or entry.provenance != Provenance.STATED:
        return set(entry.stated_parts)
    return _moved(entry.value, shipped.value)


def _moved(value: Any, other: Any) -> set[str]:
    return {
        name for name in type(value).model_fields if getattr(value, name) != getattr(other, name)
    }


def state_entry(
    profile: PreferenceProfile,
    key: str,
    value: Any,
    weight: float | None = None,
    on: date | None = None,
) -> PreferenceProfile:
    """The profile with one axis set to what the runner said, as `stated`. Writes nothing.

    `value` may name part of an axis that has parts - `{"hot": -1}` leaves `cool` and
    `pivot_c` as they were - because that is how people say things. The result has been
    validated and has passed the safety floors; `save_entry` is what puts it on disk, once
    the runner has confirmed it.

    Raises `ProfileError` for a key or a value that is not one, `FloorViolation` for one that
    would loosen a safety floor.
    """
    if key not in PreferenceProfile.model_fields or key == "version":
        raise ProfileError(f"unknown preference {key!r}")
    if key not in STATABLE:
        raise ProfileError(f"{key} is measured or fitted, not stated; one of {', '.join(STATABLE)}")
    current: PreferenceEntry[Any] = getattr(profile, key)
    #: What the runner named, which is what is held to a range: a part a hand-kept file set
    #: outside it is not theirs to answer for while they are talking about another.
    named = [key]
    parts: tuple[str, ...] = ()
    if not isinstance(value, dict) and isinstance(value, bool) != isinstance(current.value, bool):
        # `True` is an `int` in Python, so a toggle sent to a number would read as 1.
        raise ProfileError(f"{key} takes a {type(current.value).__name__}, not {value!r}")
    if isinstance(value, dict) and hasattr(current.value, "model_dump"):
        unknown = set(value) - set(type(current.value).model_fields)
        if unknown:
            raise ProfileError(f"{key} has no part called {', '.join(sorted(unknown))}")
        named = [f"{key}.{part}" for part in value]
        said = set(value) | parts_said(current, type(profile).model_fields[key].default)
        parts = tuple(name for name in type(current.value).model_fields if name in said)
        value = {**current.value.model_dump(), **value}
    _check_weight(key, weight)
    if weight is None:
        weight = _surface_weight(current, value) if key == "surface" else current.weight

    entry = {
        "value": value,
        "weight": weight,
        "provenance": Provenance.STATED,
        "updated": on,
        "stated_parts": parts,
    }
    try:
        stated = PreferenceProfile.model_validate({**profile.model_dump(), key: entry})
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"][2:])
        raise ProfileError(f"{key}{'.' + where if where else ''}: {first['msg']}") from exc

    for name in named:
        if name not in STATED_RANGE:
            continue
        low, high = STATED_RANGE[name]
        _, _, part = name.partition(".")
        number = getattr(stated, key).value
        number = getattr(number, part) if part else number
        if not (math.isfinite(number) and low <= number <= high):
            limit = f"at least {low:g}" if high == float("inf") else f"between {low:g} and {high:g}"
            raise ProfileError(f"{name} must be {limit}, not {number:g}")
    for part, given in _numbers(getattr(stated, key).value):
        if not math.isfinite(given):
            raise ProfileError(f"{key}{part} must be a finite number, not {given:g}")
    return _check_floors(stated)


def state_overrides(
    profile: PreferenceProfile, overrides: Mapping[str, Any], on: date | None = None
) -> tuple[PreferenceProfile, dict[str, tuple[Any, float | None]]]:
    """What a plan was run with for that run only, as standing preferences (scope 6.3, "keep that").

    The profile with all of them stated, and for each entry the value and weight to state. Writes
    nothing: `save_entry` does, once the runner has confirmed. One that is refused raises, so that
    none is saved without the others. An entry that is as the runner stated it already is left out.
    """
    named: dict[str, tuple[Any, float | None]] = {}
    for key in sorted(overrides):  # the order a plan applies them in
        given = overrides[key]
        axis, _, part = key.partition(".")
        whole = isinstance(given, dict) and "value" in given
        value = given["value"] if whole else given
        before, weight = named.get(axis, ({}, None))
        if part == "weight":
            held = getattr(profile, axis, None)
            if axis not in named and isinstance(held, PreferenceEntry):
                before = {} if hasattr(held.value, "model_dump") else held.value
            named[axis] = before, given
            continue
        if part:
            value = {**(before if isinstance(before, dict) else {}), part: value}
        named[axis] = value, given.get("weight") if whole else weight
    stated = profile
    for axis, (value, weight) in named.items():
        stated = state_entry(stated, axis, value, weight, on=on)

    def as_said(entry: PreferenceEntry[Any]) -> dict[str, Any]:
        return entry.model_dump(exclude={"updated", "inferred_from"})

    return stated, {
        axis: said
        for axis, said in named.items()
        if as_said(getattr(stated, axis)) != as_said(getattr(profile, axis))
    }


def describe_entry(entry: PreferenceEntry[Any]) -> str:
    """One entry on one line: its value, its strength where it has one, and who said so."""
    value = entry.value
    if hasattr(value, "model_dump"):
        value = ", ".join(f"{key} {part:g}" for key, part in value.model_dump().items())
    elif isinstance(value, float):
        value = f"{value:g}"
    elif isinstance(value, bool):
        value = "yes" if value else "no"
    weight = f", weight {entry.weight:+g}" if entry.weight else ""
    when = f" {entry.updated:%Y-%m-%d}" if entry.updated else ""
    return f"{value}{weight} ({entry.provenance.name.lower()}{when})"


def apply_overrides(profile: PreferenceProfile, overrides: dict[str, Any]) -> PreferenceProfile:
    """Return a profile with per-run overrides applied. Never writes to disk.

    An override may carry a bare value (`{"traffic_tolerance": 3}`) or a full entry
    (`{"traffic_tolerance": {"value": 3, "provenance": 2}}`); the bare form keeps the
    existing provenance, because using an override to change provenance would be exactly
    the silent persistence scope 6.3 forbids.
    """
    if not overrides:
        return profile

    data = profile.model_dump()
    for key, value in overrides.items():
        if key not in data:
            raise ProfileError(f"unknown preference {key!r}")
        given = value if isinstance(value, dict) and "value" in value else {"value": value}
        _check_weight(key, given.get("weight"))
        if key == "surface" and "weight" not in given:
            given = {**given, "weight": _surface_weight(profile.surface, given["value"])}
        data[key] = {**data[key], **given}

    applied = PreferenceProfile.model_validate(data)
    for key in overrides:
        before, after = getattr(profile, key), getattr(applied, key)
        if after.inferred_from:
            after = after.model_copy(update={"inferred_from": _still_inferred(before, after)})
            applied = applied.model_copy(update={key: after})
        # The parts this run names, so that a limit given for one run is somebody's word.
        if hasattr(after.value, "model_dump") and (moved := _moved(after.value, before.value)):
            shipped = type(profile).model_fields[key].default
            named = tuple(sorted(moved | parts_said(before, shipped)))
            applied = applied.model_copy(
                update={key: after.model_copy(update={"stated_parts": named})}
            )
    return _check_floors(applied)


def _still_inferred(before: PreferenceEntry[Any], after: PreferenceEntry[Any]) -> tuple[Any, ...]:
    """What remarks inferred of an entry that this run's own word has left as it was."""
    if not hasattr(after.value, "model_dump"):
        return ()
    moved = _moved(after.value, before.value)
    return tuple(each for each in after.inferred_from if each.part not in moved)


def merge(
    base: PreferenceProfile, incoming: PreferenceProfile
) -> tuple[PreferenceProfile, list[str]]:
    """Merge `incoming` into `base`, honouring provenance precedence.

    Returns the merged profile and the keys that were refused, so the caller can tell the
    user what was not applied rather than leaving them to discover it.
    """
    merged = base.model_dump()
    refused: list[str] = []

    for key in type(base).model_fields:
        if key == "version":
            continue
        base_entry: PreferenceEntry[Any] = getattr(base, key)
        new_entry: PreferenceEntry[Any] = getattr(incoming, key)
        if new_entry == base_entry:
            continue
        if new_entry.supersedes(base_entry):
            merged[key] = new_entry.model_dump()
        else:
            refused.append(key)

    return _check_floors(PreferenceProfile.model_validate(merged)), refused


def _check_floors(profile: PreferenceProfile) -> PreferenceProfile:
    """Reject a profile that would suppress a hard flag (scope 6.3)."""
    check_traffic_tolerance(profile.traffic_tolerance.value)
    check_water_gap(profile.water_gap_max_min.value)
    return profile
