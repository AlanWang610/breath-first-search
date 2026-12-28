/**
 * The API client, and the types it returns (scope 10.3).
 *
 * These types are hand-written against the plan schema rather than generated from
 * `/openapi.json`, and they are deliberately **partial**: a field the UI does not draw is
 * not declared here. That is not laziness, it is the one thing that keeps this file from
 * becoming a second schema — the API's contract is `Plan` as pydantic dumps it, and a
 * complete TypeScript mirror would drift the first time a scorer added a key.
 *
 * Three fields below carry `| null` where a lazier client would use a number, and every one
 * of them is a place the backend deliberately reports "nobody measured" rather than a
 * plausible default. Rendering `null` as `0` in a chart would undo the work `core/` does to
 * keep unknown and absent apart (scope 3.6), so `null` is threaded all the way to the
 * label.
 */
import type { AnswerBody } from "./lib/review";
import type { MetricRow, VerdictBody } from "./lib/verdict";
import { refusalText } from "./lib/request";

export interface Health {
  ok: boolean;
  version: string;
  fixtures: string;
  fixtures_present: boolean;
  router: string | null;
  offline: boolean;
}

export interface RoutePoint {
  lat: number;
  lon: number;
  ele_m: number | null;
  cum_dist_m: number;
}

/**
 * Arbitration tiers and flag kinds, **as numbers, because that is what the wire carries**.
 *
 * `core.models.measurement.Tier` and `FlagKind` are `IntEnum`, so pydantic dumps `0`, `1`,
 * `2` and not `"safety"`, `"physiological"`, `"comfort"`. This file declared them as
 * strings from M7 until M15 and every consumer compared against one: `tierColour("safety")`
 * against a `0`, `worst.kind === "hard"` against a `1`. Both are false for every flag any
 * server has ever sent.
 *
 * That is the `TradeOff.options` bug again, in the same file, for the same reason — these
 * types are hand-written and `tsc` checks them against each other rather than against the
 * schema. `plan.test.ts` did not catch it because it builds its own flags from these very
 * types, so it was checking the mistake against itself, which is the failure mode the
 * `TradeOff` docstring below names. What caught it was M15's first hover test reading the
 * popup out of a real plan and finding `hazards 0 (2)` where prose should have been.
 *
 * The names are constants rather than a union of literals so that a tier this file has not
 * met is still a number the UI can carry and decline to colour, which is the behaviour
 * `tierColour` has always documented.
 */
export const TIER = { SAFETY: 0, PHYSIOLOGICAL: 1, COMFORT: 2 } as const;
export const FLAG_KIND = { SOFT: 0, HARD: 1 } as const;

export interface Flag {
  scorer: string;
  segment_id: string;
  /** `FLAG_KIND.SOFT` or `FLAG_KIND.HARD`. */
  kind: number;
  /** A `TIER` value. Lower is more important — scope 8.4's ordering, not a score. */
  tier: number;
  severity: number;
  reason_code: string;
  detail?: string | null;
  /** The start it was found for, where this plan's own could not look at it again (ADR 0092). */
  measured_for?: string | null;
}

export interface Segment {
  id: string;
  index: number;
  start_idx: number;
  end_idx: number;
  cum_start_m: number;
  length_m: number;
  way_id: number | null;
}

export interface CoverageEntry {
  source: string;
  kind: string;
  checked: boolean;
  reason?: string | null;
  jurisdiction?: string | null;
  /** Which of a park manager's parks the line enters, the one it ends in first. */
  parks?: string[];
  /** And those it only passes. */
  beside?: string[];
  tier?: number | null;
  /** When the answer was given, in words, where the plan was made offline. */
  given?: string | null;
}

export interface Metrics {
  length_m: number;
  fraction_lts3_plus: number | null;
  lts4_count: number | null;
  shortest_legal_m: number | null;
  detour_ratio: number | null;
  reasons: string[];
}

/**
 * A same-tier conflict the loop refused to resolve (scope 8.4, ADR 0019).
 *
 * `option_a` / `option_b`, which is what `core/models/plan.py` has always dumped. This
 * declared `options: string[]` from M7 until M12 and nothing noticed, because these types
 * are hand-written and `tsc` checks them against each other rather than against the schema
 * — so `trade.options.map(...)` type-checked and threw `Cannot read properties of
 * undefined` the moment a plan with a trade-off was opened, taking the panel and every
 * sibling down with it. Vitest is what would have caught it, and M12.8 is why there is any.
 */
