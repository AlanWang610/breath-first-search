import { describe, expect, it } from "vitest";
import type { Axis, Profile } from "../api";
import {
  changeOf,
  differsFromPlan,
  draftOf,
  overridesOf,
  rebase,
  showsWeight,
  statedOf,
  valueText,
  withField,
} from "./profile";

const number = { control: "number" as const, unit: null, low: null, high: null, step: null, choices: [] };
const SUN: Axis = {
  key: "sun",
  label: "Sun",
  help: "",
  parts: [
    { ...number, part: "cool", label: "when cool" },
    { ...number, part: "hot", label: "when hot" },
  ],
  weight: null,
};
const WATER: Axis = {
  key: "water_gap_max_min",
  label: "Water",
  help: "",
  parts: [{ ...number, part: null, label: "at most", unit: "min" }],
  weight: null,
};
const DARK: Axis = {
  key: "darkness_tolerance",
  label: "Darkness",
  help: "",
  parts: [{ ...number, part: null, label: "dark is fine", control: "toggle" }],
  weight: null,
};
const COUNTS = { ...number, part: "weight", label: "counts", starts: null, not_for: [] };
const STOPS: Axis = {
  key: "stops_tolerance",
  label: "Stops",
  help: "",
  parts: [{ ...number, part: null, label: "up to" }],
  weight: COUNTS,
};
const HILLS: Axis = {
  key: "grade",
  label: "Hills",
  help: "",
  parts: [{ ...number, part: "hills", label: "avoid or seek" }],
  weight: COUNTS,
};
const SURFACE: Axis = {
  key: "surface",
  label: "Surface",
  help: "",
  parts: [{ ...number, part: null, label: "prefer", control: "choice", choices: ["paved", "dirt", "mixed"] }],
  weight: { ...COUNTS, label: "how strongly", starts: 0.5, not_for: ["mixed"] },
};
const entry = (value: unknown) => ({ value, provenance: "default", weight: 1 });

describe("rebase", () => {
  const was = entry({ cool: 0, hot: 0 });

  it("keeps what is being typed when another axis is saved", () => {
    const typed = { ...draftOf(SUN, was), hot: "-0.7" };
    expect(rebase(SUN, was, entry({ cool: 0, hot: 0 }), typed)).toEqual(typed);
  });

  it("follows the stored value where nobody typed", () => {
    const typed = { ...draftOf(SUN, was), hot: "-0.7" };
    expect(rebase(SUN, was, entry({ cool: 1, hot: 0 }), typed)).toEqual({ cool: "1", hot: "-0.7" });
  });
});

describe("overridesOf", () => {
  const axes = [SUN, WATER, DARK];
  const saved = {
    sun: entry({ cool: 0, hot: -0.5 }),
    water_gap_max_min: entry(90),
    darkness_tolerance: entry(false),
  } as Profile;

  it("sends one part of a value that has parts, and nothing that was put back", () => {
    const drafts = {
      sun: { cool: "0", hot: "-1" },
      water_gap_max_min: { "": "90" },
      darkness_tolerance: { "": true },
    };
    expect(overridesOf(axes, saved, drafts)).toEqual({
      overrides: { "sun.hot": -1, darkness_tolerance: true },
      problems: [],
    });
    expect(overridesOf(axes, saved, {})).toEqual({ overrides: {}, problems: [] });
  });

  it("says what is not a number", () => {
    const { overrides, problems } = overridesOf(axes, saved, { water_gap_max_min: { "": "lots" } });
    expect(overrides).toEqual({});
    expect(problems).toEqual(['Water: "lots" is not a number.']);
  });
});

describe("changeOf", () => {
  it("offers nothing for an axis nobody touched, so a default is never saved as stated", () => {
    for (const [axis, value] of [
      [SUN, { cool: 0, hot: -0.5 }],
      [WATER, 90],
      [DARK, false],
    ] as const) {
      expect(changeOf(axis, entry(value), draftOf(axis, entry(value)))).toBeNull();
    }
  });

  it("sends only the part that changed", () => {
    const held = entry({ cool: 0, hot: -0.5 });
    expect(changeOf(SUN, held, { ...draftOf(SUN, held), cool: "0.4" })).toEqual({
      value: { cool: 0.4 },
    });
  });

  it("sends a plain value plainly, and a toggle as a boolean", () => {
    expect(changeOf(WATER, entry(90), { "": "60" })).toEqual({ value: 60 });
    expect(changeOf(DARK, entry(false), { "": true })).toEqual({ value: true });
  });

  it("does not read an empty field as zero", () => {
    expect(changeOf(WATER, entry(90), { "": "" })).toEqual({
      problem: 'Water: "" is not a number.',
    });
  });

  it("knows 60 and 60.0 are the same number", () => {
    expect(changeOf(WATER, entry(60), { "": "60.0" })).toBeNull();
  });
});

