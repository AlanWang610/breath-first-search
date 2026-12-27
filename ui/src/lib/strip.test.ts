/**
 * What the timeline, the overlays, the slider, the alternatives and the form read or send
 * (scope 10.3). One file because they share one small plan, and every case here is a value a
 * wrong answer of would look right on the screen.
 */
import { describe, expect, it } from "vitest";
import { TIER, type FoundAlternatives, type Plan, type ScorerResult } from "../api";
import PASSED_OVER from "./fixtures/passed-over.json";
import { selectionAfter } from "../components/EditPanel";
import { askedOptions, compareTiers, deltaText, headline, kmText, passedOver, signed } from "./alternatives";
import { countPlaces, hostilityColour, overlayColours, placeText, sunColour, UNKNOWN_COLOUR } from "./layers";
import { refusalText, requestBody, startWithNone, today, type RequestForm } from "./request";
import { currentRow, limitsBroken, noSweepReason, outcomes, startRows, winner } from "./sweep";
import {
  distanceTicks,
  etaAt,
  etaTicks,
  lightRuns,
  linePath,
  readingsAt,
  samples,
  stepPath,
  tableMarks,
} from "./timeline";

/** Length of a line of (lat, lon), by the sphere the server measures on. */
function measured(points: [number, number][]): number {
  const rad = Math.PI / 180;
  return points.slice(1).reduce((sum, [lat, lon], index) => {
    const [lat0, lon0] = points[index];
    const a =
      Math.sin(((lat - lat0) * rad) / 2) ** 2 +
      Math.cos(lat0 * rad) * Math.cos(lat * rad) * Math.sin(((lon - lon0) * rad) / 2) ** 2;
    return sum + 2 * 6_371_000 * Math.asin(Math.sqrt(a));
  }, 0);
}

function scored(name: string, rows: Record<string, Record<string, unknown>>): ScorerResult {
  return {
    name,
    flags: [],
    measurements: Object.entries(rows).map(([segment_id, values]) => ({ segment_id, values })),
  };
}

/** Four 100 m segments, five points, one of them every ten minutes from 07:55. */
function plan(results: ScorerResult[], over: Partial<Plan> = {}): Plan {
  return {
    id: "p",
    status: "complete",
    route: {
      id: "r",
      points: [0, 1, 2, 3, 4].map((i) => ({ lat: 37 + i / 1000, lon: -122, ele_m: 10 * i, cum_dist_m: i * 100 })),
    },
    segments: [0, 1, 2, 3].map((i) => ({
      id: `s0000${i}`,
      index: i,
      start_idx: i,
      end_idx: i + 1,
      cum_start_m: i * 100,
      length_m: 100,
      way_id: null,
    })),
    results,
    etas: [
      "2026-07-01T07:55:00",
      "2026-07-01T08:05:00",
      "2026-07-01T08:15:00",
      "2026-07-01T08:25:00",
      "2026-07-01T08:35:00",
    ],
    ...over,
  } as Plan;
}

const same = (value: number) => value;