/**
 * A close call the loop settled itself (ADR 0067): what it kept, and the line comparing the
 * two. `chosen` is null on a plan stored before the planner stopped asking.
 */
export interface TradeOff {
  segment_id: string;
  option_a: string;
  option_b: string;
  comparison: string;
  chosen?: string | null;
}

export interface ScorerResult {
  name: string;
  flags: Flag[];
  /** Per segment, plus one `route` row and - for the sweep - one `start@HH:MM` row an hour. */
  measurements?: { segment_id: string; values: Record<string, unknown> }[];
  coverage?: CoverageEntry[];
  /** The start all of it was measured for, and why it was not measured again, if it was not. */
  carried_from?: string | null;
  not_renewed?: string | null;
}

/** `core.models.waypoint.PlanWaypoint`. `position` is the place, `cum_dist_m` where you pass it. */
export interface PlanWaypoint {
  position: { lat: number; lon: number };
  kind: string;
  label: string;
  cum_dist_m: number;
  scorer: string;
  offset_m?: number | null;
  eta?: string | null;
  detail?: string | null;
}

/** `core.models.plan.Alternative.left_for`. */
export type LeftFor = "check" | "remarks" | "distance" | "longer";

/** One round's stretch and the lines it passed over; `start_m` is null once the ground moved. */
export interface Attempt {
  round: number;
  segment_id: string;
  start_m: number | null;
  end_m: number | null;
  options: {
    option: string;
    points: [number, number][];
    length_delta_m: number;
    score_deltas: { scorer: string; tier: number; hard: number; soft: number; severity: number; turns?: number }[];
    /** Metres under a hard flag more (or less) than on the line kept, where no count says it. Not
     *  on older plans. */
    hard_ground_delta_m?: number;
    /** Why it was left for a way that was taken, where the scores do not say. */
    left_for?: LeftFor | null;
    /** `target`: it takes the run off the distance asked for, and was never scored. */
    aside?: "length" | "target" | null;
    /** What an edit made of it: the line runs it now, or is not the one it was scored against. */
    since?: "taken" | "earlier";
    /** What it goes against of what was asked since, such as an area to avoid. */
    against?: string;
  }[];
}

/** `core.plan.alternatives.StretchAlternatives`: every delta is the option minus the line. */
export interface FoundAlternatives {
  start_m: number;
  end_m: number;
  options: {
    option: string;
    start_m: number;
    end_m: number;
    points: [number, number][];
    length_delta_m: number;
    tiers: { tier: number; hard: number; severity: number }[];
    hard_ground_delta_m?: number;
    changes: string[];
    better: boolean;
    without?: string[];
    /** What taking it would undo of what was asked: a point it no longer goes by. */
    against?: string | null;
  }[];
  notes: string[];
}

export interface Plan {
  id: string;
  status: string;
  route: { id: string; points: RoutePoint[]; length_m?: number };
  segments: Segment[];
  results: ScorerResult[];
  etas: string[];
  residual_flags: Flag[];
  trade_offs: TradeOff[];
  warnings: string[];
  pacing_caveats: string[];
  coverage: { entries: CoverageEntry[] };
  metrics: Partial<Metrics>;
  elevation: { gain_m: number; loss_m: number; has_elevation: boolean } | null;
  profile: Record<
    string,
    {
      value: unknown;
      provenance: string;
      weight: number;
      /** What remarks after runs say about it (ADR 0095). The value is not changed by them. */
      inferred_from?: { part: string | null; runs: number; counts: boolean; text: string }[];
    }
  >;
  /** Places the scorers found, merged by the pipeline. Absent on a plan from before M10. */
  waypoints?: PlanWaypoint[];
  /** What each round of the loop tried. Absent on a plan stored before it was recorded. */
  attempts?: Attempt[];
  /** Only what the page asks of a check: whether the line is off what is to be avoided. */
  verify?: { results: { name: string; status: string }[] } | null;
  /** Only the part of `Manifest` the page reads. Optional: a plan's JSON is hand-typed here. */
  manifest?: {
    drawn_with?: DrawnWith | null;
    /** Notes on how the plan was made. What a runner must know is in `warnings` (ADR 0117). */
    degradation?: string[];
  };
  /**
   * Only the part of `PlanRequest` the page reads: whether there is anything to re-route
   * between. A repaired plan has neither end - its line is the runner's own, and is repaired.
   */
  request?: {
    date?: string;
    start?: { lat: number; lon: number } | null;
    end?: { lat: number; lon: number } | null;
    loop?: boolean;
    start_window?: { earliest: string; latest: string } | null;
    /** Local times with no zone, on the day they are about. */
    time_constraints?: {
      arrive_by?: string | null;
      earliest_start?: string | null;
      /** ISO 8601, as `PT5H45M`. */
      total_budget?: string | null;
    };
    /** What the person asked for on the map, drawn back on it until the line obeys it. */
    via?: { lat: number; lon: number }[];
    avoid_polygons?: { type: "Feature"; geometry: unknown }[];
    locked?: { start_m: number; end_m: number; reason?: string | null; source?: string }[];
  };
}

