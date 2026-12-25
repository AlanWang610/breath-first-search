/**
 * `start_time_optimizer`'s table, for the slider (scope 7.7, 10.3).
 *
 * The scorer measured every row when the plan was scored, so moving the slider asks nobody
 * anything. It never ranks them and neither does this: "coolest" and "shadiest" routinely
 * disagree, and which one matters is the runner's to say.
 */
import type { Plan } from "../api";
import { clock, valuesBySegment } from "./timeline";

export interface StartRow {
  start: string;
  finish: string;
  peakWbgtC: number | null;
  sunlitFraction: number | null;
  darkMinutes: number | null;
  waterOpen: number | null;
  finishServed: boolean | null;
}

const PREFIX = "start@";

export function startRows(plan: Plan): StartRow[] {
  const num = (value: unknown) => (typeof value === "number" ? value : null);
  return [...valuesBySegment(plan, "start_time_optimizer")]
    .filter(([id]) => id.startsWith(PREFIX))
    .map(([id, values]) => ({
      start: id.slice(PREFIX.length),
      finish: String(values.finish ?? ""),
      peakWbgtC: num(values.peak_wbgt_c),
      sunlitFraction: num(values.sunlit_fraction),
      darkMinutes: num(values.dark_minutes),
      waterOpen: num(values.water_open),
      finishServed: typeof values.finish_served === "boolean" ? values.finish_served : null,
    }));
}

/** The row for the hour the plan was scored at, or the nearest one before it. */
export function currentRow(plan: Plan, rows: StartRow[]): number {
  if (plan.etas.length === 0 || rows.length === 0) return 0;
  const now = clock(plan.etas[0]);
  // Asked for first: the rows of a window past midnight run 22:00, 23:00, 00:00, which no
  // comparison of clock times puts in order.
  const exact = rows.findIndex((row) => row.start === now);
  if (exact !== -1) return exact;
  const later = rows.findIndex((row) => row.start > now);
  return later === -1 ? rows.length - 1 : Math.max(0, later - 1);
}

/** Why there is nothing to slide through, in the scorer's own words when it gave any. */
export function noSweepReason(plan: Plan): string {
  const result = plan.results.find((each) => each.name === "start_time_optimizer");
  const reason = result?.coverage?.find((entry) => !entry.checked && entry.reason)?.reason;
  return reason ?? "this plan carries no start-time sweep";
}

export function winner(plan: Plan, axis: "coolest_start" | "shadiest_start"): string | null {
  const value = valuesBySegment(plan, "start_time_optimizer").get("route")?.[axis];
  return typeof value === "string" ? value : null;
}

/** The five outcomes scope 7.7 names, each said even when it was not measured. */
export function outcomes(row: StartRow): { label: string; value: string }[] {
  const say = (value: number | null, text: (value: number) => string) =>
    value === null ? "not measured" : text(value);
  return [
    { label: "Peak WBGT", value: say(row.peakWbgtC, (v) => `${v.toFixed(1)} °C`) },
    { label: "In the sun", value: say(row.sunlitFraction, (v) => `${Math.round(v * 100)}%`) },
    { label: "In the dark", value: say(row.darkMinutes, (v) => `${Math.round(v)} min`) },
    { label: "Water and food open", value: say(row.waterOpen, (v) => String(v)) },
    {
      label: "Transit at the finish",
      value: row.finishServed === null ? "not measured" : row.finishServed ? "running" : "none",
    },
  ];
}