describe("the timeline's series", () => {
  it("keeps a missing value null and breaks the line on it", () => {
    const series = samples(
      plan([scored("heat_stress", { s00000: { wbgt_c: 20 }, s00001: { wbgt_c: null }, s00003: { wbgt_c: 22 } })]),
      "heat_stress",
      "wbgt_c",
    );
    expect(series.map((each) => each.value)).toEqual([20, null, null, 22]);
    // Two moves: a single path through the gap would draw a reading nobody took.
    expect(linePath(series, same, same).match(/M/g)).toHaveLength(2);
    expect(stepPath(series, same, same, 0).match(/Z/g)).toHaveLength(2);
  });

  it("reads an ETA as wall clock and ticks at a round step", () => {
    const p = plan([]);
    expect(etaAt(p, 140)).toBe("2026-07-01T08:05:00");
    expect(etaTicks(p).map((tick) => tick.label)).toEqual([
      "08:00", "08:10", "08:20", "08:30",
    ]);
    expect(etaAt(plan([], { etas: [] }), 140)).toBeNull();
    expect(etaTicks(plan([], { etas: [] }))).toEqual([]);
  });

  it("joins neighbouring segments in the same light and keeps the unknown apart", () => {
    const p = plan([
      scored("lighting", {
        s00000: { dark_fraction: 1, sun_elevation_deg: -9, lit: false },
        s00001: { dark_fraction: 1, sun_elevation_deg: -8, lit: false },
        s00002: { dark_fraction: 0, sun_elevation_deg: -2, lit: false },
      }),
    ]);
    expect(lightRuns(p)).toEqual([
      { startM: 0, endM: 200, light: "dark, unlit" },
      { startM: 200, endM: 300, light: "twilight" },
      { startM: 300, endM: 400, light: null },
    ]);
  });

  it("tells no open water ahead from nobody having looked", () => {
    const looked = plan([scored("resupply_schedule", { s00000: { minutes_to_open_water: null } })]);
    const water = (p: Plan) => readingsAt(p, 50).find((each) => each.label === "Open water")?.value;
    expect(water(looked)).toBe("none ahead");
    expect(water(plan([]))).toBe("not measured");
  });

  it("names every reading at a distance, the end of the route included", () => {
    const readings = readingsAt(plan([scored("sun_exposure", { s00003: { shaded_fraction: 0.25 } })]), 400);
    expect(readings.find((each) => each.label === "Shade")?.value).toBe("25%");
    expect(readings.find((each) => each.label === "ETA")?.value).toBe("08:35");
    expect(readings.find((each) => each.label === "WBGT")?.value).toBe("not measured");
  });

  it("marks distances at a step that fits", () => {
    expect(distanceTicks(3950)).toEqual([0, 500, 1000, 1500, 2000, 2500, 3000, 3500]);
    expect(tableMarks(2500)).toEqual([0, 1000, 2000, 2500]);
  });
});

describe("the overlays and places", () => {
  it("never paints an unmeasured segment as the low end of a ramp", () => {
    const p = plan([scored("segment_hostility", { s00000: { lts: 4 }, s00001: { lts: null } })]);
    const colours = overlayColours(p, "hostility");
    expect(colours).toEqual([hostilityColour(4), UNKNOWN_COLOUR, UNKNOWN_COLOUR, UNKNOWN_COLOUR]);
    expect(overlayColours(p, "sun")).toBeNull();
  });

  it("gets brighter with the share in the sun, not the share in shade", () => {
    expect(sunColour(0)).not.toBe(sunColour(1));
    expect(sunColour(0)).toBe("#ffd24a");
    expect(sunColour(null)).toBe(UNKNOWN_COLOUR);
  });

  it("counts places by kind and says when you pass one", () => {
    const place = {
      position: { lat: 37, lon: -122 },
      kind: "water",
      label: "Fountain",
      cum_dist_m: 1240,
      scorer: "resupply_schedule",
      offset_m: 45,
      eta: "2026-07-01T08:05:00",
    };
    expect(countPlaces(plan([], { waypoints: [place, place] })).get("water")).toBe(2);
    expect(countPlaces(plan([])).size).toBe(0);
    expect(placeText(place)).toBe("Water: Fountain at 1.2 km · about 08:05 · 45 m off the route");
  });
});

