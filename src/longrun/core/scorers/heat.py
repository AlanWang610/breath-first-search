"""Heat stress as WBGT, against a floor the user cannot lower (scope 7.4, 8.3).

Scope §7.4: "WBGT or UTCI per segment **from sun exposure + temp + humidity + wind**". WBGT,
because §8.3's thresholds are stated in it — soft above 26 °C, hard above 30 °C (ADR 0004) —
and by Liljegren's heat balance, which takes all four inputs (ADR 0074).

**What stands in when an input is missing**, best first, and `basis` says which was used:

* `sun_exposure`'s own direct and diffuse light, with the skyline taken out of the beam;
* an open sky at that hour, when there was no surface model: the most sun it could be;
* the ACSM / Australian Bureau of Meteorology approximation from temperature and humidity
  alone, when the forecast carried no wind. It assumes strong sun and a light breeze, so it
  is a fair midday figure and reads high at night and under cloud.

**The threshold is a floor, not a preference.** Scope §6.3 puts WBGT among the safety
floors "outside the profile and not lowerable", and `floors.WBGT_HARD_C` has existed since
M1.3 with nothing reading it. This is what reads it. The *tier* is physiological rather
than safety (§8.4) — which is not a contradiction: the tier says what kind of harm it is,
the floor says which threshold was crossed.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np

from longrun.core.data.forecast import route_forecast, window_gap_entry
from longrun.core.geo.heat_balance import pressure_hpa, wbgt_outdoor, wind_at_2m
from longrun.core.geo.solar import clear_sky, solar_positions
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.preferences.floors import WBGT_HARD_C
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.scorers.base import unavailable
from longrun.core.scorers.sun import irradiance

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Sequence
    from datetime import datetime

    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route, Segment

name = "heat_stress"

#: Scope 8.3's soft threshold. Not marked "(profile)" there, so it is fixed like the hard
#: one: heat is physiology, and scope 6.3 keeps it out of the preference model entirely.
WBGT_SOFT_C = 26.0

#: Magnus coefficients for saturation vapour pressure over water, hPa.
MAGNUS_A = 6.105
MAGNUS_B = 17.27
MAGNUS_C = 237.7

#: How the number was reached, in the order preferred. See the module docstring.
MEASURED_SUN = "sun, wind, temperature and humidity"
OPEN_SKY = "open sky, wind, temperature and humidity"
SIMPLIFIED = "temperature and humidity only"

#: Confidence by basis. With measured sun it is the sun measurement's own, but never below
#: this: temperature, humidity and wind were still known.
MEASURED_SUN_FLOOR = 0.6
OPEN_SKY_CONFIDENCE = 0.6
SIMPLIFIED_CONFIDENCE = 0.5


def vapour_pressure_hpa(temp_c: float, relative_humidity_pct: float) -> float:
    """Partial pressure of water vapour, by the Magnus formula."""
    saturation = MAGNUS_A * math.exp(MAGNUS_B * temp_c / (MAGNUS_C + temp_c))
    return saturation * min(max(relative_humidity_pct, 0.0), 100.0) / 100.0


def wbgt_c(temp_c: float, relative_humidity_pct: float) -> float:
    """The ACSM / BoM approximation, for a forecast that carried no wind."""
    return 0.567 * temp_c + 0.393 * vapour_pressure_hpa(temp_c, relative_humidity_pct) + 3.94


#: What the model reads of a forecast.
WEATHER = ("temp_c", "relative_humidity_pct", "wind_speed_ms")


def segment_means(values: np.ndarray, segments: Sequence[Segment]) -> np.ndarray:
    """The mean over each segment's own points: `np.mean`'s sum, without its overhead, which
    was most of asking it of every segment at thirteen hours of a day."""
    spans = [values[s.start_idx : s.end_idx + 1] for s in segments]
    return np.array([np.add.reduce(span) / span.size for span in spans])


def segment_altitude(route: Route, segments: Sequence[Segment]) -> np.ndarray:
    """Metres above the sea, and none where nobody knows: it is only for the air pressure."""
    heights = [
        [p.ele_m for p in route.points[s.start_idx : s.end_idx + 1] if p.ele_m is not None]
        for s in segments
    ]
    return np.array([float(np.mean(h)) if h else 0.0 for h in heights])


def segment_wbgt(
    altitude: np.ndarray,
    segments: Sequence[Segment],
    weather: dict[str, np.ndarray],
    direct: np.ndarray,
    diffuse: np.ndarray,
    elevation: np.ndarray,
) -> dict[str, np.ndarray]:
    """WBGT and its parts per segment. NaN where the forecast was missing a needed field.

    `altitude`, `weather`, `direct` and `diffuse` are per segment; `elevation` is the sun's, in
    radians, per route point. The start-time sweep calls this at other hours, so the row for
    the requested start is the figure `heat_stress` reports and not a second opinion.
    """
    sine = segment_means(np.clip(np.sin(elevation), 0.0, 1.0), segments)
    temp, humidity, wind = (weather[field] for field in WEATHER)
    low_wind = wind_at_2m(wind, direct + diffuse, sine)
    model = wbgt_outdoor(temp, humidity, low_wind, direct, diffuse, sine, pressure_hpa(altitude))
    simple = np.array([wbgt_c(t, h) for t, h in zip(temp, humidity, strict=True)])
    return {
        "wbgt_c": np.where(np.isnan(wind), simple, model.wbgt_c),
        "globe_temp_c": model.globe_c,
        "natural_wet_bulb_c": model.natural_wet_bulb_c,
        "wind_2m_ms": low_wind,
    }


def severity_for(wbgt: float) -> float:
    """0 at the soft threshold, 1.0 at the hard one, saturating above.

    Linear between the two numbers scope 8.3 states, so a segment at 28 C reads as half
    way to a hard flag rather than as an arbitrary curve.
    """
    span = WBGT_HARD_C - WBGT_SOFT_C
    return min(max((wbgt - WBGT_SOFT_C) / span, 0.0), 1.0) if span > 0 else 0.0


def _sun_by_segment(results: list[ScorerResult] | None) -> dict[str, SegmentMeasurement]:
    """`sun_exposure`'s measurements, if it ran and measured light. Empty when it did not."""
    sun = next((r for r in results or [] if r.name == "sun_exposure"), None)
    if sun is None:
        return {}
    return {m.segment_id: m for m in sun.measurements if m.values.get("direct_w_m2") is not None}


