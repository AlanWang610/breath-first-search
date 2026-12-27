/**
 * Direct manipulation, as controls (scope 10.3): what the map's gestures do, for the parts
 * that need a button, and for anyone not using a pointer.
 *
 * **Everything the map does by hand can be done from here.** A stretch can be typed in
 * kilometres or picked from the flagged ones, and a via can be a coordinate. A canvas has
 * nothing in it to tab to, so without this a keyboard could read a plan and change none.
 */
import { useEffect, useState } from "react";
import { type JobView, type Plan, api } from "../api";
import { deltaText, kmText, type Option } from "../lib/alternatives";
import { minutesOf } from "../lib/request";
import {
  flagsBySegment,
  flagText,
  keptSince,
  lineFromVertices,
  polygonFromVertices,
  segmentRange,
  tierColour,
  tierName,
  type Vertex,
} from "../lib/plan";
import type { DrawMode, Selection } from "./MapView";

/**
 * Why a via or an avoid area does not bend the line by itself, said where the button is.
 *
 * `RoutingPolicy` is frozen and resolved once, persisted so that an edit in another
 * process cannot compute a different one. Patching an avoid area into the policy the first
 * half of a line was already drawn under would cost that invariant and buy a line that is
 * half one thing and half another. The honest option is a whole re-route, which is a
 * routing call - and which the page sends straight after the edit unless told not to.
 */
const FROZEN_POLICY_NOTE =
  "A via point and an avoid area change the request, not the line: the stored route was " +
  "drawn under a routing policy frozen when the plan began. Re-route draws the whole line " +
  "again through them, with the vector it was drawn with, and re-scores it.";

/** The same for a line the runner brought, which has no start and end to draw it again between. */
const YOUR_LINE_NOTE =
  "This route is your own line. A via point and an avoid area are saved with it and do not move " +
  "it. Repair then takes it by the point and off the area where there is a way, looks for better " +
  "ways past what is flagged, and keeps the rest as you brought it. What you locked stays.";

export function routable(plan: Plan | null): boolean {
  return Boolean(plan?.request?.start && plan.request.end);
}

/**
 * What makes the line obey what was asked for on the map: one drawn here is drawn again, and one
 * the runner brought is repaired, because drawing it again would replace it (ADR 0144).
 */
export function obey(plan: Plan | null, minutes = ""): (id: string) => Promise<JobView> {
  return routable(plan) ? (id) => api.edit.reroute(id) : (id) => api.edit.repair(id, minutesOf(minutes));
}

export type NamedSelection = Selection & { id: string };

/** The ids a range covers, as the panel writes them: one, or the first and the last. */
export function selectionOf(plan: Plan, { startM, endM }: Selection): NamedSelection {
  const inside = plan.segments.filter((segment) => {
    const range = segmentRange(segment);
    return range.endM > startM && range.startM < endM;
  });
  const [first, last] = [inside[0]?.id ?? "", inside[inside.length - 1]?.id ?? ""];
  return { startM, endM, id: first === last ? first : `${first} to ${last}` };
}

/**
 * What stays selected when a plan comes back from an edit: the same metres, or, of a way put in,
 * all of it. "Unlock mine" after a way that was longer let go of a part of its lock.
 */
export function selectionAfter(before: Plan, after: Plan, was: NamedSelection): NamedSelection {
  const had = new Set((before.request?.locked ?? []).map((lock) => `${lock.start_m} ${lock.end_m}`));
  const put = (after.request?.locked ?? []).filter(
    (lock) => !had.has(`${lock.start_m} ${lock.end_m}`) && Math.abs(lock.start_m - was.startM) < 2,
  );
  const [first] = put;
  return first ? selectionOf(after, { startM: first.start_m, endM: first.end_m }) : was;
}

const km = (metres: number) => (metres / 1000).toFixed(2);