describe("alternatives", () => {
  const found: FoundAlternatives = {
    start_m: 100,
    end_m: 300,
    notes: [],
    options: [
      {
        option: "B",
        start_m: 100,
        end_m: 300,
        points: [[37, -122], [37.1, -122]],
        length_delta_m: 420,
        tiers: [
          { tier: 0, hard: -1, severity: -0.8 },
          { tier: 1, hard: 0, severity: 0 },
          { tier: 2, hard: 0, severity: 0.25 },
        ],
        changes: [],
        better: true,
      },
    ],
  };

  it("labels an option with its length and each tier that moved", () => {
    expect(deltaText(askedOptions(found)[0])).toBe("+0.42 km · safety −1 hard, −0.80 · comfort worse (+0.25)");
    // The map's own label stops at the tier that decides.
    expect(headline(askedOptions(found)[0])).toBe("+0.42 km · safety −1 hard");
    expect(headline({ lengthDeltaM: 90, tiers: [{ tier: 2, hard: 0, severity: -1.26 }] })).toBe(
      "+0.09 km · comfort better",
    );
    expect(deltaText({ lengthDeltaM: 300, tiers: [{ tier: 2, hard: 0, severity: -21.98 }] })).toBe(
      "+0.30 km · comfort better (−21.98)",
    );
    expect(headline({ lengthDeltaM: 90, tiers: [] })).toBe("+0.09 km · same score");
    expect(deltaText({ lengthDeltaM: -3, tiers: [] })).toBe("±0.00 km · scores the same");
    expect(signed(-0.001, 2)).toBe("±0.00");
  });

  it("compares by tier, so comfort never outweighs safety", () => {
    expect(compareTiers([{ tier: 2, hard: -5, severity: -9 }, { tier: 0, hard: 0, severity: 0.1 }])).toBeGreaterThan(0);
  });

  it("draws a passed-over line only while its stretch is still on the route", () => {
    const [first, , , last] = plan([]).route.points;
    const attempt = {
      round: 1,
      segment_id: "s00001",
      start_m: 100,
      end_m: 200,
      options: [
        {
          option: "C",
          points: [[first.lat, first.lon], [last.lat, last.lon + 0.0001], [last.lat, last.lon]] as [number, number][],
          length_delta_m: 10,
          score_deltas: [{ scorer: "crossings", tier: TIER.SAFETY, hard: 1, soft: 0, severity: 0.9 }],
        },
      ],
    };
    const options = passedOver(plan([], { attempts: [attempt, { ...attempt, start_m: null }] }));
    expect(options).toHaveLength(1);
    // Not a bare "C", which is a line somebody asked for: the sheet's name, by try and letter.
    expect(options[0].label).toBe("1C");
    expect(options[0].changes).toEqual(["crossings (safety): +1 hard, ±0 soft"]);
    expect(options[0].better).toBe(false);
    expect(passedOver(plan([]))).toEqual([]);
    // One the line was moved to is the line, and one it changed under was scored against another.
    const after = (since: "taken" | "earlier") =>
      passedOver(plan([], { attempts: [{ ...attempt, options: [{ ...attempt.options[0], since, score_deltas: [{ scorer: "crossings", tier: TIER.SAFETY, hard: -1, soft: 0, severity: -0.9 }] }] }] }));
    expect(after("taken")).toEqual([]);
    // Nor is one that runs through an area drawn since to be avoided.
    const against = "it runs through an area you asked to avoid";
    expect(passedOver(plan([], { attempts: [{ ...attempt, options: [{ ...attempt.options[0], against }] }] }))).toEqual([]);
    const [older] = after("earlier");
    expect(older.better).toBe(false);
    expect(deltaText(older)).toMatch(/safety −1 hard, −0.90 · against the line as it was then$/);
    expect(headline(older)).toMatch(/ km · scored before a change here$/);
    const unscored = { ...attempt.options[0], score_deltas: [], aside: "target" as const };
    const [left] = passedOver(plan([], { attempts: [{ ...attempt, options: [unscored] }] }));
    expect(deltaText(left)).toContain("not scored");
    expect(headline(left)).toContain("not scored");
    // Turns are in no scorer's flags, and weigh in comfort all the same (ADR 0136).
    const turning = { scorer: "turns", tier: TIER.COMFORT, hard: 0, soft: 0, severity: 0.35, turns: 7 };
    const [winding] = passedOver(plan([], { attempts: [{ ...attempt, options: [{ ...attempt.options[0], score_deltas: [turning] }] }] }));
    expect(winding.changes).toEqual(["about +7 turns"]);
    expect(deltaText(winding)).toMatch(/ km · comfort worse \(\+0.35\)$/);
    // A way taken for the metres of dangerous road it spares has as many flags as the line it left:
    // "scores the same" was all the map said of that line (ADR 0128).
    const said = (metres: number | undefined, hard: number, severity = 0) => {
      const score_deltas = [{ scorer: "segment_hostility", tier: TIER.SAFETY, hard, soft: 0, severity }];
      const longer = { ...attempt.options[0], score_deltas, hard_ground_delta_m: metres };
      const [option] = passedOver(plan([], { attempts: [{ ...attempt, options: [longer] }] }));
      return { card: deltaText(option), label: headline(option), better: option.better };
    };
    const spared = said(165, 0, -0.004);
    expect(spared.card).toMatch(/ km · \+165 m of hard-flagged ground$/);
    expect(spared.label).toMatch(/ km · \+165 m hard ground$/);
    expect(spared.better).toBe(false);
    expect(said(-165, 0).card).toContain("−165 m of hard-flagged ground");
    // Beside a hard flag of a tier below: 300 m of highway went, for one hot place more.
    expect(said(300, -1).card).toMatch(/ km · \+300 m of hard-flagged ground · safety −1 hard$/);
    expect(said(300, -1).better).toBe(false);
    // Not for what the sheet leaves unsaid, nor on a plan without it.
    for (const other of [said(50, 0), said(undefined, 0)]) {
      expect(other.card + other.label).not.toContain("ground");
    }
    // A line left for its length alone has nothing in its numbers to say so.
    const left_for = "distance" as const;
    const [far] = passedOver(plan([], { attempts: [{ ...attempt, options: [{ ...unscored, aside: null, left_for }] }] }));
    expect(deltaText(far)).toMatch(/ km · scores the same · further from the distance asked for$/);
    const elsewhere = { ...attempt.options[0], points: [[37.5, -122], [37.6, -122]] as [number, number][] };
    expect(passedOver(plan([], { attempts: [{ ...attempt, options: [elsewhere] }] }))).toEqual([]);
  });

  // Records the loop's own `attempt()` made: `tests/unit/test_passed_over_fixture.py`.
  it.each(PASSED_OVER)("splices a passed-over line where it leaves the route: $name", (made) => {
    const kept = plan([], { route: made.route, attempts: made.attempts } as unknown as Partial<Plan>);
    const [option, ...others] = passedOver(kept);
    expect(others).toEqual([]);
    const { points } = kept.route;
    const total = points[points.length - 1].cum_dist_m;
    // What `core.plan.edits.splice` builds: the head, the option, the tail.
    const at = (kept: typeof points) => kept.map((point): [number, number] => [point.lat, point.lon]);
    const chosen = measured([
      ...at(points.filter((point) => point.cum_dist_m < option.startM)),
      ...option.points,
      ...at(points.filter((point) => point.cum_dist_m > option.endM)),
    ]);
    expect(Math.abs(chosen - made.passed_over_length_m)).toBeLessThan(5);
    // And the card promises the length that choosing it gives.
    expect(Math.abs(total + option.lengthDeltaM - chosen)).toBeLessThan(1);
    const [flagged] = made.attempts;
    // A spur leaves and joins at one place, within the flag.
    if (made.name === "up a dead end and back") return;
    expect(option.startM).toBeLessThan(flagged.start_m);
    expect(option.endM).toBeGreaterThan(flagged.end_m);
  });

  it("does not call a half-compared option better or worse", () => {
    const found = { options: [{ option: "B", tiers: [], without: ["closures"] }] } as unknown as FoundAlternatives;
    expect(askedOptions(found)[0].without).toEqual(["closures"]);
  });

  it("carries what an option asked for would undo", () => {
    const against = "it goes past via point 2 (37.77600, -122.44500) and not by it";
    const found = { options: [{ option: "C", tiers: [], better: false, against }] } as unknown as FoundAlternatives;
    const [option] = askedOptions({ options: [{ ...found.options[0], length_delta_m: -250 }] } as unknown as FoundAlternatives);
    expect(option.against).toBe(against);
    expect(headline(option)).toBe("−0.25 km · leaves out a via");
    expect(deltaText(option)).toBe("−0.25 km · leaves out a via · scores the same");
  });

  it("names the one place of a dead end, and both ends of a stretch", () => {
    expect(kmText(0.5, 1.5)).toBe("at 0.00 km");
    expect(kmText(1130, 1447)).toBe("1.13–1.45 km");
  });
});

