"""Which hour to leave, when the runner gave a window rather than one (scope 8.1 step 7).

`start_time_optimizer` measures every start in the window and ranks none, because a scorer
attaches no sign (scope 3.2). Choosing is this side's job: `core/plan` is where preferences
meet measurements. ADR 0033 left it open - "nobody has asked for it yet" - and the full
scope is the asking (ADR 0069).

Ordered as scope 8.4 orders everything: hours clear of a flood or red-flag warning before any
that is not, then a broken time limit, a closure that fails the plan and ground under the tide, then
hard heat, then time without water past its limit, then a gate or a park that is shut, then soft
heat, then darkness and services, then the runner's own sign on sun. The planner never asks (ADR
0067), so the hour is taken and the sheet says which and why.

Hard heat is past the runner's own floor where they raised it (scope 6.3), and soft heat starts no
higher than that.

A shut gate is in the comfort tier and yet before soft heat: it is there because the clock can open
it (ADR 0013), and here is where the clock is chosen (ADR 0152).

Where nobody has forecast the day, heat used to tie and the count of open shops settled it: a
50 km loop in July was given ten in the morning. The sun is known for any day, so there it takes
the forecast's place, ahead of the shops, and the reason says that it did (ADR 0115).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, time, timedelta
from math import ceil
from typing import Any

from longrun.core.data.timetable import HORIZON_MIN
from longrun.core.geo.solar import HIGH_SUN_DEG
from longrun.core.models.geometry import LatLon
from longrun.core.models.measurement import ScorerResult
from longrun.core.models.plan import StartChoice
from longrun.core.models.profile import PreferenceProfile
from longrun.core.models.request import TimeConstraints, TimeWindow
from longrun.core.plan.constraints import overruns_min
from longrun.core.plan.weighting import profile_factor
from longrun.core.preferences.floors import WBGT_HARD_C

#: Scope 8.3's soft heat line. Below it one start is not cooler in any way that matters.
WBGT_SOFT_C = 26.0


def candidate_rows(result: ScorerResult | None) -> list[dict[str, Any]]:
    from longrun.core.scorers.start_time_optimizer import CANDIDATE_PREFIX

    if result is None:
        return []
    return [
        dict(m.values) for m in result.measurements if m.segment_id.startswith(CANDIDATE_PREFIX)
    ]


def choose_start(
    rows: Sequence[dict[str, Any]],
    *,
    etas: Sequence[datetime],
    profile: PreferenceProfile,
    constraints: TimeConstraints,
    window: TimeWindow | None = None,
    place: LatLon | None = None,
    warned: Sequence[tuple[datetime | None, datetime | None]] = (),
    floor_c: float = WBGT_HARD_C,
) -> StartChoice | None:
    """The best start in the sweep, or `None` when there was nothing to choose between.

    `window` is the one that was swept, which says whether a row's hour is after midnight, and
    `place` is where the clock hangs, for a night it changes. `warned` is when each weather
    warning on the line is in force: an hour under one is chosen only when all of them are.
    `floor_c` is where heat is dangerous for this runner (`heat_floor`).
    """
    if not rows or not etas:
        return None
    duration = etas[-1] - etas[0]
    considered = len(rows)
    clear = [
        row for row in rows if not is_warned(moment_of(row, etas[0], window), duration, warned)
    ]
    all_warned = not clear
    every, unwarned = rows, clear or rows

    def late(row: dict[str, Any]) -> int:
        return _late_min(row, moment_of(row, etas[0], window), duration, constraints, place)

    def settle(
        remarks: bool = True, shut: bool = True, dry: bool = True
    ) -> tuple[tuple[float, ...], dict[str, Any], bool]:
        """The best hour, its key, and whether it had to be chosen with no forecast."""
        # What is of the safety tier first. An hour is measured beside those that are left: beside
        # one out in a warning or on a closed road, a clear one that lacks a reading would be set
        # aside for it.
        safest = min((late(row), *_unsafe(row, shut)) for row in unwarned)
        left = [row for row in unwarned if (late(row), *_unsafe(row, shut)) == safest]
        alike = _measured_alike(left, f"{etas[0]:%H:%M}")
        unforecast = all(row.get("peak_wbgt_c") is None for row in alike)

        def key_of(row: dict[str, Any]) -> tuple[float, ...]:
            at = moment_of(row, etas[0], window)
            return (late(row), *_key(row, at, profile, remarks, unforecast, shut, dry, floor_c))

        best = min(alike, key=key_of)
        return key_of(best), best, unforecast

    key, best, unforecast = settle()
    start = moment_of(best, etas[0], window)
    reason = _why(best, key, constraints, unforecast)
    if best.get("finish_served") and any(row.get("finish_served") is False for row in unwarned):
        reason += (
            f", a departure within {HORIZON_MIN // 60} h of the finish, which not every start has"
        )
    if all_warned:
        reason += ", and a weather warning is in force at every start in the window"
    elif len(clear) < considered:
        reason += ", clear of the weather warning that other starts would be out in"
    if _dry_steps(best) < _dry_steps(thirstier := settle(dry=False)[1]):
        reason += (
            f", and {_over(best)} in all past the safe time between water, where a start at "
            f"{thirstier['start']} has {_over(thirstier)}"
        )
    if any(map(_meets_shut, every)):
        reason += _about_shut(best, every, unwarned, settle(shut=False)[1], late, floor_c)
    if best is not (beaten := settle(remarks=False)[1]):
        reason += _settled_by_remarks(best, beaten, profile)
    return StartChoice(start=start, reason=reason, considered=considered)


def safety_of(
    start: datetime,
    rows: Sequence[dict[str, Any]],
    *,
    etas: Sequence[datetime],
    constraints: TimeConstraints,
    window: TimeWindow | None = None,
    place: LatLon | None = None,
    warned: Sequence[tuple[datetime | None, datetime | None]] = (),
) -> tuple[float, ...]:
    """What a start is out in of a weather warning, the time limits, closures and the tide, in the
    order `choose_start` ranks them. Lower is safer. All of it is known before the line is scored
    at that start, so it holds whoever is silent then.
    """
    duration = etas[-1] - etas[0]
    row = next((row for row in rows if moment_of(row, etas[0], window) == start), {})
    return (
        is_warned(start, duration, warned),
        _late_min(row, start, duration, constraints, place),
        *_unsafe(row),
    )


def is_warned(
    start: datetime,
    duration: timedelta,
    warned: Sequence[tuple[datetime | None, datetime | None]],
) -> bool:
    """Whether a run of that length from that start is out while a warning is in force."""
    return any(
        (begins is None or begins <= start + duration) and (ends is None or ends >= start)
        for begins, ends in warned
    )


#: What a row says of its hour, where something could say it.
_AXES = ("peak_wbgt_c", "mean_temp_c", "water_open", "finish_served", "sunlit_fraction")


def _measured_alike(rows: Sequence[dict[str, Any]], standing: str | None) -> list[dict[str, Any]]:
    """The hours that were measured on everything any hour was.

    An hour past the end of the forecast has no heat, which is not the coolest hour (ADR 0090).
    Where none has everything, those with at least what the standing hour has, and where the
    standing hour is itself set aside, any of them.
    """

    def known(row: dict[str, Any]) -> set[str]:
        return {axis for axis in _AXES if row.get(axis) is not None}

    every = set().union(*map(known, rows))
    if full := [row for row in rows if known(row) == every]:
        return full
    here = next((known(row) for row in rows if row["start"] == standing), every)
    return [row for row in rows if known(row) >= here] or list(rows)


def moment_of(row: dict[str, Any], scored: datetime, window: TimeWindow | None) -> datetime:
    """When a row of the sweep starts. `scored` is the start the plan was scored at."""
    clock = time.fromisoformat(str(row["start"]))
    if window is None:
        return datetime.combine(scored.date(), clock)
    return window.at(window.day_of(scored), clock)


def _late_min(
    row: dict[str, Any],
    start: datetime,
    duration: timedelta,
    constraints: TimeConstraints,
    place: LatLon | None,
) -> int:
    """Minutes past the time limits. Up, as check 9 and the table count it: late by seconds is
    late."""
    return ceil(sum(overruns_min(constraints, start, start + duration, place).values()))


def _unsafe(row: dict[str, Any], shut: bool = True) -> tuple[float, float]:
    """What a start meets that is of the safety tier: closures that fail the plan, and then ground
    under the tide. `shut` as `False` leaves both out."""
    if not shut:
        return 0.0, 0.0
    return float(row.get("closed_roads") or 0), float(row.get("tidal_severity") or 0.0)


def _meets_shut(row: dict[str, Any]) -> bool:
    """Whether a start finds anything shut or under water. What nobody could tell is not that."""
    return any(_unsafe(row)) or bool(row.get("shut_severity"))


def heat_floor(results: Sequence[ScorerResult]) -> float:
    """Where heat is dangerous for this runner: the floor `heat_stress` flagged by, which is their
    own where they raised it (scope 6.3). Read off its result, so that other hours are judged as
    the hour of the plan was, whatever the floor is by the time a stored plan is read again."""
    for result in results:
        if result.name == "heat_stress":
            for m in result.measurements:
                if (floor := m.values.get("hard_floor_c")) is not None:
                    return float(floor)
    return WBGT_HARD_C


def in_hard_heat(row: Mapping[str, Any], floor_c: float) -> bool:
    return float(row.get("peak_wbgt_c") or 0.0) > floor_c


def _dry_steps(row: Mapping[str, Any]) -> int:
    """How long the run is without open water past the hard limit, in quarters of an hour. Up,
    since any time past it is a hard flag and none is not."""
    return ceil(float(row.get("dry_past_limit_min") or 0.0) / 15.0)


def _over(row: Mapping[str, Any]) -> str:
    return f"{float(row.get('dry_past_limit_min') or 0.0):.0f} min"


#: Where `_strength` stands in the key.
_STRENGTH = 9


def _key(
    row: dict[str, Any],
    start: datetime,
    profile: PreferenceProfile,
    remarks: bool = True,
    unforecast: bool = False,
    shut: bool = True,
    dry: bool = True,
    floor_c: float = WBGT_HARD_C,
) -> tuple[float, ...]:
    """Lower is better, among hours that are as safe as each other. An axis with no data ties, so
    it cannot decide."""
    peak = row.get("peak_wbgt_c")
    heat = 0.0 if peak is None else float(peak)
    dark = 0.0 if profile.darkness_tolerance.value else float(row.get("dark_minutes") or 0.0)
    dark *= profile_factor(profile.darkness_tolerance.weight)
    sunlit = float(row.get("sunlit_fraction") or 0.0)
    sun = round(-_sun_sign(row, profile) * sunlit, 2)
    return (
        in_hard_heat(row, floor_c),
        # Minutes and not how many stretches: one of six hours is not better than two of three.
        _dry_steps(row) if dry else 0,
        # Weighed by how sure its hours are: a rule somebody read off a page is half a gate.
        float(row.get("shut_severity") or 0.0) if shut else 0.0,
        # Half a degree and five minutes are the resolution of the inputs, not of the sort.
        round(max(0.0, heat - min(WBGT_SOFT_C, floor_c)) * 2) / 2,
        round(dark / 5.0),
        # Ten minutes, for the same reason. Heat outranks the last train, so its stand-in does.
        _high_sun(row) if unforecast else 0.0,
        1.0 if row.get("finish_served") is False else 0.0,
        sun if unforecast else 0.0,
        # A run longer than the high sun lasts is out in all of it from any start (96 km in July).
        _strength(row) if unforecast else 0.0,
        -float(row.get("water_open") or 0),
        0.0 if unforecast else sun,
        # Last before the clock: remarks after runs settle a draw and outrank nothing (ADR 0095).
        round(-_sun_leaning(row, profile) * sunlit, 2) if remarks else 0.0,
        (start - datetime.min).total_seconds(),
    )


def _about_shut(
    best: dict[str, Any],
    every: Sequence[dict[str, Any]],
    unwarned: Sequence[dict[str, Any]],
    otherwise: dict[str, Any],
    late: Callable[[dict[str, Any]], int],
    floor_c: float,
) -> str:
    """What gates, tides and closures had to do with it, where any start in the window meets one.

    `otherwise` is the hour that would have been taken had nobody asked."""
    clear = [row for row in every if not _meets_shut(row)]
    if not clear:
        return (
            ", and every start in the window meets something shut or high water, this one: "
            f"{best['on_arrival']}"
        )
    if not _meets_shut(best):
        if not _meets_shut(otherwise):
            return ""
        return (
            f", clear of what a start at {otherwise['start']} would meet: {otherwise['on_arrival']}"
        )
    open_to = [row for row in unwarned if not _meets_shut(row)]
    if not open_to:
        why = "is out in the weather warning"
    elif min(map(late, open_to)) > late(best):
        why = "breaks a time limit" + (" by more" if late(best) else "")
    elif not in_hard_heat(best, floor_c) and all(in_hard_heat(row, floor_c) for row in open_to):
        why = "is in dangerous heat"
    elif all(in_hard_heat(row, floor_c) or _dry_steps(row) > _dry_steps(best) for row in open_to):
        why = "is in dangerous heat or goes longer past the safe time without water"
    else:
        why = "has less known of it"
    return f", though it meets this: {best['on_arrival']}. Every start that is clear {why}"


def _is_cool(row: dict[str, Any], profile: PreferenceProfile) -> bool | None:
    """Which side of the runner's sun pivot an hour falls on, or `None` when nothing says.

    With no temperature the day's own noon answers: a sun that never gets high is a cool day's.
    That is a season and not a reading, and a warm November in Phoenix is taken for a cool one.
    """
    if (temp := row.get("mean_temp_c")) is not None:
        return float(temp) < profile.sun.value.pivot_c
    noon = row.get("noon_sun_deg")
    return None if noon is None else float(noon) <= HIGH_SUN_DEG


def _high_sun(row: dict[str, Any]) -> float:
    return round(float(row.get("high_sun_minutes") or 0.0) / 10.0)


def _strength(row: dict[str, Any]) -> float:
    """How strong a clear sky's sun is over the run, in steps of 25 W/m2. Nothing where the run is
    out in no high sun: Kansas City's reaches 45 degrees on 6 March, and is not to be fled."""
    if not _high_sun(row):
        return 0.0
    return round(float(row.get("mean_clear_sky_w_m2") or 0.0) / 25.0)