describe("how much an entry counts", () => {
  const weighing = (value: unknown, weight: number, provenance = "default") => ({ value, provenance, weight });
  const nobodys = weighing("mixed", 0.1);

  it("is asked beside a surface, for the others only when wanted, and never where there is none", () => {
    const stops = weighing(3, 0);
    expect(showsWeight(STOPS, stops, draftOf(STOPS, stops), false)).toBe(false);
    expect(showsWeight(STOPS, stops, draftOf(STOPS, stops), true)).toBe(true);
    // One saved from a shell is not hidden from the runner it is used for.
    expect(showsWeight(STOPS, weighing(3, -1), draftOf(STOPS, weighing(3, -1)), false)).toBe(true);
    expect(showsWeight(SUN, entry({}), {}, true)).toBe(false);
    expect(showsWeight(SURFACE, nobodys, draftOf(SURFACE, nobodys), true)).toBe(false);
    expect(showsWeight(SURFACE, nobodys, { "": "dirt", weight: "0.5" }, false)).toBe(true);
  });

  it("starts a new surface at what the server gives it, and leaves one the runner set", () => {
    const dirt = withField(SURFACE, nobodys, draftOf(SURFACE, nobodys), "", "dirt");
    expect(dirt).toEqual({ "": "dirt", weight: "0.5" });
    expect(withField(SURFACE, nobodys, dirt, "", "mixed")).toEqual(draftOf(SURFACE, nobodys));
    const typed = withField(SURFACE, nobodys, dirt, "weight", "0.8");
    expect(withField(SURFACE, nobodys, typed, "", "paved")).toEqual({ "": "paved", weight: "0.8" });
    const stated = weighing("dirt", 0.9, "stated");
    expect(withField(SURFACE, stated, draftOf(SURFACE, stated), "", "paved").weight).toBe("0.9");
  });

  it("goes out for one run beside the value or alone, and not for mixed", () => {
    const saved = { surface: nobodys, stops_tolerance: weighing(3, 0), grade: weighing({ hills: 0 }, 0) };
    const axes = [SURFACE, STOPS, HILLS];
    const sent = (drafts: Record<string, Record<string, string>>) => overridesOf(axes, saved, drafts);
    expect(sent({ surface: { "": "dirt", weight: "0.8" } }).overrides).toEqual({
      surface: "dirt",
      "surface.weight": 0.8,
    });
    // The 0.1 of "mixed", typed for dirt: left out, the server would make it its own 0.5.
    expect(sent({ surface: { "": "dirt", weight: "0.1" } }).overrides).toHaveProperty(["surface.weight"], 0.1);
    expect(sent({ surface: { "": "mixed", weight: "0.7" } }).overrides).toEqual({});
    expect(
      sent({ stops_tolerance: { "": "3", weight: "1" }, grade: { hills: "0", weight: "-1" } }).overrides,
    ).toEqual({ "stops_tolerance.weight": 1, "grade.weight": -1 });
    expect(sent({ stops_tolerance: { "": "3", weight: "" } }).problems).toEqual(['Stops: "" is not a number.']);
  });

  it("is saved with the value as it is where only the weight was changed", () => {
    const [stops, grade] = [weighing(3, 0), weighing({ hills: 0 }, 0)];
    expect(statedOf(STOPS, stops, changeOf(STOPS, stops, { "": "3", weight: "1" }) as { weight: number })).toEqual({
      value: 3,
      weight: 1,
    });
    expect(statedOf(HILLS, grade, { weight: 0.5 })).toEqual({ value: {}, weight: 0.5 });
    expect(statedOf(WATER, entry(90), { value: 60 })).toEqual({ value: 60, weight: null });
  });

  it("follows a save made elsewhere unless it is being typed", () => {
    const [was, now] = [weighing(3, 0), weighing(3, 1)];
    expect(rebase(STOPS, was, now, draftOf(STOPS, was)).weight).toBe("1");
    expect(rebase(STOPS, was, now, { "": "3", weight: "-1" }).weight).toBe("-1");
  });

  it("is a reason to score the plan again, where anything reads it", () => {
    const plan = { surface: weighing("dirt", 0.5) };
    expect(differsFromPlan([SURFACE], { surface: weighing("dirt", 0.8) }, plan)).toEqual(["Surface"]);
    expect(differsFromPlan([SURFACE], { surface: weighing("mixed", 0.8) }, { surface: nobodys })).toEqual([]);
  });
});

describe("differsFromPlan", () => {
  const saved: Profile = { sun: entry({ cool: 0, hot: 0 }), water_gap_max_min: entry(60) };

  it("names the axes the plan was scored without", () => {
    const plan: Profile = { sun: entry({ cool: 0, hot: 0 }), water_gap_max_min: entry(90) };
    expect(differsFromPlan([SUN, WATER], saved, plan)).toEqual(["Water"]);
  });

  it("says nothing with no plan open, or for an axis an older plan did not have", () => {
    expect(differsFromPlan([SUN, WATER], saved, null)).toEqual([]);
    expect(differsFromPlan([SUN, WATER], saved, { sun: entry({ cool: 0, hot: 0 }) })).toEqual([]);
  });
});

it("words a value with its units", () => {
  expect(valueText(WATER, 60)).toBe("at most 60 min");
  expect(valueText(DARK, true)).toBe("dark is fine yes");
});
