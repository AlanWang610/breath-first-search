/**
 * Region status (scope 10.3): "which layers loaded, resolution, adapter coverage".
 *
 * A plan says a source could not be checked; this says whether the source was ever there. A
 * region nobody built on this machine is listed as that and not left out, because "not built"
 * and "does not exist" are different answers.
 *
 * What loaded is the build's record. How old it is today is asked when the page opens, and one
 * that nobody built here is asked about too: its layers may be in the database and plan.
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

/** The one thing worth saying before anybody opens it: something here is past its date. */
function late(region: Region): string {
  const stale = region.now?.sources.filter((each) => each.state === "STALE").length ?? 0;
  if (stale > 0) return ` · ${stale} source${stale > 1 ? "s" : ""} past ${stale > 1 ? "their" : "its"} date`;
  return region.now?.graph === "STALE" ? " · graph behind its streets" : "";
}

function Bare({ region }: { region: Region }) {
  const head = (
    <>
      <strong>{region.name}</strong>{" "}
      <span className="muted small">
        not built on this machine · {router(region)}
        {late(region)}
      </span>
    </>
  );
  if (!region.now?.sources.some((each) => each.state !== "missing")) return head;
  return (
    <details>
      <summary>{head}</summary>
      <Today region={region} />
    </details>
  );
}

function Today({ region }: { region: Region }) {
  if (!region.now) {
    return <p className="small">How old it is today: not known, {region.now_unknown ?? "nobody asked"}.</p>;
  }
  const { asked_on, sources, warnings, graph, graph_detail, renew } = region.now;
  return (
    <>
      <p className="small">How old it is, asked on {asked_on}:</p>
      <ul className="small">
        {warnings.map((each) => (
          <li key={each}>{each}</li>
        ))}
        {sources.map((each) => (
          <li key={each.source} className={each.state === "current" ? undefined : "bad"}>
            {each.text}
          </li>
        ))}
        <li className={graph === "current" ? undefined : "bad"}>
          routing graph: {graph}, {graph_detail}
        </li>
      </ul>
      {renew && (
        <p className="small">
          To renew it: <code>{renew}</code>
        </p>
      )}
    </>
  );
}

function Built({ region }: { region: Region }) {
  const loaded = region.layers.filter((layer) => layer.loaded).length;
  const warnings = region.notes.filter((note) => note.startsWith("warning"));
  const described = region.notes.filter((note) => !note.startsWith("warning"));
  const unfinished = region.details.filter((step) => !region.steps[step.name]);
  return (
    <details>
      <summary>
        <strong>{region.name}</strong>{" "}
        <span className="muted small">
          {loaded}/{region.layers.length} layers · {router(region)}
          {late(region)}
        </span>
      </summary>
      <p className="muted small">
        As built {region.updated_at?.slice(0, 10) ?? "at an unrecorded time"}; how old it is today is below.
      </p>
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
        {warnings.map((note) => (
          <li key={note}>{note}</li>
        ))}
      </ul>
      <Today region={region} />
      {described.length > 0 && (
        <details className="small">
          <summary>Each feed and raster ({described.length})</summary>
          <ul>
            {described.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </details>
      )}
    </details>
  );
}
