"""A line is never taken for one nobody could check (ADR 0090, 2026-12-25)."""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from tests.unit.test_loop import START, StubRouter, _ctx, _on_the_street, _request, _route

from longrun.agent import loop
from longrun.agent.loop import plan_route
from longrun.core.geo.segments import segment_route
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.features import Attempt, JurisdictionAnswer, render_attempts
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.plan.pipeline import ScoredRoute
from longrun.core.plan.start_time import candidate_rows, choose_start
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.scorers.evidence import ALL_ALONG, unanswered
from longrun.core.scorers.kept import READING

SCORERS = {
    "legality": Tier.SAFETY,
    "segment_hostility": Tier.SAFETY,
    "heat_stress": Tier.PHYSIOLOGICAL,
    "closures": Tier.SAFETY,
}


def _entry(name: str, *, checked: bool = True, **said: Any) -> CoverageEntry:
    return CoverageEntry(source=name, kind=name, checked=checked, **said)


def _answer(name: str, segments: list[Segment], hard: set[str]) -> ScorerResult:
    key = READING.get(name, "seen")
    return ScorerResult(
        name=name,
        measurements=[SegmentMeasurement(segment_id=s.id, values={key: 1}) for s in segments]
        + [SegmentMeasurement(segment_id=ROUTE_SUMMARY_ID, values={"peak": 1})],
        flags=[
            Flag(
                scorer=name,
                segment_id=each,
                kind=FlagKind.HARD,
                tier=SCORERS[name],
                severity=1.0,
                reason_code="bad",
            )
            for each in sorted(hard)
        ],
        coverage=[_entry(name)],
    )


#: The ways a scorer has of giving no answer that a plan has shown.
SILENCES = ("absent", "empty", "unchecked", "no confidence", "no reading", "zeros")


def _silenced(how: str, name: str, segments: list[Segment]) -> list[ScorerResult]:
    if how == "absent":
        return []
    full = _answer(name, segments, set())
    down = [_entry(name, checked=False, reason="no answer")]
    rows = full.measurements
    if how == "empty":
        return [ScorerResult(name=name)]
    if how == "unchecked":
        return [ScorerResult(name=name, coverage=down)]
    if how == "zeros":
        return [ScorerResult(name=name, measurements=rows, coverage=down)]
    # As Phoenix had it: a provider answered, for another week, and is down as checked.
    blank = {READING.get(name, "seen"): None}
    rows = [
        m
        if m.segment_id == ROUTE_SUMMARY_ID
        else m.model_copy(
            update={"values": blank, "confidence": 0.0 if how == "no confidence" else 0.3}
        )
        for m in rows
    ]
    return [ScorerResult(name=name, measurements=rows, coverage=[*full.coverage, *down])]


