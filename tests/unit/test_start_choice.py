"""Which hour a window is settled on, and the time limits (scope 6.4, 8.1 step 7, ADR 0069)."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any

import pytest

from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.models.measurement import FlagKind, Tier
from longrun.core.models.profile import PreferenceProfile
from longrun.core.models.request import TimeConstraints, TimeWindow
from longrun.core.plan.constraints import time_constraint_result
from longrun.core.plan.start_time import choose_start
from longrun.core.plan.warnings import clock_change
from longrun.core.verify.checks import check_9_time_constraints

DAY = datetime(2026, 7, 15, 6, 0)
ETAS = [DAY, DAY + timedelta(hours=3)]


def _row(start: str, **values: Any) -> dict[str, Any]:
    return {
        "start": start,
        "sunlit_fraction": 0.5,
        "dark_minutes": 0.0,
        "peak_wbgt_c": 20.0,
    } | values


def _pick(
    rows: list[dict[str, Any]],
    limits: TimeConstraints | None = None,
    warned: tuple[tuple[datetime | None, datetime | None], ...] = (),
    **profile: Any,
) -> Any:
    return choose_start(
        rows,
        etas=ETAS,
        profile=PreferenceProfile.model_validate(profile),
        constraints=limits or TimeConstraints(),
        warned=warned,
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


def test_a_start_that_is_late_by_seconds_is_late() -> None:
    """The sheet's table says so of it, and it was chosen as one that keeps the limits."""
    limits = TimeConstraints(arrive_by=DAY.replace(hour=10, minute=59, second=45))
    choice = _pick([_row("07:00", peak_wbgt_c=30.0), _row("08:00", peak_wbgt_c=18.0)], limits)
    assert choice.start.hour == 7
    assert "no start" not in choice.reason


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


def _unforecast(start: str, high: float, lit: float, shops: int, **values: Any) -> dict[str, Any]:
    """An hour of a day nobody has forecast, as `start_time_optimizer` measures it."""
    blind = {"peak_wbgt_c": None, "mean_temp_c": None, "noon_sun_deg": 64.0}
    known = {"high_sun_minutes": high, "sunlit_fraction": lit, "water_open": shops}
    return _row(start, **blind | known | values)


def test_with_no_forecast_the_sun_and_the_dark_come_before_the_shops() -> None:
    """ADR 0115. Portland, 24 July: 10:00 was taken for its 541 open shops, 91% in the sun."""
    dark = _unforecast("05:00", 40.0, 0.47, 120, dark_minutes=10.0)
    early = _unforecast("05:30", 65.0, 0.52, 180)
    late = _unforecast("10:00", 330.0, 0.91, 541)
    chosen = _pick([dark, early, late])
    assert (chosen.start.hour, chosen.start.minute) == (5, 30)
    assert chosen.reason.startswith("chosen without a heat forecast, 0 min in the dark, 65 min")
    assert "with the sun over 45 degrees up, 52% of the line in the sun, 180 water" in chosen.reason
    assert _pick([dark, early, late], darkness_tolerance={"value": True}).start.minute == 0


def test_with_no_forecast_the_runners_own_sun_setting_still_counts() -> None:
    """Which side of the pivot a day falls on is read from how high its sun gets."""
    shady, sunny = _unforecast("07:00", 0.0, 0.2, 5), _unforecast("08:00", 0.0, 0.9, 90)
    asked: dict[str, Any] = {"value": {"cool": 1.0, "hot": -1.0, "pivot_c": 22.0}}
    assert _pick([shady, sunny], sun=asked).start.hour == 7
    winter = [row | {"noon_sun_deg": 27.0} for row in (shady, sunny)]
    assert _pick(winter, sun=asked).start.hour == 8
    assert _pick([shady, sunny]).start.hour == 8, "with nothing asked of the sun, the shops do"


