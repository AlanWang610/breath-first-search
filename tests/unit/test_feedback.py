"""What a runner says after a run, and what it moves (scope 6.3, ADR 0095).

The arithmetic first, then each surface over one stored plan, then the line between a remark and
a label. `conftest` points the profile, and so the remarks beside it, at this test's own directory.
"""

from __future__ import annotations

import ast
import base64
import json
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_cli_edit import MADE_AT, plan_file
from typer.testing import CliRunner

from longrun.agent import profile_updates
from longrun.agent.profile_updates import ProposedUpdate
from longrun.cli.main import app
from longrun.core.geo.gpx import gpx_write, normalize
from longrun.core.models.geometry import Route
from longrun.core.models.measurement import ScorerResult, SegmentMeasurement
from longrun.core.models.plan import Plan
from longrun.core.models.profile import PreferenceEntry, PreferenceProfile, Provenance
from longrun.core.pacing.after import NotThisRun, time_on_line
from longrun.core.pacing.curves import PacingCurves
from longrun.core.pacing.history import Activity, TrackPoint
from longrun.core.pacing.model import pacing_model
from longrun.core.preferences.feedback import Account, read, temperature
from longrun.core.preferences.floors import DEFAULT_FLOORS, SafetyFloors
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
from longrun.core.preferences.standing import load_notes, standing_dir
from longrun.core.preferences.store import (
    ProfileError,
    apply_overrides,
    load_defaults,
    load_profile,
    save_entry,
    state_entry,
)

__all__ = ["plan_file"]

runner = CliRunner()
SRC = Path(__file__).resolve().parents[2] / "src" / "longrun"
FIRST = date(2026, 9, 1)


def _run(day: int, *said: Said, plan: str | None = None, took: Took | None = None) -> Remark:
    on = FIRST + timedelta(days=day)
    return Remark(plan=plan or f"p{day}", ran_on=on, said_on=on, said=said, took=took)


def _all(*remarks: Remark, **fields: Any) -> Remarks:
    numbered = tuple(r.model_copy(update={"id": n}) for n, r in enumerate(remarks, 1))
    return Remarks(last_id=len(numbered), remarks=numbered, **fields)


def _infer(
    *remarks: Remark,
    profile: PreferenceProfile | None = None,
    floors: SafetyFloors = DEFAULT_FLOORS,
) -> tuple[PreferenceProfile, dict[str, str]]:
    made = infer(profile or load_defaults(), _all(*remarks), floors)
    return made.profile, made.unmoved


def _hills(*ways: str) -> float:
    """What hills come to when each run, oldest first, said one word."""
    made, _ = _infer(*(_run(n, Said(topic="hills", way=way)) for n, way in enumerate(ways)))
    return made.grade.value.hills


# --- how far remarks go -----------------------------------------------------------


def test_one_remark_moves_little_and_agreeing_ones_approach_a_cap() -> None:
    cap = TOPICS["hills"].cap
    one, two, three = (_hills(*["fewer"] * n) for n in (1, 2, 3))
    assert one == -0.08
    assert 0 > one > two > three > -cap
    assert _hills(*["fewer"] * 60) == -cap
    assert _hills(*["more"] * 60) == cap


def test_opposite_remarks_cancel_and_the_newest_counts_most() -> None:
    assert _hills("more", "fewer") == _hills("fewer", "more") == 0.0
    assert _hills("more", "fewer", "fewer") < 0 < _hills("fewer", "fewer", "more", "more", "more")
    # The same three words, in the other order.
    assert _hills("fewer", "more", "more") > _hills("more", "more", "fewer")
    _, why = _infer(
        _run(0, Said(topic="hills", way="more")), _run(1, Said(topic="hills", way="fewer"))
    )
    assert "cancel" in why["hills"]