@pytest.mark.parametrize("seed", range(60))
def test_no_hard_flag_goes_unless_its_scorer_answered_for_the_new_line(
    seed: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any scorers silent on any candidate, each in any way it can be."""
    rng = random.Random(seed)
    quiet = {name: rng.choice(SILENCES) for name in SCORERS if rng.random() < 0.3}
    if "closures" in quiet and quiet["closures"] == "no reading":
        quiet["closures"] = "empty"  # it has no one reading to be without
    standing = {name for name in SCORERS if rng.random() < 0.8}
    asked: list[Route] = []

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=1000.0)
        first = not asked
        asked.append(route)
        results: list[ScorerResult] = []
        for name in SCORERS:
            if first and name not in standing:
                results += [ScorerResult(name=name, coverage=[_entry(name, checked=False)])]
            elif not first and name in quiet:
                results += _silenced(quiet[name], name, segments)
            else:
                bad = {s.id for s in segments if _on_the_street(route, s) and rng.random() < 0.7}
                results.append(_answer(name, segments, bad))
        return ScoredRoute(
            route=route,
            segments=segments,
            results=results,
            etas=[START] * len(route.points),
            coverage=CoverageManifest(),
        )

    monkeypatch.setattr(loop, "score_once", fake)
    line = _route()
    outcome = plan_route(
        _request(), _ctx(tmp_path), start_at=START, route=line, router=StubRouter(), max_rounds=1
    )

    assert outcome.plan is not None and len(asked) > 1
    lost = standing & set(quiet)
    notes = " ".join(outcome.plan.manifest.degradation)
    if lost:
        assert outcome.plan.route == line
    else:
        assert "could not be checked" not in notes


def test_a_way_round_that_could_not_be_checked_is_said_on_the_sheet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Phoenix at noon in July: 693 hard heat flags, and a detour with no weather at all."""
    from longrun.core.export.sheet_md import render_markdown

    def fake(route: Route, request: Any, ctx: Any, **kwargs: Any) -> ScoredRoute:
        segments = segment_route(route, max_len_m=1000.0)
        hot = {s.id for s in segments if _on_the_street(route, s)}
        known = len(hot) == len(segments)
        heat = [_answer("heat_stress", segments, hot)]
        return ScoredRoute(
            route=route,
            segments=segments,
            results=heat if known else _silenced("no confidence", "heat_stress", segments),
            etas=[START] * len(route.points),
            coverage=CoverageManifest(),
        )

    monkeypatch.setattr(loop, "score_once", fake)
    line = _route()
    plan = plan_route(
        _request(), _ctx(tmp_path), start_at=START, route=line, router=StubRouter()
    ).plan
    assert plan is not None and plan.route == line
    assert len(plan.results[0].flags) == len(plan.segments)
    note = next(n for n in plan.manifest.degradation if "could not be checked" in n)
    assert "a way round km" in note and "heat_stress" in note and note in render_markdown(plan)


def _pair(was: ScorerResult, now: ScorerResult, *, elsewhere: bool = False) -> list[str]:
    """One line scored twice, or with `elsewhere` two lines with no ground in common."""
    line = _route()
    moved = [p.model_copy(update={"lat": p.lat + 0.01 * elsewhere}) for p in line.points]
    on = segment_route(line, max_len_m=1000.0)
    return unanswered(
        Plan(line, on, [was]), Plan(line.model_copy(update={"points": moved}), on, [now])
    )


class Plan(NamedTuple):
    route: Route
    segments: list[Segment]
    results: list[ScorerResult]
    etas: list[datetime] = []


def test_one_street_nobody_could_read_does_not_cost_a_detour_that_clears_a_highway() -> None:
    segments = segment_route(_route(), max_len_m=1000.0)
    was = _answer("segment_hostility", segments, {s.id for s in segments[:10]})
    now = _answer("segment_hostility", segments, set())

    def unread(count: int) -> ScorerResult:
        rows = [
            m.model_copy(update={"values": {"lts": None}}) if i < count else m
            for i, m in enumerate(now.measurements)
        ]
        return now.model_copy(update={"measurements": rows})

    assert _pair(was, unread(2), elsewhere=True) == []
    # All it gained could be on the ground nobody read.
    assert _pair(was, unread(10), elsewhere=True) == ["segment_hostility"]
    # And on a street both lines take, what was known of it is known.
    assert _pair(was, unread(1)) == ["segment_hostility"]


def test_one_feed_of_several_that_fails_is_noticed() -> None:
    segments = segment_route(_route(), max_len_m=1000.0)
    was = _answer("closures", segments, {"s00001", "s00002"})
    was.coverage = [_asked(state=None, city=None)]
    now = _answer("closures", segments, {"s00001"})
    now.coverage = [
        _asked(state=None, city="ReadError"),
        _entry("closures", checked=False, jurisdiction="Mesa", reason="no adapter"),
    ]
    assert _pair(was, now) == ["closures"]
    # Its closure is gone, and ten notices from the other feed are no answer to that.
    soft = [f.model_copy(update={"kind": FlagKind.SOFT}) for f in was.flags * 10]
    assert _pair(was, now.model_copy(update={"flags": soft})) == ["closures"]
    # Ground the first line never crossed was not answered for it either.
    now.coverage = [was.coverage[0], now.coverage[1]]
    assert _pair(was, now) == []
    # And with no flag or measurement to its name, an all-clear is less of one without a feed.
    clear = [
        ScorerResult(name="closures", coverage=[_asked(state=None, city=how)])
        for how in (None, "ReadError")
    ]
    assert _pair(*clear) == ["closures"] and _pair(*reversed(clear)) == []


def _asked(**feeds: str | None) -> CoverageEntry:
    """Phoenix's closures from each feed named, which answered or failed as it says."""
    attempts = tuple(
        Attempt(
            adapter=name,
            tier=1 if name == "state" else 3,
            outcome="answered" if why is None else "failed",
            reason=why,
        )
        for name, why in feeds.items()
    )
    checked = None in feeds.values()
    return JurisdictionAnswer(
        jurisdiction="Phoenix",
        kind="closures",
        checked=checked,
        reason=render_attempts(attempts, checked=checked),
        attempts=attempts,
    ).coverage("closures")


@pytest.mark.parametrize(
    ("standing", "candidate"),
    [
        # `outage` stops asking a host that hangs, and says so in other words.
        (
            {"state": None, "city": "ReadTimeout: timed out"},
            {"state": None, "city": "ServiceDown: maps.phoenix.gov stopped answering"},
        ),
        # Less is missing than was, and the sentence about the rest is another sentence.
        (
            {"county": None, "state": "HTTP 503", "city": "ReadError"},
            {"county": None, "state": None, "city": "ReadError"},
        ),
        (
            {"county": None, "state": "HTTP 503", "town": "ReadError"},
            {"county": None, "state": "HTTP 503", "town": None},
        ),
    ],
    ids=["a hang in new words", "a and b, then b", "a and c, then a"],
)
def test_a_feed_that_was_silent_already_is_not_lost_for_being_silent_in_other_words(
    standing: dict[str, str | None], candidate: dict[str, str | None]
) -> None:
    """Every later way round was refused for it, whatever it would have kept the runner off."""
    segments = segment_route(_route(), max_len_m=1000.0)
    was = _answer("closures", segments, {"s00001"})
    was.coverage = [_asked(**standing)]
    now = _answer("closures", segments, set())
    now.coverage = [_asked(**candidate)]
    assert was.coverage[0].reason != now.coverage[0].reason
    assert _pair(was, now) == []
    # A feed that did answer is missed, whatever the others say.
    lost = next(name for name, why in standing.items() if why is None)
    others = {name: None for name in standing}
    now.coverage = [_asked(**(others | {lost: "HTTP 503"}))]
    assert _pair(was, now) == ["closures"]


def test_ground_left_beside_a_place_nobody_answers_for_is_not_a_source_lost() -> None:
    """A line that runs into Mexico, where NWS has no zone, and a way round further back that
    leaves one zone's ground: the same silence, at other kilometres."""
    segments = segment_route(_route(), max_len_m=1000.0)

    def heard(place: str, km: str, *zones: str) -> ScorerResult:
        result = _answer("closures", segments, set())
        result.coverage = [
            _entry("warnings", answered=("warnings@drawn", *zones), silent=(place,)),
            _entry("warnings", checked=False, silent=(place,), reason=f"{km}: no zone there"),
        ]
        return result

    was = heard("warnings@32.5,-117.0", "km 6.6-13.6", "warnings@CAZ043", "warnings@CAZ552")
    assert _pair(was, heard("warnings@32.5,-117.0", "km 6.8-13.8", "warnings@CAZ043")) == []
    # Somewhere else nobody answered for may be that zone's own ground.
    elsewhere = heard("warnings@32.7,-117.1", "km 2.0-13.8", "warnings@CAZ043")
    assert _pair(was, elsewhere) == ["closures"]


def test_what_was_kept_for_want_of_an_answer_is_no_answer() -> None:
    segments = segment_route(_route(), max_len_m=1000.0)
    was = _answer("closures", segments, {"s00001"})
    kept = was.model_copy(update={"carried_from": START, "not_renewed": "time ran out"})
    assert _pair(was, kept) == ["closures"]


@pytest.mark.parametrize("name", sorted(ALL_ALONG))
def test_a_longer_way_past_the_end_of_the_forecast_is_not_less_checked_for_its_length(
    name: str,
) -> None:
    """The hours stop at one hour for every line. 800 m more of a run whose end they do not
    reach was refused, whatever it went round (results/72, minor)."""

    def read(points: int, hours: float, *, start: datetime = START) -> Plan:
        line = _route(n=points)
        etas = [start + timedelta(seconds=30 * n) for n in range(points)]
        segments = segment_route(line, max_len_m=200.0)
        until = START + timedelta(hours=hours)
        rows = [
            SegmentMeasurement(segment_id=s.id, values={ALL_ALONG[name]: 1.0})
            for s in segments
            if etas[s.end_idx] <= until
        ]
        assert 0 < len(rows)
        return Plan(line, segments, [ScorerResult(name=name, measurements=rows)], etas)

    standing = read(600, 3.0)
    assert len(standing.results[0].measurements) < len(standing.segments)
    longer = read(700, 3.0)
    assert unanswered(standing, longer) == []
    # Read less far by the clock, or for less of a run that starts later, it is less checked.
    assert unanswered(standing, read(700, 2.5)) == [name]
    assert unanswered(standing, read(600, 3.0, start=START + timedelta(hours=1))) == [name]
    # And one whose end was read has something to lose.
    assert unanswered(read(300, 3.0), longer) == [name]


@pytest.mark.parametrize("name", sorted(ALL_ALONG))
@pytest.mark.parametrize("hours", [3.0, 4.9])
def test_the_end_of_the_forecast_excuses_nothing_before_it(name: str, hours: float) -> None:
    """Heat read to km 15 of 25, ten hard flags, and a way round them with no reading on any of
    its 5 km: taken, for the 10 km the standing line ran after the forecast (results/82)."""
    line = _route(n=600)
    etas = [START + timedelta(seconds=30 * n) for n in range(600)]
    segments = segment_route(line, max_len_m=200.0)
    until = START + timedelta(hours=hours)
    in_time = [s for s in segments if etas[s.end_idx] <= until]
    assert 40 < len(in_time) < len(segments)
    around = range(20, 400)
    off = [s for s in in_time if s.start_idx in around and s.end_idx in around]
    hot = {s.id for s in off[:10]}

    def plan(blank: set[str], hard: set[str], moved: float = 0.0) -> Plan:
        """`blank` is ground in time that has no reading, and the ground after it has none."""
        rows = [
            SegmentMeasurement(segment_id=s.id, values={ALL_ALONG[name]: 1.0})
            for s in in_time
            if s.id not in blank
        ]
        flags = [
            Flag(
                scorer=name,
                segment_id=each,
                kind=FlagKind.HARD,
                tier=Tier.PHYSIOLOGICAL,
                severity=1.0,
                reason_code="hot",
            )
            for each in sorted(hard)
        ]
        points = [
            p.model_copy(update={"lat": p.lat + moved * (n in around)})
            for n, p in enumerate(line.points)
        ]
        on = line.model_copy(update={"points": points})
        return Plan(on, segments, [ScorerResult(name=name, measurements=rows, flags=flags)], etas)

    standing = plan(set(), hot)
    assert unanswered(standing, plan(set(), set(), moved=0.01)) == []
    assert unanswered(standing, plan(hot, set(), moved=0.01)) == [name]
    # What was unread in time on the standing line is still no better read there.
    patchy = {s.id for s in off[20:30]}
    assert unanswered(plan(patchy, hot), plan(patchy, set(), moved=0.01)) == []


def test_a_map_with_no_tag_for_a_street_has_answered() -> None:
    """Two streets in five say nothing of their surface, and one lamp in a hundred is mapped."""
    segments = segment_route(_route(), max_len_m=1000.0)
    was = _answer("closures", segments, set()).model_copy(update={"name": "lighting"})
    rows = [
        m.model_copy(update={"values": {"lit": None}, "confidence": 0.4}) for m in was.measurements
    ]
    assert _pair(was, was.model_copy(update={"measurements": rows}), elsewhere=True) == []


@pytest.mark.parametrize("name", sorted(ALL_ALONG))
def test_a_forecast_or_a_shadow_that_stops_short_is_less_of_an_answer(name: str) -> None:
    """450 hard heat flags, and a way round read for 300 segments of 700 with none on them: more
    had gone than was newly unread, and the sheet would have shown a cool run."""
    segments = segment_route(_route(), max_len_m=1000.0)
    count = len(segments)
    tier = Tier.PHYSIOLOGICAL
    flags = [
        Flag(
            scorer=name,
            segment_id=s.id,
            kind=FlagKind.HARD,
            tier=tier,
            severity=1.0,
            reason_code="hot",
        )
        for s in segments
    ]
    rows = [SegmentMeasurement(segment_id=s.id, values={ALL_ALONG[name]: 1.0}) for s in segments]

    def read_to(end: int, flagged: int = 0) -> ScorerResult:
        return ScorerResult(name=name, measurements=rows[:end], flags=flags[:flagged])

    was = read_to(count, flagged=count)
    assert _pair(was, read_to(count), elsewhere=True) == []
    for end in (1, count // 2, count - 1):
        assert _pair(was, read_to(end), elsewhere=True) == [name]
    # The end of the forecast is the same for both, and the line that stands is no better read.
    assert _pair(read_to(count // 2, flagged=1), read_to(count // 2), elsewhere=True) == []


def test_ground_the_surface_model_does_not_cover_is_not_a_shadow_that_stopped_short() -> None:
    """Terrain ends somewhere on most maps, and a detour out there is longer than what it leaves:
    it was refused for shade that no line could have been given."""
    segments = segment_route(_route(), max_len_m=1000.0)

    def shade(off_the_model: int, cast: int | None = None) -> ScorerResult:
        rows = [
            SegmentMeasurement(
                segment_id=s.id,
                values={"shaded_fraction": 0.0},
                confidence=0.0 if i < off_the_model else 0.6,
            )
            for i, s in enumerate(segments)
        ]
        return ScorerResult(name="sun_exposure", measurements=rows[:cast])

    assert _pair(shade(2), shade(5), elsewhere=True) == []
    # Not cast for, because the time was going, is still less of an answer.
    assert _pair(shade(2), shade(2, cast=-1), elsewhere=True) == ["sun_exposure"]


def test_an_hour_with_no_forecast_is_not_the_coolest_hour() -> None:
    """The sweep reads nothing past the end of the forecast, and nothing ranked below 20 C."""
    from longrun.core.models.request import TimeConstraints
    from longrun.core.preferences.store import load_defaults

    def chosen(heat: dict[str, float | None]) -> Any:
        sweep = ScorerResult(
            name="start_time_optimizer",
            measurements=[
                SegmentMeasurement(
                    segment_id=f"start@{at}", values={"start": at, "peak_wbgt_c": wbgt}
                )
                for at, wbgt in heat.items()
            ],
        )
        choice = choose_start(
            candidate_rows(sweep),
            etas=[START, START + timedelta(hours=3)],
            profile=load_defaults(),
            constraints=TimeConstraints(),
        )
        return None if choice is None else f"{choice.start:%H:%M}"

    assert chosen({"07:30": 31.0, "18:00": 28.0, "20:00": None}) == "18:00"
    assert chosen({"07:30": None, "18:00": 28.0}) == "18:00"
    assert chosen({"07:30": None, "18:00": None}) == "07:30"
