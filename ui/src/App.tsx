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
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { MapView, type DrawMode, type Selection } from "./components/MapView";
import { Timeline } from "./components/Timeline";
import { EditPanel, obey, routable, selectionAfter, selectionOf, type NamedSelection } from "./components/EditPanel";
import { LayerBar } from "./components/LayerBar";
import { PlanForm } from "./components/PlanForm";
import { StartSlider } from "./components/StartSlider";
import { JudgePanel } from "./components/JudgePanel";
import { ReviewView } from "./components/ReviewView";
import { AttributionPanel } from "./components/AttributionPanel";
import { ChatPane } from "./components/ChatPane";
import {
  ClosedBanner,
  CoveragePanel,
  MetricsPanel,
  NotesPanel,
  TradeOffsPanel,
  WarningsPanel,
} from "./components/Panels";
import { PlansPanel } from "./components/PlansPanel";
import { FeedbackPanel } from "./components/FeedbackPanel";
import { PreferencePanel } from "./components/PreferencePanel";
import { RegionsPanel } from "./components/RegionsPanel";
import { api } from "./api";
import type { FoundAlternatives, Health, JobView, Measured, Plan, PlanSummary, Region } from "./api";
import { askedOptions, passedOver, type Option } from "./lib/alternatives";
import { PLACE_KINDS, type Overlay } from "./lib/layers";
import { requestBody, type RequestForm } from "./lib/request";
import type { Vertex } from "./lib/plan";
import { hasSavedFit } from "./lib/vector";

const POLL_MS = 1500;

