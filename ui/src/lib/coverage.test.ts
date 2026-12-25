import { describe, expect, it } from "vitest";
import type { CoverageEntry } from "../api";
import { isUnverified, notedEntries } from "./coverage";

function entry(source: string, checked: boolean, reason: string | null): CoverageEntry {
  return { source, kind: "closures", checked, reason } as CoverageEntry;
}

describe("notedEntries", () => {
  it("shows an answered page nobody reviewed, first, and a note once", () => {
    const page = entry("closures", true, "UNVERIFIED page found by a web search: https://a.example");
    const points = entry("closures", true, "it gives each closure as one point");
    const noted = notedEntries([
      points,
      entry("pvlib", true, null),
      entry("nws", false, "HTTP 500"),
      points,
      page,
    ]);
    expect(noted).toEqual([page, points]);
    expect(noted.map(isUnverified)).toEqual([true, false]);
  });
});