def _sun_sign(row: dict[str, Any], profile: PreferenceProfile) -> float:
    """The runner's weight on sun at this hour; 0 when nothing says if it is a hot one."""
    cool = _is_cool(row, profile)
    if cool is None:
        return 0.0
    return float(profile.sun.value.cool if cool else profile.sun.value.hot)


def _sun_leaning(row: dict[str, Any], profile: PreferenceProfile) -> float:
    """What the runner's remarks say about sun at this hour."""
    cool = _is_cool(row, profile)
    if cool is None:
        return 0.0
    part = "cool" if cool else "hot"
    return sum(e.leaning for e in profile.sun.inferred_from if e.counts and e.part == part)


def _settled_by_remarks(
    best: dict[str, Any], beaten: dict[str, Any], profile: PreferenceProfile
) -> str:
    """What remarks about sun did. An hour can win with less of what was asked for: it is on the
    other side of the pivot, where the remark says nothing or something else."""
    sunnier = float(best.get("sunlit_fraction") or 0.0) - float(
        beaten.get("sunlit_fraction") or 0.0
    )
    if sunnier * _sun_leaning(best, profile) > 0:
        more = "sun" if sunnier > 0 else "shade"
        return f", and has more {more} than an hour as good, as you said after earlier runs"
    return ", and what you said about sun after earlier runs settled it between hours as good"