@pytest.mark.parametrize("way", ["up", "down"])
@pytest.mark.parametrize("topic", [t for t in TOPICS if t != "sun"])
def test_every_topic_moves_its_own_entry_by_no_more_than_its_cap(topic: str, way: str) -> None:
    about = TOPICS[topic]
    word = about.up if way == "up" else about.down
    base = load_defaults()
    made, _ = _infer(*(_run(n, Said(topic=topic, way=word)) for n in range(40)))
    for axis in PreferenceProfile.model_fields:
        if axis not in ("version", about.axis):
            assert getattr(made, axis) == getattr(base, axis)
    entry, held = getattr(made, about.axis), getattr(base, about.axis)
    if (topic, way) == ("darkness", "down"):
        assert entry == held
        return
    assert entry.provenance is Provenance.INFERRED and entry.inferred_from[0].runs == 40
    if topic == "surface":
        assert (entry.value, entry.weight) == (word, 0.2)
    elif topic == "darkness":
        assert entry.value is True
    else:
        now, was = entry.value, held.value
        if about.part:
            now, was = getattr(now, about.part), getattr(was, about.part)
        assert now - was == pytest.approx(about.cap if way == "up" else -about.cap)
        assert type(now) is type(was)


def test_a_stated_entry_is_never_moved() -> None:
    stated = state_entry(load_defaults(), "grade", {"max_climb_pct": 8}, on=FIRST)
    stated = state_entry(stated, "surface", "paved", on=FIRST)
    said = (Said(topic="hills", way="fewer"), Said(topic="surface", way="dirt"))
    made, why = _infer(*(_run(n, *said) for n in range(9)), profile=stated)
    assert made == stated
    assert "you set this yourself" in why["hills"] and "you set this yourself" in why["surface"]


def test_no_number_of_remarks_passes_a_safety_floor() -> None:
    busier = [_run(n, Said(topic="traffic", way="busier")) for n in range(40)]
    later = [_run(n, Said(topic="water", way="later")) for n in range(40)]
    assert _infer(*busier)[0].traffic_tolerance.value == 3
    raised = SafetyFloors(lts_hard=3, dry_gap_hard_min=95.0)
    made, why = _infer(*busier, *later, floors=raised)
    assert made.traffic_tolerance.value == 2 and "floor" in why["traffic"]
    assert made.water_gap_max_min.value == 95.0
    # Already looser than a floor raised since: not loosened further, and not hidden either.
    made, _ = _infer(*later, floors=SafetyFloors(dry_gap_hard_min=45.0))
    assert made.water_gap_max_min == load_defaults().water_gap_max_min


def test_a_level_waits_for_three_runs_that_agree() -> None:
    quieter = [_run(n, Said(topic="traffic", way="quieter")) for n in range(3)]
    made, why = _infer(*quieter[:2])
    assert made.traffic_tolerance.value == 2 and "three runs" in why["traffic"]
    made, why = _infer(*quieter)
    assert made.traffic_tolerance.value == 1 and not why


def test_sun_goes_to_the_weight_for_the_temperature_it_was_said_at() -> None:
    made, _ = _infer(
        _run(0, Said(topic="sun", way="shade", temp_c=30)),
        _run(1, Said(topic="sun", way="sun", temp_c=8)),
    )
    assert made.sun.value.hot == -0.08 and made.sun.value.cool == 0.08
    assert {each.part for each in made.sun.inferred_from} == {"hot", "cool"}
    made, why = _infer(_run(0, Said(topic="sun", way="shade")))
    assert made.sun == load_defaults().sun and "temperature" in why["sun"]


def test_a_run_counts_once_and_a_later_word_replaces_an_earlier_one() -> None:
    fewer = Said(topic="hills", way="fewer")
    once, _ = _infer(_run(0, fewer))
    twice, _ = _infer(_run(0, fewer), _run(0, fewer))
    assert once.grade.value == twice.grade.value and twice.grade.inferred_from[0].runs == 1
    changed, _ = _infer(_run(0, fewer), _run(0, Said(topic="hills", way="more")))
    assert changed.grade.value.hills == 0.08
    # Two stretches of one run that disagree say nothing about hills as such.
    early = Said(topic="hills", way="fewer", start_m=0, end_m=3000)
    late = Said(topic="hills", way="more", start_m=5000, end_m=9000)
    both, why = _infer(_run(0, early, late))
    assert both.grade.value.hills == 0.0 and "cancel" in why["hills"]


