"""No flag goes, and no failure is cleared, until what raised it has answered (ADR 0092).

Asked as a property and not case by case. Three reviews in a row found another way for a second
pass to make a plan look safer by knowing less: a feed that was down, a line cut elsewhere, a
boundary lookup that failed. Here is every combination of them that this project's kinds of
source can make, over a line edited at its start, its middle, its end and not at all.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from itertools import combinations
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from longrun.adapters.base import AdapterResult, Covers
from longrun.adapters.registry import AdapterRegistry
from longrun.cli.main import app
from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.data.jurisdictions import JurisdictionScan
from longrun.core.export.sheet_md import render_markdown
from longrun.core.geo.gpx import haversine_m, normalize
from longrun.core.geo.unmoved import unmoved_pieces, within
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.features import Feature
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.jurisdiction import Jurisdiction
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.plan import Manifest, Plan
from longrun.core.models.request import PlanRequest
from longrun.core.plan.alternatives import StretchLine, score_alternatives
from longrun.core.plan.edits import splice
from longrun.core.plan.pipeline import build_plan, score_once
from longrun.core.plan.refresh import rescore_plan
from longrun.core.preferences.store import load_defaults
from longrun.core.scorers import closures as closures_module
from longrun.core.scorers import registry
from longrun.core.scorers._common import ROUTE_SUMMARY_ID, segment_at
from longrun.core.scorers.base import record_coverage, unavailable
from longrun.core.scorers.closures import score as real_closures
from longrun.core.scorers.registry import SCORERS

START = datetime(2026, 9, 12, 7, 0)
LAT, LON = 37.7749, -122.4194
STEP = 0.0005686  # 50 m east

SF = Jurisdiction(
    id="tiger:place:0667000", level="place", name="San Francisco", within=("tiger:state:06",)
)
CA = Jurisdiction(id="tiger:state:06", level="state", name="California")
PARK = Jurisdiction(
    id="padus:agency:spr:ca",
    level="place",
    name="State Parks",
    agency="SPR",
    source="padus",
    within=(CA.id,),
)

#: Where the hazards are, in metres. Each edit below takes the ground from under one of them.
PLACES = (200.0, 550.0, 1000.0, 1450.0, 1800.0)
EDITS = {"none": None, "start": (0.5, 400.0), "middle": (800.0, 1200.0), "end": (1600.0, 1940.0)}

#: Everything that can be silent. `boundaries` is not a source: it is how the two feeds are found.
LAYERS = ("ways", "nodes", "rail", "warnings")
FEEDS = ("city.sf", "wzdx.state")
EVERY = (*LAYERS, *FEEDS, "boundaries")


def _line() -> Route:
    raw = [(LAT, LON + i * STEP, 10.0) for i in range(41)]
    return Route(id="r", points=normalize(raw))


def _at(metres: float) -> float:
    return LON + metres / 50.0 * STEP


class Feed:
    """One closure at each place, 20 m of the route's own street, for as long as it is open."""

    kind: Any = "closures"
    tier: Any = 1
    #: Of every road here, so that what clears a route is who answered.
    covers = Covers(
        roads="both",
        said="every road",
        at="https://example.gov/feed",
        read_on=date(2026, 12, 25),
        places=(CA.id, SF.id),
    )

    def __init__(self, world: World, name: str, where: str) -> None:
        self.world, self.name, self.source = world, name, name.replace(".", "_")
        self.jurisdictions = (where,)

    def fetch(self, polygon: Any, day: Any, ctx: Any) -> AdapterResult:
        if self.name in self.world.silent:
            return AdapterResult(reason="HTTP 500")
        city_wide = Feature(
            kind="closures",
            category="full-closure",
            geometry={},
            tier=3,
            confidence=0.7,
            jurisdiction=self.jurisdictions[0],
            detail=f"{self.name} says every path is shut",
        )
        return AdapterResult(
            features=[city_wide] * (self.name in self.world.shut)
            + [
                Feature(
                    kind="closures",
                    category="full-closure",
                    geometry={
                        "type": "LineString",
                        "coordinates": [[_at(p - 10), LAT], [_at(p + 10), LAT]],
                    },
                    tier=1,
                    confidence=0.95,
                    start=START - timedelta(days=2),
                    end=START + timedelta(days=20),
                    detail=f"{self.name} works at {p:.0f}",
                )
                for p in self.world.places
            ]
        )


