/**
 * What the map draws besides the route: places, and the two overlays (scope 10.3).
 *
 * The places are `plan.waypoints`, which the scorers found and the plan already merged and
 * de-duplicated; nothing is looked up from here. The overlays colour the same segments the
 * route is made of by one measurement each, beside the line rather than on it, because the
 * line's own colour is its worst flag's tier and that must stay readable underneath.
 */
import type { Plan, PlanWaypoint } from "../api";
import { samples, valuesBySegment } from "./timeline";

export interface PlaceKind {
  kind: string;
  label: string;
  /**
   * What stands for it on the map and in the key: a letter, so colour is never the only cue,
   * and a plain one - an arrow here drew as an empty box on a machine whose font lacks it.
   */
  glyph: string;
  /** Shown before anybody asks. Food is off: a city street has dozens and hides the rest. */
  shown: boolean;
}

export const PLACE_KINDS: PlaceKind[] = [
  { kind: "water", label: "Water", glyph: "W", shown: true },
  { kind: "toilet", label: "Toilets", glyph: "WC", shown: true },
  { kind: "food", label: "Food", glyph: "F", shown: false },
  { kind: "bailout", label: "Bailouts", glyph: "X", shown: true },
  { kind: "crew", label: "Crew points", glyph: "P", shown: true },
  { kind: "hazard", label: "Hazards", glyph: "!", shown: true },
  { kind: "gate", label: "Gates", glyph: "G", shown: true },
  // The plan counts on crossing there and nowhere else (ADR 0002), so it is never off by default.
  { kind: "crossing", label: "Cross at the signal", glyph: "S", shown: true },
];

export function countPlaces(plan: Plan): Map<string, number> {
  const counts = new Map<string, number>();
  for (const { kind } of plan.waypoints ?? []) counts.set(kind, (counts.get(kind) ?? 0) + 1);
  return counts;
}

/** What hovering a place says: what it is, where, when the runner gets there. */
export function placeText(place: PlanWaypoint): string {
  const kind = PLACE_KINDS.find((each) => each.kind === place.kind);
  const name =
    place.label && place.label !== place.kind ? `${kind?.label ?? place.kind}: ${place.label}` : (kind?.label ?? place.kind);
  const parts = [`${name} at ${(place.cum_dist_m / 1000).toFixed(1)} km`];
  if (place.eta) parts.push(`about ${place.eta.slice(11, 16)}`);
  if (place.offset_m && place.offset_m >= 20) parts.push(`${Math.round(place.offset_m)} m off the route`);
  if (place.detail) parts.push(place.detail);
  return parts.join(" · ");
}

export type Overlay = "sun" | "hostility";

/** Nobody measured it. A grey of its own, so it cannot be read as the low end of a ramp. */
export const UNKNOWN_COLOUR = "#5a6672";

/** One hue, dark to bright: more traffic stress stands further off the dark ground. */
export const HOSTILITY_STEPS = [
  { value: 1, colour: "#564a9c", label: "LTS 1" },
  { value: 2, colour: "#7c6ccc", label: "2" },
  { value: 3, colour: "#a697f2", label: "3" },
  { value: 4, colour: "#e4dcff", label: "4" },
];

/** Share of the segment in the sun, in quarters. */
export const SUN_STEPS = [
  { value: 0.25, colour: "#5c4a12", label: "shade" },
  { value: 0.5, colour: "#91731a", label: "" },
  { value: 0.75, colour: "#c79d22", label: "" },
  { value: 1, colour: "#ffd24a", label: "full sun" },
];

export function hostilityColour(lts: number | null): string {
  return HOSTILITY_STEPS.find((step) => step.value === lts)?.colour ?? UNKNOWN_COLOUR;
}

export function sunColour(shaded: number | null): string {
  if (shaded === null) return UNKNOWN_COLOUR;
  return SUN_STEPS.find((step) => 1 - shaded <= step.value)?.colour ?? UNKNOWN_COLOUR;
}

/** One colour per segment for an overlay, or null when the plan measured none of it. */
export function overlayColours(plan: Plan, overlay: Overlay): string[] | null {
  const series =
    overlay === "sun"
      ? samples(plan, "sun_exposure", "shaded_fraction")
      : samples(plan, "segment_hostility", "lts");
  if (series.every((sample) => sample.value === null)) return null;
  return series.map(({ value }) => (overlay === "sun" ? sunColour(value) : hostilityColour(value)));
}

/** The overlays' own numbers for a segment, for the hover. Empty when neither was measured. */
export function overlayText(plan: Plan, segmentId: string): string {
  const lts = valuesBySegment(plan, "segment_hostility").get(segmentId)?.lts;
  const shaded = valuesBySegment(plan, "sun_exposure").get(segmentId)?.shaded_fraction;
  const parts: string[] = [];
  if (typeof lts === "number") parts.push(`traffic stress LTS ${lts}`);
  if (typeof shaded === "number") parts.push(`${Math.round((1 - shaded) * 100)}% in the sun`);
  return parts.join(" · ");
}
