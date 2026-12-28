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
  /** What this start finds shut or under high water. Only a sweep in which some start does says so. */
  onArrival?: string | null;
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
      ...("on_arrival" in values
        ? { onArrival: typeof values.on_arrival === "string" ? values.on_arrival : null }
        : {}),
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

const MINUTE = 60_000;
/** Check 9 counts the seconds, so a limit missed by a few of them is missed. */
const minutes = (ms: number) => (ms < MINUTE / 2 ? "less than a minute" : `${Math.round(ms / MINUTE)} min`);
/** A local time with no zone, as a number to take away from another one. */
const moment = (local: string) => Date.parse(`${local.slice(0, 19)}Z`);

/** Minutes in an ISO 8601 duration as the API writes one, or `null` for anything else. */
function minutesIn(duration: string): number | null {
  const parts = /^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?)?$/.exec(duration);
  if (!parts) return null;
  const [d, h, m, s] = parts.slice(1).map((each) => Number(each ?? 0));
  return d! * 1440 + h! * 60 + m! + s! / 60;
}

/**
 * What the runner asked for that a start would break, each in a sentence.
 *
 * `core.plan.constraints.overruns_min` decides it when the start is used, and this says it
 * while the slider is still moving. The day is `edits.scored_at`'s: after midnight in a window
 * that opens in the evening is the day after the plan's. The finish is the scorer's own clock
 * time, on the day the run ends, so a night the clocks change is read as the sheet reads it. The
 * scorer moves the plan's own arrivals to each hour, so every hour takes the time the plan takes.
 */
export function limitsBroken(plan: Plan, row: StartRow): string[] {
  const { arrive_by: by, earliest_start: from, total_budget: budget } = plan.request?.time_constraints ?? {};
  const day = plan.request?.date ?? plan.etas[0]?.slice(0, 10);
  if (!day || plan.etas.length === 0 || (!by && !from && !budget)) return [];
  const window = plan.request?.start_window;
  const nextDay =
    window && window.latest < window.earliest && row.start <= window.latest.slice(0, 5) ? 1440 : 0;
  const start = moment(`${day}T${row.start}:00`) + nextDay * MINUTE;
  const said: string[] = [];
  if (from && start < moment(from)) {
    said.push(`Starts ${Math.round((moment(from) - start) / MINUTE)} min before the earliest start you gave, ${clock(from)}.`);
  }
  const takes = moment(plan.etas[plan.etas.length - 1]) - moment(plan.etas[0]);
  if (by && row.finish) {
    const ends = start + takes;
    const onDay = moment(`${new Date(ends).toISOString().slice(0, 10)}T${row.finish}:00`);
    const shown = [-1440, 0, 1440]
      .map((shift) => onDay + shift * MINUTE)
      .reduce((a, b) => (Math.abs(a - ends) <= Math.abs(b - ends) ? a : b));
    // The row's time is cut to the minute, so it says only whether the clocks changed on the way.
    const HOUR = 60 * MINUTE;
    const late = ends + Math.round((shown - ends) / HOUR) * HOUR - moment(by);
    if (late > 0) said.push(`Finishes ${minutes(late)} after ${clock(by)}, when you have to be done.`);
  }
  const allowed = budget ? minutesIn(budget) : null;
  if (allowed !== null) {
    const over = takes - allowed * MINUTE;
    if (over > 0) said.push(`Takes ${minutes(over)} more than the total time you gave.`);
  }
  return said;
}

/** Why there is nothing to slide through, in the scorer's own words when it gave any. */
export function noSweepReason(plan: Plan): string {
  const result = plan.results.find((each) => each.name === "start_time_optimizer");
  const reason = result?.coverage?.find((entry) => !entry.checked && entry.reason)?.reason;
  return reason ?? "this plan carries no start-time sweep";
}

/** The coolest or the shadiest hour, of those that keep the runner's time limits, as the sheet has it. */
export function winner(plan: Plan, axis: "coolest_start" | "shadiest_start"): string | null {
  const value = valuesBySegment(plan, "start_time_optimizer").get("route")?.[axis];
  if (typeof value !== "string") return null;
  const rows = startRows(plan);
  const broken = (row: StartRow) => limitsBroken(plan, row).length > 0;
  // The scorer names it from every hour it swept: it is never told of a limit.
  if (!rows.some((row) => row.start === value && broken(row))) return value;
  const of = (row: StartRow) => (axis === "coolest_start" ? row.peakWbgtC : row.sunlitFraction);
  const kept = rows.filter((row) => of(row) !== null && !broken(row));
  return kept.length === 0 ? null : kept.reduce((a, b) => (of(b)! < of(a)! ? b : a)).start;
}

/**
 * The five outcomes scope 7.7 names, each said even when it was not measured, and what is shut when
 * the run gets there where any start of the sweep meets something.
 */
export function outcomes(row: StartRow): { label: string; value: string }[] {
  const say = (value: number | null, text: (value: number) => string) =>
    value === null ? "not measured" : text(value);
  return [
    { label: "Peak WBGT", value: say(row.peakWbgtC, (v) => `${v.toFixed(1)} °C`) },
    { label: "In the sun", value: say(row.sunlitFraction, (v) => `${Math.round(v * 100)}%`) },
    { label: "In the dark", value: say(row.darkMinutes, (v) => `${Math.round(v)} min`) },
    { label: "Water, food, toilets not shut", value: say(row.waterOpen, (v) => String(v)) },
    {
      label: "Transit within 2 h of the finish",
      value: row.finishServed === null ? "not measured" : row.finishServed ? "running" : "none",
    },
    ...(row.onArrival === undefined
      ? []
      : [{ label: "Shut when you get there", value: row.onArrival ?? "nothing known of" }]),
  ];
}
