"""AirNow: the agencies' own AQI forecast, and what their monitors measured (scope 7.4).

Scope 7.4 names AirNow first, and ADR 0006 passed it over because its API wants a key. The
same data is published as files that want none (ADR 0075): EPA's file products at
`files.airnowtech.org`, described at docs.airnowapi.org. Two are read:

* `reportingarea.dat` - per reporting area, the forecast for each day up to about five ahead
  and the latest observed AQI. A day's file stays in its dated directory, so a past plan can
  be asked for again; a day that has not begun has no directory, and `today/` is read.
* `HourlyAQObs_YYYYMMDDHH.dat` - every monitor's concentrations for one UTC hour, out about
  two hours later.

Both are national and a megabyte or more, so what is cached is the few rows near the route:
keyed on a one-degree cell rather than on the line, or every redraw would fetch them again.

**Preliminary.** AirNow's data-use guidelines ask that its data be called that, that the
agencies be credited, and that a forecast be passed on unaltered. An area whose agency
published a category and no number is reported as exactly that.
"""

from __future__ import annotations

import csv
import io
import math
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from longrun.core.data.cache import fetch
from longrun.core.data.forecast import DEFAULT_USER_AGENT, ask, describe_failure
from longrun.core.data.outage import within
from longrun.core.geo.gpx import haversine_m

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route

AIRNOW_ROOT = "https://files.airnowtech.org/airnow"
HTTP_TIMEOUT_S = 30.0

#: Rows are kept this far around the route's one-degree cell: past any match radius below.
CELL_PAD_DEG = 1.5
#: How far a reporting area's centre may be and still speak for a place. Areas are metro-sized.
AREA_RADIUS_M = 50_000.0
#: How far a monitor may be. Beyond this it is somebody else's air.
MONITOR_RADIUS_M = 40_000.0
#: The AQI's categories, least harmful first. A word that is not one of them ranks below all.
CATEGORIES = (
    "Good",
    "Moderate",
    "Unhealthy for Sensitive Groups",
    "Unhealthy",
    "Very Unhealthy",
    "Hazardous",
)
#: Hours to step back when the newest is not out yet.
OBSERVATION_TRIES = 4


class AreaAqi(BaseModel):
    """One reporting area's forecast for the plan's date."""

    model_config = {"frozen": True}

    area: str
    lat: float
    lon: float
    #: The highest of the pollutants forecast, which is how an AQI is reported. None where
    #: the agency published a category alone.
    aqi: float | None = None
    category: str | None = None
    pollutant: str | None = None
    agency: str | None = None


class Monitor(BaseModel):
    """One monitor's PM2.5 for the observed hour."""

    model_config = {"frozen": True}

    name: str
    lat: float
    lon: float
    pm2_5: float


class AirNow(BaseModel):
    """What AirNow said near one route."""

    areas: list[AreaAqi] = Field(default_factory=list)
    monitors: list[Monitor] = Field(default_factory=list)
    #: The start of the observed hour, naive UTC.
    observed_at: datetime | None = None
    #: Why a half is missing, in the coverage line's words.
    forecast_reason: str | None = None
    observed_reason: str | None = None

    def area_near(self, lat: float, lon: float) -> AreaAqi | None:
        return _nearest(self.areas, lat, lon, AREA_RADIUS_M)

    def monitor_near(self, lat: float, lon: float) -> Monitor | None:
        return _nearest(self.monitors, lat, lon, MONITOR_RADIUS_M)


def _nearest[T: (AreaAqi, Monitor)](
    places: list[T], lat: float, lon: float, within_m: float
) -> T | None:
    if not places:
        return None
    best = min(places, key=lambda p: haversine_m(lat, lon, p.lat, p.lon))
    return best if haversine_m(lat, lon, best.lat, best.lon) <= within_m else None


def cell_of(route: Route) -> dict[str, int]:
    """The one-degree cell the route starts in: the cache key, and the filter's middle."""
    first = route.points[0]
    return {"lat": math.floor(first.lat), "lon": math.floor(first.lon)}


