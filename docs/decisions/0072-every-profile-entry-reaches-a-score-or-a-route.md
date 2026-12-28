# 0072 — Every profile entry reaches a score or a route, and an ETA counts the standing

Status: **accepted**, 2026-12-24

## Context

§6.3 lists the profile's axes. Six were stored, shown and read by nothing: `grade`'s limits and
its hills weight, `scenery_vs_directness`, `carry_capacity_ml`, the surface *weight*, and the
sign of a surface preference. The runner who set one saw it on their profile and got the same plan.

§7.3 wants an ETA at every point from grade-adjusted pace, fatigue drift *and* stop allowances.
`pacing_model` took a stop allowance and an unpaved mask, and no caller passed either.

## Decision

**Each axis goes to the one place that can act on it.**

| Axis | Reaches |
|---|---|
| `grade` limits, hills | a new `grade` scorer: a mean over a sliding kilometre; hills by their sign |
| `scenery_vs_directness` | above 0, a new `scenery` scorer and the router's path bonus; below 0, `distance_influence` |
| `surface` | its weight scales the flag, and its sign says which surface is the offence |
| `carry_capacity_ml` | refills on the sheet, and a flag where a *stated* capacity cannot cover a dry stretch |

- **Scenery is measured as `off_street`, and called that.** OSM says whether a way is a path. It
  does not say whether the view is good, and no layer here does.
- **Hills are routed where the graph has slopes, and scored everywhere.** `grade` becomes up to
  four priority terms (§7.1), sent only when `GET /info` lists `average_slope`: a
  graph without them refuses a model that names one, and the refusal reads as "no route". On such a
  graph the sheet's "Drawn with" line says the preference was scored and not routed.
  - Seeking or avoiding: a block averaging 3% is worth 0.6 of flatter ground at a weight of -1, and
    one averaging 6% is worth 0.6 of that; +1 is the reverse. One step of 0.3 made routes longer
    that climbed *more*. `max_slope` is not used: one steep stretch marks nine tenths of the
    Ozarks' length.
  - A climb or descent limit: a block averaging steeper than it, in the direction run, is worth
    0.3. **Only a limit somebody stated is routed.** Stating one part of `grade` marks the entry
    stated, so the entry records which parts were named (`stated_parts`). The shipped 10%
    is nobody's statement (ADR 0021), and neither is a limit inferred from a history.
  - `--neutral` leaves hills out, and says so.
- **Hills never buy traffic.** They are comfort (§8.4). With hills on, a line may have no more
  LTS 4, and no more road above `traffic_tolerance`, than the same request without them. The first
  version broke this: it put a runner on 1.5 km of LTS 4 to avoid a slope.
  - In the model, no slope outweighs a stress term, where the vector has one. The shipped vector is
    neutral and has none.
  - So `core/routing/hills.CheckedHills` asks for every hills line, detour and redraw again without
    hills, and compares. A busier line is asked for once more with busy roads held as dear as the
    steepest calm one. If that is busier too, or longer by more than `detour_tolerance_pct`, the
    line without hills is used and the sheet says why. That costs one or two more routing calls.
  - Busy roads are not held dear from the start, because "avoid hills" then sent Ozarks routes up
    quiet hills: 9% more ascent, to leave gentle roads the runner would have been on anyway.
  - A graph with slopes and no `lts` routes no hills, because nothing could be compared.
  - Measured live on 2026-12-25 on three graphs with slopes (Ozarks, Kansas City, Portland): 366
    random requests, four grade preferences each, at every tolerance and with `--avoid-high-stress`.
    None of the 1,464 lines was busier than its line without hills; 200 of them were that line.
  - What is left does what was asked. Against the lines without hills, on 221 other requests:

    | | distance | ascent | length at 6% and over |
    |---|---|---|---|
    | avoid (-1) | +0.5% to +2.6% | -0.5% to -7.2% | -8% to -29% |
    | seek (+1) | +2.1% to +2.9% | +12% to +18% | +44% to +52% |
    | stated 5% limits | +0.5% to +2.6% | -0.8% to -4.7% | -14% to -39% |

- **The shipped surface entry has weight 0.1, and that weight now applies.** A runner who never
  said anything about dirt no longer sees unpaved ground flagged at full strength. A stated one is
  worth 0.5 unless they
  give a weight.

**ETAs go through `pacing/on_route.pace_route`, from the pipeline and from MCP alike.** It passes
the runner's curve, the unpaved stretches, and a wait at each mapped stop, placed where it is:
20 s at a signal, 10 s at a gate or level crossing. Heads within 40 m of the last one are one
junction. A runner whose history says they stand longer than that gets the larger figure, the
rest spread evenly. Where no nodes layer exists the sheet says the ETAs include no standing.

## Consequences

Every golden's ETAs moved later, by 30 s at `bay-urban` and by 7.5 minutes over 5.2 km of Phoenix
arterials past 27 signals and gates. Dry gaps, daylight and heat are read at the ETA, so
they moved with them.

The 20 s is the Highway Capacity Manual's pedestrian delay (2000, eq. 18-5) for one cycle: 90 s with
30 s of effective green, which is 26 s of walk and 4 s more (FHWA-HRT-04-091 §7.1.6). The formula has
a source. The 90 s cycle and the 10 s at a gate are assumptions, and each sheet says so. A signal is
charged every time the line meets it, so a lap waits at its lights on every lap.

**What would change this.** Recorded signal waits from enough histories to replace the 20 s.

## Addendum, 2026-12-25: a stated capacity means stated (ADR 0095)

The capacity flag fired for any entry that was not the default. An inferred preference raises no flag, so
the test is `stated`, as the table above always said.
