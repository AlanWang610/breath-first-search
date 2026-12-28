/**
 * The stored plan every gesture is driven against, generated at test time and never
 * committed.
 *
 * **Why it is not a fixture.** `.gitignore` says it plainly: "a stored plan is a run of
 * somebody's, not a fixture: the goldens are where a plan this project tests against
 * belongs, and one committed here would be a sixth golden nobody reviewed." A plan checked
 * into `ui/` would be exactly that — a seventh route's worth of expectations that no golden
 * test reads, drifting from the schema the moment a scorer adds a key, and reviewed by
 * nobody because it arrived in a UI milestone.
 *
 * So it is produced the way the golden suite produces one: `longrun repair` over
 * `tests/golden/routes/synthetic-hazards`, with `LONGRUN_OFFLINE=1` and every input pinned
 * in the route directory. `src/longrun/goldens.py` owns that argv and this mirrors it
 * exactly, down to `--target-km` and `--utc-offset`, so a change to how a golden is entered
 * shows up here as a failure rather than as a quiet divergence.
 *
 * **`synthetic-hazards` and not one of the six real routes**, for two reasons: it is 143 KB
 * against 5–15 MB, and it is the one route whose fixtures were written rather than
 * downloaded, so there is no licence question in reading it twice. It produces 19 segments,
 * 17 residual flags across seven scorers and a 3.95 km line — enough flagged ground that a
 * hover has prose to show and a click has a tier colour to land on.
 *
 * **The cassette is copied, never read in place.** `LONGRUN_CACHE_DIR` points at a cache
 * SQLite the server may open read-write, and the golden's `cache.sqlite` is a committed
 * fixture whose bytes are part of six routes' reproducibility. A suite that opened it
 * directly would be one power-cut away from moving a golden expectation, which is the one
 * thing M15 may not do.
 *
 * **One generation, many copies.** Every gesture writes to `plans/` on disk — a lock
 * rewrites `plan.json`, a via rewrites the request — so each test gets its own plan id
 * copied fresh from the seed. Tests would otherwise pass or fail on the order they ran in,
 * which is the failure the `A CORRECTION` commit on `main` is about: a test that agreed
 * with whoever ran it last.
 *
 * **A second route, for one test.** `kc-stateline` is scored as well, and it earns its nine
 * seconds because of what `fittedFor` keys on. M12.4 fits the camera once per `plan.id` —
 * the plan's own id, derived from the route — and not per *stored* plan id. Every copy of
 * one seed therefore carries one `plan.id`, so switching between two copies is, to that
 * guard, the same plan. That is correct, since the same id means the same geometry and a
 * refit would be a no-op, but it means no number of copies can show that a genuinely
 * different plan still refits. Only a second route can, and without one the guard could
 * have been `fittedFor.current !== null` and passed everything.
 */
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { LABELS_DIR, PLANS_DIR, PROFILE_PATH, WORK_DIR } from "./playwright.config";

const HERE = path.dirname(fileURLToPath(import.meta.url));

/** The repository root, from `ui/gestures/`. */
export const REPO_ROOT = path.resolve(HERE, "..", "..");

/** Where the golden routes live. */
const ROUTES = path.join(REPO_ROOT, "tests", "golden", "routes");

/** The route the four gestures are driven against, and whose cassette the server reads. */
export const GOLDEN = path.join(ROUTES, "synthetic-hazards");

/**
 * The routes that get scored, each with the arguments its own `request.yaml` pins. Repair
 * mode for both: `plan` mode replays a router cassette through the loop, and what this
 * needs is a stored plan rather than a loop.
 */
const SEEDS = {
  "synthetic-hazards": [
    "--date",
    "2026-09-12",
    "--start",
    "07:00",
    "--target-km",
    "4.0",
    "--utc-offset",
    "-7",
  ],
  "kc-stateline": ["--date", "2026-09-15", "--start", "08:00", "--utc-offset", "-5"],
} as const;

export type SeedRoute = keyof typeof SEEDS;

/** Where `longrun repair` writes, and where every test's copy is taken from. */
export const SEED_DIR = path.join(WORK_DIR, "seed");

function seedPlanPath(route: SeedRoute): string {
  return path.join(SEED_DIR, route, "plan.json");
}

/** The working copy of the golden's cassette, which is what the server is pointed at. */
export const CACHE_COPY = path.join(WORK_DIR, "cache.sqlite");

