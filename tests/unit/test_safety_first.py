"""A way that its safety rules out is not scored any further, and nothing else changes (ADR 0129).

At 80-100 km a scoring pass is what the clock has too few of. Hard safety flags are the first
thing two lines are compared by, so a way with more of them after the safety scorers is out
whatever the rest would say. These hold the two halves of that: the line, and what is said of
every stretch, are those of a plan that scored every way in full; and the rest is not run.
"""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_loop import START, _ctx, _request, _route

from longrun.agent import loop
from longrun.agent.loop import LoopOutcome, plan_route
from longrun.core.geo.segments import segment_route
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.plan import Alternative, Manifest
from longrun.core.models.request import PlanRequest
from longrun.core.plan.pipeline import ScoredRoute, score_late, score_once
from longrun.core.scorers import registry
from longrun.core.scorers.base import NOT_NEEDED, left_early, unavailable
from longrun.core.scorers.evidence import ALL_ALONG
from longrun.core.scorers.kept import READING
from longrun.core.verify.runner import gpx_verify

#: The scorers of the made-up lines: name, tier, and whether it looks first.
SCORERS = (
    ("segment_hostility", Tier.SAFETY, True),
    ("crossings", Tier.SAFETY, True),
    ("access_hours", Tier.SAFETY, False),
    ("sun_exposure", Tier.PHYSIOLOGICAL, False),
    ("scenery", Tier.COMFORT, False),
)

#: What each measures, so that every line is as well checked as the next.
READS = {**READING, **ALL_ALONG}


class Grid:
    """Up to three ways round, each by a street of its own."""

    name = "grid"

    def route(self, *a: Any, **k: Any) -> Route:
        return _route()

    def alternatives(self, gpx: Route, around: Any = None, k: int = 3, **kw: Any) -> list[Route]:
        from longrun.core.geo.gpx import normalize

        last = len(gpx.points) - 1
        return [
            Route(
                id=f"way-{n}",
                points=normalize(
                    [
                        (p.lat + (0.0005 * n if 0 < i < last else 0.0), p.lon, None)
                        for i, p in enumerate(gpx.points)
                    ]
                ),
            )
            for n in range(1, k + 1)
        ]

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        return track, [None] * len(track.points)


