"""The heat balance against the numbers its author's own program prints (ADR 0074).

`REFERENCE` was printed on 2026-12-24 by *WBGT, Version 1.1* (J. C. Liljegren, Argonne National
Laboratory), compiled unchanged from the C source and called once per row. It covers the
desert, the humid Gulf, shade, night, altitude, calm and a gale, so an agreement here is not
one lucky case.
"""

from __future__ import annotations

import numpy as np
import pytest

from longrun.core.geo.heat_balance import (
    cylinder_radiation,
    pressure_hpa,
    wbgt_outdoor,
    wind_at_2m,
)

#: air C, RH %, hPa, 10 m wind, solar W/m2, direct share, sine of the sun's elevation |
#: the program's 2 m wind, globe C, natural wet bulb C, WBGT C
# fmt: off
REFERENCE = np.array([
    (46.3, 16, 973, 3, 950, 0.85, 0.95, 2.3565, 60.142, 25.729, 34.669),
    (39, 20, 973, 2, 975, 0.85, 0.97, 1.5710, 55.454, 23.509, 31.447),
    (35, 50, 1013.25, 2, 800, 0.7, 0.8, 1.5710, 51.151, 28.306, 33.545),
    (32, 70, 1013.25, 1.5, 850, 0.75, 0.85, 1.1783, 50.561, 29.751, 34.138),
    (30, 50, 1013.25, 3, 0, 0, 0.5, 2.0062, 29.111, 21.917, 24.164),
    (30, 50, 1013.25, 3, 200, 0, 0.5, 2.1743, 33.822, 22.768, 25.702),
    (30, 80, 1013.25, 0.5, 600, 0.6, 0.7, 0.3928, 50.582, 30.953, 34.784),
    (25, 60, 1013.25, 5, 700, 0.8, 0.7, 3.6239, 35.555, 20.921, 24.255),
    (20, 40, 850, 8, 500, 0.7, 0.5, 5.3499, 27.777, 13.083, 16.713),
    (15, 90, 1013.25, 1, 100, 0.1, 0.2, 0.6687, 17.573, 14.897, 15.443),
    (5, 60, 1013.25, 4, 300, 0.6, 0.3, 2.8991, 11.895, 3.992, 5.674),
    (28, 75, 1013.25, 2, 0, 0, -0.3, 1.2341, 27.311, 24.407, 25.347),
    (40, 10, 1000, 6, 1000, 0.9, 0.99, 4.3487, 50.582, 19.491, 27.760),
    (33, 60, 1010, 4, 400, 0.3, 0.6, 2.8991, 40.547, 27.418, 30.602),
    (27, 85, 1013.25, 2.5, 250, 0.4, 0.25, 1.8119, 34.482, 26.043, 27.827),
])
# fmt: on


def test_it_agrees_with_the_published_program_to_a_twentieth_of_a_degree() -> None:
    air, rh, hpa, wind, solar, share, sine, wind_2m, globe, wet, wbgt = REFERENCE.T
    low = wind_at_2m(wind, solar, sine)
    assert low == pytest.approx(wind_2m, abs=0.002)

    ours = wbgt_outdoor(air, rh, low, solar * share, solar * (1 - share), sine, hpa)
    assert ours.globe_c == pytest.approx(globe, abs=0.05)
    assert ours.natural_wet_bulb_c == pytest.approx(wet, abs=0.05)
    assert ours.wbgt_c == pytest.approx(wbgt, abs=0.05)


def test_sun_raises_it_and_wind_lowers_it() -> None:
    """The two inputs ADR 0004 left out, each moving it the way a runner feels."""
    sun = wbgt_outdoor(30.0, 50.0, 1.5, [0.0, 700.0], 100.0, 0.8).wbgt_c
    wind = wbgt_outdoor(30.0, 50.0, [0.5, 4.0], 700.0, 100.0, 0.8).wbgt_c
    assert sun[1] > sun[0] + 3.0
    assert wind[1] < wind[0] - 2.0


def test_a_missing_input_is_missing_out_and_leaves_its_neighbours_alone() -> None:
    out = wbgt_outdoor([30.0, np.nan, 30.0], 50.0, [1.5, 1.5, np.nan], 500.0, 100.0, 0.8).wbgt_c
    assert np.isnan(out).tolist() == [False, True, True]


def test_a_beam_along_the_horizon_does_not_blow_up() -> None:
    out = wbgt_outdoor(20.0, 50.0, 1.5, 5.0, 10.0, [0.0, 0.001, 0.0088, -0.2]).wbgt_c
    assert np.all((out > 10.0) & (out < 25.0))


def test_pressure_falls_with_height() -> None:
    assert pressure_hpa([0.0, 1609.0]) == pytest.approx([1013.25, 834.0], abs=1.0)


def test_with_no_sun_and_no_sky_a_person_radiates_at_air_temperature() -> None:
    shade = cylinder_radiation(30.0, 50.0, 0.0, 0.0, 0.8, 0.0)
    assert shade.shortwave_w_m2 == pytest.approx(0.0)
    assert shade.mean_radiant_c == pytest.approx(30.0, abs=0.01)


def test_a_low_sun_is_worth_more_to_a_person_than_to_the_road() -> None:
    """The same 200 W/m2 on level ground is far more on the side of someone upright."""
    low, high = cylinder_radiation(20.0, 50.0, 200.0, 50.0, [0.2, 0.9], 1.0).shortwave_w_m2
    assert low > 2.0 * high
