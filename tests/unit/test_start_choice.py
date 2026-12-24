"""Which hour a window is settled on, and the time limits (scope 6.4, 8.1 step 7, ADR 0069)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from longrun.core.models.measurement import FlagKind, Tier
from longrun.core.models.profile import PreferenceProfile
from longrun.core.models.request import TimeConstraints
from longrun.core.plan.constraints import time_constraint_result
from longrun.core.plan.start_time import choose_start

DAY = datetime(2026, 7, 15, 6, 0)
ETAS = [DAY, DAY + timedelta(hours=3)]


def _row(start: str, **values: Any) -> dict[str, Any]:
    return {
        "start": start,
        "sunlit_fraction": 0.5,
        "dark_minutes": 0.0,
        "peak_wbgt_c": 20.0,
    } | values


def _pick(rows: list[dict[str, Any]], limits: TimeConstraints | None = None, **profile: Any) -> Any:
    return choose_start(
        rows,
        etas=ETAS,
        profile=PreferenceProfile.model_validate(profile),
        constraints=limits or TimeConstraints(),
    )


def test_a_missed_limit_is_worse_than_heat_and_heat_than_the_dark() -> None:
    hot_in_time = _row("05:00", peak_wbgt_c=31.0)
    cool_and_late = _row("09:00", peak_wbgt_c=18.0)
    limits = TimeConstraints(arrive_by=DAY.replace(hour=11))
    assert _pick([cool_and_late, hot_in_time], limits).start.hour == 5
    assert _pick([cool_and_late, hot_in_time]).start.hour == 9
    assert (
        _pick([_row("05:00", dark_minutes=40.0), _row("08:00", peak_wbgt_c=29.0)]).start.hour == 5
    )


def test_when_no_start_meets_the_limits_it_says_so() -> None:
    choice = _pick([_row("08:00"), _row("09:00")], TimeConstraints(arrive_by=DAY.replace(hour=10)))
    assert choice.start.hour == 8
    assert "no start in the window meets every time limit" in choice.reason
    assert choice.considered == 2


def test_the_runners_sign_on_sun_decides_between_hours_that_are_otherwise_alike() -> None:
    shady, sunny = (
        _row("07:00", sunlit_fraction=0.1, mean_temp_c=5.0),
        _row("09:00", sunlit_fraction=0.9, mean_temp_c=5.0),
    )
    likes: dict[str, Any] = {"value": {"cool": 0.5, "hot": -0.5, "pivot_c": 20.0}}
    assert _pick([shady, sunny], sun=likes).start.hour == 9
    warm = [row | {"mean_temp_c": 28.0} for row in (shady, sunny)]
    assert _pick(warm, sun=likes).start.hour == 7


def test_an_unknown_temperature_does_not_decide_and_the_earlier_hour_wins() -> None:
    assert _pick([_row("09:00", sunlit_fraction=0.9), _row("07:00")]).start.hour == 7
    assert _pick([]) is None


def test_each_broken_limit_is_a_hard_safety_flag() -> None:
    limits = TimeConstraints(
        arrive_by=DAY + timedelta(hours=2, minutes=30),
        earliest_start=DAY + timedelta(minutes=15),
        total_budget=timedelta(hours=2),
    )
    result = time_constraint_result(limits, ETAS)
    assert result is not None
    assert {f.reason_code for f in result.flags} == {
        "arrives_late",
        "starts_early",
        "over_time_budget",
    }
    assert {(f.kind, f.tier) for f in result.flags} == {(FlagKind.HARD, Tier.SAFETY)}


def test_no_limit_is_not_a_limit_that_was_met() -> None:
    assert time_constraint_result(TimeConstraints(), ETAS) is None
