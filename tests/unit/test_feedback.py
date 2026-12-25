"""What a runner says after a run, and what it moves (scope 6.3, ADR 0095).

The arithmetic first, then each surface over one stored plan, then the line between a remark and
a label. `conftest` points the profile, and so the remarks beside it, at this test's own directory.
"""

from __future__ import annotations

import ast
import base64
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_cli_edit import MADE_AT, plan_file
from typer.main import get_command
from typer.testing import CliRunner

from longrun.agent import profile_updates
from longrun.agent.loop import apply_each_override
from longrun.agent.profile_updates import ProposedUpdate
from longrun.cli.main import app
from longrun.core.geo.gpx import gpx_write, normalize
from longrun.core.geo.segments import segment_route
from longrun.core.models.geometry import Route
from longrun.core.models.measurement import ScorerResult, SegmentMeasurement, Tier
from longrun.core.models.plan import Plan
from longrun.core.models.profile import (
    InferredFrom,
    PreferenceEntry,
    PreferenceProfile,
    Provenance,
)
from longrun.core.pacing.after import NotThisRun, time_on_line
from longrun.core.pacing.curves import PacingCurves
from longrun.core.pacing.history import Activity, TrackPoint
from longrun.core.pacing.model import pacing_model
from longrun.core.plan.arbitrate import Candidate, TierScore
from longrun.core.plan.constraints import NAME
from longrun.core.plan.leaning import costs, given_up, settle
from longrun.core.plan.versions import store_plan
from longrun.core.preferences.feedback import Account, read, temperature
from longrun.core.preferences.remarks import (
    PACE_CAP,
    TOPICS,
    Remark,
    Remarks,
    Said,
    Took,
    add_remark,
    infer,
    inferred_lines,
    load_remarks,
    profile_in_use,
    take_back,
    undo_inferred,
)
from longrun.core.preferences.standing import (
    add_note,
    load_notes,
    load_standing,
    remove_note,
    standing_dir,
)
from longrun.core.preferences.store import (
    ProfileError,
    apply_overrides,
    load_defaults,
    load_profile,
    save_entry,
    state_entry,
)
from longrun.core.scorers._common import ROUTE_SUMMARY_ID

__all__ = ["plan_file"]

runner = CliRunner()
SRC = Path(__file__).resolve().parents[2] / "src" / "longrun"
FIRST = date(2026, 9, 1)


LONG_M = 10_000.0


def _run(day: int, *said: Said, plan: str | None = None, took: Took | None = None) -> Remark:
    on = FIRST + timedelta(days=day)
    return Remark(
        plan=plan or f"p{day}",
        line="a",
        length_m=LONG_M,
        ran_on=on,
        said_on=on,
        said=said,
        took=took,
    )


def _all(*remarks: Remark, **fields: Any) -> Remarks:
    numbered = tuple(r.model_copy(update={"id": n}) for n, r in enumerate(remarks, 1))
    return Remarks(last_id=len(numbered), remarks=numbered, **fields)


def _infer(
    *remarks: Remark, profile: PreferenceProfile | None = None
) -> tuple[PreferenceProfile, dict[str, str]]:
    made = infer(profile or load_defaults(), _all(*remarks))
    return made.profile, made.unmoved


def _values(profile: PreferenceProfile) -> dict[str, Any]:
    """Everything a scorer or a router reads of it."""
    return {
        axis: (entry.value, entry.weight, entry.provenance, entry.stated_parts)
        for axis in PreferenceProfile.model_fields
        if axis != "version" and (entry := getattr(profile, axis))
    }


def _hills(*ways: str) -> InferredFrom:
    """What is inferred of hills when each run, oldest first, said one word."""
    made, _ = _infer(*(_run(n, Said(topic="hills", way=way)) for n, way in enumerate(ways)))
    return made.grade.inferred_from[0]


# --- what remarks come to ---------------------------------------------------------


def test_one_run_is_noted_and_two_that_agree_count_and_more_count_for_more() -> None:
    one = _hills("fewer")
    assert (one.counts, one.leaning, one.runs) == (False, 0.0, 1)
    assert "noted from one run; it counts once a second run says the same" in one.text
    two, three = _hills(*["fewer"] * 2), _hills(*["fewer"] * 3)
    assert two.counts and (two.leaning, three.leaning) == (-0.44, -0.58)
    assert "inferred from 2 runs: fewer hills on 2026-09-02; fewer hills on 2026-09-01" in two.text
    assert _hills(*["more"] * 60).leaning == 1.0


def test_opposite_remarks_cancel_and_the_newest_counts_most() -> None:
    for ways in (("more", "fewer"), ("fewer", "more")):
        said = [_run(n, Said(topic="hills", way=way)) for n, way in enumerate(ways)]
        made, why = _infer(*said)
        assert made.grade.inferred_from == () and "cancel" in why["hills"]
    # The same three words, in the other order.
    assert _hills("more", "fewer", "fewer").leaning == -0.3
    made, why = _infer(
        *(_run(n, Said(topic="hills", way=w)) for n, w in enumerate(("fewer", "fewer", "more")))
    )
    assert made.grade.inferred_from == () and "cancel" in why["hills"]
    assert "2 of 3 runs" in _hills("more", "fewer", "fewer").text


@pytest.mark.parametrize("way", ["up", "down"])
@pytest.mark.parametrize("topic", list(TOPICS))
def test_no_number_of_remarks_changes_what_a_scorer_or_a_router_reads(topic: str, way: str) -> None:
    """Every value, so no flag is raised or lost and no floor can be reached."""
    from longrun.core.routing.custom_model import costing, drawn_with

    about, base = TOPICS[topic], load_defaults()
    word = about.up if way == "up" else about.down
    made, _ = _infer(*(_run(n, Said(topic=topic, way=word, temp_c=30)) for n in range(40)))
    assert getattr(made, about.axis).inferred_from[0].counts
    assert _values(made) == _values(base)
    assert costing(drawn_with(made), made) == costing(drawn_with(base), base)


def test_a_stated_entry_is_never_moved() -> None:
    stated = state_entry(load_defaults(), "grade", {"hills": 0.5}, on=FIRST)
    stated = state_entry(stated, "surface", "paved", on=FIRST)
    said = (Said(topic="hills", way="fewer"), Said(topic="surface", way="dirt"))
    made, why = _infer(*(_run(n, *said) for n in range(9)), profile=stated)
    assert made == stated
    assert "you set this yourself" in why["hills"] and "you set this yourself" in why["surface"]


def test_stating_one_part_leaves_what_is_inferred_of_the_others() -> None:
    said = (Said(topic="hills", way="fewer"), Said(topic="sun", way="shade", temp_c=5))
    runs = [_run(n, *said) for n in range(3)]
    stated = state_entry(load_defaults(), "sun", {"hot": -0.5}, on=FIRST)
    stated = state_entry(stated, "grade", {"max_climb_pct": 12}, on=FIRST)
    made, why = _infer(*runs, profile=stated)
    assert [(e.part, e.leaning) for e in made.sun.inferred_from] == [("cool", -0.58)]
    assert [(e.part, e.leaning) for e in made.grade.inferred_from] == [("hills", -0.58)]
    assert why == {}
    both = state_entry(stated, "sun", {"cool": 0.2}, on=FIRST)
    made, why = _infer(*runs, profile=both)
    assert made.sun.inferred_from == () and "you set this yourself" in why["sun"]


