/**
 * Other ways past a stretch, from the two places a plan has them (scope 8.4, 10.3).
 *
 * *Asked for*: `POST /api/plans/{id}/alternatives` on a selected stretch. *Passed over*: the
 * lines the planner scored and did not take, stored on the plan as `attempts`. Both become
 * one shape here because the map draws both dashed and either can be chosen the same way.
 */
import { TIER, type FoundAlternatives, type LeftFor, type Plan, type RoutePoint } from "../api";
import { tierName } from "./plan";

export interface TierDelta {
  tier: number;
  hard: number;
  severity: number;
}

export interface Option {
  /** Unique on the page: two stretches can each have a "B". */
  key: string;
  label: string;
  source: "asked" | "passed over";
  startM: number;
  endM: number;
  points: [number, number][];
  lengthDeltaM: number;
  tiers: TierDelta[];
  /** Metres under hard flags that the count of them does not show, or 0 (ADR 0128). */
  hardGroundM?: number;
  /** Why the line was left, where no number here says it. */
  leftFor?: LeftFor | null;
  changes: string[];
  better: boolean;
  /** What time ran out before: missing from the numbers, so the option is not called better. */
  without: string[];
  /** What taking it would undo of what was asked: a point it no longer goes by. */
  against?: string | null;
  /** The planner left it out unscored, so its empty numbers are not "the same". */
  unscored?: boolean;
  /** The line has changed there since, so its scores are against ground no longer on it. */
  earlier?: boolean;
}

/** `core.models.plan.LEFT_FOR_SAID`. */
const LEFT_FOR_SAID: Record<LeftFor, string> = {
  check: "it fails the check this was for",
  remarks: "what you said after earlier runs settled it",
  distance: "further from the distance asked for",
  longer: "longer",
};

/** `core.models.plan.HARD_GROUND_SAID_M`: less than this is not said. */
const HARD_GROUND_SAID_M = 50;

/** Worse, better or the same by scope 8.4's order: tier by tier, hard flags before severity. */
export function compareTiers(tiers: TierDelta[]): number {
  for (const { hard, severity } of [...tiers].sort((a, b) => a.tier - b.tier)) {
    if (hard !== 0) return hard;
    if (Math.abs(severity) > 1e-6) return severity;
  }
  return 0;
}

export function askedOptions(found: FoundAlternatives | null): Option[] {
  return (found?.options ?? []).map((option) => ({
    key: `asked-${option.option}`,
    label: option.option,
    source: "asked",
    startM: option.start_m,
    endM: option.end_m,
    points: option.points,
    lengthDeltaM: option.length_delta_m,
    tiers: option.tiers,
    hardGroundM: groundToSay(option.hard_ground_delta_m),
    changes: option.changes,
    better: option.better,
    without: option.without ?? [],
    against: option.against,
  }));
}

/** Where an option leaves the line and joins it, or the one place of a dead end put in there. */
export function kmText(startM: number, endM: number): string {
  const [start, end] = [startM, endM].map((metres) => (metres / 1000).toFixed(2));
  return start === end ? `at ${start} km` : `${start}–${end} km`;
}

/** `core.plan.diff.SAME_LINE_M`: how far off a line is still on it, to the planner's record. */
const ON_THE_LINE_M = 25;

/** `core.plan.attempts.FITS_M`: how far a way's own metres may be from what was recorded of it. */
const FITS_M = 4 * ON_THE_LINE_M;

/** Metres east and north of `from`, close enough over the few kilometres an option covers. */
function offset(from: { lat: number; lon: number }, to: { lat: number; lon: number }): [number, number] {
  const perDegree = 111_195;
  return [(to.lon - from.lon) * perDegree * Math.cos((from.lat * Math.PI) / 180), (to.lat - from.lat) * perDegree];
}

/**
 * Every distance along the line at which it passes `at`: two of them on an out-and-back. Each
 * time the line comes by, that is where it is closest, to within a metre: `places_along` in
 * `core.plan.diff`.
 */
function passes(points: RoutePoint[], at: { lat: number; lon: number }): number[] {
  const found: number[] = [];
  let near: { gap: number; metres: number }[] = [];
  const passed = () => {
    const least = Math.min(...near.map((each) => each.gap));
    found.push(...near.filter((each) => each.gap <= least + 1).map((each) => each.metres));
    near = [];
  };
  for (let index = 1; index < points.length; index += 1) {
    const [ax, ay] = offset(at, points[index - 1]);
    const [bx, by] = offset(at, points[index]);
    const [dx, dy] = [bx - ax, by - ay];
    const length = dx * dx + dy * dy;
    const share = length === 0 ? 0 : Math.min(1, Math.max(0, -(ax * dx + ay * dy) / length));
    const gap = Math.hypot(ax + share * dx, ay + share * dy);
    if (gap <= ON_THE_LINE_M) {
      const [from, to] = [points[index - 1].cum_dist_m, points[index].cum_dist_m];
      near.push({ gap, metres: from + share * (to - from) });
    } else if (near.length > 0) passed();
  }
  if (near.length > 0) passed();
  return found;
}

