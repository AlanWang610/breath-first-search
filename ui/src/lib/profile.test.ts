import { describe, expect, it } from "vitest";
import type { Axis, Profile } from "../api";
import { changeOf, differsFromPlan, draftOf, overridesOf, rebase, valueText } from "./profile";

const number = { control: "number" as const, unit: null, low: null, high: null, step: null, choices: [] };
const SUN: Axis = {
  key: "sun",
  label: "Sun",
  help: "",
  parts: [
    { ...number, part: "cool", label: "when cool" },
    { ...number, part: "hot", label: "when hot" },
  ],
};
const WATER: Axis = {
  key: "water_gap_max_min",
  label: "Water",
  help: "",
  parts: [{ ...number, part: null, label: "at most", unit: "min" }],
};
const DARK: Axis = {
  key: "darkness_tolerance",
  label: "Darkness",
  help: "",
  parts: [{ ...number, part: null, label: "dark is fine", control: "toggle" }],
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