class World:
    """What is out there, and who will say so."""

    def __init__(self) -> None:
        self.silent: frozenset[str] = frozenset()
        self.places: tuple[float, ...] = PLACES
        self.flood = True
        #: Whose feed says something of all its ground, and what the line crosses.
        self.shut: frozenset[str] = frozenset()
        self.crossed = [CA, SF]

    def context(self, tmp: Path) -> ScorerContext:
        cache, budget = SqliteCache(offline=True), Budget()
        asked = {"city.sf": SF, "wzdx.state": CA, "park.alerts": PARK}
        feeds = [Feed(self, name, where.id) for name, where in asked.items()]
        return ScorerContext(
            layers=FileLayerStore(tmp),
            rasters=FileRasterStore(tmp),
            cache=cache,
            clock=FrozenClock(START),
            coverage=CoverageManifest(),
            profile=load_defaults(),
            budget=budget,
            features=AdapterRegistry(cache, budget, adapters=feeds),  # type: ignore[list-item]
        )

    def scan(self, *_: Any) -> JurisdictionScan:
        """With the boundaries gone a park agency still answers, so the scan is half a scan."""
        if "boundaries" in self.silent:
            reasons = ["no boundaries layer: not in this fixture"]
            return JurisdictionScan([], parks_checked=True, reasons=reasons)
        if "parks" in self.silent:
            found = [each for each in self.crossed if each.source != "padus"]
            reasons = ["no parks layer: statement timeout"]
            return JurisdictionScan(found, boundaries_checked=True, reasons=reasons)
        return JurisdictionScan(self.crossed, boundaries_checked=True, parks_checked=True)

    def scorer(self, name: str, *flags: tuple[str, str, tuple[str, ...], FlagKind]) -> Any:
        """A scorer over layers. Each flag is `(code, kind of answer, the layers it needs)`."""
        kinds = {kind: needs for _, kind, needs, _ in flags}

        def score(route: Route, segments: Any, ctx: Any, etas: Any = None) -> ScorerResult:
            result = ScorerResult(name=name)
            up = {kind: not self.silent & set(needs) for kind, needs in kinds.items()}
            if not any(up.values()):
                return unavailable(name, "no layer", kind=next(iter(kinds)))
            for kind, answered in up.items():
                if answered:
                    record_coverage(result, kind, kind)
                else:
                    result.coverage.append(CoverageEntry(source=kind, kind=kind, checked=False))
            for code, kind, _, hard in flags:
                if up[kind]:
                    result.flags += self.seen(route, segments, name, code, hard)
            result.measurements = [SegmentMeasurement(segment_id=s.id) for s in segments]
            return result

        return score

    def seen(self, route: Route, segments: Any, name: str, code: str, hard: FlagKind) -> list[Flag]:
        base: dict[str, Any] = {"scorer": name, "kind": hard, "tier": Tier.SAFETY, "severity": 1.0}
        if code == "flood_warning":
            flood = Flag(segment_id=ROUTE_SUMMARY_ID, reason_code=code, **base)
            return [flood] if self.flood else []
        out = []
        for place in self.places:
            away, along = min(
                (haversine_m(LAT, _at(place), p.lat, p.lon), p.cum_dist_m) for p in route.points
            )
            segment = segment_at(segments, along)
            if away < 30 and segment is not None:
                said = {"detail": f"{code} at {place:.0f}", "ground_m": ((along, along),)}
                out.append(Flag(segment_id=segment.id, reason_code=code, **base, **said))
        return out


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    out = World()
    hard, soft = FlagKind.HARD, FlagKind.SOFT
    stubs = {
        "legality": out.scorer("legality", ("motorway", "osm_access_tags", ("ways",), hard)),
        "crossings": out.scorer(
            "crossings",
            ("unsignalized_primary_crossing", "traffic_signals", ("ways", "nodes"), hard),
        ),
        "hazards": out.scorer(
            "hazards",
            ("rail_at_grade", "rail_crossings", ("rail",), soft),
            ("flood_warning", "warnings", ("warnings",), soft),
        ),
        "closures": real_closures,
    }
    paths = {SCORERS[name]: score for name, score in stubs.items()}
    monkeypatch.setattr(
        registry, "load_scorer", lambda path: paths.get(path, lambda *_: unavailable("x", "none"))
    )
    monkeypatch.setattr(closures_module, "route_jurisdictions", out.scan)
    return out


