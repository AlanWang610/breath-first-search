/**
 * Preferences for one run (scope 6.1's per-run overrides), on the plan form.
 *
 * The same controls as the preference panel, starting from what is saved, and nothing here is
 * saved: only what differs goes out with the request, and the plan says it was for this run.
 */
import { useEffect, useState } from "react";
import { api } from "../api";
import type { AxisTable, Profile } from "../api";
import { draftOf, overridesOf, type Draft } from "../lib/profile";
import { Controls, CountsToggle } from "./PreferencePanel";

export type Drafts = Record<string, Draft>;

export function RunPreferences({
  profile,
  drafts,
  onDrafts,
}: {
  profile: Profile;
  drafts: Drafts;
  onDrafts: (table: AxisTable, drafts: Drafts) => void;
}) {
  const [table, setTable] = useState<AxisTable | null>(null);
  const [counts, setCounts] = useState(false);
  useEffect(() => {
    api
      .axes()
      .then(setTable)
      .catch(() => setTable(null));
  }, []);
  if (!table) return null;
  const { overrides, problems } = overridesOf(table.axes, profile, drafts);
  // `surface` and `surface.weight` are one preference.
  const count = new Set(Object.keys(overrides).map((key) => key.split(".")[0])).size;
  return (
    <details className="more run-preferences">
      <summary>Preferences for this run only{count > 0 && ` (${count} changed)`}</summary>
      <p className="muted small">Starts from what you have saved, and saves nothing.</p>
      <CountsToggle axes={table.axes} profile={profile} on={counts} onChange={setCounts} />
      {table.axes.map((axis) => {
        const entry = profile[axis.key];
        if (!entry) return null;
        const draft = drafts[axis.key] ?? draftOf(axis, entry);
        return (
          <fieldset key={axis.key} className="pref-axis" title={axis.help}>
            <legend>{axis.label}</legend>
            <div className="axis-parts">
              <Controls
                axis={axis}
                entry={entry}
                draft={draft}
                counts={counts}
                onDraft={(next) => onDrafts(table, { ...drafts, [axis.key]: next })}
              />
            </div>
          </fieldset>
        );
      })}
      {problems.map((problem) => (
        <p key={problem} className="bad small" role="alert">
          {problem}
        </p>
      ))}
      {Object.keys(drafts).length > 0 && (
        <button type="button" onClick={() => onDrafts(table, {})}>
          Back to what is saved
        </button>
      )}
    </details>
  );
}
