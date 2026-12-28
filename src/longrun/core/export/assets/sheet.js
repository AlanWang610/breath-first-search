// The plan sheet's map. It runs from inside the file, with no server and no network: the
// style below names no tiles, no fonts and no sprites, so MapLibre has nothing to fetch.
// The drawing already on the page stays until the map has loaded, and stays for good in a
// browser without WebGL and on paper.
(function () {
  "use strict";
  var data = JSON.parse(document.getElementById("sheet-data").textContent);
  var box = document.getElementById("map");
  var drawing = document.getElementById("route-svg");
  if (!window.maplibregl || data.route.length < 2) return;

  function css(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }
  function line(coordinates, properties) {
    return {
      type: "Feature",
      properties: properties || {},
      geometry: { type: "LineString", coordinates: coordinates },
    };
  }
  function point(at, properties) {
    return { type: "Feature", properties: properties, geometry: { type: "Point", coordinates: at } };
  }
  // No tolerance: with the default one a stretch shorter than a pixel is left out, and a long run
  // seen whole loses its short dangerous ones.
  function features(list) {
    return {
      type: "geojson",
      data: { type: "FeatureCollection", features: list },
      tolerance: 0,
    };
  }
  function boundsOf(coordinates) {
    return coordinates.reduce(function (b, c) {
      return b.extend(c);
    }, new maplibregl.LngLatBounds(coordinates[0], coordinates[0]));
  }

  var segments = data.segments.map(function (s) {
    return line(data.route.slice(s.from, s.to + 1), s);
  });
  // Where nobody could say whether the line is on the way or beside it. Dashed, since it is
  // neither flagged nor clear.
  var unverified = data.unverified.map(function (s) {
    return line(data.route.slice(s.from, s.to + 1), s);
  });
  var options = data.options.map(function (o) {
    return line(o.points, o);
  });
  var all = data.options.reduce(function (list, o) {
    return list.concat(o.points);
  }, data.route);

  // The zoom from which places are drawn over the line, about 7 m to a pixel.
  var NEAR = 13;
  box.hidden = false;
  var map;
  try {
    map = new maplibregl.Map({
      container: box,
      attributionControl: false,
      bounds: boundsOf(all),
      fitBoundsOptions: { padding: 40 },
      style: {
        version: 8,
        sources: {
          route: features([line(data.route)]),
          segments: features(segments),
          unverified: features(unverified),
          options: features(options),
          places: features(
            data.places.map(function (p) {
              return point(p.at, p);
            })
          ),
          ends: features([
            point(data.route[0], { end: "start" }),
            point(data.route[data.route.length - 1], { end: "finish" }),
          ]),
        },
        layers: [
          { id: "ground", type: "background", paint: { "background-color": css("--panel") } },
          // Seen whole, a long run in a city has hundreds of places on it, and drawn over the
          // line they are all there is to see. Under it and small until the reader zooms in.
          {
            id: "places-far",
            type: "circle",
            source: "places",
            maxzoom: NEAR,
            paint: {
              "circle-radius": ["interpolate", ["linear"], ["zoom"], 8, 1.5, NEAR, 3.5],
              "circle-color": ["get", "colour"],
            },
          },
          {
            id: "options",
            type: "line",
            source: "options",
            paint: {
              "line-color": css("--option"),
              "line-width": 3,
              "line-dasharray": [2, 1.5],
            },
          },
          {
            id: "route",
            type: "line",
            source: "route",
            layout: { "line-join": "round", "line-cap": "round" },
            paint: { "line-color": css("--muted"), "line-width": 4 },
          },
          {
            id: "segments",
            type: "line",
            source: "segments",
            layout: { "line-cap": "round" },
            paint: { "line-color": ["get", "colour"], "line-width": 6 },
          },
          {
            id: "unverified",
            type: "line",
            source: "unverified",
            paint: {
              "line-color": ["get", "colour"],
              "line-width": 7,
              "line-dasharray": [0.6, 0.8],
            },
          },
          {
            id: "places",
            type: "circle",
            source: "places",
            minzoom: NEAR,
            paint: {
              "circle-radius": 4.5,
              "circle-color": ["get", "colour"],
              "circle-stroke-color": css("--ground"),
              "circle-stroke-width": 1.5,
            },
          },
          {
            id: "ends",
            type: "circle",
            source: "ends",
            paint: {
              "circle-radius": 6,
              "circle-color": [
                "case",
                ["==", ["get", "end"], "start"],
                css("--ink"),
                css("--ground"),
              ],
              "circle-stroke-color": css("--ink"),
              "circle-stroke-width": 2,
            },
          },
        ],
      },
    });
  } catch (error) {
    box.hidden = true; // No WebGL here. The drawing is still on the page.
    return;
  }

  map.addControl(new maplibregl.NavigationControl({ showCompass: false }));
  map.addControl(new maplibregl.ScaleControl({ maxWidth: 120 }));

  var labels = [];
  function label(text, at, name) {
    var element = document.createElement("div");
    element.className = name;
    element.textContent = text;
    new maplibregl.Marker({ element: element, anchor: "bottom", offset: [0, -6] })
      .setLngLat(at)
      .addTo(map);
    labels.push({ element: element, at: at });
  }
  // A label that would cover one already placed waits until the reader zooms in. Seen whole
  // they stand further apart, or a line that runs north is under its own labels.
  function thin() {
    var placed = [];
    var apart = map.getZoom() < NEAR ? 60 : 20;
    labels.forEach(function (l) {
      var p = map.project(l.at);
      var covered = placed.some(function (q) {
        return Math.abs(p.x - q.x) < 56 && Math.abs(p.y - q.y) < apart;
      });
      l.element.style.visibility = covered ? "hidden" : "";
      if (!covered) placed.push(p);
    });
  }

  map.on("load", function () {
    drawing.classList.add("replaced");
    box.classList.add("ready");
    // The first placed is the one that is kept: the worst flags, then what was not taken.
    data.segments
      .filter(function (s) {
        return s.named;
      })
      .sort(function (a, b) {
        return a.rank - b.rank;
      })
      .forEach(function (s) {
        label(s.id, data.route[Math.floor((s.from + s.to) / 2)], "tag");
      });
    data.options.forEach(function (o) {
      label(o.name, o.points[Math.floor(o.points.length / 2)], "tag option");
    });
    thin();
    map.on("zoomend", thin);
  });

  ["segments", "unverified", "options", "places", "places-far"].forEach(function (layer) {
    map.on("click", layer, function (event) {
      // `setText`, never HTML: a place's name is whatever somebody typed into a map.
      new maplibregl.Popup({ maxWidth: "280px" })
        .setLngLat(event.lngLat)
        .setText(event.features[0].properties.text)
        .addTo(map);
    });
    map.on("mouseenter", layer, function () {
      map.getCanvas().style.cursor = "pointer";
    });
    map.on("mouseleave", layer, function () {
      map.getCanvas().style.cursor = "";
    });
  });

  document.querySelectorAll("[data-segment]").forEach(function (element) {
    var found = data.segments.concat(data.unverified).filter(function (s) {
      return s.id === element.dataset.segment;
    })[0];
    if (!found) return;
    element.classList.add("jump");
    element.addEventListener("click", function () {
      box.scrollIntoView({ block: "center" });
      map.fitBounds(boundsOf(data.route.slice(found.from, found.to + 1)), {
        padding: 90,
        maxZoom: 16,
      });
    });
  });

  // The one thing here that needs a connection, and only when the reader asks for it. Under
  // everything: "places-far" is the lowest layer, and tiles above it hid each place on it.
  var background = document.getElementById("background");
  background.parentElement.hidden = false;
  background.addEventListener("change", function () {
    if (!background.checked) {
      map.removeLayer("tiles");
      map.removeSource("tiles");
      return;
    }
    map.addSource("tiles", {
      type: "raster",
      tiles: [data.background.url],
      tileSize: 256,
      maxzoom: data.background.maxzoom,
    });
    map.addLayer({ id: "tiles", type: "raster", source: "tiles" }, "places-far");
  });
})();
