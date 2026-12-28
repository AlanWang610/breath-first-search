/** What an answered source still has to say about its answer (ADR 0080, scope 12). */
import type { CoverageEntry } from "../api";

/** A page a web search found and nobody reviewed. The mark is the server's own word. */
export function isUnverified(entry: Pick<CoverageEntry, "reason">): boolean {
  return (entry.reason ?? "").includes("UNVERIFIED");
}

/** How many parks a line only passes are named. Every one it enters is (`CoverageEntry.ground`). */
const BESIDE = 3;

/** Which of a manager's parks an entry is about, or nothing for a place. */
export function groundOf(entry: CoverageEntry): string {
  const beside = entry.beside ?? [];
  const more = beside.length - BESIDE;
  const near = [...beside.slice(0, BESIDE), ...(more > 0 ? [`${more} more`] : [])];
  return [...(entry.parks ?? []), ...(near.length ? [`beside ${near.join(", ")}`] : [])].join(", ");
}

/** One thing a source said of its answers, and every place it said it of. */
export interface Note {
  source: string;
  reason: string;
  tier?: number | null;
  /** When it was answered, in a plan made offline. With a place, it is beside that. */
  given?: string | null;
  places: string[];
}

/** The notes on answered entries, each said once with all its places, the unreviewed pages first. */
export function notesOf(entries: CoverageEntry[]): Note[] {
  const notes = new Map<string, Note>();
  for (const entry of entries) {
    if (!entry.checked || !entry.reason) continue;
    const key = `${entry.source}|${entry.tier ?? ""}|${entry.reason}`;
    const note = notes.get(key) ?? { source: entry.source, reason: entry.reason, tier: entry.tier, places: [] };
    notes.set(key, note);
    const ground = groundOf(entry);
    const given = entry.given ? `, answered ${entry.given}` : "";
    const place = entry.jurisdiction ? `${entry.jurisdiction}${ground ? `: ${ground}` : ""}${given}` : "";
    if (!place) note.given ??= entry.given;
    if (place && !note.places.includes(place)) note.places.push(place);
  }
  const all = [...notes.values()];
  return [...all.filter(isUnverified), ...all.filter((note) => !isUnverified(note))];
}