def test_an_entry_that_does_not_say_who_said_it_is_the_runner_s() -> None:
    path = standing_dir() / "profile.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "grade:\n  value: {hills: -0.9}\nstops_tolerance: {value: 5}\n"
        "surface: {value: paved, weight: 0.2, provenance: inferred}\n",
        encoding="utf-8",
    )
    held = load_profile()
    assert held.grade.provenance is held.stops_tolerance.provenance is Provenance.STATED
    assert held.grade.stated_parts == ("hills",)
    assert held.surface.provenance is Provenance.INFERRED
    runs = [_run(n, Said(topic="hills", way="more")) for n in range(3)]
    made, why = _infer(*runs, profile=held)
    assert made.grade == held.grade and "you set this yourself" in why["hills"]


def test_sun_goes_to_the_weight_for_the_temperature_it_was_said_at() -> None:
    warm, cool = Said(topic="sun", way="shade", temp_c=30), Said(topic="sun", way="sun", temp_c=8)
    made, _ = _infer(_run(0, warm), _run(1, cool), _run(2, warm), _run(3, cool))
    assert {e.part: e.leaning for e in made.sun.inferred_from} == {"hot": -0.44, "cool": 0.44}
    made, why = _infer(_run(0, Said(topic="sun", way="shade")))
    assert made.sun == load_defaults().sun and "temperature" in why["sun"]
    for wrong in (1e308, 61.0, -61.0):
        with pytest.raises(ValueError, match="less than or equal|greater than or equal"):
            Said(topic="sun", way="sun", temp_c=wrong)


def _heard_of(*said: Said) -> float:
    """One run's word on hills, read off a second, whole-run remark that agrees with it."""
    from longrun.core.preferences.remarks import _heard

    runs = _all(*(_run(0, each) for each in said))
    return round(_heard(TOPICS["hills"], runs, load_defaults())["hills"][0].value, 3)


def test_a_run_counts_once_and_a_stretch_by_its_share_of_the_route() -> None:
    fewer, more = Said(topic="hills", way="fewer"), Said(topic="hills", way="more")
    assert _heard_of(fewer, fewer) == -1.0
    assert _heard_of(fewer, more) == 1.0, "the last word on the whole run"
    there = Said(topic="hills", way="more", start_m=3000, end_m=4000)
    # The whole-run word stands for the other nine kilometres, whichever was said first.
    assert _heard_of(fewer, there) == _heard_of(there, fewer) == -0.8
    assert _heard_of(there) == 0.1
    again = Said(topic="hills", way="fewer", start_m=3500, end_m=4500)
    assert _heard_of(there, again) == -0.05
    made, why = _infer(_run(0, there), _run(1, there))
    assert made.grade.inferred_from == () and "too little" in why["hills"]
    # Said twice of one run is one run, and so is one run said of two stored plans of its day.
    for plan in (None, "other"):
        once, _ = _infer(_run(0, fewer), _run(0, fewer, plan=plan))
        assert once.grade.inferred_from[0].counts is False
        slow = _took(1 / 0.9)
        timed, _ = _infer(_run(0, took=slow), _run(0, took=slow, plan=plan))
        assert timed.pacing.value == PacingCurves()
    assert _infer(_run(0, fewer), _run(1, fewer))[0].grade.inferred_from[0].runs == 2


def test_what_a_history_found_keeps_its_say() -> None:
    history = PreferenceEntry(value="paved", weight=0.2, provenance=Provenance.INFERRED)
    ran = load_defaults().model_copy(update={"surface": history})
    made, _ = _infer(*(_run(n, Said(topic="surface", way="dirt")) for n in range(9)), profile=ran)
    assert (made.surface.value, made.surface.weight) == ("paved", 0.2)
    assert made.surface.inferred_from[0].leaning > 0


# --- what they settle -------------------------------------------------------------


def _leaning_profile(topic: str, way: str, runs: int = 2, **said: Any) -> PreferenceProfile:
    return _infer(*(_run(n, Said(topic=topic, way=way, **said)) for n in range(runs)))[0]


def _candidate(label: str, comfort: float, leans: dict[str, float], hard: int = 0) -> Candidate:
    tiers = {int(t): TierScore(tier=t) for t in Tier}
    tiers[int(Tier.COMFORT)].weighted_sum = comfort
    tiers[int(Tier.SAFETY)].hard_count = hard
    return Candidate(label=label, tiers=tiers, leans=leans)


def test_a_leaning_settles_a_draw_and_outranks_nothing() -> None:
    kept = _candidate("original", 1.0, {"hills": 0.4})
    nearer = {"hills": 0.1}
    assert settle([kept, _candidate("b", 1.1, nearer)], "original") is not None
    assert settle([kept, _candidate("b", 1.2, nearer)], "original") is None, "clearly worse"
    assert settle([kept, _candidate("b", 1.0, nearer, hard=1)], "original") is None
    assert settle([kept, _candidate("b", 1.0, {"hills": 0.399})], "original") is None, "noise"
    assert settle([kept, _candidate("b", 1.0, {})], "original") is None, "not measured on b"


def test_the_margin_is_what_is_left_of_it_after_earlier_rounds() -> None:
    """The present line gave up 0.1 already, so another 0.1 is past the search's one margin."""
    here = _candidate("original", 1.1, {"hills": 0.4})
    nearer = _candidate("b", 1.2, {"hills": 0.1})
    assert settle([here, nearer], "original") is not None
    assert settle([here, nearer], "original", 0.1) is None
    close = _candidate("b", 1.14, {"hills": 0.1})
    assert settle([here, close], "original", 0.1) is not None
    assert given_up(close, here, here, 0.1) == pytest.approx(0.14)
    # A line better than the best on record is the new one to measure from.
    better = _candidate("c", 0.9, {"hills": 0.4})
    assert given_up(better, better, here, 0.1) == 0.0
    assert given_up(here, better, here, 0.1) == pytest.approx(0.2)
    safer = _candidate("original", 0.5, {"hills": 0.4}, hard=1)
    assert given_up(here, here, safer, 0.1) == pytest.approx(0.1), "still a detour from that line"


def test_a_curve_nobody_reported_a_run_for_is_stored_without_saying_so() -> None:
    """So a plan with no remarks is the plan it was before there were any (review 68)."""
    curves = load_defaults().pacing.value
    assert "reported_runs" not in curves.model_dump(mode="json")
    moved = curves.moved_by(1.02, 2, 10_000)
    stored = moved.model_dump(mode="json")
    assert stored["reported_runs"] == 2
    assert type(moved).model_validate(stored) == moved


def test_a_line_s_cost_is_what_it_has_of_what_was_said() -> None:
    route = _line()
    segments = segment_route(route)
    grade = ScorerResult(
        name="grade",
        measurements=[
            SegmentMeasurement(segment_id=ROUTE_SUMMARY_ID, values={"hilly_m": route.length_m / 2})
        ],
    )

    def cost(profile: PreferenceProfile, *results: ScorerResult) -> dict[str, float]:
        return costs(profile, results, segments, route.length_m, route.length_m)

    assert cost(_leaning_profile("hills", "fewer"), grade)["hills"] == pytest.approx(0.22)
    assert cost(_leaning_profile("hills", "more"), grade)["hills"] == pytest.approx(-0.22)
    assert cost(_leaning_profile("hills", "fewer", runs=1), grade) == {}, "one run only"
    assert cost(_leaning_profile("hills", "fewer")) == {}, "nothing measured it"
    assert cost(_leaning_profile("detours", "fewer")) == {"detours": pytest.approx(0.44)}
    assert cost(_leaning_profile("detours", "more")) == {}, "not minding is no reason"
    stated = state_entry(load_defaults(), "grade", {"hills": -1.0})
    assert cost(stated, grade) == {}, "a stated preference has its flags"


