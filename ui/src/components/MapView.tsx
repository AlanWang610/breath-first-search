/**
 * The map (scope 10.3): route, flagged segments coloured by tier, markers, and from M12 the
 * gestures that change a plan.
 *
 * **The basemap is a layer, never the style** (ADR 0023). The map always starts from an
 * inline blank style, and the provider `GET /api/basemap` names is added as a raster layer
 * underneath the route. That ordering is the point. The first version took a style *URL*
 * from `VITE_BASEMAP_STYLE`, and a style URL that cannot be fetched leaves MapLibre with no
 * style at all — `load` never fires, so the route never draws either, and a reviewer with no
 * connection gets an empty rectangle. As a layer, a tile that fails to load leaves the dark
 * ground behind it and the route on top, which is the "render fully on a blank ground, treat
 * a basemap as an enhancement" rule M2 wrote for the HTML sheet.
 *
 * The provider is read from the API rather than baked into the bundle, so there is one
 * setting (`LONGRUN_TILE_PROVIDER`) for the map and for `imagery_tile`, and changing it needs
 * a restart rather than a rebuild.
 *
 * **Two lifecycle bugs had to go before any gesture could work**, and they are M12.4.
 *
 * *Handlers closed over the first plan they saw.* They were registered inside the draw
 * effect's `else` branch — the one that runs only when the `segments` source does not exist
 * yet — so they were created once, against the first plan rendered, and never replaced.
 * There was no `instance.off()` anywhere in the file. A read-only map got away with it
 * because the only thing a handler did was show a popup whose text came from the feature.
 * The moment a handler has to *send* a range, it has to send the current plan's.
 *
 * The fix is a single registration at map construction, reading through `latest`, which an
 * effect with no dependency list refreshes after every render. Registering per plan and
 * unregistering in a cleanup would work too and is worse: it churns listeners on every
 * poll tick, and a missed `off()` is then a silent duplicate rather than a loud absence.
 *
 * *`fitBounds` refit on every plan change.* Which is correct when somebody opens a
 * different plan and destroys their work when the same plan comes back from a write — an
 * edit round-trips through a job and a poll, so the first lock a user set would have
 * thrown away the pan they set it from. Fitted once per plan **id** now, with a button for
 * when they want it back. A camera the user moved is state, and a re-render is not a
 * reason to discard state. One nobody has moved since is fitted again when the map changes
 * size, which it does as the first plan opens and its panels take their room.
 *
 * **What else it draws, and in what order** (ADR 0085). Bottom to top: the basemap, the two
 * overlays as bands either side of the line, the route, the selection, other ways past a
 * stretch as dashed lines, places as icons. The overlays sit *beside* the line because the
 * line's own colour is its worst flag's tier, and painting over that would trade one safety
 * reading for another. Places are canvas images on a symbol layer, not DOM markers and not
 * text: this style has no glyphs (`BLANK_STYLE` says why), and a hundred crew points as DOM
 * nodes would each take the clicks meant for the route under them.
 *
 * **A long run seen whole is its line and its flags.** Hundreds of icons drawn over it are all
 * there is to see, so below `NEAR` places are dots under the line, as on the HTML sheet
 * (`sheet.js`), and the worst flags are drawn last. A via stays an icon: the runner put it there.
 *
 * **Dragging the line adds a via.** Only a press that lands on the route starts one, so
 * everywhere else a drag still pans; the press is remembered as a distance, because which
 * pass of an out-and-back was grabbed cannot be told from the point it was dropped on. On
 * a touch screen the line has to be held first, since the same finger pans the map.
 */
import { useEffect, useRef, useState } from "react";
import maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import type { Plan } from "../api";
import { FLAG_KIND } from "../api";
import { deltaText, headline, type Option } from "../lib/alternatives";
import { overlayColours, overlayText, placeText, PLACE_KINDS, type Overlay } from "../lib/layers";
import { attachBasemap } from "./basemap";
import {
  elevationRuns,
  flagsBySegment,
  flagText,
  pointAtDistance,
  segmentRange,
  tierColour,
  worstLast,
  type Vertex,
} from "../lib/plan";