def test_a_run_longer_than_the_high_sun_is_settled_by_how_strong_the_sun_is() -> None:
    """Kansas City, 96 km on 17 July: from six or from eight it is out in all of the high sun."""
    six = _unforecast("06:00", 388.2, 0.77, 258, mean_clear_sky_w_m2=512.5)
    eight = _unforecast("08:00", 387.9, 0.85, 264, mean_clear_sky_w_m2=580.0)
    chosen = _pick([six, eight])
    assert chosen.start.hour == 6 and "clear-sky sun of 512 W/m2 on average" in chosen.reason
    march = [row | {"noon_sun_deg": 45.4, "high_sun_minutes": 2.7} for row in (six, eight)]
    assert _pick(march).start.hour == 8, "a low sun is not to be kept out of"
    likes: dict[str, Any] = {"value": {"cool": 1.0, "hot": 1.0, "pivot_c": 22.0}}
    assert _pick([six, eight], sun=likes).start.hour == 8


def test_a_forecast_is_still_what_decides_where_there_is_one() -> None:
    known = _row("05:30", water_open=1, sunlit_fraction=0.5, mean_temp_c=15.0)
    more = _row("09:00", water_open=9, sunlit_fraction=0.5, mean_temp_c=15.0)
    chosen = _pick([known, more])
    assert chosen.start.hour == 9 and "without a heat forecast" not in chosen.reason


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


def test_what_two_runs_said_of_sun_settles_hours_as_good_as_each_other() -> None:
    """ADR 0095: before the clock, after everything else, and not from one run."""

    def sun(leaning: float, **value: float) -> dict[str, Any]:
        said = {"topic": "sun", "part": "cool", "runs": 2, "leaning": leaning, "text": "x"}
        said["counts"] = leaning != 0.0
        return {"value": value, "inferred_from": [said]}

    shady = _row("08:00", sunlit_fraction=0.2, mean_temp_c=10.0)
    sunny = _row("09:00", sunlit_fraction=0.8, mean_temp_c=10.0)
    liked = _pick([shady, sunny], sun=sun(0.44))
    assert liked.start.hour == 9
    assert "has more sun than an hour as good, as you said after earlier runs" in liked.reason
    assert _pick([shady, sunny], sun=sun(0.0)).start.hour == 8, "the earlier, as ever"
    assert "earlier runs" not in _pick([shady, sunny], sun=sun(-0.44)).reason
    dark = sunny | {"dark_minutes": 20.0}
    assert _pick([shady, dark], sun=sun(1.0)).start.hour == 8, "nothing outranked"
    assert _pick([shady, sunny], sun=sun(1.0, cool=-0.1)).start.hour == 8, "nor a stated sign"


@pytest.mark.parametrize(
    ("part", "leaning", "warm", "cool", "more"),
    [
        # "Shade when it is hot" beats the warm hour with a cool one that has more sun.
        ("hot", -0.44, 0.5, 0.9, None),
        # "Sun when it is cool" picks the cool hour, which has less of it than the warm one.
        ("cool", 0.44, 0.9, 0.5, None),
        ("cool", 0.44, 0.5, 0.9, "sun"),
    ],
)
def test_the_reason_claims_more_sun_or_shade_only_where_there_is(
    part: str, leaning: float, warm: float, cool: float, more: str | None
) -> None:
    said = {"topic": "sun", "part": part, "runs": 2, "leaning": leaning, "text": "x"}
    rows = [
        _row("10:00", sunlit_fraction=warm, mean_temp_c=23.0),
        _row("11:00", sunlit_fraction=cool, mean_temp_c=21.0),
    ]
    chosen = _pick(rows, sun={"value": {}, "inferred_from": [said]})
    assert chosen.start.hour == 11
    if more is None:
        assert "has more" not in chosen.reason
        assert "about sun after earlier runs settled it" in chosen.reason
    else:
        assert f"has more {more} than an hour as good" in chosen.reason


