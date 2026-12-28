import { describe, expect, it } from "vitest";
import type { CoverageEntry } from "../api";
import { groundOf, isUnverified, notesOf } from "./coverage";

function entry(source: string, checked: boolean, reason: string | null, more: object = {}): CoverageEntry {
  return { source, kind: "closures", checked, reason, ...more } as CoverageEntry;
}

describe("notesOf", () => {
  it("shows an answered page nobody reviewed, first, and a note once", () => {
    const page = entry("closures", true, "UNVERIFIED page found by a web search: https://a.example");
    const points = entry("closures", true, "it gives each closure as one point");
    const notes = notesOf([
      points,
      entry("pvlib", true, null),
      entry("nws", false, "HTTP 500"),
      points,
      page,
    ]);
    expect(notes.map((note) => note.reason)).toEqual([page.reason, points.reason]);
    expect(notes.map(isUnverified)).toEqual([true, false]);
  });

  it("names every place a note is about", () => {
    // From Union Station to Shawnee Mission Park, 15 places had the state's roads and no more,
    // and the page had three of them: the first with each wording.
    const only = "state roads only: its own streets were not looked up";
    const notes = notesOf([
      entry("closures", true, only, { jurisdiction: "Lenexa (tiger:place:2039350)", tier: 1 }),
      entry("closures", true, only, { jurisdiction: "Kansas City (tiger:place:2938000)", tier: 1 }),
      entry("closures", true, only, {
        jurisdiction: "City of Shawnee (padus:CITY:20:city-of-shawnee)",
        tier: 1,
        parks: ["Shawnee Mission"],
        beside: ["Caenen"],
      }),
    ]);
    expect(notes).toHaveLength(1);
    expect(notes[0].places).toEqual([
      "Lenexa (tiger:place:2039350)",
      "Kansas City (tiger:place:2938000)",
      "City of Shawnee (padus:CITY:20:city-of-shawnee): Shawnee Mission, beside Caenen",
    ]);
  });

  it("dates an answer beside the place it is of, and beside the source where it is of none", () => {
    const given = "2026-12-25 22:09 UTC";
    const [placed, whole] = notesOf([
      entry("closures", true, "state roads only", { jurisdiction: "Lenexa", given }),
      entry("nws", true, "two of three points", { given }),
    ]);
    expect(placed.places).toEqual([`Lenexa, answered ${given}`]);
    expect(placed.given).toBeUndefined();
    expect(whole.given).toBe(given);
  });
});

describe("groundOf", () => {
  it("says which parks are only beside the line, and counts the rest of them", () => {
    expect(groundOf(entry("x", true, null))).toBe("");
    expect(groundOf(entry("x", true, null, { beside: ["A", "B", "C", "D", "E"] }))).toBe(
      "beside A, B, C, 2 more",
    );
  });
});