@pytest.mark.parametrize("topic", list(TOPICS))
def test_every_topic_is_measured_on_a_scored_plan(topic: str, plan: Plan) -> None:
    about = TOPICS[topic]
    word = about.down
    temp = {"temp_c": 30.0} if topic == "sun" else {}
    found = costs(
        _leaning_profile(topic, word, **temp),
        plan.results,
        plan.segments,
        plan.route.length_m,
        plan.route.length_m,
    )
    answered = {r.name for r in plan.results if r.measurements}
    needs = {
        "hills": "grade",
        "surface": "surface_profile",
        "sun": "sun_exposure",
        "scenery": "scenery",
        "traffic": "segment_hostility",
        "stops": "stop_density",
        "darkness": "lighting",
    }.get(topic, "resupply_schedule" if topic != "detours" else None)
    assert bool(found) == (needs is None or needs in answered), (topic, sorted(answered))


# --- how long it took ---------------------------------------------------------------


def _took(ratio: float, flat: float = PacingCurves().flat_speed_ms, km: float = 30.0) -> Took:
    return Took(took_s=10_000 * ratio, predicted_s=10_000, distance_m=km * 1000, plan_flat_ms=flat)


def test_two_slow_runs_move_the_curve_and_one_does_not() -> None:
    base = PacingCurves()
    made, _ = _infer(_run(0, took=_took(1 / 0.9)))
    assert made.pacing.value == base and "noted from one run" in made.pacing.inferred_from[0].text
    made, _ = _infer(_run(0, took=_took(1 / 0.9)), _run(1, took=_took(1 / 0.9)))
    assert made.pacing.value.flat_speed_ms / base.flat_speed_ms == pytest.approx(0.956, abs=1e-3)
    assert made.pacing.value.longest_effort_m == 30_000 and made.pacing.value.reported_runs == 2
    assert "4.4% slower: inferred from 2 runs" in made.pacing.inferred_from[0].text


def test_one_far_off_time_is_one_run_s_word_and_no_more() -> None:
    base = PacingCurves()
    one, _ = _infer(_run(0, took=_took(0.5)))
    assert one.pacing.value == base
    # Beside a run that went to plan it still has nobody to agree with it.
    for order in ((0.5, 1.0), (1.0, 0.5)):
        both, _ = _infer(*(_run(n, took=_took(each)) for n, each in enumerate(order)))
        assert both.pacing.value == base
    two, _ = _infer(*(_run(n, took=_took(0.5)) for n in range(2)))
    assert two.pacing.value.flat_speed_ms == pytest.approx(
        base.flat_speed_ms * (1 + 0.4375 * PACE_CAP), rel=1e-3
    )
    many, _ = _infer(*(_run(n, took=_took(0.5)) for n in range(40)))
    assert many.pacing.value.flat_speed_ms == pytest.approx(base.flat_speed_ms * (1 + PACE_CAP))
    split, why = _infer(_run(0, took=_took(0.8)), _run(1, took=_took(1.25)))
    assert split.pacing.value == base and "cancel" in why["pace"]
    level, _ = _infer(_run(0, took=_took(1.0)), _run(1, took=_took(1.01)))
    assert level.pacing.value.flat_speed_ms == base.flat_speed_ms
    assert "pace as it was: inferred from 2 runs" in level.pacing.inferred_from[0].text


def test_the_same_pace_means_the_same_under_a_curve_already_moved() -> None:
    """The later plan is paced by the moved curve, so its times are read against that one."""
    base = PacingCurves().flat_speed_ms
    slow = _took(1 / 0.9)
    slower = _infer(_run(0, took=slow), _run(1, took=slow))[0].pacing.value.flat_speed_ms
    again = slow.model_copy(update={"plan_flat_ms": slower, "predicted_s": 10_000 * base / slower})
    alike, _ = _infer(_run(0, took=slow), _run(1, took=slow), _run(2, took=again))
    plain, _ = _infer(_run(0, took=slow), _run(1, took=slow), _run(2, took=slow))
    assert alike.pacing.value.flat_speed_ms == pytest.approx(plain.pacing.value.flat_speed_ms)


def test_a_history_read_since_the_run_has_that_run_already() -> None:
    curves = PacingCurves(provenance="history", longest_effort_m=20_000, flat_speed_ms=3.0)
    held = PreferenceEntry(value=curves, provenance=Provenance.INFERRED, updated=FIRST)
    ran = load_defaults().model_copy(update={"pacing": held})
    slow = _took(1.2, flat=3.0)
    made, _ = _infer(_run(-1, took=slow), _run(-2, took=slow), profile=ran)
    assert made.pacing == held
    made, _ = _infer(_run(1, took=slow), _run(2, took=slow), profile=ran)
    assert made.pacing.value.flat_speed_ms < 3.0
    assert made.pacing.value.longest_effort_m == 30_000


def test_the_sheet_says_the_curve_was_moved_and_by_how_many_runs() -> None:
    made, _ = _infer(_run(0, took=_took(1.0)), _run(1, took=_took(1.0)))
    route = Route(id="r", points=normalize([(39.0, -94.0, None), (39.0, -93.9, None)]))
    said = " ".join(pacing_model(route, MADE_AT, curves=made.pacing.value).caveats)
    assert "2 earlier run(s) you reported" in said and "No recorded effort" not in said
    assert "you reported" not in " ".join(pacing_model(route, MADE_AT).caveats)


# --- a recording --------------------------------------------------------------------


def _line(laps: int = 1) -> Route:
    """Two kilometres out and back over the same ground, `laps` times."""
    out = [(39.0, -94.6 + i * 0.001, None) for i in range(24)]
    there_and_back = [*out, *out[-2::-1]]
    points = there_and_back + there_and_back[1:] * (laps - 1)
    return Route(id="r", points=normalize(points))


def _recorded(
    route: Route, speed: float, *, shift: float = 0.0, stop: tuple[float, float] | None = None
) -> Activity:
    """The route run at one speed, sampled every 5 s of it, with one stop."""
    at = datetime(2026, 9, 1, 12, 0, tzinfo=UTC)
    points: list[TrackPoint] = []
    metres, index = 0.0, 0
    while metres <= route.length_m:
        while route.points[index + 1].cum_dist_m < metres:
            index += 1
        a, b = route.points[index], route.points[index + 1]
        t = (metres - a.cum_dist_m) / (b.cum_dist_m - a.cum_dist_m)
        points.append(
            TrackPoint(
                lat=a.lat + t * (b.lat - a.lat) + shift,
                lon=a.lon + t * (b.lon - a.lon),
                cum_dist_m=metres,
                at=at,
            )
        )
        if stop is not None and metres <= stop[0] < metres + 5 * speed:
            at += timedelta(seconds=stop[1])
            points.append(replace(points[-1], at=at))
        metres += 5 * speed
        at += timedelta(seconds=5)
    return Activity(activity_id="run", points=points, sport="running")


@pytest.mark.parametrize("laps", [1, 3])
def test_a_recording_is_compared_along_the_line_round_every_lap(laps: int) -> None:
    route = _line(laps)
    etas = pacing_model(route, MADE_AT).etas
    planned_speed = route.length_m / (etas[-1] - etas[0]).total_seconds()
    took, planned = time_on_line(route, etas, _recorded(route, planned_speed * 0.8, shift=1e-4))
    assert took / planned == pytest.approx(1.25, rel=0.02)
    # A kilometre less than the run: neither end of it is read.
    assert planned * planned_speed == pytest.approx(route.length_m - 1000, abs=60)


