/**
 * The scope 6.3 profile, editable (scope 10.3): "provenance shown; edits are `stated`".
 *
 * It shows the **saved** profile, because that is what a Save writes. The plan on screen
 * keeps the one it was scored with, so when the two differ the panel names the axes and
 * offers to score the plan again rather than leaving a saved preference looking ignored.
 *
 * The safety floors are listed under it as text. There is nothing to edit because there is
 * no key to write: they are not in the profile (scope 6.3), and an axis that would reach past
 * one is refused by the server in a sentence, shown beside the field that asked.
 */
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { Axis, AxisPart, AxisTable, Plan, Profile } from "../api";
import { changeOf, differsFromPlan, draftOf, rebase, type Draft } from "../lib/profile";
import { inferredText } from "../lib/feedback";
import { drawnWithLine } from "../lib/vector";

interface Props {
  profile: Profile | null;
  plan: Plan | null;
  busy: boolean;
  onProfile: (profile: Profile) => void;
  /** Score the open plan again against what is saved. */
  onApply: () => void;
}

export function PreferencePanel({ profile, plan, busy, onProfile, onApply }: Props) {
  const [table, setTable] = useState<AxisTable | null>(null);
  useEffect(() => {
    api
      .axes()
      .then(setTable)
      .catch(() => setTable(null));
  }, []);
  if (!profile || !table) return null;
  const differs = differsFromPlan(table.axes, profile, plan?.profile ?? null);
  return (
    <section className="panel preferences">
      <h2>Preferences</h2>
      {table.axes.map((axis) => (
        <AxisRow key={axis.key} axis={axis} entry={profile[axis.key]!} onProfile={onProfile} />
      ))}
      {/* Measured or fitted, so there is nothing to type; a runner still gets to see them. */}
      {(["pacing", "routing"] as const).map((key) =>
        profile[key] ? (
          <div key={key} className="pref-axis">
            <div className="axis-head">
              <strong>{key === "pacing" ? "Pace" : "Routing"}</strong>
              <Provenance of={profile[key].provenance} />
            </div>
            <p className="muted small">
              {key === "pacing"
                ? "Measured from your runs by longrun ingest-history, or a population curve."
                : `Fitted by longrun tune.${plan ? ` This plan: ${drawnWithLine(plan)}` : ""}`}
            </p>
            <Inferred axis={key} entry={profile[key]} onProfile={onProfile} />
          </div>
        ) : null,
      )}
      {differs.length > 0 && (
        <div className="differs">
          <p className="small">
            This plan was scored before you changed: {differs.join(", ")}.
          </p>
          <button disabled={busy} onClick={onApply}>
            Re-score with my preferences
          </button>
        </div>
      )}
      <h3 className="small">Always flagged, whatever you prefer</h3>
      <ul className="floors small">
        {table.floors.map((floor) => (
          <li key={floor.name}>{floor.text}</li>
        ))}
      </ul>
    </section>
  );
}

function Provenance({ of }: { of: string }) {
  return <span className={`prov prov-${of}`}>{of}</span>;
}

/** What the runner's remarks after runs infer, and the way back (ADR 0095). */
function Inferred({
  axis,
  entry,
  onProfile,
}: {
  axis: string;
  entry: Profile[string];
  onProfile: (profile: Profile) => void;
}) {
  const [said, setSaid] = useState<string | null>(null);
  const lines = inferredText(entry);
  if (lines.length === 0) return null;
  return (
    <div className="inferred small">
      {lines.map((line) => (
        <p key={line}>{line}</p>
      ))}
      <button
        type="button"
        onClick={() =>
          void api
            .undoInferred(axis)
            .then((undone) => onProfile(undone.profile))
            .catch((e: Error) => setSaid(e.message))
        }
      >
        Undo what was inferred
      </button>
      {said && <p className="bad">{said}</p>}
    </div>
  );
}

function AxisRow({
  axis,
  entry,
  onProfile,
}: {
  axis: Axis;
  entry: Profile[string];
  onProfile: (profile: Profile) => void;
}) {
  const [draft, setDraft] = useState<Draft>(() => draftOf(axis, entry));
  const [said, setSaid] = useState<string | null>(null);
  /** What the server said of a value it did save. */
  const [note, setNote] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  // A preference saved from the chat pane, or on another axis, lands here too.
  const stored = useRef(entry);
  useEffect(() => {
    const before = stored.current;
    stored.current = entry;
    setDraft((now) => rebase(axis, before, entry, now));
  }, [axis, entry]);
  const change = changeOf(axis, entry, draft);

  async function save() {
    if (!change || "problem" in change) return;
    setSaving(true);
    setSaid(null);
    setNote(null);
    try {
      const saved = await api.state(axis.key, change.value);
      onProfile(saved.profile);
      setNote(saved.notes[0] ?? null);
    } catch (e) {
      setSaid((e as Error).message);
    }
    setSaving(false);
  }

  return (
    <form
      className="pref-axis"
      aria-label={axis.label}
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
    >
      <div className="axis-head">
        <strong title={axis.help}>{axis.label}</strong>
        <Provenance of={entry.provenance} />
      </div>
      <div className="axis-parts">
        {axis.parts.map((part) => (
          <Control
            key={part.part ?? ""}
            part={part}
            value={draft[part.part ?? ""]!}
            onChange={(value) => {
              setSaid(null);
              setDraft((now) => ({ ...now, [part.part ?? ""]: value }));
            }}
          />
        ))}
      </div>
      {change && (
        <div className="row">
          <button type="submit" disabled={saving || "problem" in change}>
            Save as stated
          </button>
          <button type="button" onClick={() => setDraft(draftOf(axis, entry))}>
            Undo
          </button>
        </div>
      )}
      {(said || (change && "problem" in change)) && (
        <p className="bad small" role="alert">
          {said ?? (change as { problem: string }).problem}
        </p>
      )}
      {note && !change && (
        <p className="small" role="status">
          Saved, but {note}.
        </p>
      )}
      <p className="muted small">{axis.help}</p>
      <Inferred axis={axis.key} entry={entry} onProfile={onProfile} />
    </form>
  );
}

export function Control({
  part,
  value,
  onChange,
}: {
  part: AxisPart;
  value: string | boolean;
  onChange: (value: string | boolean) => void;
}) {
  if (part.control === "toggle") {
    return (
      <label className="toggle">
        <input
          type="checkbox"
          checked={value === true}
          onChange={(event) => onChange(event.target.checked)}
        />
        {part.label}
      </label>
    );
  }
  if (part.control === "choice") {
    return (
      <label>
        {part.label}
        <select value={String(value)} onChange={(event) => onChange(event.target.value)}>
          {part.choices.map((choice) => (
            <option key={choice}>{choice}</option>
          ))}
        </select>
      </label>
    );
  }
  // No `min`/`max`: the browser would block the submit with its own words, and the server's
  // refusal is the one that says which floor the value runs into.
  return (
    <label>
      {part.label}
      {part.unit ? ` (${part.unit})` : ""}
      <input
        type="number"
        step="any"
        value={String(value)}
        onChange={(event) => onChange(event.target.value)}
      />
    </label>
  );
}
