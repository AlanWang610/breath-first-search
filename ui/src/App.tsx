/**
 * The web UI (scope 10.3), which adds no capability.
 *
 * Every control here calls an endpoint that wraps something `longrun` already does from a
 * shell — that is scope 3.9's rule and the reason this milestone is last. The value the UI
 * adds is *spatial review*: chat is poor at it and the HTML plan sheet is read-only.
 *
 * Three behaviours are worth knowing about before reading the code.
 *
 * **A job never waits on the runner** (ADR 0067). The planner settles a close call itself
 * and the plan lists it under "Close calls the planner settled", so a job only runs,
 * completes or fails, and the panel for it shows events and nothing to answer.
 *
 * **Polling, not a socket.** A plan is seconds to a couple of minutes and the event list is
 * tens of entries, so a 1.5 s poll keeps the server a plain request/response surface that a
 * curl drives as well as a browser. Worth revisiting only if a plan ever streams geometry.
 *
 * **An edit is a job like any other** (M12.2). A lock is instantaneous and a replaced
 * stretch is a full re-score, and both go out as a POST that returns a job id and come back
 * through the same poll. So this file gained one code path, not five, and the plan is
 * reloaded from disk when the job ends rather than patched in memory — the server is the
 * only thing that knows what an edit did to the measurements.
 *
 * **What this file does not hold is a second copy of any rule.** The distances a gesture
 * sends come from `lib/plan`, which is arithmetic the plan already carries; the polygon it
 * sends is unrounded, because rounding at `AREA_PRECISION` has one owner and it is on the
 * server. Every refusal shown below is the server's sentence, verbatim.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { MapView, type DrawMode, type Selection } from "./components/MapView";
import { Timeline } from "./components/Timeline";
import { JudgePanel } from "./components/JudgePanel";
import { ReviewView } from "./components/ReviewView";
import { AttributionPanel } from "./components/AttributionPanel";
import { ChatPane } from "./components/ChatPane";
import { CoveragePanel, MetricsPanel, TradeOffsPanel, WarningsPanel } from "./components/Panels";
import { PlansPanel } from "./components/PlansPanel";
import { PreferencePanel } from "./components/PreferencePanel";
import { RegionsPanel } from "./components/RegionsPanel";
import { api } from "./api";
import type { Health, JobView, Measured, Plan, PlanSummary, Region } from "./api";
import { lineFromVertices, polygonFromVertices, type Vertex } from "./lib/plan";
import {
  effectiveChoice,
  hasSavedFit,
  planBody,
  vectorOptions,
  type VectorChoice,
} from "./lib/vector";

const POLL_MS = 1500;

/**
 * Why a via or an avoid area leaves the line alone, said where the button is rather than
 * only in an event log.
 *
 * `RoutingPolicy` is frozen and resolved once, persisted so that an edit in another
 * process cannot compute a different one. Patching an avoid area into the policy the first
 * half of a line was already drawn under would cost that invariant and buy a line that is
 * half one thing and half another. The honest option is a whole re-route, which is a
 * routing call: the Re-route button (M32), which draws the whole line again through the
 * request as it now stands and re-scores it in the same job.
 */
const FROZEN_POLICY_NOTE =
  "A via point and an avoid area change the request, not the line: the stored route was " +
  "drawn under a routing policy frozen when the plan began. Re-route draws the whole line " +
  "again through them, with the vector it was drawn with, and re-scores it.";

/** Why the button is off for a repaired plan, rather than a button that fails when pressed. */
const NOTHING_TO_ROUTE =
  "This plan has no start and end to route between: a repaired route is your own line.";

function routable(plan: Plan | null): boolean {
  return Boolean(plan?.request?.start && plan.request.end);
}