def test_a_long_stop_counts_for_five_minutes() -> None:
    route = _line()
    etas = pacing_model(route, MADE_AT).etas
    plain, _ = time_on_line(route, etas, _recorded(route, 3.0))
    cafe, _ = time_on_line(route, etas, _recorded(route, 3.0, stop=(2000.0, 3600.0)))
    assert cafe - plain == pytest.approx(300, abs=10)


def test_a_recording_of_something_else_is_refused() -> None:
    route = _line()
    etas = pacing_model(route, MADE_AT).etas
    run = _recorded(route, 3.0)
    with pytest.raises(NotThisRun, match="0% of that recording"):
        time_on_line(route, etas, _recorded(route, 3.0, shift=0.1))
    with pytest.raises(NotThisRun, match="cycling"):
        time_on_line(route, etas, replace(run, sport="cycling"))
    with pytest.raises(NotThisRun, match="too short"):
        time_on_line(route, etas, replace(run, points=run.points[:40]))
    # The line and a kilometre of something else in the middle of it, recorded without a gap.
    longer = [
        p if p.cum_dist_m < 2000 else replace(p, cum_dist_m=p.cum_dist_m + 1000) for p in run.points
    ]
    with pytest.raises(NotThisRun, match="not of one run"):
        time_on_line(route, etas, replace(run, points=longer))


# --- the file ------------------------------------------------------------------------


def _twice(*said: Said, first: int = 0) -> None:
    add_remark(_run(first, *said))
    add_remark(_run(first + 1, *said))


def test_the_profile_file_is_never_written_and_undo_leaves_later_remarks_counting() -> None:
    save_entry(
        "stops_tolerance", state_entry(load_defaults(), "stops_tolerance", 2).stops_tolerance
    )
    before = (standing_dir() / "profile.yaml").read_bytes()
    _twice(Said(topic="hills", way="fewer"), Said(topic="water", way="sooner"))
    assert profile_in_use().grade.inferred_from[0].leaning == -0.44
    assert load_profile().grade == load_defaults().grade

    assert ["hills" in line for line in undo_inferred("hills")] == [True]
    assert profile_in_use().grade == load_defaults().grade
    assert profile_in_use().water_gap_max_min.inferred_from
    _twice(Said(topic="hills", way="more"), first=5)
    assert profile_in_use().grade.inferred_from[0].leaning == 0.44
    assert len(undo_inferred()) == 2 and profile_in_use() == load_profile()
    assert undo_inferred() == []
    with pytest.raises(ProfileError, match="nothing is inferred about 'legality'"):
        undo_inferred("legality")

    assert take_back("p0") == (1, []) and take_back("p0") == (0, [])
    assert [r.plan for r in load_remarks().remarks] == ["p1", "p5", "p6"]
    assert (standing_dir() / "profile.yaml").read_bytes() == before
    # An id is not used again, or what was undone would silence it.
    assert add_remark(_run(9, Said(topic="hills", way="more"))).id == 5


#: Files no build wrote: a wrong shape, not YAML, not text, a date that does not exist, a value of
#: the wrong type, and one the reader itself cannot get through.
DAMAGE = [
    b"version: 1\nremarks: [{plan: x}]\n",
    b"- a list\n",
    b"a: [",
    b"\xff\xfe\x00",
    b"remarks: [{plan: x, line: a, length_m: 1, ran_on: 2026-13-99, said_on: 2026-01-01}]\n",
    b"remarks: [{plan: x, line: a, length_m: long, ran_on: 5, said_on: [1]}]\n",
    b"{[a]: 1}\n",
    b"version: [1]\n",
    b"remarks: 0001-01-01 00:00:00 +05:00\n",
    b"[" * 600,
]


@pytest.mark.parametrize("damage", DAMAGE, ids=range(len(DAMAGE)))
def test_a_damaged_file_is_set_aside_and_said_and_stops_nothing(
    damage: bytes, plan_file: Path
) -> None:
    path = standing_dir() / "remarks.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(damage)
    assert profile_in_use() == load_defaults()
    aside = path.with_name("remarks.yaml.damaged1")
    assert aside.read_bytes() == damage and not path.exists()
    said = load_standing().unread
    assert len(said) == 1 and str(aside) in said[0] and "not counted" in said[0]
    assert "not counted" in _longrun("profile", "show")
    # What is said next is kept, and a second damaged file does not replace the first.
    _longrun("feedback", str(plan_file), "--hills", "fewer")
    assert len(load_remarks().remarks) == 1
    path.write_bytes(damage)
    assert len(load_standing().unread) == 2
    aside.unlink()