describe("what stays selected after an edit", () => {
  const locked = (...ranges: [number, number][]) =>
    plan([], { request: { locked: ranges.map(([start_m, end_m]) => ({ start_m, end_m, reason: "", source: "user" })) } } as unknown as Partial<Plan>);
  const was = { startM: 1000, endM: 1400, id: "s00010" };

  it("is all of a way put in, which may be longer than what it replaced", () => {
    expect(selectionAfter(locked([200, 300]), locked([200, 300], [1000, 1760]), was)).toMatchObject({ startM: 1000, endM: 1760 });
  });

  it("is the same metres after anything else", () => {
    expect(selectionAfter(locked([1000, 1400]), locked([1000, 1400]), was)).toBe(was);
    expect(selectionAfter(locked(), locked([3000, 3400]), was)).toBe(was);
  });
});

describe("the start-time slider", () => {
  const row = (peak: number) => ({
    start: "07:30",
    finish: "08:10",
    peak_wbgt_c: peak,
    sunlit_fraction: 0.4,
    dark_minutes: 0,
    water_open: null,
    finish_served: true,
  });
  const swept = plan([
    scored("start_time_optimizer", {
      route: { coolest_start: "07:30", shadiest_start: null },
      "start@07:30": row(18),
      "start@08:00": row(21),
    }),
  ]);

  it("reads the rows and finds the hour the plan was scored at", () => {
    const rows = startRows(swept);
    expect(rows.map((each) => each.start)).toEqual(["07:30", "08:00"]);
    expect(currentRow(swept, rows)).toBe(0);
    expect(winner(swept, "coolest_start")).toBe("07:30");
    expect(winner(swept, "shadiest_start")).toBeNull();
  });

  it("finds the hour in a window that runs past midnight", () => {
    const night = plan(
      [
        scored("start_time_optimizer", {
          "start@22:00": row(24),
          "start@23:00": row(22),
          "start@00:00": row(20),
          "start@01:00": row(19),
        }),
      ],
      { etas: ["2026-07-02T00:00:00"] },
    );
    expect(currentRow(night, startRows(night))).toBe(2);
  });

  it("says which limit an hour would break, before anybody uses it", () => {
    const request = {
      date: "2026-09-15",
      time_constraints: { arrive_by: "2026-09-15T08:30:00", earliest_start: "2026-09-15T07:45:00" },
    };
    const of = (over: Partial<Plan>, start: string, finish: string) =>
      limitsBroken({ ...swept, ...over }, { ...startRows(swept)[0], start, finish });
    // The plan takes 40 minutes.
    expect(of({ request }, "07:45", "08:25")).toEqual([]);
    expect(of({ request }, "08:00", "08:40")).toEqual(["Finishes 10 min after 08:30, when you have to be done."]);
    expect(of({ request }, "07:30", "08:10")).toEqual([
      "Starts 15 min before the earliest start you gave, 07:45.",
    ]);
    expect(of({}, "23:00", "23:40")).toEqual([]);

    // The total time is the same at every hour, so it is broken at every hour or at none.
    const within = (total_budget: string) => ({ request: { date: "2026-09-15", time_constraints: { total_budget } } });
    expect(of(within("PT40M"), "07:00", "07:40")).toEqual([]);
    for (const [start, finish] of [["07:00", "07:40"], ["09:00", "09:40"]] as const) {
      expect(of(within("PT25M"), start, finish)).toEqual(["Takes 15 min more than the total time you gave."]);
    }
    expect(of(within("P1DT2H"), "07:00", "07:40")).toEqual([]);

    // The seconds count: a finish shown as 08:40 is 08:40:40, and the check fails on them.
    const etas = ["2026-09-15T08:00:00", "2026-09-15T08:40:40"];
    const by = (arrive_by: string) => ({ etas, request: { date: "2026-09-15", time_constraints: { arrive_by } } });
    expect(of(by("2026-09-15T08:40:00"), "08:00", "08:40")).toEqual(["Finishes 1 min after 08:40, when you have to be done."]);
    expect(of(by("2026-09-15T08:32:00"), "08:00", "08:40")).toEqual(["Finishes 9 min after 08:32, when you have to be done."]);
    expect(of(by("2026-09-15T08:41:00"), "08:00", "08:40")).toEqual([]);
    expect(of({ etas, ...within("PT40M30S") }, "08:00", "08:40")).toEqual([
      "Takes less than a minute more than the total time you gave.",
    ]);

    // 00:30 in a window that opens in the evening is the day after the plan's own.
    const night = {
      date: "2026-09-15",
      start_window: { earliest: "22:00:00", latest: "02:00:00" },
      time_constraints: { arrive_by: "2026-09-16T01:00:00" },
    };
    expect(of({ request: night }, "22:00", "22:40")).toEqual([]);
    expect(of({ request: night }, "23:50", "00:30")).toEqual([]);
    expect(of({ request: night }, "00:30", "01:10")).toEqual(["Finishes 10 min after 01:00, when you have to be done."]);
  });

  it("calls no hour the coolest that breaks a limit", () => {
    const at = (start: string, peak: number) => ({ ...row(peak), start, finish: "" });
    const three = [
      scored("start_time_optimizer", {
        route: { coolest_start: "08:30", shadiest_start: null },
        "start@06:30": at("06:30", 20),
        "start@07:30": at("07:30", 18),
        "start@08:30": at("08:30", 16),
      }),
    ];
    const within = (time_constraints: object) =>
      winner({ ...plan(three), request: { date: "2026-09-15", time_constraints } }, "coolest_start");
    expect(within({})).toBe("08:30");
    expect(within({ earliest_start: "2026-09-15T07:00:00" })).toBe("08:30");
    expect(within({ total_budget: "PT25M" })).toBeNull();
    expect(within({ earliest_start: "2026-09-15T09:00:00" })).toBeNull();

    const late = three.map((each) => ({
      ...each,
      measurements: each.measurements?.map((m) =>
        m.segment_id === "start@08:30" ? { ...m, values: { ...m.values, finish: "09:10" } } : m,
      ),
    }));
    const limited = { date: "2026-09-15", time_constraints: { arrive_by: "2026-09-15T08:30:00" } };
    expect(winner({ ...plan(late), request: limited }, "coolest_start")).toBe("07:30");
  });

  it("says an outcome was not measured rather than printing a zero", () => {
    const said = outcomes(startRows(swept)[0]);
    expect(said.find((each) => each.label === "Water, food, toilets not shut")?.value).toBe("not measured");
    expect(said.find((each) => each.label === "In the dark")?.value).toBe("0 min");
  });

  it("says what is shut on arrival only in a sweep that met something", () => {
    const label = "Shut when you get there";
    expect(outcomes(startRows(swept)[0]).some((each) => each.label === label)).toBe(false);
    const met = scored("start_time_optimizer", {
      "start@06:30": { ...row(18), start: "06:30", on_arrival: "gate shut at km 0.4" },
      "start@08:00": { ...row(18), start: "08:00", on_arrival: null },
      "shut@access_hours@400": { on_arrival: "gate shut at km 0.4", later: "2026-09-15T07:58" },
    });
    const said = startRows(plan([met])).map((each) => outcomes(each).find((one) => one.label === label)?.value);
    expect(said).toEqual(["gate shut at km 0.4", "nothing known of"]);
  });

  it("gives the scorer's own reason when there is no sweep", () => {
    const none = plan([
      { name: "start_time_optimizer", flags: [], coverage: [{ source: "weather", kind: "source", checked: false, reason: "no forecast" }] },
    ]);
    expect(noSweepReason(none)).toBe("no forecast");
    expect(noSweepReason(plan([]))).toContain("no start-time sweep");
  });
});

