# 0074 - WBGT is Liljegren's, on the sun this project measures

Status: accepted, 2026-12-24. Replaces decision 2 of ADR 0004; its decision 1 (WBGT, at 26 and
30 °C) stands.

## Context

Scope 7.4 asks for heat stress "from sun exposure + temp + humidity + wind". ADR 0004 shipped an
approximation from temperature and humidity and put Liljegren's model off for one reason: written
from memory, with nothing to check it against, it could be wrong by degrees and look
authoritative. It named what would change that: a reference to validate against.

There is one. J. C. Liljegren's own C program, *WBGT, Version 1.1* (Argonne National Laboratory),
is published with a licence that allows use and modification with an acknowledgement. It is the
program behind the 2008 paper and OSHA's outdoor WBGT calculator.

## Decision

**1. `core/geo/heat_balance.py` is that model, held to that program.** The program was compiled
unchanged and run on fifteen cases - desert, humid, shaded, night, high, calm, windy - and
`tests/unit/test_heat_balance.py` holds this project's globe, wet bulb and WBGT to its printed
numbers within 0.05 °C. Two things differ on purpose: the two heat balances are bisected, where
the program iterates and can give up, and the beam and diffuse light are passed in, where the
program estimates the split.

**2. The light is `sun_exposure`'s.** Its direct beam already has the skyline taken out and its
diffuse the sky view, so the same air gives a different WBGT behind a building and on open
asphalt, and shade reaches the physiological tier through heat. Wind is the forecast's at 10 m,
brought to 2 m by the program's own rule with the *urban* exponents, which give the slower wind
and the warmer answer.

**3. When an input is missing the figure says so.** No shade measurement: an open sky, the most
sun it could be. No wind: ADR 0004's approximation, at confidence 0.5. `basis` on every segment
names which, and each gap has a coverage line. ADR 0004 called the approximation a lower bound;
it is not one. The Australian Bureau of Meteorology, whose formula it is, says it assumes
moderately high radiation in light wind, so it reads high at night and under cloud.

**4. One function for the scorer and the start-time sweep** (`heat.segment_wbgt`). The sweep used
to compute its own peak from the approximation; a second formula beside the first would have
put two WBGTs for one hour on one sheet.

**5. Dry-gap thresholds scale by the heat of each gap** (scope 8.3). They were scaled once, by the
route's worst segment, so a hot last hour shortened a cool first one. Every gap over its limit is
now flagged, on the segment it starts in, where only the longest was, always on the first.

**6. `sun_exposure` reports what an upright person receives** - scope 7.4's optional
"vertical-cylinder irradiance / MRT via SOLWEIG". `vertical_cylinder_w_m2` and
`mean_radiant_temp_c` use SOLWEIG's standing-person weights (0.06, 0.22, 0.28; absorption 0.70
and 0.95, read from UMEP's `parametersforsolweig.json`) on this project's horizons. It is not a
SOLWEIG run: walls and ground are at air temperature, so it reads low beside hot asphalt.

## What the thresholds mean now

The numbers did not move and did not need to: 26 and 30 °C are WBGT thresholds, and what changed
is that the number compared with them is one. Phoenix in July 2026, on the reanalysis' own
radiation and wind, passes 30 °C in 83% of midday hours and peaks at 37.1 °C
(`tests/contract/test_wbgt_phoenix.py`), the same share as the approximation gave. The change is
elsewhere: dry air at night, cloud, shade and wind all read cooler than before, and humid sun
reads hotter.

**Wind was 3.6 times too strong** on every plan answered by Open-Meteo. It sends km/h and the
parser stored the number as m/s. Nothing used wind until this did. It is read in the unit the
response states, so recorded cassettes are right without being recorded again.

## What would make us revisit

A measured WBGT series beside a route - a black-globe station - to compare with. Or ground
temperature: hot asphalt radiates more than the model's ground at air temperature.
