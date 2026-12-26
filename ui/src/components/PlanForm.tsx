/**
 * The plan form: every field of a request a person can fill in by hand (scope 6.1, 6.4).
 *
 * Start, end, date and hour are always there; the rest sits under "More", because a request
 * with six constraints on it is the exception and a phone screen is short. What a field
 * means and whether two of them agree is the server's to say: this sends what was typed and
 * shows the refusal as written (`lib/request`).
 */
import { useState } from "react";
import type { AxisTable, Profile } from "../api";
import { overridesOf } from "../lib/profile";
import { startWithNone, today, type RequestForm } from "../lib/request";
import { effectiveChoice, vectorOptions, type VectorChoice } from "../lib/vector";
import { RunPreferences, type Drafts } from "./RunPreferences";

type Fields = Omit<RequestForm, "vector" | "overrides">;

/** Nothing about where: a region is what the machine has built, not a place this page knows. */
const first = (): Fields => ({
  start: "",
  end: "",
  loop: false,
  via: "",
  avoidNames: "",
  date: today(),
  leave: "at",
  startTime: "",
  windowFrom: "06:00",
  windowTo: "09:00",
  distance: "",
  tolerance: "",
  arriveBy: "",
  earliestStart: "",
  totalTime: "",
  minutes: "",
});

export function PlanForm({
  profile,
  savedFit,
  busy,
  onPlan,
}: {
  profile: Profile | null;
  savedFit: boolean;
  busy: boolean;
  onPlan: (form: RequestForm) => void;
}) {
  const [fields, setFields] = useState(first);
  // `null` until the person picks: the default follows the profile, which may load after the
  // form renders (lib/vector.ts).
  const [vectorPick, setVectorPick] = useState<VectorChoice | null>(null);
  const vector = effectiveChoice(vectorPick, savedFit);
  const [run, setRun] = useState<{ table: AxisTable | null; drafts: Drafts }>({ table: null, drafts: {} });
  const asked =
    run.table && profile
      ? overridesOf(run.table.axes, profile, run.drafts)
      : { overrides: {}, problems: [] };
  const set = <K extends keyof Fields>(key: K, value: Fields[K]) =>
    setFields((current) => ({ ...current, [key]: value }));

  return (
    <section className="panel plan-form">
      <h2>Plan a route</h2>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (asked.problems.length === 0) onPlan({ ...fields, overrides: asked.overrides, vector });
        }}
      >
        <label>
          From{" "}
          <input required value={fields.start} placeholder="lat,lon or a place" onChange={(e) => set("start", e.target.value)} />
        </label>
        <label className="choice">
          <input type="checkbox" checked={fields.loop} onChange={(e) => set("loop", e.target.checked)} />
          Loop back to the start
        </label>
        {!fields.loop && (
          <label>
            To{" "}
            <input required value={fields.end} placeholder="lat,lon or a place" onChange={(e) => set("end", e.target.value)} />
          </label>
        )}
        <label>
          Date <input type="date" value={fields.date} onChange={(e) => set("date", e.target.value)} />
        </label>
        <fieldset className="vector" role="radiogroup" aria-label="Leave">
          <legend>Leave</legend>
          {(
            [
              ["at", "at a time"],
              ["between", "any time between"],
            ] as const
          ).map(([value, label]) => (
            <label key={value} className="choice">
              <input
                type="radio"
                name="leave"
                value={value}
                checked={fields.leave === value}
                onChange={() => set("leave", value)}
              />{" "}
              {label}
            </label>
          ))}
        </fieldset>
        {fields.leave === "at" ? (
          <label>
            Start{" "}
            <input type="time" value={fields.startTime} onChange={(e) => set("startTime", e.target.value)} />
            <span className="muted small">{startWithNone(profile?.pacing?.value, fields)}</span>
          </label>
        ) : (
          <div className="pair">
            <label>
              Window from{" "}
              <input type="time" value={fields.windowFrom} onChange={(e) => set("windowFrom", e.target.value)} />
            </label>
            <label>
              Window to{" "}
              <input type="time" value={fields.windowTo} onChange={(e) => set("windowTo", e.target.value)} />
            </label>
            {fields.windowTo && fields.windowTo < fields.windowFrom ? (
              <p className="muted small">Until {fields.windowTo} the next morning.</p>
            ) : null}
          </div>
        )}
        <details className="more">
          <summary>More: distance, places, times</summary>
          <div className="pair">
            <label>
              Distance, km{" "}
              <input value={fields.distance} placeholder="30 or 28-32" onChange={(e) => set("distance", e.target.value)} />
            </label>
            <label>
              Give or take, %{" "}
              <input
                inputMode="decimal"
                value={fields.tolerance}
                placeholder="10"
                onChange={(e) => set("tolerance", e.target.value)}
              />
            </label>
          </div>
          <label>
            Pass through, one a line{" "}
            <textarea rows={2} value={fields.via} onChange={(e) => set("via", e.target.value)} />
          </label>
          <label>
            Stay off these streets, one a line{" "}
            <textarea rows={2} value={fields.avoidNames} onChange={(e) => set("avoidNames", e.target.value)} />
          </label>
          <div className="pair">
            <label>
              Not before{" "}
              <input type="time" value={fields.earliestStart} onChange={(e) => set("earliestStart", e.target.value)} />
            </label>
            <label>
              Arrive by{" "}
              <input type="time" value={fields.arriveBy} onChange={(e) => set("arriveBy", e.target.value)} />
            </label>
          </div>
          <label>
            Total time, H:MM{" "}
            <input value={fields.totalTime} placeholder="5:30" onChange={(e) => set("totalTime", e.target.value)} />
          </label>
          <label>
            Minutes to search{" "}
            <input
              inputMode="decimal"
              value={fields.minutes}
              placeholder="3"
              aria-describedby="minutes-help"
              onChange={(e) => set("minutes", e.target.value)}
            />
          </label>
          <p id="minutes-help" className="muted small">
            How long to look for a better route, 1 to 10. A run of 80 km or more often needs 6.
          </p>
        </details>
        {profile && (
          <RunPreferences
            profile={profile}
            drafts={run.drafts}
            onDrafts={(table, drafts) => setRun({ table, drafts })}
          />
        )}
        <fieldset className="vector" role="radiogroup" aria-label="Draw with">
          <legend>Draw with</legend>
          {vectorOptions(savedFit).map((option) => (
            <label key={option.choice} className="choice">
              <input
                type="radio"
                name="vector"
                value={option.choice}
                checked={vector === option.choice}
                onChange={() => setVectorPick(option.choice)}
              />{" "}
              {option.label}
            </label>
          ))}
        </fieldset>
        {/* Said here too: the section that says it may be closed. */}
        {asked.problems.length > 0 && (
          <p className="bad small">Not planned until this is right, under “Preferences for this run only”: {asked.problems.join(" ")}</p>
        )}
        <button type="submit" disabled={busy}>
          {busy ? "planning…" : "Plan"}
        </button>
      </form>
    </section>
  );
}
