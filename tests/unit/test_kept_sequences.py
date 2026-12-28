"""Whatever happens to a plan, in whatever order, no hazard goes until somebody says so.

Four reviews in a row found one more way for a second pass to lose a hazard, and each was a
sequence nobody had listed: silent and then edited, published twice and dropped once, the way
out rerouted and not the way back. So the sequences are not listed here. They are drawn, and
beside each plan is kept, by other means, what every source last said of every block of the
street. The plan has to agree with that (ADR 0092).
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_kept_ground import CA, SF, START, Desk, Feed, _closure, _lonlat, _route, _shut

from longrun.core.data.jurisdictions import JurisdictionScan
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.features import Feature
from longrun.core.models.geometry import Route
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.plan import Plan
from longrun.core.scorers import closures as closures_module
from longrun.core.scorers import registry
from longrun.core.scorers._common import RouteFrame, segment_at
from longrun.core.scorers.base import record_coverage, unavailable
from longrun.core.scorers.closures import score as real_closures
from longrun.core.scorers.registry import SCORERS

BLOCK, BLOCKS = 200, 6
FEEDS = ("city.sf", "wzdx.state")

#: Hazard -> the blocks it is on, and who can say so. Two closures are on one block, one is
#: published twice, and one is as long as four blocks.
SHUT: dict[str, tuple[tuple[int, ...], tuple[str, ...]]] = {
    "gas main": ((1,), ("city.sf",)),
    "sewer": ((1,), ("city.sf",)),
    "parade": ((3,), ("wzdx.state",)),
    "bridge works": ((4,), FEEDS),
    "resurfacing": ((1, 2, 3, 4), FEEDS),
}
#: What is read from a map: the block, and the layers it takes to read it.
MAPPED = {
    ("legality", "motorway"): (2, ("ways",)),
    ("crossings", "unsignalized_primary_crossing"): (5, ("ways", "nodes")),
}
EVERY = (*FEEDS, "boundaries", "ways", "nodes")
CHECKS = {
    5: ("legality", ("ways",)),
    6: ("closures", (*FEEDS, "boundaries")),
    8: ("crossings", ("ways", "nodes")),
}


def _span(blocks: tuple[int, ...]) -> tuple[tuple[float, float], tuple[float, float]]:
    """Where a hazard on some blocks is: clear of the corners, where another way round starts."""
    return (blocks[0] * BLOCK + 70.0, 0.0), (blocks[-1] * BLOCK + 130.0, 0.0)


def _drawn(hazard: str, blocks: tuple[int, ...]) -> Feature:
    """One is a point, one an area with the street through it, and the rest are lines."""
    (start, _), (end, _) = _span(blocks)
    if hazard == "sewer":
        return _shut(((start + end) / 2, 0.0), detail=hazard)
    if hazard != "parade":
        return _shut((start, 0.0), (end, 0.0), detail=hazard)
    west, east = start + 15.0, end - 15.0
    ring = [(west, -15.0), (east, -15.0), (east, 15.0), (west, 15.0), (west, -15.0)]
    shape = {"type": "Polygon", "coordinates": [[_lonlat(*corner) for corner in ring]]}
    return _closure(shape, hazard)


@dataclass
class Run:
    """One time along one block. Another way round it is other ground, and so is coming back."""

    block: int
    back: bool
    off_m: float = 0.0

    @property
    def ground(self) -> tuple[int, bool, float]:
        """Where this is. Two laps that change places in one turn leave the line where it was."""
        return self.block, self.back, self.off_m


@dataclass
class World:
    """The street, what is on it, who is answering, and what each of them last said."""

    dice: random.Random
    runs: list[Run] = field(default_factory=list)
    up: set[str] = field(default_factory=lambda: set(EVERY))
    said: dict[tuple[str, str], bool] = field(default_factory=dict)
    #: `(source, hazard)` -> the blocks, each with its direction, where that is the source's
    #: last word. Of the street and not of a time along it: what is on it is there every lap.
    word: dict[tuple[str, str], set[tuple[int, bool]]] = field(default_factory=dict)
    #: Scorer -> the ground its sources have all answered about since it came on the line.
    seen: dict[str, set[tuple[int, bool, float]]] = field(default_factory=dict)
    story: list[str] = field(default_factory=list)
    #: The scorers in the order the dice are thrown for them: a set's own changes with every run.
    order: tuple[str, ...] = ("closures", "crossings", "legality")
    #: How many points a block is drawn with. Another number is the same street.
    points: int = 5
    #: How many days after the first plan this pass is for.
    later: int = 0

    def __post_init__(self) -> None:
        out = [(b, False) for b in range(BLOCKS)]
        there = [*out, *((b, True) for b in reversed(range(BLOCKS))), *out]
        there = there[: BLOCKS * self.dice.choice((1, 2, 2, 3))]
        self.runs = [Run(b, back) for b, back in there]
        for hazard, (_, by) in SHUT.items():
            self.said |= {(source, hazard): self.dice.random() < 0.8 for source in by}
        self.said |= {("map", code): self.dice.random() < 0.8 for _, code in MAPPED}

    def route(self) -> Route:
        places: list[tuple[float, float]] = []
        for run in self.runs:
            ends = (run.block * BLOCK, (run.block + 1) * BLOCK)
            here, there = reversed(ends) if run.back else ends
            step = (there - here) / self.points
            count = range(1 if run.off_m else 0, self.points)
            middle = [(here + step * i, run.off_m) for i in count]
            places += [(here, 0.0), *middle] if run.off_m else middle
        last = self.runs[-1]
        return _route([*places, ((last.block + (not last.back)) * BLOCK, 0.0)])

    def live(self, source: str) -> bool:
        return source in self.up and (source not in FEEDS or "boundaries" in self.up)

    def all_answer(self, name: str) -> bool:
        needs = next(needs for scorer, needs in CHECKS.values() if scorer == name)
        return all(map(self.live, needs))

    @property
    def over(self) -> bool:
        """The works are over by then, and a feed that answers says nothing of them to this run."""
        return self.later == 30

    def turn(self) -> set[str]:
        """Something happens. The scorers that are asked about it."""
        dice = self.dice
        for run in dice.sample(self.runs, dice.choice((0, 0, 1, 1, 2, 4))):
            run.off_m = 0.0 if run.off_m else dice.choice((90.0, 150.0)) * (-1 if run.back else 1)
        if dice.random() < 0.2:
            self.lap()
        if dice.random() < 0.15:
            self.points = dice.choice((5, 7, 10))
        for key in self.said:
            if dice.random() < 0.3:
                self.said[key] = not self.said[key]
        self.up = {source for source in EVERY if dice.random() < 0.6}
        everyone = dice.random() < 0.7
        asked = {name for name in self.order if everyone or dice.random() < 0.5}
        # Another day as often as not, and one after the works are over among them. Thrown last:
        # `TWICE` are histories, and a throw put before others makes them others.
        self.later = dice.choice((0, 0, 1, 7, 30))
        self.hear(asked)
        return asked

    def lap(self) -> None:
        """The line gets one more time along the street, or one fewer, at either end."""
        end = self.dice.choice((0, -1))
        if len(self.runs) > BLOCKS and self.dice.random() < 0.5:
            self.runs = self.runs[BLOCKS:] if end == 0 else self.runs[:-BLOCKS]
        elif len(self.runs) < 4 * BLOCKS:
            back = not self.runs[end].back
            blocks = reversed(range(BLOCKS)) if back else range(BLOCKS)
            more = [Run(b, back) for b in blocks]
            self.runs = more + self.runs if end == 0 else self.runs + more

    def hear(self, asked: set[str]) -> None:
        """What is known after a pass, kept without the code under test."""
        on = {run.ground for run in self.runs}
        street = {(run.block, run.back) for run in self.runs if not run.off_m}
        self.word = {key: ground & street for key, ground in self.word.items()}
        self.seen = {name: ground & on for name, ground in self.seen.items()}

        def where(*blocks: int) -> set[tuple[int, bool]]:
            return {(block, back) for block, back in street if block in blocks}

        if "closures" in asked:
            for hazard, (blocks, by) in SHUT.items():
                for source in filter(self.live, by):
                    now = self.said[source, hazard] and not self.over
                    self.word[source, hazard] = where(*blocks) if now else set()
        for (name, code), (block, needs) in MAPPED.items():
            if name in asked and all(self.live(n) for n in needs):
                self.word["map", code] = where(block) if self.said["map", code] else set()
        for name, _ in CHECKS.values():
            if name in asked and self.all_answer(name):
                self.seen[name] = on
        self.story.append(
            f"asked {sorted(asked)}, silent {sorted(set(EVERY) - self.up)}, "
            f"off the street {[(r.block, r.back) for r in self.runs if r.off_m]}, "
            f"said {sorted(k for k, v in self.said.items() if v)}"
        )

    # --- what the scorers are given ---------------------------------------------------------

    def feeds(self) -> tuple[Feed, ...]:
        out = []
        for name, where in zip(FEEDS, (SF, CA), strict=True):
            records = [
                _drawn(hazard, blocks)
                for hazard, (blocks, by) in SHUT.items()
                if name in by and self.said[name, hazard]
            ]
            out.append(Feed(name, where, records))
            out[-1].up = name in self.up
        return tuple(out)

    def scan(self, *_: Any) -> JurisdictionScan:
        if "boundaries" not in self.up:
            return JurisdictionScan([], parks_checked=True, reasons=["no boundaries layer"])
        return JurisdictionScan([CA, SF], boundaries_checked=True, parks_checked=True)

    def mapped(self, name: str) -> Any:
        """`legality` and `crossings`, as far as this needs them: a flag where the map has one."""
        kinds = {
            "legality": ("osm_access_tags",),
            "crossings": ("osm_crossings", "traffic_signals"),
        }

        def score(route: Route, segments: Any, ctx: Any, etas: Any = None) -> ScorerResult:
            if "ways" not in self.up:
                return unavailable(name, "no ways layer", kind=kinds[name][0])
            result = ScorerResult(name=name)
            record_coverage(result, "ways", kinds[name][0])
            blind = name == "crossings" and "nodes" not in self.up
            if name == "crossings":
                result.coverage.append(
                    CoverageEntry(source="nodes", kind="traffic_signals", checked=not blind)
                )
            else:
                # Without it this is a plan from before gates were read, and is scored unasked.
                gates = CoverageEntry(
                    source="nodes", kind="osm_gate_tags", checked="nodes" in self.up
                )
                result.coverage.append(gates)
            result.measurements = [SegmentMeasurement(segment_id=s.id) for s in segments]
            for (scorer, code), (block, _) in MAPPED.items():
                if scorer != name or blind or not self.said["map", code]:
                    continue
                line = {"type": "LineString", "coordinates": [_lonlat(*p) for p in _span((block,))]}
                for span in RouteFrame(route).beside(line, 2.0):
                    segment = segment_at(segments, sum(span) / 2)
                    assert segment is not None
                    result.flags.append(
                        Flag(
                            scorer=name,
                            segment_id=segment.id,
                            kind=FlagKind.HARD,
                            tier=Tier.SAFETY,
                            severity=1.0,
                            reason_code=code,
                            ground_m=(span,),
                        )
                    )
            return result

        return score


def _agrees(world: World, plan: Plan, asked: set[str]) -> None:
    told = "\n".join(world.story)
    cum = [point.cum_dist_m for point in plan.route.points]
    assert len(cum) == world.points * len(world.runs) + 1
    each_m = [
        (run, (cum[world.points * i] + cum[world.points * (i + 1)]) / 2)
        for i, run in enumerate(world.runs)
        if not run.off_m
    ]

    def check(hazard: str, flags: list[Flag], sources: tuple[str, ...], blocks: Any) -> None:
        standing = set().union(*(world.word.get((s, hazard), set()) for s in sources))
        ground = [span for flag in flags for span in flag.ground_m]
        for run, where in each_m:
            if (run.block, run.back) not in standing:
                continue
            assert any(a - 9 <= where <= b + 9 for a, b in ground), (
                f"{hazard} at {where:.0f} m went, and nobody said so\n{told}"
            )
        if flags and not standing:
            # Held for longer than need be only where the line is still on that ground, for
            # somebody who has not taken it back. One of several blocks is also at the corners
            # between them, which another way round comes back to. And a closure given as one
            # point is told about from as far off as the whole of the next block (ADR 0059).
            there = len(blocks) > 1 or any(r.block in blocks and not r.off_m for r in world.runs)
            there = there or {f.reason_code for f in flags} == {"closure_point_nearby"}
            assert there, f"{hazard} is flagged and the line has left it\n{told}"
            says = {s for f in flags for s in f.sources}
            taken_back = {
                s
                for s in FEEDS
                if world.live(s) and (world.over or not world.said.get((s, hazard)))
            }
            assert says and not (says <= taken_back and "closures" in asked), (
                f"{hazard} stays up after its own source took it back\n{told}"
            )

    closures = plan.result("closures")
    assert closures is not None
    for hazard, (blocks, by) in SHUT.items():
        flags = [f for f in closures.flags if (f.detail or "").startswith(hazard)]
        assert len(flags) <= 1, f"{hazard} is listed twice\n{told}"
        check(hazard, flags, by, blocks)
    for (name, code), (block, _) in MAPPED.items():
        result = plan.result(name)
        assert result is not None
        check(code, [f for f in result.flags if f.reason_code == code], ("map",), (block,))

    ends = {s.id: (s.cum_start_m, s.cum_end_m) for s in plan.segments}
    for flag in (flag for result in plan.results for flag in result.flags):
        start, end = ends[flag.segment_id]
        assert any(a <= end + 1 and b >= start - 1 for a, b in flag.ground_m), told

    assert plan.verify is not None
    on = {run.ground for run in world.runs}
    for result in plan.verify.results:
        if result.number not in CHECKS:
            continue
        name, _ = CHECKS[result.number]
        hard = any(f.kind is FlagKind.HARD for f in plan.result(name).flags)  # type: ignore[union-attr]
        assert (result.status == "failed") is hard, f"{result}\n{told}"
        if result.status == "passed":
            assert name not in asked or world.all_answer(name), f"{result}\n{told}"
            assert world.seen.get(name, set()) >= on, f"{result} over ground nobody saw\n{told}"


def _shortcut_is_held_to_the_long_way(monkeypatch: pytest.MonkeyPatch) -> None:
    """`nothing_kept` spares a pass the carrying over, so `keep` has to agree whenever it does."""
    shortcut, keep = registry.nothing_kept, registry.keep
    spared = False

    def asked(*args: Any, **about: Any) -> bool:
        nonlocal spared
        spared = shortcut(*args, **about)
        return False

    def checked(was: ScorerResult, old: ScorerResult, now: ScorerResult, **about: Any) -> Any:
        alone, out = now.model_dump(), keep(was, old, now, **about)
        assert not spared or out.model_dump() == alone, f"{now.name} was kept, and not said to be"
        return out

    monkeypatch.setattr(registry, "nothing_kept", asked)
    monkeypatch.setattr(registry, "keep", checked)


#: The two histories in which the resurfacing was listed twice: kept from the city on four metres
#: at the corner of a detour, and read again from the state a block before it.
TWICE = [
    (55, ("crossings", "legality", "closures")),
    (55, ("legality", "crossings", "closures")),
]


@pytest.mark.parametrize(
    ("seed", "order"), [*((seed, World.order) for seed in range(60)), *TWICE], ids=str
)
def test_a_plan_says_what_was_last_said_of_every_block_it_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int, order: tuple[str, ...]
) -> None:
    world = World(random.Random(seed), order=order)
    load = {
        SCORERS["closures"]: real_closures,
        SCORERS["legality"]: world.mapped("legality"),
        SCORERS["crossings"]: world.mapped("crossings"),
    }
    monkeypatch.setattr(
        registry, "load_scorer", lambda path: load.get(path, lambda *_: unavailable("x", "none"))
    )
    monkeypatch.setattr(closures_module, "route_jurisdictions", world.scan)
    _shortcut_is_held_to_the_long_way(monkeypatch)

    names = {name for name, _ in CHECKS.values()}
    if world.dice.random() < 0.3:
        world.up = {source for source in EVERY if world.dice.random() < 0.7}
    world.hear(names)
    plan = Desk(tmp_path, *world.feeds()).first(world.route())
    _agrees(world, plan, names)
    for _ in range(5):
        asked = world.turn()
        day = START + timedelta(days=world.later)
        desk = Desk(tmp_path, *world.feeds())
        only = asked or {"surface_profile"}
        plan = desk.again(plan, world.route(), only=only, start_at=day)
        plan = Plan.model_validate_json(plan.model_dump_json())
        _agrees(world, plan, asked)