/**
 * `core.routing.custom_model.DrawnWith`: the vector a plan's lines were drawn with, and why
 * (ADR 0021, 0051). `text` is composed once on the server so no surface words it apart.
 */
export interface DrawnWith {
  params: Record<string, number>;
  source: "neutral" | "fitted" | "asked-neutral" | "avoid-high-stress";
  text: string;
}

export interface PlanSummary {
  plan_id: string;
  id: string | null;
  date: string | null;
  length_m: number | null;
  status: string | null;
  trade_offs: number;
}

export interface JobView {
  job_id: string;
  status: string;
  events: { kind: string; message: string; at: string }[];
  plan_id: string | null;
}

/**
 * The raster source drawn under the route (ADR 0023), or why there is none.
 *
 * `provider: null` is a normal answer — tiles switched off, or a misconfigured custom
 * provider — and the map draws the route on a blank ground either way.
 */
export interface Basemap {
  provider: string | null;
  reason?: string;
  kind?: "imagery" | "map";
  tiles?: string[];
  tile_size?: number;
  maxzoom?: number;
  attribution?: string;
  licence?: string;
}

/**
 * One region of `region-status` (scope 10.3): what loaded, how fine, and who can be asked.
 *
 * `built: false` says nobody built it on this machine, and then every list is empty.
 */
export interface Region {
  name: string;
  built: boolean;
  updated_at: string | null;
  steps: Record<string, boolean>;
  details: { name: string; status: string; detail: string; at: string | null }[];
  layers: {
    name: string;
    loaded: boolean;
    rows: number | null;
    vintage: string | null;
    resolution: string | null;
    note: string | null;
  }[];
  adapters: {
    kind: string;
    covered: number;
    of: number;
    by_tier: Record<string, number>;
    key_missing: number;
  }[];
  router: string | null;
  router_answers: boolean | null;
  notes: string[];
  /** Asked when the page was opened, and not what the build found on its day. */
  now: {
    asked_on: string;
    sources: { source: string; state: string; text: string }[];
    graph: string;
    graph_detail: string;
    warnings: string[];
    behind: boolean;
    renew: string | null;
  } | null;
  /** Why nobody could say, when `now` is null. */
  now_unknown: string | null;
}

/** One preference as a form: `core.preferences.describe`, which is where the words live. */
export interface AxisPart {
  /** The part of a compound value this edits, or `null` for a plain one. */
  part: string | null;
  label: string;
  control: "number" | "choice" | "toggle";
  unit: string | null;
  low: number | null;
  high: number | null;
  step: number | null;
  choices: string[];
}

/** How much an entry counts, for one whose weight something reads (ADR 0132). */
export interface AxisWeight extends AxisPart {
  /** What a value named with no weight gets, where nobody has stated one. */
  starts: number | null;
  /** Values of the entry that nothing weighs. */
  not_for: string[];
}

export interface Axis {
  key: string;
  label: string;
  help: string;
  parts: AxisPart[];
  /** `null` for an entry that takes none. */
  weight: AxisWeight | null;
}

export interface AxisTable {
  axes: Axis[];
  /** The limits no preference can loosen (scope 6.3). Text, because there is nothing to edit. */
  floors: { name: string; text: string }[];
}

export type Profile = Plan["profile"];

/** What can be said after a run of a plan, and what was (ADR 0095). */
export interface FeedbackView {
  topics: { key: string; label: string; ways: { way: string; text: string }[] }[];
  said: string[];
  /** The plan's day, or `null` while it is still to come. */
  ran_on: string | null;
  /** Remarks that could not be read, and where they were put. */
  unread: string[];
}