def _first(world: World, tmp: Path) -> Plan:
    request = PlanRequest(mode="repair", date=START.date(), start_time=START.time())
    ctx, manifest = world.context(tmp), Manifest()
    scored = score_once(_line(), request, ctx, start_at=START, manifest=manifest)
    return build_plan(
        scored, request, profile=ctx.profile, coverage=scored.coverage, manifest=manifest
    )


def _edited(plan: Plan, where: str) -> Route | None:
    """The line with one stretch of it a block to the north, which changes its length too."""
    span = EDITS[where]
    if span is None:
        return None
    ground = [p for p in plan.route.points if span[0] <= p.cum_dist_m <= span[1]]
    north = [(p.lat + 0.001, p.lon, None) for p in ground]
    return splice(plan.route, *span, Route(id="n", points=normalize(north)))


def _again(world: World, tmp: Path, plan: Plan, where: str = "none") -> Plan:
    route = _edited(plan, where)
    asked = set(SCORERS)
    return rescore_plan(plan, world.context(tmp), start_at=START, route=route, only=asked).plan


def _flags(plan: Plan) -> list[Flag]:
    return [flag for result in plan.results for flag in result.flags]


def _needs(flag: Flag) -> set[str]:
    """What has to answer for a flag to go."""
    feeds = {name for name in FEEDS if name in (flag.detail or "")}
    if feeds:
        return feeds | {"boundaries"}
    return {
        "motorway": {"ways"},
        "unsignalized_primary_crossing": {"ways", "nodes"},
        "rail_at_grade": {"rail"},
        "flood_warning": {"warnings"},
    }[flag.reason_code]


def _on_moved_ground(flag: Flag, where: str) -> bool:
    span = EDITS[where]
    place = (
        None
        if flag.detail is None
        else float(flag.detail.partition(" at ")[2].split(" ")[0].rstrip(","))
    )
    return span is not None and place is not None and span[0] <= place <= span[1]


def _subsets() -> Iterator[frozenset[str]]:
    for size in range(len(EVERY) + 1):
        yield from (frozenset(chosen) for chosen in combinations(EVERY, size))


CHECKS = {5: {"ways"}, 6: {*FEEDS, "boundaries"}, 8: {"ways", "nodes"}}


@pytest.mark.parametrize("where", EDITS)
@pytest.mark.parametrize("gone", [False, True], ids=["still there", "gone"])
def test_a_flag_goes_with_its_ground_or_with_its_own_sources_word(
    world: World, tmp_path: Path, where: str, gone: bool
) -> None:
    before = _first(world, tmp_path)
    assert len(_flags(before)) == 5 * len(PLACES) + 1
    assert {c.number for c in before.verify.failures} == set(CHECKS)  # type: ignore[union-attr]
    if gone:
        world.places, world.flood = (), False

    for silent in _subsets():
        world.silent = silent
        after = _again(world, tmp_path, before, where)
        now = {(f.reason_code, f.detail and f.detail.split(" (")[0]) for f in _flags(after)}
        ends = {s.id: (s.cum_start_m, s.cum_end_m) for s in after.segments}
        for flag in _flags(before):
            key = (flag.reason_code, flag.detail and flag.detail.split(" (")[0])
            answered = not _needs(flag) & silent
            stays = not _on_moved_ground(flag, where) and not (gone and answered)
            assert (key in now) is stays, (sorted(silent), key)
        for flag in _flags(after):
            # On the segment that has its ground now, which is not the one of the same number.
            if flag.ground_m:
                start, end = ends[flag.segment_id]
                assert any(start - 1 <= b and a <= end + 1 for a, b in flag.ground_m)
        assert after.verify is not None
        for check in after.verify.results:
            if check.number in CHECKS and check.status == "passed":
                assert not CHECKS[check.number] & silent, (sorted(silent), check)
            if check.number in CHECKS and where == "none" and CHECKS[check.number] <= silent:
                assert check.status == "failed", (sorted(silent), check)