/**
 * Where a passed-over line leaves the route and where it comes back, or null when it no
 * longer meets it.
 *
 * Not the attempt's own `start_m`/`end_m`: that is the stretch that was flagged, and the
 * option starts further back and ends further on. Spliced over the flag alone it would run
 * some of the route twice. Where the line passes an end more than once, the pair meant is one
 * around the flagged stretch - which lap it was - that makes the length the planner recorded.
 * With no such pair the way is not one for this line: 300 m that joined it on a later lap took
 * 34 km out of the run. Of ground that has changed since, the record says only how much of it
 * there was: the pair is the nearest to the stretch, and never one with much more of the run
 * between. A spur leaves and joins at one place. `way_on` in `core.plan.attempts` is this in the
 * chat.
 */
function spliceEnds(
  route: RoutePoint[],
  points: [number, number][],
  lengthDeltaM: number,
  flagged: { startM: number; endM: number },
  earlier: boolean,
): { startM: number; endM: number; lengthDeltaM: number } | null {
  if (points.length < 2 || route.length < 2) return null;
  const ends = points.map(([lat, lon]) => ({ lat, lon }));
  const apart = (a: { lat: number; lon: number }, b: { lat: number; lon: number }) => Math.hypot(...offset(a, b));
  const own = ends.slice(1).reduce((sum, point, index) => sum + apart(ends[index], point), 0);
  const total = route[route.length - 1].cum_dist_m;
  let best: { startM: number; endM: number; lengthDeltaM: number } | null = null;
  let least: [number, number] = [Infinity, Infinity];
  const spur = apart(ends[0], ends[ends.length - 1]) <= ON_THE_LINE_M;
  const replaced = own - lengthDeltaM;
  const back = passes(route, ends[ends.length - 1]);
  for (const from of passes(route, ends[0])) {
    for (const to of back) {
      let [leaves, joins] = [from, to];
      if (to <= from) {
        if (!spur || from - to > ON_THE_LINE_M) continue;
        [leaves, joins] = [(from + to - 1) / 2, (from + to + 1) / 2];
      }
      if (earlier && joins - leaves > replaced + Math.max(2 * FITS_M, replaced / 10)) continue;
      // As `core.plan.edits.splice` builds it: the last point kept before, the option, the
      // first kept after. Its ends can be a street's width off the line, and the joins count.
      const startM = Math.min(Math.max(0.5, leaves), total - 1.5);
      const endM = Math.max(startM + 1, Math.min(total - 0.5, joins));
      const before = route[Math.max(0, route.findIndex((point) => point.cum_dist_m >= startM) - 1)];
      const after = route.find((point) => point.cum_dist_m > endM) ?? route[route.length - 1];
      const delta =
        apart(before, ends[0]) + own + apart(ends[ends.length - 1], after) - (after.cum_dist_m - before.cum_dist_m);
      const off = Math.abs(delta - lengthDeltaM);
      if (!earlier && off > Math.max(FITS_M, own / 50)) continue;
      const cost: [number, number] = [
        leaves < flagged.endM && joins > flagged.startM ? 0 : 1,
        earlier ? Math.abs(leaves - flagged.startM) + Math.abs(joins - flagged.endM) : off,
      ];
      if (cost[0] > least[0] || (cost[0] === least[0] && cost[1] >= least[1])) continue;
      least = cost;
      best = { startM, endM, lengthDeltaM: delta };
    }
  }
  return best;
}

/**
 * The lines the planner passed over, while the ground they left is still on the route.
 *
 * An attempt with no `start_m` is about a stretch a later round moved: there is nowhere on
 * the present line to draw it from, and nothing to splice it into. The same goes for an
 * option whose own ends are off the line now, and one that the line has been moved to is no
 * longer passed over. Nor is one offered that goes against what was asked since: the planner
 * marks those, and a runner who had drawn an area to avoid was one click from running through it.
 */
