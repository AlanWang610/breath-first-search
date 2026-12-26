"""Where the sun is, and how bright it would be with no clouds (scope 7.4).

Pure geometry and a clear-sky model. Nothing here reads the network, nothing here has a
cassette, and every number is reproducible from a timestamp and a coordinate — which is
why it lives in `core.geo` beside the ray-cast rather than inside a scorer. `sun_exposure`
and `lighting` both need it.

**The timezone problem M2 has to solve.** A plan carries a naive local start time
(`FrozenClock` takes one, `request.yaml` pins one), and solar position depends on the
actual UTC instant. An hour of error is fifteen degrees of azimuth, which moves a shadow
across the street — so this cannot be waved through.

The offset is **stated** by the caller, **looked up** from the coordinate through a
timezone database, or — only if both fail — **derived from longitude**, and which of the
three happened is reported rather than hidden (ADR 0008). Scope 3.6 applied to the clock.

The longitude fallback is kept and is a poor answer: it gives mean solar time, so it is
wrong by an hour wherever summer time is in force, which for a US route is most of the
running season. San Francisco in September is -7 and longitude says -8; Boston is -4 and
longitude says -5. It survives only because a lookup can fail on a coordinate no zone
polygon covers, and a wrong hour reported as a guess still beats a crash.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from functools import lru_cache
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Sequence

    from numpy.typing import NDArray

    from longrun.core.models.geometry import LatLon

#: Degrees of longitude per hour of solar time.
DEGREES_PER_HOUR = 15.0

#: Sun below this is night for the purposes of scope 7.4's daylight status. Civil twilight
#: rather than geometric sunset: a runner still has usable light at -4 degrees, and calling
#: that darkness would flag half the segments on an evening run.
CIVIL_TWILIGHT_DEG = -6.0

#: Above this the sun is high enough that a horizon obstruction has to be close or tall to
#: matter. Used only to keep the shade summary honest about near-noon geometry.
HIGH_SUN_DEG = 60.0

#: Where the centre of the sun sits at sunrise and sunset: 34' of refraction and a 16'
#: semidiameter below the geometric horizon. The almanac convention - USNO's, NOAA's, and
#: pvlib's own `sun_rise_set_transit_spa`, which the tests hold `sun_events` to.
SOLAR_DISC_DEG = -0.8333

_MINUTES_PER_DAY = 24 * 60


@dataclass(frozen=True)
class SolarPosition:
    """Apparent position of the sun at a set of instants, in radians."""

    elevation: NDArray[np.float64]
    azimuth: NDArray[np.float64]

    @property
    def is_daylight(self) -> NDArray[np.bool_]:
        return self.elevation > math.radians(CIVIL_TWILIGHT_DEG)

    @property
    def above_horizon(self) -> NDArray[np.bool_]:
        return self.elevation > 0.0


@dataclass(frozen=True)
class SunEvents:
    """When the light changes on one local day, as naive **local** clock times.

    Local because the rules that ask - "dawn to dusk", `sunrise-sunset` - are rules on the
    local clock (ADR 0046 §5), and `_hours` compares them against a local ETA without
    converting anything. `None` where the sun never crosses that line on that day: a polar
    day has no sunset, and a polar night can still have a dawn.
    """

    dawn: datetime | None
    sunrise: datetime | None
    sunset: datetime | None
    dusk: datetime | None


@dataclass(frozen=True)
class ClearSky:
    """Clear-sky irradiance in W/m^2 — the ceiling that cloud cover scales down."""

    ghi: NDArray[np.float64]
    dni: NDArray[np.float64]
    dhi: NDArray[np.float64]


#: The sun this far up casts a shadow shorter than the runner. It is the usual rule for when sun
#: is strong, and it needs no forecast (ADR 0115).
HIGH_SUN_DEG = 45.0


def utc_offset_from_longitude(lon: float) -> float:
    """Mean-solar-time offset for a longitude, in hours.

    The last resort. Right to within a zone's meridian offset and wrong by a further hour
    wherever summer time applies. Callers report having used it.
    """
    return round(lon / DEGREES_PER_HOUR)


def utc_offset_for(
    lat: float, lon: float, when: datetime, stated: float | None = None
) -> tuple[float, str]:
    """`(hours from UTC, how it was arrived at)` — stated, looked up, or guessed.

    The second element is the point. A shade figure computed from a guessed offset can be
    an hour out, which is more than fifteen degrees of solar azimuth, and a plan has to be
    able to say which of the three it used.

    The lookup resolves the zone from the coordinate and then asks that zone what its
    offset was **on the plan's own date**, so summer time is handled rather than averaged
    over. Ambiguous instants inside a DST transition resolve to the standard-time reading,
    which is `zoneinfo`'s default and is off by an hour for at most one hour a year.
    """
    if stated is not None:
        return float(stated), "stated"
    zone = _zone(lat, lon)
    offset = None if zone is None else when.replace(tzinfo=zone).utcoffset()
    if offset is not None:
        return offset.total_seconds() / 3600.0, f"zone {zone}"
    return utc_offset_from_longitude(lon), "derived from longitude"


def local_day(moment: datetime, lat: float, lon: float) -> date:
    """The day it is at a place at a moment, which carries its zone.

    Not the machine's: a server on UTC is in tomorrow while a runner in California sets off
    this evening.
    """
    zone = _zone(lat, lon)
    if zone is None:
        return (moment.astimezone(UTC) + timedelta(hours=utc_offset_from_longitude(lon))).date()
    return moment.astimezone(zone).date()


def _zone(lat: float, lon: float) -> tzinfo | None:
    """The time zone a place keeps, or `None` where nothing knows."""
    try:
        from zoneinfo import ZoneInfo

        import tzfpy

        name = tzfpy.get_tz(lon, lat)
        return ZoneInfo(name) if name else None
    except Exception:  # pragma: no cover - no zone covers this coordinate, or no data
        return None


def wall_clock(start: datetime, later: datetime, lat: float, lon: float) -> datetime:
    """What the clock on the wall says at `later`, a time counted on from `start`.

    The same, except on a night the clocks change in between.
    """
    zone = _zone(lat, lon)
    if zone is None:
        return later
    began = start.replace(tzinfo=zone).astimezone(UTC)
    return (began + (later - start)).astimezone(zone).replace(tzinfo=None, fold=0)


def clock_shows(when: datetime, lat: float, lon: float) -> datetime:
    """`when`, or what the clock shows instead if it never shows that.

    On the night clocks go forward 02:15 does not happen, and what a runner who waits for it
    sees is 03:15.
    """
    zone = _zone(lat, lon)
    if zone is None:
        return when
    return when.replace(tzinfo=zone).astimezone(UTC).astimezone(zone).replace(tzinfo=None, fold=0)


def minutes_past(limit: datetime, start: datetime, finish: datetime, place: LatLon | None) -> float:
    """Minutes from a limit on the wall's clock to a finish counted on from `start`.

    Negative when it is met. A limit in the hour a clock goes through twice is its first time
    round, unless the run has not begun by then.
    """
    zone = None if place is None else _zone(place.lat, place.lon)
    if zone is None:
        return (finish - limit).total_seconds() / 60.0
    began = start.replace(tzinfo=zone).astimezone(UTC)
    due = limit.replace(tzinfo=zone).astimezone(UTC)
    if due < began:
        due = limit.replace(tzinfo=zone, fold=1).astimezone(UTC)
    return (began + (finish - start) - due).total_seconds() / 60.0


def _index(times: Sequence[datetime], utc_offset_hours: float) -> object:
    """Naive local times to a UTC pandas index, which is what pvlib wants."""
    import pandas as pd

    shifted = [t - timedelta(hours=utc_offset_hours) if t.tzinfo is None else t for t in times]
    return pd.DatetimeIndex(shifted, tz="UTC")


def solar_positions(
    times: Sequence[datetime], lat: float, lon: float, utc_offset_hours: float
) -> SolarPosition:
    """Apparent elevation and azimuth, in radians, north-clockwise.

    Radians and north-clockwise because that is what `raycast.is_sunlit` compares against;
    converting once here beats converting at every comparison, and pvlib's azimuth is
    already measured clockwise from north.
    """
    if not times:
        empty = np.zeros(0, dtype=np.float64)
        return SolarPosition(elevation=empty, azimuth=empty)

    frame = _positions(tuple(times), lat, lon, utc_offset_hours)
    return SolarPosition(
        elevation=np.radians(frame["apparent_elevation"].to_numpy(dtype=float)),
        azimuth=np.radians(frame["azimuth"].to_numpy(dtype=float)),
    )


@lru_cache(maxsize=16)
def _positions(times: tuple[datetime, ...], lat: float, lon: float, utc_offset_hours: float) -> Any:
    """pvlib's table of the sun at these times. Not to be written to.

    Kept, because four scorers ask it of one run and the irradiance of every hour the
    start-time sweep tries is asked of the same sun as its shade (ADR 0125).
    """
    import pvlib

    return pvlib.solarposition.get_solarposition(_index(times, utc_offset_hours), lat, lon)


def sun_events(lat: float, lon: float, day: date, utc_offset_hours: float) -> SunEvents:
    """Dawn, sunrise, sunset and dusk at a place, on a local day (M18).

    **One solver for all four, on the same sun `lighting` reads.** The geometric elevation
    is sampled once a minute across the local day and each crossing interpolated: sunrise
    and sunset where the centre passes `SOLAR_DISC_DEG`, dawn and dusk where it passes
    `CIVIL_TWILIGHT_DEG`. Below the horizon pvlib applies no refraction, so dusk here is the
    minute `lighting` starts calling a segment dark - a gate that "closes at dusk" and a
    segment that "goes dark" cannot disagree. pvlib's `sun_rise_set_transit_spa` knows no
    twilight, which is why it is the test oracle rather than a second code path.

    Cached by place to two decimal places - about a kilometre, a few seconds of sunrise -
    because a plan asks about the same park for every gate in it.
    """
    return _sun_events(round(lat, 2), round(lon, 2), day, float(utc_offset_hours))


@lru_cache(maxsize=256)
def _sun_events(lat: float, lon: float, day: date, utc_offset_hours: float) -> SunEvents:
    import pvlib

    midnight = datetime.combine(day, time())
    times = [midnight + timedelta(minutes=m) for m in range(_MINUTES_PER_DAY + 1)]
    frame = pvlib.solarposition.get_solarposition(_index(times, utc_offset_hours), lat, lon)
    elevation = frame["elevation"].to_numpy(dtype=float)
    return SunEvents(
        dawn=_crossing(times, elevation, CIVIL_TWILIGHT_DEG, rising=True),
        sunrise=_crossing(times, elevation, SOLAR_DISC_DEG, rising=True),
        sunset=_crossing(times, elevation, SOLAR_DISC_DEG, rising=False),
        dusk=_crossing(times, elevation, CIVIL_TWILIGHT_DEG, rising=False),
    )


def _crossing(
    times: Sequence[datetime], elevation: NDArray[np.float64], degrees: float, *, rising: bool
) -> datetime | None:
    """The day's first upward, or last downward, crossing of `degrees`, to the second."""
    above = elevation > degrees
    changes = [int(i) for i in np.flatnonzero(above[1:] != above[:-1])]
    found = [i for i in changes if bool(above[i + 1]) is rising]
    if not found:
        return None
    i = found[0] if rising else found[-1]
    span = float(elevation[i + 1] - elevation[i])
    fraction = (degrees - float(elevation[i])) / span if span else 0.0
    return times[i] + timedelta(seconds=round(60.0 * fraction))