export interface FeedbackBody {
  said: { topic: string; way: string; km?: string; temp_c?: number }[];
  took?: string;
  recording?: { name: string; data: string };
  ran_on?: string;
  words?: string;
  note?: string;
  note_km?: number;
}

export interface FeedbackAnswer {
  said: string[];
  /** What is inferred now, in the sheet's own lines, and what does not count and why. */
  changes: string[];
  unmoved: string[];
  note: string | null;
  /** The runner's words read into one change to state, saved only by a Save of its own. */
  proposal: {
    key: string;
    value: unknown;
    weight: number | null;
    because: string;
    was: string;
    now: string;
  } | null;
  /** Why the words became no proposal. */
  words: string | null;
  profile: Profile;
}

export interface PlanVersion {
  number: number;
  current: boolean;
  written_at: string;
  date: string | null;
  /** The clock at the start line, "HH:MM". */
  start: string | null;
  length_m: number | null;
  hard: number;
  soft: number;
  /** Segments nobody could place: not flagged, and not clear either. */
  unverified: number;
  readable: boolean;
}

export interface PlanDiff {
  a: number;
  b: number;
  lines: string[];
  length_delta_m: number;
  shared_fraction: number;
  /** One run, and not only the same streets: a lap more or a loop turned round is not. */
  same_line: boolean;
  /** Whether the ground both run is run in one order. */
  order: "same" | "other way" | "mixed";
  spans: {
    start_m: number;
    end_m: number;
    b_start_m: number;
    b_end_m: number;
    length_delta_m: number;
    scores: string[];
  }[];
  /** What differs on the ground both run. With the places it makes the whole. */
  elsewhere?: string[];
  scorers: string[];
}

export interface Attribution {
  sources: { text: string; share_alike: boolean }[];
  credits: string[];
  unrecorded: string[];
  snapshot: Record<string, unknown>;
}

/**
 * One change the planner offers to make, as `agent.chat.Proposal` dumps it.
 *
 * Sent back whole when its button is pressed, so what was described is what is done. Only
 * the fields the pane reads are named; the rest travel untouched.
 */
export interface Proposal {
  operation:
    | "lock"
    | "unlock"
    | "choose"
    | "avoid"
    | "via"
    | "reroute"
    | "refresh"
    | "preference";
  summary: string;
  key: string | null;
  value: unknown;
  weight: number | null;
  [field: string]: unknown;
}

export interface Reply {
  text: string;
  proposals: Proposal[];
  /** Read by rule, by the configured model, or not read at all. */
  read_by: "exact" | "model" | "none";
}

export interface ChatStatus {
  model: boolean;
  note: string | null;
  help: string;
}

export const EXPORT_FORMATS = ["html", "md", "gpx", "fit", "tcx"] as const;
export type ExportFormat = (typeof EXPORT_FORMATS)[number];

/**
 * What a verdict's bounds can name and this plan's value for each (ADR 0048).
 *
 * `value: null` is a metric this plan has no number for, and the panel offers no bound on
 * it: the server would refuse one, because a bound that can never be checked is the silent
 * bound ADR 0022 exists to prevent.
 */
export interface Measured {
  metrics: MetricRow[];
  residual_flags: number | null;
  goldens: string[];
  /** Who the server records verdicts under, or `null` when it was started without one. */
  labeler: string | null;
  /** Verdicts on these exact bytes: an edit makes it a plan nobody has judged. */
  judged: { id: string; would_run: string; labelled_at: string; via: string; golden: string | null }[];
}

export interface VerdictReceipt {
  id: string;
  subject: string;
  would_run: string;
  golden: string | null;
  labeler: string;
  /** Whether `longrun label publish` can take it into `tests/eval` — only with a golden. */
  publishable: boolean;
}

/**
 * One line of a pair as the Review page may see it (ADR 0049): where it goes, how long it
 * is, and where it leaves the other. Never which vector drew it.
 */
export interface ReviewLine {
  /** (lat, lon) pairs — the ledger's order, not GeoJSON's. */
  points: [number, number][];
  length_m: number;
  diverges: [number, number][][];
}

export interface LineShares {
  lts3_plus: number;
  unpaved: number;
  path: number;
}

export interface ReviewTask {
  id: string;
  region: string | null;
  /** A question asked before, with A and B swapped. The page does not say which. */
  probe: boolean;
  a: ReviewLine;
  b: ReviewLine;
  answer: {
    prefer: "a" | "b" | "none" | "cant";
    strength: "slight" | "clear" | null;
    reason: string | null;
    labelled_at: string;
    via: string;
  } | null;
  /** `null` until answered: the numbers come after the choice, never before it. */
  shares: { a: LineShares; b: LineShares } | null;
}