export function passedOver(plan: Plan | null): Option[] {
  return (plan?.attempts ?? []).flatMap((attempt, index) => {
    if (plan === null || attempt.start_m === null || attempt.end_m === null) return [];
    const flagged = { startM: attempt.start_m, endM: attempt.end_m };
    return attempt.options.flatMap((option): Option[] => {
      if (option.since === "taken" || option.against) return [];
      const ends = spliceEnds(plan.route.points, option.points, option.length_delta_m, flagged, option.since === "earlier");
      if (ends === null) return [];
      const tiers = Object.values(TIER).map((tier) => {
        const own = option.score_deltas.filter((delta) => delta.tier === tier);
        return {
          tier,
          hard: own.reduce((sum, delta) => sum + delta.hard, 0),
          severity: own.reduce((sum, delta) => sum + delta.severity, 0),
        };
      });
      const hardGroundM = groundToSay(option.hard_ground_delta_m);
      return [{
        key: `round-${attempt.round}-${index}-${option.option}`,
        // "2B", by its try and its letter, as the sheet names it: a bare B is one asked for.
        label: `${index + 1}${option.option}`,
        source: "passed over",
        ...ends,
        points: option.points,
        tiers,
        hardGroundM,
        leftFor: option.left_for,
        changes: option.score_deltas
          .filter((delta) => delta.hard !== 0 || delta.soft !== 0 || delta.turns)
          .map((delta) => delta.turns ? `about ${signed(delta.turns, 0)} turns` : `${delta.scorer} (${tierName(delta.tier)}): ${signed(delta.hard, 0)} hard, ${signed(delta.soft, 0)} soft`),
        better: compareTiers(tiers) < 0 && hardGroundM <= 0 && option.since !== "earlier",
        earlier: option.since === "earlier",
        without: [],
        unscored: option.aside === "target",
      }];
    });
  });
}

/** The planner leaves out what a count of flags says already. Older plans have none. */
function groundToSay(metres: number | undefined): number {
  return Math.abs(metres ?? 0) > HARD_GROUND_SAID_M ? (metres ?? 0) : 0;
}

/** A signed number with a real minus sign, and no `-0.0`. */
export function signed(value: number, digits: number): string {
  const rounded = Number(value.toFixed(digits));
  if (rounded === 0) return `±${(0).toFixed(digits)}`;
  return `${rounded > 0 ? "+" : "−"}${Math.abs(rounded).toFixed(digits)}`;
}

/** Which way a score went. It is a sum of what is wrong, so less of it is better. */
const wayText = (severity: number) => (severity < 0 ? "better" : "worse");

/** One tier's delta in words, or null when it did not move. */
export function tierText({ tier, hard, severity }: TierDelta): string | null {
  const moved = Math.abs(severity) >= 0.005 ? signed(severity, 2) : null;
  if (hard === 0) return moved && `${tierName(tier)} ${wayText(severity)} (${moved})`;
  return `${tierName(tier)} ${[`${signed(hard, 0)} hard`, ...(moved ? [moved] : [])].join(", ")}`;
}

type Said = Pick<Option, "lengthDeltaM" | "tiers" | "hardGroundM" | "leftFor" | "unscored" | "earlier" | "against">;

/**
 * The label on the map: the length, and the first tier that moved.
 *
 * The first and not all of them, because tiers are compared in order (scope 8.4): that one
 * decides, and three full labels side by side cover the lines they are about. The rest is in
 * the label's name, the hover and the card.
 */
export function headline(option: Said): string {
  const km = `${signed(option.lengthDeltaM / 1000, 2)} km`;
  if (option.against) return `${km} · leaves out a via`;
  if (option.earlier) return `${km} · scored before a change here`;
  if (option.hardGroundM) return `${km} · ${signed(option.hardGroundM, 0)} m hard ground`;
  const first = [...option.tiers].sort((a, b) => a.tier - b.tier).find((tier) => tierText(tier) !== null);
  const moved = first && (first.hard !== 0 ? `${signed(first.hard, 0)} hard` : wayText(first.severity));
  return `${km} · ${first ? `${tierName(first.tier)} ${moved}` : option.unscored ? "not scored" : "same score"}`;
}

/**
 * "+0.42 km · safety −1 hard, −0.80 · comfort worse (+0.25)": everything, in the card and the hover.
 * Metres of hard-flagged ground come first, as on the sheet: no count of flags shows them.
 */
export function deltaText(option: Said): string {
  const tiers = option.tiers.map(tierText).filter((text) => text !== null);
  if (option.hardGroundM) tiers.unshift(`${signed(option.hardGroundM, 0)} m of hard-flagged ground`);
  if (tiers.length === 0) tiers.push(option.unscored ? "not scored" : "scores the same");
  if (option.against) tiers.unshift("leaves out a via");
  if (option.leftFor) tiers.push(LEFT_FOR_SAID[option.leftFor]);
  if (option.earlier) tiers.push("against the line as it was then");
  return [`${signed(option.lengthDeltaM / 1000, 2)} km`, ...tiers].join(" · ");
}