/**
 * The ground everything is drawn on, and the one key it must **not** carry.
 *
 * There is no `glyphs` entry here, and its absence is load-bearing. `glyphs: undefined` was
 * written to say "this style has no fonts", which is true and which is also what leaving the
 * key out says. But a style object is validated as data, not as TypeScript: `glyphs?: string`
 * makes `glyphs: undefined` type-check, while `validateStyle` sees a *present* key whose
 * value is not a string and reports `glyphs: string expected, undefined found`. MapLibre's
 * `Style._load` returns early on any validation error, so `_loaded` never becomes true,
 * `load` never fires and `isStyleLoaded()` is false forever.
 *
 * Everything below hangs off that event. The draw effect's `instance.once("load", draw)`
 * never runs, so there is no `segments` source, no layer, no `fitBounds`; the basemap
 * fetch in `once("load")` never runs, so `/api/basemap` is never called and not even the
 * "No basemap" note appears; and the click and hover handlers, which both begin
 * `if (!instance.getLayer("segments")) return`, silently do nothing. A map with no route, no
 * ground and no explanation — the exact empty rectangle ADR 0023 restructured this file to
 * make impossible, arriving through a key that was supposed to be inert.
 *
 * M15's first browser test is what found it. `tsc` cannot: the property is optional and
 * `undefined` is assignable to it.
 */
export const BLANK_STYLE: maplibregl.StyleSpecification = {
  version: 8,
  sources: {},
  layers: [{ id: "bg", type: "background", paint: { "background-color": "#11151a" } }],
};

/** What a click on the map means right now. `null` is "select a segment". */
export type DrawMode = "via" | "avoid" | "alternative" | null;

export interface Selection {
  startM: number;
  endM: number;
}

const UNFLAGGED = "#c3ced8";
/** Not one of the tiers' colours: an alternative is an offer, not a warning. */
const OPTION_COLOUR = "#63d2b4";
const OPTION_MUTED = "#8b98a5";
const OVERLAY_LAYERS: { overlay: Overlay; offset: number }[] = [
  { overlay: "hostility", offset: -9 },
  { overlay: "sun", offset: 9 },
];
/** The zoom from which places are drawn over the line, about 7 m to a pixel: `sheet.js`'s own. */
const NEAR = 13;
/** How far a press on the line has to travel before it is a drag and not a click. */
const DRAG_PX = 5;
/** How long a finger rests on the line before moving it means the line and not the map. */
const HOLD_MS = 350;

type Collection = Parameters<maplibregl.GeoJSONSource["setData"]>[0];

function segmentFeatures(plan: Plan) {
  const flags = flagsBySegment(plan);
  return worstLast(plan.segments, flags).map((segment) => {
    const own = flags.get(segment.id) ?? [];
    const worst = own[0];
    const { startM, endM } = segmentRange(segment);
    const points = plan.route.points.slice(segment.start_idx, segment.end_idx + 1);
    // Prose, because the hover is where somebody finds out *why* a segment is coloured. A
    // reason code alone tells a developer something and a runner nothing. Every flag on the
    // segment and not only the worst, each with its own tier's colour: the worst paints the
    // line, and a second reason to avoid it is not less true for being outranked.
    const reasons = own.map((flag, index) => ({
      colour: tierColour(flag.tier),
      text: `${index === 0 ? `${segment.id}: ` : ""}${flagText(plan, flag)}`,
    }));
    if (reasons.length === 0) reasons.push({ colour: UNFLAGGED, text: `${segment.id}: nothing flagged` });
    return {
      type: "Feature" as const,
      properties: {
        id: segment.id,
        // Carried on the feature so the click handler needs no lookup — and metres rather
        // than the id, because `segment_id` is positional and an id read before an edit
        // names different ground after one (M11.3).
        start_m: startM,
        end_m: endM,
        flagged: worst ? 1 : 0,
        colour: worst ? tierColour(worst.tier) : UNFLAGGED,
        width: worst ? (worst.kind === FLAG_KIND.HARD ? 7 : 5) : 3,
        // A string: MapLibre hands a nested property back as JSON whatever it was given.
        reasons: JSON.stringify(reasons),
        measured: overlayText(plan, segment.id),
      },
      geometry: {
        type: "LineString" as const,
        coordinates: points.map((p) => [p.lon, p.lat]),
      },
    };
  });
}

/** Each hard flag as a point too. A line needs two different pixels, and a crossing seen from a
 *  whole run away has not got them: MapLibre drops it, and with it the reason not to go there. */
function hardFeatures(plan: Plan): Collection {
  const flags = flagsBySegment(plan);
  return collection(
    worstLast(plan.segments, flags).flatMap((segment) => {
      const worst = flags.get(segment.id)?.[0];
      if (worst?.kind !== FLAG_KIND.HARD) return [];
      const at = plan.route.points[Math.floor((segment.start_idx + segment.end_idx) / 2)];
      return [
        {
          type: "Feature",
          properties: { colour: tierColour(worst.tier) },
          geometry: { type: "Point", coordinates: [at.lon, at.lat] },
        },
      ];
    }),
  );
}

function emptyCollection() {
  return { type: "FeatureCollection" as const, features: [] };
}

