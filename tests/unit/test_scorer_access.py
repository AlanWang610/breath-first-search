"""The three adapter-fed scorers (scope 7.6, 7.10; ADR 0013).

Every feature here is hand-built, so what is tested is the *rule* rather than any feed's
behaviour - which is the split the contract tests exist for. The rules worth this much
attention are the five gates between a work zone and a hard flag, because check 6 fails a
route on one and the data that would trip it is real: Maricopa County's live feed carries
115 work zones, most of them lane closures on highways no pedestrian is on, and one of them
runs from 2024 to 2028.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import pytest

from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.geo.segments import segment_route
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.features import Feature, FeatureSet, JurisdictionAnswer
from longrun.core.models.geometry import Route
from longrun.core.models.measurement import FlagKind, Tier
from longrun.core.models.profile import PreferenceProfile
from longrun.core.plan.warnings import CLOSED_SAID, closed_first
from longrun.core.scorers import access_hours as ah
from longrun.core.scorers import closures as cl
from longrun.core.scorers import trail_status as ts

START = datetime(2026, 9, 15, 7, 0)

# An east-west route along a line of latitude, so "parallel" is due east and "across" is
# due north - the geometry stays checkable by eye.
LAT = 37.7955


def _route(points: int = 40, span_deg: float = 0.02) -> Route:
    from longrun.core.geo.gpx import normalize

    return Route(
        id="r",
        points=normalize(
            [(LAT, -122.40 + i * span_deg / (points - 1), None) for i in range(points)]
        ),
    )


def _feature(**kwargs: Any) -> Feature:
    base: dict[str, Any] = {
        "kind": "closures",
        "category": "all-lanes-closed",
        "geometry": {},
        "tier": 1,
        "confidence": 0.95,
        "start": START - timedelta(days=1),
        "end": START + timedelta(days=1),
    }
    return Feature(**{**base, **kwargs})


def _along(lon0: float = -122.395, lon1: float = -122.392) -> dict[str, Any]:
    """A line running along the route, at its latitude."""
    return {"type": "LineString", "coordinates": [[lon0, LAT], [lon1, LAT]]}


def _across(lon: float = -122.395) -> dict[str, Any]:
    """A cross-street: same place, ninety degrees off."""
    return {"type": "LineString", "coordinates": [[lon, LAT - 0.002], [lon, LAT + 0.002]]}


class StubSource:
    """A `FeatureSource` that returns what the test hands it."""

    def __init__(self, features: list[Feature], answers: list[JurisdictionAnswer] | None = None):
        self._features = features
        self._answers = answers

    def fetch(self, kind: Any, jurisdictions: Any, polygon: Any, day: date) -> FeatureSet:
        answers = self._answers or [
            JurisdictionAnswer(
                jurisdiction=j.id,
                name=j.name,
                kind=kind,
                checked=True,
                tier=1,
                adapter="stub",
                own_roads=True,
            )
            for j in jurisdictions
        ]
        return FeatureSet.from_answers([f for f in self._features if f.kind == kind], answers)

    def adapters_for(self, kind: Any, jurisdiction: Any) -> list[Any]:
        return []


@pytest.fixture
def ctx_factory(tmp_path: Any) -> Any:
    """A context over a fixture directory the test writes boundaries and parks into."""

    def build(features: list[Feature] | None = None, *, layers: Any = None) -> ScorerContext:
        with SqliteCache() as cache:
            return ScorerContext(
                layers=layers if layers is not None else FileLayerStore(tmp_path),
                rasters=FileRasterStore(tmp_path),
                cache=cache,
                clock=FrozenClock(START),
                coverage=CoverageManifest(),
                profile=PreferenceProfile(),
                budget=Budget(),
                features=StubSource(features) if features is not None else None,
            )

    return build


def _write_boundaries(directory: Any) -> None:
    import json

    directory.mkdir(parents=True, exist_ok=True)
    (directory / "boundaries.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {
                            "geoid": geoid,
                            "level": level,
                            "name": label,
                            "statefp": "06",
                        },
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [-122.50, 37.70],
                                    [-122.30, 37.70],
                                    [-122.30, 37.85],
                                    [-122.50, 37.85],
                                    [-122.50, 37.70],
                                ]
                            ],
                        },
                    }
                    # Two, so "partial coverage" has something to be partial about: a county
                    # and the city inside it is the ordinary shape of a US street route.
                    for geoid, level, label in (
                        ("06075", "county", "San Francisco County"),
                        ("0667000", "place", "San Francisco"),
                    )
                ],
            }
        ),
        encoding="utf-8",
    )


# --- ADR 0013 gate 1: pedestrian passage ------------------------------------


def test_all_lanes_closed_blocks_pedestrians() -> None:
    assert cl.blocks_pedestrians(_feature(category="all-lanes-closed"))


def test_some_lanes_closed_does_not() -> None:
    """Most of Maricopa's 115 work zones. A rule that treated these as impassable would
    hard-flag almost every Phoenix route, which is indistinguishable from flagging none."""
    assert not cl.blocks_pedestrians(_feature(category="some-lanes-closed"))


def test_a_sidewalk_closure_described_in_prose_is_caught() -> None:
    """WZDx has no pedestrian-impact field, so a feed that closes a footway says so in the
    description or not at all."""
    assert cl.blocks_pedestrians(
        _feature(category="some-lanes-closed", detail="Sidewalk closed, use other side")
    )


# --- ADR 0013 gate 2: along the route, not across it ------------------------


def test_a_closure_running_along_the_route_is_parallel() -> None:
    route = _route()
    frame = cl.RouteFrame(route)
    parallel, offset_m, _ = cl.runs_along(_feature(geometry=_along()), frame)
    assert parallel and offset_m < cl.CLOSURE_BUFFER_M


def test_a_cross_street_closure_is_not_parallel() -> None:
    """The gate doing the most work. You can get across a work zone on a cross-street; you
    cannot get through four hundred metres of closed sidewalk."""
    route = _route()
    frame = cl.RouteFrame(route)
    parallel, offset_m, _ = cl.runs_along(_feature(geometry=_across()), frame)
    assert not parallel
    assert offset_m < cl.CLOSURE_BUFFER_M, "it does touch the route - that is the point"


def test_a_closure_digitised_backwards_is_still_parallel() -> None:
    """A line is undirected. A 180-degree bearing difference is the same piece of ground,
    and treating it as perpendicular would silently drop half of every feed."""
    route = _route()
    frame = cl.RouteFrame(route)
    backwards = _feature(geometry=_along(lon0=-122.392, lon1=-122.395))
    assert cl.runs_along(backwards, frame)[0]


def test_a_closure_far_from_the_route_is_not_on_it() -> None:
    route = _route()
    frame = cl.RouteFrame(route)
    far = _feature(
        geometry={"type": "LineString", "coordinates": [[-122.395, 37.85], [-122.39, 37.85]]}
    )
    parallel, offset_m, _ = cl.runs_along(far, frame)
    assert not parallel and offset_m > 1000


def test_a_single_point_closure_is_placed_but_never_parallel() -> None:
    """A point has no bearing. Counting it parallel is how one reported incident would shut
    a route down."""
    route = _route()
    frame = cl.RouteFrame(route)
    point = _feature(geometry={"type": "Point", "coordinates": [-122.395, LAT]})
    parallel, offset_m, _ = cl.runs_along(point, frame)
    assert not parallel and offset_m < cl.CLOSURE_BUFFER_M


def test_geometry_type_does_not_matter() -> None:
    """A feed that switches LineString for MultiLineString between releases must not go
    silent - which is what a type-switch on `geometry["type"]` would do."""
    route = _route()
    frame = cl.RouteFrame(route)
    multi = _feature(
        geometry={"type": "MultiLineString", "coordinates": [[[-122.395, LAT], [-122.392, LAT]]]}
    )
    assert cl.runs_along(multi, frame)[0]


def _shut_point(north_m: float, **kwargs: Any) -> Feature:
    at = [-122.395, LAT + north_m / 111_320.0]
    return _feature(
        **{
            "geometry": {"type": "Point", "coordinates": at},
            "tier": 2,
            "confidence": 0.75,
            "category": "road-closure",
            "detail": "US 23 total closure",
            **kwargs,
        }
    )


def test_a_closure_given_as_a_point_near_the_route_is_told_and_not_overstated(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """Michigan, New Mexico and Oklahoma publish a closed highway as one coordinate. Past the
    buffer it was dropped, under a coverage line that said the state had been checked."""
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    near = [_shut_point(230), _shut_point(300, detail="M 14 total closure")]
    etas = [START] * len(route.points)
    result = cl.closures(route, segments, ctx_factory(near), etas)
    (flag,) = result.flags
    assert (flag.reason_code, flag.kind) == ("closure_point_nearby", FlagKind.SOFT)
    assert flag.severity < cl.SOFT_SEVERITY * 0.75
    assert "US 23 total closure" in flag.detail and "m from the route" in flag.detail
    assert "may or may not reach the route" in flag.detail and "1 more" in flag.detail


def test_a_point_that_is_far_over_or_only_some_lanes_is_not_told(
    ctx_factory: Any, tmp_path: Any
) -> None:
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    quiet = [
        _shut_point(cl.POINT_REACH_M + 60),
        _shut_point(230, category="some-lanes-closed"),
        _shut_point(230, end=START - timedelta(hours=8)),
    ]
    etas = [START] * len(route.points)
    assert cl.closures(route, segments, ctx_factory(quiet), etas).flags == []


# --- ADR 0013 gate 4: standing conditions -----------------------------------


def test_a_four_year_work_zone_is_a_standing_condition() -> None:
    """Maricopa's feed carries one running 2024-10-22 to 2028-06-16. It is either stale or a
    permanent reconfiguration OSM has already absorbed; either way it is not an event."""
    assert cl.is_standing_condition(
        _feature(start=datetime(2024, 10, 22), end=datetime(2028, 6, 16))
    )


def test_a_two_week_closure_is_an_event() -> None:
    assert not cl.is_standing_condition(
        _feature(start=START - timedelta(days=2), end=START + timedelta(days=12))
    )


def test_an_open_ended_closure_counts_as_standing() -> None:
    """No end date is a statement that nobody knows when it lifts."""
    assert cl.is_standing_condition(_feature(start=START, end=None))


# --- ADR 0013 gate 5, and the arithmetic that makes tier 4 safe -------------


def test_a_tier_four_extraction_can_never_hard_flag() -> None:
    """The load-bearing consequence. `MAX_EXTRACTION_CONFIDENCE` is 0.5 and
    `HARD_FLAG_CONFIDENCE` is 0.8, so this holds by arithmetic rather than by care: a
    verification gate trippable by a model reading a PDF is worse than no gate."""
    from longrun.core.models.features import MAX_EXTRACTION_CONFIDENCE

    assert MAX_EXTRACTION_CONFIDENCE < cl.HARD_FLAG_CONFIDENCE
    best_possible = _feature(tier=4, confidence=MAX_EXTRACTION_CONFIDENCE, geometry=_along())
    assert not cl.is_hard(best_possible, parallel=True, when=START)


def test_a_tier_three_portal_can_never_hard_flag() -> None:
    assert not cl.is_hard(
        _feature(tier=3, confidence=0.99, geometry=_along()), parallel=True, when=START
    )


def test_a_confident_tier_one_feed_can() -> None:
    assert cl.is_hard(_feature(geometry=_along()), parallel=True, when=START)


def test_a_low_confidence_tier_one_feed_cannot() -> None:
    assert not cl.is_hard(_feature(confidence=0.6, geometry=_along()), parallel=True, when=START)


# --- the scorer end to end ---------------------------------------------------


def test_a_closure_along_the_route_hard_flags(ctx_factory: Any, tmp_path: Any) -> None:
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    ctx = ctx_factory([_feature(geometry=_along())])
    result = cl.closures(route, segments, ctx, [START] * len(segments))
    hard = [f for f in result.flags if f.kind is FlagKind.HARD]
    assert len(hard) == 1
    assert hard[0].tier is Tier.SAFETY and hard[0].severity == 1.0
    assert hard[0].reason_code == "closed_to_pedestrians"


def test_a_closure_is_read_at_the_runners_arrival_there_not_at_an_earlier_point(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """ADR 0013 gate 3, with ETAs that actually move (M18).

    The ETA list is one per route *point*. The scorer used to index it by *segment*
    number, so a closure near the finish of this 40-point route was read at roughly
    point 8's arrival - two and a half hours early - and a work zone that lifts at 10:00
    hard-flagged a runner who reaches it at 12:40.
    """
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    etas = [START + timedelta(minutes=10 * i) for i in range(len(route.points))]
    # 10:00 local in San Francisco in September, as the naive UTC a window is stored in.
    lifts = datetime(2026, 9, 15, 17, 0)
    late = _feature(geometry=_along(-122.3825, -122.3815), end=lifts)
    result = cl.closures(route, segments, ctx_factory([late]), etas)
    assert [f.kind for f in result.flags] == [FlagKind.SOFT]
    assert result.flags[0].reason_code == "closure_nearby"

    # The same work zone near the start is met at 07:10, while it is still in force.
    early = _feature(geometry=_along(-122.3990, -122.3980), end=lifts)
    result = cl.closures(route, segments, ctx_factory([early]), etas)
    assert [f.kind for f in result.flags] == [FlagKind.HARD]


def test_a_closure_from_a_midnight_to_the_same_one_is_for_that_day(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """Phoenix's two feeds write a one-day closure so, a parade among them. A run that morning
    began after its end, and was told nothing."""
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    etas = [START + timedelta(minutes=5 * i) for i in range(len(route.points))]
    midnight = datetime(START.year, START.month, START.day) + timedelta(hours=7)  # in UTC

    def told(at: datetime, **more: Any) -> list[Any]:
        ctx = ctx_factory([_feature(geometry=_along(), start=at, end=at, **more)])
        return cl.closures(route, segments, ctx, etas).flags

    (shut,) = told(midnight)
    assert shut.kind is FlagKind.HARD and f"on {START:%Y-%m-%d} (" in shut.detail
    (beside,) = told(midnight, category="some-lanes-closed")
    assert beside.reason_code == "closure_nearby"
    for days in (-1, 1):
        assert told(midnight + timedelta(days=days)) == []
    # At any other hour it is a record that is over as it begins.
    assert told(midnight + timedelta(hours=3)) == []


def test_works_that_are_over_or_begin_after_the_finish_are_not_told_of(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """Phoenix still publishes a sidewalk closed on Mill Avenue in September 2024, in two feeds,
    and the sheet of a run in December 2026 listed it twice among what is wrong with the line."""
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    etas = [START + timedelta(minutes=10 * i) for i in range(len(route.points))]
    along = _along(-122.3825, -122.3815)
    began, done = START + timedelta(hours=7), START + timedelta(hours=7, minutes=390)

    def told(start: datetime | None, end: datetime | None) -> list[Any]:
        ctx = ctx_factory([_feature(geometry=along, start=start, end=end)])
        return cl.closures(route, segments, ctx, etas).flags

    def flagged(start: datetime | None, end: datetime | None) -> int:
        return len(told(start, end))

    hour, minute = timedelta(hours=1), timedelta(minutes=1)
    assert flagged(began - 90 * 24 * hour, began - 60 * 24 * hour) == 0
    # Runners are late and works overrun: close by, it is told of, and how close.
    assert flagged(done + 2 * hour + minute, done + 9 * hour) == 0
    assert flagged(began - 9 * hour, began - hour - minute) == 0
    (later,) = told(done + 2 * hour, done + 90 * hour)
    assert later.kind is FlagKind.SOFT and later.reason_code == "closure_nearby"
    assert f"begins 120 min after the finish, at {etas[-1] + 2 * hour:%H:%M}" in later.detail
    (before,) = told(began - 9 * hour, began - 20 * minute)
    assert before.kind is FlagKind.SOFT
    assert f"ends 20 min before the start, at {etas[0] - 20 * minute:%H:%M}" in before.detail
    # Shut for a part of the run is something to know, wherever the runner is by then.
    assert flagged(began - 9 * hour, began + hour / 2) == 1
    assert flagged(None, None) == 1
    # And with no clock to read it by, it cannot be left out.
    ctx = ctx_factory([_feature(geometry=along, start=began - 9 * hour, end=began - 2 * hour)])
    assert len(cl.closures(route, segments, ctx).flags) == 1


def test_a_closure_about_a_whole_jurisdiction_is_a_note_never_a_failure(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """A portal or a page says "every trail in the county is closed through the 30th" and
    names no place. It was dropped as off-route, so the jurisdiction read as checked and
    the sheet said nothing (M18). Now it is one soft route-level note - and check 6, which
    reads hard flags, cannot see it at any tier or confidence."""
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    route = _route()
    segments = segment_route(route)
    county_wide = _feature(
        geometry={}, tier=3, confidence=1.0, category="full-closure", jurisdiction="county"
    )
    result = cl.closures(route, segments, ctx_factory([county_wide]), [START] * len(segments))
    assert [(f.kind, f.segment_id, f.reason_code) for f in result.flags] == [
        (FlagKind.SOFT, "route", "closure_jurisdiction_wide")
    ]
    assert "all of county" in (result.flags[0].detail or "")
    assert _summary(result)["jurisdiction_wide_closures"] == 1
    assert _check6(result).status == "passed"


def test_a_tier_four_reading_is_a_jurisdiction_wide_note(ctx_factory: Any, tmp_path: Any) -> None:
    """Every tier-4 record has no geometry (M22.3): a page names a jurisdiction and a place
    in it, never a coordinate. So a reading reaches this note rather than being dropped as
    off-route - soft, on no segment, and invisible to check 6 at any confidence."""
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    read = _feature(
        geometry={}, tier=4, confidence=0.3, category="extracted", jurisdiction="county"
    )
    result = cl.closures(route, segments, ctx_factory([read]), [START] * len(segments))
    assert [(f.kind, f.segment_id, f.reason_code) for f in result.flags] == [
        (FlagKind.SOFT, "route", "closure_jurisdiction_wide")
    ]
    assert "tier 4" in (result.flags[0].detail or "")


def test_a_feed_record_with_no_geometry_is_still_dropped(ctx_factory: Any, tmp_path: Any) -> None:
    """A structured feed does not publish county-wide closures; a tier-1 record with no
    geometry is a fault in the feed, and no route grows a key for it."""
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    result = cl.closures(route, segments, ctx_factory([_feature()]), [START] * len(segments))
    assert not result.flags
    assert "jurisdiction_wide_closures" not in _summary(result)


def test_a_jurisdiction_wide_closure_that_ended_before_the_run_is_not_a_note(
    ctx_factory: Any, tmp_path: Any
) -> None:
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    over = _feature(
        geometry={}, tier=3, start=START - timedelta(days=9), end=START - timedelta(days=2)
    )
    result = cl.closures(route, segments, ctx_factory([over]), [START] * len(segments))
    assert not result.flags


def test_a_cross_street_closure_is_soft(ctx_factory: Any, tmp_path: Any) -> None:
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    ctx = ctx_factory([_feature(geometry=_across())])
    result = cl.closures(route, segments, ctx, [START] * len(segments))
    assert [f.kind for f in result.flags] == [FlagKind.SOFT]
    assert result.flags[0].tier is Tier.COMFORT


def test_confidence_scales_soft_severity(ctx_factory: Any, tmp_path: Any) -> None:
    """The only channel confidence has: `arbitrate` reads no confidence field, so a tier-4
    extraction and a tier-1 feed would otherwise rank identically."""
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    low = ctx_factory([_feature(geometry=_across(), tier=4, confidence=0.4)])
    high = ctx_factory([_feature(geometry=_across(), tier=1, confidence=0.95)])
    a = cl.closures(route, segments, low, [START] * len(segments)).flags[0]
    b = cl.closures(route, segments, high, [START] * len(segments)).flags[0]
    assert a.severity < b.severity


def test_a_closure_that_has_lifted_by_arrival_does_not_hard_flag(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """ADR 0013 gate 3, and the reason it is the segment's ETA rather than the route's date:
    a closure lifting at noon does not block a runner who reaches it at 14:00."""
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    lifted = _feature(
        geometry=_along(), start=START - timedelta(days=2), end=START - timedelta(hours=1)
    )
    result = cl.closures(route, segments, ctx_factory([lifted]), [START] * len(segments))
    assert not [f for f in result.flags if f.kind is FlagKind.HARD]


def test_a_closure_window_is_read_in_utc_against_a_local_eta(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """ADR 0046. A work zone that lifted at 10:00Z has lifted for a runner arriving at
    06:00 in San Francisco, which is 13:00Z. Before M17 the window's offset was dropped and
    the 06:00 ETA compared as if it were UTC, so this closure hard-flagged a route it no
    longer touched - and a closure ending at 14:00Z would have been missed an hour early in
    the other direction."""
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    arrival = datetime(2026, 9, 15, 6, 0)  # local, PDT
    lifted = _feature(
        geometry=_along(),
        start=datetime(2026, 9, 14, 20, 0),
        end=datetime(2026, 9, 15, 10, 0),  # UTC: 03:00 PDT
    )
    still_on = _feature(
        geometry=_along(),
        start=datetime(2026, 9, 14, 20, 0),
        end=datetime(2026, 9, 15, 14, 0),  # UTC: 07:00 PDT
    )
    gone = cl.closures(route, segments, ctx_factory([lifted]), [arrival] * len(segments))
    here = cl.closures(route, segments, ctx_factory([still_on]), [arrival] * len(segments))
    assert not [f for f in gone.flags if f.kind is FlagKind.HARD]
    assert [f for f in here.flags if f.kind is FlagKind.HARD]


def test_coverage_is_recorded_per_jurisdiction(ctx_factory: Any, tmp_path: Any) -> None:
    """What lets check 6 tell a route where every jurisdiction answered from one where two
    of four did - and the first use of `CoverageEntry.jurisdiction`, which has existed
    since M1 and been passed by nothing."""
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    result = cl.closures(route, segments, ctx_factory([]), [START] * len(segments))
    jurisdictional = [c for c in result.coverage if c.jurisdiction]
    assert jurisdictional, "the county the route crosses has to appear by name"
    assert all(c.kind == "closures" for c in result.coverage)


def test_no_registry_is_not_a_clean_sheet(ctx_factory: Any, tmp_path: Any) -> None:
    """The failure this milestone exists to prevent."""
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    result = cl.closures(route, segments, ctx_factory(None), [START] * len(segments))
    assert not result.flags
    assert result.coverage and not any(c.checked for c in result.coverage)


def test_unresolved_boundaries_are_reported_even_when_parks_resolved(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """Street closures are published by DOTs, which register against census boundaries. A
    route that resolved its park agencies and not its boundaries has established almost
    nothing about closures, and five park entries must not imply otherwise."""
    route = _route()
    segments = segment_route(route)  # tmp_path has no boundaries.geojson
    result = cl.closures(route, segments, ctx_factory([]), [START] * len(segments))
    assert any("boundaries" in (c.reason or "") for c in result.coverage)


# --- trail_status -----------------------------------------------------------


def test_trail_alerts_are_soft_and_comfort(ctx_factory: Any, tmp_path: Any) -> None:
    """ADR 0013: a park alert is prose - "muddy", "bridge out", "lion sighted" - and sorting
    the disqualifying from the merely wet is exactly what scope 3.2 forbids a scorer."""
    alert = Feature(
        kind="trail_status",
        category="Closure",
        geometry={},
        tier=3,
        confidence=0.5,
        detail="Trail closed for bridge repair",
    )
    route = _route()
    segments = segment_route(route)
    ctx = ctx_factory([alert])
    # No parks layer, so no agency resolves and nothing is asked - the honest path.
    result = ts.trail_status(route, segments, ctx, [START] * len(segments))
    assert not [f for f in result.flags if f.kind is FlagKind.HARD]


def test_a_park_wide_alert_is_placed_where_the_route_enters_the_park(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """An alert with no geometry was placed at 0 m - the route's start - wherever the park
    was, and timed against the start's ETA. Every tier-4 reading is such an alert (M22.3),
    so the start would have collected all of them. It is placed at the park entry, the rule
    `access_hours` has followed since M18."""
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    route = _route()
    segments = segment_route(route)
    alert = Feature(
        kind="trail_status",
        category="extracted",
        geometry={},
        tier=4,
        confidence=0.3,
        jurisdiction="padus:NPS",
        detail="Big Spring trail closed",
    )
    result = ts.trail_status(route, segments, ctx_factory([alert]), [START] * len(segments))

    assert [f.reason_code for f in result.flags] == ["trail_alert"]
    entry = next(p for p in route.points if p.lon > -122.392)
    placed = next(s for s in segments if s.id == result.flags[0].segment_id)
    assert placed.cum_start_m <= entry.cum_dist_m < placed.cum_start_m + placed.length_m
    assert placed.cum_start_m > 0, "placed at the start, where the park is not"
    assert "park-wide, entered at" in (result.flags[0].detail or "")


def _trail_alert(geometry: dict[str, Any], detail: str = "Order 06-26: trail closed") -> Feature:
    return Feature(
        kind="trail_status",
        category="closure",
        geometry=geometry,
        tier=3,
        confidence=0.7,
        jurisdiction="padus:NPS",
        detail=detail,
    )


def test_a_route_wholly_inside_a_closed_area_meets_it(ctx_factory: Any, tmp_path: Any) -> None:
    """A forest order closes an area, and an area has an inside (ADR 0077). The nearest
    vertex of this one is 11 km away, which is how far off a route in the middle of it was
    measured - so the bigger the closure, the surer it was to be dropped."""
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    route = _route()
    segments = segment_route(route)
    ring = [[-122.5, LAT - 0.1], [-122.3, LAT - 0.1], [-122.3, LAT + 0.1], [-122.5, LAT + 0.1]]
    area = {"type": "Polygon", "coordinates": [[*ring, ring[0]]]}
    result = ts.trail_status(
        route, segments, ctx_factory([_trail_alert(area)]), [START] * len(segments)
    )
    assert [f.segment_id for f in result.flags] == [segments[0].id]
    assert "(0 m from the route" in (result.flags[0].detail or "")

    closed = _feature(geometry=area, tier=3, confidence=0.7)
    found = cl.closures(route, segments, ctx_factory([closed]), [START] * len(segments))
    # And runs in closed ground all the way, by a portal's word.
    assert [f.reason_code for f in found.flags] == ["closed_on_the_line"]
    assert all(f.kind is FlagKind.SOFT for f in found.flags)


def test_a_closed_area_is_placed_where_the_route_enters_it() -> None:
    from longrun.core.scorers._common import RouteFrame

    route = _route()
    ring = [[-122.39, LAT - 0.1], [-122.3, LAT - 0.1], [-122.3, LAT + 0.1], [-122.39, LAT + 0.1]]
    cum_m, offset_m = RouteFrame(route).locate_geometry(
        {"type": "Polygon", "coordinates": [[*ring, ring[0]]]}
    )
    assert offset_m == 0.0
    assert cum_m == pytest.approx(route.length_m / 2, rel=0.02)


def test_the_gap_between_two_parts_of_a_line_is_not_closed() -> None:
    """Joining the parts end to end drew a closure across ground between them."""
    from longrun.core.scorers._common import RouteFrame

    north, south = LAT + 0.01, LAT - 0.01
    parts = [[[-122.39, north], [-122.389, north]], [[-122.39, south], [-122.389, south]]]
    _, offset_m = RouteFrame(_route()).locate_geometry(
        {"type": "MultiLineString", "coordinates": parts}
    )
    assert offset_m == pytest.approx(1110, rel=0.02)


def test_a_trail_drawn_beside_the_route_is_another_trail(ctx_factory: Any, tmp_path: Any) -> None:
    """500 m is the reach of a notice about a park. An agency that draws the closed trail
    has said which one it means."""
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    route = _route()
    segments = segment_route(route)

    def flags(geometry: dict[str, Any]) -> int:
        ctx = ctx_factory([_trail_alert(geometry)])
        return len(ts.trail_status(route, segments, ctx, [START] * len(segments)).flags)

    def line(lat: float) -> dict[str, Any]:
        return {"type": "LineString", "coordinates": [[-122.395, lat], [-122.392, lat]]}

    assert flags(line(LAT)) == 1
    assert flags(line(LAT + 0.002)) == 0  # 220 m
    assert flags({"type": "Point", "coordinates": [-122.395, LAT + 0.002]}) == 1


def test_one_closure_drawn_in_pieces_is_one_notice(ctx_factory: Any, tmp_path: Any) -> None:
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    route = _route()
    segments = segment_route(route)
    pieces = [_trail_alert(_along(lon, lon + 0.001)) for lon in (-122.39, -122.395, -122.385)]
    other = _trail_alert(_along(-122.388, -122.387), detail="Bridge out")
    result = ts.trail_status(
        route, segments, ctx_factory([*pieces, other]), [START] * len(segments)
    )
    assert len(result.flags) == 2
    # And about all three, so that an edit round the first of them does not take it off.
    whole, other_ground = (flag.ground_m for flag in result.flags)
    assert len(whole) == 3 and len(other_ground) == 1
    first = next(s for s in segments if s.id == result.flags[0].segment_id)
    assert first.cum_start_m <= route.length_m * 0.25 <= first.cum_end_m + 50


def test_one_page_for_two_agencies_is_about_the_ground_of_both() -> None:
    from longrun.core.data.jurisdictions import JurisdictionScan

    alert = _feature(
        kind="trail_status",
        tier=4,
        confidence=0.3,
        jurisdiction="padus:OTHF",
        sources=("extraction:padus:OTHF", "extraction:padus:NPS"),
    )
    assert alert.identity == alert.model_copy(update={"jurisdiction": "padus:NPS"}).identity
    scan = JurisdictionScan(
        [], spans={"padus:OTHF": [(100.0, 300.0)], "padus:NPS": [(900.0, 950.0)]}
    )
    ground = ts._ground(alert, ts.RouteFrame(_route()), scan, 100.0)
    assert ground == ((100.0, 300.0), (900.0, 950.0))


def test_a_serious_category_outranks_an_advisory() -> None:
    serious = Feature(kind="trail_status", category="closure", geometry={}, tier=1, confidence=1.0)
    notice = Feature(
        kind="trail_status", category="information", geometry={}, tier=1, confidence=1.0
    )
    assert ts.severity_for(serious) > ts.severity_for(notice)


def test_trail_status_never_produces_a_hard_flag_at_any_confidence() -> None:
    """There is no check 11, so a hard flag here would have no route back to rerouting -
    which is what ADR 0013 defines a hard flag to be."""
    import inspect

    source = inspect.getsource(ts)
    assert "FlagKind.HARD" not in source


def test_access_hours_never_produces_a_hard_flag_at_any_confidence() -> None:
    import inspect

    source = inspect.getsource(ah)
    assert "FlagKind.HARD" not in source


# --- access_hours -----------------------------------------------------------


def _gate(hours: str, **kwargs: Any) -> Feature:
    """A gate on the route at -122.39, managed by the NPS unit `_write_parks` draws."""
    base: dict[str, Any] = {
        "kind": "access_hours",
        "category": "gate",
        "geometry": {"type": "Point", "coordinates": [-122.39, LAT]},
        "tier": 3,
        "confidence": 0.7,
        "jurisdiction": "padus:NPS",
        "name": "Main gate",
        "hours": hours,
    }
    return Feature(**{**base, **kwargs})


def _write_parks(directory: Any, west: float = -122.392, east: float = -122.386) -> None:
    import json

    directory.mkdir(parents=True, exist_ok=True)
    ring = [[west, LAT - 0.003], [east, LAT - 0.003], [east, LAT + 0.003], [west, LAT + 0.003]]
    (directory / "parks.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"agency": "NPS", "agency_type": "FED", "name": "Unit"},
                        "geometry": {"type": "Polygon", "coordinates": [[*ring, ring[0]]]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def test_a_gate_shut_at_arrival_proposes_a_start_shift() -> None:
    """Scope 6.4 files "earliest start (e.g. gate opens)" as a request constraint, and 8.1
    step 7's `start_time_optimizer` is the machinery. A locked gate is bought back by
    starting later, which is why it is soft rather than a reroute demand."""
    assert ah.shift_to_open([_gate("08:30-22:00")], START) == pytest.approx(90.0)


def test_a_gate_already_open_needs_no_shift() -> None:
    assert ah.shift_to_open([_gate("06:00-22:00")], START) is None


def test_a_gate_that_has_already_shut_cannot_be_opened_by_starting_later() -> None:
    """Starting later makes it worse, so there is no shift to propose - and reporting one
    would send `start_time_optimizer` in the wrong direction. Tomorrow's opening is not
    today's shift."""
    assert ah.shift_to_open([_gate("00:00-06:00")], START) is None