@pytest.mark.parametrize("quiet", EVERY)
def test_what_was_waited_for_goes_when_it_answers(world: World, tmp_path: Path, quiet: str) -> None:
    """Three passes: raised, kept for want of an answer, and answered."""
    before = _first(world, tmp_path)
    world.places, world.flood, world.silent = (), False, frozenset({quiet})
    kept = _again(world, tmp_path, before, "start")
    assert _flags(kept) and all(f.measured_for or kept.result(f.scorer).kept for f in _flags(kept))  # type: ignore[union-attr]
    world.silent = frozenset()
    done = _again(world, tmp_path, kept)
    assert _flags(done) == []
    assert {c.number for c in done.verify.results if c.status == "passed"} >= set(CHECKS)  # type: ignore[union-attr]


# --- the cases of review 42, by name ---------------------------------------------------------


def test_the_citys_closure_is_not_cleared_by_the_states_feed(world: World, tmp_path: Path) -> None:
    """The city's entry stays checked, because the state's feed answers for the city too."""
    before = _first(world, tmp_path)
    world.places, world.silent = (), frozenset({"city.sf"})
    after = _again(world, tmp_path, before)
    closures = after.result("closures")
    assert closures is not None and all(e.checked for e in closures.coverage)
    assert {f.sources for f in closures.flags} == {("city.sf",)}
    assert closures.not_renewed is not None and "city.sf for San Francisco" in closures.not_renewed
    assert "city.sf for San Francisco" in render_markdown(after)


def test_a_silent_feed_with_nothing_flagged_still_keeps_check_six_from_passing(
    world: World, tmp_path: Path
) -> None:
    """The closure's own street was edited away, and the city was not there to say what is new."""
    world.places = (1000.0,)
    before = _first(world, tmp_path)
    world.places, world.silent = (), frozenset({"city.sf"})
    after = _again(world, tmp_path, before, "middle")
    assert after.result("closures").flags == []  # type: ignore[union-attr]
    six = next(c for c in after.verify.results if c.number == 6)  # type: ignore[union-attr]
    assert six.status == "skipped" and "city.sf" in (six.detail or "")


def test_what_is_said_of_a_whole_city_goes_when_the_line_leaves_the_city(
    world: World, tmp_path: Path
) -> None:
    """It is on no ground, so no edit takes it, and a city the line left is never asked again."""
    world.places, world.shut = (), frozenset(FEEDS)
    before = _first(world, tmp_path)
    assert len(before.result("closures").flags) == 2  # type: ignore[union-attr]

    # Half a lookup says nothing about which places the line is in, and a feed that is down for
    # a place the line is in is waited for.
    world.silent = frozenset({"boundaries"})
    blind = _again(world, tmp_path, before, "start")
    assert len(blind.result("closures").flags) == 2  # type: ignore[union-attr]
    world.silent = frozenset(FEEDS)
    assert len(_again(world, tmp_path, before, "start").result("closures").flags) == 2  # type: ignore[union-attr]

    world.crossed, world.silent = [CA], frozenset({"wzdx.state"})
    after = _again(world, tmp_path, blind, "start")
    (stays,) = after.result("closures").flags  # type: ignore[union-attr]
    assert stays.sources == ("wzdx.state",), "the state still has the line, and is still quiet"
    world.silent, world.shut = frozenset(), frozenset()
    done = _again(world, tmp_path, after, "middle")
    assert done.result("closures").flags == []  # type: ignore[union-attr]
    six = next(c for c in done.verify.results if c.number == 6)  # type: ignore[union-attr]
    assert six.status == "passed"


@pytest.mark.parametrize("where", ["start", "middle"])
def test_a_park_nobody_could_look_up_is_not_a_park_the_line_has_left(
    world: World, tmp_path: Path, where: str
) -> None:
    """The city and state boundaries answered and the parks did not: the park's "every path is
    shut" went for good, and check 6 passed (results/86)."""
    world.places, world.shut, world.crossed = (), frozenset({"park.alerts"}), [CA, SF, PARK]
    before = _first(world, tmp_path)
    assert len(before.result("closures").flags) == 1  # type: ignore[union-attr]

    world.silent = frozenset({"parks"})
    blind = _again(world, tmp_path, before, where)
    (stays,) = blind.result("closures").flags  # type: ignore[union-attr]
    assert stays.sources == ("park.alerts",)
    six = next(c for c in blind.verify.results if c.number == 6)  # type: ignore[union-attr]
    assert six.status == "skipped"

    world.silent, world.crossed = frozenset(), [CA, SF]
    left = _again(world, tmp_path, blind, where)
    assert left.result("closures").flags == []  # type: ignore[union-attr]