/** A set with one member's presence flipped: what a layer switch does. */
function toggled<T>(set: Set<T>, member: T): Set<T> {
  const next = new Set(set);
  if (!next.delete(member)) next.add(member);
  return next;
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

  const savedFit = hasSavedFit(profile);

  // Direct manipulation (scope 10.3). `selection` is a pair of distances and never a
  // segment id: `segment_id` is positional, so an id read before an edit names different
  // ground after one (M11.3), and the write endpoints take metres for that reason.
  const [drawMode, setDrawMode] = useState<DrawMode>(null);
  const [vertices, setVertices] = useState<Vertex[]>([]);
  const [selection, setSelection] = useState<NamedSelection | null>(null);
  const [cursorM, setCursorM] = useState<number | null>(null);
  // Whether a via or an avoid area is followed by what makes the line obey it: a re-route, or a
  // repair of a line the runner brought, which may search for this many minutes.
  const [rerouteAfter, setRerouteAfter] = useState(true);
  const [repairMinutes, setRepairMinutes] = useState("");

  // What the map draws besides the route. The overlays start off: they colour the ground the
  // tiers are read against, so they are there when asked for.
  const [overlays, setOverlays] = useState<Set<Overlay>>(new Set());
  const [places, setPlaces] = useState(
    () => new Set(PLACE_KINDS.filter((each) => each.shown).map((each) => each.kind)),
  );
  const [showPassedOver, setShowPassedOver] = useState(true);
  const [found, setFound] = useState<{ found: FoundAlternatives | null; reason: string | null } | null>(null);
  const [activeOption, setActiveOption] = useState<string | null>(null);
  const passed = useMemo(() => passedOver(plan), [plan]);
  const options = useMemo<Option[]>(
    () => [...askedOptions(found?.found ?? null), ...(showPassedOver ? passed : [])],
    [found, passed, showPassedOver],
  );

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

  const shownId = useRef<string | null>(null);
  const shownPlan = useRef<Plan | null>(null);
  const openPlan = useCallback((id: string) => {
    setError(null);
    setPlanId(id);
    setActiveOption(null);
    // Distances along one plan's line name nothing on another's. The same plan back from an
    // edit keeps them, so that Lock can be followed by Unlock on the same stretch.
    if (shownId.current !== id) {
      setSelection(null);
      setCursorM(null);
    }
    const fresh = shownId.current !== id;
    shownId.current = id;
    api
      .plan(id)
      .then((loaded) => {
        const before = shownPlan.current;
        if (!fresh && before) {
          setSelection((was) => was && selectionAfter(before, loaded, was));
        }
        shownPlan.current = loaded;
        setPlan(loaded);
        // On a phone the list of plans is a long way under the map it opens one on. After
        // the frame that draws it, since the panels it adds move everything below them.
        if (fresh) {
          requestAnimationFrame(() =>
            document.querySelector(".map")?.scrollIntoView({ block: "nearest" }),
          );
        }
      })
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

  useEffect(() => {
    setFound(null);
    if (!plan || !planId) return;
    let current = true;
    api.alternatives
      .read(planId)
      .then((answer) => current && setFound(answer))
      .catch(() => undefined);
    return () => {
      current = false;
    };
  }, [plan, planId]);

  const poll = useCallback(
    (jobId: string, then?: () => void) => {
      if (timer.current !== null) window.clearInterval(timer.current);
      timer.current = window.setInterval(async () => {
        try {
          const view = await api.job(jobId);
          setJob(view);
          if (view.status !== "running") {
            window.clearInterval(timer.current!);
            timer.current = null;
            refreshPlans();
            if (view.plan_id) openPlan(view.plan_id);
            // The second half of a gesture only follows a first half that worked.
            if (then && view.status === "complete") then();
            else setBusy(false);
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

  async function submit(form: RequestForm) {
    setError(null);
    setBusy(true);
    try {
      const view = await api.submit(requestBody(form));
      setJob(view);
      poll(view.job_id);
    } catch (e) {
      setBusy(false);
      setError((e as Error).message);
    }
  }

  /**
   * One path for every gesture.
   *
   * `then` is the re-route or the repair after a via or an avoid area. It goes out as its own job once the
   * first is stored, because that is what the two are on the server: the request is edited
   * whether or not a router answers, and a router that is down must not lose the via.
   *
   * Every refusal the server makes on purpose — a range with no length, a polygon over the
   * cap with its size in square kilometres — arrives as `detail` and is shown as written.
   * A UI that replaced "the polygon covers 11.4 km2, larger than the 4 km2 cap" with
   * "invalid request" would take a sentence a runner can act on and return one they cannot.
   */
  async function edit(send: (id: string) => Promise<JobView>, line = false, clear = false) {
    if (!planId) return;
    setError(null);
    setBusy(true);
    setDrawMode(null);
    setVertices([]);
    try {
      const view = await send(planId);
      setJob(view);
      const follow = line && rerouteAfter;
      const redraw = () => void edit(obey(plan, repairMinutes));
      // With `clear`, a line that is off what was named already is left as it is.
      const unless = async () => {
        const now = await api.plan(planId).catch(() => null);
        if (now?.verify?.results.some((c) => c.name === "off_avoided_ground" && c.status === "passed"))
          setBusy(false);
        else redraw();
      };
      poll(view.job_id, follow ? (clear ? () => void unless() : redraw) : undefined);
    } catch (e) {
      setBusy(false);
      setError((e as Error).message);
    }
  }

  function onVertex(vertex: Vertex) {
    if (drawMode === "via") {
      addVia(`${vertex.lat},${vertex.lng}`);
      return;
    }
    setVertices((current) => [...current, vertex]);
  }

  function addVia(at: string, atM?: number) {
    void edit((id) => api.edit.via(id, atM === undefined ? { at } : { at, at_m: atM }), true);
  }

  /** A stretch, whoever named it: the map, the strip, the two boxes or the list of flags. */
  function select(range: Selection, extend = false) {
    if (!plan) return;
    const both = extend && selection;
    setSelection(
      selectionOf(plan, {
        startM: both ? Math.min(selection.startM, range.startM) : range.startM,
        endM: both ? Math.max(selection.endM, range.endM) : range.endM,
      }),
    );
  }

  /** The same day and hour, so what changes is what the preference changed. */
  function rescoreWithProfile() {
    const day = plan?.request?.date ?? plan?.etas[0]?.slice(0, 10);
    if (day) void edit((id) => api.edit.refresh(id, { date: day, saved_profile: true }));
  }

  function pickOption(key: string | null) {
    setActiveOption(key);
    const option = options.find((each) => each.key === key);
    if (option) select(option);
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
            <PlanForm profile={profile} savedFit={savedFit} busy={busy} onPlan={(form) => void submit(form)} />

            {plan && planId && (
              <EditPanel
                plan={plan}
                busy={busy}
                selection={selection}
                drawMode={drawMode}
                vertices={vertices}
                options={options}
                activeOption={activeOption}
                notes={[...(found?.found?.notes ?? []), ...(found?.reason ? [found.reason] : [])]}
                rerouteAfter={rerouteAfter}
                minutes={repairMinutes}
                onSelect={select}
                onDraw={(next) => {
                  setVertices([]);
                  setDrawMode(next);
                }}
                onVia={addVia}
                onOption={pickOption}
                onRerouteAfter={setRerouteAfter}
                onMinutes={setRepairMinutes}
                onError={setError}
                edit={(send, line) => void edit(send, line)}
              />
            )}

            {plan && planId && (
              <ChatPane
                planId={planId}
                plan={plan}
                selection={selection}
                busy={busy}
                onAct={(proposal) =>
                  // A via or a street to avoid, asked for in words, draws a routed line again
                  // itself. The runner's own only keeps it, and is repaired after it as after a drag.
                  void edit(
                    (id) => api.chat.act(id, proposal),
                    ["via", "avoid"].includes(proposal.operation) && !routable(plan),
                    proposal.operation === "avoid",
                  )
                }
                onProfile={setProfile}
                onSegment={(segment) =>
                  select({
                    startM: segment.cum_start_m,
                    endM: segment.cum_start_m + segment.length_m,
                  })
                }
              />
            )}

            {plan && planId && (
              <FeedbackPanel planId={planId} selection={selection} onProfile={setProfile} />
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
              onStretch={(startM, endM) => select({ startM, endM })}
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
            {plan && <ClosedBanner plan={plan} />}
            <MapView
              plan={plan}
              drawMode={drawMode}
              vertices={vertices}
              selection={selection}
              cursorM={cursorM}
              overlays={overlays}
              places={places}
              options={options}
              activeOption={activeOption}
              canEdit={!busy}
              onPickSegment={select}
              onVertex={onVertex}
              onPickOption={pickOption}
              onDragVia={(vertex, atM) => addVia(`${vertex.lat},${vertex.lng}`, atM)}
            />
            {plan && (
              <LayerBar
                plan={plan}
                overlays={overlays}
                places={places}
                passedOver={passed.length}
                showPassedOver={showPassedOver}
                onOverlay={(overlay) => setOverlays((current) => toggled(current, overlay))}
                onPlace={(kind) => setPlaces((current) => toggled(current, kind))}
                onPassedOver={() => setShowPassedOver((current) => !current)}
              />
            )}
            <Timeline
              plan={plan}
              cursorM={cursorM}
              selection={selection}
              onCursor={setCursorM}
              onSelect={select}
            />
            {plan && (
              <StartSlider
                plan={plan}
                busy={busy}
                onUse={(at) => void edit((id) => api.edit.start(id, { at }))}
              />
            )}
            {plan && (
              <div className="panels">
                <MetricsPanel plan={plan} />
                <TradeOffsPanel tradeOffs={plan.trade_offs ?? []} />
                <WarningsPanel plan={plan} />
                <CoveragePanel entries={plan.coverage?.entries ?? []} />
                <NotesPanel plan={plan} />
                {planId && <AttributionPanel planId={planId} plan={plan} />}
              </div>
            )}
          </main>
        </div>
      )}
    </div>
  );
}