def clear_sky(
    times: Sequence[datetime],
    lat: float,
    lon: float,
    utc_offset_hours: float,
    altitude_m: float = 0.0,
) -> ClearSky:
    """Ineichen-Perez clear-sky irradiance, as scope 7.4 names.

    The ceiling, not the answer: `sun_exposure` scales this by cloud cover from the
    forecast, and zeroes the direct component wherever the ray-cast says the skyline is in
    the way. Diffuse survives shade — a shaded runner is still under the sky — which is the
    whole reason the sky view factor is measured separately.
    """
    import pvlib

    if not times:
        empty = np.zeros(0, dtype=np.float64)
        return ClearSky(ghi=empty, dni=empty, dhi=empty)

    location = pvlib.location.Location(lat, lon, tz="UTC", altitude=max(0.0, altitude_m))
    if location.altitude == 0.0:
        sun = _positions(tuple(times), lat, lon, utc_offset_hours)
        index = sun.index
        known = {
            "solar_position": _seen_through(sun, pvlib.atmosphere.alt2pres(0.0)),
            "linke_turbidity": _turbidity(index, lat, lon),
        }
    else:
        index, known = _index(times, utc_offset_hours), {}
    frame = location.get_clearsky(index, model="ineichen", **known)
    return ClearSky(
        ghi=frame["ghi"].to_numpy(dtype=float),
        dni=frame["dni"].to_numpy(dtype=float),
        dhi=frame["dhi"].to_numpy(dtype=float),
    )