export interface LabelQueue {
  pending: number;
  answered: number;
  next: string | null;
  labeler: string | null;
  counts: { a: number; b: number; none: number; cant: number };
  probes: { agree: number; total: number };
}

async function answered(path: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(path, {
    headers: { "content-type": "application/json" },
    ...init,
  });
  if (!response.ok) {
    // The API puts a sentence in `detail` for every refusal it makes on purpose — an
    // answer that was not on offer, a job that is not waiting. Surfacing that instead of
    // "Request failed" is the difference between a UI that explains and one that shrugs.
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      detail = refusalText(body?.detail) ?? detail;
    } catch {
      /* a non-JSON error body is still an error; keep the status line */
    }
    throw new Error(detail);
  }
  return response;
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  return (await (await answered(path, init)).json()) as T;
}

/** A file the server made, its name, and what it could not put in the file. */
async function file(path: string): Promise<{ name: string; blob: Blob; notes: string[] }> {
  const response = await answered(path);
  const named = /filename="([^"]+)"/.exec(response.headers.get("content-disposition") ?? "");
  return {
    name: named?.[1] ?? "plan",
    blob: await response.blob(),
    notes: notesOf(response),
  };
}

function notesOf(response: Response): string[] {
  const notes = response.headers.get("x-longrun-notes");
  return notes ? (JSON.parse(notes) as string[]) : [];
}

