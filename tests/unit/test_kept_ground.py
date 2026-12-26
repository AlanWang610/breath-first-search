"""What a flag is about: all of its ground, every source that says it, and which thing it is.

The cases of review 44, each through the real registry, the real `closures` scorer and
`rescore_plan` (ADR 0092). `test_kept_sequences.py` asks the same as a property.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from longrun.adapters.base import AdapterResult, Covers
from longrun.adapters.registry import AdapterRegistry
from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.data.jurisdictions import JurisdictionScan
from longrun.core.geo.gpx import normalize
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.features import Feature
from longrun.core.models.geometry import Route
from longrun.core.models.jurisdiction import Jurisdiction
from longrun.core.models.measurement import Flag
from longrun.core.models.plan import Manifest, Plan
from longrun.core.models.request import PlanRequest
from longrun.core.plan.edits import splice
from longrun.core.plan.pipeline import build_plan, score_once
from longrun.core.plan.refresh import rescore_plan
from longrun.core.preferences.store import load_defaults
from longrun.core.scorers import closures as closures_module
from longrun.core.scorers import registry
from longrun.core.scorers.base import unavailable
from longrun.core.scorers.closures import score as real_closures
from longrun.core.scorers.registry import SCORERS

START = datetime(2026, 9, 12, 7, 0)
LAT, LON = 37.7749, -122.4194
EAST, NORTH = 0.00001137, 0.000008993  # a metre

SF = Jurisdiction(
    id="tiger:place:0667000", level="place", name="San Francisco", within=("tiger:state:06",)
)
CA = Jurisdiction(id="tiger:state:06", level="state", name="California")

Places = list[tuple[float, float]]


def _lonlat(x: float, y: float) -> list[float]:
    return [LON + x * EAST, LAT + y * NORTH]


def _route(places: Places) -> Route:
    raw = [(*reversed(_lonlat(x, y)), 10.0) for x, y in places]
    return Route(id="r", points=normalize(raw))  # type: ignore[arg-type]


def _along(start: float, end: float, y: float = 0.0) -> Places:
    count = max(round(abs(end - start) / 40), 1)
    return [(start + (end - start) * i / count, y) for i in range(count + 1)]


def _closure(geometry: dict[str, Any], detail: str = "works") -> Feature:
    return Feature(
        kind="closures",
        category="full-closure",
        geometry=geometry,
        tier=1,
        confidence=0.95,
        start=START - timedelta(days=2),
        end=START + timedelta(days=20),
        detail=detail,
    )


def _shut(*places: tuple[float, float], detail: str = "works") -> Feature:
    points = [_lonlat(*place) for place in places]
    if len(points) == 1:
        return _closure({"type": "Point", "coordinates": points[0]}, detail)
    return _closure({"type": "LineString", "coordinates": points}, detail)


class Feed:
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

    def __init__(self, name: str, where: Jurisdiction, records: list[Feature]) -> None:
        self.name, self.source, self.jurisdictions = name, name.replace(".", "_"), (where.id,)
        self.records, self.up = records, True

    def fetch(self, *_: Any) -> AdapterResult:
        return AdapterResult(features=self.records) if self.up else AdapterResult(reason="HTTP 500")


class Desk:
    """Scores a line with some feeds, and again with them as they then are."""

    def __init__(self, tmp: Path, *feeds: Feed) -> None:
        self.tmp, self.feeds = tmp, feeds

    def context(self) -> ScorerContext:
        cache, budget = SqliteCache(offline=True), Budget()
        return ScorerContext(
            layers=FileLayerStore(self.tmp),
            rasters=FileRasterStore(self.tmp),
            cache=cache,
            clock=FrozenClock(START),
            coverage=CoverageManifest(),
            profile=load_defaults(),
            budget=budget,
            features=AdapterRegistry(cache, budget, adapters=list(self.feeds)),  # type: ignore[arg-type]
        )

    def first(self, route: Route) -> Plan:
        request = PlanRequest(mode="repair", date=START.date(), start_time=START.time())
        ctx, manifest = self.context(), Manifest()
        scored = score_once(route, request, ctx, start_at=START, manifest=manifest)
        return build_plan(
            scored, request, profile=ctx.profile, coverage=scored.coverage, manifest=manifest
        )

    def again(self, plan: Plan, route: Route | None = None, **more: Any) -> Plan:
        asked = {"only": set(SCORERS), "start_at": START, **more}
        return rescore_plan(plan, self.context(), route=route, **asked).plan


@pytest.fixture(autouse=True)
def only_closures(monkeypatch: pytest.MonkeyPatch) -> None:
    load = {SCORERS["closures"]: real_closures}
    monkeypatch.setattr(
        registry, "load_scorer", lambda path: load.get(path, lambda *_: unavailable("x", "none"))
    )
    scan = JurisdictionScan([CA, SF], boundaries_checked=True, parks_checked=True)
    monkeypatch.setattr(closures_module, "route_jurisdictions", lambda *_: scan)


def _flags(plan: Plan) -> list[Flag]:
    return plan.result("closures").flags  # type: ignore[union-attr]


def _six(plan: Plan) -> str:
    return next(c.status for c in plan.verify.results if c.number == 6)  # type: ignore[union-attr]


def _round(plan: Plan, start: float, end: float, off: float = 150.0) -> Route:
    """The line with a stretch of it moved off the street."""
    ground = [p for p in plan.route.points if start <= p.cum_dist_m <= end]
    raw = [(p.lat + off * NORTH, p.lon, None) for p in ground]
    return splice(plan.route, start, end, Route(id="n", points=normalize(raw)))


OUT_AND_BACK = _along(0, 1000) + _along(1000, 0)[1:]


# --- all of the ground -----------------------------------------------------------------------


@pytest.mark.parametrize("span", [(400, 600), (1400, 1600)], ids=["way out", "way back"])
def test_a_closure_on_an_out_and_back_is_on_both_ways(tmp_path: Path, span: Any) -> None:
    feed = Feed("city.sf", SF, [_shut((500, 0))])
    desk = Desk(tmp_path, feed)
    plan = desk.first(_route(OUT_AND_BACK))
    feed.up = False
    once = desk.again(plan, _round(plan, *span))
    assert len(_flags(once)) == 1
    ends = [(900, 1100), (100, 300)]  # what is left of the line where nothing is shut
    assert len(_flags(desk.again(once, _round(once, *ends[span[0] == 1400])))) == 1


def test_a_closure_goes_when_the_line_has_left_it_on_both_ways(tmp_path: Path) -> None:
    feed = Feed("city.sf", SF, [_shut((500, 0))])
    desk = Desk(tmp_path, feed)
    plan = desk.first(_route(OUT_AND_BACK))
    feed.up = False
    once = desk.again(plan, _round(plan, 1400, 1600))
    gone = desk.again(once, _round(once, 400, 600))
    assert _flags(gone) == [] and _six(gone) == "skipped"


def test_a_shut_street_left_and_joined_again_is_shut_on_both_sides(tmp_path: Path) -> None:
    feed = Feed("city.sf", SF, [_shut((0, 0), (2000, 0))])
    desk = Desk(tmp_path, feed)
    street = [(x, 55.0 if x == 520 else y) for x, y in _along(0, 2000)]
    plan = desk.first(_route(street))
    assert _six(plan) == "failed"
    feed.up = False
    once = desk.again(plan, _round(plan, 0.5, 495))
    assert len(_flags(once)) == 1 and _six(once) == "failed"


def test_ground_left_of_a_shut_street_is_not_whittled_to_one_stretch(tmp_path: Path) -> None:
    feed = Feed("city.sf", SF, [_shut((0, 0), (2000, 0))])
    desk = Desk(tmp_path, feed)
    plan = desk.first(_route(_along(0, 380) + _along(400, 800, 80) + _along(820, 1600)))
    feed.up = False
    for span in ((560, 640), (100, 300), (1000, 1200)):
        plan = desk.again(plan, _round(plan, *span))
        assert _six(plan) == "failed", span


def test_a_closed_area_is_all_of_the_line_inside_it(tmp_path: Path) -> None:
    ring = [(100, -300), (1000, -300), (1000, 300), (100, 300), (100, -300)]
    area = {"type": "Polygon", "coordinates": [[_lonlat(*p) for p in ring]]}
    feed = Feed("city.sf", SF, [_closure(area)])
    desk = Desk(tmp_path, feed)
    plan = desk.first(_route(_along(0, 1600)))
    assert len(_flags(plan)) == 1
    feed.up = False
    for span in ((50, 400), (800, 1200)):
        plan = desk.again(plan, _round(plan, *span, off=600.0))
        assert len(_flags(plan)) == 1, span


# --- every source that says it ---------------------------------------------------------------


@pytest.mark.parametrize("quiet", [0, 1], ids=["city quiet", "state quiet"])
def test_a_record_two_feeds_publish_waits_for_each_of_them(tmp_path: Path, quiet: int) -> None:
    shut = _shut((400, 0), (600, 0))
    feeds = [Feed("city.sf", SF, [shut]), Feed("wzdx.state", CA, [shut])]
    desk = Desk(tmp_path, *feeds)
    plan = desk.first(_route(_along(0, 1600)))
    silent, other = feeds[quiet], feeds[1 - quiet]
    silent.up = False
    plan = desk.again(plan)
    (flag,) = _flags(plan)
    assert set(flag.sources) == {"city.sf", "wzdx.state"}
    other.records = []
    plan = desk.again(plan)
    (flag,) = _flags(plan)
    assert flag.sources == (silent.name,), "the other has said it is gone"
    assert _six(plan) == "failed"
    silent.up, silent.records, other.up = True, [], False
    plan = desk.again(plan)
    assert _flags(plan) == [] and _six(plan) == "skipped"
    other.up = True
    assert _six(desk.again(plan)) == "passed"


def _one_side_each(desk: Desk, city: Feed, state: Feed) -> Plan:
    """The street is shut from 100 to 1300 m. The city was quiet while the line went round all of
    it but the last 100 m, and still is; the state answers for a line back on the first 400 m."""
    plan = desk.first(_route(_along(0, 1600)))
    city.up = state.up = False
    plan = desk.again(plan, _round(plan, 50, 1200))
    state.up = True
    return desk.again(plan, _route(_along(0, 500) + _along(500, 1280, 150.0) + _along(1280, 1600)))


def test_a_record_kept_on_one_side_of_a_detour_and_read_again_on_the_other_is_one(
    tmp_path: Path,
) -> None:
    shut = _shut((100, 0), (1300, 0))
    city, state = Feed("city.sf", SF, [shut]), Feed("wzdx.state", CA, [shut])
    desk = Desk(tmp_path, city, state)
    plan = _one_side_each(desk, city, state)
    (flag,) = _flags(plan)
    assert set(flag.sources) == {"city.sf", "wzdx.state"} and flag.measured_for is None
    city.up = True
    (afresh,) = _flags(desk.first(plan.route))
    assert flag.ground_m == afresh.ground_m and flag.reason_code == afresh.reason_code
    # It is the city's word still when the state takes its own back.
    city.up, state.records = False, []
    (flag,) = _flags(desk.again(plan))
    assert flag.sources == ("city.sf",) and _six(desk.again(plan)) == "failed"
    city.up, city.records = True, []
    assert _flags(desk.again(plan)) == []


def test_a_closure_only_the_silent_city_may_fail_a_route_with_still_does(tmp_path: Path) -> None:
    """An aggregator says the same with less behind it. Its answer is not a reason to run there."""
    shut = _shut((100, 0), (1300, 0))
    city = Feed("city.sf", SF, [shut])
    state = Feed("wzdx.state", CA, [shut.model_copy(update={"tier": 3, "confidence": 0.6})])
    plan = Desk(tmp_path, city, state).first(_route(_along(0, 1600)))
    (flag,) = _flags(plan)
    assert flag.reason_code == "closed_to_pedestrians", "whichever of them was asked first"
    city.up = False
    after = Desk(tmp_path, city, state).again(plan)
    (flag,) = _flags(after)
    assert flag.reason_code == "closed_to_pedestrians" and flag.measured_for == START
    assert _six(after) == "failed"


def test_points_near_one_stretch_are_one_note_whoever_gave_them(tmp_path: Path) -> None:
    """The city's sewer was on its own note and on the one kept from when the state gave a culvert
    beside it. A first scoring has one note for them all."""
    sewer, culvert, gas, paving = (
        _shut(at, detail=detail)
        for at, detail in (
            ((500, 100), "sewer"),
            ((520, 90), "culvert"),
            ((540, 110), "gas main"),
            ((560, 120), "paving"),
        )
    )
    city = Feed("city.sf", SF, [sewer, gas])
    state = Feed("wzdx.state", CA, [sewer, culvert])
    desk = Desk(tmp_path, city, state)
    (first,) = _flags(plan := desk.first(_route(_along(0, 1600))))
    for quiet in (city, state):
        quiet.up = False
        (flag,) = _flags(desk.again(plan))
        assert (flag.detail, flag.about, flag.ground_m) == (
            first.detail,
            first.about,
            first.ground_m,
        )
        assert set(flag.sources) == {"city.sf", "wzdx.state"} and flag.measured_for == START
        quiet.up = True
    # Another since then: neither note has all four.
    city.up, state.records = False, [sewer, culvert, paving]
    (flag,) = _flags(plan := desk.again(plan))
    assert "culvert" in (flag.detail or "") and "; 3 more like it" in (flag.detail or "")
    # The state has taken all of its own back, and the city is still not heard.
    state.records = []
    (flag,) = _flags(plan := desk.again(plan))
    assert flag.sources == ("city.sf",)
    city.up = True
    (flag,) = _flags(desk.again(plan))
    assert "sewer" in (flag.detail or "") and "; 1 more like it" in (flag.detail or "")


def test_a_point_a_detour_comes_close_to_is_not_told_of_twice(tmp_path: Path) -> None:
    """It has a flag of its own then. The note kept for the silent city went on naming it, as the
    city's, and the city's own point was named nowhere."""
    culvert = _shut((440, 110), detail="culvert")
    past_it = _route(_along(0, 400) + _along(400, 700, 150.0) + _along(700, 1600))
    for off, named in ((-90, "sewer"), (-130, "culvert")):
        sewer = _shut((390, off), detail="sewer")
        city, state = Feed("city.sf", SF, [sewer]), Feed("wzdx.state", CA, [culvert])
        desk = Desk(tmp_path, city, state)
        (note,) = _flags(plan := desk.first(_route(_along(0, 1600))))
        assert (note.detail or "").startswith(named) and "; 1 more like it" in (note.detail or "")
        # The detour is near enough to the state's point for a flag of its own.
        city.up = False
        own, kept = sorted(_flags(desk.again(plan, past_it)), key=lambda f: f.reason_code)
        assert (own.about, own.reason_code) == (culvert.identity, "closure_nearby")
        assert (kept.about, kept.reason_code) == (sewer.identity, "closure_point_nearby")
        assert kept.sources == ("city.sf",) and "more like it" not in (kept.detail or "")
        told = "sewer" if named == "sewer" else "another closure"
        assert (kept.detail or "").startswith(told)


def test_points_the_new_answer_has_all_of_are_the_new_note(tmp_path: Path) -> None:
    sewer, culvert = _shut((500, 100), detail="sewer"), _shut((520, 90), detail="culvert")
    city, state = Feed("city.sf", SF, [sewer]), Feed("wzdx.state", CA, [])
    desk = Desk(tmp_path, city, state)
    plan = desk.first(_route(_along(0, 1600)))
    city.up, state.records = False, [sewer, culvert]
    (flag,) = _flags(desk.again(plan))
    assert "culvert" in (flag.detail or "") and "; 1 more like it" in (flag.detail or "")
    assert set(flag.sources) == {"city.sf", "wzdx.state"} and flag.measured_for is None


def test_two_closures_on_one_street_are_two_however_alike(tmp_path: Path) -> None:
    """The city's is kept and the state's is another record, a kilometre on."""
    city = Feed("city.sf", SF, [_shut((100, 0), (300, 0))])
    state = Feed("wzdx.state", CA, [_shut((1100, 0), (1300, 0))])
    desk = Desk(tmp_path, city, state)
    plan = desk.first(_route(_along(0, 1600)))
    city.up = False
    assert len(_flags(desk.again(plan))) == 2


def test_a_route_wholly_inside_a_closed_area_is_flagged_for_all_of_it(tmp_path: Path) -> None:
    ring = [(-900, -900), (2500, -900), (2500, 900), (-900, 900), (-900, -900)]
    area = {"type": "Polygon", "coordinates": [[_lonlat(*p) for p in ring]]}
    plan = Desk(tmp_path, Feed("city.sf", SF, [_closure(area)])).first(_route(_along(0, 1600)))
    (flag,) = _flags(plan)
    ((start, end),) = flag.ground_m
    assert (start, end) == pytest.approx((0.0, plan.route.length_m), abs=1.0)


# --- a line with laps ------------------------------------------------------------------------


def test_a_block_taken_out_of_one_lap_leaves_the_rest_of_that_lap(tmp_path: Path) -> None:
    """The rest of the first lap was taken for the third, and what was on it went unsaid."""
    feed = Feed("city.sf", SF, [_shut((800, 0), (900, 0))])
    desk = Desk(tmp_path, feed)
    plan = desk.first(_route(OUT_AND_BACK + _along(0, 1000)[1:]))
    assert len(_flags(plan)[0].ground_m) == 3
    feed.up = False
    way_out = _round(plan, 300, 500)
    more = way_out.length_m - plan.route.length_m
    both = plan.model_copy(update={"route": way_out})
    once = desk.again(plan, _round(both, 2300 + more, 2500 + more))
    (flag,) = _flags(once)
    middles = [sum(span) / 2 for span in flag.ground_m]
    assert middles == pytest.approx([850 + more, 1150 + more, 2850 + 2 * more], abs=15.0)


def test_a_lap_added_past_a_shut_street_meets_it_again(tmp_path: Path) -> None:
    feed = Feed("city.sf", SF, [_shut((500, 0))])
    desk = Desk(tmp_path, feed)
    plan = desk.first(_route(OUT_AND_BACK))
    feed.up = False
    laps = desk.again(plan, _route(OUT_AND_BACK + _along(0, 1000)[1:]))
    (flag,) = _flags(laps)
    assert len(flag.ground_m) == 3
    # And round it on both of the first two, it is still met on the last.
    once = desk.again(laps, _round(laps, 1400, 1600))
    assert len(_flags(desk.again(once, _round(once, 400, 600)))) == 1


# --- who is still waited for -----------------------------------------------------------------


def test_a_feed_is_waited_for_through_two_passes_that_could_not_ask_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second failed for the reason the first did, and that was taken for no news."""
    city = Feed("city.sf", SF, [])
    desk = Desk(tmp_path, city, Feed("wzdx.state", CA, []))
    plan = desk.first(_route(_along(0, 1600)))
    assert _six(plan) == "passed"
    with monkeypatch.context() as patch:
        nowhere = JurisdictionScan([], parks_checked=True, reasons=["no boundaries layer"])
        patch.setattr(closures_module, "route_jurisdictions", lambda *_: nowhere)
        # Edited each time, all of it, so that no kept measurement says who was asked.
        plan = desk.again(plan, _route(_along(0, 1600, 200)))
        plan = desk.again(plan, _route(_along(0, 1600, 400)))
        assert _six(plan) == "skipped"
    city.up = False
    plan = desk.again(plan)
    assert _six(plan) == "skipped", "the city has not been heard since"
    city.up = True
    assert _six(desk.again(plan)) == "passed"