export default function App() {
  // Two pages, one header. Review answers preference pairs (ADR 0049); it has its own map,
  // because nothing about planning belongs on the page a person chooses between two lines on.
  const [mode, setMode] = useState<"plan" | "review">("plan");
  const [health, setHealth] = useState<Health | null>(null);
  const [regions, setRegions] = useState<Region[]>([]);
  const [profile, setProfile] = useState<Plan["profile"] | null>(null);
  const [summaries, setSummaries] = useState<PlanSummary[]>([]);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [planId, setPlanId] = useState<string | null>(null);
  const [job, setJob] = useState<JobView | null>(null);
  // What a verdict's bounds can name for the plan on screen (ADR 0048). Re-read whenever the
  // plan is: an edit rewrites the stored plan, which makes it a plan nobody has judged.
  const [measured, setMeasured] = useState<Measured | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const [start, setStart] = useState("37.7955,-122.3937");
  const [end, setEnd] = useState("37.7715,-122.4686");
  const [date, setDate] = useState("2026-09-15");
  const [startTime, setStartTime] = useState("08:00");
  // `null` until the person picks: the default follows the profile, which may load after the
  // form renders (lib/vector.ts).
  const [vectorPick, setVectorPick] = useState<VectorChoice | null>(null);
  const savedFit = hasSavedFit(profile);
  const vector = effectiveChoice(vectorPick, savedFit);

  // Direct manipulation (scope 10.3). `selection` is a pair of distances and never a
  // segment id: `segment_id` is positional, so an id read before an edit names different
  // ground after one (M11.3), and the write endpoints take metres for that reason.
  const [drawMode, setDrawMode] = useState<DrawMode>(null);
  const [vertices, setVertices] = useState<Vertex[]>([]);
  const [selection, setSelection] = useState<(Selection & { id: string }) | null>(null);
  const [cursorM, setCursorM] = useState<number | null>(null);

  const timer = useRef<number | null>(null);

  const refreshPlans = useCallback(() => {
    api
      .plans()
      .then(setSummaries)
      .catch(() => setSummaries([]));
  }, []);

  useEffect(() => {
    api
      .health()
      .then(setHealth)
      .catch((e: Error) => setError(e.message));
    api
      .regions()
      .then(setRegions)
      .catch(() => setRegions([]));
    api
      .profile()
      .then(setProfile)
      .catch(() => setProfile(null));
    refreshPlans();
  }, [refreshPlans]);

  const openPlan = useCallback((id: string) => {
    setError(null);
    setPlanId(id);
    api
      .plan(id)
      .then(setPlan)
      .catch((e: Error) => setError(e.message));
  }, []);

  useEffect(() => {
    if (!plan || !planId) {
      setMeasured(null);
      return;
    }
    api
      .measured(planId)
      .then(setMeasured)
      .catch(() => setMeasured(null));
  }, [plan, planId]);

  const poll = useCallback(
    (jobId: string) => {
      if (timer.current !== null) window.clearInterval(timer.current);
      timer.current = window.setInterval(async () => {
        try {
          const view = await api.job(jobId);
          setJob(view);
          if (view.status !== "running") {
            window.clearInterval(timer.current!);
            timer.current = null;
            setBusy(false);
            refreshPlans();
            if (view.plan_id) openPlan(view.plan_id);
          }
        } catch (e) {
          window.clearInterval(timer.current!);
          timer.current = null;
          setBusy(false);
          setError((e as Error).message);
        }
      }, POLL_MS);
    },
    [openPlan, refreshPlans],
  );

  useEffect(
    () => () => {
      if (timer.current !== null) window.clearInterval(timer.current);
    },
    [],
  );

  async function submit() {
    setError(null);
    setBusy(true);
    try {
      const view = await api.submit(planBody({ start, end, date, startTime, vector }));
      setJob(view);
      poll(view.job_id);
    } catch (e) {
      setBusy(false);
      setError((e as Error).message);
    }
  }

  /**
   * One path for all five gestures.
   *
   * Every refusal the server makes on purpose — a range with no length, a polygon over the
   * cap with its size in square kilometres — arrives as `detail` and is shown as written.
   * A UI that replaced "the polygon covers 11.4 km2, larger than the 4 km2 cap" with
   * "invalid request" would take a sentence a runner can act on and return one they cannot.
   */
  async function edit(send: (id: string) => Promise<JobView>) {
    if (!planId) return;
    setError(null);
    setBusy(true);
    setDrawMode(null);
    setVertices([]);
    try {
      const view = await send(planId);
      setJob(view);
      poll(view.job_id);
    } catch (e) {
      setBusy(false);
      setError((e as Error).message);
    }
  }

  function onVertex(vertex: Vertex) {
    if (drawMode === "via") {
      void edit((id) => api.edit.via(id, { at: `${vertex.lat},${vertex.lng}` }));
      return;
    }
    setVertices((current) => [...current, vertex]);
  }

  function useDrawnArea() {
    const polygon = polygonFromVertices(vertices);
    if (!polygon) {
      setError("An avoid area needs at least three corners.");
      return;
    }
    void edit((id) => api.edit.avoid(id, { polygon }));
  }

  function useDrawnLine() {
    const alternative = lineFromVertices(vertices);
    if (!alternative || !selection) {
      setError("Pick a stretch on the map, then click along the line you want instead.");
      return;
    }
    void edit((id) =>
      api.edit.choose(id, {
        start_m: selection.startM,
        end_m: selection.endM,
        alternative,
      }),
    );
  }

  /** A stretch named by distance rather than clicked: a difference between two versions. */
  function selectStretch(startM: number, endM: number) {
    const id = `${(startM / 1000).toFixed(2)}–${(endM / 1000).toFixed(2)} km`;
    setSelection({ id, startM, endM });
  }

  /** The same day and hour, so what changes is what the preference changed. */
  function rescoreWithProfile() {
    const day = plan?.request?.date ?? plan?.etas[0]?.slice(0, 10);
    if (day) void edit((id) => api.edit.refresh(id, { date: day, saved_profile: true }));
  }

  return (
    <div className="app">
      <header className="top">
        <h1>longrun</h1>
        <nav className="tabs" aria-label="Page">
          {(["plan", "review"] as const).map((page) => (
            <button
              key={page}
              className={mode === page ? "tab active" : "tab"}
              aria-pressed={mode === page}
              onClick={() => setMode(page)}
            >
              {page === "plan" ? "Plan" : "Review"}
            </button>
          ))}
        </nav>
        {health && (
          <span className="muted small">
            v{health.version} · router {health.router ?? "not configured"} · fixtures{" "}
            {health.fixtures_present ? health.fixtures : `${health.fixtures} (missing)`}
            {health.offline ? " · offline" : ""}
          </span>
        )}
      </header>

      {error && <div className="error">{error}</div>}

      {mode === "review" ? (
        <ReviewView />
      ) : (
        <div className="layout">
          <aside className="side">
            <section className="panel">
              <h2>Plan a route</h2>
              <label>
                From <input value={start} onChange={(e) => setStart(e.target.value)} />
              </label>
              <label>
                To <input value={end} onChange={(e) => setEnd(e.target.value)} />
              </label>
              <label>
                Date <input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
              </label>
              <label>
                Start{" "}
                <input type="time" value={startTime} onChange={(e) => setStartTime(e.target.value)} />
              </label>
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
              <button onClick={submit} disabled={busy}>
                {busy ? "planning…" : "Plan"}
              </button>
            </section>

            {plan && planId && (
              <section className="panel">
                <h2>Edit this plan</h2>
                {selection ? (
                  <p className="small">
                    {selection.id} · {(selection.startM / 1000).toFixed(2)}–
                    {(selection.endM / 1000).toFixed(2)} km
                  </p>
                ) : (
                  <p className="muted small">Click a segment on the map to select a stretch.</p>
                )}
                <div className="row">
                  <button
                    disabled={busy || !selection}
                    onClick={() =>
                      selection &&
                      void edit((id) =>
                        api.edit.lock(id, {
                          start_m: selection.startM,
                          end_m: selection.endM,
                          reason: "locked on the map",
                        }),
                      )
                    }
                  >
                    Lock
                  </button>
                  <button
                    disabled={busy || !selection}
                    onClick={() =>
                      selection &&
                      void edit((id) =>
                        api.edit.unlock(id, {
                          start_m: selection.startM,
                          end_m: selection.endM,
                          mine: true,
                        }),
                      )
                    }
                    title="Releases locks you set, leaving the loop's own reroute locks standing."
                  >
                    Unlock mine
                  </button>
                  <button
                    disabled={busy || !selection}
                    onClick={() => {
                      setVertices([]);
                      setDrawMode("alternative");
                    }}
                  >
                    Replace this stretch
                  </button>
                </div>
                <div className="row">
                  <button
                    disabled={busy}
                    onClick={() => {
                      setVertices([]);
                      setDrawMode("via");
                    }}
                  >
                    Add a via
                  </button>
                  <button
                    disabled={busy}
                    onClick={() => {
                      setVertices([]);
                      setDrawMode("avoid");
                    }}
                  >
                    Draw an avoid area
                  </button>
                  {drawMode && (
                    <button
                      onClick={() => {
                        setDrawMode(null);
                        setVertices([]);
                      }}
                    >
                      Cancel
                    </button>
                  )}
                </div>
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
                  <button
                    disabled={busy || !routable(plan)}
                    title={routable(plan) ? undefined : NOTHING_TO_ROUTE}
                    onClick={() => void edit((id) => api.edit.reroute(id))}
                  >
                    Re-route
                  </button>
                </div>
                {/* Said at the button, not only in the event log the server writes. */}
                <p className="muted small">{FROZEN_POLICY_NOTE}</p>
                {!routable(plan) && <p className="muted small">{NOTHING_TO_ROUTE}</p>}
              </section>
            )}

            {plan && planId && (
              <ChatPane
                planId={planId}
                plan={plan}
                selection={selection}
                busy={busy}
                onAct={(proposal) => void edit((id) => api.chat.act(id, proposal))}
                onProfile={setProfile}
                onSegment={(segment) =>
                  setSelection({
                    id: segment.id,
                    startM: segment.cum_start_m,
                    endM: segment.cum_start_m + segment.length_m,
                  })
                }
              />
            )}

            {plan && planId && measured && (
              <JudgePanel
                planId={planId}
                measured={measured}
                onRecorded={() => {
                  api
                    .measured(planId)
                    .then(setMeasured)
                    .catch(() => undefined);
                }}
              />
            )}

            {job && (
              <section className="panel">
                <h2>
                  Job <span className="muted">{job.status}</span>
                </h2>
                <ol className="events">
                  {job.events.slice(-8).map((event, index) => (
                    <li key={index} className={event.kind === "failed" ? "bad" : undefined}>
                      {event.message}
                    </li>
                  ))}
                </ol>
              </section>
            )}

            <PlansPanel
              summaries={summaries}
              planId={planId}
              plan={plan}
              busy={busy}
              onOpen={openPlan}
              onRefresh={(body) => void edit((id) => api.edit.refresh(id, body))}
              onStretch={selectStretch}
            />

            <PreferencePanel
              profile={profile}
              plan={plan}
              busy={busy}
              onProfile={setProfile}
              onApply={rescoreWithProfile}
            />
            <RegionsPanel regions={regions} />
          </aside>

          <main className="main">
            <MapView
              plan={plan}
              drawMode={drawMode}
              vertices={vertices}
              selection={selection}
              cursorM={cursorM}
              onPickSegment={(segment) => setSelection(segment)}
              onVertex={onVertex}
            />
            <Timeline plan={plan} cursorM={cursorM} onCursor={setCursorM} />
            {plan && (
              <div className="panels">
                <MetricsPanel plan={plan} />
                <TradeOffsPanel tradeOffs={plan.trade_offs ?? []} />
                <WarningsPanel plan={plan} />
                <CoveragePanel entries={plan.coverage?.entries ?? []} />
                {planId && <AttributionPanel planId={planId} plan={plan} />}
              </div>
            )}
          </main>
        </div>
      )}
    </div>
  );
}
