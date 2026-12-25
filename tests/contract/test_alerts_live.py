"""api.weather.gov as `core/data/alerts.py` reads it (ADR 0110).

Live, so `network`-marked. What the unit tests take for granted: which event types there are, that
an unknown one is passed over, and that working out here what is on a line agrees with NWS's own
answer about a point of it.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import shapely

from longrun.core.data import alerts
from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, FileRasterStore
from longrun.core.data.forecast import user_agent
from longrun.core.geo.gpx import normalize
from longrun.core.models.context import Budget, FrozenClock, ScorerContext
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route
from longrun.core.preferences.store import load_defaults

pytestmark = pytest.mark.network

HEADERS = {"User-Agent": str(user_agent()), "Accept": "application/geo+json"}


def _get(path: str, **params: str) -> Any:
    return alerts._get_json(f"{alerts.NWS_ROOT}{path}", params, HEADERS)


def test_every_flood_and_fire_weather_event_is_asked_for() -> None:
    types = _get("/alerts/types")["eventTypes"]
    wanted = {t for t in types if any(word in t.lower() for word in alerts.WANTED_EVENTS)}
    assert wanted == set(alerts.EVENT_TYPES)


def test_a_line_is_under_what_nws_says_its_middle_is_under(tmp_path: Path) -> None:
    """A kilometre through the first few alerts drawn on the map, wherever they are today."""
    drawn = [f for f in _get("/alerts/active", **alerts.alert_args())["features"] if f["geometry"]]
    if not drawn:
        pytest.skip("no flood or red-flag alert is drawn anywhere just now")
    for feature in drawn[:: max(1, len(drawn) // 5)]:
        at = shapely.geometry.shape(feature["geometry"]).representative_point()
        places = [(at.y, at.x + i * 0.0012, None) for i in range(-5, 6)]
        route = Route(id="r", points=normalize(places))
        now = datetime.now()
        with SqliteCache() as cache:
            ctx = ScorerContext(
                layers=FileLayerStore(tmp_path),
                rasters=FileRasterStore(tmp_path),
                cache=cache,
                clock=FrozenClock(now),
                coverage=CoverageManifest(),
                profile=load_defaults(),
                budget=Budget(),
                made_on=now.date(),
            )
            found = alerts.route_alerts(route, ctx, now.date())
        theirs = _get("/alerts/active", point=f"{at.y:.4f},{at.x:.4f}")
        said = {alert.identity for alert in alerts.parse_alerts(theirs)}
        assert said and said <= {alert.identity for alert in found.alerts}, (at.y, at.x)
