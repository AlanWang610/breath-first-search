/**
 * The plan form's fields as a `POST /api/plans` body (scope 6.1, 6.4).
 *
 * A blank field is left out rather than sent empty, so the server's default stays the
 * server's. Nothing is checked here that the server checks: a window that ends before it
 * begins comes back as its own sentence, and `refusalText` is what makes that readable.
 */
import { planBody, type PlanBody, type VectorChoice } from "./vector";

export interface RequestForm {
  start: string;
  end: string;
  loop: boolean;
  via: string;
  avoidNames: string;
  date: string;
  /** Scope 6.1: a start time or a start window, never both. */
  leave: "at" | "between";
  startTime: string;
  windowFrom: string;
  windowTo: string;
  /** "30", or "28-32". */
  distance: string;
  tolerance: string;
  arriveBy: string;
  earliestStart: string;
  /** "H:MM". */
  totalTime: string;
  /** How long the search for a better line may take. */
  minutes: string;
  /** Preferences for this run and no other, by axis or by `axis.part` (scope 6.1). */
  overrides: Record<string, unknown>;
  vector: VectorChoice;
}

export interface RequestBody extends Partial<PlanBody> {
  loop?: boolean;
  via?: string[];
  avoid_names?: string[];
  start_window?: { earliest: string; latest: string };
  target_km?: number | string;
  tolerance_pct?: number;
  arrive_by?: string;
  earliest_start?: string;
  total_budget?: string;
  minutes?: number | string;
  overrides?: Record<string, unknown>;
}

/** The runner's own date, which in the evening is not the date in UTC. */
export function today(now = new Date()): string {
  const two = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}`;
}

/** When a run starts that was given no hour, as the server has it (`start_or_usual`), and what
 * else on the form has a say in it. */
export function startWithNone(pacing: unknown, form: { arriveBy?: string; earliestStart?: string } = {}): string {
  if (form.arriveBy) return `Empty: one is chosen that gets you there by ${form.arriveBy}.`;
  const usual = (pacing as { habits?: { typical_start?: string | null } } | undefined)?.habits
    ?.typical_start;
  if (form.earliestStart && form.earliestStart > (usual ?? "07:00")) return `Empty: ${form.earliestStart}, your earliest.`;
  return usual ? `Empty: ${usual}, when you usually start.` : "Empty: 07:00.";
}

/** One entry per line: a coordinate has a comma in it, and so do some place names. */
export function lines(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line !== "");
}

/** A box for minutes as the server takes it, or nothing where the box was left empty. */
export function minutesOf(typed: string): { minutes?: number | string } {
  const text = typed.trim();
  if (text === "") return {};
  // What is not a number goes as typed, for the server to refuse by name.
  return { minutes: Number.isFinite(Number(text)) ? Number(text) : text };
}

export function requestBody(form: RequestForm): RequestBody {
  const body: RequestBody = planBody(form);
  if (form.loop) {
    delete body.end;
    body.loop = true;
  }
  const via = lines(form.via);
  if (via.length > 0) body.via = via;
  const avoid = lines(form.avoidNames);
  if (avoid.length > 0) body.avoid_names = avoid;
  if (form.leave === "between") {
    delete body.start_time;
    body.start_window = { earliest: form.windowFrom, latest: form.windowTo };
  }
  const distance = form.distance.trim();
  if (distance !== "") {
    body.target_km = Number.isFinite(Number(distance)) ? Number(distance) : distance;
  }
  if (distance !== "" && form.tolerance.trim() !== "") {
    body.tolerance_pct = Number(form.tolerance);
  }
  if (form.arriveBy) body.arrive_by = form.arriveBy;
  if (form.earliestStart) body.earliest_start = form.earliestStart;
  if (form.totalTime.trim()) body.total_budget = form.totalTime.trim();
  Object.assign(body, minutesOf(form.minutes));
  if (Object.keys(form.overrides).length > 0) body.overrides = form.overrides;
  return body;
}

/**
 * The server's refusal as text.
 *
 * `detail` is a sentence when a handler refused, and a list of `{loc, msg}` when the request
 * did not validate - which is where "start window ends before it begins" arrives. Showing
 * only the first kind reduced the second to "422 Unprocessable Entity".
 */
export function refusalText(detail: unknown): string | null {
  if (typeof detail === "string") return detail;
  if (!Array.isArray(detail)) return null;
  const said = detail.flatMap((each: { loc?: unknown[]; msg?: unknown }) => {
    if (typeof each?.msg !== "string") return [];
    const field = (each.loc ?? []).filter((part) => part !== "body").join(".");
    const message = each.msg.replace(/^Value error, /, "");
    return [field ? `${field}: ${message}` : message];
  });
  return said.length > 0 ? said.join("\n") : null;
}
