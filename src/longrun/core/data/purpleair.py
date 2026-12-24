"""PurpleAir: the neighbourhood's own sensors, with the user's own key (scope 7.4, 14).

Optional. Its API answers only to a personal key and its terms forbid passing the data on, so
it is asked only where `LONGRUN_PURPLEAIR_API_KEY` is set and `freeze-cassette` never records
it (ADR 0075). One call covers the route's bounding box.

A PurpleAir sensor counts particles by light and reads high, more so in humid air. The number
reported is corrected the way EPA corrects it for its Fire and Smoke Map:
`0.524 x cf_1 - 0.0862 x RH + 5.75` (Barkjohn et al. 2021, Atmos. Meas. Tech. 14, 4617).
"""

from __future__ import annotations

import os
from datetime import date
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from longrun.core.data.cache import COORD_PRECISION, fetch, peek
from longrun.core.data.forecast import describe_failure
from longrun.core.geo.gpx import haversine_m

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route

KEY_ENV_VAR = "LONGRUN_PURPLEAIR_API_KEY"
SENSORS_URL = "https://api.purpleair.com/v1/sensors"
HTTP_TIMEOUT_S = 15.0

FIELDS = ("latitude", "longitude", "location_type", "confidence", "humidity", "pm2.5_cf_1")
#: Degrees around the route's box: about the radius a sensor is matched within.
BOX_PAD_DEG = 0.03
SENSOR_RADIUS_M = 3000.0
#: Only sensors heard from in the last hour, whose two channels agree.
MAX_AGE_S = 3600
MIN_CONFIDENCE = 80.0
OUTSIDE = 0


class Sensor(BaseModel):
    model_config = {"frozen": True}

    lat: float
    lon: float
    pm2_5: float


class PurpleAir(BaseModel):
    sensors: list[Sensor] = Field(default_factory=list)
    reason: str | None = None

    def near(self, lat: float, lon: float) -> Sensor | None:
        if not self.sensors:
            return None
        best = min(self.sensors, key=lambda s: haversine_m(lat, lon, s.lat, s.lon))
        return best if haversine_m(lat, lon, best.lat, best.lon) <= SENSOR_RADIUS_M else None


def corrected(cf_1: float, humidity: float) -> float:
    """EPA's US-wide correction. Never below zero, which its intercept can reach."""
    return max(0.524 * cf_1 - 0.0862 * humidity + 5.75, 0.0)


def sensors_args(route: Route) -> dict[str, Any]:
    """The query, less the key: a key in a cache key is a secret on disk."""
    lats, lons = [p.lat for p in route.points], [p.lon for p in route.points]
    return {
        "fields": ",".join(FIELDS),
        "location_type": OUTSIDE,
        "max_age": MAX_AGE_S,
        "nwlng": round(min(lons) - BOX_PAD_DEG, COORD_PRECISION),
        "nwlat": round(max(lats) + BOX_PAD_DEG, COORD_PRECISION),
        "selng": round(max(lons) + BOX_PAD_DEG, COORD_PRECISION),
        "selat": round(min(lats) - BOX_PAD_DEG, COORD_PRECISION),
    }


def parse_sensors(payload: dict[str, Any]) -> list[Sensor]:
    """`fields` names the columns of every row in `data`."""
    fields = payload.get("fields") or []
    out: list[Sensor] = []
    for row in payload.get("data") or []:
        found = dict(zip(fields, row, strict=False))
        if found.get("location_type", OUTSIDE) != OUTSIDE:
            continue
        numbers = [found.get(k) for k in ("latitude", "longitude", "pm2.5_cf_1", "humidity")]
        if any(value is None for value in numbers):
            continue
        if float(found.get("confidence") or 0.0) < MIN_CONFIDENCE:
            continue
        lat, lon, cf_1, humidity = (float(value) for value in numbers if value is not None)
        out.append(Sensor(lat=lat, lon=lon, pm2_5=corrected(cf_1, humidity)))
    return out


def route_purpleair(route: Route, ctx: ScorerContext, day: date) -> PurpleAir:
    """Sensors beside a route now, or why they were not asked."""
    if not route.points:
        return PurpleAir(reason="no route to ask about")
    args = sensors_args(route)
    key = os.environ.get(KEY_ENV_VAR, "").strip()
    if not key:
        held = peek(ctx.cache, "purpleair.sensors", args, day)
        if held is None:
            return PurpleAir(reason=f"{KEY_ENV_VAR} is not set (https://develop.purpleair.com)")
        return PurpleAir(sensors=parse_sensors(held))

    def ask() -> Any:
        import httpx

        ctx.budget.spend_api_call()
        response = httpx.get(
            SENSORS_URL, params=args, headers={"X-API-Key": key}, timeout=HTTP_TIMEOUT_S
        )
        response.raise_for_status()
        return response.json()

    try:
        sensors = parse_sensors(fetch(ctx.cache, "purpleair.sensors", args, day, ask))
    except Exception as exc:
        return PurpleAir(reason=describe_failure(exc))
    return PurpleAir(sensors=sensors, reason=None if sensors else "no sensor beside the route")


__all__ = [
    "KEY_ENV_VAR",
    "PurpleAir",
    "Sensor",
    "corrected",
    "parse_sensors",
    "route_purpleair",
    "sensors_args",
]
