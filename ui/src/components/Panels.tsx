/**
 * The read-only panels about the open plan (scope 10.3): metrics, trade-offs, coverage.
 *
 * Every one of these renders an absence as an absence. That is the whole reason they are
 * hand-written rather than a generic JSON viewer: the backend spends real effort keeping
 * "unknown" and "absent" apart — a `detour_ratio` of `null`, a coverage entry with
 * `checked: false` and a reason, a jurisdiction nobody had an adapter for — and a panel
 * that printed `0`, or omitted the row, would throw all of it away at the last step.
 */
import type { CoverageEntry, Plan, TradeOff } from "../api";
import { groundOf, isUnverified, notesOf } from "../lib/coverage";
import { flagText, tierColour, unsaidRouteFlags } from "../lib/plan";
import { drawnWithLine } from "../lib/vector";

function fmt(value: number | null | undefined, digits = 1, suffix = ""): string {
  return value === null || value === undefined ? "not measured" : `${value.toFixed(digits)}${suffix}`;
}

export function MetricsPanel({ plan }: { plan: Plan }) {
  const m = plan.metrics ?? {};
  const fraction = m.fraction_lts3_plus;
  return (
    <section className="panel">
      <h2>Acceptance metrics</h2>
      <dl className="kv">
        <dt>Length</dt>
        {/* The last point's distance: `length_m` is computed on the server and not sent. */}
        <dd>{fmt((plan.route.points[plan.route.points.length - 1]?.cum_dist_m ?? 0) / 1000, 2, " km")}</dd>
        <dt>At LTS 3 or worse</dt>
        <dd>
          {fraction === null || fraction === undefined
            ? "not measured"
            : `${(fraction * 100).toFixed(1)}%`}
        </dd>
        <dt>LTS 4 segments</dt>
        <dd>{m.lts4_count ?? "not measured"}</dd>
        <dt>Detour vs shortest legal</dt>
        {/* `null` is threaded all the way here on purpose. A 1.0 would read as "already
            as short as possible", which is a measurement nobody made. */}
        <dd>{m.detour_ratio === null || m.detour_ratio === undefined ? "not measured" : `${m.detour_ratio.toFixed(3)}×`}</dd>
        {/* ADR 0021's line, until M25 only on the HTML sheet. The metrics above depend on
            it: the same request drawn with a runner's fit is a different line. */}
        <dt>Drawn with</dt>
        <dd className="drawn-with">{drawnWithLine(plan)}</dd>
      </dl>
      {(m.reasons ?? []).map((reason) => (
        <p key={reason} className="muted small">
          {reason}
        </p>
      ))}
    </section>
  );
}

export function TradeOffsPanel({ tradeOffs }: { tradeOffs: TradeOff[] }) {
  if (tradeOffs.length === 0) return null;
  return (
    <section className="panel">
      <h2>Close calls the planner settled</h2>
      {/* ADR 0067: the planner never stops to ask. When two routes come out nearly tied
          it keeps the better by its ranking, and this is where it says so, so nothing
          close is settled silently. The model, where there is one, wrote the sentence. */}
      {tradeOffs.map((trade) => {
        // `option_a` / `option_b`, which is what the plan schema has always dumped. This
        // read `trade.options` from M7 until M12 and threw on every stored plan that had a
        // trade-off, taking the panel's siblings down with it (M12.8).
        const passedOver =
          trade.chosen === trade.option_a
            ? trade.option_b
            : trade.chosen === trade.option_b
              ? trade.option_a
              : null;
        return (
          <div key={trade.segment_id} className="tradeoff">
            <p>
              {trade.chosen && passedOver ? (
                <>
                  Kept <strong>{trade.chosen}</strong> over {passedOver}
                </>
              ) : (
                <>
                  {trade.option_a} or {trade.option_b}
                </>
              )}
            </p>
            <p className="small">{trade.comparison}</p>
          </div>
        );
      })}
      <p className="muted small">
        To run the other one, draw it on the map: select the stretch and use{" "}
        <em>Replace this stretch</em>.
      </p>
    </section>
  );
}

/**
 * What was not checked, and what was checked with something to say about it: a page read by a
 * model and reviewed by nobody (UNVERIFIED), or a source that gives a closure as one point.
 */