export const api = {
  health: () => call<Health>("/api/health"),
  profile: () => call<Profile>("/api/profile"),
  axes: () => call<AxisTable>("/api/profile/axes"),
  /** Save one preference as `stated`. The server refuses one that would loosen a floor, and
   *  notes one that a floor the runner raised is stricter than. */
  state: async (
    key: string,
    value: unknown,
    weight?: number | null,
  ): Promise<{ profile: Profile; notes: string[] }> => {
    const response = await answered(`/api/profile/${encodeURIComponent(key)}`, {
      method: "PUT",
      body: JSON.stringify({ value, weight: weight ?? null }),
    });
    return { profile: (await response.json()) as Profile, notes: notesOf(response) };
  },
  /** Take back what remarks after runs inferred, for one entry or for all. */
  undoInferred: (key?: string) =>
    call<{ undone: string[]; profile: Profile }>(
      `/api/profile/inferred${key ? `?what=${encodeURIComponent(key)}` : ""}`,
      { method: "DELETE" },
    ),
  feedback: {
    read: (id: string) => call<FeedbackView>(`/api/plans/${encodeURIComponent(id)}/feedback`),
    give: (id: string, body: FeedbackBody) =>
      call<FeedbackAnswer>(`/api/plans/${encodeURIComponent(id)}/feedback`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    forget: (id: string) =>
      call<{ deleted: number; profile: Profile }>(
        `/api/plans/${encodeURIComponent(id)}/feedback`,
        { method: "DELETE" },
      ),
  },
  plans: () => call<PlanSummary[]>("/api/plans"),
  plan: (id: string) => call<Plan>(`/api/plans/${encodeURIComponent(id)}`),
  regions: () => call<Region[]>("/api/regions"),
  basemap: () => call<Basemap>("/api/basemap"),
  jobs: () => call<{ job_id: string; status: string }[]>("/api/jobs"),
  job: (id: string) => call<JobView>(`/api/jobs/${encodeURIComponent(id)}`),
  submit: (body: unknown) =>
    call<JobView>("/api/plans", { method: "POST", body: JSON.stringify(body) }),
  /** The HTML sheet of the plan as it stands, for reading before judging it. */
  sheetUrl: (id: string) => `/api/plans/${encodeURIComponent(id)}/sheet`,
  versions: (id: string) =>
    call<PlanVersion[]>(`/api/plans/${encodeURIComponent(id)}/versions`),
  diff: (id: string, sides: { a?: number; b?: number; other?: string }) => {
    const query = new URLSearchParams();
    for (const [name, value] of Object.entries(sides)) {
      if (value !== undefined) query.set(name, String(value));
    }
    return call<PlanDiff>(`/api/plans/${encodeURIComponent(id)}/diff?${query}`);
  },
  /** `split` is a FIT or TCX in as many files as keep every turn, in one ZIP. */
  exported: (id: string, format: ExportFormat, split = false) =>
    file(`/api/plans/${encodeURIComponent(id)}/export/${format}${split ? "?parts=auto" : ""}`),
  attribution: (id: string) =>
    call<Attribution>(`/api/plans/${encodeURIComponent(id)}/attribution`),
  chat: {
    status: () => call<ChatStatus>("/api/chat"),
    /** Reads a message and answers it. Changes nothing: see `act` and `state`. */
    say: (
      id: string,
      body: {
        text: string;
        selection: { start_m: number; end_m: number } | null;
        history: { who: "runner" | "planner"; text: string }[];
      },
    ) =>
      call<Reply>(`/api/plans/${encodeURIComponent(id)}/messages`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    act: (id: string, proposal: Proposal) => write(id, "actions", proposal),
  },
  measured: (id: string) => call<Measured>(`/api/plans/${encodeURIComponent(id)}/measured`),
  /**
   * A person's verdict. Not a job: it changes no plan, and its refusal — every sentence
   * `check_verdict` has about it, one per line — belongs in the answer to the click.
   */
  verdict: (id: string, body: VerdictBody) =>
    call<VerdictReceipt>(`/api/plans/${encodeURIComponent(id)}/verdict`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  /** Preference pairs (ADR 0049): the queue, one question, and an answer to it. */
  labels: {
    queue: () => call<LabelQueue>("/api/labels/queue"),
    task: (id: string) => call<ReviewTask>(`/api/labels/tasks/${encodeURIComponent(id)}`),
    answer: (id: string, body: AnswerBody) =>
      call<ReviewTask>(`/api/labels/tasks/${encodeURIComponent(id)}/answer`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
  },
  /**
   * The gestures (scope 10.3), each one a POST to a plan **id**.
   *
   * No path, ever: `tools/` is file-path-parameterised throughout and the same convention
   * with write semantics over HTTP is a different thing entirely (ADR 0036). So `choose`
   * sends the alternative as points and not as a GPX filename, and there is nothing on
   * this object that names a file.
   *
   * Each returns a `JobView`, because each is a job. A lock is instantaneous and a choose
   * is a full re-score and they poll identically, which is the whole reason they are the
   * same shape.
   */
  edit: {
    lock: (id: string, body: { start_m: number; end_m: number; reason?: string }) =>
      write(id, "lock", body),
    unlock: (id: string, body: { start_m: number; end_m: number; mine?: boolean }) =>
      write(id, "unlock", body),
    via: (id: string, body: { at: string; at_m?: number }) => write(id, "via", body),
    avoid: (id: string, body: { polygon: unknown }) => write(id, "avoid", body),
    choose: (
      id: string,
      body: { start_m: number; end_m: number; alternative: string[]; only?: string[] },
    ) => write(id, "choose", body),
    /** Score the same line for another day, or against the profile as it is saved now. */
    refresh: (
      id: string,
      body: { date: string; start?: string; every?: boolean; saved_profile?: boolean },
    ) => write(id, "refresh", body),
    /** Draw the line again through the stored request - what makes a via and an avoid count. */
    reroute: (id: string, body: { only?: string[] } = {}) => write(id, "reroute", body),
    /** The same for a line the runner brought, which is kept wherever it need not move. */
    repair: (id: string, body: { minutes?: number | string } = {}) => write(id, "repair", body),
    /** The slider's hour, on the plan's own date: only what reads the clock is re-scored. */
    start: (id: string, body: { at: string }) => write(id, "start", body),
  },
  /** Other ways past a stretch. A job, but not an edit: it changes no plan. */
  alternatives: {
    find: (id: string, body: { start_m: number; end_m: number; k?: number }) =>
      write(id, "alternatives", body),
    /** The last ones found, or null with the reason when the line has moved since. */
    read: (id: string) =>
      call<{ found: FoundAlternatives | null; reason: string | null }>(
        `/api/plans/${encodeURIComponent(id)}/alternatives`,
      ),
  },
};

function write(planId: string, gesture: string, body: unknown): Promise<JobView> {
  return call<JobView>(`/api/plans/${encodeURIComponent(planId)}/${gesture}`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

// `flagsBySegment` and `tierColour` moved to `lib/plan.ts` in M12.8, with the rest of the
// functions a headless run can check. This file is the client and the types it returns;
// anything that is a function of a `Plan` and nothing else belongs where the tests are.
