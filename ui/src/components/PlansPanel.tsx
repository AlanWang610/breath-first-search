/**
 * The plan list (scope 10.3): "stored plans, `refresh_plan`, `route_diff` between versions,
 * export buttons".
 *
 * The three act on the plan that is open, so they sit under it in the list rather than as a
 * column of buttons on every row. A refresh is a job like any edit. A comparison and an
 * export change nothing, so they answer where they were asked.
 */
import { useEffect, useRef, useState } from "react";
import { api, EXPORT_FORMATS } from "../api";
import type { ExportFormat, Plan, PlanDiff, PlanSummary, PlanVersion } from "../api";
import { versionText, whatDiffers } from "../lib/plan";

interface Props {
  summaries: PlanSummary[];
  planId: string | null;
  plan: Plan | null;
  busy: boolean;
  onOpen: (id: string) => void;
  onRefresh: (body: {
    date: string;
    start?: string;
    every?: boolean;
    saved_profile?: boolean;
  }) => void;
  /** Select a stretch of the plan on the map, in metres along it. */
  onStretch: (startM: number, endM: number) => void;
}

const km = (metres: number | null) => (metres === null ? "—" : `${(metres / 1000).toFixed(1)} km`);

export function PlansPanel(props: Props) {
  const { summaries, planId, plan, onOpen } = props;
  return (
    <section className="panel">
      <h2>Stored plans</h2>
      {summaries.length === 0 ? (
        <p className="muted small">Nothing planned yet.</p>
      ) : (
        <ul className="plans">
          {summaries.map((summary) => (
            <li key={summary.plan_id} aria-current={summary.plan_id === planId || undefined}>
              <button className="link" onClick={() => onOpen(summary.plan_id)}>
                {summary.plan_id}
              </button>{" "}
              <span className="muted small">
                {summary.date ?? "—"} · {km(summary.length_m)}
                {summary.trade_offs > 0
                  ? ` · ${summary.trade_offs} close call${summary.trade_offs > 1 ? "s" : ""}`
                  : ""}
              </span>
              {summary.plan_id === planId && plan && <OpenPlan {...props} plan={plan} id={planId} />}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function OpenPlan({
  id,
  plan,
  summaries,
  busy,
  onRefresh,
  onStretch,
}: Props & { id: string; plan: Plan }) {
  const others = summaries.map((s) => s.plan_id).filter((other) => other !== id);
  return (
    <div className="open-plan">
      <Refresh plan={plan} busy={busy} onRefresh={onRefresh} />
      <Compare id={id} plan={plan} others={others} onStretch={onStretch} />
      <Exports id={id} />
    </div>
  );
}

function Refresh({ plan, busy, onRefresh }: Pick<Props, "busy" | "onRefresh"> & { plan: Plan }) {
  const [date, setDate] = useState("");
  const [start, setStart] = useState("");
  const [mine, setMine] = useState(false);
  // The plan's own day and hour, until somebody types. The day is the request's and not the
  // start's: in a window past midnight a 00:30 start belongs to the evening before.
  const first = plan.etas[0] ?? "";
  const day = date || (plan.request?.date ?? first.slice(0, 10));
  return (
    <details>
      <summary>Refresh for a day</summary>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          onRefresh({
            date: day,
            ...(start ? { start } : {}),
            ...(mine ? { saved_profile: true } : {}),
          });
        }}
      >
        <label>
          Day
          <input type="date" required value={day} onChange={(e) => setDate(e.target.value)} />
        </label>
        <label>
          Start
          <input
            type="time"
            value={start || first.slice(11, 16)}
            onChange={(e) => setStart(e.target.value)}
          />
        </label>
        <label className="toggle">
          <input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} />
          use my preferences as saved now
        </label>
        <button type="submit" disabled={busy || !day}>
          Refresh
        </button>
        <p className="muted small">The line stays where it is; what depends on the day is new.</p>
      </form>
    </details>
  );
}

interface Answer {
  plan: Plan;
  chosen: string;
  diff?: PlanDiff;
  error?: string;
}

function Compare({
  id,
  plan,
  others,
  onStretch,
}: {
  id: string;
  plan: Plan;
  others: string[];
  onStretch: Props["onStretch"];
}) {
  const [versions, setVersions] = useState<PlanVersion[]>([]);
  const [against, setAgainst] = useState("");
  // With what was compared: a difference is placed along the side the comparison had on the map.
  const [answer, setAnswer] = useState<Answer | null>(null);
  const asked = useRef(0);

  // Every edit makes a version, and `plan` is replaced whenever one lands.
  useEffect(() => {
    setAgainst("");
    api
      .versions(id)
      .then(setVersions)
      .catch(() => setVersions([]));
  }, [id, plan]);

  const earlier = versions.filter((version) => !version.current && version.readable).reverse();
  const chosen = against || (earlier[0] ? `v${earlier[0].number}` : others[0] ? `p${others[0]}` : "");

  const picked = earlier.find((version) => chosen === `v${version.number}`);

  async function compare() {
    const mine = ++asked.current;
    const other = chosen.slice(1);
    let got: Pick<Answer, "diff" | "error">;
    setAnswer(null);
    try {
      got = { diff: await api.diff(id, chosen.startsWith("v") ? { a: Number(other) } : { other }) };
    } catch (e) {
      got = { error: (e as Error).message };
    }
    // A slow answer does not take the place of a later one.
    if (mine === asked.current) setAnswer({ ...got, plan, chosen });
  }

  // Only while it is about what is on the map and in the box.
  const { diff, error } = answer?.plan === plan && answer.chosen === chosen ? answer : {};

  // With another plan the differences are measured along this one; between versions the
  // second side is the plan on the map.
  const onMap = (span: PlanDiff["spans"][number]): [number, number] =>
    chosen.startsWith("v") ? [span.b_start_m, span.b_end_m] : [span.start_m, span.end_m];

  return (
    <details>
      <summary>
        Compare{" "}
        <span className="muted">
          {earlier.length === 0
            ? "no earlier version"
            : `${earlier.length} earlier version${earlier.length > 1 ? "s" : ""}`}
        </span>
      </summary>
      {chosen === "" ? (
        <p className="muted small">An edit or a refresh keeps the version it replaces.</p>
      ) : (
        <>
          <label>
            This plan with
            <select value={chosen} onChange={(event) => setAgainst(event.target.value)}>
              {earlier.map((version) => (
                <option key={version.number} value={`v${version.number}`}>
                  {versionText(version)}
                </option>
              ))}
              {others.map((other) => (
                <option key={other} value={`p${other}`}>
                  plan {other}
                </option>
              ))}
            </select>
          </label>
          {/* The box cuts a long line off, and five versions can differ in its last word. */}
          {picked && <p className="muted small">{versionText(picked)}</p>}
          <button onClick={() => void compare()}>Compare</button>
        </>
      )}
      {error && (
        <p className="bad small" role="alert">
          {error}
        </p>
      )}
      {diff && (
        <div className="diff small" aria-label="Comparison">
          <p>{whatDiffers(diff)}</p>
          <ul>
            {diff.spans.map((span) => {
              const [from, to] = onMap(span);
              return (
                <li key={`${span.start_m}-${span.b_start_m}`}>
                  <button className="link" onClick={() => onStretch(from, to)}>
                    {(from / 1000).toFixed(2)}–{(to / 1000).toFixed(2)} km
                  </button>
                  : {span.scores.join("; ") || "no scorer differs"}
                </li>
              );
            })}
            {diff.elsewhere && diff.elsewhere.length > 0 && (
              <li>On the rest of the line: {diff.elsewhere.join("; ")}</li>
            )}
          </ul>
          <p>{diff.scorers.length > 0 ? "Over the whole route:" : "No flag differs."}</p>
          <ul>
            {diff.scorers.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </div>
      )}
    </details>
  );
}

const WHAT: Record<ExportFormat, string> = {
  html: "Sheet with maps, to print or keep offline",
  md: "Sheet as text",
  gpx: "Course for any watch or app",
  fit: "Garmin course with turn alerts",
  tcx: "Older watches and training sites",
};

function Exports({ id }: { id: string }) {
  const [said, setSaid] = useState<string[]>([]);
  // The course that one file could not hold, offered again in parts.
  const [cut, setCut] = useState<ExportFormat | null>(null);
  async function save(format: ExportFormat, split = false) {
    setSaid([]);
    setCut(null);
    try {
      const made = await api.exported(id, format, split);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(made.blob);
      link.download = made.name;
      link.click();
      URL.revokeObjectURL(link.href);
      setSaid([`${made.name} saved`, ...made.notes]);
      if (!split && made.notes.some((note) => note.includes("--parts auto"))) setCut(format);
    } catch (e) {
      setSaid([(e as Error).message]);
    }
  }
  return (
    <div className="exports">
      <span className="muted small">Export</span>
      <div className="row">
        {EXPORT_FORMATS.map((format) => (
          <button key={format} title={WHAT[format]} onClick={() => void save(format)}>
            {format.toUpperCase()}
          </button>
        ))}
      </div>
      {said.map((line) => (
        <p key={line} className="muted small" role="status">
          {line}
        </p>
      ))}
      {cut && (
        <button onClick={() => void save(cut, true)}>
          Save the {cut.toUpperCase()} in parts, with every turn
        </button>
      )}
    </div>
  );
}
