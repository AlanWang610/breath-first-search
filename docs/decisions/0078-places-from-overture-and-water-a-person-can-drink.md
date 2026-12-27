# 0078 — Services come from OSM and Overture together, and water means drinking water

Status: **accepted**, 2026-12-24. Amends ADR 0009. Amended by
[ADR 0153](0153-a-place-with-no-hours-on-the-map-is-not-called-open.md), 2026-12-27.

## Context

Scope §5 sources places from "OSM amenities + Overture Places" and §7.5 asks for "drinking
water, toilets, convenience stores, cafes, parks with fountains, urgent care". Only OSM was
read, there was no medical category, and the MCP tool took neither `buffer_m` nor `types`.

Two faults were found on the way:

- **An ornamental fountain counted as water.** 19 of the fountains in `phoenix-heat`'s data are
  tagged `drinking_water=no`, and its route was told of 13 places to fill a bottle where there
  are 4. `kc-say` was told of 15 and has 1.
- **The pinned Overture release no longer existed.** Overture deletes old releases: on
  2026-12-24 the bucket held two, 2026-11-18.0 and 2026-12-16.0. The buildings loader was
  pinned to 2026-08-19.0 and could not have run.

## Decision

- **`fountain` and `water_tap` are water only with `drinking_water=yes`**, and nothing tagged
  `drinking_water=no` ever is. Telling a runner there is water where there is none is the
  error that hurts them; the other one costs a detour.
- **`overture.places` is a layer a region build loads**, the kinds this project uses and no
  others, at confidence 0.7 or better and not permanently closed. `find_services` is the one
  reader of both sources, used by `services_along`, `resupply_schedule` and
  `start_time_optimizer`. The same place in both is one row, OSM's, because OSM has the hours:
  within 40 m in one category, or 150 m with one name.
- **A city's own list is a third source** (scope §7.5: "local park-facility datasets as optional
  adapters"). A new adapter kind, `park_facility`, read at plan time through the same catalog
  and registry as closures: San Francisco (fountains and toilets, with hours), Tempe and
  Seattle (fountains) and New York (restrooms). Optional means a city nobody has a list for is
  not asked and not reported as a gap. Looked at and not adopted: Boston's park features and
  Portland's restrooms do not say when they were last updated, which the catalog refuses, and
  New York's fountains were last updated in July 2024.
- **Overture publishes no opening hours**, so a place only it knows is "hours unknown" at the
  ETA, never open. (Not so until ADR 0153: it was "open at arrival" at any hour. Since then it counts
  as before and says "hours not on the map".)
- **Medical** is hospitals, clinics and urgent care within 2 km. With no places layer it is a
  coverage row that was not checked, since an OSM extract loaded earlier kept no clinics.
- **A release is resolved, not pinned.** The default is used while it exists and the newest
  after that. The vintage records which one was read.
- `services_along(gpx, buffer_m, types)` takes the scope's arguments, and `longrun services` is
  its command.

## Licences

The places theme is CDLA-Permissive 2.0, with rows from Foursquare under Apache 2.0 and from
AllThePlaces under CC0. Unlike buildings it carries no ODbL data, so it has its own row in the
attribution table and owes no share-alike.

## Consequences

- Every golden gains an unchecked `urgent_care` coverage row, and the six with fountains
  report less water and longer dry stretches. Both are the corrections above.
- Every region needs its OSM and layers steps run again: `hospital` and `clinic` are newly kept.
- `services_along` is re-run on a refresh, where before it was carried: a city's list is fetched
  on the clock's date, and Seattle's drops the fountains it turns off for the winter.

## What would make us revisit

Overture publishing opening hours, or a drinking-water attribute.