/**
 * Generate the seed plan, once per run.
 *
 * Playwright starts `webServer` *before* `globalSetup` — `createGlobalSetupTasks` puts the
 * plugin tasks first — so this runs against a live server and must not remove anything the
 * server owns. It prunes stored plans from earlier runs and leaves `plans/jobs` alone.
 */
export default async function globalSetup(): Promise<void> {
  if (!fs.existsSync(path.join(REPO_ROOT, "ui", "dist", "index.html"))) {
    // Said here rather than discovered as eight failing gestures. `longrun api --ui` warns
    // and then serves the API with no pages, so without this the first symptom is a blank
    // document and a timeout.
    throw new Error("ui/dist is not built; `npm run test:gestures` runs `npm run build` first");
  }

  fs.mkdirSync(PLANS_DIR, { recursive: true });
  for (const entry of fs.readdirSync(PLANS_DIR)) {
    if (entry === "jobs") continue;
    fs.rmSync(path.join(PLANS_DIR, entry), { recursive: true, force: true });
  }

  // Verdicts from an earlier run: the server writes this directory only when a test judges
  // something, so emptying it under a live server removes nothing the server is holding.
  fs.rmSync(LABELS_DIR, { recursive: true, force: true });

  // No saved fit at the start of a run. The server reads the profile per request, so a test
  // that needs one writes it to `PROFILE_PATH` and it is read on the next call.
  fs.rmSync(path.dirname(PROFILE_PATH), { recursive: true, force: true });

  fs.rmSync(SEED_DIR, { recursive: true, force: true });
  fs.mkdirSync(SEED_DIR, { recursive: true });
  fs.copyFileSync(path.join(GOLDEN, "cache.sqlite"), CACHE_COPY);

  const ids = new Set<string>();
  for (const [route, pinned] of Object.entries(SEEDS)) {
    const directory = path.join(ROUTES, route);
    // `uv run`, not `.venv/Scripts/python.exe`: the entry point has to be on PATH, which is
    // the same reason `test_installed_entry_point_works` fails under a bare interpreter.
    execFileSync(
      "uv",
      [
        "run",
        "longrun",
        "repair",
        "--score-only",
        path.join(directory, "route.gpx"),
        ...pinned,
        "--fixtures",
        path.join(directory, "fixtures"),
        "--profile",
        path.join(directory, "profile.yaml"),
        "--snapshot",
        path.join(directory, "snapshot.json"),
        "--cache",
        path.join(directory, "cache.sqlite"),
        "--no-standing",
        "--out",
        path.join(SEED_DIR, route),
      ],
      {
        cwd: REPO_ROOT,
        env: { ...process.env, LONGRUN_OFFLINE: "1" },
        stdio: "pipe",
        shell: process.platform === "win32",
      },
    );

    const plan = JSON.parse(fs.readFileSync(seedPlanPath(route as SeedRoute), "utf-8"));
    // Checked rather than assumed. A `repair` that produced a plan with no segments would
    // otherwise surface as "no feature under the pointer", which reads as a WebGL problem.
    if (!Array.isArray(plan.segments) || plan.segments.length < 10) {
      throw new Error(`${route} scored to ${plan.segments?.length ?? 0} segments; expected many`);
    }
    ids.add(String(plan.id));
  }

  // The reason the second route is here at all. If a change ever made `plan.id` constant
  // across routes, `camera.spec.ts`'s refit test would quietly stop testing anything, and
  // it would still be green.
  if (ids.size !== Object.keys(SEEDS).length) {
    throw new Error(`the seeded routes share a plan id: ${[...ids].join(", ")}`);
  }
}

/**
 * One test's own copy of the seed, under its own plan id.
 *
 * The id is what `_plan_id_dir` will resolve, so it carries no separator, no colon and no
 * leading dot — the characters ADR 0036's resolver refuses. A test that needed one of those
 * would be testing the resolver, and `test_the_resolver_refuses_every_id_that_leaves_the_
 * plans_directory` already does that against the resolver itself.
 */
export function seedPlan(planId: string, route: SeedRoute = "synthetic-hazards"): string {
  const directory = path.join(PLANS_DIR, planId);
  fs.rmSync(directory, { recursive: true, force: true });
  fs.mkdirSync(directory, { recursive: true });
  fs.copyFileSync(seedPlanPath(route), path.join(directory, "plan.json"));
  return planId;
}

