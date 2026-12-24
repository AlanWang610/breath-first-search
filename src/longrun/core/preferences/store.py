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

import os
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from longrun.core.models.profile import PreferenceEntry, PreferenceProfile, Provenance
from longrun.core.preferences.floors import check_traffic_tolerance, check_water_gap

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


#: The scope 6.3 axes a runner may state. `pacing` and `routing` are derived, and the safety
#: floors are not in the profile at all (`floors.py`).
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

_AT_LEAST: dict[str, float] = {
    "water_gap_max_min": 1,
    "toilet_gap_max_min": 1,
    "carry_capacity_ml": 0,
    "traffic_tolerance": 1,
    "detour_tolerance_pct": 0,
    "stops_tolerance": 0,
}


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
        raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ProfileError(f"could not parse profile at {target}: {exc}") from exc

    merged = load_defaults().model_dump()
    merged.update(raw)
    profile = PreferenceProfile.model_validate(merged)
    return _check_floors(profile)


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
    the old one whole.
    """
    import re

    if key not in PreferenceProfile.model_fields or key == "version":
        raise ProfileError(f"unknown preference {key!r}")
    target = path or profile_path_from_env()
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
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

    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_name(target.name + ".tmp")
    staging.write_text(text, encoding="utf-8", newline="")
    staging.replace(target)
    return target


def state_entry(
    profile: PreferenceProfile,
    key: str,
    value: Any,
    *,
    on: date,
    weight: float | None = None,
) -> PreferenceProfile:
    """The profile with `key` as the runner now states it: validated, floor-checked, `stated`.

    The one function a preference panel, a chat reply and a command all call to turn "this is
    what I want" into an entry `save_entry` can write. It writes nothing, so a caller can
    show the change before a person confirms it.

    A value with several parts may be given in part: `{"cool": 0.5}` for `sun` keeps the
    `hot` and the pivot the profile already holds, because a runner who said something about
    cool mornings said nothing about hot afternoons. `pacing` and `routing` are refused -
    one is measured from runs and the other fitted by `longrun tune --save`, and neither is
    something a person types.
    """
    if key not in STATABLE:
        raise ProfileError(
            f"{key!r} is not a preference that can be stated; one of {', '.join(STATABLE)}"
        )
    current: PreferenceEntry[Any] = getattr(profile, key)
    held = current.model_dump()
    if isinstance(value, dict) and isinstance(held["value"], dict):
        if unknown := sorted(set(value) - set(held["value"])):
            raise ProfileError(f"{key} has no {', '.join(unknown)}")
        value = {**held["value"], **value}
    elif isinstance(value, bool) != isinstance(held["value"], bool):
        # `True` is an `int` in Python, so a toggle sent to a number would read as 1.
        raise ProfileError(f"{key} takes a {type(held['value']).__name__}, not {value!r}")

    data = profile.model_dump()
    data[key] = {
        "value": value,
        "weight": held["weight"] if weight is None else weight,
        "provenance": Provenance.STATED,
        "updated": on,
    }
    try:
        stated = PreferenceProfile.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'][1:])}: {e['msg']}".lstrip(": ")
            for e in exc.errors()
        )
        raise ProfileError(f"{key}: {problems}") from exc
    _check_ranges(key, getattr(stated, key).value)
    return _check_floors(stated)


def _check_ranges(key: str, value: Any) -> None:
    """The model's types admit a water gap of -5 minutes; nobody means one."""
    if key in _AT_LEAST and not value >= _AT_LEAST[key]:
        raise ProfileError(f"{key} must be at least {_AT_LEAST[key]:g}, not {value:g}")
    if key == "scenery_vs_directness" and not -1.0 <= value <= 1.0:
        raise ProfileError(f"{key} runs from -1 (direct) to 1 (scenic), not {value:g}")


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
        if isinstance(value, dict) and "value" in value:
            data[key] = {**data[key], **value}
        else:
            data[key] = {**data[key], "value": value}

    return _check_floors(PreferenceProfile.model_validate(data))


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