def _in_cell(cell: dict[str, int], lat: float, lon: float) -> bool:
    return (
        cell["lat"] - CELL_PAD_DEG <= lat <= cell["lat"] + 1 + CELL_PAD_DEG
        and cell["lon"] - CELL_PAD_DEG <= lon <= cell["lon"] + 1 + CELL_PAD_DEG
    )


def parse_reporting_areas(text: str, cell: dict[str, int]) -> list[dict[str, Any]]:
    """The forecast and observed rows near a cell. The day-old and the discussion are dropped."""
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) < 17 or parts[5] not in ("F", "O"):
            continue
        try:
            valid = datetime.strptime(parts[1], "%m/%d/%y").date()
            lat, lon = float(parts[9]), float(parts[10])
        except ValueError:
            continue
        if not _in_cell(cell, lat, lon):
            continue
        rows.append(
            {
                "type": parts[5],
                "date": valid.isoformat(),
                "time": parts[2],
                "primary": parts[6] == "Y",
                "area": f"{parts[7]}, {parts[8]}" if parts[8].strip() else parts[7],
                "lat": lat,
                "lon": lon,
                "pollutant": parts[11],
                "aqi": _number(parts[12]),
                "category": parts[13].strip() or None,
                "agency": parts[16].strip() or None,
            }
        )
    return rows


def parse_monitors(text: str, cell: dict[str, int]) -> list[dict[str, Any]]:
    """Every PM2.5 reading near a cell, in ug/m3."""
    rows: list[dict[str, Any]] = []
    for row in csv.DictReader(io.StringIO(text)):
        value = _number(row.get("PM25"))
        lat, lon = _number(row.get("Latitude")), _number(row.get("Longitude"))
        if value is None or lat is None or lon is None or not _in_cell(cell, lat, lon):
            continue
        if (row.get("PM25_Unit") or "").strip().upper() != "UG/M3":
            continue
        name = (row.get("SiteName") or "").strip()
        rows.append({"name": name, "lat": lat, "lon": lon, "pm2_5": value})
    return rows


def _number(text: str | None) -> float | None:
    try:
        value = float(text or "")
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def severity(category: str | None) -> int:
    """Where a category stands among `CATEGORIES`, or -1 for none and for one unheard of."""
    return CATEGORIES.index(category) if category in CATEGORIES else -1


def area_forecasts(rows: list[dict[str, Any]], day: date) -> list[AreaAqi]:
    """One forecast per area for one date: its worst pollutant, with a number if it has one."""
    by_area: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if row["type"] == "F" and row["date"] == day.isoformat():
            by_area.setdefault(row["area"], []).append(row)
    out: list[AreaAqi] = []
    for area, found in by_area.items():
        # Worst category first, since an agency may publish that and no number; then the
        # highest number, then the pollutant the agency led with.
        best = max(
            found,
            key=lambda r: (
                severity(r["category"]),
                r["aqi"] is not None,
                r["aqi"] or 0.0,
                r["primary"],
            ),
        )
        fields = {k: best[k] for k in ("lat", "lon", "aqi", "category", "pollutant", "agency")}
        out.append(AreaAqi(area=area, **fields))
    return out


def latest_hour(rows: list[dict[str, Any]], utc_offset_hours: float) -> datetime | None:
    """The start, in UTC, of the hour the newest observed AQI covers.

    A row's time is the local *end* of its hour. The route's own offset reads it: an area in
    the next zone over would be an hour out, which costs one more step back below.
    """
    ends = [end for row in rows if row["type"] == "O" and (end := _ends_at(row)) is not None]
    if not ends:
        return None
    return max(ends) - timedelta(hours=utc_offset_hours + 1.0)


def _ends_at(row: dict[str, Any]) -> datetime | None:
    """A row's own date and time. The file writes `3:00`, and only from ten o'clock two digits."""
    hour, _, minute = row["time"].partition(":")
    if not (hour.isdigit() and minute.isdigit()):
        return None
    return datetime.fromisoformat(row["date"]) + timedelta(hours=int(hour), minutes=int(minute))


