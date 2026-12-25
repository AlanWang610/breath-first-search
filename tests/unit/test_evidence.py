"""A line is never taken for one nobody could check (ADR 0090, 2026-12-25)."""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_loop import START, StubRouter, _ctx, _on_the_street, _request, _route

from longrun.agent import loop
from longrun.agent.loop import plan_route
from longrun.core.geo.segments import segment_route
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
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
from longrun.core.scorers.evidence import READING, unanswered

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


def _pair(was: ScorerResult, now: ScorerResult, segments: list[Segment] | None = None) -> list[str]:
    on = segments or segment_route(_route(), max_len_m=1000.0)
    return unanswered([was], on, [now], on)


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

    assert _pair(was, unread(2)) == []
    # All it gained could be on the ground nobody read.
    assert _pair(was, unread(10)) == ["segment_hostility"]


def test_one_feed_of_several_that_fails_is_noticed_when_its_notices_are_gone() -> None:
    segments = segment_route(_route(), max_len_m=1000.0)
    was = _answer("closures", segments, {"s00001", "s00002"})
    was.coverage = [_entry("closures", jurisdiction="Phoenix")]
    now = _answer("closures", segments, {"s00001"})
    now.coverage = [
        _entry("closures", jurisdiction="Phoenix", reason="tier 3 city: ReadError"),
        _entry("closures", checked=False, jurisdiction="Mesa", reason="no adapter"),
    ]
    assert _pair(was, now) == ["closures"]
    # Ground the first line never crossed was not answered for it either.
    now.coverage = [_entry("closures", jurisdiction="Phoenix"), now.coverage[1]]
    assert _pair(was, now) == []


def test_a_map_with_no_tag_for_a_street_has_answered() -> None:
    """Two streets in five say nothing of their surface, and one lamp in a hundred is mapped."""
    segments = segment_route(_route(), max_len_m=1000.0)
    was = _answer("closures", segments, set()).model_copy(update={"name": "lighting"})
    rows = [
        m.model_copy(update={"values": {"lit": None}, "confidence": 0.4}) for m in was.measurements
    ]
    assert _pair(was, was.model_copy(update={"measurements": rows})) == []


def test_an_hour_with_no_forecast_is_not_the_coolest_hour() -> None:
    """The sweep reads nothing past the end of the forecast, and nothing ranked below 20 C."""
    from datetime import timedelta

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
