"""Modelled air quality along a route, hour by hour (scope 7.4, 14).

Open-Meteo's air-quality endpoint: US AQI and PM2.5 on a grid, keyless, through the same cache
as the weather (ADR 0006). It publishes a model (CAMS), and a model over a street canyon is not
a measurement in it. The agencies' own forecast and monitors are `core.data.airnow`; this is
what is left for a place or an hour they do not speak for, and the only one of the two with a
number for each hour of a run (ADR 0075).

Scope 7.4's signature is `air_quality(gpx, date)` - by date, unlike every other environment
tool. That is the scope's inconsistency with its own "time-aware everything" principle, and
this module resolves it the other way: the series is hourly and is read at the ETA, because a
route that finishes at dusk meets a different AQI from one that finishes at noon.

**Same clock convention as `core.data.forecast`, and for the same reason** (ADR 0045).
`AirHour.time` is a naive **UTC** instant; an ETA is a naive **local** wall clock; and
`RouteAirQuality.at_distance` is the one place the two meet. Both resolve their offset through
`forecast.route_offset`, so weather and air quality can never be read on two different clocks,
and both ask for every UTC day the plan touches (`forecast.utc_days`, ADR 0075).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from longrun.core.data.cache import COORD_PRECISION, Ahead, answer, fetch_ahead
from longrun.core.data.forecast import (
    DEFAULT_SPACING_M,
    MAX_SAMPLE_POINTS,
    MAX_SILENCES,
    Failed,
    ForecastSite,
    as_naive_utc,
    describe_failure,
    missing,
    route_offset,
    sites_for,
    to_utc,
    utc_days,
)
from longrun.core.data.outage import within
from longrun.core.data.reach import AIR, ask_for_day
from longrun.core.models.context import BudgetExceeded
from longrun.core.models.coverage import CoverageEntry

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Sequence

    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route

OPEN_METEO_AIR_ROOT = AIR.url

#: Hourly fields, as a tuple so the cache key cannot change because a set iterated
#: differently.
AIR_FIELDS = ("pm2_5", "pm10", "us_aqi")

HTTP_TIMEOUT_S = 10.0

#: Air quality varies over kilometres, not metres, and the model grid is coarser than the
#: weather one. Sampling as densely as the forecast would spend calls for identical answers.
DEFAULT_AIR_SPACING_M = DEFAULT_SPACING_M * 2


#: How far from an hour a reading of it may be used. Past that it is another hour's air.
MAX_HOUR_GAP = timedelta(hours=1)


class AirHour(BaseModel):
    """One hour of air quality at one place."""

    model_config = {"frozen": True}

    #: **Naive UTC, always**, the same convention `forecast.HourlyPoint.time` keeps. An ETA
    #: is naive *local*; `RouteAirQuality.at_distance` is where the two are reconciled.
    time: datetime
    us_aqi: float | None = None
    pm2_5: float | None = None
    pm10: float | None = None

    @property
    def empty(self) -> bool:
        """Whether the hour is there and nothing was given for it."""
        return self.us_aqi is None and self.pm2_5 is None and self.pm10 is None


class AirSite(BaseModel):
    site: ForecastSite
    hours: list[AirHour] = Field(default_factory=list)
    reason: str | None = None

    def at(self, when: datetime) -> AirHour | None:
        """Nearest hour to a **UTC instant**, not interpolated.

        An AQI is a banded index over an hour, and averaging two bands produces a number
        that is in neither. The underlying PM2.5 could be interpolated; reporting them from
        the same hour keeps the pair consistent.

        `when` is naive UTC, matching `AirHour.time` — not a plan ETA, which is naive local
        and which `RouteAirQuality.at_distance` converts (ADR 0045).

        None more than an hour outside the series, as `forecast.SiteForecast.at` returns
        None outside its own. It used to clamp, and an evening was given noon's air.
        """
        if not self.hours:
            return None
        when = as_naive_utc(when)
        nearest = min(self.hours, key=lambda h: abs(h.time - when))
        return nearest if abs(nearest.time - when) <= MAX_HOUR_GAP else None


class RouteAirQuality(BaseModel):
    """Every site along one route, and the offset its ETAs are read with (ADR 0045)."""

    sites: list[AirSite] = Field(default_factory=list)
    #: Hours from UTC, `datetime.utcoffset`'s sense. Required and not defaulted, for the
    #: reason `forecast.RouteForecast.utc_offset_hours` gives at length: `None` means the
    #: offset could not be resolved and every reading is then absent, because a defaulted
    #: zero is an assumption that looks exactly like a measurement.
    utc_offset_hours: float | None
    #: How it was arrived at, in `solar.utc_offset_for`'s words (ADR 0008).
    utc_offset_source: str | None = None

    @property
    def answered(self) -> bool:
        return any(site.hours for site in self.sites)

    def at_distance(self, cum_dist_m: float, when: datetime) -> AirHour | None:
        """Air quality at a place, at a **naive local** ETA.

        The local-to-UTC step is here rather than in `scorers.air_quality`, so the scorer
        and the weather scorers cannot drift apart over what a timestamp means.
        """
        with_hours = [s for s in self.sites if s.hours]
        if not with_hours or self.utc_offset_hours is None:
            return None
        nearest = min(with_hours, key=lambda s: abs(s.site.cum_dist_m - cum_dist_m))
        return nearest.at(to_utc(when, self.utc_offset_hours))

    def coverage(self, readings: Sequence[AirHour | None] = ()) -> list[CoverageEntry]:
        """What the model gave for the run, whose `readings` are one a segment.

        Past its last hour it answers with the hours and nothing in them, which is no answer.
        """
        answered = sum(1 for s in self.sites if s.hours)
        if answered:
            missing = sum(1 for reading in readings if reading is None or reading.empty)
            said = f"{answered} of {len(self.sites)} sites, modelled (CAMS) rather than measured"
            if missing:
                said += f"; nothing for {missing} of {len(readings)} segments' arrival times"
            nothing = 0 < missing == len(readings)
            return [
                CoverageEntry(
                    source="open_meteo",
                    kind="air_quality",
                    checked=not nothing,
                    reason=self._ended() if nothing else said,
                )
            ]
        reasons = sorted({s.reason or "unknown" for s in self.sites})
        return [
            CoverageEntry(
                source="open_meteo",
                kind="air_quality",
                checked=False,
                reason="; ".join(reasons) or "no site answered",
            )
        ]

    def _ended(self) -> str:
        """Why sites that answered have nothing for any hour of the run."""
        said = "nothing for the hours of this run"
        given = [h.time for s in self.sites for h in s.hours if not h.empty]
        if not given or self.utc_offset_hours is None:
            return said
        last = max(given) + timedelta(hours=self.utc_offset_hours)
        return f"{said}: the last hour the model gave is {last:%Y-%m-%d %H:%M} local"


def air_args(lat: float, lon: float, day: date) -> dict[str, Any]:
    """Cache-key inputs for one UTC day, rounded before hashing like the weather client's."""
    return {
        "latitude": round(lat, COORD_PRECISION),
        "longitude": round(lon, COORD_PRECISION),
        "hourly": AIR_FIELDS,
        "start_date": day.isoformat(),
        "end_date": day.isoformat(),
        "timezone": "UTC",
    }


