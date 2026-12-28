"""Preference and safety-floor tests (scope 6.3).

The floor tests are the important ones. A safety limit that can be edited through the
same path as a taste preference is not a safety limit, and the whole point of keeping
floors out of `PreferenceProfile` is that the separation holds mechanically.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from longrun.core.models.profile import PreferenceEntry, PreferenceProfile, Provenance
from longrun.core.preferences.floors import (
    DRY_GAP_HARD_MIN,
    LTS_HARD,
    MAX_TRAFFIC_TOLERANCE,
    WBGT_HARD_C,
    FloorViolation,
    SafetyFloors,
    check_traffic_tolerance,
    check_water_gap,
)
from longrun.core.preferences.store import (
    USER_PROFILE_PATH,
    ProfileError,
    apply_overrides,
    load_defaults,
    load_profile,
    merge,
    profile_path_from_env,
    save_profile,
    state_entry,
)

# --- shipped defaults -------------------------------------------------------


def test_defaults_yaml_parses_into_the_profile_model() -> None:
    """defaults.yaml is the scope 6.3 table; drift between it and the model is a bug."""
    profile = load_defaults()
    assert profile.water_gap_max_min.value == 90.0
    assert profile.toilet_gap_max_min.value == 150.0
    assert profile.carry_capacity_ml.value == 500.0
    assert profile.traffic_tolerance.value == 2
    assert profile.surface.value == "mixed"
    assert profile.grade.value.max_climb_pct == 10.0
    assert profile.detour_tolerance_pct.value == 10.0
    assert profile.stops_tolerance.value == 3.0
    assert profile.darkness_tolerance.value is False
    assert profile.scenery_vs_directness.value == 0.0


def test_every_shipped_entry_is_provenance_default() -> None:
    profile = load_defaults()
    for key in type(profile).model_fields:
        if key == "version":
            continue
        assert getattr(profile, key).provenance is Provenance.DEFAULT, key


def test_shipped_defaults_do_not_score_sun() -> None:
    """Scope 6.3: sun is reported, not costed, until the user says otherwise."""
    assert load_defaults().scores_sun is False


# --- safety floors ----------------------------------------------------------


def test_floors_may_be_tightened() -> None:
    assert SafetyFloors.tighten(wbgt_hard_c=27.0).wbgt_hard_c == 27.0
    assert SafetyFloors.tighten(dry_gap_hard_min=90.0).dry_gap_hard_min == 90.0


@pytest.mark.parametrize(
    ("field", "loosened"),
    [
        ("wbgt_hard_c", WBGT_HARD_C + 5),
        ("lts_hard", LTS_HARD + 1),
        ("crossing_hard_speed_kph", 100.0),
        ("dry_gap_hard_min", DRY_GAP_HARD_MIN + 60),
    ],
)
def test_no_floor_can_be_loosened(field: str, loosened: float) -> None:
    with pytest.raises(FloorViolation):
        SafetyFloors.tighten(**{field: loosened})


def test_direct_construction_still_refuses_to_loosen() -> None:
    """Even bypassing `tighten`, the model will not build a relaxed floor."""
    with pytest.raises(ValidationError):
        SafetyFloors(wbgt_hard_c=WBGT_HARD_C + 5)


def test_traffic_tolerance_cannot_reach_the_hard_lts_level() -> None:
    """Tolerating LTS 4 would silence a hard flag; the profile must not be able to."""
    assert check_traffic_tolerance(MAX_TRAFFIC_TOLERANCE) == MAX_TRAFFIC_TOLERANCE
    with pytest.raises(FloorViolation, match="hard flag"):
        check_traffic_tolerance(LTS_HARD)


def test_water_gap_preference_cannot_exceed_the_hard_floor() -> None:
    assert check_water_gap(120.0) == 120.0
    with pytest.raises(FloorViolation, match="hard dry-gap floor"):
        check_water_gap(DRY_GAP_HARD_MIN + 1)


def test_floors_are_not_fields_on_the_profile() -> None:
    """Structural: no preference edit can reach a safety limit (scope 6.3)."""
    fields = set(PreferenceProfile.model_fields)
    assert not fields & {"wbgt_hard_c", "lts_hard", "dry_gap_hard_min"}


# --- overrides --------------------------------------------------------------


def test_override_does_not_mutate_the_original() -> None:
    base = load_defaults()
    changed = apply_overrides(base, {"traffic_tolerance": 3})
    assert changed.traffic_tolerance.value == 3
    assert base.traffic_tolerance.value == 2


def test_bare_override_keeps_existing_provenance() -> None:
    """A per-run override must not promote itself to `stated` (scope 6.3)."""
    changed = apply_overrides(load_defaults(), {"traffic_tolerance": 3})
    assert changed.traffic_tolerance.provenance is Provenance.DEFAULT


def test_explicit_entry_override_may_set_provenance() -> None:
    changed = apply_overrides(
        load_defaults(),
        {"traffic_tolerance": {"value": 3, "provenance": Provenance.STATED}},
    )
    assert changed.traffic_tolerance.provenance is Provenance.STATED


def test_empty_override_is_a_no_op() -> None:
    base = load_defaults()
    assert apply_overrides(base, {}) is base


def test_unknown_preference_is_rejected() -> None:
    with pytest.raises(ProfileError, match="unknown preference"):
        apply_overrides(load_defaults(), {"favourite_colour": "blue"})


def test_override_cannot_breach_a_floor() -> None:
    with pytest.raises(FloorViolation):
        apply_overrides(load_defaults(), {"traffic_tolerance": 4})
    with pytest.raises(FloorViolation):
        apply_overrides(load_defaults(), {"water_gap_max_min": 999.0})


# --- merge and provenance precedence ---------------------------------------


def test_inferred_cannot_overwrite_stated() -> None:
    stated = PreferenceProfile(
        traffic_tolerance=PreferenceEntry(value=3, provenance=Provenance.STATED)
    )
    inferred = PreferenceProfile(
        traffic_tolerance=PreferenceEntry(value=1, provenance=Provenance.INFERRED)
    )
    merged, refused = merge(stated, inferred)
    assert merged.traffic_tolerance.value == 3
    assert "traffic_tolerance" in refused


def test_stated_overwrites_inferred() -> None:
    inferred = PreferenceProfile(
        traffic_tolerance=PreferenceEntry(value=1, provenance=Provenance.INFERRED)
    )
    stated = PreferenceProfile(
        traffic_tolerance=PreferenceEntry(value=3, provenance=Provenance.STATED)
    )
    merged, refused = merge(inferred, stated)
    assert merged.traffic_tolerance.value == 3
    assert refused == []


def test_merging_a_profile_with_itself_changes_nothing() -> None:
    base = load_defaults()
    merged, refused = merge(base, base)
    assert refused == []
    assert merged.model_dump() == base.model_dump()


# --- persistence ------------------------------------------------------------


def test_profile_round_trips_through_yaml(tmp_path: Path) -> None:
    profile = apply_overrides(
        load_defaults(),
        {"traffic_tolerance": {"value": 3, "provenance": Provenance.STATED}},
    )
    path = save_profile(profile, tmp_path / "profile.yaml")
    restored = load_profile(path)
    assert restored.traffic_tolerance.value == 3
    assert restored.traffic_tolerance.provenance is Provenance.STATED


def test_missing_profile_falls_back_to_defaults(tmp_path: Path) -> None:
    """A first-time user has no profile, and scope 6.3 forbids demanding one."""
    assert load_profile(tmp_path / "absent.yaml").traffic_tolerance.value == 2


def test_partial_profile_is_filled_in_from_defaults(tmp_path: Path) -> None:
    path = tmp_path / "profile.yaml"
    path.write_text("traffic_tolerance:\n  value: 3\n", encoding="utf-8")
    profile = load_profile(path)
    assert profile.traffic_tolerance.value == 3
    assert profile.water_gap_max_min.value == 90.0


def test_malformed_profile_is_a_clear_error(tmp_path: Path) -> None:
    path = tmp_path / "profile.yaml"
    path.write_text("traffic_tolerance: [unclosed\n", encoding="utf-8")
    with pytest.raises(ProfileError, match="could not parse"):
        load_profile(path)


def test_a_stored_profile_breaching_a_floor_is_rejected_at_load(tmp_path: Path) -> None:
    """Hand-edited files are the obvious way to try to disable a hard flag."""
    path = tmp_path / "profile.yaml"
    path.write_text("traffic_tolerance:\n  value: 4\n", encoding="utf-8")
    with pytest.raises(FloorViolation):
        load_profile(path)


def test_the_suite_never_reads_a_runners_real_profile() -> None:
    """The conftest guard, checked from inside a test rather than trusted (M24)."""
    assert profile_path_from_env() != USER_PROFILE_PATH
    assert not profile_path_from_env().exists()


def test_the_profile_lives_in_the_runners_home_unless_told_otherwise(tmp_path: Path) -> None:
    assert profile_path_from_env({}) == Path.home() / ".longrun" / "profile.yaml"
    target = tmp_path / "elsewhere.yaml"
    assert profile_path_from_env({"LONGRUN_PROFILE_PATH": f" {target} "}) == target


def test_a_profile_found_by_the_environment_is_the_one_loaded_and_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "configured.yaml"
    monkeypatch.setenv("LONGRUN_PROFILE_PATH", str(target))
    target.write_text("traffic_tolerance:\n  value: 3\n  provenance: stated\n", encoding="utf-8")
    assert load_profile().traffic_tolerance.value == 3
    assert save_profile(load_profile()) == target


# --- the routing entry (M24, ADR 0051) -------------------------------------------------


def test_the_shipped_defaults_route_neutral() -> None:
    """ADR 0021: NEUTRAL ships. A fresh install has no fit and must not imply one."""
    routing = load_defaults().routing

    assert routing.value.params.is_neutral
    assert routing.provenance == Provenance.DEFAULT
    assert routing.value.labeler is None


def test_a_saved_fit_survives_the_round_trip_through_a_profile_file(tmp_path: Path) -> None:
    from longrun.core.models.profile import FittedRouting
    from longrun.core.routing.custom_model import CustomModelParams

    fit = FittedRouting(
        params=CustomModelParams(lts3=0.25, unpaved=2.0),
        labeler="runner-1",
        pairs=50,
        held_out=0.649,
        held_out_interval=(0.511, 0.767),
        neutral_held_out=0.377,
        rerouted=50,
        followed_chosen=31,
        followed_rejected=9,
    )
    profile = PreferenceProfile(routing=PreferenceEntry(value=fit, provenance=Provenance.INFERRED))

    loaded = load_profile(save_profile(profile, tmp_path / "profile.yaml"))

    assert loaded.routing == profile.routing
    assert "provenance: inferred" in (tmp_path / "profile.yaml").read_text(encoding="utf-8")


def test_a_stated_entry_still_beats_a_fitted_vector_on_merge() -> None:
    """Scope 6.3's precedence holds for routing like any axis: a vector a runner wrote down
    themselves is not replaced by one inferred from their answers."""
    from longrun.core.models.profile import FittedRouting
    from longrun.core.routing.custom_model import CustomModelParams

    stated = PreferenceProfile(
        routing=PreferenceEntry(
            value=FittedRouting(params=CustomModelParams(lts4=0.25)),
            provenance=Provenance.STATED,
        )
    )
    inferred = PreferenceProfile(
        routing=PreferenceEntry(
            value=FittedRouting(params=CustomModelParams(lts3=0.5)),
            provenance=Provenance.INFERRED,
        )
    )

    merged, refused = merge(stated, inferred)

    assert merged.routing == stated.routing
    assert refused == ["routing"]


# --- writing one axis into a hand-kept file (M24, ADR 0051) ----------------------------


def _fit_entry(lts3: float) -> PreferenceEntry[Any]:
    from longrun.core.models.profile import FittedRouting
    from longrun.core.routing.custom_model import CustomModelParams

    return PreferenceEntry(
        value=FittedRouting(params=CustomModelParams(lts3=lts3)), provenance=Provenance.INFERRED
    )


def test_an_entry_replaced_mid_file_leaves_the_next_entry_and_its_comment_alone(
    tmp_path: Path,
) -> None:
    from longrun.core.preferences.store import save_entry

    path = tmp_path / "profile.yaml"
    head = "# mine\ntraffic_tolerance:\n  value: 2\n  provenance: stated\n\n"
    tail = "\n# why I said 15\ndetour_tolerance_pct:\n  value: 15.0\n  provenance: stated\n"
    path.write_text(head + "routing:\n  value:\n    params: {lts3: 0.5}\n" + tail, encoding="utf-8")

    save_entry("routing", _fit_entry(0.25), path)

    text = path.read_text(encoding="utf-8")
    assert text.startswith(head) and text.endswith(tail)
    assert load_profile(path).routing == _fit_entry(0.25)
    assert load_profile(path).detour_tolerance_pct.value == 15.0


def test_an_entry_appended_to_a_file_without_a_last_newline_starts_on_its_own_line(
    tmp_path: Path,
) -> None:
    from longrun.core.preferences.store import save_entry

    path = tmp_path / "profile.yaml"
    path.write_text("traffic_tolerance:\n  value: 2", encoding="utf-8")

    save_entry("routing", _fit_entry(0.25), path, comment="saved by a test")

    text = path.read_text(encoding="utf-8")
    assert "  value: 2\n\n# saved by a test\nrouting:\n" in text
    assert load_profile(path).traffic_tolerance.value == 2


def test_an_entry_the_profile_does_not_have_is_refused(tmp_path: Path) -> None:
    from longrun.core.preferences.store import save_entry

    with pytest.raises(ProfileError, match="unknown preference"):
        save_entry("routing_vector", _fit_entry(0.25), tmp_path / "profile.yaml")
    assert not (tmp_path / "profile.yaml").exists()


# --- stating one axis (scope 6.3) -------------------------------------------------


def test_stating_part_of_an_axis_leaves_the_rest_of_it() -> None:
    first = state_entry(load_defaults(), "sun", {"cool": 0.5})
    second = state_entry(first, "sun", {"hot": -1.0}, on=date(2026, 12, 24))

    assert second.sun.value.cool == 0.5
    assert second.sun.value.hot == -1.0
    assert second.sun.value.pivot_c == 22.0
    assert second.sun.provenance is Provenance.STATED
    assert second.sun.updated == date(2026, 12, 24)


def test_a_stated_surface_weighs_more_than_the_shipped_mixed() -> None:
    assert state_entry(load_defaults(), "surface", "dirt").surface.weight == 0.5
    assert state_entry(load_defaults(), "surface", "dirt", weight=0.2).surface.weight == 0.2
    said = state_entry(load_defaults(), "surface", "dirt", weight=0.9)
    assert state_entry(said, "surface", "paved").surface.weight == 0.9


@pytest.mark.parametrize(
    ("key", "value", "says"),
    [
        ("sunshine", 1, "unknown preference"),
        ("sun", {"warm": 1}, "no part called warm"),
        ("sun", {"hot": 2}, "sun.hot"),
        ("surface", "gravel", "surface"),
        ("water_gap_max_min", 0, "at least 1"),
        ("toilet_gap_max_min", float("inf"), "at least 1"),
        ("scenery_vs_directness", 3, "between -1 and 1"),
        ("version", 2, "unknown preference"),
    ],
)
def test_what_is_not_a_preference_is_refused_with_the_reason(
    key: str, value: Any, says: str
) -> None:
    with pytest.raises(ProfileError, match=says):
        state_entry(load_defaults(), key, value)


def test_stating_past_a_floor_is_refused_as_a_floor() -> None:
    with pytest.raises(FloorViolation):
        state_entry(load_defaults(), "traffic_tolerance", 4)
    with pytest.raises(FloorViolation):
        state_entry(load_defaults(), "water_gap_max_min", 200)


def test_what_the_panel_says_may_be_typed_is_what_is_accepted() -> None:
    """Every number on it, one step past each end. `describe` said 0-40 and 900 was saved."""
    from longrun.core.preferences.describe import describe_axes

    held, tried = load_defaults(), 0
    for axis in describe_axes():
        for part in axis.parts:
            if part.control != "number":
                continue
            assert part.low is not None, f"{axis.key} {part.part} has no lower end"
            ends = [(part.low, part.low - 1)]
            if part.high is not None:
                ends.append((part.high, part.high + 1))
            for inside, outside in ends:
                tried += 1

                def stated(value: float, name: str | None = part.part) -> object:
                    return {name: value} if name else value

                state_entry(held, axis.key, stated(inside))
                with pytest.raises((ProfileError, FloorViolation)):
                    state_entry(held, axis.key, stated(outside))
            with pytest.raises((ProfileError, FloorViolation)):
                state_entry(held, axis.key, stated(float("nan")))
    assert tried > 15


def test_a_range_holds_what_was_said_and_not_what_the_file_already_had() -> None:
    held = PreferenceProfile.model_validate(
        {**load_defaults().model_dump(), "sun": {"value": {"pivot_c": 45.0}}}
    )
    assert state_entry(held, "sun", {"cool": 0.5}).sun.value.pivot_c == 45.0
