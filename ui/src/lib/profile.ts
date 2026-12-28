/**
 * The preference panel's arithmetic: a stored value to form fields and back.
 *
 * No rule lives here. Ranges come from the server's description of each axis and are only
 * hints on the inputs; whether a value may be saved is `state_entry`'s answer, and its
 * sentence is shown as written. What this does decide is what counts as a change, because a
 * panel that offered to save an untouched axis would turn a default into something the
 * runner is recorded as having said.
 */
import type { Axis, AxisPart, Profile } from "../api";

/** Form fields by part name; a plain value sits under "", and how much it counts under "weight". Text, so "0." survives typing. */
export type Draft = Record<string, string | boolean>;

type Entry = Profile[string];

const nameOf = (part: AxisPart) => part.part ?? "";

function held(part: AxisPart, value: unknown): unknown {
  return part.part === null ? value : (value as Record<string, unknown> | null)?.[part.part];
}

export function draftOf(axis: Axis, entry: Entry): Draft {
  const draft: Draft = {};
  for (const part of axis.parts) {
    const value = held(part, entry.value);
    draft[nameOf(part)] = part.control === "toggle" ? Boolean(value) : String(value ?? "");
  }
  if (axis.weight) draft.weight = String(entry.weight);
  return draft;
}

/** Whether anything reads this entry's weight with that value: nothing does for "mixed". */
const weighs = (axis: Axis, value: unknown) =>
  axis.weight !== null && !axis.weight.not_for.includes(String(value));

/**
 * Whether to show how much an entry counts: always for a surface, which is only half said
 * without it, and for the others when asked for, or when it is not what everybody has.
 */
export function showsWeight(axis: Axis, entry: Entry, draft: Draft, asked: boolean): boolean {
  if (axis.weight === null || !weighs(axis, draft[""])) return false;
  return asked || axis.weight.starts !== null || entry.weight !== 0 || draft.weight !== "0";
}

/**
 * The draft with one field set.
 *
 * A surface picked where none was stated takes the weight the server would give it, so that
 * the field says what will be used. The 0.1 it had is that of "mixed".
 */
export function withField(
  axis: Axis,
  entry: Entry,
  draft: Draft,
  name: string,
  value: string | boolean,
): Draft {
  const next = { ...draft, [name]: value };
  const starts = axis.weight?.starts ?? null;
  if (starts === null || name !== "" || entry.provenance === "stated") return next;
  const given = (chosen: unknown) =>
    String(chosen === entry.value || !weighs(axis, chosen) ? entry.weight : starts);
  if (draft.weight === given(draft[""])) next.weight = given(value);
  return next;
}

/**
 * What is typed, over a stored value that has just changed underneath it.
 *
 * Every save re-reads the whole profile, so an axis being typed into sees its entry replaced
 * by the save of another one. A field nobody touched follows the stored value; one somebody
 * did keeps what they typed.
 */
export function rebase(axis: Axis, before: Entry, after: Entry, draft: Draft): Draft {
  const [was, now] = [draftOf(axis, before), draftOf(axis, after)];
  const out: Draft = {};
  for (const part of axis.parts) {
    const name = nameOf(part);
    out[name] = draft[name] === was[name] ? now[name]! : draft[name]!;
  }
  if (axis.weight) out.weight = draft.weight === was.weight ? now.weight! : draft.weight!;
  return out;
}

/** What is typed in a number field, or `null` where it is not a number. */
function numberIn(typed: string | boolean | undefined): number | null {
  const value = Number(typed);
  return String(typed).trim() === "" || !Number.isFinite(value) ? null : value;
}

/**
 * What differs from what is stored, as `PUT /api/profile/{key}` takes it. A weight changed
 * alone has no `value`.
 */
export function changeOf(
  axis: Axis,
  entry: Entry,
  draft: Draft,
): { value?: unknown; weight?: number } | { problem: string } | null {
  const parts: Record<string, unknown> = {};
  const wrong = (typed: unknown) => ({ problem: `${axis.label}: "${String(typed)}" is not a number.` });
  for (const part of axis.parts) {
    const typed = draft[nameOf(part)];
    let value: unknown = typed;
    if (part.control === "number") {
      value = numberIn(typed);
      if (value === null) return wrong(typed);
    }
    if (value !== held(part, entry.value)) parts[nameOf(part)] = value;
  }
  const change: { value?: unknown; weight?: number } = {};
  if (Object.keys(parts).length > 0) change.value = axis.parts[0]?.part === null ? parts[""] : parts;
  if (draft.weight !== undefined && weighs(axis, draft[""])) {
    const weight = numberIn(draft.weight);
    if (weight === null) return wrong(draft.weight);
    // With a new surface its weight goes too, or the server gives it one of its own.
    if (weight !== entry.weight || ("value" in change && axis.weight?.starts != null)) {
      change.weight = weight;
    }
  }
  return Object.keys(change).length > 0 ? change : null;
}

/** A change as what is saved: the value as it is where only the weight was changed. */
export function statedOf(axis: Axis, entry: Entry, change: { value?: unknown; weight?: number }) {
  const same = axis.parts[0]?.part === null ? entry.value : {};
  return { value: "value" in change ? change.value : same, weight: change.weight ?? null };
}

/**
 * What was changed for one run, as `POST /api/plans` takes it: `{"sun.hot": -1}`, and
 * `{"surface.weight": 0.8}` for how much an entry counts.
 *
 * One part at a time where a value has parts, so the rest of it stays the profile's.
 */
export function overridesOf(
  axes: Axis[],
  profile: Profile,
  drafts: Record<string, Draft>,
): { overrides: Record<string, unknown>; problems: string[] } {
  const overrides: Record<string, unknown> = {};
  const problems: string[] = [];
  for (const axis of axes) {
    const [entry, draft] = [profile[axis.key], drafts[axis.key]];
    const change = entry && draft && changeOf(axis, entry, draft);
    if (!change) continue;
    if ("problem" in change) {
      problems.push(change.problem);
      continue;
    }
    if (change.weight !== undefined) overrides[`${axis.key}.weight`] = change.weight;
    if (!("value" in change)) continue;
    if (axis.parts[0]?.part === null) overrides[axis.key] = change.value;
    else {
      for (const [part, value] of Object.entries(change.value as Record<string, unknown>)) {
        overrides[`${axis.key}.${part}`] = value;
      }
    }
  }
  return { overrides, problems };
}

/** One value in words: "when it is cool 0, when it is hot -0.5". */
export function valueText(axis: Axis, value: unknown): string {
  return axis.parts
    .map((part) => {
      const at = held(part, value);
      const text = typeof at === "boolean" ? (at ? "yes" : "no") : String(at ?? "not set");
      return `${part.label} ${text}${part.unit ? ` ${part.unit}` : ""}`;
    })
    .join(", ");
}

/**
 * The axes whose saved value is not the one the plan on screen was scored with.
 *
 * A plan keeps the profile it was made with, so a preference saved beside it changes nothing
 * on the map until the plan is scored again - which is worth saying next to the Save button.
 */
export function differsFromPlan(axes: Axis[], saved: Profile, plan: Profile | null): string[] {
  if (!plan) return [];
  return axes
    .filter((axis) => {
      const [mine, its] = [saved[axis.key], plan[axis.key]];
      if (!mine || !its) return false;
      return (
        axis.parts.some((p) => held(p, mine.value) !== held(p, its.value)) ||
        (weighs(axis, mine.value) && mine.weight !== its.weight)
      );
    })
    .map((axis) => axis.label);
}