def _flags(seed: int, name: str, tier: Tier, route: Route, segment: Any) -> list[Flag]:
    """What this ground is flagged for, the same on whichever line runs it."""
    a, b = route.points[segment.start_idx], route.points[segment.end_idx]
    middle = route.points[(segment.start_idx + segment.end_idx) // 2]
    rng = random.Random(f"{seed}{name}{a.lon:.4f}{b.lon:.4f}{middle.lat:.5f}")
    if rng.random() > 0.35:
        return []
    return [
        Flag(
            scorer=name,
            segment_id=segment.id,
            kind=rng.choice((FlagKind.HARD, FlagKind.SOFT)),
            tier=tier,
            severity=rng.choice((0.3, 0.6, 0.9)),
            reason_code="made_up",
        )
    ]


def _city(seed: int, cuts: list[str], silent: str | None = None, *, nearest: bool = False) -> Any:
    """`silent` has no answer for a way round, or with `nearest` for the nearest one only."""

    def score(route: Route, request: Any, ctx: Any, *, enough: Any = None, **kw: Any) -> Any:
        segments = segment_route(route, max_len_m=2500.0)

        def scored(results: list[ScorerResult], *, cut: bool = False) -> ScoredRoute:
            return ScoredRoute(
                route=route,
                segments=segments,
                results=results,
                etas=[START] * len(route.points),
                coverage=CoverageManifest(),
                cut=cut,
            )

        def asked(name: str, tier: Tier) -> ScorerResult:
            off = max(p.lat for p in route.points) - min(p.lat for p in route.points)
            if name == silent and (0 < off < 0.0007 if nearest else off > 0):
                return unavailable(name, "no answer for this ground")
            return ScorerResult(
                name=name,
                flags=[f for s in segments for f in _flags(seed, name, tier, route, s)],
                measurements=[
                    SegmentMeasurement(segment_id=s.id, values={READS.get(name, "m"): 1.0})
                    for s in segments
                ],
                coverage=[CoverageEntry(source=name, kind=name, checked=True)],
            )

        results = [asked(name, tier) for name, tier, first in SCORERS if first]
        if enough is not None and enough(scored(results)):
            cuts.append(route.id)
            rest = [unavailable(name, NOT_NEEDED) for name, _, first in SCORERS if not first]
            return scored([*results, *rest], cut=True)
        return scored([*results, *(asked(n, t) for n, t, first in SCORERS if not first)])

    return score


def _planned(
    tmp_path: Path, seed: int, *, short: bool, silent: str | None = None, nearest: bool = False
) -> tuple[LoopOutcome, list[str]]:
    cuts: list[str] = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(loop, "score_once", _city(seed, cuts, silent, nearest=nearest))
        mp.setattr(loop._Search, "is_short", lambda self, budget: short)
        outcome = plan_route(
            _request(), _ctx(tmp_path), start_at=START, route=_route(n=121), router=Grid()
        )
    return outcome, cuts


def test_the_line_and_what_was_tried_are_those_of_a_plan_that_scored_it_all(
    tmp_path: Path,
) -> None:
    left = rerouted = 0
    for seed in range(40):
        full, none = _planned(tmp_path, seed, short=False)
        first, cuts = _planned(tmp_path, seed, short=True)
        assert not none, "with time to spare every way is scored in full"
        left += len(cuts)
        assert full.plan is not None and first.plan is not None
        assert first.plan.route.points == full.plan.route.points, seed
        assert first.plan.residual_flags == full.plan.residual_flags, seed
        assert first.plan.trade_offs == full.plan.trade_offs, seed
        assert first.plan.manifest.degradation == full.plan.manifest.degradation, seed
        for ours, theirs in zip(first.plan.attempts, full.plan.attempts, strict=True):
            rerouted += ours.outcome == "rerouted"
            assert ours.model_copy(update={"options": []}) == theirs.model_copy(
                update={"options": []}
            )
            for mine, other in zip(ours.options, theirs.options, strict=True):
                assert (mine.label, mine.points) == (other.label, other.points)
                if not mine.safety_only:
                    assert mine == other
                    continue
                # What it was left for is on the record, and that the rest was not looked at.
                assert mine.score_deltas and mine.not_compared == []
                assert "ruled out by its safety" in mine.difference
                looked = {name for name, _, first in SCORERS if first}
                assert mine.score_deltas == [d for d in other.score_deltas if d.scorer in looked]
    assert left > 20 and rerouted > 20, "the seeds have to have had something to say"


def test_a_better_way_nobody_could_check_is_told_of_beside_one_that_is_out(tmp_path: Path) -> None:
    """The way left for its safety was listed, and the sentence about the other one went."""
    silent = next(name for name, _, first in SCORERS if not first)
    told = left = 0
    for seed in range(40):
        full, _ = _planned(tmp_path, seed, short=False, silent=silent)
        first, cuts = _planned(tmp_path, seed, short=True, silent=silent)
        assert full.plan is not None and first.plan is not None
        assert first.plan.route.points == full.plan.route.points, seed
        assert first.plan.manifest.degradation == full.plan.manifest.degradation, seed
        assert first.plan.warnings == full.plan.warnings, seed
        said = [*full.plan.manifest.degradation, *full.plan.warnings]
        told += any("could not be checked" in each for each in said)
        left += len(cuts)
    assert told > 5 and left > 5, "the seeds have to have had something to say"


def test_a_worse_way_does_not_hide_that_a_better_one_could_not_be_checked(tmp_path: Path) -> None:
    """The nearest way was clean and one scorer had no answer for it. With a second way, three
    hard flags worse, nothing was said of the first (results/182)."""
    silent = next(name for name, _, first in SCORERS if not first)
    told = 0
    for seed in range(40):
        full, _ = _planned(tmp_path, seed, short=False, silent=silent, nearest=True)
        first, _ = _planned(tmp_path, seed, short=True, silent=silent, nearest=True)
        assert full.plan is not None and first.plan is not None
        assert first.plan.route.points == full.plan.route.points, seed
        assert first.plan.manifest.degradation == full.plan.manifest.degradation, seed
        beside = any(len(each.options) > 0 for each in full.plan.attempts)
        said = any("could not be checked" in n for n in full.plan.manifest.degradation)
        told += beside and said
    assert told > 5, "the seeds have to have had something to say"


def test_a_line_that_is_out_after_the_safety_scorers_is_asked_nothing_more(
    tmp_path: Path,
) -> None:
    line = Route(
        id="r",
        points=[
            RoutePoint(lat=37.77, lon=-122.42 + i * 0.001, cum_dist_m=i * 88.0) for i in range(20)
        ],
    )
    request = PlanRequest(mode="repair", date=START.date(), start_time=START.time())
    seen: list[list[str]] = []

    def enough(made: ScoredRoute) -> bool:
        seen.append([each.name for each in made.results])
        assert made.verify is not None, "the checks have been made by then"
        return True

    ctx = _ctx(tmp_path)
    cut = score_once(line, request, ctx, start_at=START, enough=enough)
    whole = score_once(line, request, _ctx(tmp_path), start_at=START, enough=lambda made: False)
    plain = score_once(line, request, _ctx(tmp_path), start_at=START)

    assert [sorted(names) for names in seen] == [sorted(registry.SAFETY_FIRST)]
    assert cut.cut and left_early(cut.results)
    reasons = {r.name: {c.reason for c in r.coverage} for r in cut.results}
    asked = {name for name, said in reasons.items() if NOT_NEEDED not in said}
    assert asked == set(registry.SAFETY_FIRST) & set(reasons)
    assert ctx.budget.degradation == [], "it is not the plan that ran out"
    assert not whole.cut and whole.results == plain.results and whole.verify == plain.verify


def test_what_a_way_is_spared_is_asked_of_the_line_that_is_kept(tmp_path: Path) -> None:
    line = _route(n=40)
    request = PlanRequest(mode="repair", date=START.date(), start_time=START.time())
    ctx = _ctx(tmp_path)
    name = "start_time_optimizer"
    another = ScorerResult(
        name=name,
        coverage=[CoverageEntry(source="another line's", kind="sweep", checked=True)],
    )
    way = score_once(line, request, ctx, start_at=START, stand_ins={name: another})
    plain = score_once(line, request, _ctx(tmp_path), start_at=START)
    said = {r.name: r for r in way.results}

    assert way.waiting and said[name] is another
    assert "another line's" not in {entry.source for entry in way.coverage.entries}
    assert [r for r in way.results if r.name != name] == [
        r for r in plain.results if r.name != name
    ]

    manifest = Manifest()
    kept = score_late(way, ctx, manifest)
    assert not kept.waiting and kept.results == plain.results
    assert [call.tool for call in manifest.tool_calls] == [name]

    def order(entry: CoverageEntry) -> str:
        return entry.model_dump_json()

    assert sorted(kept.coverage.entries, key=order) == sorted(plain.coverage.entries, key=order)


def test_only_a_way_left_for_its_safety_has_it_in_the_record() -> None:
    """A plan and a tape written before there was such a thing read as they did."""
    plain, left = (Alternative(option="a", label="a", safety_only=only) for only in (False, True))
    assert "safety_only" not in plain.model_dump()
    assert Alternative.model_validate_json(left.model_dump_json()) == left
    assert Alternative.model_validate_json(plain.model_dump_json()) == plain


def test_the_checks_read_no_scorer_that_is_asked_after_them() -> None:
    """A way is left on what they say, so one that read a later scorer would say another thing."""

    class Unread:
        def __init__(self, name: str) -> None:
            self.name = name

        def __getattr__(self, what: str) -> Any:
            raise AssertionError(f"a check read {what} of {self.name}")

    route = _route(n=40)
    segments = segment_route(route)
    first = [ScorerResult(name=name) for name in registry.SAFETY_FIRST]
    later: list[Any] = [
        Unread(name) for name in registry.SCORERS if name not in registry.SAFETY_FIRST
    ]
    assert len(later) == len(registry.SCORERS) - len(first) > 10

    said = gpx_verify(route, _request(), results=[*first, *later], segments=segments)
    assert said == gpx_verify(route, _request(), results=first, segments=segments)