describe("the plan form's request", () => {
  const blank: RequestForm = {
    start: "a", end: "b", loop: false, via: "", avoidNames: "", date: "2026-09-15",
    leave: "at", startTime: "08:00", windowFrom: "06:00", windowTo: "09:00", distance: "",
    tolerance: "", arriveBy: "", earliestStart: "", totalTime: "", minutes: "", overrides: {}, vector: "neutral",
  };

  it("sends the preferences changed for this run, and leaves them out when there are none", () => {
    expect(requestBody(blank)).not.toHaveProperty("overrides");
    const overrides = { "sun.hot": -1 };
    expect(requestBody({ ...blank, overrides }).overrides).toEqual(overrides);
  });

  it("says which hour a start left empty is", () => {
    expect(startWithNone({ habits: { typical_start: "06:10" } })).toBe("Empty: 06:10, when you usually start.");
    for (const none of [undefined, {}, { habits: { typical_start: null } }]) {
      expect(startWithNone(none)).toBe("Empty: 07:00.");
    }
    // With "Arrive by" 18:00 the run began at 17:00, under "Empty: 06:10".
    const usual = { habits: { typical_start: "06:10" } };
    expect(startWithNone(usual, { arriveBy: "18:00" })).toBe("Empty: one is chosen that gets you there by 18:00.");
    expect(startWithNone(usual, { earliestStart: "08:30" })).toBe("Empty: 08:30, your earliest.");
    expect(startWithNone(usual, { earliestStart: "05:00" })).toBe("Empty: 06:10, when you usually start.");
  });

  it("opens on the runner's own date", () => {
    expect(today(new Date(2026, 0, 5, 23, 30))).toBe("2026-01-05");
  });

  it("sends nothing for a field left blank", () => {
    expect(requestBody(blank)).toEqual({
      start: "a", end: "b", date: "2026-09-15", start_time: "08:00", neutral: true, avoid_high_stress: false,
    });
  });

  it("sends a start time or a window, never both", () => {
    const body = requestBody({ ...blank, leave: "between" });
    expect(body.start_window).toEqual({ earliest: "06:00", latest: "09:00" });
    expect(body).not.toHaveProperty("start_time");
  });

  it("closes a loop by leaving the end out, and splits places on lines, not commas", () => {
    const body = requestBody({ ...blank, loop: true, via: "37.1,-122.2\n\n Ferry Building ", distance: "28-32", tolerance: "5" });
    expect(body).not.toHaveProperty("end");
    expect(body.loop).toBe(true);
    expect(body.via).toEqual(["37.1,-122.2", "Ferry Building"]);
    expect(body.target_km).toBe("28-32");
    expect(body.tolerance_pct).toBe(5);
    expect(requestBody({ ...blank, distance: "30" }).target_km).toBe(30);
  });

  it("sends how long to search as a number, and what is not one as it was typed", () => {
    expect(requestBody({ ...blank, minutes: " 6 " }).minutes).toBe(6);
    expect(requestBody({ ...blank, minutes: "six" }).minutes).toBe("six");
  });

  it("shows a validation refusal as the sentence in it", () => {
    expect(refusalText([{ loc: ["body", "start_window"], msg: "Value error, ends before it begins" }])).toBe(
      "start_window: ends before it begins",
    );
    expect(refusalText("no such plan")).toBe("no such plan");
    expect(refusalText(undefined)).toBeNull();
  });
});
