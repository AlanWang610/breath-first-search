"""The plan sheet as one self-contained HTML file (scope 9).

Scope §9 asks for "a self-contained HTML file (embedded MapLibre map, elevation profile,
flagged segments with IDs, alternatives as dashed lines, **no server required**)". From M2 to
M33 this module read those as in tension and drew an SVG instead: a map meant a script from a
CDN and tiles from somebody. Neither follows (ADR 0082). **The library is in the file**, as
text, and **the style names no tiles**, so the map draws the plan's own lines on a plain
ground with no network at all. A street background is one checkbox away, off until asked for,
and labelled as the one thing here that needs a connection.

**The SVG is still drawn, always.** It is what is on the page until the map has loaded, what
stays in a browser with no WebGL or no scripts, and what prints.

**Everything else is in the file too.** No `<script src>`, no `<link href>`, no web fonts, no
images. Open it from a USB stick at kilometre 40 with no signal and it renders.

**The words are the markdown sheet's.** Every section both formats have is
`sheet_md.sections` converted, except where a page can do better than a list - the facts, the
flags, coverage and verification are tables here. Until M34 each format wrote its own, and
this one had quietly lost eight of the sections scope 9 lists.

The one thing here that scope §9 does not ask for is the **timeline strip** — elevation,
WBGT, shade and daylight aligned by distance. That is §10.3, the web UI. It is included
deliberately: M2's whole subject is how sun and heat vary along a route, and a table of
per-segment numbers is a poor way to see that. It is static; the scrubbing and hover
behaviour §10.3 describes stays with the web UI.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from functools import lru_cache
from html import escape
from importlib.resources import files
from typing import TYPE_CHECKING, Any

from longrun.core.data.tiles import USGS_TOPO
from longrun.core.export.attribution import render as render_attribution
from longrun.core.export.attribution import sources_of
from longrun.core.export.sheet_md import WORST_N, clock_ended, old_mark, sections, title_of
from longrun.core.export.worst import worst_stretches
from longrun.core.models.measurement import FlagKind, Tier
from longrun.core.plan.attempts import CUT_SHORT_SAID
from longrun.core.plan.unverified import Unverified, unverified_in
from longrun.core.plan.warnings import offenders_said
from longrun.core.preferences.floors import WBGT_HARD_C
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.scorers.heat import WBGT_SOFT_C

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.coverage import CoverageEntry
    from longrun.core.models.geometry import Segment
    from longrun.core.models.measurement import Flag, ScorerResult
    from longrun.core.models.plan import Plan
    from longrun.core.models.verification import CheckResult
    from longrun.core.models.waypoint import WaypointKind

#: Tier colours. Semantic, not decorative: red is a safety flag, amber physiological, blue
#: comfort — the scope 8.4 order, so a reader learns the mapping once.
TIER_COLOUR: dict[Tier, str] = {
    Tier.SAFETY: "#c0392b",
    Tier.PHYSIOLOGICAL: "#c47f17",
    Tier.COMFORT: "#2c6fb5",
}

#: A line that was tried and not kept. No tier's colour, because it is not a problem.
OPTION_COLOUR = "#7a5ea8"

#: Waypoints on the map, by kind. `marker` is absent: a plan stores none.
PLACE_COLOUR: dict[WaypointKind, str] = {
    "water": "#1f8fc4",
    "toilet": "#5b6b7a",
    "food": "#3f8f4f",
    "bailout": "#8a5a2b",
    "crew": "#b0568c",
    "hazard": "#c0392b",
    "gate": "#c0392b",
    "crossing": "#c47f17",
    "medical": "#2f7d6b",
}

MAP_WIDTH, MAP_HEIGHT = 880, 340
STRIP_WIDTH, STRIP_HEIGHT = 880, 64
#: Past this many metres to a pixel the places along a run are drawn small and under its line.
CROWDED_M_PER_PX = 7.0
METRES_PER_DEGREE = 111_320.0

_CSS = """
:root {
  --ink: #1b1d20; --muted: #5d6470; --rule: #d9dde3; --ground: #ffffff;
  --panel: #f6f7f9; --safety: #c0392b; --physio: #c47f17; --comfort: #2c6fb5;
  --option: #7a5ea8;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--ground); color: var(--ink);
       font: 15px/1.55 -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
main { max-width: 940px; margin: 0 auto; padding: 32px 24px 64px; }
h1 { font-size: 26px; margin: 0 0 4px; letter-spacing: -0.01em; }
h2 { font-size: 17px; margin: 34px 0 10px; padding-bottom: 6px;
     border-bottom: 1px solid var(--rule); font-weight: 650; }
h3 { font-size: 14px; margin: 18px 0 6px; color: var(--muted);
     text-transform: uppercase; letter-spacing: 0.06em; }
.sub { color: var(--muted); margin: 0 0 24px; }
.closed { border: 2px solid var(--safety); border-radius: 6px; padding: 10px 14px;
          margin: 0 0 16px; font-weight: 650; }
.facts { display: flex; flex-wrap: wrap; gap: 10px; margin: 0 0 8px; padding: 0; list-style: none; }
.facts li { background: var(--panel); border: 1px solid var(--rule); border-radius: 6px;
            padding: 8px 12px; min-width: 130px; }
.facts b { display: block; font-size: 19px; font-variant-numeric: tabular-nums; }
.facts span { color: var(--muted); font-size: 12px; }
figure { margin: 0 0 10px; overflow-x: auto; }
svg { display: block; max-width: 100%; height: auto; }
table { border-collapse: collapse; width: 100%; font-size: 14px; }
th, td { text-align: left; padding: 6px 10px 6px 0; border-bottom: 1px solid var(--rule);
         vertical-align: top; }
th { color: var(--muted); font-weight: 600; font-size: 12px; text-transform: uppercase;
     letter-spacing: 0.05em; }
td.num { font-variant-numeric: tabular-nums; white-space: nowrap; }
code { font: 13px/1.4 ui-monospace, "Cascadia Mono", Consolas, monospace;
       background: var(--panel); padding: 1px 5px; border-radius: 4px; }
.pill { display: inline-block; font-size: 11px; font-weight: 700; letter-spacing: 0.05em;
        text-transform: uppercase; padding: 2px 7px; border-radius: 10px; color: #fff; }
.safety { background: var(--safety); } .physio { background: var(--physio); }
.comfort { background: var(--comfort); }
.pill.unverified { color: var(--safety); border: 1px dashed var(--safety); }
.unchecked td:first-child { color: var(--safety); }
.legend { display: flex; gap: 16px; color: var(--muted); font-size: 12px; margin: 4px 0 0; }
.legend i { display: inline-block; width: 10px; height: 10px; border-radius: 2px;
            margin-right: 5px; }
.legend { flex-wrap: wrap; }
.legend i.dash { height: 0; border-top: 2px dashed var(--option); border-radius: 0; width: 16px;
                 vertical-align: middle; }
.legend i.dash.unverified { border-color: var(--safety); }
#map { height: 460px; border: 1px solid var(--rule); border-radius: 6px; }
#map:not(.ready) { position: absolute; visibility: hidden; width: 880px; max-width: 90vw; }
#route-svg.replaced { display: none; }
.tag { font: 11px/1.3 ui-monospace, Consolas, monospace; color: var(--ink);
       background: var(--ground); border: 1px solid var(--rule); border-radius: 4px;
       padding: 0 4px; }
.tag.option { border-color: var(--option); }
.maplibregl-popup-content { color: #1b1d20; font-size: 13px; }
code.jump { cursor: pointer; text-decoration: underline; text-underline-offset: 2px; }
.switch { font-size: 13px; color: var(--muted); }
@media (max-width: 640px) {
  main { padding: 20px 14px 40px; }
  table { display: block; overflow-x: auto; }
  td, li, p, footer { overflow-wrap: anywhere; }
}
@media print {
  #map, .switch { display: none; }
  #route-svg.replaced { display: block; }
}
footer { margin-top: 40px; padding-top: 14px; border-top: 1px solid var(--rule);
         color: var(--muted); font-size: 12px; white-space: pre-wrap; }
@media (prefers-color-scheme: dark) {
  :root { --ink: #e7e9ec; --muted: #9aa2ae; --rule: #333941; --ground: #16181b;
          --panel: #1e2126; --safety: #e5705f; --physio: #d9a441; --comfort: #6ba4de;
          --option: #a78fd0; }
}
"""


def _e(value: Any) -> str:
    return escape(str(value), quote=True)


def _summary_values(result: ScorerResult) -> dict[str, Any]:
    for measurement in result.measurements:
        if measurement.segment_id == ROUTE_SUMMARY_ID:
            return dict(measurement.values)
    return {}


def _by_scorer(plan: Plan) -> dict[str, ScorerResult]:
    return {result.name: result for result in plan.results}


def _segment_series(plan: Plan, scorer: str, key: str) -> dict[str, float]:
    result = _by_scorer(plan).get(scorer)
    if result is None:
        return {}
    out: dict[str, float] = {}
    for measurement in result.measurements:
        if measurement.segment_id == ROUTE_SUMMARY_ID:
            continue
        value = measurement.values.get(key)
        if isinstance(value, int | float):
            out[measurement.segment_id] = float(value)
    return out


def _tier_class(tier: Tier) -> str:
    return {Tier.SAFETY: "safety", Tier.PHYSIOLOGICAL: "physio", Tier.COMFORT: "comfort"}[tier]


# --- the map ----------------------------------------------------------------


def _route_svg(plan: Plan) -> str:
    """The route in local metric coordinates, with flagged segments picked out.

    Equirectangular about the route's own centre — good to a fraction of a percent over a
    100 km route and, unlike a web-mercator tile scheme, it needs nothing from anybody.
    """
    points = plan.route.points
    if len(points) < 2:
        return ""

    lat0 = sum(p.lat for p in points) / len(points)
    scale = math.cos(math.radians(lat0))
    xs = [p.lon * scale for p in points]
    ys = [-p.lat for p in points]
    options = passed_over(plan)
    # The lines passed over are part of the picture, so they are part of its extent.
    all_x = xs + [lon * scale for o in options for lon, _ in o["points"]]
    all_y = ys + [-lat for o in options for _, lat in o["points"]]
    min_x, max_x, min_y, max_y = min(all_x), max(all_x), min(all_y), max(all_y)
    span_x = max(max_x - min_x, 1e-9)
    span_y = max(max_y - min_y, 1e-9)

    pad = 18
    fit = min((MAP_WIDTH - 2 * pad) / span_x, (MAP_HEIGHT - 2 * pad) / span_y)
    off_x = (MAP_WIDTH - span_x * fit) / 2
    off_y = (MAP_HEIGHT - span_y * fit) / 2

    def at(x: float, y: float) -> tuple[float, float]:
        return (off_x + (x - min_x) * fit, off_y + (y - min_y) * fit)

    def place(i: int) -> tuple[float, float]:
        return at(xs[i], ys[i])

    # A long run in a city passes hundreds of places. At this size they would be drawn over all of
    # the line, so past `CROWDED_M_PER_PX` they are small and go under it.
    crowded = METRES_PER_DEGREE / fit > CROWDED_M_PER_PX
    places = [
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{1.5 if crowded else 3}" '
        f'fill="{PLACE_COLOUR.get(waypoint.kind, OPTION_COLOUR)}">'
        f"<title>{_e(waypoint.kind)}: {_e(waypoint.label)}</title></circle>"
        for waypoint in plan.waypoints
        for x, y in [at(waypoint.position.lon * scale, -waypoint.position.lat)]
        # A place can be kilometres off the line; one outside the picture is in the tables.
        if 0 <= x <= MAP_WIDTH and 0 <= y <= MAP_HEIGHT
    ]

    worst = worst_by_segment(plan)
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in (place(i) for i in range(len(points))))
    parts = [
        f'<svg id="route-svg" viewBox="0 0 {MAP_WIDTH} {MAP_HEIGHT}" width="{MAP_WIDTH}" '
        f'height="{MAP_HEIGHT}" role="img" aria-label="Route with flagged segments">',
        *(places if crowded else ()),
        f'<polyline points="{line}" fill="none" stroke="currentColor" stroke-width="3" '
        'stroke-opacity="0.35" stroke-linejoin="round" stroke-linecap="round"/>',
    ]
    for option in options:
        dashes = " ".join(
            f"{x:.1f},{y:.1f}" for x, y in (at(lon * scale, -lat) for lon, lat in option["points"])
        )
        parts.append(
            f'<polyline points="{dashes}" fill="none" stroke="{OPTION_COLOUR}" stroke-width="2" '
            f'stroke-dasharray="6 4"><title>{_e(option["text"])}</title></polyline>'
        )
    doubts = _doubts(plan)
    unsettled = [s for s in plan.segments if s.id in doubts and s.id not in worst]
    for segment in [*unsettled, *worst_last(plan, worst)]:
        flag, doubt = worst.get(segment.id), doubts.get(segment.id)
        span = " ".join(
            f"{x:.1f},{y:.1f}"
            for x, y in (place(i) for i in range(segment.start_idx, segment.end_idx + 1))
        )
        if doubt is not None:
            parts.append(
                f'<polyline points="{span}" fill="none" stroke="{TIER_COLOUR[Tier.SAFETY]}" '
                f'stroke-width="7" stroke-dasharray="2 5"><title>{_e(segment.id)}: '
                f"{_e(doubt.line)}</title></polyline>"
            )
        if flag is None:
            continue
        parts.append(
            f'<polyline points="{span}" fill="none" stroke="{TIER_COLOUR[flag.tier]}" '
            f'stroke-width="5" stroke-linecap="round"><title>{_e(segment.id)}: '
            f"{_e(flag.reason_code)}</title></polyline>"
        )

    if not crowded:
        parts += places

    start_x, start_y = place(0)
    end_x, end_y = place(len(points) - 1)
    parts.append(
        f'<circle cx="{start_x:.1f}" cy="{start_y:.1f}" r="5" fill="currentColor">'
        "<title>start</title></circle>"
    )
    parts.append(
        f'<circle cx="{end_x:.1f}" cy="{end_y:.1f}" r="5" fill="none" '
        'stroke="currentColor" stroke-width="2"><title>finish</title></circle>'
    )
    parts.append("</svg>")
    return "".join(parts)


def _doubts(plan: Plan) -> dict[str, Unverified]:
    """What nobody could settle about each segment: dashed on both maps, since it is no flag."""
    return {sid: each for each in unverified_in(plan) for sid in each.segment_ids}


def worst_by_segment(plan: Plan) -> dict[str, Flag]:
    """One flag per segment on the map: the most serious.

    Tier first, then severity, so a segment with a safety flag never draws in a comfort
    colour.
    """
    worst: dict[str, Flag] = {}
    for candidate in plan.residual_flags:
        held = worst.get(candidate.segment_id)
        if held is None or (int(candidate.tier), -candidate.severity) < (
            int(held.tier),
            -held.severity,
        ):
            worst[candidate.segment_id] = candidate
    return worst


def worst_last(plan: Plan, worst: dict[str, Flag]) -> list[Segment]:
    """The flagged segments in the order to draw them. Seen whole a crossing is a pixel or two,
    and the next street's colour would be over it."""

    def order(segment: Segment) -> tuple[bool, int, float]:
        flag = worst[segment.id]
        return flag.kind == FlagKind.HARD, -int(flag.tier), flag.severity

    return sorted((s for s in plan.segments if s.id in worst), key=order)


def passed_over(plan: Plan) -> list[dict[str, Any]]:
    """Every line the loop passed over, named as "What was tried" names it, less any that the line
    has been moved to since."""
    return [
        {
            "name": f"{at}{option.option}",
            "points": [[round(lon, 6), round(lat, 6)] for lat, lon in option.points],
            "text": (
                f"{at}{option.option}, not taken: {option.length_delta_m:+.0f} m; "
                + option.difference
            ),
        }
        for at, each in enumerate(plan.attempts, 1)
        for option in each.options
        if len(option.points) > 1 and option.since != "taken" and option.against is None
    ]


def _map_data(plan: Plan) -> str:
    """What `assets/sheet.js` draws, as JSON that cannot end the element it sits in."""
    worst = worst_by_segment(plan)
    named = {
        each.worst.segment_id
        for result in plan.results
        for each in worst_stretches(result, plan.segments, WORST_N)
    }
    doubts = _doubts(plan)
    flagged = worst_last(plan, worst)
    rank = {s.id: place for place, s in enumerate(reversed(flagged))}
    data = {
        "route": [[round(p.lon, 6), round(p.lat, 6)] for p in plan.route.points],
        "segments": [
            {
                "id": s.id,
                "from": s.start_idx,
                "to": s.end_idx,
                "colour": TIER_COLOUR[worst[s.id].tier],
                "text": f"{s.id}: {worst[s.id].detail or worst[s.id].reason_code}",
                # Only those the table lists: eighty labels on one map is none.
                "named": s.id in named,
                # Which label is kept where two would cover each other.
                "rank": rank[s.id],
            }
            for s in flagged
            if s.end_idx > s.start_idx
        ],
        "unverified": [
            {
                "id": s.id,
                "from": s.start_idx,
                "to": s.end_idx,
                "colour": TIER_COLOUR[Tier.SAFETY],
                "text": f"{s.id}: {doubts[s.id].line}",
            }
            for s in plan.segments
            if s.id in doubts and s.end_idx > s.start_idx
        ],
        "options": passed_over(plan),
        "places": [
            {
                "at": [w.position.lon, w.position.lat],
                "colour": PLACE_COLOUR.get(w.kind, OPTION_COLOUR),
                "text": f"{w.kind}: {w.label}" + (f" ({w.detail})" if w.detail else ""),
            }
            for w in plan.waypoints
        ],
        "background": {"url": USGS_TOPO.template, "maxzoom": USGS_TOPO.maxzoom},
    }
    return json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")


@lru_cache(maxsize=4)
def _asset(name: str) -> str:
    """One vendored file as text that is safe inside `<script>` or `<style>`.

    The source-map comment goes: it names a file that is not here, and a browser's developer
    tools would ask a server for it.
    """
    text = (files("longrun.core.export") / "assets" / name).read_text(encoding="utf-8")
    text = re.sub(r"(?m)^//# sourceMappingURL=.*$", "", text)
    return text.replace("</script", "<\\/script").replace("</style", "<\\/style")


def _scripts(plan: Plan) -> str:
    if len(plan.route.points) < 2:
        return ""
    return (
        f'<script type="application/json" id="sheet-data">{_map_data(plan)}</script>\n'
        f'<script id="maplibre">{_asset("maplibre-gl.js")}</script>\n'
        f'<script id="sheet">{_asset("sheet.js")}</script>\n'
    )


# --- the markdown sheet's sections, as HTML ----------------------------------


def _inline(text: str) -> str:
    """Escaped, then the three marks `sheet_md` writes: code, strong and nothing else."""
    out = _e(text)
    out = re.sub(r"`([^`]*)`", r"<code>\1</code>", out)
    return re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)


def html_of(lines: Sequence[str]) -> str:
    """`sheet_md`'s own markdown as HTML: headings, paragraphs, tables and nested lists.

    Not a markdown parser. It reads the six shapes that module writes, and a line of any
    other shape is a paragraph.
    """
    out: list[str] = []
    depth = 0
    table = False

    def lists(to: int) -> None:
        nonlocal depth
        while depth < to:
            out.append("<ul>")
            depth += 1
        while depth > to:
            out.append("</ul>")
            depth -= 1

    for line in lines:
        if table and not line.startswith("|"):
            out.append("</tbody></table>")
            table = False
        bullet = re.match(r"( *)- +(.*)", line)
        if bullet:
            lists(2 if bullet[1] else 1)
            out.append(f"<li>{_inline(bullet[2])}</li>")
            continue
        if depth and line.startswith("  "):
            out[-1] = out[-1].removesuffix("</li>") + f"<br>{_inline(line.strip())}</li>"
            continue
        lists(0)
        if line.startswith("## "):
            out.append(f"<h2>{_inline(line[3:])}</h2>")
        elif line.startswith("|"):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if not table:
                head = "".join(f"<th>{_inline(cell)}</th>" for cell in cells)
                out.append(f"<table><thead><tr>{head}</tr></thead><tbody>")
                table = True
            elif not all(re.fullmatch(r":?-+:?", cell) for cell in cells):
                body = "".join(f"<td>{_inline(cell)}</td>" for cell in cells)
                out.append(f"<tr>{body}</tr>")
        elif line.strip():
            out.append(f"<p>{_inline(line)}</p>")
    lists(0)
    if table:
        out.append("</tbody></table>")
    return "\n".join(out)


def _elevation_svg(plan: Plan) -> str:
    """Elevation against distance, from the DEM samples stored on the route."""
    samples = [(p.cum_dist_m, float(p.ele_m)) for p in plan.route.points if p.ele_m is not None]
    if len(samples) < 2:
        return ""

    total = max(plan.route.length_m, 1.0)
    lows = min(ele for _, ele in samples)
    highs = max(ele for _, ele in samples)
    span = max(highs - lows, 1.0)
    height = 150

    coords = [
        (
            cum / total * STRIP_WIDTH,
            height - 10 - (ele - lows) / span * (height - 26),
        )
        for cum, ele in samples
    ]
    area = (
        f"0,{height} "
        + " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
        + f" {STRIP_WIDTH},{height}"
    )
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    return (
        f'<svg viewBox="0 0 {STRIP_WIDTH} {height}" width="{STRIP_WIDTH}" height="{height}" '
        f'role="img" aria-label="Elevation profile from {lows:.0f} to {highs:.0f} metres">'
        f'<polygon points="{area}" fill="currentColor" fill-opacity="0.10"/>'
        f'<polyline points="{line}" fill="none" stroke="currentColor" stroke-width="2"/>'
        f'<text x="4" y="14" font-size="11" fill="currentColor" opacity="0.7">'
        f"{highs:.0f} m</text>"
        f'<text x="4" y="{height - 4}" font-size="11" fill="currentColor" opacity="0.7">'
        f"{lows:.0f} m</text>" + _kilometres(total, height) + "</svg>"
    )


def _kilometres(total_m: float, height: int) -> str:
    """Marks along the bottom of a strip, so a dark patch on it can be found on the ground."""
    whole = total_m / 1000
    step = next((s for s in (1, 2, 5, 10, 20, 50) if whole / s <= 12), 100)
    marks = []
    for km in range(step, math.ceil(whole), step):
        x = km / whole * STRIP_WIDTH
        marks.append(
            f'<path d="M{x:.1f} {height - 8}V{height}" stroke="currentColor" opacity="0.5"/>'
            f'<text x="{x - 3:.1f}" y="{height - 1}" font-size="9" text-anchor="end" '
            f'fill="currentColor" opacity="0.7">{km}{" km" if km == step else ""}</text>'
        )
    return "".join(marks)


def _band_svg(plan: Plan, label: str, values: dict[str, float], colour: str) -> str:
    """One row of the timeline strip: a per-segment value, aligned by distance."""
    if not values:
        return ""
    total = max(plan.route.length_m, 1.0)
    lo, hi = min(values.values()), max(values.values())
    span = max(hi - lo, 1e-6)

    # Neighbours of one value are one bar: on a long run a segment is under a pixel wide, and
    # bars that overlap are darker there, which reads as a dark patch where nothing changes.
    runs: list[tuple[str, str, str, float, float]] = []
    for segment in plan.segments:
        value = values.get(segment.id)
        if value is None:
            continue
        shade, said = f"{0.15 + 0.85 * (value - lo) / span:.2f}", f"{value:.1f}"
        start, end = segment.cum_start_m, segment.cum_start_m + segment.length_m
        if runs and runs[-1][:2] == (shade, said) and start - runs[-1][4] < 1.0:
            runs[-1] = (
                shade,
                said,
                f"{runs[-1][2].split(' to ')[0]} to {segment.id}",
                runs[-1][3],
                end,
            )
        else:
            runs.append((shade, said, segment.id, start, end))
    bars = [
        f'<rect x="{start / total * STRIP_WIDTH:.2f}" y="16" '
        f'width="{(end - start) / total * STRIP_WIDTH:.2f}" height="{STRIP_HEIGHT - 26}" '
        f'fill="{colour}" fill-opacity="{shade}">'
        f"<title>{_e(called)}: {said}</title></rect>"
        for shade, said, called, start, end in runs
    ]
    told = f"{lo:.1f} to {hi:.1f}" if f"{lo:.1f}" != f"{hi:.1f}" else f"{lo:.1f} all the way"
    return (
        f'<svg viewBox="0 0 {STRIP_WIDTH} {STRIP_HEIGHT}" width="{STRIP_WIDTH}" '
        f'height="{STRIP_HEIGHT}" role="img" aria-label="{_e(label)} along the route">'
        f'<text x="0" y="11" font-size="11" fill="currentColor" opacity="0.75">'
        f"{_e(label)} — {told}</text>" + "".join(bars) + _kilometres(total, STRIP_HEIGHT) + "</svg>"
    )


# --- sections ---------------------------------------------------------------


def _facts(plan: Plan) -> str:
    duration = ""
    if len(plan.etas) > 1:
        seconds = (plan.etas[-1] - plan.etas[0]).total_seconds()
        duration = f"{int(seconds // 3600)}h {int(seconds % 3600 // 60):02d}m"

    items = [("Distance", f"{plan.route.length_m / 1000:.1f} km", "")]
    if plan.elevation:
        items.append(
            ("Gain / loss", f"{plan.elevation.gain_m:.0f} / {plan.elevation.loss_m:.0f} m", "")
        )
    if duration:
        items.append(("Duration", duration, f"finish {plan.etas[-1]:%H:%M}"))

    sun = _summary_values(_by_scorer(plan).get("sun_exposure") or _empty())
    if "shaded_fraction" in sun:
        items.append(("Shade", f"{float(sun['shaded_fraction']):.0%}", str(sun.get("surface", ""))))
    heat = _summary_values(_by_scorer(plan).get("heat_stress") or _empty())
    if heat.get("max_wbgt_c") is not None:
        # What it was flagged by, which is the runner's own where they raised the floor.
        soft = float(heat.get("soft_threshold_c", WBGT_SOFT_C))
        hard = float(heat.get("hard_floor_c", WBGT_HARD_C))
        limits = f"soft {soft:g} / hard {hard:g}"
        items.append(("Peak WBGT", f"{float(heat['max_wbgt_c']):.1f} °C", limits))
    resupply = _summary_values(_by_scorer(plan).get("resupply_schedule") or _empty())
    if resupply.get("max_dry_gap_min") is not None:
        items.append(
            (
                "Longest dry gap",
                f"{float(resupply['max_dry_gap_min']):.0f} min",
                f"carry {float(resupply.get('suggested_carry_ml') or 0):.0f} ml",
            )
        )

    cells = "".join(
        f"<li><span>{_e(label)}</span><b>{_e(value)}</b>"
        + (f"<span>{_e(note)}</span>" if note else "")
        + "</li>"
        for label, value, note in items
    )
    return f'<ul class="facts">{cells}</ul>'


def _empty() -> ScorerResult:
    from longrun.core.models.measurement import ScorerResult as _R

    return _R(name="")


def _flags_table(plan: Plan) -> str:
    from longrun.core.export.sheet_md import at_km, flags_from_pace, rest_of_them
    from longrun.core.plan.warnings import heat_unread

    said = flags_from_pace(plan)
    rows = []
    for result in sorted(plan.results, key=lambda r: r.name):
        every = worst_stretches(result, plan.segments, None)
        worst = every[:WORST_N]
        if not worst:
            continue
        rows.append(
            f'<tr><th colspan="4">{_e(result.name)} — {len(result.flags)} flagged</th></tr>'
        )
        for stretch in worst:
            flag = stretch.worst
            kind = "HARD" if flag.kind is FlagKind.HARD else "soft"
            cut = f" ({_e(CUT_SHORT_SAID)})" if clock_ended(plan, flag) else ""
            rows.append(
                f"<tr><td class='num'><code data-segment=\"{_e(flag.segment_id)}\">"
                f"{_e(stretch.label)}</code><br>{_e(at_km(plan, stretch))}</td>"
                f'<td><span class="pill {_tier_class(flag.tier)}">{kind}</span></td>'
                f"<td class='num'>{flag.severity:.2f}</td>"
                f"<td><code>{_e(flag.reason_code)}</code><br>{_e(stretch.detail)}"
                f"{_e(old_mark(plan, flag))}{cut}</td></tr>"
            )
        if (rest := rest_of_them(plan, every)) is not None:
            rows.append(f'<tr><td colspan="4">{_e(rest)}</td></tr>')
    for doubt in unverified_in(plan):
        first = _e(doubt.segment_ids[0])
        ids = doubt.segment_ids[0] + (
            f" to {doubt.segment_ids[-1]}" if len(doubt.segment_ids) > 1 else ""
        )
        rows.append(
            f"<tr><td class='num'><code data-segment=\"{first}\">{_e(ids)}</code></td>"
            f'<td><span class="pill unverified">unverified</span></td><td></td>'
            f"<td><code>{_e(doubt.reason_code)}</code><br>{_e(doubt.line)}</td></tr>"
        )
    start = plan.etas[0] if plan.etas else None
    unread = "".join(
        f"<p><strong>{_e(line)}</strong></p>"
        for line in heat_unread(plan.results, plan.segments, start)
    )
    if not rows:
        return unread + "<p>No segment was flagged by any scorer that ran.</p>"
    return (
        unread + "<table><thead><tr><th>Segment</th><th>Kind</th><th>Severity</th>"
        "<th>Reason</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
    ) + (f"<p>{_e(said)}</p>" if said else "")


def _covered(entry: CoverageEntry) -> str:
    """The place a source was asked about, and the parks of its that the line meets."""
    ground = f"<br>{_e(entry.ground)}" if entry.ground else ""
    return _e(entry.jurisdiction or entry.kind) + ground


def _coverage_table(plan: Plan) -> str:
    unchecked = plan.coverage.unchecked()
    checked = plan.coverage.checked()
    rows = [
        f'<tr class="unchecked"><td>{_e(e.source)}</td><td>{_covered(e)}</td>'
        f"<td>NOT CHECKED</td><td>{_e(e.reason or '')}</td></tr>"
        for e in unchecked
    ] + [
        f"<tr><td>{_e(e.source)}</td><td>{_covered(e)}</td><td>checked</td>"
        f"<td>{_e(str(e).partition('checked')[2].strip(' ,-'))}</td></tr>"
        for e in checked
    ]
    return (
        f"<p>{len(unchecked)} source(s) could not be checked; {len(checked)} could.</p>"
        "<table><thead><tr><th>Source</th><th>For</th><th>State</th><th>Detail</th>"
        "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
    )


def _offenders(check: CheckResult, segments: Sequence[Segment]) -> str:
    """Every one: the page has room to fold what a markdown sheet has to cut."""
    rows = [f"<li>{_e(offender)}</li>" for offender in offenders_said(check, segments)]
    if not rows:
        return ""
    more = (
        f"<details><summary>{len(rows) - WORST_N} more</summary>"
        f"<ul>{''.join(rows[WORST_N:])}</ul></details>"
        if len(rows) > WORST_N
        else ""
    )
    return f"<ul>{''.join(rows[:WORST_N])}</ul>{more}"


def _verify_table(plan: Plan) -> str:
    if plan.verify is None:
        return "<p>Verification did not run.</p>"
    rows = "".join(
        f"<tr><td class='num'>{check.number}</td><td><code>{_e(check.name)}</code></td>"
        f"<td>{_e(check.status)}</td>"
        f"<td>{_e(check.detail or '')}{_offenders(check, plan.segments)}</td></tr>"
        for check in plan.verify.results
    )
    return (
        f"<p>{_e(plan.verify.summary())}</p>"
        "<table><thead><tr><th>#</th><th>Check</th><th>Status</th><th>Detail</th></tr>"
        "</thead><tbody>" + rows + "</tbody></table>"
    )


def _cue_table(plan: Plan) -> str:
    """The turns as a table: a list of two hundred is unreadable at arm's length."""
    turns = [
        (
            c.cum_dist_m,
            f"<tr><td class='num'>{c.cum_dist_m / 1000:.2f}</td><td>{_e(c.manoeuvre)}</td>"
            f"<td>{_e(c.street_name or c.way or 'unnamed way')}</td>"
            f"<td>{_e(c.ambiguity or '')}</td></tr>",
        )
        for c in plan.cues.cues
    ]
    crossings = [
        (
            s.cum_dist_m,
            f"<tr><td class='num'>{s.cum_dist_m / 1000:.2f}</td><td colspan='3'>"
            f"<strong>{_e(s.label)}</strong></td></tr>",
        )
        for s in plan.signals_to_cross_at
    ]
    rows = "".join(row for _, row in sorted([*turns, *crossings], key=lambda each: each[0]))
    return (
        "<table><thead><tr><th>km</th><th>Turn</th><th>Onto</th><th>Take care</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
    )


def render_html(plan: Plan, pacing_caveats: list[str] | None = None) -> str:
    """One self-contained HTML document. No network, at render time or at view time."""
    if pacing_caveats is None:
        pacing_caveats = plan.pacing_caveats
    title = title_of(plan)
    strips = "".join(
        _band_svg(plan, label, _segment_series(plan, scorer, key), colour)
        for label, scorer, key, colour in (
            ("WBGT °C", "heat_stress", "wbgt_c", "#c47f17"),
            ("Shaded fraction", "sun_exposure", "shaded_fraction", "#2c6fb5"),
            ("Darkness", "lighting", "dark_fraction", "#5b6b7a"),
            ("Stops per km", "stop_density", "stops_per_km", "#7a5ea8"),
        )
    )
    words = sections(plan, plan.elevation, plan.verify, pacing_caveats)
    # The list of turns becomes a table; the sentence above it, and every reason there is no
    # list, stay the markdown sheet's.
    cues = [line for line in words["cues"] if not line.startswith("- ")]
    # The profile is drawn above at full width; a second one in block characters is noise.
    elevation = [line for line in words["elevation"] if not line.startswith("`")]

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)} — plan sheet</title>
<style>{_asset("maplibre-gl.css")}</style>
<style>{_CSS}</style></head>
<body><main>
<h1>{_e(title)}</h1>
<p class="sub">{_e(plan.request.date)} · plan <code>{_e(plan.id)}</code></p>
{_closed(plan)}
{_facts(plan)}
{html_of(words["inferred"])}

{html_of(words["warnings"])}

<h2>Route</h2>
<figure><div id="map" hidden></div>{_route_svg(plan)}</figure>
<p class="legend">
  <span><i style="background:{TIER_COLOUR[Tier.SAFETY]}"></i>safety</span>
  <span><i style="background:{TIER_COLOUR[Tier.PHYSIOLOGICAL]}"></i>physiological</span>
  <span><i style="background:{TIER_COLOUR[Tier.COMFORT]}"></i>comfort</span>
  <span><i class="dash"></i>tried, not taken</span>{
        '<span><i class="dash unverified"></i>not verified: may be on it or beside it</span>'
        if _doubts(plan)
        else ""
    }
  <span>filled circle: start · open circle: finish</span>
</p>
<p class="legend">{_place_legend(plan)}</p>
<label class="switch" hidden><input type="checkbox" id="background">
  street background from {_e(USGS_TOPO.attribution)} (needs a connection)</label>

<h2>Along the route</h2>
<figure>{_elevation_svg(plan)}</figure>
<figure>{strips}</figure>

{html_of(words["metrics"])}
{html_of(elevation)}
{html_of(words["resupply"])}
{html_of(words["sun_heat"])}
{html_of(words["start_time"])}

<h2>Flagged segments</h2>
{_flags_table(plan)}
{html_of(words["cross_at"])}
{html_of(words["kept"])}

{html_of(words["tried"])}
{_trade_offs_table(plan)}
{html_of(words["imagery"])}
{html_of(words["logistics"])}
{html_of(cues)}
{_cue_table(plan) if plan.cues.cues or plan.signals_to_cross_at else ""}
{html_of(words["watch"])}

<h2>Verification</h2>
{_verify_table(plan)}

<h2>Coverage</h2>
{_coverage_table(plan)}

{html_of(words["manifest"])}

<footer>{_e(render_attribution(sources_of(plan)))}{_credits(plan)}
Map drawn by MapLibre GL JS (BSD 3-Clause), carried in this file.</footer>
</main>
{_scripts(plan)}</body></html>
"""


def _closed(plan: Plan) -> str:
    """Before the distance and the finish time, which are of a run nobody should make.

    The other warnings of that weight (`in_the_summary`) are not said here too: on the page the
    Warnings come right under the distance, and on the printed sheet after the turns.
    """
    from longrun.core.plan.warnings import do_not_run

    said = do_not_run(plan)
    return "".join(f'<p class="closed" role="alert">{_e(line)}</p>' for line in said)


def _place_legend(plan: Plan) -> str:
    kinds = {w.kind for w in plan.waypoints}
    return "".join(
        f'<span><i style="background:{colour};border-radius:50%"></i>{_e(kind)}</span>'
        for kind, colour in PLACE_COLOUR.items()
        if kind in kinds
    )


def _credits(plan: Plan) -> str:
    """Each transit feed's credit and terms, after the scope 14 block (M26.11)."""
    from longrun.core.export.departures import feed_credits

    return "".join(f"<br>{_e(line)}" for line in feed_credits(plan))


def _trade_offs_table(plan: Plan) -> str:
    """Scope 8.4's close calls, which the markdown sheet has rendered since M5.

    The loop settles them itself (ADR 0067), and this is where it says so: what it kept,
    what it passed over, and how the two differ. A record from before ADR 0067 has no
    `chosen`: it says so, and shows the two options as they were offered.
    """
    if not plan.trade_offs:
        return ""
    rows = "".join(
        f"<tr><td><code>{_e(t.segment_id)}</code></td>"
        f"<td>{_e(t.chosen) if t.chosen else 'not recorded'}</td>"
        f"<td>{_e(t.passed_over) if t.passed_over else _e(f'{t.option_a} or {t.option_b}')}</td>"
        f"<td>{_e(t.comparison)}</td></tr>"
        for t in plan.trade_offs
    )
    return (
        "<h2>Close calls the planner settled</h2>"
        "<table><thead><tr><th>Segment</th><th>Kept</th><th>Passed over</th>"
        f"<th>How they differ</th></tr></thead><tbody>{rows}</tbody></table>"
    )


__all__ = [
    "OPTION_COLOUR",
    "PLACE_COLOUR",
    "TIER_COLOUR",
    "WORST_N",
    "html_of",
    "passed_over",
    "render_html",
    "worst_by_segment",
]
