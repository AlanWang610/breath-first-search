import { describe, expect, it } from "vitest";
import type { Plan, Proposal } from "../api";
import { actionLabel, replyText, withSegments } from "./chat";

const segment = { id: "s00014", index: 14, start_idx: 0, end_idx: 1, cum_start_m: 0, length_m: 9, way_id: null };
const plan = { segments: [segment] } as unknown as Plan;
const lock = { operation: "lock", summary: "Lock s00014.", key: null, value: null, weight: null } as Proposal;

describe("withSegments", () => {
  it("links the ids this plan has and leaves the others as text", () => {
    expect(withSegments("s00014 and s00099.", plan)).toEqual([
      { id: "s00014", segment },
      " and s00099.",
    ].flatMap((piece) => (piece === " and s00099." ? [" and ", "s00099", "."] : [piece])));
  });

  it("is all text with no plan", () => {
    expect(withSegments("s00014", null)).toEqual(["s00014"]);
  });
});

it("does not print a proposal twice", () => {
  expect(replyText("Lock s00014.", [lock])).toBe("");
  expect(replyText("It is a primary road.\nLock s00014.", [lock])).toBe("It is a primary road.");
});

it("labels a preference as something saved, not something done to the plan", () => {
  expect(actionLabel({ ...lock, operation: "preference" })).toContain("profile");
});