def test_a_first_plan_whose_parks_nobody_could_look_up_does_not_pass_check_six(
    world: World, tmp_path: Path
) -> None:
    world.places, world.silent = (), frozenset({"parks"})
    six = next(c for c in _first(world, tmp_path).verify.results if c.number == 6)  # type: ignore[union-attr]
    assert six.status == "skipped" and "parks" in (six.detail or "")


def test_an_unrelated_silence_does_not_hold_a_closure_its_own_feed_says_is_over(
    world: World, tmp_path: Path
) -> None:
    before = _first(world, tmp_path)
    world.places, world.silent = (), frozenset({"wzdx.state"})
    flags = _again(world, tmp_path, before).result("closures").flags  # type: ignore[union-attr]
    assert len(flags) == len(PLACES) and all("wzdx.state" in (f.detail or "") for f in flags)
    assert {f.sources for f in flags} == {("wzdx.state",)}


def test_a_way_past_a_closure_is_not_better_while_the_citys_feed_is_down(
    world: World, tmp_path: Path
) -> None:
    from contextlib import nullcontext

    world.places = (1000.0,)
    before = _first(world, tmp_path)
    lines = iter([frozenset[str](), frozenset({"city.sf"})])

    def context(_route: Route) -> Any:
        world.silent = next(lines)
        return nullcontext(world.context(tmp_path))

    detour = [(LAT + 0.001, _at(m)) for m in range(800, 1201, 50)]
    found = score_alternatives(
        before, 800.0, 1200.0, [StretchLine(start_m=800.0, end_m=1200.0, points=detour)], context
    )
    (option,) = found.options
    assert "closures" in option.without and not option.better


def test_a_record_two_feeds_publish_goes_when_both_have_dropped_it(
    world: World, tmp_path: Path
) -> None:
    """The state republishes the city's closure. Either one may be the last to hear of it."""
    from longrun.adapters.registry import _distinct, _from

    one = Feature(kind="closures", category="lane", geometry={}, tier=1, confidence=0.9)
    both = _distinct([*_from("city.sf", [one]), *_from("wzdx.state", [one])])
    assert [f.sources for f in both] == [("city.sf", "wzdx.state")]


def test_a_plan_stored_before_flags_named_their_source_keeps_them_all(
    world: World, tmp_path: Path
) -> None:
    """It knows whose licence each answer was under, and not whose flag is whose."""
    before = _first(world, tmp_path)
    for result in before.results:
        result.flags = [
            f.model_copy(update={"sources": (), "ground_m": (), "about": None})
            for f in result.flags
        ]
        result.coverage = [
            e.model_copy(update={"answered": (), "silent": ()}) for e in result.coverage
        ]
    world.places, world.silent = (), frozenset({"city.sf"})
    held = _again(world, tmp_path, before).result("closures")
    assert held is not None and len(held.flags) == 2 * len(PLACES)
    world.silent = frozenset()
    cleared = _again(world, tmp_path, before).result("closures")
    assert cleared is not None and cleared.flags == []


# --- the real scorers, and the real layers they lose -----------------------------------------

GOLDEN = Path(__file__).parents[1] / "golden" / "routes" / "synthetic-hazards"
FILES = ("ways", "nodes", "railways", "flowlines", "boundaries", "parks", "cassette")


def _repair(out: Path, fixtures: Path, cache: Path) -> str:
    args = ["repair", str(GOLDEN / "route.gpx"), "--date", "2026-09-12", "--offline"]
    args += ["--fixtures", str(fixtures), "--cache", str(cache)]
    args += ["--profile", str(GOLDEN / "profile.yaml"), "--out", str(out)]
    ran = CliRunner().invoke(app, args)
    assert ran.exit_code == 0, ran.output
    return ran.output


@pytest.fixture(scope="module")
def hazards(tmp_path_factory: pytest.TempPathFactory) -> Plan:
    out = tmp_path_factory.mktemp("full")
    _repair(out, GOLDEN / "fixtures", GOLDEN / "cache.sqlite")
    return Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))