def test_the_shift_is_to_the_first_rule_that_opens() -> None:
    rules = [_gate("10:00-12:00"), _gate("08:00-09:00")]
    assert ah.shift_to_open(rules, START) == pytest.approx(60.0)


def test_a_gate_is_open_if_any_of_its_rules_is(ctx_factory: Any, tmp_path: Any) -> None:
    """One gate, two rules. Read one at a time, the morning rule said "closed" at 14:00 of
    a gate the afternoon rule had open (M18)."""
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    route = _route()
    segments = segment_route(route)
    rules = [_gate("06:00-12:00"), _gate("13:00-22:00")]
    afternoon = [START.replace(hour=14)] * len(segments)
    assert not ah.access_hours(route, segments, ctx_factory(rules), afternoon).flags
    lunch = [START.replace(hour=12, minute=30)] * len(segments)
    shut = ah.access_hours(route, segments, ctx_factory(rules), lunch)
    assert [f.reason_code for f in shut.flags] == ["gate_closed_at_eta"]
    assert _summary(shut)["earliest_feasible_start_shift_min"] == pytest.approx(30.0)


def test_a_park_wide_rule_is_read_where_the_route_enters_the_park(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """A rule with no geometry was tested at 0 m - the route's start, at 07:00 - wherever
    the park was. This route enters it at its 17th point, about 09:40 (M18)."""
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    route = _route()
    segments = segment_route(route)
    etas = [START + timedelta(minutes=10 * i) for i in range(len(route.points))]

    open_by_then = _gate("09:00-18:00", geometry={})
    assert not ah.access_hours(route, segments, ctx_factory([open_by_then]), etas).flags

    not_yet = _gate("10:00-18:00", geometry={})
    result = ah.access_hours(route, segments, ctx_factory([not_yet]), etas)
    assert [f.reason_code for f in result.flags] == ["gate_closed_at_eta"]
    assert "park-wide" in (result.flags[0].detail or "")
    entry = next(p for p in route.points if p.lon > -122.392)
    assert [w.cum_dist_m for w in result.waypoints] == [pytest.approx(entry.cum_dist_m)]
    assert _summary(result)["earliest_feasible_start_shift_min"] == pytest.approx(20.0)


def test_a_dated_exception_beats_the_standing_rule(ctx_factory: Any, tmp_path: Any) -> None:
    """NPS publishes a standing rule and dated exceptions. On the exception's day it is the
    exception that holds, whatever the standing rule says."""
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    route = _route()
    segments = segment_route(route)
    etas = [START] * len(segments)
    standing = _gate("24/7", geometry={})
    # 2026-09-15 local in San Francisco, as the naive UTC a validity window is stored in.
    closed_today = _gate(
        "off", geometry={}, start=datetime(2026, 9, 15, 7), end=datetime(2026, 9, 16, 7)
    )
    closed_later = _gate(
        "off", geometry={}, start=datetime(2026, 9, 20, 7), end=datetime(2026, 9, 21, 7)
    )
    today = ah.access_hours(route, segments, ctx_factory([standing, closed_today]), etas)
    assert [f.reason_code for f in today.flags] == ["gate_closed_at_eta"]
    later = ah.access_hours(route, segments, ctx_factory([standing, closed_later]), etas)
    assert not later.flags


def test_a_rule_out_of_season_says_nothing_so_the_gate_is_unknown(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """Summer hours are not a statement about September; with nothing else said, the gate's
    hours are unknown rather than open or shut."""
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    route = _route()
    segments = segment_route(route)
    summer = _gate("06:00-22:00", start=datetime(2026, 6, 1, 7), end=datetime(2026, 9, 1, 7))
    result = ah.access_hours(route, segments, ctx_factory([summer]), [START] * len(segments))
    assert [f.reason_code for f in result.flags] == ["gate_hours_unknown"]


def test_a_sunrise_rule_is_read_against_the_sun_at_the_gate(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """`Sunrise to Sunset` is how NPS posts most park hours. Sunrise in San Francisco on
    2026-09-15 is about 06:52, so a 06:00 arrival waits about fifty minutes."""
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    route = _route()
    segments = segment_route(route)
    dark = [START.replace(hour=6)] * len(segments)
    result = ah.access_hours(route, segments, ctx_factory([_gate("sunrise-sunset")]), dark)
    assert [f.reason_code for f in result.flags] == ["gate_closed_at_eta"]
    assert 45 < _summary(result)["earliest_feasible_start_shift_min"] < 60
    daylight = [START.replace(hour=12)] * len(segments)
    assert not ah.access_hours(
        route, segments, ctx_factory([_gate("sunrise-sunset")]), daylight
    ).flags


# --- check 6: fail > skip > pass (ADR 0013) ---------------------------------


def test_check_six_is_neither_failed_nor_cleared_by_a_page_a_model_read() -> None:
    """M22.7. A tier-4 reading cannot fail a route - its records are soft - and it must not
    clear one: "checked, nothing closed" from a model's reading of a page would have turned
    check 6 from skipped into passed on an unverified tier. A tier-1 answer beside it still
    clears its own jurisdiction; the reading is named as read only at tier 4."""
    from longrun.core.models.coverage import CoverageEntry
    from longrun.core.models.measurement import ScorerResult

    def answered(jurisdiction: str, tier: int) -> CoverageEntry:
        return CoverageEntry(
            source="closures",
            kind="closures",
            checked=True,
            jurisdiction=jurisdiction,
            tier=tier,
            own_roads=True if tier < 4 else None,
        )

    read_only = ScorerResult(name="closures", coverage=[answered("Riverways (padus:NPS)", 4)])
    check = _check6(read_only)
    assert check.status == "skipped"
    assert "only a page was read, and by a model, for the parks of Riverways" in (
        check.detail or ""
    )

    with_a_feed = ScorerResult(
        name="closures",
        coverage=[answered("Missouri (tiger:state:29)", 1), answered("Riverways (padus:NPS)", 4)],
    )
    assert _check6(with_a_feed).status == "skipped"

    feeds_only = ScorerResult(name="closures", coverage=[answered("Missouri (tiger:state:29)", 1)])
    assert _check6(feeds_only).status == "passed"


def _covered(place: str, **said: Any) -> Any:
    from longrun.core.models.coverage import CoverageEntry

    checked = bool(said.get("answered"))
    tier = 1 if checked else None
    return CoverageEntry(
        source="closures",
        kind="closures",
        checked=checked,
        jurisdiction=place,
        tier=tier,
        own_roads=checked or None,
        **said,
    )


def test_check_six_is_not_cleared_by_one_feed_while_another_is_silent() -> None:
    """The state's feed does not carry what only the city's does, so with the city's down
    nobody has said the city closed nothing. It is named once, however many places it covers.
    """
    from longrun.core.models.measurement import ScorerResult

    everybody = ScorerResult(
        name="closures", coverage=[_covered("SF", answered=("city.sf", "wzdx.state"))]
    )
    assert _check6(everybody).status == "passed"

    one_down = ScorerResult(
        name="closures",
        coverage=[
            _covered("San Francisco", answered=("wzdx.state",), silent=("city.sf",)),
            _covered("Daly City", answered=("wzdx.state",), silent=("city.sf",)),
        ],
    )
    check = _check6(one_down)
    assert check.status == "skipped"
    assert check.detail == "not checked for every closure: no answer from city.sf"


def test_check_six_says_which_feed_is_off_for_want_of_a_key_and_where_nobody_answered() -> None:
    """Three things to put right, and each said once."""
    from longrun.core.models.measurement import ScorerResult

    off = {"silent": ("state.511", "city.sf"), "keyless": ("state.511",)}
    result = ScorerResult(
        name="closures",
        coverage=[
            _covered("San Francisco", answered=("wzdx.state",), **off),
            _covered("Daly City", **off),
        ],
    )

    check = _check6(result)

    assert check.status == "skipped"
    assert check.detail == (
        "not checked for every closure: no source answered for Daly City; "
        "no answer from city.sf; switched off, with no key set for it: state.511"
    )


def test_check_six_names_the_place_the_feed_and_the_key_when_nothing_answered() -> None:
    """ "No closure data available for this route" was true, and told nobody what to do."""
    from longrun.core.models.measurement import ScorerResult

    off = _covered(
        "Daly City (tiger:place:0617918)",
        silent=("city.sf", "state.511"),
        keyless=("state.511",),
        needs_key={"state.511": "LONGRUN_511SF_API_KEY"},
    )

    check = _check6(ScorerResult(name="closures", coverage=[off]))

    assert check.status == "skipped"
    assert check.detail == (
        "not checked for any closure: no source answered for Daly City; "
        "no answer from city.sf; switched off, with no key set for it: "
        "state.511 (LONGRUN_511SF_API_KEY)"
    )


def test_check_six_does_not_say_a_place_was_read_and_was_not() -> None:
    """Somebody answered for it, though not well enough to pass a route on."""
    from longrun.core.models.measurement import ScorerResult

    read = _covered("Daly City", answered=("extraction:tiger:place:0617918",)).model_copy(
        update={"tier": 4}
    )
    detail = _check6(ScorerResult(name="closures", coverage=[read])).detail or ""

    assert "no source answered" not in detail
    assert detail.count("Daly City") == 1


def test_check_six_names_a_park_nobody_can_place_once() -> None:
    from longrun.core.data.jurisdictions import UNQUALIFIED
    from longrun.core.models.coverage import CoverageEntry
    from longrun.core.models.measurement import ScorerResult

    nobody = CoverageEntry(
        source="closures", kind="closures", checked=False, reason=f"Rosedale: {UNQUALIFIED}"
    )
    detail = _check6(
        ScorerResult(name="closures", coverage=[nobody, _covered("Rosedale (padus:CITY)")])
    ).detail

    assert detail is not None and detail.count("Rosedale") == 1


def test_an_attempt_skipped_for_its_key_is_told_apart_from_one_that_failed() -> None:
    from longrun.core.models.features import Attempt

    answer = JurisdictionAnswer(
        jurisdiction="tiger:place:0667000",
        kind="closures",
        attempts=(
            Attempt(tier=1, adapter="wzdx.state", outcome="answered"),
            Attempt(tier=1, adapter="city.sf", outcome="failed", reason="HTTP 503"),
            Attempt(tier=2, adapter="state.511", outcome="skipped", reason="no key"),
        ),
    )

    entry = answer.coverage("closures")

    assert entry.answered == ("wzdx.state",)
    assert entry.silent == ("city.sf", "state.511")
    assert entry.keyless == ("state.511",)


def test_a_closure_found_beside_a_silent_feed_still_fails(tmp_path: Any) -> None:
    from longrun.core.models.features import Attempt

    class OneDown(PartialSource):
        def fetch(self, kind: Any, jurisdictions: Any, polygon: Any, day: date) -> FeatureSet:
            said = (
                Attempt(tier=1, adapter="wzdx.state", outcome="answered"),
                Attempt(tier=1, adapter="city.sf", outcome="failed", reason="HTTP 503"),
            )
            return FeatureSet.from_answers(
                [f for f in self._features if f.kind == kind],
                [
                    JurisdictionAnswer(
                        jurisdiction=j.id, kind=kind, checked=True, tier=1, attempts=said
                    )
                    for j in jurisdictions
                ],
            )

    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)

    def check(features: list[Feature]) -> Any:
        ctx = _ctx_with(OneDown(features), tmp_path)
        return _check6(cl.closures(route, segments, ctx, [START] * len(segments)))

    assert check([]).status == "skipped" and "city.sf" in check([]).detail
    assert check([_feature(geometry=_along())]).status == "failed"


def _check6(result: Any) -> Any:
    from longrun.core.verify import checks
    from longrun.core.verify.runner import _offenders_from, _shut, _unanswered

    return checks.check_6_no_active_closures(
        _offenders_from([result], "closures"),
        _unanswered([result], "closures", "closures"),
        _shut([result]),
    )


def _portal(**more: Any) -> Feature:
    """A city portal's record of a road shut along the line for five weeks round the run."""
    said = {
        "tier": 3,
        "confidence": 0.7,
        "geometry": _along(),
        "category": "full-closure",
        "detail": "Construction: North 12th Street.",
        "sources": ["portal_kck"],
        "start": datetime(2026, 8, 31, 7),
        "end": datetime(2026, 10, 5, 7),
    }
    return _feature(**{**said, **more})


def _told(ctx: ScorerContext) -> tuple[Any, list[str], Any]:
    """Check 6 and the warnings as a plan gets them, and what was measured."""
    from longrun.core.models.request import PlanRequest
    from longrun.core.plan.warnings import explicit_warnings
    from longrun.core.verify.runner import gpx_verify

    route = _route()
    segments = segment_route(route)
    result = cl.closures(route, segments, ctx, [START] * len(route.points))
    report = gpx_verify(route, PlanRequest(mode="repair", date=START.date()), segments, [result])
    (check,) = [c for c in report.results if c.number == 6]
    said = explicit_warnings([result], segments, CoverageManifest(entries=result.coverage))
    return check, [line for line in said if "said to be closed" in line], result


@pytest.mark.parametrize(
    ("other", "dates"),
    [
        # It is shut to the end of 4 October, where the run is.
        ({}, "2026-08-31 to 2026-10-04, shut 15 days by then"),
        ({"end": None}, "from 2026-08-31 with no end given, shut 15 days by then"),
        ({"start": None}, "until 2026-10-04"),
        ({"start": None, "end": None}, "with no dates given"),
        ({"start": datetime(2025, 9, 15, 7)}, "2025-09-15 to 2026-10-04, shut 365 days by then"),
        # A state's feed as well: gate 4 keeps it from failing the route, and no more than that.
        (
            {"tier": 1, "confidence": 0.95, "start": datetime(2025, 9, 15, 7)},
            "2025-09-15 to 2026-10-04, shut 365 days by then",
        ),
    ],
    ids=["a portal's", "no end", "no start", "no dates", "a year", "a year, by a state's feed"],
)
def test_a_road_shut_along_the_line_that_may_not_fail_it_is_not_passed_over(
    ctx_factory: Any, tmp_path: Any, other: dict[str, Any], dates: str
) -> None:
    """Gates 4 and 5 of ADR 0013 hold: neither a city's dataset nor a standing condition fails a
    route. Kansas City, Kansas had two roads shut along one, and three of its seven full closures
    in force had been for more than half a year, and check 6 said there was none on the line."""
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    check, warnings, result = _told(ctx_factory([_portal(**other)]))
    (flag,) = result.flags
    assert (flag.kind, flag.tier, flag.reason_code) == (
        FlagKind.SOFT,
        Tier.COMFORT,
        "closed_on_the_line",
    )
    at = flag.ground_m[0][0] / 1000
    said = f"km {at:.1f}, Construction: North 12th Street, {dates}, by portal_kck"
    assert (check.status, check.undecided, check.offenders) == ("skipped", True, [])
    assert check.detail == f"closed on this line, by a record that may not fail it: {said}"
    (warning,) = warnings
    assert warning.startswith("This line runs along a road said to be closed while you are on it:")
    assert said in warning
    # In the words it is put in order by: right after DO NOT RUN, before heat and the checks.
    others = ["Failed check 7, x.", "HEAT WAS NOT CHECKED: x.", CLOSED_SAID, "Sidewalks."]
    assert closed_first([*others, warning])[:2] == [CLOSED_SAID, warning]


@pytest.mark.parametrize(
    "other",
    [
        {"geometry": _across()},
        {"end": START - timedelta(days=1)},
        {"category": "some-lanes-closed"},
        {"geometry": _along(-122.38, -122.37)},
    ],
    ids=["a cross-street", "over", "one lane", "from where the run ends"],
)
def test_what_does_not_shut_the_line_leaves_check_six_as_it_was(
    ctx_factory: Any, tmp_path: Any, other: dict[str, Any]
) -> None:
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    check, warnings, result = _told(ctx_factory([_portal(**other)]))
    assert "closed_on_the_line" not in [f.reason_code for f in result.flags]
    assert (check.status, warnings) == ("passed", [])


def test_one_closure_of_two_sources_is_said_once_and_two_of_one_wording_twice(
    ctx_factory: Any, tmp_path: Any
) -> None:
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    here = _portal(detail="Construction")
    again = here.model_copy(update={"sources": ("portal_county",)})
    further = _portal(detail="Construction", geometry=_along(-122.388, -122.384))
    check, (warning,), result = _told(ctx_factory([here, again, further]))
    assert len(result.flags) == 3
    for said in (check.detail or "", warning):
        assert said.count("Construction") == 2
        assert "by portal_kck and portal_county; km " in said


def test_a_street_run_twice_is_judged_by_the_time_it_is_shut(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """Out before it shuts, and back after."""
    from longrun.core.geo.gpx import normalize

    _write_boundaries(tmp_path)
    out = [(LAT, -122.40 + i * 0.0005, None) for i in range(41)]
    route = Route(id="r", points=normalize([*out, *reversed(out[:-1])]))
    segments = segment_route(route)
    n = len(route.points)
    etas = [START + timedelta(minutes=2 * i) for i in range(n)]
    shuts = START + timedelta(hours=1, minutes=30) + timedelta(hours=7)
    shut = _feature(geometry=_along(), start=shuts, end=shuts + timedelta(days=5))
    result = cl.closures(route, segments, ctx_factory([shut]), etas)
    (flag,) = result.flags
    assert flag.kind is FlagKind.HARD
    placed = next(s for s in segments if s.id == flag.segment_id)
    assert placed.cum_end_m > route.length_m / 2


def test_the_km_said_is_where_it_is_shut_and_not_where_it_was_open(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """The way out is before it shuts. The warning said `km 0.2 ... closed while you are on it`, and
    it was the return, at km 3.2, that was meant (results/121)."""
    from longrun.core.geo.gpx import normalize

    _write_boundaries(tmp_path)
    out = [(LAT, -122.40 + i * 0.0005, None) for i in range(41)]
    route = Route(id="r", points=normalize([*out, *reversed(out[:-1])]))
    segments = segment_route(route)
    etas = [START + timedelta(minutes=2 * i) for i in range(len(route.points))]
    shuts = START + timedelta(hours=1, minutes=30) + timedelta(hours=7)
    window = {"start": shuts, "end": shuts + timedelta(days=5)}
    ctx = ctx_factory([_portal(**window), _feature(geometry=_along(), **window)])
    result = cl.closures(route, segments, ctx, etas)
    assert {f.reason_code for f in result.flags} == {"closed_on_the_line", "closed_to_pedestrians"}
    assert all(a > route.length_m / 2 for f in result.flags for a, _ in f.ground_m)
    ((ground, _),) = next(f for f in result.flags if f.kind is FlagKind.HARD).ground_m
    (said,) = cl.closed_on_line([result])
    assert said.startswith(f"km {ground / 1000:.1f}, ")


def test_a_street_that_shuts_and_opens_while_the_runner_is_on_it_is_shut(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """Shut for ten minutes, and the runner on the street for forty. At neither end of the stretch
    was it shut, and check 6 passed."""
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    etas = [START + timedelta(minutes=i) for i in range(len(route.points))]
    shuts = START + timedelta(hours=7, minutes=15)
    shut = _feature(
        geometry=_along(-122.41, -122.37), start=shuts, end=shuts + timedelta(minutes=10)
    )
    result = cl.closures(route, segments, ctx_factory([shut]), etas)
    (flag,) = result.flags
    assert flag.kind is FlagKind.HARD
    ((a, b),) = flag.ground_m
    minute = route.length_m / (len(route.points) - 1)
    assert (a, b) == (pytest.approx(15 * minute, abs=3), pytest.approx(25 * minute, abs=3))
    assert _check6(result).status == "failed"
    # Shut before the runner is on it and after, which is not the same.
    for minutes in (-60, 60):
        moved = {
            "start": shuts + timedelta(minutes=minutes),
            "end": shuts + timedelta(minutes=minutes + 10),
        }
        later = shut.model_copy(update=moved)
        (flag,) = cl.closures(route, segments, ctx_factory([later]), etas).flags
        assert flag.reason_code == "closure_nearby"


def test_a_ramp_closed_beside_the_line_is_near_it_with_its_dates(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """The run is on a footway 8 m from an on-ramp. Nobody runs on a ramp."""
    import json

    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    ramp = LAT + 8 / 111_195.0
    rows = [
        {
            "type": "Feature",
            "properties": {"way_id": way_id, "highway": highway},
            "geometry": {"type": "LineString", "coordinates": [[-122.41, lat], [-122.37, lat]]},
        }
        for way_id, highway, lat in ((1, "motorway_link", ramp), (2, "footway", LAT))
    ]
    layer = {"type": "FeatureCollection", "features": rows}
    (tmp_path / "ways.geojson").write_text(json.dumps(layer), encoding="utf-8")
    drawn = {"type": "LineString", "coordinates": [[-122.395, ramp], [-122.392, ramp]]}
    route = _route()
    for way_id, code in ((2, "closure_nearby"), (1, "closed_to_pedestrians")):
        segments = segment_route(route, [way_id] * len(route.points))
        ctx = ctx_factory([_feature(geometry=drawn, detail="On ramp closed")])
        result = cl.closures(route, segments, ctx, [START] * len(route.points))
        (flag,) = result.flags
        assert flag.reason_code == code
        assert "On ramp closed, 2026-09-14 to 2026-09-15 (8 m from the route" in (flag.detail or "")
    # A record that says the footway is shut is not about the ramp.
    segments = segment_route(route, [2] * len(route.points))
    ctx = ctx_factory([_feature(geometry=drawn, category="sidewalk-closed")])
    (flag,) = cl.closures(route, segments, ctx, [START] * len(route.points)).flags
    assert flag.reason_code == "closed_to_pedestrians"


def test_dates_that_are_in_the_feeds_own_words_are_said_once(
    ctx_factory: Any, tmp_path: Any
) -> None:
    """Arizona's records end with them, and the sheet had them twice."""
    _write_boundaries(tmp_path)
    window = {"start": datetime(2026, 9, 1, 7), "end": datetime(2027, 5, 10, 19)}
    for days, said in (
        ("9/1/2026 12:00 AM to 5/10/2027 12:00 PM", ""),
        # One day of works that go on for longer, which is another thing to know.
        ("4/30/2025 6:00 AM to 1/31/2027 6:00 PM", ", 2026-09-01 to 2027-05-10"),
        ("19/1/2026 and 15/10/2027", ", 2026-09-01 to 2027-05-10"),
    ):
        words = f"I-10 - Roadway closed. {days}"
        shut = _feature(geometry=_along(), detail=words, **window)
        route = _route()
        result = cl.closures(route, segment_route(route), ctx_factory([shut]), None)
        (flag,) = result.flags
        assert (flag.detail or "").startswith(f"{words}{said} (")


def test_a_first_tier_feeds_closure_beside_a_portals_still_fails(
    ctx_factory: Any, tmp_path: Any
) -> None:
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    ctx = ctx_factory([_portal(), _feature(geometry=_along())])
    result = cl.closures(route, segments, ctx, [START] * len(segments))
    assert _check6(result).status == "failed"


class PartialSource:
    """A registry where the first jurisdiction answers and the rest do not - which is what
    a real state-line route looks like for years to come."""

    def __init__(self, features: list[Feature]) -> None:
        self._features = features

    def fetch(self, kind: Any, jurisdictions: Any, polygon: Any, day: date) -> FeatureSet:
        answers = [
            JurisdictionAnswer(
                jurisdiction=j.id,
                name=j.name,
                kind=kind,
                checked=(i == 0),
                tier=1 if i == 0 else None,
                reason=None if i == 0 else "no adapter for this jurisdiction",
            )
            for i, j in enumerate(jurisdictions)
        ]
        return FeatureSet.from_answers([f for f in self._features if f.kind == kind], answers)

    def adapters_for(self, kind: Any, jurisdiction: Any) -> list[Any]:
        return []


def _ctx_with(source: Any, tmp_path: Any) -> ScorerContext:
    with SqliteCache() as cache:
        return ScorerContext(
            layers=FileLayerStore(tmp_path),
            rasters=FileRasterStore(tmp_path),
            cache=cache,
            clock=FrozenClock(START),
            coverage=CoverageManifest(),
            profile=PreferenceProfile(),
            budget=Budget(),
            features=source,
        )


def test_a_feed_read_with_nothing_in_it_clears_the_route(ctx_factory: Any, tmp_path: Any) -> None:
    """The one case where check 6 may pass: every jurisdiction answered and none had a
    closure. That is evidence, and reporting it as a pass is the honest thing."""
    _write_boundaries(tmp_path)
    _write_parks(tmp_path)
    route = _route()
    segments = segment_route(route)
    result = cl.closures(route, segments, ctx_factory([]), [START] * len(segments))
    assert _check6(result).status == "passed"


def test_partial_coverage_skips_and_names_who_was_missed(tmp_path: Any) -> None:
    """Two of four jurisdictions answering is not a cleared route. Reporting `passed` here
    is the vacuous pass ADR 0013 exists to prevent."""
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    ctx = _ctx_with(PartialSource([]), tmp_path)
    outcome = _check6(cl.closures(route, segments, ctx, [START] * len(segments)))
    assert outcome.status == "skipped"
    assert "San Francisco" in (outcome.detail or ""), outcome.detail


def test_a_closure_found_under_partial_coverage_still_fails(tmp_path: Any) -> None:
    """Fail beats skip. A closure found in a jurisdiction that answered is a fact whatever
    another jurisdiction's silence says - which is why `requires=` alone is the wrong
    mechanism here: it would throw the finding away."""
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    ctx = _ctx_with(PartialSource([_feature(geometry=_along())]), tmp_path)
    outcome = _check6(cl.closures(route, segments, ctx, [START] * len(segments)))
    assert outcome.status == "failed" and outcome.offenders


def test_nobody_answering_skips_rather_than_passing(tmp_path: Any) -> None:
    _write_boundaries(tmp_path)
    route = _route()
    segments = segment_route(route)
    ctx = _ctx_with(StubSource([], answers=[]), tmp_path)
    ctx = _ctx_with(
        type(
            "Silent",
            (),
            {
                "fetch": lambda self, kind, js, poly, day: FeatureSet.from_answers(
                    [],
                    [
                        JurisdictionAnswer(
                            jurisdiction=j.id, name=j.name, kind=kind, reason="no adapter"
                        )
                        for j in js
                    ],
                ),
                "adapters_for": lambda self, kind, j: [],
            },
        )(),
        tmp_path,
    )
    assert _check6(cl.closures(route, segments, ctx, [START] * len(segments))).status == "skipped"


def test_the_jurisdiction_tally_counts_jurisdictions_not_coverage_lines() -> None:
    """`answered + unanswered` must equal `crossed`, and the coverage list is not a proxy.

    The same list carries statements *about* the scan - boundaries unavailable, no registry
    configured, a park agency with no resolvable state - and counting those made the three
    numbers disagree. Arithmetic that does not close is the cheapest available signal that a
    count is measuring the wrong thing, so it is asserted rather than eyeballed.
    """
    from longrun.core.models.coverage import CoverageEntry
    from longrun.core.models.measurement import ScorerResult
    from longrun.core.scorers.closures import _summarise

    result = ScorerResult(name="closures")
    result.coverage.extend(
        [
            CoverageEntry(source="closures", kind="closures", checked=False, reason="about"),
            CoverageEntry(
                source="closures", kind="closures", checked=True, jurisdiction="tiger:state:29"
            ),
            CoverageEntry(
                source="closures", kind="closures", checked=False, jurisdiction="padus:CITY"
            ),
        ]
    )
    summary = _summarise(result, [], {}, jurisdictions=2)
    values = next(m.values for m in summary.measurements if m.segment_id == "route")
    assert values["jurisdictions_answered"] == 1
    assert values["jurisdictions_unanswered"] == 1
    assert (
        values["jurisdictions_answered"] + values["jurisdictions_unanswered"]
        == values["jurisdictions_crossed"]
    )


# --- the tide half of access_hours (scope 7.6, ADR 0042) --------------------
#
# The classifier and the CO-OPS client have their own tests in `test_tides.py`. What is
# tested here is the *seam*: which tier a conflict lands in, that one stretch produces one
# flag, and - the property the whole milestone rests on - that a route with no tidal ground
# is untouched, because that is what let this ship without moving a golden.

TIDE_DAY = date(2026, 9, 15)

#: Ocean Beach latitude, so the recorded station is inside `STATION_REACH_M`.
TIDE_LAT, TIDE_LON = 37.7700, -122.5000

#: ~100 m of latitude, so segment boundaries stay easy to reason about.
TIDE_STEP_DEG = 0.0009

HIGH_WATER = datetime(2026, 9, 15, 10, 2)
LOW_WATER = datetime(2026, 9, 15, 16, 55)


def _tide_route(points: int = 12) -> Route:
    from longrun.core.geo.gpx import normalize

    return Route(
        id="tide",
        points=normalize([(TIDE_LAT + i * TIDE_STEP_DEG, TIDE_LON, None) for i in range(points)]),
    )


def _write_tide_ways(root: Any, route: Route, way_ids: list[int], tags: dict[int, Any]) -> None:
    import warnings

    import geopandas as gpd
    from shapely.geometry import LineString

    records, geometries = [], []
    for way_id, way_tags in tags.items():
        indices = [i for i, wid in enumerate(way_ids) if wid == way_id]
        low, high = min(indices), min(max(indices) + 1, len(route.points) - 1)
        records.append({"way_id": way_id, **way_tags})
        geometries.append(
            LineString([(route.points[i].lon, route.points[i].lat) for i in range(low, high + 1)])
        )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        gpd.GeoDataFrame(records, geometry=geometries, crs="EPSG:4326").to_file(
            root / "ways.gpkg", driver="GPKG"
        )


def _record_tide(path: Any) -> None:
    """A CO-OPS cassette: the station list, and one day of high and low waters."""
    from longrun.core.data.cache import STATIC_DAY, args_hash
    from longrun.core.data.tides import SOURCE, predictions_args, stations_args

    with SqliteCache(path) as recording:
        recording.put(
            f"{SOURCE}.stations",
            args_hash(stations_args()),
            STATIC_DAY,
            {
                "stations": [
                    {"id": "9414290", "name": "San Francisco", "lat": 37.8063, "lng": -122.4659}
                ]
            },
        )
        recording.put(
            f"{SOURCE}.predictions",
            args_hash(predictions_args("9414290", TIDE_DAY)),
            TIDE_DAY.isoformat(),
            {
                "predictions": [
                    {"t": "2026-09-15 03:41", "v": "0.312", "type": "L"},
                    {"t": "2026-09-15 10:02", "v": "1.688", "type": "H"},
                    {"t": "2026-09-15 16:55", "v": "0.104", "type": "L"},
                ]
            },
        )


def _tide_ctx(tmp_path: Any, cache: SqliteCache) -> ScorerContext:
    """No `features` and no parks layer: the gate half has nothing, the tide half still runs.

    That is the independence property `_gates` was extracted to make possible - a route with
    no parks layer is precisely a route that could still be on a beach.
    """
    return ScorerContext(
        layers=FileLayerStore(tmp_path),
        rasters=FileRasterStore(tmp_path),
        cache=cache,
        clock=FrozenClock(START),
        coverage=CoverageManifest(),
        profile=PreferenceProfile(),
        budget=Budget(),
    )


def _run_tide(tmp_path: Any, tags: dict[int, Any], arrival: datetime, recorded: bool = True) -> Any:
    """Score a route whose middle two ways carry `tags`, arriving at `arrival`."""
    route = _tide_route()
    way_ids: list[int | None] = [1, 1, 1, 2, 2, 2, 3, 3, 3, 1, 1, 1]
    _write_tide_ways(
        tmp_path, route, [w for w in way_ids if w is not None], {1: {"highway": "path"}, **tags}
    )
    segments = segment_route(route, way_ids=way_ids, max_len_m=10_000.0)

    cassette = tmp_path / "tide.sqlite"
    if recorded:
        _record_tide(cassette)
    with SqliteCache(cassette, offline=True) as cache:
        result = ah.access_hours(
            route, segments, _tide_ctx(tmp_path, cache), [arrival] * len(segments)
        )
    return result, segments


def _summary(result: Any) -> dict[str, Any]:
    from longrun.core.scorers._common import ROUTE_SUMMARY_ID

    return next(m for m in result.measurements if m.segment_id == ROUTE_SUMMARY_ID).values


def test_an_inland_route_gains_no_tide_key_no_flag_and_no_coverage_row(tmp_path: Any) -> None:
    """The property the milestone rests on: nothing changes on a route with no tidal ground.

    "No key" and "zero" read differently (`tests/golden/expectation.py` says so for waypoint
    kinds), and a `noaa_coops` row on an Ozarks plan would be a source the plan never used.
    This is why no golden moved.
    """
    result, _ = _run_tide(tmp_path, {2: {"highway": "path"}, 3: {"highway": "path"}}, HIGH_WATER)

    assert [f.reason_code for f in result.flags] == []
    assert "tidal_stretches" not in _summary(result)
    # Three assertions, and the third is the one that stops this passing vacuously: a ways
    # layer that failed to load would satisfy the first two and record a `tidal_ground` row
    # saying so. Silence here has to mean "read it, nothing was tidal".
    assert not [c for c in result.coverage if c.source == "noaa_coops"]
    assert not [c for c in result.coverage if c.kind == "tidal_ground"]


def test_a_tidal_way_at_high_water_is_soft_and_safety_tier(tmp_path: Any) -> None:
    """ADR 0042. The first soft SAFETY flag in the codebase, and the reason it is one:
    a gate is bought back by starting later and a high water is bought back by nothing."""
    result, segments = _run_tide(
        tmp_path,
        {2: {"highway": "path", "tidal": "yes"}, 3: {"highway": "track", "tidal": "yes"}},
        HIGH_WATER + timedelta(minutes=28),
    )

    flags = [f for f in result.flags if f.reason_code == "tide_conflict_at_eta"]
    assert len(flags) == 1, "one flag per stretch, not one per segment it covers"
    assert flags[0].kind is FlagKind.SOFT
    assert flags[0].tier is Tier.SAFETY
    assert flags[0].segment_id == segments[1].id, "on the segment the stretch begins at"
    assert flags[0].severity == round(ah.TIDE_CONFLICT_SEVERITY * 0.9, 3)

    values = _summary(result)
    assert values["tidal_stretches"] == 1
    assert values["tide_conflicts"] == 1
    assert values["tide_stretches_unchecked"] == 0
    assert values["tide_wait_to_low_water_min"] is not None
    assert values["access_violations"] == 1


def test_the_same_stretch_at_low_water_is_measured_as_none(tmp_path: Any) -> None:
    """The third answer. A checked stretch with no conflict is not the same as no stretch."""
    result, _ = _run_tide(
        tmp_path,
        {2: {"highway": "path", "tidal": "yes"}, 3: {"highway": "path", "tidal": "yes"}},
        LOW_WATER,
    )

    assert not result.flags
    values = _summary(result)
    assert values["tidal_stretches"] == 1
    assert values["tide_conflicts"] == 0
    assert values["tide_stretches_unchecked"] == 0
    answered = [c for c in result.coverage if c.source == "noaa_coops"]
    assert len(answered) == 1 and answered[0].checked
    assert "San Francisco (9414290)" in (answered[0].reason or "")


def test_a_beach_stays_in_the_comfort_tier(tmp_path: Any) -> None:
    """`natural=beach` says the ground is beach and leaves the water inferred, so it may
    not claim incommensurability - ADR 0042's split on evidence rather than consequence."""
    result, _ = _run_tide(
        tmp_path,
        {2: {"highway": "path", "natural": "beach"}, 3: {"highway": "path", "natural": "beach"}},
        HIGH_WATER,
    )

    flags = [f for f in result.flags if f.reason_code == "tide_conflict_at_eta"]
    assert len(flags) == 1
    assert flags[0].tier is Tier.COMFORT
    assert flags[0].severity == round(ah.TIDE_CONFLICT_SEVERITY * 0.5, 3)


def test_a_tidal_stretch_with_no_tide_is_unknown_rather_than_clear(tmp_path: Any) -> None:
    """Absence is not zero. The stretch keeps its tier - filing "this floods and nobody
    could tell us when" under comfort would say not knowing is a comfort matter."""
    result, _ = _run_tide(
        tmp_path,
        {2: {"highway": "path", "tidal": "yes"}, 3: {"highway": "path", "tidal": "yes"}},
        HIGH_WATER,
        recorded=False,
    )

    flags = [f for f in result.flags if f.reason_code == "tide_unknown"]
    assert len(flags) == 1
    assert flags[0].tier is Tier.SAFETY
    assert flags[0].severity == round(ah.TIDE_UNKNOWN_SEVERITY * 0.9, 3)

    values = _summary(result)
    assert values["tidal_stretches"] == 1
    assert values["tide_conflicts"] == 0
    assert values["tide_stretches_unchecked"] == 1
    unchecked = [c for c in result.coverage if c.source == "noaa_coops"]
    assert unchecked and not unchecked[0].checked
    assert "not in the cassette" in (unchecked[0].reason or "")


def test_a_tide_conflict_is_placed_as_a_hazard_waypoint(tmp_path: Any) -> None:
    """Scope 9 names hazards among the waypoints a GPX carries, and a stretch under water
    is one. Not a ninth `WaypointKind`: widening a closed Literal would reach both course
    writers for a symbol they already have."""
    result, _ = _run_tide(
        tmp_path,
        {2: {"highway": "path", "tidal": "yes"}, 3: {"highway": "path", "tidal": "yes"}},
        HIGH_WATER,
    )

    tide_points = [w for w in result.waypoints if w.detail == "tide_conflict_at_eta"]
    assert len(tide_points) == 1
    assert tide_points[0].kind == "hazard"
    assert tide_points[0].scorer == "access_hours"


def test_a_route_whose_ways_layer_is_missing_says_so_rather_than_reporting_no_tide(
    tmp_path: Any,
) -> None:
    """The fourth answer, and the one silence would hide: on this route nobody established
    whether the tide matters, which is not the same as an inland route."""
    route = _tide_route()
    segments = segment_route(route, max_len_m=10_000.0)
    with SqliteCache(offline=True) as cache:
        result = ah.access_hours(
            route, segments, _tide_ctx(tmp_path, cache), [START] * len(segments)
        )

    rows = [c for c in result.coverage if c.kind == "tidal_ground"]
    assert rows and not rows[0].checked
    assert rows[0].source == "ways"
    assert "not established" in (rows[0].reason or "")


def test_the_tide_half_runs_although_the_gate_half_had_no_parks_layer(tmp_path: Any) -> None:
    """`_gates` was extracted because each of its four early returns called `_summarise`,
    so a second question asked after one would have been skipped on exactly the routes that
    took it - and a route with no parks layer is precisely one that could be on a beach."""
    result, _ = _run_tide(
        tmp_path,
        {2: {"highway": "path", "tidal": "yes"}, 3: {"highway": "path", "tidal": "yes"}},
        HIGH_WATER,
    )

    gate_rows = [c for c in result.coverage if c.source == "access_hours"]
    assert gate_rows and not gate_rows[0].checked and "parks" in (gate_rows[0].reason or "")
    assert _summary(result)["agencies_crossed"] == 0
    assert _summary(result)["tide_conflicts"] == 1


def test_a_gate_on_an_out_and_back_is_for_both_ways(ctx_factory: Any, tmp_path: Any) -> None:
    from longrun.core.geo.gpx import normalize

    _write_boundaries(tmp_path)
    out = [(LAT, -122.40 + i * 0.0005, None) for i in range(21)]
    route = Route(id="r", points=normalize(out + out[-2::-1]))
    _write_parks(tmp_path)
    gate = _gate("09:00-17:00", geometry={"type": "Point", "coordinates": [-122.395, LAT]})
    result = ah.score(route, segment_route(route), ctx_factory([gate]), [START] * len(route.points))
    (flag,) = [f for f in result.flags if f.reason_code.startswith("gate")]
    assert len(flag.ground_m) == 2 and flag.about


def test_two_agencies_saying_the_same_of_all_their_ground_are_two_notices() -> None:
    said = {"geometry": {}, "detail": "All trails closed", "start": None, "end": None}
    one, other = (_feature(**said, jurisdiction=place) for place in ("A County", "B County"))
    assert one.identity != other.identity
    placed = {**said, "geometry": _along()}
    one, other = (_feature(**placed, jurisdiction=place) for place in ("A County", "The state"))
    assert one.identity == other.identity, "one road, published by the county and the state"


# --- what is said of a closure: which road, and when ------------------------


def _named_ways(directory: Any) -> None:
    """The street the route is on, and one that crosses it."""
    import geopandas as gpd
    from shapely.geometry import shape

    gpd.GeoDataFrame(
        {"name": ["Kansas Avenue", "Cross Street", None], "highway": ["primary"] * 3},
        geometry=[shape(_along(-122.40, -122.39)), shape(_across()), shape(_along())],
        crs="EPSG:4326",
    ).to_file(directory / "ways.gpkg", driver="GPKG")


@pytest.mark.parametrize(
    ("record", "said"),
    [
        (
            {"start": datetime(2025, 7, 1, 7), "end": None},
            "Closed, Bridge Construction, on Kansas Avenue by the map, from 2025-07-01 with no "
            "end given (0 m from the route, tier 1)",
        ),
        # Midnight at the end of a day is that day, on the clock of the season it is in.
        (
            {"start": datetime(2025, 7, 1, 7), "end": datetime(2026, 12, 1, 8)},
            "on Kansas Avenue by the map, 2025-07-01 to 2026-11-30 (0 m",
        ),
        ({"start": None, "end": None}, "by the map, with no dates given (0 m"),
        ({"detail": "KANSAS AVE - sign removal"}, "KANSAS AVE - sign removal, 2"),
        ({"name": "Fairfax Bridge"}, "Bridge Construction, on Fairfax Bridge, 2"),
        (
            {"start": None, "end": None, "tier": 4, "confidence": 0.5},
            "on Kansas Avenue by the map (0 m",
        ),
    ],
)
def test_a_closure_says_its_road_and_its_dates(
    tmp_path: Any, ctx_factory: Any, record: dict[str, Any], said: str
) -> None:
    """Kansas gave "Closed, Bridge Construction" with no road, and the sheet had no more."""
    _write_boundaries(tmp_path)
    _named_ways(tmp_path)
    works = {"geometry": _along(), "detail": "Closed, Bridge Construction", **record}
    route = _route()
    result = cl.closures(route, segment_route(route), ctx_factory([_feature(**works)]))
    [flag] = result.flags
    assert said in (flag.detail or "")


def test_a_closure_with_no_map_of_the_streets_says_what_it_can(
    tmp_path: Any, ctx_factory: Any
) -> None:
    _write_boundaries(tmp_path)
    route = _route()
    works = _feature(geometry=_along(), detail="Closed", end=None)
    [flag] = cl.closures(route, segment_route(route), ctx_factory([works])).flags
    assert flag.detail is not None and flag.detail.startswith("Closed, from 20")
