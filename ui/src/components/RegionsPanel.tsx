/**
 * Region status (scope 10.3): "which layers loaded, resolution, adapter coverage".
 *
 * A plan says a source could not be checked; this says whether the source was ever there. A
 * region nobody built on this machine is listed as that and not left out, because "not built"
 * and "does not exist" are different answers.
 */
import type { Region } from "../api";

const words = (name: string) => name.replace(/_/g, " ");

export function RegionsPanel({ regions }: { regions: Region[] }) {
  if (regions.length === 0) return null;
  return (
    <section className="panel">
      <h2>Regions</h2>
      <ul className="regions">
        {regions.map((region) => (
          <li key={region.name}>{region.built ? <Built region={region} /> : <Bare region={region} />}</li>
        ))}
      </ul>
    </section>
  );
}

function router(region: Region): string {
  if (!region.router) return "no router";
  return region.router_answers ? "router answering" : "router not answering";
}

function Bare({ region }: { region: Region }) {
  return (
    <>
      <strong>{region.name}</strong>{" "}
      <span className="muted small">not built on this machine · {router(region)}</span>
    </>
  );
}

function Built({ region }: { region: Region }) {
  const loaded = region.layers.filter((layer) => layer.loaded).length;
  const unfinished = region.details.filter((step) => !region.steps[step.name]);
  return (
    <details>
      <summary>
        <strong>{region.name}</strong>{" "}
        <span className="muted small">
          {loaded}/{region.layers.length} layers · {router(region)}
        </span>
      </summary>
      <table className="region-layers small">
        <thead>
          <tr>
            <th>Layer</th>
            <th>Rows</th>
            <th>Vintage</th>
          </tr>
        </thead>
        <tbody>
          {region.layers.map((layer) => (
            <tr key={layer.name} className={layer.loaded ? undefined : "absent"}>
              <td>
                {words(layer.name)}
                {layer.resolution && <div className="muted">{layer.resolution}</div>}
              </td>
              {layer.rows !== null ? (
                <>
                  <td className="number">{layer.rows.toLocaleString("en-US")}</td>
                  <td>{layer.vintage ?? "unrecorded"}</td>
                </>
              ) : (
                <td colSpan={2}>
                  {layer.loaded ? layer.note : `not loaded: ${layer.note ?? "no reason given"}`}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
      <ul className="small">
        {region.adapters.map((adapter) => (
          <li key={adapter.kind}>
            {words(adapter.kind)}: {adapter.covered} of {adapter.of} jurisdictions have an adapter
            {adapter.key_missing > 0 && `, ${adapter.key_missing} waiting on a key`}
          </li>
        ))}
        {unfinished.map((step) => (
          <li key={step.name}>
            {words(step.name)} {step.status}: {step.detail}
          </li>
        ))}
        {region.notes.map((note) => (
          <li key={note}>{note}</li>
        ))}
      </ul>
      <p className="muted small">
        Built {region.updated_at?.slice(0, 10) ?? "at an unrecorded time"}
      </p>
    </details>
  );
}