function selectionFeature(plan: Plan, selection: Selection | null) {
  if (!selection) return emptyCollection();
  const points = plan.route.points.filter(
    (point) => point.cum_dist_m >= selection.startM && point.cum_dist_m <= selection.endM,
  );
  if (points.length < 2) return emptyCollection();
  return {
    type: "FeatureCollection" as const,
    features: [
      {
        type: "Feature" as const,
        properties: {},
        geometry: {
          type: "LineString" as const,
          coordinates: points.map((p) => [p.lon, p.lat]),
        },
      },
    ],
  };
}

function draftFeature(mode: DrawMode, vertices: Vertex[]) {
  if (vertices.length < 2) return emptyCollection();
  const ring = vertices.map((v) => [v.lng, v.lat]);
  return {
    type: "FeatureCollection" as const,
    features: [
      {
        type: "Feature" as const,
        properties: {},
        geometry:
          mode === "avoid" && vertices.length > 2
            ? { type: "Polygon" as const, coordinates: [[...ring, ring[0]]] }
            : { type: "LineString" as const, coordinates: ring },
      },
    ],
  };
}

function collection(features: unknown[]): Collection {
  return { type: "FeatureCollection", features } as Collection;
}

function overlayFeatures(plan: Plan): Collection {
  return collection(
    OVERLAY_LAYERS.flatMap(({ overlay }) => {
      const colours = overlayColours(plan, overlay);
      if (!colours) return [];
      return plan.segments.map((segment, index) => ({
        type: "Feature",
        properties: { overlay, colour: colours[index] },
        geometry: {
          type: "LineString",
          coordinates: plan.route.points
            .slice(segment.start_idx, segment.end_idx + 1)
            .map((p) => [p.lon, p.lat]),
        },
      }));
    }),
  );
}

/** Places, and the vias the request holds: both are points somebody put on this map. */
function placeFeatures(plan: Plan, shown: Set<string>): Collection {
  const places = (plan.waypoints ?? [])
    .filter((place) => shown.has(place.kind))
    .map((place) => ({
      type: "Feature",
      properties: { kind: place.kind, filled: isFilled(place.kind), text: placeText(place) },
      geometry: { type: "Point", coordinates: [place.position.lon, place.position.lat] },
    }));
  const vias = (plan.request?.via ?? []).map((via, index) => ({
    type: "Feature",
    properties: { kind: "via", filled: true, text: `Via ${index + 1}: the route has to pass through here` },
    geometry: { type: "Point", coordinates: [via.lon, via.lat] },
  }));
  return collection([...places, ...vias]);
}

function optionFeatures(options: Option[], activeKey: string | null): Collection {
  return collection(
    options.map((option) => ({
      type: "Feature",
      properties: {
        key: option.key,
        active: option.key === activeKey ? 1 : 0,
        asked: option.source === "asked" ? 1 : 0,
        text: `${option.label}, ${option.source}: ${deltaText(option)}`,
      },
      geometry: { type: "LineString", coordinates: option.points.map(([lat, lon]) => [lon, lat]) },
    })),
  );
}

/** Light on the dark ground: what the runner drinks and stops at, and the points they set. */
const isFilled = (kind: string) => kind === "water" || kind === "toilet" || kind === "via";

/**
 * One place kind's icon, drawn rather than fetched.
 *
 * A letter in a disc with a dark ring, so kinds differ by shape of the mark and not only by
 * colour, and nothing here needs a font server or a sprite that an offline page cannot get.
 */
function placeIcon(glyph: string, filled: boolean): ImageData | null {
  const size = 44;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  const pen = canvas.getContext("2d");
  if (!pen) return null;
  pen.beginPath();
  pen.arc(size / 2, size / 2, size / 2 - 3, 0, Math.PI * 2);
  pen.fillStyle = filled ? "#f2f6f9" : "#1f2731";
  pen.fill();
  pen.lineWidth = 3;
  pen.strokeStyle = filled ? "#0d1117" : "#f2f6f9";
  pen.stroke();
  pen.fillStyle = filled ? "#0d1117" : "#f2f6f9";
  pen.font = `700 ${glyph.length > 1 ? 17 : 24}px system-ui, sans-serif`;
  pen.textAlign = "center";
  pen.textBaseline = "middle";
  pen.fillText(glyph, size / 2, size / 2 + 1);
  return pen.getImageData(0, 0, size, size);
}

