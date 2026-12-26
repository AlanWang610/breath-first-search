# 0085 — The map draws measurements beside the line, and a drag on the line is a via

Status: **accepted**, scope §10.3, 2026-12-24.

## Context

The map drew the route coloured by tier and nothing else; the strip drew elevation and flags
and listed the rest as not drawn; a via was a click in a mode; the start sweep was in the
plan and on no screen. Scope §10.3's first four bullets ask for all of it.

## Decision

**Overlays are bands beside the route, never a recolouring of it.** The line's colour is its
worst flag's tier (ADR 0023's map, scope §8.4's order), which is a safety reading. Hostility
runs along one side and sun along the other, each a one-hue ramp from dark to bright, with
"unknown" a grey outside the ramp. Both start off. A plan that measured neither has a switch
that is off and says why.

**Places are canvas icons on a symbol layer.** The style has no glyphs (a style with a
`glyphs` key that cannot be served never loads), so text symbols are out; DOM markers would
take the clicks meant for the route, and a city plan has over a hundred crew points. Each
kind is a letter in a disc, so colour is never the only cue. Crew points and food thin out
where they collide; water, toilets, bailouts, hazards and gates never do. Food starts off.

**Alternatives are dashed and are not a tier's colour.** An option somebody asked for has a
label, which is a real button, carrying its length and the first tier that moved - tiers are
compared in order, so that is the one that decides - and every tier's delta in its card and
hover. A line the planner
passed over is drawn grey and gets its label once picked: every round's lines labelled at
once would bury the route. It replaces the stretch between where it leaves the line and where
it rejoins, which is wider than the flagged stretch its record names.

**The strip is one lane per series, each with its own scale.** Metres, degrees, a share and
minutes share no axis, and two scales on one chart make crossings that mean nothing. Air
temperature and WBGT do share one, and so do water and toilets. Missing values break every
line. `minutes_to_open_water: null` is *not* missing - it is "none ahead", the worst answer -
so it is a shaded stretch with a name.

**Pressing on the line and moving is a via; pressing anywhere else is a pan.** The grabbed
point's distance goes up with the drop (`at_m`), because on an out-and-back the drop alone
cannot say which pass was meant. On a touch screen the line has to be held for a third of a
second first: the same finger pans the map, and an edit nobody meant costs a re-route.
Escape puts the line back.

**A via or an area is followed by the re-route that obeys it**, on a plan that has somewhere
to route between. They stay two jobs, because the first is stored whether or not a router
answers. A switch turns the second off, for somebody placing three before drawing once.

**Nothing on the canvas is only on the canvas.** The strip is a `slider`: arrows move the
cursor, Shift with them selects. A stretch can be typed or picked from the flagged ones, a
via can be a coordinate, the selected stretch's reasons are listed in the panel (a touch
screen has no hover), and the strip and the sweep each have a table.

**The slider ranks nothing.** It moves over rows `start_time_optimizer` already measured, so
it asks nobody anything; the coolest and the shadiest hour are links to those rows. Using an
hour is a separate button and an ordinary job (ADR 0084).

## Consequences

- On a phone the order is map, strip, slider, edits, forms, lists - by CSS `order`, so the
  keyboard's order there is still the document's. Phones have no Tab key; a narrow desktop
  window does, and that is the cost.
- The colours: air/water `#338ced` and WBGT/toilets `#e76624` pass the categorical checks on
  this panel's surface (worst CVD separation ΔE 27.5); both ramps pass the ordinal ones.
- The form sends a loop, a window, a distance, vias, streets and time limits as fields of
  `POST /api/plans`. A validation refusal arrives as a list, and the page now shows the
  sentences in it rather than "422 Unprocessable Entity".

## Amendment, 2026-12-26: a long run

At the zoom that fits 55 km in the window, the place icons covered the route and every flag on
it. The map now follows the sheet's rule (`core/export/assets/sheet.js`):

* **Below zoom 13 a place is a small dot under the line**; from 13 it is its letter in a disc.
  The runner's own vias are icons at every zoom.
* **The worst flag is drawn last**, so a comfort flag never covers a safety one.
* **A short hard flag is also a dot.** MapLibre simplifies a line for the zoom, and a 48 m
  crossing at that zoom is less than a pixel, so it was dropped. The route's source is not
  simplified, and each hard flag has a dot that does not shrink with the scale.
* **The frame follows the window** until the person moves the map. The first plan was fitted
  before the page gave the map its final height.

Two lines on one screen could both be "B". A line the planner passed over is now "1B", "2B", as
the sheet letters it. A way round that scores no better is still offered, and its button says
"anyway". The slider names any time limit of the run that an hour would break.