def test_a_start_after_midnight_is_ranked_and_said_on_its_own_day() -> None:
    """00:30 in a 22:00-02:00 window comes after 23:00, and finishes three hours into the day
    the limit is on."""
    night = TimeWindow(earliest=time(22), latest=time(2))
    evening = datetime(2026, 7, 15, 22)
    asked: dict[str, Any] = {"profile": PreferenceProfile(), "window": night}
    rows = [_row("22:00", peak_wbgt_c=31.0), _row("23:00", peak_wbgt_c=28.0), _row("00:30")]
    for scored in (evening, datetime(2026, 7, 16, 0, 30)):
        etas = [scored, scored + timedelta(hours=3)]
        cool = choose_start(rows, etas=etas, constraints=TimeConstraints(), **asked)
        assert cool is not None and cool.start == datetime(2026, 7, 16, 0, 30)
        limits = TimeConstraints(arrive_by=datetime(2026, 7, 16, 2, 30))
        back = choose_start(rows, etas=etas, constraints=limits, **asked)
        assert back is not None and back.start == datetime(2026, 7, 15, 23)
        alike = choose_start(
            [_row("00:30"), _row("23:00")], etas=etas, constraints=TimeConstraints(), **asked
        )
        assert alike is not None and alike.start == datetime(2026, 7, 15, 23), "the earlier"


SF = LatLon(lat=37.7749, lon=-122.4194)
LINE = Route(
    id="night",
    points=[
        RoutePoint(lat=SF.lat, lon=SF.lon, cum_dist_m=0.0),
        RoutePoint(lat=SF.lat, lon=SF.lon + 0.01, cum_dist_m=880.0),
    ],
)


@pytest.mark.parametrize(
    ("start", "arrive_by", "late_min", "way"),
    [
        # Three hours from 00:30 end at 04:30 on the clock that has gone forward.
        (datetime(2026, 3, 8, 0, 30), datetime(2026, 3, 8, 4, 0), 30.0, "forward"),
        (datetime(2026, 3, 8, 0, 30), datetime(2026, 3, 8, 4, 30), 0.0, "forward"),
        # And at 02:30 on the one that has gone back.
        (datetime(2026, 11, 1, 0, 30), datetime(2026, 11, 1, 3, 0), 0.0, "back"),
        (datetime(2026, 11, 1, 0, 30), datetime(2026, 11, 1, 2, 0), 30.0, "back"),
        # An ordinary night.
        (datetime(2026, 7, 15, 0, 30), datetime(2026, 7, 15, 3, 0), 30.0, None),
    ],
)
def test_an_arrive_by_time_is_the_clock_on_the_wall_when_the_clocks_change(
    start: datetime, arrive_by: datetime, late_min: float, way: str | None
) -> None:
    """The flag, check 9 and the choice of start all measure it the same way."""
    etas = [start, start + timedelta(hours=3)]
    limits = TimeConstraints(arrive_by=arrive_by)
    result = time_constraint_result(limits, etas, SF)
    assert result is not None
    assert [f.reason_code for f in result.flags] == (["arrives_late"] if late_min else [])
    check = check_9_time_constraints(limits, etas, SF)
    assert check.offenders == ([f"finishes {late_min:.0f} min after arrive-by"] if late_min else [])
    choice = choose_start(
        [_row(f"{start:%H:%M}")],
        etas=etas,
        profile=PreferenceProfile(),
        constraints=limits,
        place=SF,
    )
    assert choice is not None
    assert ("no start in the window meets" in choice.reason) is bool(late_min)
    said = clock_change(LINE, etas)
    assert [f"The clocks go {way}" in line for line in said] == ([True] if way else [])