def _get_text(url: str, ctx: ScorerContext) -> str | None:
    """One file's text, or None where there is no such file."""
    import httpx

    def get() -> str | None:
        response = httpx.get(
            url, headers={"User-Agent": DEFAULT_USER_AGENT}, timeout=within(HTTP_TIMEOUT_S)
        )
        if response.status_code == 404:
            return None
        return response.raise_for_status().content.decode("utf-8", errors="replace")

    return ask(ctx, AIRNOW_ROOT, get)


def _fetch_areas(cell: dict[str, int], day: date, ctx: ScorerContext) -> dict[str, Any]:
    dated = f"{AIRNOW_ROOT}/{day:%Y}/{day:%Y%m%d}/reportingarea.dat"
    for url in (dated, f"{AIRNOW_ROOT}/today/reportingarea.dat"):
        text = _get_text(url, ctx)
        if text is not None:
            return {"rows": parse_reporting_areas(text, cell)}
    raise LookupError("no reportingarea.dat for this date or today")


def _fetch_monitors(cell: dict[str, int], hour: datetime, ctx: ScorerContext) -> dict[str, Any]:
    for back in range(OBSERVATION_TRIES):
        at = hour - timedelta(hours=back)
        text = _get_text(f"{AIRNOW_ROOT}/{at:%Y}/{at:%Y%m%d}/HourlyAQObs_{at:%Y%m%d%H}.dat", ctx)
        if text is not None:
            return {"hour": at.isoformat(), "rows": parse_monitors(text, cell)}
    raise LookupError(f"no hourly file in the {OBSERVATION_TRIES} hours to {hour:%Y-%m-%d %H} UTC")


def route_airnow(
    route: Route, ctx: ScorerContext, day: date, utc_offset_hours: float | None
) -> AirNow:
    """The forecast for a date and the latest PM2.5 near a route, through the cache.

    Never raises for a missing answer: each half says why it is missing, and neither takes
    the modelled series down with it.
    """
    if not route.points or utc_offset_hours is None:
        return AirNow(forecast_reason="no route to ask about", observed_reason="no route")
    cell = cell_of(route)
    try:
        rows = fetch(ctx.cache, "airnow.areas", cell, day, lambda: _fetch_areas(cell, day, ctx))[
            "rows"
        ]
    except Exception as exc:
        reason = describe_failure(exc)
        return AirNow(forecast_reason=reason, observed_reason=reason)

    out = AirNow(areas=area_forecasts(rows, day))
    hour = latest_hour(rows, utc_offset_hours)
    if hour is None:
        out.observed_reason = "no agency near here reports an observed AQI"
        return out
    args = {**cell, "hour": hour.isoformat()}
    try:
        seen = fetch(
            ctx.cache, "airnow.monitors", args, day, lambda: _fetch_monitors(cell, hour, ctx)
        )
    except Exception as exc:
        out.observed_reason = describe_failure(exc)
        return out
    # A monitor reads a little below zero in clean air. That is its noise about nothing, and
    # no concentration (one in twenty did on 2026-12-24).
    out.monitors = [Monitor(**{**row, "pm2_5": max(row["pm2_5"], 0.0)}) for row in seen["rows"]]
    out.observed_at = datetime.fromisoformat(seen["hour"])
    if not out.monitors:
        out.observed_reason = "no PM2.5 monitor near here reported that hour"
    return out


def as_utc_label(when: datetime) -> str:
    """`2026-12-24 20:00 UTC`, for a coverage line."""
    return f"{when.replace(tzinfo=UTC):%Y-%m-%d %H:%M} UTC"


__all__ = [
    "AIRNOW_ROOT",
    "AREA_RADIUS_M",
    "CATEGORIES",
    "MONITOR_RADIUS_M",
    "AirNow",
    "AreaAqi",
    "Monitor",
    "area_forecasts",
    "as_utc_label",
    "cell_of",
    "latest_hour",
    "parse_monitors",
    "parse_reporting_areas",
    "route_airnow",
    "severity",
]