def _without(tmp: Path, lost: set[str]) -> tuple[Path, Path]:
    fixtures, cache = tmp / "fixtures", tmp / "cache.sqlite"
    shutil.copytree(GOLDEN / "fixtures", fixtures)
    for path in fixtures.iterdir():
        if path.stem in lost:
            path.unlink()
    if "cassette" not in lost:
        shutil.copy(GOLDEN / "cache.sqlite", cache)
    return fixtures, cache


@pytest.mark.parametrize(
    "lost", [{f} for f in FILES] + [set(FILES)], ids=lambda s: "+".join(sorted(s))
)
def test_every_real_flag_on_ground_an_edit_left_alone_is_accounted_for(
    hazards: Plan, tmp_path: Path, lost: set[str]
) -> None:
    from longrun.runtime import open_context

    fixtures, cache = _without(tmp_path, lost)
    points = hazards.route.points
    asked = 0
    spans = [(0.5, 1000.0), (2412.0, 3598.0), (3200.0, points[-1].cum_dist_m - 60.0)]
    # Everything gone is the case that has to be right wherever the edit is. One layer gone
    # takes one of the three, by turns: each is a whole scoring of the route.
    turn = (FILES.index(next(iter(lost))) + 1) % len(spans)
    for span in spans if len(lost) > 1 else spans[turn : turn + 1]:
        ground = [
            (p.lat + 0.001, p.lon, None) for p in points if span[0] <= p.cum_dist_m <= span[1]
        ]
        line = splice(hazards.route, *span, Route(id="n", points=normalize(ground)))
        with open_context(
            route=line,
            root=fixtures,
            snapshot=hazards.manifest.snapshot,
            start_at=START,
            profile=hazards.profile,
            offline=True,
            cache_path=cache,
        ) as ctx:
            after = rescore_plan(hazards, ctx, start_at=START, route=line).plan
        pieces = unmoved_pieces(hazards.route, after.route)
        was = {s.id: (s.cum_start_m, s.cum_end_m) for s in hazards.segments}
        ends = {s.id: (s.cum_start_m, s.cum_end_m) for s in after.segments}
        for result in hazards.results:
            now = after.result(result.name)
            assert now is not None
            heard = {name for e in now.coverage for name in (*e.heard, e.subject) if e.checked}
            for flag in result.flags:
                left = [
                    part
                    for span in flag.ground_m or (was[flag.segment_id],)
                    for part in within(pieces, span)
                ]
                if not left or (not now.kept and set(flag.sources) <= heard):
                    continue
                asked += 1
                assert any(
                    other.reason_code == flag.reason_code
                    and any(
                        a <= ends[other.segment_id][1] and b >= ends[other.segment_id][0]
                        for a, b in left
                    )
                    for other in now.flags
                ), (span, flag)
    # With nothing to look with, every flag off the edit is one that has to be there.
    assert len(lost) == 1 or asked > 40


# --- the same line scored again into the same folder -----------------------------------------


def test_repairing_a_line_into_its_own_folder_keeps_what_cannot_be_seen_again(
    hazards: Plan, tmp_path: Path
) -> None:
    out, empty = tmp_path / "plan", tmp_path / "empty"
    empty.mkdir()
    _repair(out, GOLDEN / "fixtures", GOLDEN / "cache.sqlite")
    said = _repair(out, empty, tmp_path / "none.sqlite")
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    assert len(_flags(plan)) == len(_flags(hazards)) == 18
    assert {c.number for c in plan.verify.failures} == {2, 5, 8}  # type: ignore[union-attr]
    assert "kept from the plan that was here: closures" in said
    assert "Not checked again" in (out / "sheet.md").read_text(encoding="utf-8")
    assert [p.ele_m for p in plan.route.points] == [p.ele_m for p in hazards.route.points]


def test_repairing_another_line_into_that_folder_keeps_nothing_of_it(
    hazards: Plan, tmp_path: Path
) -> None:
    out, empty = tmp_path / "plan", tmp_path / "empty"
    empty.mkdir()
    out.mkdir()
    away = [
        RoutePoint(lat=p.lat + 0.01, lon=p.lon, cum_dist_m=p.cum_dist_m)
        for p in hazards.route.points
    ]
    other = hazards.model_copy(update={"route": hazards.route.model_copy(update={"points": away})})
    (out / "plan.json").write_text(other.model_dump_json(), encoding="utf-8")
    assert "kept from" not in _repair(out, empty, tmp_path / "none.sqlite")
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    assert _flags(plan) == []
