/**
 * The timeline strip (scope 10.3): every series against distance, and a cursor on them all.
 *
 * Elevation and flags, temperature and WBGT, shade, minutes to the next water and
 * toilet, daylight, and the clock along the bottom. **One lane each, with its own scale,
 * never two scales on one chart** (ADR 0085): metres, degrees, a share and minutes have no
 * common axis, and a line crossing another one on a double axis means nothing.
 *
 * **A series the plan does not carry is named as not drawn**, rather than leaving a reader
 * to assume the route has no heat on it. That is scope 3.6 at the last surface it can still
 * be lost at. The plan is careful to report `unknown` rather than `absent` all the way from
 * the scorer; a chart that silently omits a missing series undoes that in one step.
 *
 * **An unmeasured stretch is a break, not a line through the middle** (M12). An edit's new
 * ground is read from the terrain model when one is there (ADR 0084), and where it does not
 * reach, the middle of a line is unmeasured. Filtering the nulls out and
 * drawing through the rest puts a straight line across that stretch, and a straight line on
 * an elevation chart reads as flat ground. The gap is named in metres, because a reader
 * should not have to measure a chart to find out how much of it is missing. Every other lane
 * follows the same rule, segment by segment.
 *
 * **M12.7: the strip has a cursor and the map shows where it is.** The distance lives in
 * `App`, because two siblings cannot share state without their parent holding it, and the
 * map reads it as a marker. The strip is a slider to a keyboard and a screen reader: the
 * arrows move the cursor, Shift with them selects a stretch, and what the cursor is over is
 * its value in words. Dragging with a mouse selects the same way; a finger only scrubs,
 * because on a phone the same movement is how the page is scrolled.
 */
import { useLayoutEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { FLAG_KIND, type Plan } from "../api";
import { elevationRuns, flagsBySegment, segmentRange, tierColour, unmeasuredMetres } from "../lib/plan";
import {
  answered,
  distanceTicks,
  etaTicks,
  extent,
  lightRuns,
  linePath,
  measured,
  readingsAt,
  samples,
  stepPath,
  summaryValue,
  tableMarks,
  temperature,
  type Light,
} from "../lib/timeline";
import type { Selection } from "./MapView";

const WIDTH = 1000;
const GAP = 8;
/** How far a press travels along the strip before it is a selection. */
const DRAG_PX = 5;

/** The two categorical slots, validated on this panel's surface (ADR 0085). */
const FIRST = "#338ced";
const SECOND = "#e76624";
const NEUTRAL = "#8b98a5";
const NONE_AHEAD = "#3a2530";

const LIGHT_COLOURS: Record<Light, string> = {
  day: "#c9d4de",
  twilight: "#7f8fa3",
  "dark, lit": "#4b5a78",
  "dark, unlit": "#1c2438",
  "dark, lighting unknown": "#30384a",
};
/** Room for a clock time and a gap, with the first and last pulled in from the edges. */
const TICK_PX = 64;

interface Lane {
  key: string;
  label: string;
  /** The lane's least and greatest value, or what its fills mean. */
  scale: string;
  legend?: { colour: string; text: string }[];
  height: number;
  draw: (top: number, height: number) => ReactNode;
}

export function Timeline({
  plan,
  cursorM,
  selection,
  onCursor,
  onSelect,
}: {
  plan: Plan | null;
  cursorM: number | null;
  selection: Selection | null;
  onCursor: (metres: number | null) => void;
  onSelect: (range: Selection) => void;
}) {
  const svg = useRef<SVGSVGElement | null>(null);
  const press = useRef<{ metres: number; x: number } | null>(null);
  /** Where a Shift-selection began, so the arrows grow and shrink it from the same end. */
  const anchor = useRef<number | null>(null);
  const [lanesBox, setLanesBox] = useState<HTMLDivElement | null>(null);
  const width = useWidth(lanesBox);
  if (!plan || plan.route.points.length < 2) return null;

  const fits = Math.max(1, Math.floor(width / TICK_PX));
  const points = plan.route.points;
  const total = points[points.length - 1].cum_dist_m || 1;
  const x = (metres: number) => (metres / total) * WIDTH;

  const { lanes, missing } = lanesOf(plan, x);
  let below = 0;
  const placed = lanes.map((lane) => {
    const top = below;
    below += lane.height + GAP;
    return { ...lane, top };
  });
  const height = Math.max(1, below - GAP);
  const unmeasured = unmeasuredMetres(points);

  const at = (clientX: number): number | null => {
    const rect = svg.current?.getBoundingClientRect();
    if (!rect || rect.width === 0) return null;
    return Math.min(1, Math.max(0, (clientX - rect.left) / rect.width)) * total;
  };

  const between = (a: number, b: number) => onSelect({ startM: Math.min(a, b), endM: Math.max(a, b) });

  function onMove(event: PointerEvent) {
    const metres = at(event.clientX);
    if (metres === null) return;
    onCursor(metres);
    const from = press.current;
    if (from && Math.abs(event.clientX - from.x) >= DRAG_PX) between(from.metres, metres);
  }

  function onKey(event: KeyboardEvent) {
    const step = Math.max(20, total / 200);
    const here = cursorM ?? 0;
    const moves: Record<string, number> = {
      ArrowRight: here + step,
      ArrowUp: here + step,
      ArrowLeft: here - step,
      ArrowDown: here - step,
      PageUp: here + step * 10,
      PageDown: here - step * 10,
      Home: 0,
      End: total,
    };
    if (event.key === "Escape") {
      onCursor(null);
      return;
    }
    if (!(event.key in moves)) return;
    event.preventDefault();
    const next = Math.min(total, Math.max(0, cursorM === null && !event.shiftKey && event.key.startsWith("Arrow") ? 0 : moves[event.key]));
    if (event.shiftKey) {
      anchor.current ??= here;
      if (anchor.current !== next) between(anchor.current, next);
    } else {
      anchor.current = null;
    }
    onCursor(next);
  }

  const readings = cursorM === null ? null : readingsAt(plan, cursorM);
  const say = (metres: number) =>
    `${(metres / 1000).toFixed(2)} km. ${readingsAt(plan, metres)
      .map(({ label, value }) => `${label} ${value}`)
      .join(", ")}`;

  return (
    <section className="timeline">
      <header>
        <h2>Along the route</h2>
        <span className="muted">
          {(total / 1000).toFixed(1)} km
          {cursorM !== null ? ` · cursor at ${(cursorM / 1000).toFixed(2)} km` : ""}
        </span>
      </header>

      {/* Always there and always the same height: a readout that appeared with the cursor
          would push the strip out from under the pointer that summoned it. */}
      <dl className="readout">
        {(readings ?? readingsAt(plan, 0)).map(({ label, value }) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{readings ? value : "–"}</dd>
          </div>
        ))}
      </dl>

      <div className="strip">
        <div className="lane-labels" style={{ height }}>
          {placed.map((lane) => (
            <div key={lane.key} style={{ top: lane.top, height: lane.height }}>
              <strong>{lane.label}</strong>
              <span>{lane.scale}</span>
              {lane.legend?.map(({ colour, text }) => (
                <span key={text}>
                  <i style={{ background: colour }} />
                  {text}
                </span>
              ))}
            </div>
          ))}
        </div>
        <div className="lanes" ref={setLanesBox}>
          <svg
            ref={svg}
            viewBox={`0 0 ${WIDTH} ${height}`}
            preserveAspectRatio="none"
            style={{ height }}
            role="slider"
            tabIndex={0}
            aria-label="Distance along the route"
            aria-valuemin={0}
            aria-valuemax={Math.round(total)}
            aria-valuenow={Math.round(cursorM ?? 0)}
            aria-valuetext={cursorM === null ? "no cursor; use the arrow keys" : say(cursorM)}
            onPointerDown={(event) => {
              const metres = at(event.clientX);
              if (metres === null) return;
              onCursor(metres);
              if (event.pointerType !== "mouse" || event.button !== 0) return;
              press.current = { metres, x: event.clientX };
              event.currentTarget.setPointerCapture(event.pointerId);
            }}
            onPointerMove={onMove}
            onPointerUp={() => (press.current = null)}
            onPointerCancel={() => (press.current = null)}
            onPointerLeave={(event) => {
              // A lifted finger "leaves" too, and what it was pointing at should stay.
              if (event.pointerType === "mouse") onCursor(null);
            }}
            onBlur={() => (anchor.current = null)}
            onKeyDown={onKey}
          >
            {placed.map((lane) => (
              <g key={lane.key}>
                <rect x={0} y={lane.top} width={WIDTH} height={lane.height} fill="#161b22" />
                {lane.draw(lane.top, lane.height)}
              </g>
            ))}
            {selection && (
              <rect
                className="chosen"
                x={x(selection.startM)}
                width={Math.max(1, x(selection.endM) - x(selection.startM))}
                y={0}
                height={height}
              />
            )}
            {cursorM !== null && (
              <line
                x1={x(cursorM)}
                x2={x(cursorM)}
                y1={0}
                y2={height}
                stroke="#f2f6f9"
                strokeWidth={1}
                vectorEffect="non-scaling-stroke"
              />
            )}
          </svg>
          <Axis ticks={distanceTicks(total, Math.min(8, fits)).map((m) => ({ atM: m, label: `${m / 1000}` }))} total={total} name="km" />
          <Axis ticks={etaTicks(plan, Math.min(7, fits))} total={total} name="ETA" />
        </div>
      </div>

      {unmeasured > 0 && (
        <p className="muted small">
          {(unmeasured / 1000).toFixed(2)} km of this line has no elevation reading — drawn as
          a break, not as flat ground. The terrain model this plan was scored with does not cover
          it.
        </p>
      )}
      {missing.length > 0 && (
        <p className="muted small">
          Not drawn, because this plan does not carry it: {missing.join(", ")}.
        </p>
      )}
      <details className="small">
        <summary>The same as a table</summary>
        <div className="scroll">
          <table className="profile">
            <thead>
              <tr>
                <th>km</th>
                {readingsAt(plan, 0).map(({ label }) => (
                  <th key={label}>{label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {tableMarks(total).map((metres) => (
                <tr key={metres}>
                  <td>{(metres / 1000).toFixed(1)}</td>
                  {readingsAt(plan, metres).map(({ label, value }) => (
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

/** How wide an element is now, in pixels; 0 until it is on the page. */
function useWidth(element: HTMLElement | null): number {
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    if (!element) return;
    setWidth(element.clientWidth);
    const watch = new ResizeObserver(() => setWidth(element.clientWidth));
    watch.observe(element);
    return () => watch.disconnect();
  }, [element]);
  return width;
}

/** Tick labels as HTML: text inside the strip would stretch with it. */
function Axis({ ticks, total, name }: { ticks: { atM: number; label: string }[]; total: number; name: string }) {
  if (ticks.length === 0) return null;
  return (
    <div className="axis" aria-hidden="true">
      <b>{name}</b>
      {ticks.map(({ atM, label }) => (
        <span key={label} style={{ left: `${(atM / total) * 100}%`, translate: atM / total > 0.96 ? "-50%" : undefined }}>
          {label}
        </span>
      ))}
    </div>
  );
}

function lanesOf(plan: Plan, x: (metres: number) => number): { lanes: Lane[]; missing: string[] } {
  const lanes: Lane[] = [];
  const missing: string[] = [];
  const line = (d: string, colour: string, dash?: string) => (
    <path d={d} fill="none" stroke={colour} strokeWidth={2} strokeDasharray={dash} vectorEffect="non-scaling-stroke" />
  );
  const across = (y: number) => `M0,${y.toFixed(1)}H${WIDTH}`;
  /** A value to a height inside a lane, with room for the stroke at both edges. */
  const within = (low: number, high: number, top: number, height: number) => (value: number) =>
    top + height - 5 - ((value - low) / (high - low || 1)) * (height - 10);

  // Elevation, with the flags behind it: the lane every plan has.
  const points = plan.route.points;
  const runs = elevationRuns(points);
  const heights = points.flatMap((p) => (p.ele_m === null ? [] : [p.ele_m]));
  const low = heights.length > 0 ? Math.min(...heights) : 0;
  const high = heights.length > 0 ? Math.max(...heights) : 1;
  if (runs.length === 0) missing.push("elevation");
  const flags = flagsBySegment(plan);
  lanes.push({
    key: "elevation",
    label: "Elevation",
    scale: runs.length === 0 ? "flags only" : `${Math.round(low)}–${Math.round(high)} m`,
    height: 92,
    draw: (top, height) => {
      const y = within(low, high, top, height);
      return (
        <>
          {plan.segments.map((segment) => {
            const worst = flags.get(segment.id)?.[0];
            if (!worst) return null;
            return (
              <rect
                key={segment.id}
                x={x(segmentRange(segment).startM)}
                y={top}
                width={Math.max(1.5, x(segment.length_m))}
                height={height}
                fill={tierColour(worst.tier)}
                opacity={worst.kind === FLAG_KIND.HARD ? 0.95 : 0.5}
              />
            );
          })}
          {/* One polyline per run of measured points, so an unmeasured stretch is a gap. */}
          {runs.map((run, index) => (
            <polyline
              key={index}
              points={run.map((p) => `${x(p.cum_dist_m).toFixed(1)},${y(p.ele_m as number).toFixed(1)}`).join(" ")}
              fill="none"
              stroke="#dfe6ec"
              strokeWidth={2}
              vectorEffect="non-scaling-stroke"
            />
          ))}
        </>
      );
    },
  });

  const air = temperature(plan);
  const wbgt = samples(plan, "heat_stress", "wbgt_c");
  const heat = extent(air, wbgt);
  if (!measured(air)) missing.push("temperature");
  if (!measured(wbgt)) missing.push("WBGT");
  if (heat) {
    // The runner's own thresholds, drawn when the day gets near one: a line far above every
    // reading would flatten the readings to make room for itself.
    const limits = ["soft_threshold_c", "hard_floor_c"]
      .map((key) => summaryValue(plan, "heat_stress", key))
      .filter((value): value is number => value !== null && value <= heat[1] + 2);
    const top_c = Math.max(heat[1], ...limits);
    lanes.push({
      key: "heat",
      label: "Heat",
      scale: `${heat[0].toFixed(0)}–${top_c.toFixed(0)} °C`,
      legend: [
        { colour: FIRST, text: "air" },
        { colour: SECOND, text: "WBGT" },
      ],
      height: 66,
      draw: (top, height) => {
        const y = within(heat[0], top_c, top, height);
        return (
          <>
            {limits.map((limit) => (
              <g key={limit}>{line(across(y(limit)), NEUTRAL, "4 4")}</g>
            ))}
            {line(linePath(air, x, y), FIRST)}
            {line(linePath(wbgt, x, y), SECOND)}
          </>
        );
      },
    });
  }

  const shade = samples(plan, "sun_exposure", "shaded_fraction");
  if (measured(shade)) {
    lanes.push({
      key: "shade",
      label: "Shade",
      // An empty lane is a real answer here, so it is said: no shade is not no reading.
      scale: extent(shade)?.[1] === 0 ? "0%: none at all" : "0–100%",
      height: 44,
      draw: (top, height) => (
        <path d={stepPath(shade, x, (value) => top + height - value * (height - 4), top + height)} fill={NEUTRAL} />
      ),
    });
  } else {
    missing.push("shade");
  }

  const water = samples(plan, "resupply_schedule", "minutes_to_open_water");
  const toilet = samples(plan, "resupply_schedule", "minutes_to_open_toilet");
  if (answered(plan, "resupply_schedule", "minutes_to_open_water")) {
    const longest = Math.max(1, extent(water, toilet)?.[1] ?? 0);
    const none = water.filter((sample) => sample.value === null);
    lanes.push({
      key: "service",
      // Not "open": of most taps and toilets the map has no hours (ADR 0153).
      label: "Next stop",
      // With neither ahead anywhere there is no wait to put a scale on.
      scale: measured(water) || measured(toilet) ? `0–${longest.toFixed(0)} min` : "none ahead",
      legend: [
        { colour: FIRST, text: "water" },
        { colour: SECOND, text: measured(toilet) ? "toilet" : "no toilet" },
        ...(none.length > 0 ? [{ colour: NONE_AHEAD, text: "no water" }] : []),
      ],
      height: 66 + (none.length > 0 ? 14 : 0),
      draw: (top, height) => {
        const y = within(0, longest, top, height);
        return (
          <>
            {none.map(({ startM, endM }) => (
              <rect key={startM} x={x(startM)} width={x(endM) - x(startM) + 0.3} y={top} height={height} fill={NONE_AHEAD} />
            ))}
            {line(linePath(toilet, x, y), SECOND)}
            {line(linePath(water, x, y), FIRST)}
          </>
        );
      },
    });
  } else {
    missing.push("service gaps");
  }

  const light = lightRuns(plan);
  if (light.some((run) => run.light !== null)) {
    const kinds = [...new Set(light.map((run) => run.light))];
    lanes.push({
      key: "light",
      label: "Light",
      scale: kinds.length === 1 ? String(kinds[0]) : "",
      legend:
        kinds.length === 1
          ? undefined
          : kinds.map((kind) => ({
              colour: kind === null ? "#000000" : LIGHT_COLOURS[kind],
              // Short enough for its line of the label column; the readout says it in full.
              text: kind === "dark, lighting unknown" ? "dark, unknown" : (kind ?? "not measured"),
            })),
      height: kinds.length === 1 ? 34 : 18 + 14 * kinds.length,
      draw: (top, height) =>
        light.map((run) =>
          run.light === null ? null : (
            <rect
              key={run.startM}
              x={x(run.startM)}
              width={x(run.endM) - x(run.startM) + 0.3}
              y={top + 4}
              height={height - 8}
              fill={LIGHT_COLOURS[run.light]}
            />
          ),
        ),
    });
  } else {
    missing.push("daylight");
  }

  if (plan.etas.length === 0) missing.push("ETA");
  return { lanes, missing };
}