def _seen_through(sun: Any, pressure_pa: float) -> Any:
    """`sun` with its height as bent by air of this pressure, as pvlib would work it out.

    A `Location` takes its pressure from its altitude, and at sea level that is a hair off the
    standard one a bare position is given. The bending is the last step and the only one that
    differs, so it is redone and the rest of the sum is not.
    """
    from pvlib import spa

    true = sun["elevation"].to_numpy(dtype=float)
    bent = spa.atmospheric_refraction_correction(pressure_pa / 100, 12, true, 0.5667)
    seen = spa.topocentric_elevation_angle(true, bent)
    return sun.assign(apparent_elevation=seen, apparent_zenith=spa.topocentric_zenith_angle(seen))


def _turbidity(index: Any, lat: float, lon: float) -> Any:
    """How hazy the air is there on each of these days, from pvlib's own table.

    The figure is one to a day, and the table a file opened every time it is asked.
    """
    import pandas as pd

    which, days = index.floor("D").factorize()
    return pd.Series(np.array([_turbidity_on(day, lat, lon) for day in days])[which], index=index)


@lru_cache(maxsize=256)
def _turbidity_on(day: Any, lat: float, lon: float) -> float:
    import pandas as pd
    import pvlib

    found = pvlib.clearsky.lookup_linke_turbidity(pd.DatetimeIndex([day]), lat, lon)
    return float(found.iloc[0])


__all__ = [
    "CIVIL_TWILIGHT_DEG",
    "DEGREES_PER_HOUR",
    "HIGH_SUN_DEG",
    "SOLAR_DISC_DEG",
    "ClearSky",
    "SolarPosition",
    "SunEvents",
    "clear_sky",
    "clock_shows",
    "local_day",
    "solar_positions",
    "sun_events",
    "utc_offset_for",
    "utc_offset_from_longitude",
]