/** The hover: each line of text beside its tier's colour, then anything else under it. */
function popupBody(features: maplibregl.MapGeoJSONFeature[]): HTMLElement | null {
  const body = document.createElement("div");
  const line = (text: string, colour?: string) => {
    const row = document.createElement("div");
    row.className = "reason";
    if (colour) {
      const swatch = document.createElement("span");
      swatch.className = "reason-tier";
      swatch.style.background = colour;
      row.append(swatch);
    }
    row.append(text);
    body.append(row);
  };
  const of = (layer: (id: string) => boolean) => features.find((each) => layer(each.layer.id));
  const segment = of((id) => id === "segments");
  const option = of((id) => id === "options-hit");
  const place = of((id) => id.startsWith("places"));
  if (segment) {
    const reasons = JSON.parse(String(segment.properties.reasons)) as { colour: string; text: string }[];
    for (const { text, colour } of reasons) line(text, colour);
    if (segment.properties.measured) line(String(segment.properties.measured));
  }
  if (option) line(String(option.properties.text), OPTION_COLOUR);
  if (place) line(String(place.properties.text));
  return body.childElementCount > 0 ? body : null;
}

/** Where an option's label goes: part-way along, staggered so parallel lines' labels differ. */
function labelPoint(option: Option, index: number): [number, number] {
  const share = [0.5, 0.35, 0.65, 0.25, 0.75][index % 5];
  return option.points[Math.floor((option.points.length - 1) * share)];
}