def test_remarks_start_from_what_a_history_found() -> None:
    history = PreferenceEntry(value="paved", weight=0.2, provenance=Provenance.INFERRED)
    ran = load_defaults().model_copy(update={"surface": history})
    dirt = [_run(n, Said(topic="surface", way="dirt")) for n in range(40)]
    made, _ = _infer(dirt[0], profile=ran)
    assert (made.surface.value, made.surface.weight) == ("paved", 0.15)
    made, _ = _infer(*dirt, profile=ran)
    # A whole history's word is as strong as every remark there can be: they come out even.
    assert made.surface.value == "mixed"


# --- how long it took ---------------------------------------------------------------


def _took(ratio: float, flat: float = PacingCurves().flat_speed_ms, km: float = 30.0) -> Took:
    return Took(took_s=10_000 * ratio, predicted_s=10_000, distance_m=km * 1000, plan_flat_ms=flat)


def test_a_slow_run_moves_the_curve_a_quarter_of_the_way() -> None:
    made, _ = _infer(_run(0, took=_took(1 / 0.9)))
    base = PacingCurves()
    assert made.pacing.value.flat_speed_ms / base.flat_speed_ms == pytest.approx(0.975, abs=1e-3)
    assert made.pacing.value.longest_effort_m == 30_000 and made.pacing.value.reported_runs == 1
    assert "2.5% slower: inferred from 1 run" in made.pacing.inferred_from[0].text
    fast, _ = _infer(*(_run(n, took=_took(0.5)) for n in range(40)))
    assert fast.pacing.value.flat_speed_ms == pytest.approx(base.flat_speed_ms * (1 + PACE_CAP))


def test_the_same_pace_means_the_same_under_a_curve_already_moved() -> None:
    """The second plan is paced by the moved curve, so its times are read against that one."""
    base = PacingCurves().flat_speed_ms
    slower = _infer(_run(0, took=_took(1 / 0.9)))[0].pacing.value.flat_speed_ms
    again = _took(1 / 0.9).model_copy(
        update={"plan_flat_ms": slower, "predicted_s": 10_000 * base / slower}
    )
    alike, _ = _infer(_run(0, took=_took(1 / 0.9)), _run(1, took=again))
    plain, _ = _infer(_run(0, took=_took(1 / 0.9)), _run(1, took=_took(1 / 0.9)))
    assert alike.pacing.value.flat_speed_ms == pytest.approx(plain.pacing.value.flat_speed_ms)


def test_a_history_read_since_the_run_has_that_run_already() -> None:
    curves = PacingCurves(provenance="history", longest_effort_m=20_000, flat_speed_ms=3.0)
    held = PreferenceEntry(value=curves, provenance=Provenance.INFERRED, updated=FIRST)
    ran = load_defaults().model_copy(update={"pacing": held})
    made, _ = _infer(_run(-1, took=_took(1.2, flat=3.0)), profile=ran)
    assert made.pacing == held
    made, _ = _infer(_run(1, took=_took(1.2, flat=3.0)), profile=ran)
    assert made.pacing.value.flat_speed_ms < 3.0
    assert made.pacing.value.longest_effort_m == 30_000


def test_the_sheet_says_the_curve_was_moved_and_by_how_many_runs() -> None:
    made, _ = _infer(_run(0, took=_took(1.0)))
    route = Route(id="r", points=normalize([(39.0, -94.0, None), (39.0, -93.9, None)]))
    said = " ".join(pacing_model(route, MADE_AT, curves=made.pacing.value).caveats)
    assert "1 earlier run(s) you reported" in said and "No recorded effort" not in said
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


