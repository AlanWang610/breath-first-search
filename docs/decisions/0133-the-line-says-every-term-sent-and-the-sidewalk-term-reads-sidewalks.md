# 0133 — The "Drawn with" line says every term sent, and the sidewalk term reads sidewalks

Status: **accepted**, 2026-12-26. Amends
[ADR 0021](0021-the-shipped-custom-model-is-neutral.md),
[ADR 0051](0051-a-fitted-vector-is-the-runners-when-they-save-it.md) and
[ADR 0072](0072-every-profile-entry-reaches-a-score-or-a-route.md). Extends
[ADR 0001](0001-graphhopper-lts-encoded-value.md). Scope 7.1.

## Context

ADR 0021 promised that the sheet says which vector drew the route. Two things about it were not so.

* **It said "neutral" of a line that was not.** The words were made from the vector alone, and the
  profile's surface and scenery terms are put on the vector later. A runner who asked for scenery had
  every road but a path at 0.56 of its worth, under "neutral (stock foot_priority ...)". So had one who
  asked for the direct way, or for dirt, and `--neutral` said it too.
* **"Missing sidewalk on a collector" was on every collector.** GraphHopper has no sidewalk value, so
  the term named the road class. A fit that moved it would have kept a runner off the roads with a
  sidewalk as much as off those without.

## Decision

### The line

**Neutral is said of the model, not of the vector.** `drawn_with` builds what will be sent and calls
the line neutral only if that is nothing. What the profile adds is read off `effective_params`, the
function the terms are emitted from, and said as the runner would: "from your profile: paths and
footways preferred 1.8 to 1 for scenery". Where a fit has a view of the same ways the figure is what
the two come to, and where they cancel it says that. Hills routed are not neutral either.

`test_two_models_never_share_a_line_and_neutral_is_said_only_of_none` goes through the profiles and the
flags and fails if two different models have the same words. A new term with none fails there.

**`--neutral` still sends what the runner states of surface and scenery.** It leaves out the fit and
the hills, as it did, and the line and its help now say what stays. Dropping the rest would move lines
that people have drawn, which nobody asked for.

**A redraw says it again.** `costing` reads the profile on the plan, which may have been renewed since
the line was drawn. `drawn_again` keeps the plan's vector and puts what the profile adds now into its
text. Replacing a stretch leaves the rest as it was drawn, so the plan's words stay, and where the
profile has changed the line says that a stretch was replaced later and what the profile added by then. It
does not say that the stretch was asked for so: it may be a way passed over at the start, or drawn by hand. A stored plan is read as it is: its sheet keeps the old words until its line is drawn again.

The ferry rule of ADR 0130 is not on the line. It is on every request and is nobody's preference.

### The sidewalk

**A graph now carries `no_sidewalk`, as it carries `lts`.** The tagging step writes it on every road
where `lts.has_sidewalk` is False, and the import wrapper reads it into a stock boolean. The one reading
of `sidewalk=*` is the one the level and the hostility scorer use, so:

| `sidewalk=` | is |
|---|---|
| `no`, `none` | missing |
| `separate` | missing from this way. The sidewalk is a way of its own, and the term sends the runner to it |
| `both`, `left`, `right`, `yes` | there |
| untagged | **unknown, and not missing** (scope 12). No term |

Untagged is most of them: in the extracts of 24 December, 10,219 of Boston's 16,335 secondary and
tertiary ways, 10,658 of Kansas City's 13,492, and all 56 in the Ozarks. The scorer lowers its
confidence for those and does not raise the level, and the router now takes them the same way.

**A graph built before this has the term on every collector, and the plan says so.** `on_graph` asks
`encoded_values()`, and only when a fit has moved the parameter. The other choice was to leave the term
out there. But a fit is made from pairs that count every collector, and `tune --save` checks it on the
graph there is, so leaving it out would draw lines the fit was never checked on.

**Such a graph is behind.** `region-status` says STALE, and the next `build-region` makes it again. A
graph that has the value is known by another name in `meta.layer_vintage`, because what a graph holds
is kept under its name: rebuilt from the same streets it would have been remembered as not knowing.

## Measured

A clip of Boston, 6 by 7 km, tagged and imported by these functions and served by the stock jar. Over
80 routes the value agreed with `has_sidewalk` on all 34,247 edges. With the term at 0.1, between the two
ends of a secondary or tertiary way:

| the way | no term | on every collector | on those with none |
|---|---|---|---|
| has a sidewalk (5 lines) | 784 m on such roads | 193 m | 784 m |
| has none (4 lines) | 571 m | 171 m | 171 m |

Few, because Boston draws most of its sidewalks as ways of their own and a line is on those already.
A graph is no larger for it: the flags of an edge had a bit to spare. The Ozarks graph of today, copied,
serves under the new configuration.

No recorded plan moves. None has a fit, and the term is 1.0 without one.

## Consequences

* The six graphs need building again before the term is about sidewalks. Nothing waits for it: the
  term is 1.0 for everybody until a fit moves it, and the first one did not. Done on 2026-12-27, with
  the change below.
* The wrapper has to be built again first, and an import with an old one is refused by name.
* **A pair still counts every collector.** Both of its lines have to be measured alike, and the 50 there
  are cannot be measured again without their lines (`docs/tuning.md`). A fit that moves this parameter is
  about collectors in general, put to use on those with no sidewalk.
* `has_sidewalk` read `sidewalk:left=no` as a sidewalk, for the level too. `LTS_VERSION` 3 reads each
  side: one that is there is a sidewalk, "no" on one side and nothing on the other is not known, and
  "no" and "separate" are none. That pair is how half of a divided road is tagged, 38,600 ways and
  3,800 km of the six regions. Every region was scored again: of 2,654,825 ways, 28,355 went up a level
  or two and none went down.

## What would make us revisit it

A fit that moves `missing_sidewalk`. Then the pairs should count what the term is on.
