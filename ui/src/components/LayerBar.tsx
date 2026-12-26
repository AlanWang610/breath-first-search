/**
 * What the map is drawing, and the switches for the parts that are optional (scope 10.3).
 *
 * The key and the switches are one row on purpose: a swatch explains a colour at the moment
 * somebody turns it on. An overlay the plan never measured is switched off *and says so*,
 * rather than offering a switch that draws nothing.
 */
import { TIER, type Plan } from "../api";
import {
  countPlaces,
  HOSTILITY_STEPS,
  overlayColours,
  PLACE_KINDS,
  SUN_STEPS,
  UNKNOWN_COLOUR,
  type Overlay,
} from "../lib/layers";
import { tierColour, tierName } from "../lib/plan";

const OVERLAYS: { overlay: Overlay; label: string; steps: { colour: string; label: string }[] }[] = [
  { overlay: "sun", label: "Sun exposure", steps: SUN_STEPS },
  { overlay: "hostility", label: "Traffic hostility", steps: HOSTILITY_STEPS },
];

export function LayerBar({
  plan,
  overlays,
  places,
  passedOver,
  showPassedOver,
  onOverlay,
  onPlace,
  onPassedOver,
}: {
  plan: Plan;
  overlays: Set<Overlay>;
  places: Set<string>;
  /** How many lines the planner scored and did not take. */
  passedOver: number;
  showPassedOver: boolean;
  onOverlay: (overlay: Overlay) => void;
  onPlace: (kind: string) => void;
  onPassedOver: () => void;
}) {
  const counts = countPlaces(plan);
  return (
    <section className="layers" aria-label="Map layers">
      <div className="layer-row">
        {Object.values(TIER).map((tier) => (
          <span key={tier} className="key">
            <i style={{ background: tierColour(tier) }} />
            {tierName(tier)} flag
          </span>
        ))}
      </div>
      <div className="layer-row">
        {OVERLAYS.map(({ overlay, label, steps }) => {
          const drawn = overlayColours(plan, overlay) !== null;
          const on = drawn && overlays.has(overlay);
          return (
            <span key={overlay} className="key">
              <label>
                <input type="checkbox" checked={on} disabled={!drawn} onChange={() => onOverlay(overlay)} />
                {label}
                {!drawn && " (this plan did not measure it)"}
              </label>
              {on &&
                [...steps, { colour: UNKNOWN_COLOUR, label: "unknown" }].map((step) => (
                  <span key={step.colour} className="step">
                    <i style={{ background: step.colour }} />
                    {step.label}
                  </span>
                ))}
            </span>
          );
        })}
        {passedOver > 0 && (
          <label>
            <input type="checkbox" checked={showPassedOver} onChange={onPassedOver} />
            Lines passed over ({passedOver})
          </label>
        )}
      </div>
      <div className="layer-row">
        {PLACE_KINDS.map(({ kind, label, glyph }) => {
          const count = counts.get(kind) ?? 0;
          if (count === 0) return null;
          return (
            <label key={kind}>
              <input type="checkbox" checked={places.has(kind)} onChange={() => onPlace(kind)} />
              <b className="glyph">{glyph}</b>
              {label} ({count})
            </label>
          );
        })}
        {counts.size > 0 && <span className="muted small">Dots when zoomed out, icons close in.</span>}
        {counts.size === 0 && <span className="muted">This plan carries no places to mark.</span>}
      </div>
    </section>
  );
}
