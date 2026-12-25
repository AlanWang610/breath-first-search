/** What an answered source still has to say about its answer (ADR 0080, scope 12). */
import type { CoverageEntry } from "../api";

/** A page a web search found and nobody reviewed. The mark is the server's own word. */
export function isUnverified(entry: CoverageEntry): boolean {
  return (entry.reason ?? "").includes("UNVERIFIED");
}

/** Answered entries that carry a note, each said once, the unreviewed pages first. */
export function notedEntries(entries: CoverageEntry[]): CoverageEntry[] {
  const seen = new Set<string>();
  const noted = entries.filter((entry) => {
    const key = `${entry.source}|${entry.reason}`;
    if (!entry.checked || !entry.reason || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  return [...noted.filter(isUnverified), ...noted.filter((entry) => !isUnverified(entry))];
}
