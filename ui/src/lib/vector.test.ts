import { describe, expect, it } from "vitest";
import type { Plan } from "../api";
import {
  drawnWithLine,
  effectiveChoice,
  hasSavedFit,
  planBody,
  vectorOptions,
  type PlanForm,
} from "./vector";

function profileWith(params: Record<string, number> | null): Plan["profile"] {
  return {
    routing: {
      value: params === null ? {} : { params, labeler: "runner-1", pairs: 50 },
      provenance: "INFERRED",
      weight: 0,
    },
  };
}

const NEUTRAL = {
  lts2: 1.0,
  lts3: 1.0,
  lts4: 1.0,
  unpaved: 1.0,
  path_bonus: 1.0,
  missing_sidewalk: 1.0,
};

const FORM: PlanForm = {
  start: "37.7955,-122.3937",
  end: "37.7715,-122.4686",
  date: "2026-09-15",
  startTime: "08:00",
  vector: "saved",
};

describe("whether the profile holds a saved fit", () => {
  it("reads one multiplier off 1.0 as a fit, the way `is_neutral` does", () => {
    expect(hasSavedFit(profileWith({ ...NEUTRAL, lts3: 0.25 }))).toBe(true);
  });

  it("reads the shipped all-1.0 vector as no fit", () => {
    expect(hasSavedFit(profileWith(NEUTRAL))).toBe(false);
  });

  it("reads a profile not yet loaded, or with no routing entry, as no fit", () => {
    expect(hasSavedFit(null)).toBe(false);
    expect(hasSavedFit({})).toBe(false);
    expect(hasSavedFit(profileWith(null))).toBe(false);
  });
});

describe("the choices offered", () => {
  it("offers the saved fit first, and only when there is one", () => {
    expect(vectorOptions(true).map((o) => o.choice)).toEqual([
      "saved",
      "neutral",
      "avoid-high-stress",
    ]);
    expect(vectorOptions(false).map((o) => o.choice)).toEqual(["neutral", "avoid-high-stress"]);
  });

  it("defaults to the fit once a profile with one loads, without overriding a pick", () => {
    expect(effectiveChoice(null, false)).toBe("neutral");
    expect(effectiveChoice(null, true)).toBe("saved");
    expect(effectiveChoice("avoid-high-stress", true)).toBe("avoid-high-stress");
  });

  it("falls back to the default when the pick is no longer offered", () => {
    // A fit picked, then the profile reloaded without one: "saved" cannot be sent.
    expect(effectiveChoice("saved", false)).toBe("neutral");
  });
});

describe("the body the form sends", () => {
  it("sends neither flag for the saved fit, which is the server's default", () => {
    expect(planBody(FORM)).toEqual({
      start: FORM.start,
      end: FORM.end,
      date: FORM.date,
      start_time: FORM.startTime,
      neutral: false,
      avoid_high_stress: false,
    });
  });

  it("sends no hour where none was given, so that the runner's usual one is used", () => {
    expect(planBody({ ...FORM, startTime: "" })).not.toHaveProperty("start_time");
  });

  it("never sends both flags, so the API's two-vector refusal cannot be reached", () => {
    for (const vector of ["saved", "neutral", "avoid-high-stress"] as const) {
      const body = planBody({ ...FORM, vector });
      expect(body.neutral && body.avoid_high_stress).toBe(false);
    }
    expect(planBody({ ...FORM, vector: "neutral" }).neutral).toBe(true);
    expect(planBody({ ...FORM, vector: "avoid-high-stress" }).avoid_high_stress).toBe(true);
  });
});

describe("the line that says which vector drew a plan", () => {
  it("is the server's own sentence when the plan recorded one", () => {
    const plan = {
      manifest: {
        drawn_with: {
          params: { ...NEUTRAL, lts3: 0.25 },
          source: "fitted" as const,
          text: "fitted for runner-1: lts3=0.25",
        },
      },
    };
    expect(drawnWithLine(plan)).toBe("fitted for runner-1: lts3=0.25");
  });

  it("says it was not recorded, rather than guessing which plan this is", () => {
    // `null` is both a repair-mode line and a plan from before M24; a stale page may also
    // have no `manifest` at all.
    expect(drawnWithLine({ manifest: { drawn_with: null } })).toMatch(/^not recorded/);
    expect(drawnWithLine({})).toMatch(/^not recorded/);
  });
});
