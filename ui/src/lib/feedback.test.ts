import { describe, expect, it } from "vitest";
import { base64, emptyFeedback, feedbackBody, inferredText, kmOf, pick } from "./feedback";

const STRETCH = { startM: 3000, endM: 5249 };

describe("pick", () => {
  it("says a word, changes it, and takes it back", () => {
    const fewer = pick(emptyFeedback(null), "hills", "fewer");
    expect(fewer.picked).toEqual({ hills: "fewer" });
    expect(pick(fewer, "hills", "more").picked).toEqual({ hills: "more" });
    expect(pick(fewer, "hills", "fewer").picked).toEqual({});
  });
});

describe("feedbackBody", () => {
  it("is nothing until something is said, whatever day is filled in", () => {
    expect(feedbackBody(emptyFeedback("2026-12-20"), STRETCH)).toBeNull();
    expect(feedbackBody({ ...emptyFeedback(null), words: "  " }, null)).toBeNull();
  });

  it("puts the selected stretch on every topic, and only when asked", () => {
    const form = pick(pick(emptyFeedback("2026-12-20"), "hills", "fewer"), "sun", "shade");
    expect(feedbackBody(form, STRETCH)).toEqual({
      said: [
        { topic: "hills", way: "fewer" },
        { topic: "sun", way: "shade" },
      ],
      ran_on: "2026-12-20",
    });
    const there = feedbackBody({ ...form, onlyStretch: true }, STRETCH);
    expect(there?.said.map((each) => each.km)).toEqual(["3.00-5.25", "3.00-5.25"]);
    expect(kmOf(STRETCH)).toBe("3.00-5.25");
  });

  it("sends a recording instead of a time and a day, which it holds already", () => {
    const recording = { name: "run.fit", data: "AAAA" };
    expect(feedbackBody({ ...emptyFeedback("2026-12-20"), took: "3:45", recording }, null)).toEqual({
      said: [],
      recording,
    });
  });

  it("sends a note with where it is about", () => {
    const form = { ...emptyFeedback(null), note: "loose dog", noteKm: "4.2" };
    expect(feedbackBody(form, null)).toEqual({ said: [], note: "loose dog", note_km: 4.2 });
  });
});

it("encodes a file longer than one call takes", () => {
  const bytes = new Uint8Array(100_000).fill(7);
  expect(Uint8Array.from(atob(base64(bytes)), (c) => c.charCodeAt(0))).toEqual(bytes);
});

it("reads the inferred lines of an entry, and none from one without", () => {
  expect(inferredText({ inferred_from: [{ text: "hills: fewer hills" }] })).toEqual([
    "hills: fewer hills",
  ]);
  expect(inferredText({})).toEqual([]);
});