/**
 * Empty the suite's preference-pair queue and put `count` fresh tasks in it (ADR 0049).
 *
 * Per test, because the Review page always shows the *next* unanswered task and every test
 * answers some: a queue shared across tests would make each one's question depend on what
 * ran before it. `seed_review.py` writes them with the real schema, from this run's own
 * seeded plan. Verdicts live in a sibling directory and are left alone.
 */
export function seedReviewTasks(count = 2): void {
  for (const directory of ["queue", "answers", "pairs"]) {
    fs.rmSync(path.join(LABELS_DIR, directory), { recursive: true, force: true });
  }
  execFileSync(
    "uv",
    [
      "run",
      "python",
      path.join("ui", "gestures", "seed_review.py"),
      "--plan",
      seedPlanPath("synthetic-hazards"),
      "--labels",
      LABELS_DIR,
      "--count",
      String(count),
    ],
    { cwd: REPO_ROOT, stdio: "pipe", shell: process.platform === "win32" },
  );
}

/** A line past segments 9 to 11, bowed north of the route: what a router would have found. */
function bowed(points: { lat: number; lon: number; cum_dist_m: number }[], startM: number, endM: number) {
  const under = points.filter((point) => point.cum_dist_m >= startM && point.cum_dist_m <= endM);
  return under.map((point, index): [number, number] => [
    point.lat + 0.0012 * Math.sin((Math.PI * index) / (under.length - 1)),
    point.lon,
  ]);
}

function rewrite(planId: string, change: (plan: any) => void): any {
  const file = path.join(PLANS_DIR, planId, "plan.json");
  const plan = JSON.parse(fs.readFileSync(file, "utf-8"));
  change(plan);
  fs.writeFileSync(file, JSON.stringify(plan), "utf-8");
  return plan;
}

/**
 * Other ways past a stretch, as `POST /api/plans/{id}/alternatives` would have stored them.
 *
 * Finding them needs GraphHopper, which this suite does not run; drawing and using them does
 * not. The server only hands them out while `line` matches the plan's own line, so the digest
 * here is `core.plan.alternatives.line_digest` spelled again, and a change to either one shows
 * as an option that never appears. The same goes for `start_at`, the hour they were scored for.
 */
export function seedAlternatives(planId: string): void {
  const plan = rewrite(planId, () => undefined);
  const points: { lat: number; lon: number; cum_dist_m: number }[] = plan.route.points;
  const text = points.map((p) => `${p.lat.toFixed(6)},${p.lon.toFixed(6)}`).join(";");
  const [startM, endM] = [plan.segments[9].cum_start_m, plan.segments[12].cum_start_m];
  const directory = path.join(PLANS_DIR, "alternatives");
  fs.mkdirSync(directory, { recursive: true });
  const found = {
    plan_id: planId,
    line: createHash("sha256").update(text).digest("hex").slice(0, 16),
    start_m: startM,
    end_m: endM,
    start_at: `${plan.request.date}T${plan.etas[0].slice(11)}`,
    notes: [],
    options: [
      {
        option: "B",
        start_m: startM,
        end_m: endM,
        points: bowed(points, startM, endM),
        length_delta_m: 84,
        tiers: [
          { tier: 0, hard: -1, severity: -0.8 },
          { tier: 1, hard: 0, severity: 0 },
          { tier: 2, hard: 0, severity: 0.25 },
        ],
        changes: ["segment_hostility: 1 fewer hard flag"],
        better: true,
      },
    ],
  };
  fs.writeFileSync(path.join(directory, `${planId}.json`), JSON.stringify(found), "utf-8");
}

/** A stretch no terrain model covers: segments 9 to 11 with their heights taken off. */
export function seedElevationGap(planId: string): void {
  rewrite(planId, (plan) => {
    const [startM, endM] = [plan.segments[9].cum_start_m, plan.segments[12].cum_start_m];
    for (const point of plan.route.points) {
      if (point.cum_dist_m > startM && point.cum_dist_m < endM) point.ele_m = null;
    }
  });
}

/**
 * One round's passed-over line on the plan, as the loop records it (`Plan.attempts`): the
 * stretch is the segment that was flagged, and the option leaves the line before it and comes
 * back after it.
 */
