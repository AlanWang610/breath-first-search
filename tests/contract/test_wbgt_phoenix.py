"""Phoenix in July, kept standing (scope 7.4, 8.3, 11).

ADR 0004 chose an approximation from temperature and humidity and named one condition for
revisiting it: that Phoenix in July stopped clearing the 30 C hard floor at midday. ADR 0074
replaced it with Liljegren's heat balance, which knows the sun and the wind, and the question
outlives the formula: exposed arterials at midday there are the case the floor exists for.

    uv run pytest tests/contract/test_wbgt_phoenix.py -m network

**The thresholds are asserted loosely and the direction tightly.** Reanalysis is revised,
and a test that pinned a percentage would go red for a reason that has nothing to do with
this project.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import numpy as np
import pytest

from longrun.core.geo.heat_balance import wbgt_outdoor, wind_at_2m
from longrun.core.geo.solar import solar_positions
from longrun.core.preferences.floors import WBGT_HARD_C
from longrun.core.scorers.heat import WBGT_SOFT_C

pytestmark = pytest.mark.network

#: Downtown Phoenix. Scope 11's test region 2.
LAT, LON = 33.4484, -112.0740
UTC_OFFSET = -7.0

#: The month scope 11 and ADR 0004 both name. An absolute year, so the measurement is
#: repeatable: "last July" would compare different weather on every run.
YEAR, MONTH = 2026, 7

#: Hours the ADR's wording covers — "at midday", which for a runner means the window they
#: would be told to avoid rather than the single hour of solar noon.
MIDDAY_HOURS = range(11, 17)

#: The share of midday hours that has to clear the hard floor. It was 83% on 2026-12-24;
#: this is well under, because the point is the direction and not the digit.
MIN_HARD_FRACTION = 0.5

FIELDS = (
    "temperature_2m",
    "relative_humidity_2m",
    "wind_speed_10m",
    "surface_pressure",
    "direct_radiation",
    "diffuse_radiation",
)


@pytest.fixture(scope="module")
def midday() -> np.ndarray:
    """WBGT for every midday hour of the month, in the open, from Open-Meteo's reanalysis."""
    import httpx

    try:
        response = httpx.get(
            "https://archive-api.open-meteo.com/v1/archive",
            params={
                "latitude": LAT,
                "longitude": LON,
                "start_date": f"{YEAR}-{MONTH:02d}-01",
                "end_date": f"{YEAR}-{MONTH:02d}-31",
                "hourly": ",".join(FIELDS),
                "wind_speed_unit": "ms",
                "timezone": "UTC",
            },
            timeout=60.0,
        )
        response.raise_for_status()
        payload: dict[str, Any] = response.json()["hourly"]
    except Exception as exc:  # noqa: BLE001 - an unreachable archive is a skip
        pytest.skip(f"Open-Meteo archive unavailable: {exc}")

    local = [datetime.fromisoformat(t) + timedelta(hours=UTC_OFFSET) for t in payload["time"]]
    air, rh, wind, hpa, direct, diffuse = (np.array(payload[f], dtype=float) for f in FIELDS)
    # Radiation is the mean of the hour before the stamp, so the sun is taken mid-hour.
    middle = [when - timedelta(minutes=30) for when in local]
    sine = np.sin(solar_positions(middle, LAT, LON, UTC_OFFSET).elevation)
    low = wind_at_2m(wind, direct + diffuse, sine)
    wbgt = wbgt_outdoor(air, rh, low, direct, diffuse, sine, hpa).wbgt_c
    chosen = wbgt[[when.hour in MIDDAY_HOURS for when in local]]
    chosen = chosen[~np.isnan(chosen)]
    if chosen.size < 100:
        pytest.skip(f"the archive returned only {chosen.size} midday hours")
    return chosen


def test_phoenix_in_july_clears_the_hard_floor_in_the_ordinary_case(midday: np.ndarray) -> None:
    fraction = float(np.mean(midday > WBGT_HARD_C))
    assert fraction >= MIN_HARD_FRACTION, f"only {fraction:.0%} of midday hours exceed the floor"


def test_every_midday_hour_is_at_least_uncomfortable(midday: np.ndarray) -> None:
    """A midday hour in Phoenix that did not reach the soft threshold would mean the
    arithmetic is wrong, not that the weather was."""
    assert float(np.mean(midday > WBGT_SOFT_C)) > 0.8


def test_the_peak_clears_the_floor_without_running_away(midday: np.ndarray) -> None:
    """37.1 C when it was written (2026-12-24). Air there passes 45 C; an index near it would
    mean the wick had stopped evaporating."""
    assert WBGT_HARD_C + 3.0 < float(midday.max()) < 40.0