def test_the_profile_file_is_never_written_and_undo_leaves_later_remarks_counting() -> None:
    save_entry(
        "stops_tolerance", state_entry(load_defaults(), "stops_tolerance", 2).stops_tolerance
    )
    before = (standing_dir() / "profile.yaml").read_bytes()
    add_remark(_run(0, Said(topic="hills", way="fewer"), Said(topic="water", way="sooner")))
    assert profile_in_use().grade.value.hills == -0.08
    assert load_profile().grade == load_defaults().grade

    assert ["hills" in line for line in undo_inferred("hills")] == [True]
    assert profile_in_use().grade == load_defaults().grade
    assert profile_in_use().water_gap_max_min.value == 85.0
    add_remark(_run(5, Said(topic="hills", way="more")))
    assert profile_in_use().grade.value.hills == 0.08
    assert len(undo_inferred()) == 2 and profile_in_use() == load_profile()
    assert undo_inferred() == []
    with pytest.raises(ProfileError, match="nothing is inferred about 'legality'"):
        undo_inferred("legality")

    assert take_back("p0") == 1 and take_back("p0") == 0
    assert [r.plan for r in load_remarks().remarks] == ["p5"]
    assert (standing_dir() / "profile.yaml").read_bytes() == before
    # An id is not used again, or what was undone would silence it.
    assert add_remark(_run(9, Said(topic="hills", way="more"))).id == 3


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("version: 2\n", "is version 2; this build reads 1"),
        ("version: 1\nremarks: [{plan: x}]\n", "Field required"),
        ("- a list\n", "mapping"),
    ],
)
def test_a_file_that_will_not_read_is_an_error_and_not_an_empty_one(text: str, said: str) -> None:
    path = standing_dir() / "remarks.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ProfileError, match=said):
        profile_in_use()


def test_a_run_s_own_word_is_not_credited_to_remarks() -> None:
    made, _ = _infer(
        _run(0, Said(topic="hills", way="fewer"), Said(topic="water", way="sooner")),
        _run(1, Said(topic="sun", way="shade", temp_c=30), Said(topic="sun", way="sun", temp_c=5)),
    )
    now = apply_overrides(made, {"water_gap_max_min": 60})
    assert now.water_gap_max_min.inferred_from == () and now.grade == made.grade
    sun = made.sun.value.model_dump()
    now = apply_overrides(made, {"sun": {**sun, "hot": -1.0}})
    assert [each.part for each in now.sun.inferred_from] == ["cool"]
    assert len(inferred_lines(now)) == len(inferred_lines(made)) - 1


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
        (Account(said={"sun": "sun"}, temp_c=float("nan")), "finite"),
        (Account(said={"hills": "fewer"}, ran_on=date(2026, 9, 2)), "sooner"),
        (Account(took="0:12", finished="09:00"), "give one of"),
        (Account(started="09:00"), "goes with a finish"),
        (Account(took="fast"), "H:MM"),
        (Account(took="4:00"), "too far from"),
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


def test_the_command_keeps_it_shows_it_and_takes_it_back(plan: Plan, plan_file: Path) -> None:
    path = str(plan_file)
    assert "nothing said about this plan" in _longrun("feedback", path)
    tried = _longrun("feedback", path, "--hills", "fewer", "--km", "0-1", "--dry-run")
    assert "hills -0.08, not 0: inferred from 1 run" in tried and "nothing was saved" in tried
    assert not (standing_dir() / "remarks.yaml").exists()

    out = _longrun("feedback", path, "--hills", "fewer", "--km", "0-1", "--took", "0:15",
                   "--note", "loose dog", "--note-km", "0.4", "--say", "hot")  # fmt: skip
    assert "pace" in out and "n1: loose dog" in out and "no model is configured" in out
    assert [n.note for n in load_notes()] == ["loose dog"]
    assert "fewer hills, km 0.0-1.0" in _longrun("feedback", path)

    shown = _longrun("profile", "show")
    assert "hills -0.08 (inferred 2026-03-15)" in shown
    assert "inferred from 1 run: fewer hills, km 0.0-1.0 on 2026-03-15" in shown
    assert "remarks after runs: 1" in shown

    assert "undone: hills" in _longrun("profile", "undo", "grade")
    assert "undone: pace" in _longrun("profile", "undo")
    assert "nothing was inferred" in _longrun("profile", "undo")
    assert "deleted 1" in _longrun("feedback", path, "--undo")
    assert "error: hills takes" in _longrun("feedback", path, "--hills", "no", code=2)
    assert "error: could not read" in _longrun(
        "feedback", path, "--recording", "nowhere.fit", code=2
    )


