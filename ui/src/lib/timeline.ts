/**
 * The timeline's series, read off a plan (scope 10.3): ETA, temperature and WBGT, shade,
 * service gaps and daylight, all aligned by distance.
 *
 * Every function here reads what a scorer measured and computes no measurement of its own.
 * A value a scorer left out or wrote as `null` stays `null`, and the paths below break on it:
 * a line drawn across an unmeasured stretch claims a reading nobody took (`elevationRuns`
 * makes the same argument for heights).
 */
import type { Plan, RoutePoint } from "../api";
import { segmentRange } from "./plan";

/** One segment's value of one measurement. */
export interface Sample {
  startM: number;
  endM: number;
  value: number | null;
}

type Values = Record<string, unknown>;

/** One scorer's measurements by segment id. The route summary is under `route`. */
export function valuesBySegment(plan: Plan, scorer: string): Map<string, Values> {
  const result = plan.results.find((each) => each.name === scorer);
  return new Map((result?.measurements ?? []).map((m) => [m.segment_id, m.values]));
}

function number(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** `key` along the route, one sample per segment, in route order. */
export function samples(plan: Plan, scorer: string, key: string): Sample[] {
  const values = valuesBySegment(plan, scorer);
  return plan.segments.map((segment) => ({
    ...segmentRange(segment),
    value: number(values.get(segment.id)?.[key]),
  }));
}

export function measured(series: Sample[]): boolean {
  return series.some((sample) => sample.value !== null);
}

/**
 * Whether a scorer answered for `key` on any segment, `null` included.
 *
 * `resupply_schedule` writes `minutes_to_open_water: null` for "no open water ahead of here",
 * which is an answer and the worst one there is, so a null there is not a missing reading.
 */
export function answered(plan: Plan, scorer: string, key: string): boolean {
  const values = valuesBySegment(plan, scorer);
  return plan.segments.some((segment) => key in (values.get(segment.id) ?? {}));
}

/** Air temperature: the one the heat scorer used, or the microclimate row it came from. */
export function temperature(plan: Plan): Sample[] {
  const used = samples(plan, "heat_stress", "temp_c");
  return measured(used) ? used : samples(plan, "microclimate", "temp_c");
}

/** A number from a scorer's route summary, or null. */
export function summaryValue(plan: Plan, scorer: string, key: string): number | null {
  return number(valuesBySegment(plan, scorer).get("route")?.[key]);
}

/** The least and greatest measured values across several series, or null with none. */
export function extent(...series: Sample[][]): [number, number] | null {
  const values = series.flat().flatMap((sample) => (sample.value === null ? [] : [sample.value]));
  if (values.length === 0) return null;
  return [Math.min(...values), Math.max(...values)];
}

type Scale = (value: number) => number;

/** An SVG path through segment midpoints, lifted wherever a value is missing. */
export function linePath(series: Sample[], x: Scale, y: Scale): string {
  let path = "";
  let down = false;
  for (const { startM, endM, value } of series) {
    if (value === null) {
      down = false;
      continue;
    }
    // A lone measured segment between two gaps still has a length, so it is drawn as one.
    path += down
      ? `L${x((startM + endM) / 2).toFixed(1)},${y(value).toFixed(1)}`
      : `M${x(startM).toFixed(1)},${y(value).toFixed(1)}L${x((startM + endM) / 2).toFixed(1)},${y(value).toFixed(1)}`;
    down = true;
  }
  return path;
}

/** Bars from `base`, one per measured segment: the shape of a share that holds along it. */
export function stepPath(series: Sample[], x: Scale, y: Scale, base: number): string {
  return series
    .filter((sample) => sample.value !== null)
    .map(
      ({ startM, endM, value }) =>
        `M${x(startM).toFixed(1)},${base}V${y(value as number).toFixed(1)}H${x(endM).toFixed(1)}V${base}Z`,
    )
    .join("");
}

export type Light = "day" | "twilight" | "dark, lit" | "dark, unlit" | "dark, lighting unknown";

export interface LightRun {
  startM: number;
  endM: number;
  light: Light | null;
}

function lightOf(values: Values | undefined): Light | null {
  const dark = number(values?.dark_fraction);
  const sun = number(values?.sun_elevation_deg);
  if (dark === null && sun === null) return null;
  // `lighting` puts dark at civil twilight, six degrees down, so a sun below the horizon
  // with no dark share is the light between the two.
  if ((dark ?? 0) >= 0.5) {
    if (values?.lit === true) return "dark, lit";
    if (values?.lit === false) return "dark, unlit";
    return "dark, lighting unknown";
  }
  return sun !== null && sun < 0 ? "twilight" : "day";
}

/** Daylight along the route, neighbouring segments in the same light joined. */
export function lightRuns(plan: Plan): LightRun[] {
  const values = valuesBySegment(plan, "lighting");
  const runs: LightRun[] = [];
  for (const segment of plan.segments) {
    const { startM, endM } = segmentRange(segment);
    const light = lightOf(values.get(segment.id));
    const last = runs[runs.length - 1];
    if (last && last.light === light) last.endM = endM;
    else runs.push({ startM, endM, light });
  }
  return runs;
}

/**
 * An ETA as minutes, for arithmetic only.
 *
 * The plan's ETAs are local wall-clock times with no offset, so they are read as though they
 * were UTC: handing them to `new Date` bare would shift them by the *browser's* offset and
 * across its daylight-saving change, neither of which the route has anything to do with.
 */
function minutes(eta: string): number {
  return Date.parse(`${eta.slice(0, 19)}Z`) / 60_000;
}

export function clock(eta: string): string {
  return eta.slice(11, 16);
}

function nearestIndex(points: RoutePoint[], metres: number): number {
  let low = 0;
  let high = points.length - 1;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (points[middle].cum_dist_m < metres) low = middle + 1;
    else high = middle;
  }
  if (low > 0 && metres - points[low - 1].cum_dist_m < points[low].cum_dist_m - metres) low -= 1;
  return low;
}