@pytest.mark.parametrize("damage", DAMAGE, ids=range(len(DAMAGE)))
def test_no_surface_fails_for_a_damaged_file(
    damage: bytes, plan_file: Path, tool: Any, web: Any
) -> None:
    """Whichever of them is the first to meet it."""
    path = standing_dir() / "remarks.yaml"
    stored = str(plan_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    for first in (
        lambda: _longrun("profile", "undo"),
        lambda: _longrun("feedback", stored),
        lambda: _longrun("feedback", stored, "--undo"),
        lambda: tool("profile")["name"],
        lambda: tool("feedback", plan_path=stored)["checked"] or pytest.fail("feedback"),
        lambda: tool("undo_inferred", confirmed=True)["checked"] or pytest.fail("undo"),
        lambda: web.get("/api/profile").raise_for_status(),
        lambda: web.get("/api/plans/mine/feedback").raise_for_status(),
        lambda: web.delete("/api/plans/mine/feedback").raise_for_status(),
        lambda: web.delete("/api/profile/inferred").raise_for_status(),
    ):
        path.write_bytes(damage)
        first()
        assert not path.exists()


def test_every_surface_answers_a_later_build_s_file_in_words(
    plan_file: Path, tool: Any, web: Any
) -> None:
    """Reading goes on without it. What would have to rewrite it is refused, with the reason."""
    path = standing_dir() / "remarks.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    later = "version: 2\nremarks: something new\n"
    path.write_text(later, encoding="utf-8")
    stored, why = str(plan_file), "is version 2; this build reads 1"

    assert why in _longrun("profile", "show") and why in _longrun("feedback", stored)
    for refused in (("profile", "undo"), ("feedback", stored, "--undo")):
        assert why in _longrun(*refused, code=2)

    assert "grade" in str(tool("profile")) and tool("feedback", plan_path=stored)["checked"]
    for told in (
        tool("undo_inferred", confirmed=True),
        tool("feedback", plan_path=stored, said={"hills": "fewer"}, confirmed=True),
    ):
        assert told["checked"] is False and why in told["reason"]

    assert web.get("/api/profile").status_code == 200
    assert why in web.get("/api/plans/mine/feedback").json()["unread"][0]
    for answer in (
        web.delete("/api/plans/mine/feedback"),
        web.delete("/api/profile/inferred"),
        web.post("/api/plans/mine/feedback", json={"took": "0:12"}),
    ):
        assert answer.status_code == 422 and why in answer.json()["detail"]
    assert path.read_text(encoding="utf-8") == later


def test_a_later_build_s_file_is_left_alone(plan_file: Path) -> None:
    path = standing_dir() / "remarks.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("version: 2\nremarks: something new\n", encoding="utf-8")
    assert profile_in_use() == load_defaults()
    assert "is version 2; this build reads 1" in load_standing().unread[0]
    out = _longrun("feedback", str(plan_file), "--hills", "fewer", code=2)
    assert "is version 2" in out
    assert path.read_text(encoding="utf-8").startswith("version: 2")


def test_three_processes_at_once_lose_nothing(tmp_path: Path) -> None:
    """Each a process of its own, which is what the API and a shell are."""
    script = (
        "import sys; from datetime import date; from pathlib import Path\n"
        "from longrun.core.preferences.remarks import Remark, add_remark\n"
        "from longrun.core.preferences.standing import add_note\n"
        "where = Path(sys.argv[1])\n"
        "for n in range(8):\n"
        "    day = date(2026, 9, 1 + n)\n"
        "    add_remark(Remark(plan=sys.argv[2], line='a', length_m=1, ran_on=day, said_on=day),"
        " where)\n"
        "    add_note('dog', directory=where, way_id=n)\n"
    )
    running = [
        subprocess.Popen([sys.executable, "-c", script, str(tmp_path), name]) for name in "abc"
    ]
    assert [each.wait(timeout=60) for each in running] == [0, 0, 0]
    kept = load_remarks(tmp_path)
    assert kept.last_id == 24 and len({each.id for each in kept.remarks}) == 24
    assert len({note.id for note in load_notes(tmp_path)}) == 24
    assert not list(tmp_path.glob("*.tmp"))


def test_a_run_s_own_word_is_not_credited_to_remarks() -> None:
    made, _ = _infer(
        *(
            _run(
                n,
                Said(topic="hills", way="fewer"),
                Said(topic="water", way="sooner"),
                Said(topic="sun", way="shade", temp_c=30, start_m=0, end_m=5000),
                Said(topic="sun", way="sun", temp_c=5, start_m=5000, end_m=10_000),
            )
            for n in range(3)
        )
    )
    now = apply_overrides(made, {"water_gap_max_min": 60})
    assert now.water_gap_max_min.inferred_from == () and now.grade == made.grade
    sun = made.sun.value.model_dump()
    now = apply_overrides(made, {"sun": {**sun, "hot": -1.0}})
    assert [each.part for each in now.sun.inferred_from] == ["cool"]
    assert len(inferred_lines(now)) == len(inferred_lines(made)) - 1
    # Naming the value the profile already holds is naming it.
    now, _ = apply_each_override(made, {"grade.hills": 0.0, "sun.cool": 0})
    assert now.grade.inferred_from == ()
    assert [each.part for each in now.sun.inferred_from] == ["hot"]


# --- an account read against a plan ---------------------------------------------------


@pytest.fixture
def plan(plan_file: Path) -> Plan:
    """The stored plan, warm on its first half and cool after it."""
    made = Plan.model_validate_json(plan_file.read_text(encoding="utf-8"))
    half = len(made.segments) // 2
    weather = ScorerResult(
        name="microclimate",
        measurements=[
            SegmentMeasurement(segment_id=s.id, values={"temp_c": 30.0 if n < half else 10.0})
            for n, s in enumerate(made.segments)
        ],
    )
    results = [r for r in made.results if r.name != "microclimate"]
    made = made.model_copy(update={"results": [*results, weather]})
    plan_file.write_text(made.model_dump_json(), encoding="utf-8")
    return made


TODAY = date(2026, 9, 1)


def test_sun_takes_the_plan_s_temperature_on_that_stretch(plan: Plan) -> None:
    warm = read(plan, Account(said={"sun": "shade"}, km="0-0.5"), today=TODAY)
    cool = read(plan, Account(said={"sun": "sun"}, km="1.5-2"), today=TODAY)
    given = read(plan, Account(said={"sun": "sun"}, km="1.5-2", temp_c=25), today=TODAY)
    assert [h.remark.said[0].temp_c for h in (warm, cool, given)] == [30.0, 10.0, 25.0]
    assert warm.remark.ran_on == plan.request.date
    assert 10 < (temperature(plan) or 0) < 30


@pytest.mark.parametrize(
    ("account", "said"),
    [
        (Account(), "nothing was said"),
        (Account(words="  "), "nothing was said"),
        (Account(said={"legality": "less"}), "nothing to say about 'legality'"),
        (Account(said={"hills": "none"}), "fewer or more"),
        (Account(said={"hills": "fewer"}, km="1-90"), "not a stretch"),
        (Account(said={"hills": "fewer"}, km="nan-2"), "could not read the stretch"),
        (Account(said={"hills": "fewer"}, km="2-1"), "not a stretch"),
        (Account(said={"sun": "sun"}, temp_c=float("nan")), "temperature"),
        (Account(said={"sun": "sun"}, temp_c=1e308), "temperature"),
        (Account(said={"hills": "fewer"}, ran_on=date(2026, 9, 2)), "sooner"),
        (Account(took="0:12", finished="09:00"), "give one of"),
        (Account(started="09:00"), "goes with a finish"),
        (Account(took="fast"), "H:MM"),
        (Account(took="4:00"), "too far from"),
        # Half of it typed as the whole, and a slip: the plan gives about 13 minutes.
        (Account(took="0:07"), "a recording of the run shows it"),
        (Account(took="0:21"), "a recording of the run shows it"),
        (Account(finished="25:00"), "HH:MM"),
        (Account(recording=("run.gpx", b"<gpx/>")), "holds no recorded track"),
        (Account(recording=("run.gpx", b"not xml")), "could not read run.gpx"),
        (Account(recording=("notes.txt", b"hello")), "could not read notes.txt"),
        (Account(note="loose dog"), "say where"),
        (Account(note="loose dog", note_km=70), "km long"),
        (Account(note_km=1), "takes a note"),
        (
            Account(said=[{"topic": "hills", "way": w, "km": "0-1"} for w in ("more", "fewer")]),
            "said twice",
        ),
    ],
)
def test_what_cannot_be_so_is_refused_with_the_reason(
    plan: Plan, account: Account, said: str
) -> None:
    with pytest.raises(ProfileError, match=re.escape(said)):
        read(plan, account, today=TODAY)


def test_a_finish_time_is_read_from_the_plan_s_start_or_the_runner_s(plan: Plan) -> None:
    planned = (plan.etas[-1] - plan.etas[0]).total_seconds()
    for account in (
        Account(took="0:15:00"),
        Account(finished=f"{plan.etas[0] + timedelta(minutes=15):%H:%M:%S}"),
        Account(finished="00:05", started="23:50"),
    ):
        took = read(plan, account, today=TODAY).remark.took
        assert took is not None and (took.took_s, took.predicted_s) == (900, round(planned))


def test_a_recording_gives_its_time_and_its_day(plan: Plan) -> None:
    run = _recorded(plan.route, 2.0)
    rows = "".join(
        f'<trkpt lat="{p.lat}" lon="{p.lon}"><time>{p.at:%Y-%m-%dT%H:%M:%SZ}</time></trkpt>'
        for p in run.points
    )
    head = '<gpx version="1.1" creator="t" xmlns="http://www.topografix.com/GPX/1/1">'
    data = f"{head}<trk><type>running</type><trkseg>{rows}</trkseg></trk></gpx>".encode()
    remark = read(plan, Account(recording=("run.gpx", data)), today=TODAY).remark
    assert remark.took is not None and remark.took.source == "recording"
    assert remark.took.took_s == pytest.approx((plan.route.length_m - 1000) / 2.0, rel=0.05)
    assert remark.ran_on == date(2026, 9, 1)
    # Where they ran is not kept: a time, a distance and a day are.
    assert '"lat"' not in remark.model_dump_json()


def test_a_fit_file_says_the_same_as_a_gpx(plan: Plan, monkeypatch: pytest.MonkeyPatch) -> None:
    """Through `feedback`. The frames are made up, as the FIT reader's own tests make them."""
    from tests.unit.test_history_readers import _Frame

    from longrun.core.pacing import history

    line = _line(2)
    plan = plan.model_copy(update={"route": line, "etas": pacing_model(line, MADE_AT).etas})
    run = _recorded(line, 2.0)
    semicircles = 2**31 / 180.0
    frames = [_Frame("sport", sport="running")] + [
        _Frame(
            "record",
            timestamp=p.at,
            position_lat=round(p.lat * semicircles),
            position_long=round(p.lon * semicircles),
            distance=p.cum_dist_m,
        )
        for p in run.points
    ]

    class _Reader:
        def __init__(self, *_: Any, **__: Any) -> None: ...
        def __enter__(self) -> list[_Frame]:
            return frames

        def __exit__(self, *_: Any) -> None: ...

    monkeypatch.setattr(history, "_fit_reader", lambda: _Reader)
    remark = read(plan, Account(recording=("run.fit", b"frames are faked")), today=TODAY).remark
    assert remark.took is not None and remark.took.source == "recording"
    assert remark.took.took_s == pytest.approx((plan.route.length_m - 1000) / 2.0, rel=0.05)


# --- the surfaces ---------------------------------------------------------------------


def _longrun(*args: str, code: int = 0, input: str | None = None) -> str:
    result = runner.invoke(app, list(args), input=input)
    assert result.exit_code == code, result.output
    return result.output


@pytest.fixture
def tool() -> Callable[..., Any]:
    pytest.importorskip("mcp.server.mcpserver", reason="the `tools` extra is not installed")
    from longrun.tools.server import build_server

    tools = {t.name: t.fn for t in build_server()._tool_manager.list_tools()}
    return lambda name, **given: tools[name](**given)


@pytest.fixture
def web(plan: Plan, plan_file: Path) -> Any:
    pytest.importorskip("fastapi", reason="the `api` extra is not installed")
    from fastapi.testclient import TestClient

    from longrun.api.app import create_app
    from longrun.jobs.runner import JobRunner, JobStore

    home = plan_file.parent / "plans" / "mine"
    home.mkdir(parents=True)
    (home / "plan.json").write_text(plan.model_dump_json(), encoding="utf-8")
    jobs = JobRunner(JobStore(plan_file.parent / "jobs"))
    with TestClient(create_app(jobs, plans_dir=home.parent)) as client:
        yield client


@pytest.fixture
def proposes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A configured model that reads one change out of any words."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    update = ProposedUpdate(axis="grade", value={"hills": -0.5}, because="too many hills")
    monkeypatch.setattr(profile_updates, "propose", lambda *_, **__: update)


AGAIN = ("--ran-on", "2026-03-16")


def test_the_command_keeps_it_shows_it_and_takes_it_back(plan: Plan, plan_file: Path) -> None:
    path = str(plan_file)
    assert "nothing said about this plan" in _longrun("feedback", path)
    tried = _longrun("feedback", path, "--hills", "fewer", "--km", "0-1", "--dry-run")
    assert "not counted: hills: noted from one run; it counts once a second run" in tried
    assert "nothing was saved" in tried and not (standing_dir() / "remarks.yaml").exists()

    out = _longrun("feedback", path, "--hills", "fewer", "--took", "0:12",
                   "--note", "loose dog", "--note-km", "0.4", "--say", "hot")  # fmt: skip
    assert "pace: noted from one run" in out and "no model is configured" in out
    assert "n1: loose dog" in out and [n.note for n in load_notes()] == ["loose dog"]
    assert "place note n1: loose dog" in _longrun("feedback", path)
    shown = _longrun("profile", "show")
    assert "hills: noted from one run; it counts once a second run says the same" in shown

    out = _longrun("feedback", path, "--hills", "fewer", "--took", "0:12", *AGAIN)
    assert "hills: fewer hills, at 44% strength: inferred from 2 runs" in out
    assert "slower: inferred from 2 runs" in out or "faster: inferred from 2 runs" in out
    shown = _longrun("profile", "show")
    assert "hills 0 (default" in shown and "inferred from 2 runs: fewer hills on" in shown
    assert "remarks after runs: 2" in shown

    assert "undone: hills" in _longrun("profile", "undo", "grade")
    assert "undone: pace" in _longrun("profile", "undo")
    assert "nothing was inferred" in _longrun("profile", "undo")
    out = _longrun("feedback", path, "--undo")
    assert "deleted 2" in out and "the place note n1" in out and load_notes() == []
    assert "error: hills takes" in _longrun("feedback", path, "--hills", "no", code=2)
    assert "error: could not read" in _longrun(
        "feedback", path, "--recording", "nowhere.fit", code=2
    )


def test_a_note_written_since_under_the_same_number_is_not_deleted(
    plan: Plan, plan_file: Path
) -> None:
    _longrun("feedback", str(plan_file), "--note", "loose dog", "--note-km", "0.4")
    remove_note("n1")
    add_note("flooded", way_id=7)
    assert "place note" not in _longrun("feedback", str(plan_file), "--undo")
    assert [(n.id, n.note) for n in load_notes()] == [("n1", "flooded")]


def test_a_second_account_of_one_day_is_one_run_and_says_so(plan: Plan, plan_file: Path) -> None:
    _longrun("feedback", str(plan_file), "--hills", "fewer")
    out = _longrun("feedback", str(plan_file), "--hills", "fewer")
    assert "the run on 2026-03-15: added to what you said of that day before, as one run" in out
    assert "delete this and give its own" in out and "noted from one run" in out
    out = _longrun("feedback", str(plan_file), "--hills", "fewer", *AGAIN)
    assert "inferred from 2 runs" in out and "added to what you said" not in out


def test_a_time_from_before_the_history_says_why_it_does_not_count(
    plan: Plan, plan_file: Path
) -> None:
    held = PreferenceEntry(
        value=PacingCurves(provenance="history", longest_effort_m=20_000),
        provenance=Provenance.INFERRED,
        updated=date(2026, 3, 20),
    )
    save_entry("pacing", held)
    out = _longrun("feedback", str(plan_file), "--took", "0:12")
    assert "the run on 2026-03-15 is from before your history was last read, on 2026-03-20" in out


def test_the_day_a_plan_was_replaced_is_the_day_it_was_where_the_run_is(
    plan: Plan, plan_file: Path
) -> None:
    """Run at five in Tokyo and refreshed at six for the next day: the day before, in UTC."""
    from longrun.core.preferences.feedback import plan_as_run

    points = [p.model_copy(update={"lat": 35.68, "lon": 139.69}) for p in plan.route.points]
    ran = plan.model_copy(
        update={
            "request": plan.request.model_copy(update={"utc_offset_hours": None}),
            "route": plan.route.model_copy(update={"points": points}),
        }
    )
    day = ran.request.date
    then = ran.request.model_copy(update={"date": day + timedelta(days=1)})
    plan_file.write_text(ran.model_dump_json(), encoding="utf-8")
    store_plan(ran.model_copy(update={"request": then}), plan_file)
    newest = max((plan_file.with_suffix(".versions")).glob("*.json"))
    six = datetime(day.year, day.month, day.day, 6, tzinfo=timezone(timedelta(hours=9)))
    os.utime(newest, (six.timestamp(), six.timestamp()))
    assert plan_as_run(plan_file, day) == ran


def test_what_was_said_is_about_the_plan_as_it_was_run(plan: Plan, plan_file: Path) -> None:
    """A refresh for another day, or an edit after the run, leaves another plan in the file."""
    from longrun.core.preferences.feedback import plan_as_run

    def replaced_by(changed: Plan, on: datetime) -> None:
        store_plan(changed, plan_file)
        newest = max((plan_file.with_suffix(".versions")).glob("*.json"))
        os.utime(newest, (on.timestamp(), on.timestamp()))

    ran = plan.request.date
    cold = plan.model_copy(
        update={
            "request": plan.request.model_copy(update={"date": date(2026, 4, 1)}),
            "results": [r for r in plan.results if r.name != "microclimate"],
        }
    )
    # Refreshed for April on the evening of the run.
    replaced_by(cold, datetime(2026, 3, 15, 20, tzinfo=UTC))
    assert plan_as_run(plan_file, ran) == plan
    assert plan_as_run(plan_file, None) == cold
    out = _longrun("feedback", str(plan_file), "--sun", "shade", "--km", "0-0.5", "--ran-on",
                   str(ran))  # fmt: skip
    assert "read against the plan as it stood on 2026-03-15" in out and "at 30 C" in out

    # Edited before a run on the same day: the run was on the edited line.
    short = Route(id="short", points=cold.route.points[: len(cold.route.points) // 2])
    edited = cold.model_copy(update={"route": short})
    replaced_by(edited, datetime(2026, 4, 1, 6, tzinfo=UTC))
    assert plan_as_run(plan_file, date(2026, 4, 1)) == edited
    assert plan_as_run(plan_file, ran) == plan
    assert "(the line has changed since)" in _longrun("feedback", str(plan_file))


def test_stating_an_entry_silences_the_remarks_about_it(plan: Plan, plan_file: Path) -> None:
    _longrun("feedback", str(plan_file), "--hills", "fewer")
    _longrun("feedback", str(plan_file), "--hills", "fewer", *AGAIN)
    _longrun("profile", "set", "grade.max_climb_pct", "8")
    assert profile_in_use().grade.inferred_from[0].leaning == -0.44, "another part of the entry"
    _longrun("profile", "set", "grade.hills", "0.3")
    assert profile_in_use().grade == load_profile().grade
    out = _longrun("feedback", str(plan_file), "--hills", "fewer")
    assert "not counted: hills: you set this yourself" in out


@pytest.mark.usefixtures("proposes")
def test_words_are_stated_only_on_a_yes_on_every_surface(
    plan: Plan, plan_file: Path, tool: Any, web: Any
) -> None:
    words = "too many hills"
    out = _longrun("feedback", str(plan_file), "--say", words, input="n\n")
    assert 'from "too many hills"' in out and "nothing changed" in out
    asked = tool("feedback", plan_path=str(plan_file), words=words, confirmed=True)
    assert asked["proposed"]["value"] == {"hills": -0.5} and asked["words"] is None
    told = web.post("/api/plans/mine/feedback", json={"words": words}).json()
    assert told["proposal"]["key"] == "grade" and "hills -0.5" in told["proposal"]["now"]
    assert load_profile() == load_defaults()

    _longrun("feedback", str(plan_file), "--say", words, "--yes")
    assert load_profile().grade.value.hills == -0.5


def test_the_tool_saves_only_when_the_runner_confirmed(
    plan: Plan, plan_file: Path, tool: Any
) -> None:
    given: dict[str, Any] = {"plan_path": str(plan_file), "said": {"stops": "fewer"}}
    asked = tool("feedback", **given)
    assert asked["saved"] is False and "noted from one run" in asked["not_counted"][0]
    assert load_remarks() == Remarks() and load_notes() == []
    assert tool("feedback", **given, confirmed=True)["saved"] is True
    assert tool("profile")["noted_from_remarks"] == asked["not_counted"]
    twice = tool("feedback", **given, ran_on=date(2026, 3, 16), confirmed=True)
    assert "stops: fewer stops, at 44% strength: inferred from 2 runs" in twice["infers"][0]

    before = tool("feedback", plan_path=str(plan_file))["said_before"]
    assert before == ["2026-03-15: fewer stops", "2026-03-16: fewer stops"]
    shown = tool("profile")
    assert shown["inferred_from_remarks"] == twice["infers"] and shown["noted_from_remarks"] == []
    assert shown["entries"]["stops_tolerance"]["value"] == 3.0
    assert tool("undo_inferred", what="stops")["undone"] == twice["infers"]
    assert profile_in_use().stops_tolerance.inferred_from
    assert tool("undo_inferred", confirmed=True)["saved"] is True
    assert profile_in_use() == load_defaults()

    refused = tool("feedback", plan_path=str(plan_file), said={"stops": "none"}, confirmed=True)
    assert refused["checked"] is False and "fewer or more" in refused["reason"]
    assert "no model" in tool("feedback", plan_path=str(plan_file), words="hot")["words"]


def test_the_page_s_endpoints_keep_it_undo_it_and_refuse_in_words(plan: Plan, web: Any) -> None:
    url = "/api/plans/mine/feedback"
    offered = web.get(url).json()
    assert {t["key"] for t in offered["topics"]} == set(TOPICS)
    assert offered["said"] == offered["unread"] == [] and offered["ran_on"] == "2026-03-15"

    said = [{"topic": "hills", "way": "fewer"}, {"topic": "toilets", "way": "sooner"}]
    note = {"note": "loose dog", "note_km": 0.4}
    told = web.post(url, json={"said": said, "took": "0:12", **note})
    assert told.status_code == 201
    body = told.json()
    assert body["changes"] == [] and len(body["unmoved"]) == 3 and body["proposal"] is None
    body = web.post(url, json={"said": said, "took": "0:12", "ran_on": "2026-03-16"}).json()
    assert len(body["changes"]) == 3 and body["unmoved"] == []
    assert body["profile"]["grade"]["inferred_from"][0]["runs"] == 2
    assert body["profile"]["grade"]["value"]["hills"] == 0
    assert web.get("/api/profile").json() == body["profile"]

    undone = web.delete("/api/profile/inferred", params={"what": "grade"}).json()
    assert len(undone["undone"]) == 1 and "inferred_from" not in undone["profile"]["grade"]
    assert web.delete("/api/profile/inferred", params={"what": "x"}).status_code == 422
    gone = web.delete(url).json()
    assert (gone["deleted"], gone["notes"]) == (2, ["n1"]) and load_notes() == []
    assert profile_in_use() == load_defaults()

    for wrong in (
        {"said": [{"topic": "hills", "way": "sideways"}]},
        {"said": [{"topic": "sun", "way": "sun", "temp_c": 1e300}]},
        {"sayed": []},
        {"took": "0:07"},
        {"recording": {"name": "r.gpx", "data": base64.b64encode(b"<gpx/>").decode()}},
        {},
    ):
        assert web.post(url, json=wrong).status_code == 422, wrong
    assert web.post("/api/plans/nobody/feedback", json={"took": "0:12"}).status_code == 404


def test_the_page_says_a_damaged_file_and_every_endpoint_still_answers(web: Any) -> None:
    path = standing_dir() / "remarks.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfe\x00")
    assert web.get("/api/profile").status_code == 200
    unread = web.get("/api/plans/mine/feedback").json()["unread"]
    assert len(unread) == 1 and "damaged1" in unread[0]
    assert web.delete("/api/plans/mine/feedback").json()["deleted"] == 0
    assert web.delete("/api/profile/inferred").status_code == 200


def test_the_page_s_stretch_is_not_read_off_a_line_that_was_not_run(
    plan: Plan, plan_file: Path, web: Any
) -> None:
    stored = plan_file.parent / "plans" / "mine" / "plan.json"
    short = Route(id="short", points=plan.route.points[: len(plan.route.points) // 2])
    # Written today, so the old line is what stood on the day of the run.
    store_plan(plan.model_copy(update={"route": short}), stored)
    there = [{"topic": "hills", "way": "fewer", "km": "0-0.5"}]
    told = web.post("/api/plans/mine/feedback", json={"said": there})
    assert told.status_code == 422 and "the line has changed since" in told.json()["detail"]
    whole = web.post("/api/plans/mine/feedback", json={"said": [{"topic": "hills", "way": "more"}]})
    assert whole.status_code == 201
    assert load_remarks().remarks[0].length_m == plan.route.length_m


def test_a_plan_made_after_a_remark_uses_it_and_says_so(
    plan: Plan, plan_file: Path, tmp_path: Path
) -> None:
    line = tmp_path / "line.gpx"
    gpx_write(plan.route, line)

    def made(name: str, *more: str) -> tuple[Plan, str]:
        out = tmp_path / name
        _longrun("repair", str(line), "--score-only", "--date", "2026-03-20", "--start", "07:00",
                 "--offline", "--fixtures", str(tmp_path / "none"), "--out", str(out),
                 *more)  # fmt: skip
        plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
        return plan, (out / "sheet.md").read_text(encoding="utf-8")

    first, sheet = made("first")
    assert "earlier runs" not in sheet
    _longrun("feedback", str(plan_file), "--hills", "fewer", "--took", "0:15")
    once, sheet = made("once")
    assert "earlier runs" not in sheet and _values(once.profile) == _values(first.profile)
    assert once.etas == first.etas
    _longrun("feedback", str(tmp_path / "first" / "plan.json"), "--hills", "fewer", "--ran-on",
             "2026-03-20", "--took", "0:15")  # fmt: skip

    after, sheet = made("after")
    assert "- hills: fewer hills, at 44% strength: inferred from 2 runs: fewer hills on" in sheet
    assert "What you said you like flags nothing and draws no line." in sheet
    assert "- pace" in sheet and "Your finish times moved the pace, and with it" in sheet
    assert after.etas[-1] > first.etas[-1]
    grade = [(r.name, r.flags) for r in after.results if r.name == "grade"]
    assert grade == [(r.name, r.flags) for r in first.results if r.name == "grade"]
    from longrun.core.export.sheet_html import render_html

    assert "inferred from 2 runs: fewer hills" in render_html(after)

    _, sheet = made("own", "--set", "grade.hills=-1")
    assert "hills: fewer" not in sheet and "- pace" in sheet
    alone, sheet = made("nobody", "--no-standing")
    assert "earlier runs" not in sheet and alone.profile == first.profile

    (standing_dir() / "remarks.yaml").write_text("- broken\n", encoding="utf-8")
    _, sheet = made("damaged")
    assert "what you said after earlier runs could not be read and is not counted" in sheet


def test_a_flag_that_follows_a_finish_time_says_where_the_pace_came_from(
    plan: Plan, plan_file: Path, tmp_path: Path
) -> None:
    """ADR 0095's one exception: a slower runner does arrive later."""
    from longrun.core.export.sheet_html import render_html

    line = tmp_path / "line.gpx"
    # A little short of the plan, so that it finishes well inside a minute of the clock.
    points = plan.route.points[: -max(1, len(plan.route.points) // 50)]
    gpx_write(Route(id="short", points=points), line)
    said = "The pace here came from your own finish times"

    def made(name: str, arrive_by: str) -> tuple[Plan, list[str], str]:
        out = tmp_path / name
        _longrun("repair", str(line), "--score-only", "--date", "2026-03-20", "--start", "07:00",
                 "--arrive-by", arrive_by, "--offline", "--fixtures", str(tmp_path / "none"),
                 "--out", str(out))  # fmt: skip
        plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
        late = [f.reason_code for r in plan.results for f in r.flags if f.scorer == NAME]
        return plan, late, (out / "sheet.md").read_text(encoding="utf-8")

    before, late, sheet = made("before", "09:00")
    limit = f"{before.etas[-1] + timedelta(minutes=1):%H:%M}"
    _, late, sheet = made("in-time", limit)
    assert late == [] and said not in sheet

    took = ("--took", "0:15")
    _longrun("feedback", str(plan_file), *took)
    assert made("once", limit)[1] == [], "one run moves nothing"
    _longrun("feedback", str(plan_file), *took, "--ran-on", "2026-03-16")
    after, late, sheet = made("after", limit)
    assert late == ["arrives_late"]
    flagged = sheet.split("## Flagged segments")[1].split("\n## ")[0]
    assert said in flagged and "time_constraints" in flagged.split(said)[1]
    assert said in render_html(after)
    assert "flags nothing" not in sheet, "nothing was said but how long it took"


def test_the_command_says_which_remark_can_raise_a_flag() -> None:
    told = " ".join((get_command(app).commands["feedback"].help or "").split())
    assert "What you liked never raises a flag. How long it took can" in told


# --- a remark is not a label ----------------------------------------------------------

LABEL_CODE = [
    *sorted((SRC / "core" / "labels").rglob("*.py")),
    *(SRC / "cli" / name for name in ("label.py", "tune.py")),
    *(SRC / "core" / "routing" / name for name in ("tuning.py", "history_evidence.py")),
]


@pytest.mark.parametrize("path", LABEL_CODE, ids=lambda p: p.name)
def test_nothing_that_handles_labels_reads_a_remark(path: Path) -> None:
    """ADR 0095: what a runner says after a run trains nothing and judges nothing."""
    text = path.read_text(encoding="utf-8")
    names = {
        name
        for node in ast.walk(ast.parse(text))
        for name in (
            [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else [node.module or "", *(alias.name for alias in node.names)]
            if isinstance(node, ast.ImportFrom)
            else []
        )
    }
    reads = [n for n in names if re.search(r"remarks|feedback|profile_in_use", n)]
    assert not reads and "remarks.yaml" not in text


def test_nothing_that_handles_remarks_reaches_a_label() -> None:
    for name in (
        "core/preferences/remarks.py",
        "core/preferences/feedback.py",
        "core/pacing/after.py",
        "cli/feedback.py",
    ):
        tree = ast.parse((SRC / name).read_text(encoding="utf-8"))
        modules = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        assert not [m for m in modules if "label" in m or "tun" in m], name


def test_feedback_on_every_surface_leaves_the_ledger_the_evals_and_the_file_tune_reads_alone(
    plan: Plan, plan_file: Path, tool: Any, web: Any, tmp_path: Path, repo_root: Path
) -> None:
    from longrun.core.labels.ledger import labels_dir_from_env

    ledger = labels_dir_from_env()
    assert tmp_path in ledger.parents and not ledger.exists()
    evals = {p: p.stat().st_mtime_ns for p in (repo_root / "tests" / "eval").rglob("*")}
    _longrun("feedback", str(plan_file), "--hills", "fewer")
    tool("feedback", plan_path=str(plan_file), said={"surface": "dirt"}, confirmed=True)
    web.post("/api/plans/mine/feedback", json={"said": [{"topic": "detours", "way": "more"}]})
    assert not ledger.exists()
    assert {p: p.stat().st_mtime_ns for p in evals} == evals
    # `tune` costs pairs with this profile, which the remarks above did not touch.
    assert load_profile() == load_defaults() != profile_in_use()
    kept = json.loads(load_remarks().model_dump_json())["remarks"]
    assert len(kept) == 3 and not any("by" in each or "labeler" in each for each in kept)
