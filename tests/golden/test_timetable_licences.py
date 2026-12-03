"""A committed slice of an agency's timetable stands on a grant somebody recorded (ADR 0066).

GTFS has no licence field - not in `feed_info.txt`, not anywhere - so ADR 0038's rule, "a feed
declares its own licence or it is not committed", cannot be applied to the payload. The grant
is recorded beside the feed instead, in `deploy/regions/*.yaml`, and this is the test that
holds every committed timetable slice and every committed non-empty stop layer to one.

A feed the repository owner declines loses its `redistribution` line, this test fails on the
goldens that carry it, and they move to a synthetic timetable. That is the mechanism by
design: the decision is a person's, and the suite is what makes it binding.
"""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pytest

from longrun.core.data.timetable import SLICE_FILE, read_slice
from longrun.regions.build import RegionSpec

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[2]
ROUTES = ROOT / "tests" / "golden" / "routes"


def _grants() -> dict[str, str]:
    """Feed id -> recorded redistribution basis, across every region spec."""
    found: dict[str, str] = {}
    for spec_path in sorted((ROOT / "deploy" / "regions").glob("*.yaml")):
        if spec_path.name == "routers.yaml":
            continue
        for feed, source in RegionSpec.load(spec_path).gtfs.items():
            if source.redistribution:
                found[feed] = source.redistribution
    return found


def _slices() -> list[Path]:
    return sorted(ROUTES.glob(f"*/fixtures/{SLICE_FILE}"))


def _stop_layers() -> list[Path]:
    return sorted(ROUTES.glob("*/fixtures/transit_stops.gpkg"))


@pytest.mark.parametrize("path", _slices(), ids=lambda p: p.parts[-3])
def test_every_feed_in_a_committed_slice_has_a_recorded_grant(path: Path) -> None:
    grants = _grants()
    for feed, record in read_slice(path).feeds.items():
        assert feed in grants, (
            f"{path.parts[-3]} commits a slice of {feed}'s timetable, and no region spec "
            "records a redistribution basis for it (ADR 0066)"
        )
        assert record.redistribution == grants[feed], (
            f"{path.parts[-3]}'s slice of {feed} was frozen under a basis the spec no longer "
            "records; re-freeze it, or restore the grant"
        )


@pytest.mark.parametrize("path", _stop_layers(), ids=lambda p: p.parts[-3])
def test_every_feed_in_a_committed_stop_layer_has_a_recorded_grant(path: Path) -> None:
    """The stop summaries are derived from the same feeds, and were committed before anyone
    asked: BART's six Embarcadero-to-Powell rows have been in two goldens since M2."""
    frame = gpd.read_file(path)
    if frame.empty:
        return
    grants = _grants()
    for feed in sorted(set(frame["feed"].dropna())):
        assert feed in grants, (
            f"{path.parts[-3]} commits {feed} stops with no recorded redistribution basis"
        )