def heat_stress(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
    prior: list[ScorerResult] | None = None,
) -> ScorerResult:
    """WBGT per segment at its arrival time, flagged against the fixed floors."""
    if not etas:
        return unavailable(name, "no ETA vector: heat is only defined at a time")

    forecast = route_forecast(route, ctx, etas[0].date(), etas=etas)
    if not forecast.answered or forecast.utc_offset_hours is None:
        # Said here because the warning is made of it, and "not yet" is worth a second look later.
        why = "; ".join(dict.fromkeys(site.reason for site in forecast.sites if site.reason))
        return unavailable(
            name,
            "no forecast: WBGT needs temperature and humidity, and neither may be assumed"
            + (f" ({why})" if why else ""),
            kind="forecast",
        )

    readings = forecast.for_segments(segments, etas)
    lat, lon, offset = route.points[0].lat, route.points[0].lon, forecast.utc_offset_hours
    position = solar_positions(etas, lat, lon, offset)

    measured = _sun_by_segment(prior)
    basis = MEASURED_SUN if all(s.id in measured for s in segments) else OPEN_SKY
    if basis == MEASURED_SUN:
        direct, diffuse = (
            np.array([float(measured[s.id].values[key] or 0.0) for s in segments])
            for key in ("direct_w_m2", "diffuse_w_m2")
        )
    else:
        cloud = [
            None if (r := forecast.at_distance(p.cum_dist_m, when)) is None else r.cloud_cover_pct
            for p, when in zip(route.points, etas, strict=True)
        ]
        open_sky = np.ones(len(route.points))
        beam, sky = irradiance(
            position, clear_sky(etas, lat, lon, offset), open_sky, cloud, position.above_horizon
        )
        direct, diffuse = (
            np.array([float(np.mean(light[s.start_idx : s.end_idx + 1])) for s in segments])
            for light in (beam, sky)
        )

    weather = {
        field: np.array(
            [np.nan if (v := getattr(r, field, None)) is None else float(v) for r in readings],
            dtype=float,
        )
        for field in WEATHER
    }
    altitude = segment_altitude(route, segments)
    parts = segment_wbgt(altitude, segments, weather, direct, diffuse, position.elevation)
    result = ScorerResult(name=name)
    values: list[float] = []
    used: set[str] = set()
    # The runner's own floor where they raised it (scope 6.3). A hard flag is at full
    # severity wherever its floor stands.
    floor = ctx.standing.floors.wbgt_hard_c
    soft = min(WBGT_SOFT_C, floor)

    for index, (segment, reading) in enumerate(zip(segments, readings, strict=True)):
        sun = measured.get(segment.id)
        shaded = None if sun is None else sun.values.get("shaded_fraction")
        exposure = None if shaded is None else 1.0 - float(shaded)
        temp = None if reading is None else reading.temp_c
        humidity = None if reading is None else reading.relative_humidity_pct

        if temp is None or humidity is None:
            result.measurements.append(
                SegmentMeasurement(
                    segment_id=segment.id,
                    values={"wbgt_c": None, "temp_c": temp, "sunlit_fraction": exposure},
                    confidence=0.0,
                )
            )
            continue

        wind = None if reading is None else reading.wind_speed_ms
        how = SIMPLIFIED if wind is None else basis
        used.add(how)
        if how == SIMPLIFIED:
            confidence = SIMPLIFIED_CONFIDENCE
        elif sun is None:
            confidence = OPEN_SKY_CONFIDENCE
        else:
            confidence = max(sun.confidence, MEASURED_SUN_FLOOR)

        wbgt = float(parts["wbgt_c"][index])
        values.append(wbgt)
        thermometers = {
            key: None if wind is None else float(parts[key][index])
            for key in ("globe_temp_c", "natural_wet_bulb_c", "wind_2m_ms")
        }
        result.measurements.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values={
                    "wbgt_c": wbgt,
                    "temp_c": temp,
                    "relative_humidity_pct": humidity,
                    "wind_speed_ms": wind,
                    **thermometers,
                    "solar_w_m2": float(direct[index] + diffuse[index]),
                    "sunlit_fraction": exposure,
                    "basis": how,
                },
                confidence=confidence,
            )
        )

        if wbgt <= soft:
            continue
        hard = wbgt > floor
        light = f", {direct[index] + diffuse[index]:.0f} W/m2 of sun"
        breeze = "" if wind is None else f", {wind:.0f} m/s wind"
        result.flags.append(
            Flag(
                scorer=name,
                segment_id=segment.id,
                kind=FlagKind.HARD if hard else FlagKind.SOFT,
                # Physiological, not safety: scope 8.4 puts heat in the second tier. The
                # floor decides which threshold was crossed, the tier what kind of harm.
                tier=Tier.PHYSIOLOGICAL,
                severity=1.0 if hard else severity_for(wbgt),
                reason_code="wbgt_above_hard_floor" if hard else "wbgt_above_soft_threshold",
                detail=(
                    f"WBGT {wbgt:.1f} C at {temp:.0f} C / {humidity:.0f}% RH{light}{breeze}"
                    if how != SIMPLIFIED
                    else f"WBGT {wbgt:.1f} C at {temp:.0f} C / {humidity:.0f}% RH, from {how}"
                ),
            )
        )

    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "max_wbgt_c": max(values) if values else None,
                "mean_wbgt_c": (sum(values) / len(values)) if values else None,
                "soft_threshold_c": soft,
                "hard_floor_c": floor,
                "formula": f"Liljegren et al. 2008, from {basis}",
                "segments_above_soft": sum(1 for v in values if v > soft),
            },
            confidence=1.0,
        )
    )
    if SIMPLIFIED in used:
        result.coverage.append(
            CoverageEntry(
                source="forecast",
                kind="wind",
                checked=False,
                reason=f"no wind for some hours: WBGT there is from {SIMPLIFIED}",
            )
        )
    if OPEN_SKY in used:
        result.coverage.append(
            CoverageEntry(
                source="sun_exposure",
                kind="shade",
                checked=False,
                reason="no shade measurement: WBGT assumes open sky, the most sun it could be",
            )
        )
    result.coverage.extend(forecast.coverage())
    gap = window_gap_entry(forecast, readings)
    if gap is not None:
        result.coverage.append(gap)
    return result


score = heat_stress

__all__ = [
    "MEASURED_SUN",
    "OPEN_SKY",
    "SIMPLIFIED",
    "WBGT_SOFT_C",
    "heat_stress",
    "name",
    "score",
    "segment_wbgt",
    "severity_for",
    "vapour_pressure_hpa",
    "wbgt_c",
]
