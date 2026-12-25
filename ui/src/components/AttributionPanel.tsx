/**
 * What the open plan was made from (scope 14): the same lines its sheet prints.
 *
 * The map credits its own tiles in the corner. This credits the data under the numbers, which
 * a reader of the page is owed as much as a reader of the sheet, and OSM's licence travels
 * with an export, so that is said where the export is a click away.
 */
import { useEffect, useState } from "react";
import { api } from "../api";
import type { Attribution, Plan } from "../api";

export function AttributionPanel({ planId, plan }: { planId: string; plan: Plan }) {
  const [owed, setOwed] = useState<Attribution | null>(null);
  useEffect(() => {
    let live = true;
    api
      .attribution(planId)
      .then((found) => live && setOwed(found))
      .catch(() => live && setOwed(null));
    return () => {
      live = false;
    };
  }, [planId, plan]);
  if (!owed) return null;
  const pins = Object.entries(owed.snapshot);
  return (
    <section className="panel attribution">
      <h2>Data and attribution</h2>
      <ul className="small">
        {owed.sources.map((source) => (
          <li key={source.text}>{source.text}</li>
        ))}
        {owed.credits.map((credit) => (
          <li key={credit}>{credit}</li>
        ))}
        {owed.unrecorded.map((source) => (
          <li key={source} className="bad">
            {source}: licence not recorded
          </li>
        ))}
      </ul>
      {owed.sources.some((source) => source.share_alike) && (
        <p className="muted small">
          Parts of this plan come from OpenStreetMap under the ODbL. If you publish what you
          export, keep the credit and share derived data under the same licence.
        </p>
      )}
      {pins.length > 0 && (
        <details className="small">
          <summary>Versions of the data</summary>
          <dl className="kv">
            {pins.map(([name, value]) => (
              <div key={name}>
                <dt>{name.replace(/_/g, " ")}</dt>
                <dd>{typeof value === "object" ? JSON.stringify(value) : String(value)}</dd>
              </div>
            ))}
          </dl>
        </details>
      )}
    </section>
  );
}