def test_a_start_clear_of_a_weather_warning_comes_before_everything() -> None:
    """Three hours out under a warning from 11:00 to 14:00. ADR 0112."""
    noon = (DAY.replace(hour=11), DAY.replace(hour=14))
    early, late = _row("07:00", peak_wbgt_c=29.0), _row("09:00", peak_wbgt_c=18.0)
    choice = _pick([early, late], warned=(noon,))
    assert choice.start.hour == 7 and choice.considered == 2
    assert "clear of the weather warning that other starts would be out in" in choice.reason
    # Before a time limit too, and it says which limit it could not meet as it always did.
    limits = TimeConstraints(earliest_start=DAY.replace(hour=8))
    choice = _pick([early, late], limits, warned=(noon,))
    assert choice.start.hour == 7 and "meets every time limit" in choice.reason


def test_when_every_start_is_warned_the_best_of_them_is_taken_and_it_says_so() -> None:
    rows = [_row("07:00", peak_wbgt_c=29.0), _row("09:00", peak_wbgt_c=18.0)]
    choice = _pick(rows, warned=((None, None),))
    assert choice.start.hour == 9
    assert "a weather warning is in force at every start in the window" in choice.reason
    # Two of them can leave no hour that either alone would.
    halves = ((None, DAY.replace(hour=8)), (DAY.replace(hour=11), None))
    assert "every start in the window" in _pick(rows, warned=halves).reason


def test_a_clear_hour_with_less_measured_is_not_set_aside_for_a_warned_one() -> None:
    """The only hours the forecast reaches are the ones under the warning."""
    warned, clear = _row("07:00", peak_wbgt_c=18.0), _row("13:00", peak_wbgt_c=None)
    choice = _pick([warned, clear], warned=((None, DAY.replace(hour=12)),))
    assert choice.start.hour == 13 and choice.considered == 2
    assert "clear of the weather warning" in choice.reason


def test_a_choice_is_made_when_no_clear_hour_has_all_that_another_has() -> None:
    """The scored hour was the warned one, and each hour left lacks something the other has."""
    warned = _row("07:00", peak_wbgt_c=18.0, mean_temp_c=12.0)
    one, other = _row("13:00", peak_wbgt_c=None, mean_temp_c=12.0), _row("14:00", peak_wbgt_c=20.0)
    other["mean_temp_c"] = None
    choice = _pick([warned, one, other], warned=((None, DAY.replace(hour=12)),))
    assert choice is not None and choice.start.hour in (13, 14)


def test_the_reason_names_the_transit_that_some_hours_lack() -> None:
    """At 01:30 cooler and with more shops, 02:00 was taken for its train and nothing said so."""
    served = _row("08:00", water_open=66, finish_served=True)
    picked = _pick([_row("07:00", water_open=68, finish_served=False), served])
    assert picked.start.hour == 8
    assert "a departure within 2 h of the finish, which not every start has" in picked.reason
    alike = _pick([_row("07:00", finish_served=True), served])
    assert "departure" not in alike.reason, "it settled nothing"


def test_a_run_that_grew_names_flagged_ground_only_where_there_is_less_of_it() -> None:
    from longrun.core.plan.lengths import got_longer

    less = got_longer(11_300, 10_000, [(1000.0, 1400.0)], [])
    assert (
        "It goes round flagged ground, and has 1 fewer hard-flagged place and 0.4 km less" in less
    )
    ferry = got_longer(11_300, 2_300, [], [(500.0, 900.0)])
    assert "goes round" not in ferry and "failed a check or had flagged ground" in ferry


def test_the_weight_on_darkness_counts_when_an_hour_is_chosen() -> None:
    """Scope 8.4's profile weight, where the flags it is about are minutes (ADR 0132)."""
    rows = [_row("05:00", dark_minutes=2.0), _row("08:00")]
    dark = [_row("05:00", dark_minutes=40.0), _row("08:00")]

    def hour(rows: list[dict[str, Any]], weight: float) -> int:
        chosen: int = _pick(rows, darkness_tolerance={"value": False, "weight": weight}).start.hour
        return chosen

    assert [hour(rows, w) for w in (0.0, 1.0)] == [5, 8]
    assert [hour(dark, w) for w in (0.0, -1.0)] == [8, 5]