def parse_air(payload: dict[str, Any]) -> list[AirHour]:
    hourly = payload.get("hourly") or {}
    stamps = hourly.get("time") or []
    columns = {name: hourly.get(name) or [] for name in AIR_FIELDS}
    out: list[AirHour] = []
    for i, stamp in enumerate(stamps):
        try:
            when = datetime.fromisoformat(str(stamp))
        except ValueError:
            continue
        values = {
            name: (float(col[i]) if i < len(col) and col[i] is not None else None)
            for name, col in columns.items()
        }
        out.append(AirHour(time=as_naive_utc(when), **values))
    return out


def _get(args: dict[str, Any]) -> Any:
    import httpx

    response = httpx.get(
        OPEN_METEO_AIR_ROOT,
        params={**args, "hourly": ",".join(AIR_FIELDS)},
        headers={"Accept": "application/json"},
        timeout=within(HTTP_TIMEOUT_S),
    )
    response.raise_for_status()
    return response.json()


def _site_day(site: ForecastSite, ctx: ScorerContext, day: date) -> Ahead:
    args = air_args(site.lat, site.lon, day)
    call = partial(ask_for_day, ctx, AIR, day, partial(_get, args), patience=MAX_SILENCES)
    return Ahead("open_meteo.air_quality", args, day, call)


def _site_hours(
    site: ForecastSite, ctx: ScorerContext, days: Sequence[date], failed: Failed
) -> AirSite:
    hours: list[AirHour] = []
    reason = "no hours returned"
    for day in days:
        one = _site_day(site, ctx, day)
        try:
            payload = answer(ctx.cache, failed, one.tool, one.args, day, one.call)
        except BudgetExceeded:
            raise
        except Exception as exc:  # one day missing does not take the others with it
            reason = describe_failure(missing(ctx, AIR, day, exc))
            continue
        hours.extend(parse_air(payload or {}))
    return AirSite(site=site, hours=hours, reason=None if hours else reason)


def route_air_quality(
    route: Route,
    ctx: ScorerContext,
    day: date,
    *,
    etas: Sequence[datetime] = (),
    spacing_m: float = DEFAULT_AIR_SPACING_M,
    max_points: int = MAX_SAMPLE_POINTS,
) -> RouteAirQuality:
    """Hourly AQI and PM2.5 at points along the route, through the cache.

    The offset comes from `forecast.route_offset`, the same call `route_forecast` makes, so
    a plan's air quality and its weather are read at the same instant (ADR 0045).
    """
    offset, how = route_offset(route, ctx)
    days = utc_days(day, offset, *etas)
    results: list[AirSite] = []
    exhausted = False

    sites = sites_for(route, ctx, "air", spacing_m=spacing_m, max_points=max_points)
    ahead = [_site_day(site, ctx, day) for site in sites for day in days]
    failed = fetch_ahead(ctx.cache, ahead)
    for site in sites:
        if not exhausted:
            try:
                results.append(_site_hours(site, ctx, days, failed))
                continue
            except BudgetExceeded:
                exhausted = True
        results.append(AirSite(site=site, reason="external API budget exhausted"))

    return RouteAirQuality(sites=results, utc_offset_hours=offset, utc_offset_source=how)


__all__ = [
    "AIR_FIELDS",
    "DEFAULT_AIR_SPACING_M",
    "OPEN_METEO_AIR_ROOT",
    "AirHour",
    "AirSite",
    "RouteAirQuality",
    "air_args",
    "parse_air",
    "route_air_quality",
]