export function MapView({
  plan,
  drawMode,
  vertices,
  selection,
  cursorM,
  overlays,
  places,
  options,
  activeOption,
  canEdit,
  onPickSegment,
  onVertex,
  onPickOption,
  onDragVia,
}: {
  plan: Plan | null;
  drawMode: DrawMode;
  vertices: Vertex[];
  selection: Selection | null;
  cursorM: number | null;
  overlays: Set<Overlay>;
  places: Set<string>;
  options: Option[];
  activeOption: string | null;
  /** False while a job runs: a drag dropped then would be an edit to a plan about to change. */
  canEdit: boolean;
  /** `extend` is Shift: grow the selection to take this segment in. */
  onPickSegment: (segment: { id: string; startM: number; endM: number }, extend: boolean) => void;
  onVertex: (vertex: Vertex) => void;
  onPickOption: (key: string) => void;
  onDragVia: (vertex: Vertex, atM: number) => void;
}) {
  const container = useRef<HTMLDivElement | null>(null);
  const map = useRef<maplibregl.Map | null>(null);
  const popup = useRef<maplibregl.Popup | null>(null);
  const cursor = useRef<maplibregl.Marker | null>(null);
  const fittedFor = useRef<string | null>(null);
  /** Whether the camera is still where a fit put it, and nobody has moved it since. */
  const framed = useRef(false);
  /** Whether the style has loaded, which happens once. `isStyleLoaded()` goes false again
   *  whenever a tile is on its way, and `load` does not come a second time. */
  const styled = useRef(false);
  const [basemapNote, setBasemapNote] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  // Set once the sources exist, so an effect that fills one does not have to guess whether
  // the draw effect has run yet - on a first plan it has not until the style has loaded.
  const [ready, setReady] = useState(false);

  // What the once-registered handlers read. Refreshed after *every* render — no dependency
  // list — because the whole point is that a handler never holds a stale plan.
  const now = { plan, drawMode, canEdit, onPickSegment, onVertex, onPickOption, onDragVia };
  const latest = useRef(now);
  useEffect(() => {
    latest.current = now;
  });

  const frame = (instance: maplibregl.Map, of: Plan) => {
    const bounds = new maplibregl.LngLatBounds();
    for (const point of of.route.points) bounds.extend([point.lon, point.lat]);
    instance.fitBounds(bounds, { padding: 48, duration: 0 });
    framed.current = true;
  };

  useEffect(() => {
    if (!container.current || map.current) return;
    const instance = new maplibregl.Map({
      container: container.current,
      style: BLANK_STYLE,
      // The contiguous US, until there is a line to go to.
      center: [-98.6, 39.8],
      zoom: 3.5,
      attributionControl: { compact: false },
    });
    map.current = instance;
    instance.addControl(new maplibregl.NavigationControl(), "top-right");
    popup.current = new maplibregl.Popup({ closeButton: false, closeOnMove: true, maxWidth: "320px", offset: 8 });

    // Map-level rather than layer-scoped, and one handler rather than two. A layer click
    // and a map click both fire for the same press, so a draw mode registered separately
    // would place a vertex *and* select a segment; asking what was under the pointer is
    // the only version with one answer.
    const onClick = (event: maplibregl.MapMouseEvent) => {
      const current = latest.current;
      if (current.drawMode !== null) {
        current.onVertex({ lng: event.lngLat.lng, lat: event.lngLat.lat });
        return;
      }
      if (!instance.getLayer("segments")) return;
      const hits = instance.queryRenderedFeatures(event.point, { layers: ["segments", "options-hit"] });
      // The route wins where the two cross: an option also has a label and a card to press.
      const hit = hits.find((each) => each.layer.id === "segments");
      if (!hit) {
        if (hits[0]) current.onPickOption(String(hits[0].properties.key));
        return;
      }
      const properties = hit.properties ?? {};
      current.onPickSegment(
        {
          id: String(properties.id ?? ""),
          startM: Number(properties.start_m ?? 0),
          endM: Number(properties.end_m ?? 0),
        },
        event.originalEvent.shiftKey,
      );
    };

    // A drag that began on the line. `atM` is the grabbed point's own distance along the
    // route, and the two neighbours are only there to draw the band being pulled.
    let grab: { atM: number; x: number; y: number; moved: boolean; ends: number[][] } | null = null;
    let hold: number | null = null;

    const grabbed = (point: maplibregl.Point) => {
      const current = latest.current;
      if (current.drawMode !== null || !current.canEdit || !current.plan) return null;
      if (!instance.getLayer("segments")) return null;
      const hit = instance.queryRenderedFeatures(point, { layers: ["segments"] })[0];
      if (!hit) return null;
      const [from, to] = [Number(hit.properties.start_m), Number(hit.properties.end_m)];
      let best: { atM: number; gap: number } | null = null;
      for (const each of current.plan.route.points) {
        if (each.cum_dist_m < from || each.cum_dist_m > to) continue;
        const at = instance.project([each.lon, each.lat]);
        const gap = Math.hypot(at.x - point.x, at.y - point.y);
        if (best === null || gap < best.gap) best = { atM: each.cum_dist_m, gap };
      }
      if (best === null) return null;
      const { atM } = best;
      const ends = [atM - 250, atM + 250]
        .map((metres) => pointAtDistance(current.plan!.route.points, metres))
        .flatMap((each) => (each ? [[each.lon, each.lat]] : []));
      return { atM, x: point.x, y: point.y, moved: false, ends };
    };

    const drawGrab = (at: maplibregl.LngLat | null) => {
      const source = instance.getSource("grab") as maplibregl.GeoJSONSource | undefined;
      if (!source) return;
      if (!grab || !at) {
        source.setData(emptyCollection());
        return;
      }
      const here = [at.lng, at.lat];
      const feature = (geometry: unknown) => ({ type: "Feature", properties: {}, geometry });
      source.setData(
        collection([
          feature({ type: "LineString", coordinates: [grab.ends[0], here, grab.ends[1]] }),
          feature({ type: "Point", coordinates: here }),
        ]),
      );
    };

    const letGo = () => {
      if (hold !== null) window.clearTimeout(hold);
      hold = null;
      grab = null;
      drawGrab(null);
      setDragging(false);
      instance.dragPan.enable();
    };

    const pull = (event: maplibregl.MapMouseEvent | maplibregl.MapTouchEvent) => {
      if (!grab) return;
      if (!grab.moved && Math.hypot(event.point.x - grab.x, event.point.y - grab.y) < DRAG_PX) return;
      grab.moved = true;
      setDragging(true);
      popup.current?.remove();
      instance.getCanvas().style.cursor = "grabbing";
      drawGrab(event.lngLat);
    };

    const drop = (event: maplibregl.MapMouseEvent | maplibregl.MapTouchEvent) => {
      const done = grab;
      letGo();
      if (!done?.moved) return;
      latest.current.onDragVia({ lng: event.lngLat.lng, lat: event.lngLat.lat }, done.atM);
    };

    const onDown = (event: maplibregl.MapMouseEvent) => {
      // Shift and Ctrl are MapLibre's own box-zoom and rotate, and Shift-click extends.
      const { button, shiftKey, ctrlKey } = event.originalEvent;
      if (button !== 0 || shiftKey || ctrlKey) return;
      grab = grabbed(event.point);
      // Stops the pan this press would have begun, and nothing else: a press that never
      // moves is still a click, which is how a segment is selected.
      if (grab) event.preventDefault();
    };

    const onTouchStart = (event: maplibregl.MapTouchEvent) => {
      letGo();
      if (event.points.length !== 1) return;
      const held = grabbed(event.point);
      if (!held) return;
      hold = window.setTimeout(() => {
        hold = null;
        grab = held;
        setDragging(true);
        instance.dragPan.disable();
      }, HOLD_MS);
    };

    const onTouchMove = (event: maplibregl.MapTouchEvent) => {
      // Moved before the hold was up: it is a pan, and MapLibre is already doing it.
      if (hold !== null) window.clearTimeout(hold);
      hold = null;
      pull(event);
    };

    // The window's rather than the canvas's: letting go outside the map, or pressing Escape
    // while the focus is anywhere, has to end the drag too.
    const onWindowUp = (event: MouseEvent) => {
      if (grab && !instance.getCanvasContainer().contains(event.target as Node)) letGo();
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && grab) letGo();
    };

    const onMove = (event: maplibregl.MapMouseEvent) => {
      if (grab) {
        pull(event);
        return;
      }
      if (latest.current.drawMode !== null || !instance.getLayer("segments")) {
        instance.getCanvas().style.cursor = latest.current.drawMode ? "crosshair" : "";
        popup.current?.remove();
        return;
      }
      // An option's label says its own numbers; a popup over it would hide them.
      if ((event.originalEvent.target as Element).closest(".option-label")) {
        popup.current?.remove();
        return;
      }
      const hits = instance.queryRenderedFeatures(event.point, {
        layers: ["segments", "options-hit", "places-far", "places-crowded", "places", "places-via"],
      });
      const body = popupBody(hits);
      if (!body) {
        instance.getCanvas().style.cursor = "";
        popup.current?.remove();
        return;
      }
      instance.getCanvas().style.cursor = "pointer";
      popup.current?.setLngLat(event.lngLat).setDOMContent(body).addTo(instance);
    };

    // Only a person's own movement has an event behind it; a fit has none.
    const onMoveStart = (event: { originalEvent?: Event }) => {
      if (event.originalEvent) framed.current = false;
    };
    const onResize = () => {
      const current = latest.current.plan;
      if (framed.current && current) frame(instance, current);
    };

    instance.on("movestart", onMoveStart);
    // MapLibre starts a slow wheel's zoom from a timer, with no event behind it.
    instance.on("wheel", () => (framed.current = false));
    instance.on("resize", onResize);
    instance.on("click", onClick);
    instance.on("mousemove", onMove);
    instance.on("mousedown", onDown);
    instance.on("mouseup", drop);
    instance.on("touchstart", onTouchStart);
    instance.on("touchmove", onTouchMove);
    instance.on("touchend", drop);
    instance.on("touchcancel", letGo);
    window.addEventListener("mouseup", onWindowUp);
    window.addEventListener("keydown", onKey);

    instance.once("load", () => {
      styled.current = true;
      attachBasemap(instance, {
        // Underneath the route if the route is already drawn, at the bottom otherwise.
        beneath: () => (instance.getLayer("areas") ? "areas" : undefined),
        note: setBasemapNote,
        stillCurrent: () => map.current === instance,
      });
    });
    return () => {
      // Explicit, although `remove()` would take them with it. React 18's StrictMode runs
      // an effect twice in development, so a cleanup that leaves listeners behind makes
      // the second registration a silent duplicate — every gesture fired twice, which in
      // M12 means two vias for one click.
      instance.off("movestart", onMoveStart);
      instance.off("resize", onResize);
      instance.off("click", onClick);
      instance.off("mousemove", onMove);
      instance.off("mousedown", onDown);
      instance.off("mouseup", drop);
      instance.off("touchstart", onTouchStart);
      instance.off("touchmove", onTouchMove);
      instance.off("touchend", drop);
      instance.off("touchcancel", letGo);
      window.removeEventListener("mouseup", onWindowUp);
      window.removeEventListener("keydown", onKey);
      if (hold !== null) window.clearTimeout(hold);
      popup.current?.remove();
      cursor.current?.remove();
      map.current?.remove();
      map.current = null;
      styled.current = false;
    };
  }, []);

  useEffect(() => {
    const instance = map.current;
    if (!instance || !plan || plan.route.points.length < 2) return;

    const draw = () => {
      const data = { type: "FeatureCollection" as const, features: segmentFeatures(plan) };
      const existing = instance.getSource("segments") as maplibregl.GeoJSONSource | undefined;
      if (existing) {
        existing.setData(data);
      } else {
        // Bottom to top, and the order is the module docstring's.
        const line = { "line-cap": "round", "line-join": "round" } as const;
        for (const source of ["areas", "overlays", "hard", "options", "places", "grab"]) {
          instance.addSource(source, { type: "geojson", data: emptyCollection() });
        }
        instance.addLayer({
          id: "areas",
          type: "fill",
          source: "areas",
          paint: { "fill-color": "#d1495b", "fill-opacity": 0.12, "fill-outline-color": "#d1495b" },
        });
        instance.addLayer({
          id: "places-far",
          type: "circle",
          source: "places",
          maxzoom: NEAR,
          filter: ["!=", ["get", "kind"], "via"],
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["zoom"], 8, 1.5, NEAR, 3.5],
            "circle-color": ["case", ["get", "filled"], "#f2f6f9", OPTION_MUTED],
          },
        });
        for (const { overlay, offset } of OVERLAY_LAYERS) {
          instance.addLayer({
            id: `overlay-${overlay}`,
            type: "line",
            source: "overlays",
            filter: ["==", ["get", "overlay"], overlay],
            layout: { "line-join": "round", visibility: "none" },
            paint: { "line-color": ["get", "colour"], "line-width": 6, "line-offset": offset },
          });
        }
        // No tolerance: with the default one a segment shorter than a pixel is left out, and a
        // long run seen whole is a line with holes in it.
        instance.addSource("segments", { type: "geojson", data, tolerance: 0 });
        // An unflagged stretch is a thin grey line, and on aerial imagery it needs an edge.
        instance.addLayer({
          id: "segments-edge",
          type: "line",
          source: "segments",
          layout: line,
          paint: { "line-color": "#0d1117", "line-width": ["+", ["get", "width"], 3] },
        });
        instance.addLayer({
          id: "segments",
          type: "line",
          source: "segments",
          layout: { "line-cap": "round", "line-join": "round" },
          paint: { "line-color": ["get", "colour"], "line-width": ["get", "width"] },
        });
        instance.addLayer({
          id: "hard-far",
          type: "circle",
          source: "hard",
          maxzoom: NEAR,
          paint: { "circle-color": ["get", "colour"], "circle-radius": 3.5 },
        });
        instance.addSource("selection", { type: "geojson", data: emptyCollection() });
        instance.addLayer({
          id: "selection",
          type: "line",
          source: "selection",
          layout: { "line-cap": "round", "line-join": "round" },
          paint: { "line-color": "#f2f6f9", "line-width": 3, "line-dasharray": [1, 1.4] },
        });
        instance.addLayer({
          id: "options",
          type: "line",
          source: "options",
          layout: { "line-join": "round" },
          paint: {
            "line-color": [
              "case",
              ["any", ["==", ["get", "active"], 1], ["==", ["get", "asked"], 1]],
              OPTION_COLOUR,
              OPTION_MUTED,
            ],
            "line-width": ["case", ["==", ["get", "active"], 1], 5, 3],
            "line-dasharray": [2, 1.6],
          },
        });
        // A dash is mostly gaps, and a pointer over a gap is still over the line.
        instance.addLayer({
          id: "options-hit",
          type: "line",
          source: "options",
          layout: line,
          paint: { "line-color": "#000000", "line-opacity": 0, "line-width": 14 },
        });
        for (const { kind, glyph } of [...PLACE_KINDS, { kind: "via", glyph: "V" }]) {
          const image = placeIcon(glyph, isFilled(kind));
          if (image) instance.addImage(`place-${kind}`, image, { pixelRatio: 2 });
        }
        // Two layers because `icon-allow-overlap` is one value per layer. A crew point every
        // parking lot is a crowd, and thinning it by zoom loses nothing; a tap hidden under
        // another icon is a tap the runner is not told about.
        const crowded = ["in", ["get", "kind"], ["literal", ["crew", "food"]]];
        const via = ["==", ["get", "kind"], "via"];
        instance.addLayer({
          id: "places-crowded",
          type: "symbol",
          source: "places",
          minzoom: NEAR,
          filter: crowded as maplibregl.FilterSpecification,
          layout: { "icon-image": ["concat", "place-", ["get", "kind"]], "icon-size": 0.8 },
        });
        for (const [id, minzoom, filter] of [
          ["places", NEAR, ["!", ["any", crowded, via]]],
          ["places-via", 0, via],
        ] as const) {
          instance.addLayer({
            id,
            type: "symbol",
            source: "places",
            minzoom,
            filter: filter as maplibregl.FilterSpecification,
            layout: {
              "icon-image": ["concat", "place-", ["get", "kind"]],
              "icon-allow-overlap": true,
              "icon-size": ["interpolate", ["linear"], ["zoom"], 11, 0.55, 14, 1],
            },
          });
        }
        instance.addLayer({
          id: "grab-line",
          type: "line",
          source: "grab",
          paint: { "line-color": "#f2f6f9", "line-width": 3 },
        });
        instance.addLayer({
          id: "grab-point",
          type: "circle",
          source: "grab",
          filter: ["==", ["geometry-type"], "Point"],
          paint: {
            "circle-radius": 8,
            "circle-color": "#f2f6f9",
            "circle-stroke-color": "#0d1117",
            "circle-stroke-width": 2,
          },
        });
        instance.addSource("draft", { type: "geojson", data: emptyCollection() });
        instance.addLayer({
          id: "draft-fill",
          type: "fill",
          source: "draft",
          paint: { "fill-color": "#d1495b", "fill-opacity": 0.18 },
          filter: ["==", ["geometry-type"], "Polygon"],
        });
        instance.addLayer({
          id: "draft-line",
          type: "line",
          source: "draft",
          paint: { "line-color": "#d1495b", "line-width": 2 },
        });
        setReady(true);
      }

      // Once per plan **id**, never per plan object. See the module docstring: a write
      // round-trips through a job and a poll, so refitting here would throw away the pan
      // the user made the edit from.
      if (fittedFor.current !== plan.id) {
        frame(instance, plan);
        fittedFor.current = plan.id;
      }
    };

    if (styled.current) {
      draw();
      return;
    }
    instance.once("load", draw);
    return () => {
      instance.off("load", draw);
    };
  }, [plan]);

  useEffect(() => {
    const instance = map.current;
    const source = instance?.getSource("selection") as maplibregl.GeoJSONSource | undefined;
    if (!instance || !source || !plan) return;
    source.setData(selectionFeature(plan, selection));
  }, [plan, selection]);

  useEffect(() => {
    const instance = map.current;
    const source = instance?.getSource("draft") as maplibregl.GeoJSONSource | undefined;
    if (!instance || !source) return;
    source.setData(draftFeature(drawMode, vertices));
  }, [drawMode, vertices]);

  const fill = (source: string, data: Collection) =>
    (map.current?.getSource(source) as maplibregl.GeoJSONSource | undefined)?.setData(data);

  useEffect(() => {
    if (!ready || !plan) return;
    fill("overlays", overlayFeatures(plan));
    fill("hard", hardFeatures(plan));
    fill("areas", collection(plan.request?.avoid_polygons ?? []));
  }, [plan, ready]);

  useEffect(() => {
    if (ready && plan) fill("places", placeFeatures(plan, places));
  }, [plan, places, ready]);

  useEffect(() => {
    if (!ready) return;
    for (const { overlay } of OVERLAY_LAYERS) {
      const shown = overlays.has(overlay) ? "visible" : "none";
      map.current?.setLayoutProperty(`overlay-${overlay}`, "visibility", shown);
    }
  }, [overlays, ready]);

  // Labels are real buttons in DOM markers: the style has no fonts to draw text with, and a
  // button is what makes an option reachable without a pointer.
  useEffect(() => {
    const instance = map.current;
    if (!ready || !instance) return;
    fill("options", optionFeatures(options, activeOption));
    const labels = options.flatMap((option, index) => {
      if (option.source === "passed over" && option.key !== activeOption) return [];
      const element = document.createElement("button");
      element.type = "button";
      element.className = option.key === activeOption ? "option-label active" : "option-label";
      const deltas = document.createElement("span");
      deltas.textContent = ` ${headline(option)}`;
      element.append(option.label, deltas);
      // Named here because MapLibre calls any marker without a name "Map marker".
      element.setAttribute("aria-label", `${option.label} ${deltaText(option)}`);
      element.setAttribute("aria-pressed", String(option.key === activeOption));
      element.addEventListener("click", (event) => {
        event.stopPropagation();
        latest.current.onPickOption(option.key);
      });
      const [lat, lon] = labelPoint(option, index);
      return [new maplibregl.Marker({ element, anchor: index % 2 === 0 ? "bottom" : "top" }).setLngLat([lon, lat]).addTo(instance)];
    });
    return () => labels.forEach((label) => label.remove());
  }, [options, activeOption, ready]);

  // M12.7: the timeline's cursor, as a place on the map. Nearest sampled point, which is
  // `edits.distance_along`'s rule — interpolating would be the UI drawing geometry the
  // backend never did.
  useEffect(() => {
    const instance = map.current;
    if (!instance) return;
    const point = plan && cursorM !== null ? pointAtDistance(plan.route.points, cursorM) : null;
    if (!point) {
      cursor.current?.remove();
      cursor.current = null;
      return;
    }
    if (!cursor.current) cursor.current = new maplibregl.Marker({ color: "#f2f6f9", scale: 0.7 });
    cursor.current.setLngLat([point.lon, point.lat]).addTo(instance);
  }, [plan, cursorM]);

  const gaps = plan ? plan.route.points.length - elevationRuns(plan.route.points).flat().length : 0;

  return (
    <div className="map">
      <div ref={container} className="map-canvas" />
      {!plan && <div className="map-empty">Plan a route, or pick one from the list.</div>}
      {plan && (
        <button
          className="map-fit"
          onClick={() => {
            if (map.current) frame(map.current, plan);
          }}
        >
          Fit to route
        </button>
      )}
      {drawMode && (
        <div className="map-mode">
          {drawMode === "via" && "Click where the route should pass through."}
          {drawMode === "avoid" && `Click to outline an area to stay out of (${vertices.length}).`}
          {drawMode === "alternative" &&
            `Click along the line you want instead (${vertices.length}).`}
        </div>
      )}
      {dragging && (
        <div className="map-mode">Let go where the route should pass through. Esc puts it back.</div>
      )}
      {basemapNote && <div className="map-note">{basemapNote}</div>}
      {gaps > 0 && (
        <div className="map-note">
          {gaps} point(s) on this line have no elevation reading: the terrain model does not
          cover them.
        </div>
      )}
    </div>
  );
}
