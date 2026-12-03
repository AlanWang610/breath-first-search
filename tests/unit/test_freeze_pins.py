"""What a freeze pins, and what a re-freeze may remove (M26.3).

`ozarks-thin` pinned `transit_stops: gtfs-mbta` for a county no transit agency serves: the
store asked "the newest GTFS row anywhere", and the merge could only ever add pins, so a
re-freeze of the (empty) stop layer could not have taken it back. Both halves are pure
functions of what they are handed, so they are tested here without a database.
"""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
from shapely.geometry import Point

from longrun.cli.freeze import _merge_pins, _transit_vintage
from longrun.core.models.plan import SnapshotPins


class _Store:
    """Answers `source_vintage` from a dict, as `meta.layer_vintage` would."""

    def __init__(self, vintages: dict[str, str]) -> None:
        self.vintages = vintages

    def source_vintage(self, layer: str, source: str) -> str | None:
        assert layer == "transit_stops"
        return self.vintages.get(source)


def _stops(*feeds: str) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(
        {"feed": list(feeds), "stop_id": [f"s{i}" for i in range(len(feeds))]},
        geometry=[Point(-122.4, 37.79 + i * 0.001) for i in range(len(feeds))],
        crs="EPSG:4326",
    )


def test_a_corridor_no_agency_serves_pins_no_feed() -> None:
    pins = SnapshotPins()
    assert _transit_vintage(_Store({"gtfs_mbta": "gtfs-mbta@D"}), _stops(), pins) is None
    assert pins.gtfs_feed_versions == {}


def test_the_pin_names_the_feeds_the_frame_holds_and_their_versions() -> None:
    """Read off the frame, not the region: six BART stations hold BART, whatever else loaded."""
    pins = SnapshotPins()
    store = _Store({"gtfs_bart": "gtfs-bart@72", "gtfs_caltrain": "gtfs-caltrain@2026-10"})

    assert _transit_vintage(store, _stops("bart", "bart"), pins) == "gtfs-bart@72"
    assert pins.gtfs_feed_versions == {"bart": "72"}

    both = SnapshotPins()
    assert (
        _transit_vintage(store, _stops("caltrain", "bart"), both)
        == "gtfs-bart@72+gtfs-caltrain@2026-10"
    )


def test_a_feed_loaded_before_its_own_vintage_row_says_so() -> None:
    pins = SnapshotPins()
    assert _transit_vintage(_Store({}), _stops("bart"), pins) == "gtfs-bart@unrecorded"


def _snapshot(tmp_path: Path, pins: SnapshotPins) -> Path:
    path = tmp_path / "snapshot.json"
    path.write_text(pins.model_dump_json(indent=2), encoding="utf-8")
    return path


def test_a_refrozen_layer_with_no_vintage_loses_its_old_pin(tmp_path: Path) -> None:
    old = SnapshotPins(
        layer_vintages={"transit_stops": "gtfs-mbta", "ways": "2026-09-04"},
        gtfs_feed_versions={"mbta": "D"},
        extra={"dem": "hand-written"},
    )

    merged = _merge_pins(_snapshot(tmp_path, old), SnapshotPins(), refrozen={"transit_stops"})

    assert merged.layer_vintages == {"ways": "2026-09-04"}, "only the re-frozen layer changes"
    assert merged.gtfs_feed_versions == {}
    assert merged.extra == {"dem": "hand-written"}


def test_a_layer_not_refrozen_keeps_its_pin(tmp_path: Path) -> None:
    """The old rule, kept: a freeze that names some layers must not erase the others."""
    old = SnapshotPins(layer_vintages={"transit_stops": "gtfs-bart", "ways": "2026-09-04"})
    fresh = SnapshotPins(layer_vintages={"ways": "2026-10-01"})

    merged = _merge_pins(_snapshot(tmp_path, old), fresh, refrozen={"ways"})

    assert merged.layer_vintages == {"transit_stops": "gtfs-bart", "ways": "2026-10-01"}


def test_the_sheet_names_the_feeds_a_plan_was_scored_with() -> None:
    from longrun.core.export.sheet_md import _manifest_section
    from longrun.core.models.geometry import Route, RoutePoint
    from longrun.core.models.plan import Manifest, Plan
    from longrun.core.models.request import PlanRequest

    plan = Plan(
        id="p",
        request=PlanRequest(mode="repair", date="2026-09-12"),
        route=Route(
            id="r",
            points=[
                RoutePoint(lat=37.79, lon=-122.4, cum_dist_m=0.0),
                RoutePoint(lat=37.80, lon=-122.4, cum_dist_m=1112.0),
            ],
        ),
        manifest=Manifest(snapshot=SnapshotPins(gtfs_feed_versions={"bart": "72"})),
    )

    assert "- GTFS feeds: bart 72" in _manifest_section(plan)


def test_a_timetable_can_be_sliced_for_the_stops_a_plan_asked_about(tmp_path: Path) -> None:
    """M26.13: a bus corridor's 291 stops are 16 MB of timetable; its plan asks about nine."""
    from datetime import datetime

    from longrun.cli.freeze import asked_stops
    from longrun.core.models.geometry import Route, RoutePoint
    from longrun.core.models.measurement import ScorerResult
    from longrun.core.models.plan import Plan
    from longrun.core.models.request import PlanRequest
    from longrun.core.models.transit import DepartureBoard

    def board(key: str) -> DepartureBoard:
        return DepartureBoard(stop_key=key, arrive_at=datetime(2026, 1, 15, 17, 0), checked=False)

    plan = Plan(
        id="p",
        request=PlanRequest(mode="repair", date="2026-01-15"),
        route=Route(
            id="r",
            points=[
                RoutePoint(lat=42.37, lon=-71.13, cum_dist_m=0.0),
                RoutePoint(lat=42.36, lon=-71.12, cum_dist_m=1400.0),
            ],
        ),
        results=[
            ScorerResult(name="transit", departures=[board("t:9")]),
            ScorerResult(name="bailouts", departures=[board("t:2"), board("t:9")]),
        ],
    )
    path = tmp_path / "plan.json"
    path.write_text(plan.model_dump_json(), encoding="utf-8")

    assert asked_stops(path) == ["t:2", "t:9"]