def test_stating_an_entry_silences_the_remarks_about_it(plan: Plan, plan_file: Path) -> None:
    _longrun("feedback", str(plan_file), "--hills", "fewer")
    out = _longrun("profile", "set", "grade.max_climb_pct", "8")
    # What it was, as plans had it; and what was inferred is not carried into what is stated.
    assert "hills -0.08 (inferred" in out
    assert load_profile().grade.value.hills == 0.0
    assert profile_in_use().grade == load_profile().grade
    out = _longrun("feedback", str(plan_file), "--hills", "fewer")
    assert "nothing moved for hills: you set this yourself" in out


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
    given: dict[str, Any] = {"plan_path": str(plan_file), "said": {"stops": "fewer"}, "km": "0-1"}
    asked = tool("feedback", **given)
    assert asked["saved"] is False and "stops 2.75 per km, not 3 per km" in asked["infers"][0]
    assert load_remarks() == Remarks() and load_notes() == []
    assert tool("feedback", **given, confirmed=True)["saved"] is True
    assert profile_in_use().stops_tolerance.value == 2.75

    before = tool("feedback", plan_path=str(plan_file))["said_before"]
    assert before == ["2026-03-15: fewer stops, km 0.0-1.0"]
    assert tool("profile")["inferred_from_remarks"] == asked["infers"]
    assert tool("undo_inferred", what="stops")["undone"] == asked["infers"]
    assert profile_in_use().stops_tolerance.value == 2.75
    assert tool("undo_inferred", confirmed=True)["saved"] is True
    assert profile_in_use() == load_defaults()

    refused = tool("feedback", plan_path=str(plan_file), said={"stops": "none"}, confirmed=True)
    assert refused["checked"] is False and "fewer or more" in refused["reason"]
    assert "no model" in tool("feedback", plan_path=str(plan_file), words="hot")["words"]


def test_the_page_s_endpoints_keep_it_undo_it_and_refuse_in_words(plan: Plan, web: Any) -> None:
    url = "/api/plans/mine/feedback"
    offered = web.get(url).json()
    assert {t["key"] for t in offered["topics"]} == set(TOPICS)
    assert offered["said"] == [] and offered["ran_on"] == "2026-03-15"

    said = [{"topic": "hills", "way": "fewer", "km": "0-1"}, {"topic": "toilets", "way": "sooner"}]
    told = web.post(url, json={"said": said, "took": "0:15"})
    assert told.status_code == 201
    body = told.json()
    assert len(body["changes"]) == 3 and body["proposal"] is None
    assert body["profile"]["grade"]["inferred_from"][0]["runs"] == 1
    assert web.get("/api/profile").json() == body["profile"]

    undone = web.delete("/api/profile/inferred", params={"what": "grade"}).json()
    assert len(undone["undone"]) == 1 and "inferred_from" not in undone["profile"]["grade"]
    assert web.delete("/api/profile/inferred", params={"what": "x"}).status_code == 422
    assert web.delete(url).json()["deleted"] == 1
    assert profile_in_use() == load_defaults()

    for wrong in (
        {"said": [{"topic": "hills", "way": "sideways"}]},
        {"sayed": []},
        {"recording": {"name": "r.gpx", "data": base64.b64encode(b"<gpx/>").decode()}},
        {},
    ):
        assert web.post(url, json=wrong).status_code == 422
    assert web.post("/api/plans/nobody/feedback", json={"took": "0:15"}).status_code == 404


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
    _longrun("feedback", str(tmp_path / "first" / "plan.json"), "--hills", "fewer", "--ran-on",
             "2026-03-20")  # fmt: skip

    after, sheet = made("after")
    assert after.profile.grade.value.hills == -0.13
    assert "- hills -0.13, not 0: inferred from 2 runs: fewer hills on 2026-03-20" in sheet
    assert "- pace" in sheet and after.etas[-1] > first.etas[-1]
    from longrun.core.export.sheet_html import render_html

    assert "inferred from 2 runs: fewer hills" in render_html(after)

    _, sheet = made("own", "--set", "grade.hills=-1")
    assert "inferred from 2 runs" not in sheet and "- pace" in sheet
    alone, sheet = made("nobody", "--no-standing")
    assert "earlier runs" not in sheet and alone.profile == first.profile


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