export function CoveragePanel({ entries }: { entries: CoverageEntry[] }) {
  const unchecked = entries.filter((entry) => !entry.checked);
  const notes = notesOf(entries);
  return (
    <section className="panel">
      <h2>
        Coverage <span className="muted">{entries.length - unchecked.length}/{entries.length} answered</span>
      </h2>
      {unchecked.length === 0 ? (
        <p className="muted small">Every source this plan asked, answered.</p>
      ) : (
        <ul className="coverage">
          {unchecked.map((entry, index) => (
            <li key={`${entry.source}-${index}`}>
              <strong>{entry.source}</strong>
              {entry.jurisdiction ? <span className="muted"> · {entry.jurisdiction}</span> : null}
              {groundOf(entry) ? <span className="muted"> · {groundOf(entry)}</span> : null}
              {entry.tier ? <span className="muted"> · tier {entry.tier}</span> : null}
              <div className="muted small">{entry.reason ?? "not checked"}</div>
            </li>
          ))}
        </ul>
      )}
      {notes.length > 0 && (
        <>
          <h3>Answered, with a note</h3>
          <ul className="coverage">
            {notes.map((note) => (
              <li key={`${note.source}-${note.tier}-${note.reason}`}>
                <strong>{note.source}</strong>
                {note.tier ? <span className="muted"> · tier {note.tier}</span> : null}
                {note.given ? <span className="muted"> · answered {note.given}</span> : null}
                <div className={isUnverified(note) ? "unverified small" : "muted small"}>{note.reason}</div>
                {note.places.map((place) => (
                  <div className="small" key={place}>
                    {place}
                  </div>
                ))}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

/** How the warning about closed ground begins (`CLOSED_SAID` in `core/plan/warnings.py`). */
const CLOSED_SAID = "DO NOT RUN THIS LINE AS IT IS.";

/** What comes before every other warning (`closed_first`, beside it). */
const SAID_FIRST = [
  "MADE OFFLINE:",
  CLOSED_SAID,
  "This line runs along a road said to be closed",
  "HIGH WATER AT YOUR HOUR",
  "SHUT AT YOUR HOUR",
  "HEAT WAS NOT CHECKED",
  "DANGEROUS TRAFFIC:",
  "DANGEROUS HEAT:",
  "A long way without open water:",
  "Failed check ",
];

const closedGround = (plan: Plan) => (plan.warnings ?? []).filter((text) => text.startsWith(CLOSED_SAID));

/** Above the map: everything under it reads as a run somebody can go on. */
export function ClosedBanner({ plan }: { plan: Plan }) {
  return closedGround(plan).map((text) => (
    <p key={text} className="closed" role="alert">
      {text}
    </p>
  ));
}

/**
 * How the plan was made: what was settled, left out or not looked at. None of it is needed to run
 * the line, or it would be a warning; it was on the printed sheet and nowhere on this page.
 */
export function NotesPanel({ plan }: { plan: Plan }) {
  const notes = [...new Set(plan.manifest?.degradation ?? [])];
  if (notes.length === 0) return null;
  return (
    <section className="panel">
      <h2>How this plan was made</h2>
      <ul className="small">
        {notes.map((note) => (
          <li key={note}>{note}</li>
        ))}
      </ul>
    </section>
  );
}

function Said({ lines }: { lines: string[] }) {
  if (lines.length === 0) return null;
  return (
    <ul>
      {lines.map((line) => (
        <li key={line}>{line}</li>
      ))}
    </ul>
  );
}

export function WarningsPanel({ plan }: { plan: Plan }) {
  // The server's order, which the printed sheet has too; the pacing model's own go after these.
  const first = (plan.warnings ?? []).filter((text) => SAID_FIRST.some((start) => text.startsWith(start)));
  const rest = (plan.warnings ?? []).filter((text) => !first.includes(text));
  // On no segment, so there is nothing on the map to hover: a flood warning is said here or
  // nowhere on the page.
  const whole = unsaidRouteFlags(plan);
  const after = [...(plan.pacing_caveats ?? []), ...rest];
  if (first.length === 0 && after.length === 0 && whole.length === 0) return null;
  return (
    <section className="panel">
      <h2>Warnings</h2>
      <Said lines={first} />
      {whole.length > 0 && (
        <ul className="reasons">
          {whole.map((flag) => (
            <li key={`${flag.reason_code}-${flag.detail}`} style={{ borderColor: tierColour(flag.tier) }}>
              {flagText(plan, flag)}
            </li>
          ))}
        </ul>
      )}
      <Said lines={after} />
    </section>
  );
}
