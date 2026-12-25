/**
 * Other ways past a stretch, from the two places a plan has them (scope 8.4, 10.3).
 *
 * *Asked for*: `POST /api/plans/{id}/alternatives` on a selected stretch. *Passed over*: the
 * lines the planner scored and did not take, stored on the plan as `attempts`. Both become
 * one shape here because the map draws both dashed and either can be chosen the same way.
 */
import { TIER, type FoundAlternatives, type Plan } from "../api";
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
  changes: string[];
  better: boolean;
}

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
    changes: option.changes,
    better: option.better,
  }));
}

/**
 * The lines the planner passed over, while the ground they left is still on the route.
 *
 * An attempt with no `start_m` is about a stretch a later round moved: there is nowhere on
 * the present line to draw it from, and nothing to splice it into.
 */
export function passedOver(plan: Plan | null): Option[] {
  return (plan?.attempts ?? []).flatMap((attempt, index) => {
    const { start_m: startM, end_m: endM } = attempt;
    if (startM === null || endM === null) return [];
    return attempt.options.map((option): Option => {
      const tiers = Object.values(TIER).map((tier) => {
        const own = option.score_deltas.filter((delta) => delta.tier === tier);
        return {
          tier,
          hard: own.reduce((sum, delta) => sum + delta.hard, 0),
          severity: own.reduce((sum, delta) => sum + delta.severity, 0),
        };
      });
      return {
        key: `round-${attempt.round}-${index}-${option.option}`,
        label: option.option,
        source: "passed over",
        startM,
        endM,
        points: option.points,
        lengthDeltaM: option.length_delta_m,
        tiers,
        changes: option.score_deltas
          .filter((delta) => delta.hard !== 0 || delta.soft !== 0)
          .map((delta) => `${delta.scorer}: ${signed(delta.hard, 0)} hard, ${signed(delta.soft, 0)} soft`),
        better: compareTiers(tiers) < 0,
      };
    });
  });
}

/** A signed number with a real minus sign, and no `-0.0`. */
export function signed(value: number, digits: number): string {
  const rounded = Number(value.toFixed(digits));
  if (rounded === 0) return `±${(0).toFixed(digits)}`;
  return `${rounded > 0 ? "+" : "−"}${Math.abs(rounded).toFixed(digits)}`;
}

/** One tier's delta in words, or null when it did not move. */
export function tierText({ tier, hard, severity }: TierDelta): string | null {
  const parts: string[] = [];
  if (hard !== 0) parts.push(`${signed(hard, 0)} hard`);
  if (Math.abs(severity) >= 0.005) parts.push(signed(severity, 2));
  return parts.length === 0 ? null : `${tierName(tier)} ${parts.join(", ")}`;
}

/**
 * The label on the map: the length, and the first tier that moved.
 *
 * The first and not all of them, because tiers are compared in order (scope 8.4): that one
 * decides, and three full labels side by side cover the lines they are about. The rest is in
 * the label's name, the hover and the card.
 */
export function headline(option: Pick<Option, "lengthDeltaM" | "tiers">): string {
  const first = [...option.tiers].sort((a, b) => a.tier - b.tier).find((tier) => tierText(tier) !== null);
  const moved = first && (first.hard !== 0 ? `${signed(first.hard, 0)} hard` : signed(first.severity, 1));
  return `${signed(option.lengthDeltaM / 1000, 2)} km · ${first ? `${tierName(first.tier)} ${moved}` : "same score"}`;
}

/** "+0.42 km · safety −1 hard, −0.80 · comfort +0.25": everything, in the card and the hover. */
export function deltaText(option: Pick<Option, "lengthDeltaM" | "tiers">): string {
  const tiers = option.tiers.map(tierText).filter((text) => text !== null);
  return [
    `${signed(option.lengthDeltaM / 1000, 2)} km`,
    ...(tiers.length > 0 ? tiers : ["scores the same"]),
  ].join(" · ");
}
