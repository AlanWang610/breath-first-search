"""AQI forecast and current PM2.5 along the corridor (scope 7.4).

Measurement only. Scope 8.3's threshold table has no air-quality row, so nothing here flags:
what an AQI of 130 *means* for a given runner is not something this project has been told, and
inventing a threshold would be attaching a sign to a measurement - the one thing scope 3.2
forbids a scorer to do.

Two questions, answered separately because they are about different times (ADR 0075):

* **The AQI to expect.** `us_aqi` is the local agency's own forecast for the date where AirNow
  carries a number for it, else Open-Meteo's model at the arrival hour. `aqi_source` says
  which, and `modelled_us_aqi` is always the model's: a day's forecast has no hours in it, and
  the model does.
* **The PM2.5 now.** `observed_pm2_5_ug_m3` is the nearest AirNow monitor's latest hour, and
  `sensor_pm2_5_ug_m3` the nearest PurpleAir sensor's where the user has a key. Neither is a
  forecast, and `observed_at_utc` says when it was.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from longrun.core.data.air import route_air_quality
from longrun.core.data.airnow import (
    AREA_RADIUS_M,
    AirNow,
    AreaAqi,
    as_utc_label,
    route_airnow,
    severity,
)
from longrun.core.data.purpleair import PurpleAir, route_purpleair
from longrun.core.geo.gpx import haversine_m
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.measurement import ScorerResult, SegmentMeasurement
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.scorers.base import unavailable

if TYPE_CHECKING:  # pragma: no cover
    from datetime import date, datetime

    from longrun.core.data.air import AirHour
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route, Segment

name = "air_quality"

AIRNOW = "AirNow forecast"
MODEL = "Open-Meteo (CAMS model)"

#: A forecast for a metro area is not a reading beside the road, and a model less so.
AIRNOW_CONFIDENCE = 0.8
MODEL_CONFIDENCE = 0.6


def air_quality(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """US AQI and particulate concentrations per segment, at its arrival time."""
    if not etas:
        return unavailable(name, "no ETA vector: air quality is only defined at a time")

    day = etas[0].date()
    air = route_air_quality(route, ctx, day, etas=etas)
    # A forecast is for a date, and a run past midnight is on two of them.
    by_day = {
        each: route_airnow(route, ctx, each, air.utc_offset_hours)
        for each in sorted({day, etas[-1].date()})
    }
    airnow = by_day[day]
    purpleair = route_purpleair(route, ctx, day)

    result = ScorerResult(name=name)
    expected: list[float] = []
    observed: list[float] = []
    readings: list[AirHour | None] = []
    sources: set[str] = set()
    areas: dict[tuple[date, str], AreaAqi] = {}

    for segment in segments:
        when = etas[segment.start_idx] if segment.start_idx < len(etas) else etas[0]
        middle = route.points[(segment.start_idx + segment.end_idx) // 2]
        centre = segment.cum_start_m + segment.length_m / 2.0
        reading = air.at_distance(centre, when)
        readings.append(reading)
        modelled = None if reading is None else reading.us_aqi

        area = by_day.get(when.date(), airnow).area_near(middle.lat, middle.lon)
        monitor = airnow.monitor_near(middle.lat, middle.lon)
        sensor = purpleair.near(middle.lat, middle.lon)

        aqi, source, confidence = modelled, MODEL, MODEL_CONFIDENCE
        if area is not None:
            areas[when.date(), area.area] = area
            if area.aqi is not None:
                aqi, source, confidence = area.aqi, AIRNOW, AIRNOW_CONFIDENCE
        if aqi is not None:
            expected.append(aqi)
            sources.add(source)
        if monitor is not None:
            observed.append(monitor.pm2_5)

        result.measurements.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values={
                    "us_aqi": aqi,
                    "aqi_source": None if aqi is None else source,
                    "aqi_category": None if area is None else area.category,
                    "modelled_us_aqi": modelled,
                    "pm2_5_ug_m3": None if reading is None else reading.pm2_5,
                    "pm10_ug_m3": None if reading is None else reading.pm10,
                    "observed_pm2_5_ug_m3": None if monitor is None else monitor.pm2_5,
                    "monitor_km": None
                    if monitor is None
                    else round(
                        haversine_m(middle.lat, middle.lon, monitor.lat, monitor.lon) / 1000, 1
                    ),
                    "sensor_pm2_5_ug_m3": None if sensor is None else sensor.pm2_5,
                },
                confidence=confidence if aqi is not None else 0.0,
            )
        )

    worst = max(areas.values(), key=lambda a: severity(a.category), default=None)
    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "max_us_aqi": max(expected) if expected else None,
                "mean_us_aqi": (sum(expected) / len(expected)) if expected else None,
                # Beside the number, not derived from it: an agency may forecast "Unhealthy" and
                # publish no figure, and the figure above is then the model's.
                "worst_forecast_category": worst.category if worst else None,
                "max_observed_pm2_5_ug_m3": max(observed) if observed else None,
                "observed_at_utc": airnow.observed_at.isoformat()
                if observed and airnow.observed_at
                else None,
                "reporting_area": "; ".join(sorted({area for _, area in areas})) or None,
                "sites": len(air.sites),
                "sites_answered": sum(1 for s in air.sites if s.hours),
                "source": " and ".join(sorted(sources)) or None,
            },
            confidence=1.0 if expected else 0.0,
        )
    )
    result.coverage.extend(air.coverage(readings))
    result.coverage.extend(_airnow_coverage(airnow, areas, observed))
    result.coverage.append(_purpleair_coverage(purpleair))
    return result


def _forecast_text(area: AreaAqi) -> str:
    """`Portland, OR: AQI 50, Good`, and only the category where the agency gave no number."""
    number = None if area.aqi is None else f"AQI {area.aqi:.0f}"
    return f"{area.area}: {', '.join(p for p in (number, area.category) if p) or 'no figure'}"


def _airnow_coverage(
    airnow: AirNow, areas: dict[tuple[date, str], AreaAqi], observed: list[float]
) -> list[CoverageEntry]:
    """Two lines: the forecast and the monitors fail separately, and mean separate things."""
    agencies = sorted({a.agency for a in areas.values() if a.agency})
    credit = f"; data from {', '.join(agencies)}" if agencies else ""
    far = f"no reporting area within {AREA_RADIUS_M / 1000:.0f} km has a forecast for this date"
    days = {day for day, _ in areas}
    said = [
        _forecast_text(areas[each]) + (f" on {each[0].isoformat()}" if len(days) > 1 else "")
        for each in sorted(areas)
    ]
    forecast = CoverageEntry(
        source="airnow",
        kind="aqi_forecast",
        checked=bool(areas),
        reason=f"forecast for {'; '.join(said)}{credit}"
        if areas
        else airnow.forecast_reason or far,
    )
    when = "" if airnow.observed_at is None else f" at {as_utc_label(airnow.observed_at)}"
    monitors = CoverageEntry(
        source="airnow",
        kind="pm2_5_observed",
        checked=bool(observed),
        reason=f"nearest monitor, up to {max(observed):.1f} ug/m3{when}; "
        "preliminary, not a forecast"
        if observed
        else airnow.observed_reason or "no PM2.5 monitor within reach of the route",
    )
    return [forecast, monitors]


def _purpleair_coverage(purpleair: PurpleAir) -> CoverageEntry:
    when = "" if purpleair.read_at is None else f" at {as_utc_label(purpleair.read_at)}"
    return CoverageEntry(
        source="purpleair",
        kind="pm2_5_observed",
        checked=bool(purpleair.sensors),
        reason=purpleair.reason
        or f"{len(purpleair.sensors)} sensor(s) by the route{when}, with EPA's correction",
    )


score = air_quality

__all__ = ["air_quality", "name", "score"]