export function seedAttempt(planId: string): void {
  rewrite(planId, (plan) => {
    const [startM, endM] = [plan.segments[9].cum_start_m, plan.segments[12].cum_start_m];
    plan.attempts = [
      {
        round: 1,
        segment_id: plan.segments[10].id,
        start_m: plan.segments[10].cum_start_m,
        end_m: plan.segments[11].cum_start_m,
        scorer: "crossings",
        reason_code: "seeded",
        outcome: "kept",
        kept: "A",
        options: [
          {
            option: "C",
            label: "seeded",
            points: bowed(plan.route.points, startM, endM),
            length_delta_m: 120,
            score_deltas: [{ scorer: "crossings", tier: 0, hard: 1, soft: 0, severity: 0.9 }],
          },
        ],
      },
    ];
  });
}

/** Somebody who has to be done by an hour of the plan's own day, "09:00". */
export function seedArriveBy(planId: string, clock: string): void {
  rewrite(planId, (plan) => {
    plan.request.time_constraints.arrive_by = `${plan.request.date}T${clock}:00`;
  });
}

/** A run that starts before dawn: all four kinds of dark and light along one line. */
export function seedNight(planId: string): void {
  const kinds = [
    { dark_fraction: 1, sun_elevation_deg: -20, lit: true },
    { dark_fraction: 1, sun_elevation_deg: -20, lit: false },
    { dark_fraction: 1, sun_elevation_deg: -20, lit: null },
    { dark_fraction: 0, sun_elevation_deg: -3, lit: null },
    { dark_fraction: 0, sun_elevation_deg: 10, lit: null },
  ];
  rewrite(planId, (plan) => {
    const lighting = plan.results.find((result: any) => result.name === "lighting");
    lighting.measurements = plan.segments.map((segment: any, index: number) => ({
      segment_id: segment.id,
      values: kinds[Math.floor((index * kinds.length) / plan.segments.length)],
    }));
  });
}

/**
 * A plan scored again where some of it could not be: one of segment 9's two flags is an earlier
 * start's, and so is a flood warning for the whole line.
 */
export function seedKept(planId: string): void {
  rewrite(planId, (plan) => {
    const flag = {
      scorer: "closures",
      segment_id: plan.segments[9].id,
      kind: 1,
      tier: 0,
      severity: 1,
      reason_code: "closed_to_pedestrians",
      detail: "seen this time",
    };
    const was = { measured_for: "2026-09-01T07:00:00", severity: 0.9 };
    const of = (name: string) => plan.results.find((result: any) => result.name === name);
    of("closures").flags = [flag, { ...flag, ...was, detail: "seen before" }];
    of("hazards").flags.push({
      ...flag,
      ...was,
      scorer: "hazards",
      segment_id: "route",
      reason_code: "flood_warning",
      detail: "Flood Warning: the creek",
    });
  });
}

/** The segment `seedLong` makes a dangerous crossing of a few metres. */
export const SHORT_CROSSING = 10;

/**
 * The seeded run stretched to 55 km and turned north, with a few hundred places along it, which
 * is what a long run through cities has. The flags are the seed's own; what is different is how
 * much the map has to show at once, in a box that is wider than it is tall.
 */
export function seedLong(planId: string, times = 14, places = 400): void {
  rewrite(planId, (plan) => {
    const { points } = plan.route;
    const west = points[0].lon;
    const narrow = Math.cos((points[0].lat * Math.PI) / 180);
    const base = points[0].lat;
    for (const point of points) {
      point.lat = base + (point.lon - west) * narrow * times;
      point.lon = west;
      point.cum_dist_m *= times;
    }
    for (const segment of plan.segments) {
      segment.cum_start_m *= times;
      segment.length_m *= times;
    }
    const { id, start_idx, end_idx } = plan.segments[SHORT_CROSSING];
    for (let index = start_idx + 1; index <= end_idx; index += 1) {
      points[index].lat = points[start_idx].lat + ((index - start_idx) * 0.00005) / (end_idx - start_idx);
    }
    for (const result of plan.results) {
      result.flags = result.flags.filter((flag: any) => flag.segment_id !== id);
    }
    plan.results
      .find((result: any) => result.name === "crossings")
      .flags.push({ scorer: "crossings", segment_id: id, kind: 1, tier: 0, severity: 1, reason_code: "seeded" });
    const kinds = ["water", "bailout", "crew", "hazard", "toilet"];
    plan.waypoints = Array.from({ length: places }, (_, index) => {
      const at = points[Math.floor((index * points.length) / places)];
      return {
        kind: kinds[index % kinds.length],
        label: `place ${index}`,
        scorer: "services_along",
        position: { lat: at.lat, lon: at.lon },
        cum_dist_m: at.cum_dist_m,
        offset_m: 0,
        eta: null,
        detail: null,
      };
    });
  });
}