export function EditPanel({
  plan,
  busy,
  selection,
  drawMode,
  vertices,
  options,
  activeOption,
  notes,
  rerouteAfter,
  minutes,
  onSelect,
  onDraw,
  onVia,
  onOption,
  onRerouteAfter,
  onMinutes,
  onError,
  edit,
}: {
  plan: Plan;
  busy: boolean;
  selection: NamedSelection | null;
  drawMode: DrawMode;
  vertices: Vertex[];
  options: Option[];
  activeOption: string | null;
  /** What the search for other ways said, when it said something. */
  notes: string[];
  /** Whether a re-route, or a repair, follows a via or an area by itself. */
  rerouteAfter: boolean;
  /** How long a repair may search, as typed. */
  minutes: string;
  onSelect: (range: Selection) => void;
  onDraw: (mode: DrawMode) => void;
  onVia: (at: string) => void;
  onOption: (key: string | null) => void;
  onRerouteAfter: (on: boolean) => void;
  onMinutes: (typed: string) => void;
  onError: (message: string) => void;
  /** `line` is true for the edits a re-route or a repair has to follow before they show on the line. */
  edit: (send: (id: string) => Promise<JobView>, line?: boolean) => void;
}) {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [via, setVia] = useState("");
  useEffect(() => {
    setFrom(selection ? km(selection.startM) : "");
    setTo(selection ? km(selection.endM) : "");
  }, [selection]);

  const flags = flagsBySegment(plan);
  const flagged = plan.segments.filter((segment) => flags.has(segment.id));
  const chosen = selection
    ? plan.segments
        .filter((segment) => {
          const range = segmentRange(segment);
          return range.endM > selection.startM + 0.5 && range.startM < selection.endM - 0.5;
        })
        .flatMap((segment) => flags.get(segment.id) ?? [])
        .sort((a, b) => a.tier - b.tier || b.kind - a.kind || b.severity - a.severity)
    : [];
  // One line per reason: twenty segments flagged by one long stretch are one thing to know.
  const reasons = new Map<string, { tier: number; count: number }>();
  for (const flag of chosen) {
    const text = flagText(plan, flag);
    const seen = reasons.get(text);
    if (seen) seen.count += 1;
    else reasons.set(text, { tier: flag.tier, count: 1 });
  }
  const locked = plan.request?.locked ?? [];
  const canRoute = routable(plan);
  const redraw = canRoute ? "Re-route" : "Repair";
  const range = selection && { start_m: selection.startM, end_m: selection.endM };

  function useTyped() {
    const [startM, endM] = [Number(from) * 1000, Number(to) * 1000];
    if (!from || !to || !Number.isFinite(startM) || !Number.isFinite(endM) || endM <= startM) {
      onError("Give a stretch as two distances in kilometres, the first one smaller.");
      return;
    }
    onSelect({ startM, endM });
  }

  function useDrawnArea() {
    const polygon = polygonFromVertices(vertices);
    if (!polygon) {
      onError("An avoid area needs at least three corners.");
      return;
    }
    edit((id) => api.edit.avoid(id, { polygon }), true);
  }

  function useDrawnLine() {
    const alternative = lineFromVertices(vertices);
    if (!alternative || !range) {
      onError("Pick a stretch on the map, then click along the line you want instead.");
      return;
    }
    edit((id) => api.edit.choose(id, { ...range, alternative }));
  }

  return (
    <section className="panel edit-panel">
      <h2>Edit this plan</h2>
      {selection ? (
        <p className="small">
          {selection.id} · {km(selection.startM)}–{km(selection.endM)} km
        </p>
      ) : (
        <p className="muted small">Click a segment on the map to select a stretch.</p>
      )}
      {reasons.size > 0 && (
        <ul className="reasons">
          {[...reasons].slice(0, 6).map(([text, { tier, count }]) => (
            <li key={text} style={{ borderColor: tierColour(tier) }}>
              {text}
              {count > 1 && <span className="muted"> (on {count} segments)</span>}
            </li>
          ))}
          {reasons.size > 6 && <li>and {reasons.size - 6} other reasons</li>}
        </ul>
      )}

      <form
        className="stretch"
        onSubmit={(event) => {
          event.preventDefault();
          useTyped();
        }}
      >
        <label>
          From km <input inputMode="decimal" value={from} onChange={(e) => setFrom(e.target.value)} />
        </label>
        <label>
          To km <input inputMode="decimal" value={to} onChange={(e) => setTo(e.target.value)} />
        </label>
        <button type="submit">Select</button>
      </form>
      {flagged.length > 0 && (
        <label>
          Or a flagged one
          <select
            value=""
            onChange={(event) => {
              const segment = plan.segments.find((each) => each.id === event.target.value);
              if (segment) onSelect(segmentRange(segment));
            }}
          >
            <option value="">{flagged.length} flagged…</option>
            {flagged.map((segment) => {
              const worst = flags.get(segment.id)![0];
              return (
                <option key={segment.id} value={segment.id}>
                  {km(segment.cum_start_m)} km · {tierName(worst.tier)} · {worst.scorer}
                  {keptSince(plan, worst) && " · not checked again"}
                </option>
              );
            })}
          </select>
        </label>
      )}

      <div className="row">
        <button
          disabled={busy || !range}
          onClick={() => range && edit((id) => api.edit.lock(id, { ...range, reason: "locked on the map" }))}
        >
          Lock
        </button>
        <button
          disabled={busy || !range}
          onClick={() => range && edit((id) => api.edit.unlock(id, { ...range, mine: true }))}
          title="Releases locks you set, leaving the loop's own reroute locks standing."
        >
          Unlock mine
        </button>
        <button
          disabled={busy || !range}
          onClick={() => range && edit((id) => api.alternatives.find(id, range))}
          title="Asks the router for other lines past this stretch and scores each one."
        >
          Find other ways
        </button>
        <button disabled={busy || !range} onClick={() => onDraw("alternative")}>
          Replace this stretch
        </button>
      </div>
      {locked.length > 0 && (
        <p className="muted small">
          Locked: {[...new Set(locked.map((each) => `${km(each.start_m)}–${km(each.end_m)} km`))].join(", ")}
        </p>
      )}

      {notes.map((note) => (
        <p key={note} className="muted small">
          {note}
        </p>
      ))}
      {options.length > 0 && (
        <ul className="options">
          {options.map((option) => {
            const active = option.key === activeOption;
            return (
              <li key={option.key} className={active ? "active" : undefined}>
                <button className="link" aria-expanded={active} onClick={() => onOption(active ? null : option.key)}>
                  {option.label} · {kmText(option.startM, option.endM)}
                </button>
                {option.source === "passed over" && <span className="muted"> passed over</span>}
                <div className="small">{deltaText(option)}</div>
                {active && (
                  <>
                    {option.changes.length > 0 && (
                      <ul className="small muted">
                        {option.changes.map((change) => (
                          <li key={change}>{change}</li>
                        ))}
                      </ul>
                    )}
                    <p className="small muted">
                      {option.against && `Goes against what you asked for: ${option.against}. `}
                      {option.without.length > 0
                        ? `Not fully compared: time ran out before ${option.without.join(", ")}.`
                        : option.unscored
                          ? "Not scored: it takes the run off the distance asked for."
                          : option.earlier
                            ? "The line has changed here since this was scored. “Find other ways” scores against the line as it is."
                            : option.better
                              ? "Scores better than the line it replaces."
                              : option.against
                                ? ""
                                : "Scores no better than the line it replaces."}
                    </p>
                    <button
                      disabled={busy}
                      onClick={() =>
                        edit((id) =>
                          api.edit.choose(id, {
                            start_m: option.startM,
                            end_m: option.endM,
                            alternative: option.points.map(([lat, lon]) => `${lat},${lon}`),
                          }),
                        )
                      }
                    >
                      Use {option.label} {option.better ? "" : "anyway "}and lock it
                    </button>
                  </>
                )}
              </li>
            );
          })}
        </ul>
      )}
      <div className="row">
        <button disabled={busy} onClick={() => onDraw("via")}>
          Add a via
        </button>
        <button disabled={busy} onClick={() => onDraw("avoid")}>
          Draw an avoid area
        </button>
        {drawMode && <button onClick={() => onDraw(null)}>Cancel</button>}
      </div>
      <p className="muted small">Or drag the line itself to where it should pass; on a touch screen, hold it first.</p>
      {drawMode === "via" && (
        <form
          className="stretch"
          onSubmit={(event) => {
            event.preventDefault();
            if (via.trim()) onVia(via.trim());
          }}
        >
          <label>
            Or type it, lat,lon <input value={via} onChange={(e) => setVia(e.target.value)} />
          </label>
          <button type="submit" disabled={busy}>
            Use it
          </button>
        </form>
      )}
      {drawMode === "avoid" && (
        <div className="row">
          <button disabled={busy || vertices.length < 3} onClick={useDrawnArea}>
            Use this area ({vertices.length})
          </button>
        </div>
      )}
      {drawMode === "alternative" && (
        <div className="row">
          <button disabled={busy || vertices.length < 2} onClick={useDrawnLine}>
            Use this line ({vertices.length})
          </button>
        </div>
      )}
      <div className="row">
        <button disabled={busy} onClick={() => edit(obey(plan, minutes))}>
          {redraw}
        </button>
        {!canRoute && (
          <label>
            Minutes for the repair{" "}
            <input
              inputMode="decimal"
              value={minutes}
              placeholder="3"
              title="1 to 10. A run of 80 km or more often needs 6."
              onChange={(e) => onMinutes(e.target.value)}
            />
          </label>
        )}
      </div>
      <label className="choice">
        <input type="checkbox" checked={rerouteAfter} onChange={(e) => onRerouteAfter(e.target.checked)} />
        {redraw} straight after a via or an area
      </label>
      {/* Said at the button, not only in the event log the server writes. */}
      <p className="muted small">{canRoute ? FROZEN_POLICY_NOTE : YOUR_LINE_NOTE}</p>
    </section>
  );
}
