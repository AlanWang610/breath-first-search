"""How far each weather service goes, asked for real (ADR 0114).

`core.data.reach` holds the days as constants, so that a day nobody has is not asked for. A
service that goes further than it did would be asked no sooner, and nothing would show it: a plan
would say "does not reach that day yet" of a day it has. `network`-marked.

    uv run pytest tests/contract/test_reach_live.py -m network
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from longrun.core.data.forecast import DEFAULT_USER_AGENT
from longrun.core.data.reach import _RANGE, AIR, ARCHIVE, FORECAST, NWS, Reach

pytestmark = pytest.mark.network

#: Far past them all, and not so far that it is no date to them.
FAR = (date.today() + timedelta(days=60)).isoformat()


def _held(reach: Reach) -> tuple[date, date]:
    """What the service says it has, when it is asked for a day nobody has."""
    hourly = "us_aqi" if reach is AIR else "temperature_2m"
    where = {"latitude": 39.05, "longitude": -94.58, "hourly": hourly, "timezone": "UTC"}
    answer = httpx.get(reach.url, params={**where, "start_date": FAR, "end_date": FAR}, timeout=30)
    assert answer.status_code == 400
    found = _RANGE.search(answer.json()["reason"])
    assert found is not None, answer.text
    first, last = (date.fromisoformat(each) for each in found.groups())
    return first, last


@pytest.mark.parametrize("reach", [FORECAST, ARCHIVE, AIR], ids=lambda each: each.name)
def test_open_meteo_goes_as_far_as_is_written_here(reach: Reach) -> None:
    today = datetime.now(UTC).date()
    first, last = _held(reach)
    # A day either way: its own day does not turn over with ours.
    assert abs((last - today).days - reach.ahead_days) <= 1, last
    if reach.back_days is not None:
        assert abs((today - first).days - reach.back_days) <= 1, first


def test_the_weather_service_publishes_a_week_and_part_of_a_day() -> None:
    agent = {"User-Agent": DEFAULT_USER_AGENT}
    point = httpx.get(f"{NWS.url}/points/39.05,-94.58", headers=agent, timeout=30)
    point.raise_for_status()
    grid = httpx.get(point.json()["properties"]["forecastGridData"], headers=agent, timeout=30)
    grid.raise_for_status()
    ends = grid.json()["properties"]["temperature"]["values"][-1]["validTime"].partition("/")[0]
    ahead = datetime.fromisoformat(ends) - datetime.now(UTC)
    assert timedelta(days=NWS.ahead_days - 1) <= ahead <= timedelta(days=NWS.ahead_days + 1.5)
