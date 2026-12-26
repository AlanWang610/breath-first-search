/**
 * Which vector a new plan is drawn with, as the plan form asks it (M25.4, ADR 0051).
 *
 * **The choice is the server's to make.** `core.routing.custom_model.drawn_with` is the one
 * place a vector is picked, and the CLI's `--neutral` / `--avoid-high-stress` and the API's
 * two booleans are its doors. The form offers one choice out of three and sends the two
 * booleans that choice means — so the API's "two vectors; give one" refusal is unreachable
 * from here, rather than reachable and explained.
 *
 * **"Your saved fit" is offered only when there is one.** A fit is saved by `longrun tune
 * --save`, which a person runs (CLAUDE.md); the form only reads whether the profile holds
 * one, the way `CustomModelParams.is_neutral` does: any multiplier off 1.0.
 */

import type { Plan } from "../api";

export type VectorChoice = "saved" | "neutral" | "avoid-high-stress";

/** `custom_model.PARAMETER_NAMES`: the six multipliers scope 7.1 fits. */
export const PARAMETER_NAMES = [
  "lts2",
  "lts3",
  "lts4",
  "unpaved",
  "path_bonus",
  "missing_sidewalk",
] as const;

export interface VectorOption {
  choice: VectorChoice;
  label: string;
}

export interface PlanForm {
  start: string;
  end: string;
  date: string;
  startTime: string;
  vector: VectorChoice;
}

export interface PlanBody {
  start: string;
  end: string;
  date: string;
  start_time?: string;
  neutral: boolean;
  avoid_high_stress: boolean;
}

/** Whether the profile holds a vector fitted to the runner's answers. */
export function hasSavedFit(profile: Plan["profile"] | null | undefined): boolean {
  const value = profile?.routing?.value as { params?: Record<string, unknown> } | undefined;
  const params = value?.params;
  if (!params) return false;
  return PARAMETER_NAMES.some((name) => typeof params[name] === "number" && params[name] !== 1.0);
}

/** The choices the form offers, the default first. */
export function vectorOptions(saved: boolean): VectorOption[] {
  const neutral: VectorOption = {
    choice: "neutral",
    label: saved ? "neutral (stock foot priority, not your fit)" : "neutral (stock foot priority)",
  };
  const avoid: VectorOption = { choice: "avoid-high-stress", label: "avoid high-stress roads" };
  return saved ? [{ choice: "saved", label: "your saved fit" }, neutral, avoid] : [neutral, avoid];
}

/**
 * What the form shows chosen: the person's pick while it is still offered, else the default.
 *
 * `picked` is `null` until the person picks, so a profile that loads after the form renders
 * moves the default to "your saved fit" without overriding a choice already made.
 */
export function effectiveChoice(picked: VectorChoice | null, saved: boolean): VectorChoice {
  const offered = vectorOptions(saved).map((option) => option.choice);
  return picked !== null && offered.includes(picked) ? picked : offered[0];
}

/**
 * The line the page shows for which vector drew a plan (M25.5).
 *
 * The server's own sentence when there is one. `null` is two different plans — the runner's
 * own line, which nobody routed, and a plan stored before M24, which said nothing — and the
 * page cannot tell them apart, so it says both rather than guess.
 */
export function drawnWithLine(plan: Pick<Plan, "manifest">): string {
  return (
    plan.manifest?.drawn_with?.text ?? "not recorded: your own line, or a plan stored before M24"
  );
}

/** The part of the `POST /api/plans` body every request has; `lib/request` adds the rest. */
export function planBody(form: PlanForm): PlanBody {
  return {
    start: form.start,
    end: form.end,
    date: form.date,
    // Left out, the server starts at the runner's usual hour, or 07:00.
    ...(form.startTime ? { start_time: form.startTime } : {}),
    neutral: form.vector === "neutral",
    avoid_high_stress: form.vector === "avoid-high-stress",
  };
}
