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

## What was looked for and not found

Read on 2026-12-24, so the next reader does not repeat it.

- **USFS, nationally.** Forest alert pages (`fs.usda.gov/r09/marktwain/alerts` and two others)
  answer 403 to a program, and the EDW service directory lists no closure or alert layer.
- **BLM.** `blm.gov/alerts` answers 200 with "No Results"; `/alerts/rss`, `/rss` and `/jsonapi`
  are 404; its ArcGIS layers are mining, leasing and woodland. Tier 4 is the only route.
- **Refused on terms.** Wisconsin DNR's closure layer says it is "not intended for reuse".
- **Refused on honesty.** Florida's park status is one point per park, Oregon's layer is empty,
  and Boulder's closed trails carry no edit date, so none can be told from a stale silence.

## Consequences

The licence of each publisher is a row in the attribution table. ArcGIS payloads are still
never committed (ADR 0061): the catalog tests build their responses by hand.

## What would make us revisit

A national USFS or BLM closure service, or terms from a state that permit reuse.
