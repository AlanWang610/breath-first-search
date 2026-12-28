"""What the first coverage round found said nowhere, or said wrongly (8, 11, 19, 22, 23, 24)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from longrun.agent.loop import _worst_flag, apply_each_override
from longrun.core.models.geometry import Segment
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.profile import PreferenceProfile
from longrun.core.pacing.curves import PacingCurves, RunHabits
from longrun.core.plan.warnings import (
    HEAT_SAID,
    HOT_SAID,
    TRAFFIC_SAID,
    explicit_warnings,
    heat_unread,
    past_the_floors,
)
from longrun.core.preferences.store import STATED_SURFACE_WEIGHT, state_overrides

KC = Path(__file__).parents[1] / "golden" / "routes" / "kc-stateline"
START = datetime(2027, 7, 15, 8, 0)
SEGMENTS = [
    Segment(
        id=f"s{i:05d}",
        index=i,
        start_idx=i,
        end_idx=i + 1,
        cum_start_m=i * 400.0,
        length_m=400.0,
    )
    for i in range(20)
]


def _flag(at: int, code: str, *, scorer: str, kind: FlagKind = FlagKind.HARD) -> Flag:
    tier = Tier.SAFETY if scorer == "segment_hostility" else Tier.PHYSIOLOGICAL
    return Flag(
        scorer=scorer,
        segment_id=SEGMENTS[at].id,
        kind=kind,
        tier=tier,
        severity=1.0 if kind is FlagKind.HARD else 0.5,
        reason_code=code,
    )


def test_a_dangerous_road_is_a_warning_with_how_far_and_where() -> None:
    """2.5 km of four-lane road, and "7 passed, 0 failed" over a clean Summary."""
    roads = ScorerResult(
        name="segment_hostility",
        flags=[_flag(i, "lts_4", scorer="segment_hostility") for i in (3, 4, 10)]
        + [_flag(6, "lts_3", scorer="segment_hostility", kind=FlagKind.SOFT)],
    )
    [said] = past_the_floors([roads], SEGMENTS)
    assert said == (
        f"{TRAFFIC_SAID} 1.2 km of this run is on roads at level 4 of traffic stress, the highest "
        "there is: km 1.2 to 2.0, km 4.0 to 4.4."
    )
    # A floor the runner raised makes level 3 hard as well, and that is not the highest.
    [said] = past_the_floors(
        [roads.model_copy(update={"flags": [_flag(6, "lts_3", scorer="segment_hostility")]})],
        SEGMENTS,
    )
    assert "400 m of this run is on roads at level 3 of traffic stress: km 2.4 to 2.8." in said


def test_dangerous_heat_is_a_warning_with_how_hot() -> None:
    heat = ScorerResult(
        name="heat_stress",
        measurements=[
            SegmentMeasurement(segment_id=s.id, values={"wbgt_c": 30.5 + i / 10}, confidence=1.0)
            for i, s in enumerate(SEGMENTS)
        ],
        flags=[_flag(i, "wbgt_above_hard_floor", scorer="heat_stress") for i in range(20)],
    )
    said = [w for w in explicit_warnings([heat], SEGMENTS, _nothing_checked()) if HOT_SAID in w]
    assert len(said) == 1
    assert said[0] == (
        f"{HOT_SAID} heat stress past the safety limit on all 8.0 km (WBGT up to 32.4 C): from "
        "the start to the finish. Start at a cooler hour or pick another day."
    )
    soft = heat.model_copy(
        update={"flags": [_flag(1, "x", scorer="heat_stress", kind=FlagKind.SOFT)]}
    )
    assert past_the_floors([soft], SEGMENTS) == []
    # Moved to January, which no forecast reaches yet, July's flags headed the run as its own.
    kept = {"carried_from": datetime(2026, 7, 15, 12, 0), "not_renewed": "no forecast"}
    for flags, was in ((heat.flags, "past the safety limit on all 8.0 km"), ([], "within the")):
        old = heat.model_copy(update={**kept, "flags": flags})
        said = explicit_warnings([old], SEGMENTS, _nothing_checked())
        assert not any(HOT_SAID in w for w in said)
        assert f"for 2026-07-15 12:00, when it was {was}" in next(w for w in said if HEAT_SAID in w)


def test_what_is_said_of_kept_heat_is_only_what_was_read_and_when() -> None:
    """A run read on 1.9 of its 5.2 km was "within the safety limit" once it was refreshed with
    the weather service down, and July's flags were January's."""
    july, january = datetime(2026, 7, 15, 12, 0), datetime(2027, 1, 10, 15, 45)
    old = [
        _flag(i, "wbgt_above_hard_floor", scorer="heat_stress").model_copy(
            update={"measured_for": july}
        )
        for i in range(10, 20)
    ]
    heat = ScorerResult(
        name="heat_stress",
        carried_from=january,
        not_renewed="no forecast",
        measurements=[
            SegmentMeasurement(segment_id=s.id, values={"wbgt_c": 14.6}, confidence=1.0)
            for s in SEGMENTS[:10]
        ],
    )
    # For the very same start: what a pass that could look said of it still holds.
    [said] = heat_unread([heat], SEGMENTS, january)
    assert said.startswith(f"{HEAT_SAID} on 4.0 of 8.0 km: no weather was read there.")
    # For another: how much of it was read, and when.
    [said] = heat_unread([heat], SEGMENTS, datetime(2027, 1, 20, 5, 0))
    assert said == (
        f"{HEAT_SAID} for this start. What is here was read for 2027-01-10 15:45 on 4.0 of 8.0 km, "
        "when it was within the safety limit (WBGT up to 14.6 C). The rest was not read then "
        "either, which means unknown, not cool. Look at the forecast before you go."
    )
    # Flags older than the reading are dated, and are not of the day that was read.
    for start in (january, datetime(2027, 1, 20, 5, 0)):
        [said] = heat_unread([heat.model_copy(update={"flags": old})], SEGMENTS, start)
        assert "For 2026-07-15 12:00 at least 4.0 km was past the safety limit." in said
        assert "15:45, when it was past" not in said and "km, when it was past" not in said
    # One piece of it with a reading is not a reading.
    few = heat.model_copy(
        update={
            "measurements": [heat.measurements[0].model_copy(update={"segment_id": SEGMENTS[0].id})]
        }
    )
    short = [SEGMENTS[0].model_copy(update={"length_m": 5.0}), *SEGMENTS[1:]]
    [said] = heat_unread([few], short, datetime(2027, 1, 20, 5, 0))
    assert "within the safety limit" not in said and "on 7.6 of 7.6 km" in said
    # A refresh of the buses alone carries the heat of the day before, which nobody asked about.
    carried = heat.model_copy(update={"not_renewed": None})
    assert "for this start" in heat_unread([carried], SEGMENTS, july)[0]
    # A hot run asked about again at its own hour is as hot as it was.
    hot = heat.model_copy(
        update={"flags": [f.model_copy(update={"measured_for": None}) for f in old]}
    )
    assert HOT_SAID in past_the_floors([hot], SEGMENTS, january)[0]
    assert past_the_floors([hot], SEGMENTS, july) == []


def test_a_line_that_only_ends_on_a_dangerous_road_is_not_headed_by_it() -> None:
    """ "DANGEROUS TRAFFIC: 1 m of this run ... the last 1 m", first on the sheet."""
    last = SEGMENTS[-1].model_copy(update={"length_m": 5.0})
    road = ScorerResult(
        name="segment_hostility", flags=[_flag(19, "lts_4", scorer="segment_hostility")]
    )
    assert past_the_floors([road], [*SEGMENTS[:-1], last]) == []


def _nothing_checked() -> Any:
    from longrun.core.models.coverage import CoverageManifest

    return CoverageManifest()


def test_a_weight_can_be_set_for_one_run_and_is_not_taken_for_the_value() -> None:
    """`water_gap_max_min.weight=1` made the longest gap one minute, "applied to this plan"."""
    profile = PreferenceProfile()
    now, notes = apply_each_override(
        profile, {"water_gap_max_min.weight": 1, "surface.weight": 0.8}
    )
    assert now.water_gap_max_min.value == profile.water_gap_max_min.value
    assert (now.water_gap_max_min.weight, now.surface.weight) == (1.0, 0.8)
    assert len(notes) == 1
    # One that nothing reads is refused for a run as it is for good.
    same, notes = apply_each_override(profile, {"sun.weight": 0.5})
    assert same == profile and any("sun takes no weight" in note for note in notes)
    same, notes = apply_each_override(profile, {"pacing.weight": 0.5})
    assert same == profile and any("pacing is measured or fitted" in note for note in notes)

    kept, _ = state_overrides(
        profile, {"stops_tolerance.weight": 1, "surface": "dirt", "surface.weight": 0.9}
    )
    assert (kept.stops_tolerance.value, kept.stops_tolerance.weight) == (
        profile.stops_tolerance.value,
        1.0,
    )
    assert (kept.surface.value, kept.surface.weight) == ("dirt", 0.9)

    same, notes = apply_each_override(profile, {"stops_tolerance.hot": 1, "surface.weight": 9})
    assert same == profile
    assert any("stops_tolerance has no 'hot', only weight" in note for note in notes)
    assert any("surface.weight = 9" in note for note in notes)


def _sun_plan(unread: list[tuple[float, float]]) -> Any:
    from tests.unit.test_chat import _plan

    plan = _plan()
    sun = plan.profile.sun
    minded = sun.model_copy(update={"value": sun.value.model_copy(update={"hot": -1.0})})
    result = ScorerResult(name="sun_exposure", unread_m={"cloud_cover": unread})
    return plan.model_copy(
        update={"profile": plan.profile.model_copy(update={"sun": minded}), "results": [result]}
    )


def test_a_sun_weight_nobody_could_apply_is_a_warning_and_is_said_by_the_shade() -> None:
    """The sheet said it was "what any sun flag uses", and no warning said that none could be."""
    from longrun.core.export.sheet_md import _sun_weighed

    def said(unread: list[tuple[float, float]]) -> list[str]:
        plan = _sun_plan(unread)
        told = explicit_warnings(plan.results, plan.segments, _nothing_checked())
        ours = [text for text in told if "sun or shade" in text]
        assert _sun_weighed(plan).endswith(" ".join(["that is what any sun flag uses.", *ours]))
        return ours

    assert said([]) == []
    [whole] = said([(0.0, _sun_plan([]).route.length_m)])
    assert "was not applied to any of this run: it goes by the temperature" in whole
    [part] = said([(100.0, 600.0)])
    assert "was not applied to 0.5 of the" in part


def test_a_try_is_put_down_to_the_flag_it_was_made_for() -> None:
    """A try to leave a busy road was written down as one round a gap in the water."""

    class Pad:
        segments = SEGMENTS
        route = type("Line", (), {"length_m": 8000.0})()
        results = [
            ScorerResult(
                name="resupply_schedule",
                flags=[_flag(3, "dry_gap_above_hard_floor", scorer="resupply_schedule")],
            ),
            ScorerResult(
                name="segment_hostility",
                flags=[_flag(3, "lts_3", scorer="segment_hostility", kind=FlagKind.SOFT)],
            ),
        ]

    pad: Any = Pad()
    flag = _worst_flag(pad, SEGMENTS[3].id, "segment_hostility")
    assert flag is not None and flag.reason_code == "lts_3"
    assert _worst_flag(pad, SEGMENTS[3].id, "surface_profile") is None


def test_a_scorer_tool_answers_with_the_worst_first(tmp_path: Path) -> None:
    """Scope 7: "per-segment measurements plus a `worst` list"."""
    pytest.importorskip("mcp.server.mcpserver", reason="the `tools` extra is not installed")
    from longrun.tools.base import ToolSettings, score_with

    settings = ToolSettings(root=KC / "fixtures")
    answer = score_with(settings, "crossings", str(KC / "route.gpx"), "2026-09-15", "08:00")
    worst = answer["worst"]
    assert 0 < len(worst) <= 5 and len(answer["flags"]) >= len(worst)
    assert [(-f["kind"], -f["severity"]) for f in worst] == sorted(
        (-f["kind"], -f["severity"]) for f in worst
    )
    assert all(isinstance(f["km"], float) for f in worst)
    assert answer["start_at"] == "2026-09-15T08:00:00"


def test_a_tool_with_no_start_starts_when_the_runner_does(monkeypatch: pytest.MonkeyPatch) -> None:
    from longrun.tools import base

    assert base.start_of("2026-09-15").hour == 7
    held = PreferenceProfile()
    curves = PacingCurves(habits=RunHabits(typical_start="06:10"))
    held = held.model_copy(update={"pacing": held.pacing.model_copy(update={"value": curves})})
    monkeypatch.setattr(base, "_profile", lambda: held)
    assert base.start_of("2026-09-15").strftime("%H:%M") == "06:10"
    assert base.start_of("2026-09-15", "05:00").strftime("%H:%M") == "05:00"


def test_a_surface_named_for_one_run_weighs_what_a_saved_one_does() -> None:
    """`--set surface=dirt` kept the 0.1 that belongs to "mixed", a fifth of a saved one's."""
    now, _ = apply_each_override(PreferenceProfile(), {"surface": "dirt"})
    assert now.surface.weight == STATED_SURFACE_WEIGHT
    mixed, _ = apply_each_override(PreferenceProfile(), {"surface": "mixed"})
    assert mixed.surface.weight == PreferenceProfile().surface.weight
    both, _ = apply_each_override(PreferenceProfile(), {"surface": "dirt", "surface.weight": 0.9})
    assert (both.surface.value, both.surface.weight) == ("dirt", 0.9)


def test_a_sun_weight_that_is_one_at_any_temperature_needs_no_forecast() -> None:
    import numpy as np

    from longrun.core.scorers.sun import _flag_against_preference

    def flagged(**sun: float) -> tuple[int, int]:
        profile, _ = apply_each_override(
            PreferenceProfile(), {f"sun.{part}": weight for part, weight in sun.items()}
        )
        ctx: Any = type("Ctx", (), {"profile": profile})()
        unread: Any = type("Unread", (), {"at_distance": lambda *_: None})()
        result = ScorerResult(name="sun_exposure")
        lit = np.ones(len(SEGMENTS) + 1, dtype=bool)
        starts = [START] * (len(SEGMENTS) + 1)
        _flag_against_preference(result, SEGMENTS, ctx, lit, lit, unread, starts)
        return len(result.flags), len(result.unread_m.get("cloud_cover", []))

    assert flagged(hot=-1.0, cool=-1.0) == (len(SEGMENTS), 0)
    assert flagged(hot=-1.0) == (0, len(SEGMENTS))