def _as_main_stored(plan: Plan) -> Plan:
    """A plan from before a flag named its sources and an answer named its adapters."""
    plan = Plan.model_validate_json(plan.model_dump_json())
    for result in plan.results:
        unnamed: dict[str, Any] = {"sources": (), "about": None, "ground_m": ()}
        result.flags = [f.model_copy(update=unnamed) for f in result.flags]
        result.coverage = [
            c.model_copy(update={"answered": (), "silent": ()}) for c in result.coverage
        ]
    return plan


@pytest.mark.parametrize("quiet", [0, 1])
@pytest.mark.parametrize("starts", [100.0, 120.0])
def test_a_flag_stored_without_a_source_waits_for_the_feed_that_is_down(
    tmp_path: Path, quiet: int, starts: float
) -> None:
    """Another feed's record that reads the same is not the silent one's word (review 47)."""
    feeds = [
        Feed("city.sf", SF, [_shut((100, 0), (900, 0), detail="water main")]),
        Feed("wzdx.state", CA, [_shut((starts, 0), (900, 0), detail="water main")]),
    ]
    desk = Desk(tmp_path, *feeds)
    plan = _as_main_stored(desk.first(_route(_along(0, 1600))))

    feeds[quiet].up = False
    plan = desk.again(plan)
    feeds[1 - quiet].records = []
    for _ in range(2):
        plan = desk.again(plan)
        assert any(a <= 500 <= b for f in _flags(plan) for a, b in f.ground_m)

    feeds[quiet].up, feeds[quiet].records = True, []
    assert _flags(desk.again(plan)) == []