/** Arrival at a distance, from the nearest sampled point; null for a plan with no ETAs. */
export function etaAt(plan: Plan, metres: number): string | null {
  if (plan.etas.length !== plan.route.points.length || plan.etas.length === 0) return null;
  return plan.etas[nearestIndex(plan.route.points, metres)];
}

const TICK_STEPS = [5, 10, 15, 30, 60, 120, 180, 240, 360, 720];

/** Clock times along the route at a round step, at most `most` of them. */
export function etaTicks(plan: Plan, most = 7): { atM: number; label: string }[] {
  const points = plan.route.points;
  if (plan.etas.length !== points.length || points.length < 2) return [];
  const first = minutes(plan.etas[0]);
  const last = minutes(plan.etas[plan.etas.length - 1]);
  const step = TICK_STEPS.find((each) => (last - first) / each <= most) ?? 1440;
  const ticks: { atM: number; label: string }[] = [];
  let index = 0;
  for (let at = Math.ceil(first / step) * step; at <= last; at += step) {
    while (index < points.length - 1 && minutes(plan.etas[index]) < at) index += 1;
    ticks.push({
      atM: points[index].cum_dist_m,
      label: new Date(at * 60_000).toISOString().slice(11, 16),
    });
  }
  return ticks;
}

export interface Reading {
  label: string;
  value: string;
}

/** Everything the strip knows at one distance. An unmeasured value is said, not skipped. */
export function readingsAt(plan: Plan, metres: number): Reading[] {
  const segment =
    plan.segments.find((each) => metres < segmentRange(each).endM) ??
    plan.segments[plan.segments.length - 1];
  const of = (scorer: string, key: string) =>
    segment ? number(valuesBySegment(plan, scorer).get(segment.id)?.[key]) : null;
  const say = (value: number | null, digits: number, suffix: string) =>
    value === null ? "not measured" : `${value.toFixed(digits)}${suffix}`;
  const ahead = (key: string) => {
    if (!answered(plan, "resupply_schedule", key)) return "not measured";
    const value = of("resupply_schedule", key);
    return value === null ? "none ahead" : `${value.toFixed(0)} min on`;
  };

  const eta = etaAt(plan, metres);
  const point = plan.route.points[nearestIndex(plan.route.points, metres)];
  const shade = of("sun_exposure", "shaded_fraction");
  const light = segment ? lightOf(valuesBySegment(plan, "lighting").get(segment.id)) : null;
  return [
    { label: "ETA", value: eta === null ? "not measured" : clock(eta) },
    { label: "Elevation", value: say(point?.ele_m ?? null, 0, " m") },
    { label: "Temperature", value: say(of("heat_stress", "temp_c") ?? of("microclimate", "temp_c"), 0, " °C") },
    { label: "WBGT", value: say(of("heat_stress", "wbgt_c"), 1, " °C") },
    { label: "Shade", value: shade === null ? "not measured" : `${Math.round(shade * 100)}%` },
    { label: "Next water", value: ahead("minutes_to_open_water") },
    { label: "Next toilet", value: ahead("minutes_to_open_toilet") },
    { label: "Light", value: light ?? "not measured" },
  ];
}

/** Even marks for an axis in metres, the last one inside the route. */
export function distanceTicks(totalM: number, most = 8): number[] {
  const step =
    [250, 500, 1000, 2000, 5000, 10_000, 20_000].find((each) => totalM / each <= most) ?? 50_000;
  const ticks: number[] = [];
  for (let at = 0; at <= totalM; at += step) ticks.push(at);
  return ticks;
}

/** Distances for the table under the strip: every kilometre, or coarser on a long route. */
export function tableMarks(totalM: number, most = 60): number[] {
  const step = [1000, 2000, 5000, 10000].find((each) => totalM / each <= most) ?? 20000;
  const marks: number[] = [];
  for (let at = 0; at < totalM; at += step) marks.push(at);
  return [...marks, totalM];
}