def _why(
    row: dict[str, Any],
    key: tuple[float, ...],
    constraints: TimeConstraints,
    unforecast: bool,
) -> str:
    parts = ["chosen without a heat forecast"] if unforecast else []
    if constraints.any:
        parts.append(
            "no start in the window meets every time limit; this one misses by least"
            if key[0]
            else "meets the time limits"
        )
    if row.get("peak_wbgt_c") is not None:
        parts.append(f"peak WBGT {float(row['peak_wbgt_c']):.1f} C")
    parts.append(f"{float(row.get('dark_minutes') or 0.0):.0f} min in the dark")
    if unforecast:
        if (high := row.get("high_sun_minutes")) is not None:
            parts.append(f"{float(high):.0f} min with the sun over {HIGH_SUN_DEG:.0f} degrees up")
        if key[_STRENGTH]:
            parts.append(
                f"clear-sky sun of {float(row['mean_clear_sky_w_m2']):.0f} W/m2 on average"
            )
        if row.get("sunlit_fraction") is not None:
            parts.append(f"{float(row['sunlit_fraction']):.0%} of the line in the sun")
    if row.get("water_open") is not None:
        # Counted once, here: a line rerouted later has its own count in the start-time table.
        parts.append(
            f"{row['water_open']} water, food or toilet stop(s) not shut on arrival, counted when "
            "the hour was chosen"
        )
    # Not the finish: the line may be rerouted after this is written, and the summary has it.
    return ", ".join(parts)


__all__ = [
    "candidate_rows",
    "choose_start",
    "heat_floor",
    "in_hard_heat",
    "is_warned",
    "moment_of",
    "safety_of",
]
