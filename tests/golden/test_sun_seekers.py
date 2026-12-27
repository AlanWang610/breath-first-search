"""What a runner who wants the sun, or does not mind the dark, gets in scope 11's regions 1 and 2.

The scope says of the hot region that it "verifies a `sun.hot > 0` user still gets a sane plan",
and names `sun.cool` and darkness tolerance for the cold one. The goldens there are run with the
shipped profile, which has no weight for either. So each is run once more here on its own
recordings with the weight set, and what must not move is held against the golden's own run.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from tests.golden import harness

from longrun.core.models.measurement import Flag, FlagKind
from longrun.core.models.plan import Plan
from longrun.core.plan.warnings import HOT_SAID

pytestmark = pytest.mark.golden

SUN_WEIGHED = "your profile gives sun a weight"


def _with(name: str, out: Path, **stated: object) -> harness.GoldenRun:
    """A golden run again with its own profile, and these preferences stated on top of it."""
    directory = harness.ROUTES_DIR / name
    own = yaml.safe_load((directory / "profile.yaml").read_text(encoding="utf-8"))
    entries = {axis: {"value": value, "source": "stated"} for axis, value in stated.items()}
    profile = out / "profile.yaml"
    profile.write_text(yaml.safe_dump({**own, **entries}), encoding="utf-8")
    return harness.run(directory, out / "out", profile=profile)


def _flags(plan: Plan, *scorers: str) -> list[Flag]:
    return [flag for r in plan.results if not scorers or r.name in scorers for flag in r.flags]


def _hard(plan: Plan) -> list[Flag]:
    return [flag for flag in _flags(plan) if flag.kind is FlagKind.HARD]


def test_a_runner_who_likes_the_sun_when_it_is_hot_is_still_told_of_the_heat(
    golden_run: harness.GoldenRunner, tmp_path: Path
) -> None:
    """Noon in July in Phoenix. The weight is about liking; 33 C of WBGT is about the body."""
    own = golden_run("phoenix-heat")
    run = _with("phoenix-heat", tmp_path, sun={"cool": 1.0, "hot": 1.0})

    assert run.plan.profile.sun.value.hot == 1.0
    assert SUN_WEIGHED in run.sheet and SUN_WEIGHED not in own.sheet

    heat = _flags(run.plan, "heat_stress")
    assert heat == _flags(own.plan, "heat_stress")
    assert len(heat) == len(run.plan.segments)
    assert {(f.kind, f.reason_code) for f in heat} == {(FlagKind.HARD, "wbgt_above_hard_floor")}
    assert _hard(run.plan) == _hard(own.plan)

    [danger] = [text for text in run.plan.warnings if text.startswith(HOT_SAID)]
    assert run.plan.warnings == own.plan.warnings
    # Above the distance, and in full under Warnings.
    assert run.sheet.index(HOT_SAID) < run.sheet.index("- Distance:")
    assert danger in run.sheet.partition("## Warnings")[2]

    # Six lanes with no shade on them give this runner nothing to dislike.
    assert _flags(run.plan, "sun_exposure") == []
    assert run.plan.verify == own.plan.verify


def test_a_runner_who_likes_the_sun_when_it_is_cold_is_still_told_of_the_dark(
    golden_run: harness.GoldenRunner, tmp_path: Path
) -> None:
    """Dusk in January in Boston, where there is no sun left to have."""
    own = golden_run("boston-winter")
    run = _with("boston-winter", tmp_path, sun={"cool": 1.0, "hot": 0.0})

    assert SUN_WEIGHED in run.sheet and SUN_WEIGHED not in own.sheet
    sun = _flags(run.plan, "sun_exposure")
    assert len(sun) == len(run.plan.segments) and _flags(own.plan, "sun_exposure") == []
    assert {(f.kind, f.reason_code) for f in sun} == {(FlagKind.SOFT, "shaded_against_preference")}

    unlit = _flags(run.plan, "lighting")
    assert unlit == _flags(own.plan, "lighting")
    assert {f.reason_code for f in unlit} == {"unlit_in_darkness"}
    assert _hard(run.plan) == _hard(own.plan)
    assert run.plan.warnings == own.plan.warnings
    assert run.plan.verify == own.plan.verify


def test_a_runner_who_does_not_mind_the_dark_is_told_how_much_there_is_and_not_flagged(
    golden_run: harness.GoldenRunner, tmp_path: Path
) -> None:
    own = golden_run("boston-winter")
    run = _with("boston-winter", tmp_path, darkness_tolerance=True)

    assert _flags(own.plan, "lighting") and _flags(run.plan, "lighting") == []
    lighting, before = run.plan.result("lighting"), own.plan.result("lighting")
    assert lighting is not None and before is not None
    assert lighting.measurements == before.measurements
    assert run.plan.warnings == own.plan.warnings
    assert "Lighting is unknown on 0.3 of the 1.1 km run in the dark" in run.sheet
