/**
 * The start-time slider (scope 7.7, 10.3): the hours `start_time_optimizer` swept, and what
 * each would mean.
 *
 * Moving it asks nobody anything - every row was measured when the plan was scored - so it
 * is as quick as a slider ought to be. *Using* an hour is the write: it moves the plan's
 * start and re-scores what reads the clock, as an edit like any other.
 *
 * It ranks nothing. The scorer names the coolest hour and the shadiest one and says nothing
 * about which to want, and so does this.
 */
import { useEffect, useState } from "react";
import type { Plan } from "../api";
import { currentRow, limitsBroken, noSweepReason, outcomes, startRows, winner } from "../lib/sweep";
import { clock } from "../lib/timeline";

export function StartSlider({
  plan,
  busy,
  onUse,
}: {
  plan: Plan;
  busy: boolean;
  onUse: (at: string) => void;
}) {
  const rows = startRows(plan);
  const current = currentRow(plan, rows);
  const [picked, setPicked] = useState(current);
  // A new plan, or this one back from a write with another start: sit on its own hour.
  useEffect(() => setPicked(currentRow(plan, startRows(plan))), [plan]);

  if (rows.length === 0) {
    return (
      <section className="start-slider">
        <h2>When to start</h2>
        <p className="muted small">Nothing to slide through: {noSweepReason(plan)}.</p>
      </section>
    );
  }

  const now = plan.etas.length > 0 ? clock(plan.etas[0]) : null;
  const row = rows[Math.min(picked, rows.length - 1)];
  const was = outcomes(rows[current]);
  const broken = limitsBroken(plan, row);
  const marks = [
    { label: "Coolest", at: winner(plan, "coolest_start") },
    { label: "Shadiest", at: winner(plan, "shadiest_start") },
  ];

  return (
    <section className="start-slider">
      <header>
        <h2>When to start</h2>
        <span className="muted">
          {rows[0].start}–{rows[rows.length - 1].start}
          {now ? ` · planned for ${now}` : ""}
        </span>
      </header>
      <div className="slide">
        <input
          type="range"
          min={0}
          max={rows.length - 1}
          step={1}
          value={Math.min(picked, rows.length - 1)}
          aria-label="Start time"
          aria-valuetext={`${row.start}. ${[
            ...broken,
            ...outcomes(row).map(({ label, value }) => `${label} ${value}`),
          ].join(", ")}`}
          onChange={(event) => setPicked(Number(event.target.value))}
        />
        {/* Not an <output>: that is a live region, and the slider already says its own value. */}
        <strong className="hour">{row.start}</strong>
        <button disabled={busy || row.start === now} onClick={() => onUse(row.start)}>
          Start at {row.start}
        </button>
      </div>
      <div className="row">
        {marks.map(({ label, at }) => {
          const index = rows.findIndex((each) => each.start === at);
          if (index === -1) return null;
          return (
            <button key={label} className="link" onClick={() => setPicked(index)}>
              {label}: {at}
              {rows[index].onArrival ? ` (${rows[index].onArrival})` : ""}
            </button>
          );
        })}
      </div>
      {rows.every((each) => limitsBroken(plan, each).length > 0) && (
        <p className="muted small">No start here keeps every time limit you gave.</p>
      )}
      {broken.map((text) => (
        <p key={text} className="bad small">
          {text}
        </p>
      ))}
      <dl className="readout">
        {[{ label: "Finish", value: row.finish || "not measured" }, ...outcomes(row)].map(
          ({ label, value }) => {
            const before = was.find((each) => each.label === label)?.value;
            return (
              <div key={label}>
                <dt>{label}</dt>
                <dd>
                  {value}
                  {before !== undefined && before !== value && (
                    <span className="muted"> (was {before})</span>
                  )}
                </dd>
              </div>
            );
          },
        )}
      </dl>
      <details className="small">
        <summary>Every hour as a table</summary>
        <div className="scroll">
          <table className="profile">
            <thead>
              <tr>
                <th>Start</th>
                <th>Finish</th>
                {was.map(({ label }) => (
                  <th key={label}>{label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((each) => (
                <tr key={each.start}>
                  <td>{each.start}</td>
                  <td>
                    {each.finish}
                    {limitsBroken(plan, each).map((text) => (
                      <span key={text} className="bad">
                        {" "}
                        {text}
                      </span>
                    ))}
                  </td>
                  {outcomes(each).map(({ label, value }) => (
                    <td key={label}>{value}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </section>
  );
}
