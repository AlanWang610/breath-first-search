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

/** Form fields by part name; a plain value sits under "". Text, so "0." survives typing. */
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
  return draft;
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
  return out;
}

/** The parts that differ from what is stored, as `PUT /api/profile/{key}` takes them. */
export function changeOf(
  axis: Axis,
  entry: Entry,
  draft: Draft,
): { value: unknown } | { problem: string } | null {
  const parts: Record<string, unknown> = {};
  for (const part of axis.parts) {
    const typed = draft[nameOf(part)];
    let value: unknown = typed;
    if (part.control === "number") {
      value = Number(typed);
      if (String(typed).trim() === "" || !Number.isFinite(value)) {
        return { problem: `${axis.label}: "${String(typed)}" is not a number.` };
      }
    }
    if (value !== held(part, entry.value)) parts[nameOf(part)] = value;
  }
  if (Object.keys(parts).length === 0) return null;
  return { value: axis.parts[0]?.part === null ? parts[""] : parts };
}

/**
 * What was changed for one run, as `POST /api/plans` takes it: `{"sun_preference.hot": -1}`.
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
    if ("problem" in change) problems.push(change.problem);
    else if (axis.parts[0]?.part === null) overrides[axis.key] = change.value;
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
      return mine && its && axis.parts.some((p) => held(p, mine.value) !== held(p, its.value));
    })
    .map((axis) => axis.label);
}
