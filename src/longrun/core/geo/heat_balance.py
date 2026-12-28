"""WBGT and mean radiant temperature from sun, air, humidity and wind (scope 7.4).

Pure physics beside `solar.py`: arrays in, arrays out, no network and no route. Two models:

**WBGT, by Liljegren et al. (2008)**, *Modeling the Wet Bulb Globe Temperature Using Standard
Meteorological Measurements*, J. Occup. Environ. Hyg. 5:10, 645-655 - the model OSHA's
outdoor WBGT calculator runs. It balances the heat of a black globe and of a wetted wick
against the sun, the sky, the ground and the wind, and
`WBGT = 0.7 natural wet bulb + 0.2 globe + 0.1 air`. The equations and constants follow the
author's published program, *WBGT, Version 1.1*; its licence and the acknowledgement it asks
for are in `docs/third-party/argonne-wbgt.txt`. Two things here are not the program's:

* Its solver steps a tenth of the way per iteration and gives up at fifty. Here each balance
  is bisected, which finds the same root and always returns.
* It splits measured sunlight into beam and diffuse by a regression. `sun_exposure` already
  knows both, with the skyline taken out of the beam, so they are passed in.

`tests/unit/test_heat_balance.py` holds it to numbers the author's own C program printed.

**Mean radiant temperature, for a standing cylinder**, with the weights SOLWEIG uses for a
person (Holmer et al. 2015; Lindberg et al. 2008). It is SOLWEIG's radiation budget on this
project's own horizons, not a run of SOLWEIG: walls and ground are taken to be at air
temperature, so it reads low over sun-heated asphalt.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable

    from numpy.typing import ArrayLike, NDArray

    Floats = NDArray[np.float64]

KELVIN = 273.15
STEFAN_BOLTZMANN = 5.6696e-8

#: Air and water vapour, as the published program has them.
CP_AIR = 1003.5
M_AIR = 28.97
M_WATER = 18.015
R_AIR = 8314.34 / M_AIR
PRANDTL = CP_AIR / (CP_AIR + 1.25 * R_AIR)
PSYCHROMETRIC = CP_AIR * M_AIR / M_WATER

#: The wick of a natural wet bulb thermometer, and the 2-inch globe.
WICK_EMISSIVITY, WICK_ALBEDO, WICK_DIAMETER_M, WICK_LENGTH_M = 0.95, 0.4, 0.007, 0.0254
GLOBE_EMISSIVITY, GLOBE_ALBEDO, GLOBE_DIAMETER_M = 0.95, 0.05, 0.0508
GROUND_EMISSIVITY, GROUND_ALBEDO = 0.999, 0.45

#: Below this sine of the sun's elevation (half a degree) there is no beam to speak of.
MIN_SIN_ELEVATION = 0.00873
#: Below this wind the model's convection has no meaning, so it is the calmest it allows.
MIN_WIND_MS = 0.13
#: Forecast wind is at 10 m; the model wants it at 2 m.
FORECAST_WIND_HEIGHT_M, WBGT_WIND_HEIGHT_M = 10.0, 2.0

#: EPA-454/5-99-005 s6.2.5: the wind profile's exponent by stability class A-F. The *urban*
#: row, whose slower 2 m wind gives the warmer answer - the safe way to be wrong here.
URBAN_WIND_EXPONENT = np.array([0.15, 0.15, 0.20, 0.25, 0.30, 0.30])
#: The same document's daytime classes: rows are wind bands, columns are sunshine bands.
_DAY_CLASS = np.array([[1, 1, 2, 4], [1, 2, 3, 4], [2, 2, 3, 4], [3, 3, 4, 4], [3, 4, 4, 4]])

#: Bisection steps. The widest bracket is 100 K, so forty leave far less than a millikelvin.
_STEPS = 40

#: A standing person as a cylinder (Holmer et al. 2015): the share of radiation received
#: from above and below, from each of four sides, and of the beam on the cylinder's side.
CYLINDER_UP, CYLINDER_SIDE, CYLINDER_BEAM = 0.06, 0.22, 0.28
#: What clothed skin absorbs of sunlight and of heat radiation (VDI 3787).
ABSORB_SHORTWAVE, ABSORB_LONGWAVE = 0.70, 0.95


@dataclass(frozen=True)
class Wbgt:
    """The index and the two thermometers it is made of, in degrees C."""

    wbgt_c: Floats
    globe_c: Floats
    natural_wet_bulb_c: Floats


@dataclass(frozen=True)
class CylinderRadiation:
    """What a standing cylinder receives: sunlight in W/m^2, and the radiant temperature."""

    shortwave_w_m2: Floats
    mean_radiant_c: Floats


def pressure_hpa(altitude_m: ArrayLike) -> Floats:
    """Standard-atmosphere pressure. A weather system moves WBGT by hundredths of a degree."""
    altitude = np.asarray(altitude_m, dtype=np.float64)
    out: Floats = 1013.25 * (1.0 - 2.25577e-5 * altitude) ** 5.25588
    return out


def wind_at_2m(wind_10m_ms: ArrayLike, solar_w_m2: ArrayLike, sin_elevation: ArrayLike) -> Floats:
    """10 m wind brought down to thermometer height, as the published program does it."""
    wind, solar, sine = np.broadcast_arrays(
        np.asarray(wind_10m_ms, dtype=np.float64),
        np.asarray(solar_w_m2, dtype=np.float64),
        np.asarray(sin_elevation, dtype=np.float64),
    )
    sunshine = np.select([solar >= 925.0, solar >= 675.0, solar >= 175.0], [0, 1, 2], 3)
    band = np.select([wind >= 6.0, wind >= 5.0, wind >= 3.0, wind >= 2.0], [4, 3, 2, 1], 0)
    # At night the program wants a temperature gradient nobody forecasts. Assumed stable,
    # which is what a clear night is, and is the slower wind of its two answers.
    night = np.where(wind >= 2.5, 4, 6)
    stability = np.where(sine > 0.0, _DAY_CLASS[band, sunshine], night)
    exponent = URBAN_WIND_EXPONENT[stability - 1]
    scaled = wind * (WBGT_WIND_HEIGHT_M / FORECAST_WIND_HEIGHT_M) ** exponent
    out: Floats = np.maximum(scaled, MIN_WIND_MS)
    return out


def wbgt_outdoor(
    temp_c: ArrayLike,
    relative_humidity_pct: ArrayLike,
    wind_2m_ms: ArrayLike,
    direct_w_m2: ArrayLike,
    diffuse_w_m2: ArrayLike,
    sin_elevation: ArrayLike,
    pressure: ArrayLike = 1013.25,
) -> Wbgt:
    """WBGT where the sun is what `direct` and `diffuse` say it is.

    Both are irradiance on level ground, W/m^2, so a shaded place passes `direct = 0` and
    keeps its share of the sky. NaN in any input is NaN out.
    """
    air, humidity, wind, direct, diffuse, sine, hpa = (
        np.array(a, dtype=np.float64)
        for a in np.broadcast_arrays(
            temp_c,
            relative_humidity_pct,
            wind_2m_ms,
            direct_w_m2,
            diffuse_w_m2,
            sin_elevation,
            pressure,
        )
    )
    tair = air + KELVIN
    rh = np.clip(humidity, 1.0, 100.0) / 100.0
    vapour = rh * _saturation_hpa(tair)
    # A beam this low is all but horizontal and dividing by its sine means nothing.
    low = sine < MIN_SIN_ELEVATION
    diffuse = np.where(low, diffuse + direct, diffuse)
    direct = np.where(low, 0.0, direct)
    sine = np.clip(sine, MIN_SIN_ELEVATION, 1.0)
    surroundings = 0.5 * (_sky_emissivity(vapour) + GROUND_EMISSIVITY) * tair**4
    reflected = GROUND_ALBEDO * (direct + diffuse)

    globe_sun = (direct / (2.0 * sine) + diffuse + reflected) * (1.0 - GLOBE_ALBEDO)

    def globe(t: Floats) -> Floats:
        h = _convection_sphere(0.5 * (t + tair), hpa, wind)
        out: Floats = (
            GLOBE_EMISSIVITY * STEFAN_BOLTZMANN * (surroundings - t**4)
            - h * (t - tair)
            + 0.5 * globe_sun
        )
        return out

    end = 0.25 * WICK_DIAMETER_M / WICK_LENGTH_M
    slant = np.sqrt(1.0 - sine**2) / sine / np.pi
    wick_sun = (1.0 - WICK_ALBEDO) * (diffuse * (1.0 + end) + direct * (slant + end) + reflected)

    def wick(t: Floats) -> Floats:
        film = 0.5 * (t + tair)
        h = _convection_cylinder(film, hpa, wind)
        radiation = WICK_EMISSIVITY * STEFAN_BOLTZMANN * (surroundings - t**4) + wick_sun
        saturated = _saturation_hpa(t)
        schmidt = _viscosity(film) / (_density(film, hpa) * _vapour_diffusivity(film, hpa))
        evaporation = (
            _latent_heat(film)
            / PSYCHROMETRIC
            * (saturated - vapour)
            / (hpa - saturated)
            * (PRANDTL / schmidt) ** 0.56
        )
        out: Floats = tair - evaporation + radiation / h - t
        return out

    globe_c = _bisect(globe, tair - 20.0, tair + 80.0) - KELVIN
    wet_c = _bisect(wick, tair - 60.0, tair + 20.0) - KELVIN
    return Wbgt(0.7 * wet_c + 0.2 * globe_c + 0.1 * air, globe_c, wet_c)


def cylinder_radiation(
    temp_c: ArrayLike,
    relative_humidity_pct: ArrayLike,
    direct_w_m2: ArrayLike,
    diffuse_w_m2: ArrayLike,
    sin_elevation: ArrayLike,
    sky_view: ArrayLike,
) -> CylinderRadiation:
    """The radiation on an upright person, and the uniform temperature that would equal it.

    `diffuse` has already been scaled by the sky view factor, as `sun_exposure` reports it.
    """
    air, humidity, direct, diffuse, sine, svf = (
        np.array(a, dtype=np.float64)
        for a in np.broadcast_arrays(
            temp_c, relative_humidity_pct, direct_w_m2, diffuse_w_m2, sin_elevation, sky_view
        )
    )
    tair = air + KELVIN
    vapour = np.clip(humidity, 1.0, 100.0) / 100.0 * _saturation_hpa(tair)
    sine_up = np.clip(sine, MIN_SIN_ELEVATION, 1.0)
    # The beam on a vertical surface: the horizontal figure over tan(elevation).
    beam_side = np.where(sine > MIN_SIN_ELEVATION, direct * np.sqrt(1 - sine_up**2) / sine_up, 0.0)
    down = direct + diffuse
    up = GROUND_ALBEDO * down
    side = 0.5 * (diffuse + up)  # a wall sees half the sky and half the ground
    shortwave = CYLINDER_BEAM * beam_side + CYLINDER_UP * (down + up) + 4 * CYLINDER_SIDE * side

    black = STEFAN_BOLTZMANN * tair**4
    sky = (svf * _sky_emissivity(vapour) + (1.0 - svf)) * black
    longwave = CYLINDER_UP * (sky + black) + 4 * CYLINDER_SIDE * 0.5 * (sky + black)
    absorbed = ABSORB_SHORTWAVE * shortwave + ABSORB_LONGWAVE * longwave
    radiant = (absorbed / (ABSORB_LONGWAVE * STEFAN_BOLTZMANN)) ** 0.25 - KELVIN
    return CylinderRadiation(shortwave_w_m2=shortwave, mean_radiant_c=radiant)


def _bisect(balance: Callable[[Floats], Floats], low: Floats, high: Floats) -> Floats:
    """The temperature at which a falling heat balance crosses zero, elementwise."""
    for _ in range(_STEPS):
        middle = 0.5 * (low + high)
        gaining = balance(middle) > 0.0
        low = np.where(gaining, middle, low)
        high = np.where(gaining, high, middle)
    out: Floats = np.where(np.isfinite(balance(low)), 0.5 * (low + high), np.nan)
    return out


def _saturation_hpa(kelvin: Floats) -> Floats:
    """Buck (1981) over liquid water, with his correction for moist air."""
    out: Floats = 1.004 * 6.1121 * np.exp(17.502 * (kelvin - KELVIN) / (kelvin - 32.18))
    return out


def _sky_emissivity(vapour_hpa: Floats) -> Floats:
    out: Floats = 0.575 * vapour_hpa**0.143
    return out


def _viscosity(kelvin: Floats) -> Floats:
    omega = (kelvin / 97.0 - 2.9) / 0.4 * -0.034 + 1.048
    out: Floats = 2.6693e-6 * np.sqrt(M_AIR * kelvin) / (3.617**2 * omega)
    return out


def _density(kelvin: Floats, hpa: Floats) -> Floats:
    out: Floats = hpa * 100.0 / (R_AIR * kelvin)
    return out


def _conductivity(kelvin: Floats) -> Floats:
    return (CP_AIR + 1.25 * R_AIR) * _viscosity(kelvin)


def _vapour_diffusivity(kelvin: Floats, hpa: Floats) -> Floats:
    critical_p, critical_t = 36.4 * 218.0, 132.0 * 647.3
    scale = critical_p ** (1 / 3) * critical_t ** (5 / 12) * (1 / M_AIR + 1 / M_WATER) ** 0.5
    out: Floats = 3.640e-4 * (kelvin / critical_t**0.5) ** 2.334 * scale / (hpa / 1013.25) * 1e-4
    return out


def _latent_heat(kelvin: Floats) -> Floats:
    return (313.15 - kelvin) / 30.0 * -71100.0 + 2.4073e6


def _reynolds(diameter_m: float, kelvin: Floats, hpa: Floats, wind: Floats) -> Floats:
    out: Floats = (
        np.maximum(wind, MIN_WIND_MS) * _density(kelvin, hpa) * diameter_m / _viscosity(kelvin)
    )
    return out


def _convection_sphere(kelvin: Floats, hpa: Floats, wind: Floats) -> Floats:
    reynolds = _reynolds(GLOBE_DIAMETER_M, kelvin, hpa, wind)
    nusselt = 2.0 + 0.6 * np.sqrt(reynolds) * PRANDTL**0.3333
    out: Floats = nusselt * _conductivity(kelvin) / GLOBE_DIAMETER_M
    return out


def _convection_cylinder(kelvin: Floats, hpa: Floats, wind: Floats) -> Floats:
    reynolds = _reynolds(WICK_DIAMETER_M, kelvin, hpa, wind)
    nusselt = 0.281 * reynolds**0.6 * PRANDTL**0.44
    out: Floats = nusselt * _conductivity(kelvin) / WICK_DIAMETER_M
    return out


__all__ = [
    "MIN_SIN_ELEVATION",
    "CylinderRadiation",
    "Wbgt",
    "cylinder_radiation",
    "pressure_hpa",
    "wbgt_outdoor",
    "wind_at_2m",
]
