# 0082 — The sheet carries its map, and a rendered image needs no image library

Status: **accepted**, M34, 2026-12-24. Replaces the paragraph of ADR 0023 headed "The HTML
sheet stays SVG", and closes what that ADR left blocked on `render`.

## Context

Scope 9 asks for "a self-contained HTML file (embedded MapLibre map, elevation profile,
flagged segments with IDs, alternatives as dashed lines, **no server required**)". From M2 the
project read the first and the last of those as in conflict, and drew an SVG: a map needs a
script from somewhere and tiles from somebody.

Scope 7.9 asks for `render(gpx, layers)`, "static map image per segment for human review".
The tool answered that compositing tiles needed an image library this build does not have.

Neither argument holds up.

## Decision

**MapLibre is in the file, as text.** `core/export/assets/` holds the 5.24.0 build the web UI
already uses, with its licence, and `render_html` puts it in the page. **The style names no
tiles, fonts or sprites**, so there is nothing for it to ask for: the map draws the route, the
flagged segments, the passed-over lines and the places on a plain ground. Opened from disk in
headless Chromium, the page requests itself and a worker made from its own text, and nothing
else. `ui/gestures/sheet.spec.ts` holds it to that.

**A street background is a checkbox**, off, and labelled as the one thing here that needs a
connection. It is the reader's choice at the time of reading, which is what "no server
required" leaves room for.

**The SVG is still drawn, always.** It is on the page until the map has loaded, and it is the
map for a browser with no WebGL or no scripts, and on paper.

**`render` uses GDAL.** rasterio has been a dependency since M0. It decodes a JPEG or PNG
tile, shapely buffers a line, `rasterize` burns it in, and the PNG driver writes the answer.
The credit and a scale bar are drawn into the pixels with a five-by-three letter shape per
character, because a picture travels without its page and scope 14's obligation travels with
it.

## Consequences

**The HTML sheet is about 1.1 MB larger.** That is the cost of a map that works
with no signal, and it still goes by e-mail. The markdown sheet is unchanged for anyone who
wants a small one.

**The library is vendored twice**, here and in `ui/node_modules`. The Python package has to
work where Node was never installed. Updating it is copying three files.

**A tile that will not come costs the background and not the map**, and the reason is
printed. An image may use twenty tiles, which is four by three with the edges; the ten of
scope 7.9 are a plan's, and a picture is asked for by hand.

**`render` draws a GPX too**, with no flags to show. Segments, flags and alternatives need a
`plan.json`.

## Revisit when

MapLibre publishes a smaller build with only line and circle layers, which is all this uses.

## Addendum, 2026-12-26: a long run seen whole

A 56 km run from San Francisco to Palo Alto passes 757 places to eat. Drawn over the line they
were all there was to see: not a pixel of the route or of a flag's colour, on the page's map, its
drawing or the PNG. Where a pixel is more than about 7 m of ground, places are drawn small and
under the line, and labels stand further apart. The worst flags are drawn last and labelled first.
