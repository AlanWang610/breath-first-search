# 0077 — Trail status reads every closure list published as data, and a closure is placed by its shape

Status: **accepted**, 2026-12-24. Extends ADR 0009 and ADR 0061.

## Context

Scope §7.6 asks `trail_status` for "NPS/USFS/BLM alerts, state park systems, regional park
districts". It read NPS alerts and the pages a person had adopted, and nothing else. Reading a
closure drawn as an area also had a bug: only boundaries were located, so a route wholly inside
a closed polygon was measured as far from it and the closure was dropped.

## Decision

**Ten more datasets are catalog rows, not code**, each read live on 2026-12-24:

| Row | Publisher | Covers |
|---|---|---|
| `usfs-r6-fire-closure-routes`, `-areas` | US Forest Service, Region 6 | Oregon, Washington |
| `usfs-r3-forest-orders` | US Forest Service, Region 3 | Arizona, New Mexico |
| `tn-state-park-trail-closures` | Tennessee State Parks | its parks |
| `ny-state-park-trail-closures` | New York State Parks | its parks |
| `raleigh-greenway-closures` | City of Raleigh | its greenways |
| `denver-park-trail-closures` | Denver Parks | its parks |
| `king-county-park-alert-points`, `-lines`, `-areas` | King County Parks | its parks |

- **Every one is `complete: false`.** They list closures the agency drew. A park with none in
  the layer is "nothing listed", never "open".
- **A row may state its `extent`.** USFS manages land nationally and its regional layers do not
  say where they stop, so a corridor outside the box is a reason and not an empty answer - and
  is not asked for at all.
- **A closure is placed by its shape.** `RouteFrame.locate_geometry` gives an area an inside:
  a route that enters it is at distance 0, placed where it enters. The parts of a multi-part
  line are not joined by an invented line between them. `closures`, `trail_status` and
  `access_hours` share it.
- **A drawn line reaches 60 m, not 500 m.** 500 m is right for a point that stands for a park.
  Around a drawn trail it closed the parallel street.
- Pieces of one drawn closure are one flag, at the first the runner meets.

## Corrected the same day: the forests and BLM's Colorado office

The first survey looked for closure layers in the EDW service directory, found none, and
concluded that only Regions 3 and 6 publish any. That was wrong. The Forest Service's public
ArcGIS organisation holds 3,152 services, and a search of it by name found more. Ten further
rows, each read live on 2026-12-24:

| Row | Covers | On that day |
|---|---|---|
| `usfs-r4-forest-orders` | Region 4: Utah, Nevada, southern Idaho, western Wyoming | 232 orders, 37 of them closures on foot |
| `usfs-bob-marshall-trail-closures` | the Bob Marshall Wilderness, Montana | 6 trails |
| `usfs-kootenai-inaccessible-routes`, `-washouts` | Kootenai forest, Montana | 35 routes, 9 washouts |
| `usfs-mt-baker-snoqualmie-trails`, `-roads` | that forest, Washington | about 26 and 155 closed |
| `usfs-superior-closure-routes`, `-areas` | Superior forest, Minnesota | 37 lines, 3 areas |
| `usfs-chequamegon-nicolet-closures` | that forest, Wisconsin, as points | 3 |
| `blm-co-seasonal-closures` | BLM land in Colorado | 94 areas, 23 closed to all uses |

- **An order is not always a closure.** Region 4's closure types also hold orders about hay,
  dogs, campfires and vehicles. The row's filter keeps what shuts a place to someone on foot.
- **BLM's areas are yearly seasons**, "December 1 - April 15". `season` reads one as the period
  the plan's day is in, or the next. Words it cannot read leave the record undated and quoted.
- **Superior's end dates are prose**, "in effect until July 29, 2026". `until` reads the date, so
  an order that has run out stops warning. "Effective until terminated" stays in force.
- **`dated_by: survey`** is for that layer alone. Its server gives no edit date, so its age is
  counted from the day a person read it. Only a row with a `season` may say so: a yearly rule
  outlives its edit date, and a list of current closures does not.
- **A row whose `extent` a corridor does not touch is not asked and not mentioned**
  (`CatalogAdapter.reaches`). A dozen rows now claim `padus:USFS`, and a sentence about each
  forest that is elsewhere would have used up the plan's fetches.

## What was looked for and not found

Read on 2026-12-24, so the next reader does not repeat it.

- **USFS, nationally.** There is no national closure layer. Forest alert pages
  (`fs.usda.gov/r09/marktwain/alerts` and two others) answer 403 to a program, and the EDW
  service directory lists no closure or alert layer.
- **USFS, region by region.** Nothing current was found for Region 2 (fire restriction stages
  only) or Region 5. Region 8 has one Daniel Boone polygon with no order or date, last edited
  2025-09-16. Region 10's Chugach layers were last edited in 2023 and January 2024. The search
  was by name, so a layer with an unhelpful name could have been missed.
- **USFS layers read and left out.** The Bob Marshall's area closures have all expired and are
  marked not for the public. Superior's points are gates and campsites "Still accessible by
  foot". Chequamegon-Nicolet's lines refuse a query. The Causey Reservoir layer can be edited
  by anyone, and Region 4 already lists the order.
- **BLM, elsewhere.** `blm.gov/alerts` answers 200 with "No Results"; `/alerts/rss`, `/rss` and
  `/jsonapi` are 404. Fourteen other state and national servers list no closure service, and
  none of the 731 services in BLM's ArcGIS organisation holds a current closure:
  `BLM_Fire_Closures_view` is empty. Colorado's seasonal gates are vehicle gates. Outside
  Colorado, tier 4 is the only route.
- **Refused on terms.** Wisconsin DNR's closure layer says it is "not intended for reuse".
- **Refused on honesty.** Florida's park status is one point per park, Oregon's layer is empty,
  and Boulder's closed trails carry no edit date, so none can be told from a stale silence.

## Consequences

The licence of each publisher is a row in the attribution table. ArcGIS payloads are still
never committed (ADR 0061): the catalog tests build their responses by hand.

## What would make us revisit

A national USFS or BLM closure service, a new regional one, or terms from a state that permit reuse.
