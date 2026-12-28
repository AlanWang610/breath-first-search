"""GraphHopper behind the `Router` protocol (scope 4.3, 7.1; ADR 0001).

The only module in `core/` that knows GraphHopper exists. Everything above it sees
`route`, `alternatives` and `map_match`, and a costing model that is an opaque dict.

Four constraints M0.2 confirmed against a running server, all of which shape this file:

**Query-time custom models are `POST /route` only.** Not GET, not `/isochrone`, not
`/spt`, not `/map-matching`. So this adapter is POST-only, which is why there is no
convenience GET path to fall into by accident.

**They need flexible mode.** `ch.disable=true` on every request; the region config
prepares LM rather than CH for exactly this. A custom model sent to a CH-prepared profile
comes back as a 400 that reads like a schema error.

**Avoid-polygons go inline in the body as `areas`.** Named `custom_areas` are an
import-time artefact of the graph, so a plan cannot invent one — §13's build has to know
about them, and a per-plan avoidance has to travel with the request.

**`lts` is an encoded value on the graph, not something this sends.** ADR 0001: the import
writes it, `load()` rebuilds the encoding manager from the graph's own properties, and the
stock jar serves it. This module only *reads* it in a custom model.

`map_match` is a different endpoint with a different content type, and it is what risk R4
turned on: `POST /match` returns real `osm_way_id` values per edge, which is what scope
6.2's accepted-road set is built from. Repair mode does not use it — `core.geo.matching`
snaps geometrically instead — so a server without map-matching enabled degrades rather
than fails.
"""

from __future__ import annotations

import itertools
import re
import time
from bisect import bisect_right
from ipaddress import ip_address
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from longrun.core.data.cache import CacheMiss
from longrun.core.geo.gpx import DEFAULT_DEDUPE_M, cumulative_after_normalize, densify, normalize
from longrun.core.models.context import BudgetExceeded
from longrun.core.models.geometry import LatLon, Pin, Route, RoutePoint, RouteSource
from longrun.core.models.routing import (
    FERRY,
    FERRY_SIGN,
    NOT_REQUESTED,
    NOT_RETURNED,
    Cue,
    CueSheet,
    flag_ambiguity,
)
from longrun.core.routing.base import (
    CostingModel,
    NoRouteError,
    RouterTooSlow,
    RouterUnavailable,
)
from longrun.core.routing.custom_model import (
    COLLECTOR_ROAD_CLASSES,
    PATH_ROAD_CLASSES,
    UNPAVED_SURFACES,
)
from longrun.core.routing.detour import detour_area, detour_waypoints
from longrun.core.routing.tuning import RouteSummary, WayClass

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable, Sequence
from dataclasses import dataclass

#: Where a local GraphHopper listens, and the environment variable that moves it.
DEFAULT_URL = "http://localhost:8989"
URL_ENV_VAR = "LONGRUN_GRAPHHOPPER_URL"

#: Seconds. A pedestrian route across a region is well under a second; this is the budget
#: for a server that is starting up or swapping, not for the routing itself.
TIMEOUT_S = 30.0

#: How much longer than its limit the server has to send what it found.
ANSWER_GRACE_S = 2.0

#: How far a match looks for the way from one point of a line to the next, in junctions, and how
#: near each other a line's points are for that to be plenty (ADR 0131). The server tries every
#: street near a point against every one near the next, and where two of those hardly connect it
#: walks the whole city to find that out: a stored 104 km plan that left Boston by ferry took it
#: 36 s of the 30 it is given. No plan drawn now goes by boat, and a runner's own GPX still may.
#: With points 200 m apart 500 junctions were enough on every line measured; a line this project
#: draws has one at least every 50 m.
MATCH_NODES = 1000
MATCH_GAP_M = 100.0

#: GraphHopper's own profile names, as `deploy/graphhopper/config-bayarea-lts.yml` defines
#: them. `car` exists for `crew_points`' drive times (scope 7.7), not for runners.
FOOT_PROFILE = "foot"
CAR_PROFILE = "car"

#: No boat, in a route on foot. GraphHopper's foot profile takes one, and paces it as running:
#: a run from Long Wharf to East Boston was 1.8 km, 0.9 km of it by water. Sent with every
#: request, because a rule in the router's own configuration wants its graph built again.
NO_FERRY: dict[str, str] = {"if": "road_environment == FERRY", "multiply_by": "0"}


#: The path details a route summary is read from: the three encoded values
#: `tuning.WayClass` is made of, asked for in the router's own vocabulary so a summary
#: counts exactly what a custom model's terms can match (ADR 0020, amended in M23).
SUMMARY_DETAILS: tuple[str, ...] = ("lts", "surface", "road_class")

#: The same and which way each edge is, for lines that are matched against a history.
MATCH_DETAILS: tuple[str, ...] = ("osm_way_id", *SUMMARY_DETAILS)


def url_from_env(env: dict[str, str] | None = None) -> str:
    import os

    source = os.environ if env is None else env
    return source.get(URL_ENV_VAR, "").strip() or DEFAULT_URL


def _area_ids(polygons: list[dict[str, Any]]) -> list[str]:
    """Each area's id as GraphHopper will take it: letters, digits and underscores, unique.

    The project numbers an area `avoid-0` - `longrun edit avoid`, the API's drawn polygon,
    `--avoid-polygon` and `--avoid-name` all do - and GraphHopper 11 refuses a hyphen in an
    area id with a 400: *"Only letters, numbers and underscore are allowed."* Every avoid area
    sent to a live router failed, and nothing saw it: the goldens replay cassettes, and none
    of them avoids anything. The first live router on this host (M27) found it. Mapped here,
    at the wire, so a stored request keeps the id the runner was shown.
    """
    import re

    out: list[str] = []
    for index, polygon in enumerate(polygons):
        area_id = re.sub(r"[^A-Za-z0-9_]", "_", str(polygon.get("id") or f"avoid_{index}"))
        if not area_id[0].isalpha():
            area_id = f"area_{area_id}"
        while area_id in out:
            area_id = f"{area_id}_{index}"
        out.append(area_id)
    return out


def _area_priority(polygon: dict[str, Any]) -> str:
    """What an area multiplies priority by: closed, unless it is one that says otherwise.

    Only `avoid.street_area` says so, for the corners beside a street's crossings.
    """
    said = (polygon.get("properties") or {}).get("multiply_by")
    return f"{float(said):g}" if said else "0"


def route_body(
    waypoints: Sequence[LatLon],
    profile: str = FOOT_PROFILE,
    avoid_polygons: list[dict[str, Any]] | None = None,
    custom_model: CostingModel | None = None,
    alternatives: int = 0,
    *,
    instructions: bool = False,
    details: Sequence[str] = (),
) -> dict[str, Any]:
    """The POST body for one routing request.

    A named function with its own test because it is the whole contract with the router,
    and because two of its fields are easy to get subtly wrong: `points` is
    **[lon, lat]** where every other coordinate in this codebase is (lat, lon), and
    `ch.disable` has to be present or a custom model is silently ignored on a CH profile.
    """
    body: dict[str, Any] = {
        "profile": profile,
        "points": [[point.lon, point.lat] for point in waypoints],
        "points_encoded": False,
        # Always emitted, including when False. GraphHopper's own default for this is
        # *true*, so dropping the key from the body would silently turn instructions on
        # and grow every response. The elision that keeps cassettes valid is a property
        # of the cache-key args dict only - see `cached.route_args`. Blurring those two
        # is how this gets built wrong.
        "instructions": instructions,
        "elevation": False,
        # Flexible mode. Without it a custom model is either ignored or rejected, and the
        # difference between those two is a routing result that looks fine and is not.
        "ch.disable": True,
    }
    model = dict(custom_model or {})
    if avoid_polygons:
        # `areas` is a GeoJSON FeatureCollection in the body; the custom model refers to
        # its features by id in a `priority` rule.
        ids = _area_ids(avoid_polygons)
        model["areas"] = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "id": area_id,
                    "properties": {},
                    "geometry": polygon.get("geometry", polygon),
                }
                for area_id, polygon in zip(ids, avoid_polygons, strict=True)
            ],
        }
        model.setdefault("priority", [])
        model["priority"] = list(model["priority"]) + [
            {"if": f"in_{area_id}", "multiply_by": _area_priority(polygon)}
            for area_id, polygon in zip(ids, avoid_polygons, strict=True)
        ]
    if profile == FOOT_PROFILE:
        model["priority"] = [*model.get("priority", ()), NO_FERRY]
    if model:
        body["custom_model"] = model
    if alternatives > 0:
        body["algorithm"] = "alternative_route"
        body[MAX_PATHS] = alternatives
    if details:
        # Per-interval values of the named encoded values, indexed into `points`. Absent
        # unless asked for, and keyed in `cached.route_args` only when present, so every
        # request recorded before M23 hashes as it always did.
        body["details"] = list(details)
    return body


MAX_PATHS = "alternative_route.max_paths"

#: How far a place somebody gave may be moved before it is asked whether it was on a bridge or in
#: a tunnel, and how near one it then has to be (ADR 0139). Of 937 mapped places within 40 m of
#: one, two were taken onto it; of the bridges whose middle was moved that far, every one. The
#: width of a deck is in the second: its walkway is up to 12 m from the middle of the road.
GIVEN_FAR_M = 50.0
NEAR_M = 15.0

#: The same for a pin, which is on its line exactly where the line was drawn and as near as a
#: watch where it was supplied. Between `PIN_FAR_M` and `NEAR_M` only the first kind is moved:
#: a noisy line on a street over a tunnel is as near the tunnel as it is the street.
PIN_FAR_M = 5.0
PIN_ON_M = 1.0

#: What is still kept off when a point is asked for where it is. A boat, always, and a tunnel for
#: a car: a crew is met on the ground over it.
KEPT_OFF: dict[str, list[str]] = {FOOT_PROFILE: ["ferry"], CAR_PROFILE: ["ferry", "tunnel"]}


def where_asked(
    ask: Callable[[dict[str, Any], list[LatLon]], list[dict[str, Any]]],
    body: dict[str, Any],
    waypoints: Sequence[LatLon],
) -> list[dict[str, Any]]:
    """The router's answer, with no point moved off the bridge or out of the tunnel it is on.

    Every region's router is configured to take a point to the nearest way that is neither
    (`routing.snap_preventions_default`), and says where it took it. That is right for a place
    beside or over one: a corner above a tunnel must not begin inside it. So the router is asked
    without that rule only where it moved a point far, and the answer is used only where that puts
    the point back. The rule holds for a whole request, so a point that is not in question is asked
    for where the first answer had it.

    The first answer stands where another cannot be had.
    """
    first = ask(body, list(waypoints))
    kept_off = {"snap_preventions": KEPT_OFF[body["profile"]]}
    alone = {key: body[key] for key in body if key not in ("details", "algorithm", MAX_PATHS)}

    def is_on_one(point: LatLon, was_m: float) -> bool:
        """Asked of the point by itself. A place in a park is as far from any way, and there the
        line, which can be 100 km, is not asked for twice to find that out."""
        at = [point.lon, point.lat]
        found = ask({**alone, "instructions": False, "points": [at, at], **kept_off}, [point] * 2)
        return any(_is_back(point, was_m, now_m) for now_m in _moved_m(found, [point] * 2))

    try:
        moved = [
            i
            for i, (point, was_m) in enumerate(
                zip(waypoints, _moved_m(first, waypoints), strict=False)
            )
            if _is_far(point, was_m) and is_on_one(point, was_m)
        ]
        if not moved:
            return first
        there = first[0]["snapped_waypoints"]["coordinates"]
        points = [
            point if i in moved else LatLon(lat=float(there[i][1]), lon=float(there[i][0]))
            for i, point in enumerate(waypoints)
        ]
        again = [[point.lon, point.lat] for point in points]
        return ask({**body, "points": again, **kept_off}, points)
    except (NoRouteError, RouterUnavailable, BudgetExceeded):
        return first


def _moved_m(paths: list[dict[str, Any]], waypoints: Sequence[LatLon]) -> list[float]:
    """How far the router took each point to reach a way, or nothing where it did not say."""
    from longrun.core.geo.gpx import haversine_m

    there = ((paths[0].get("snapped_waypoints") or {}) if paths else {}).get("coordinates") or []
    if len(there) != len(waypoints):
        return []
    return [
        haversine_m(p.lat, p.lon, float(at[1]), float(at[0]))
        for p, at in zip(waypoints, there, strict=True)
    ]


def _is_far(point: LatLon, moved_m: float) -> bool:
    return moved_m > (PIN_FAR_M if isinstance(point, Pin) else GIVEN_FAR_M)


def _is_back(point: LatLon, was_m: float, now_m: float) -> bool:
    if isinstance(point, Pin) and was_m <= NEAR_M:
        return now_m <= PIN_ON_M
    return now_m <= NEAR_M


def path_way_classes(path: dict[str, Any]) -> list[tuple[WayClass, float]]:
    """A routed path as `(WayClass, metres)` per edge, read off its own `details`.

    Pure, and deliberately on the router's **raw** points, before `path_to_route`
    normalises and densifies them: the detail intervals index those points, and a summary
    read against any others would attribute metres to the wrong class.

    An interval is `[from, to, value]` over point indices, covering edges `from..to-1`.
    Three spellings are reconciled here and nowhere else:

    * `lts` 0 is `None`. The importer stores 0 on ways it could not score (docs/tuning.md),
      and charging those the LTS 2 multiplier would fit a parameter to missing data.
    * `surface` and `road_class` arrive lowercase; custom-model expressions spell them
      upper case. Compared upper case, against the very tuples the terms are built from.
    * A detail the path does not carry is unknown on every edge, never a default.
    """
    from longrun.core.geo.gpx import haversine_m

    coordinates = (path.get("points") or {}).get("coordinates") or []
    edges = max(len(coordinates) - 1, 0)
    details = path.get("details") or {}

    def per_edge(name: str) -> list[Any]:
        values: list[Any] = [None] * edges
        for start, end, value in details.get(name) or []:
            for index in range(max(int(start), 0), min(int(end), edges)):
                values[index] = value
        return values

    lts, surface, road_class = per_edge("lts"), per_edge("surface"), per_edge("road_class")
    out: list[tuple[WayClass, float]] = []
    for index in range(edges):
        (lon_a, lat_a), (lon_b, lat_b) = coordinates[index][:2], coordinates[index + 1][:2]
        metres = haversine_m(float(lat_a), float(lon_a), float(lat_b), float(lon_b))
        level = lts[index]
        klass = str(road_class[index] or "").upper()
        out.append(
            (
                WayClass(
                    lts=int(level) if level not in (None, 0, "0") else None,
                    unpaved=str(surface[index] or "").upper() in UNPAVED_SURFACES,
                    is_path=klass in PATH_ROAD_CLASSES,
                    is_collector=klass in COLLECTOR_ROAD_CLASSES,
                ),
                metres,
            )
        )
    return out


#: Asked of every route and every match: which OSM way each edge is.
WAY_ID_DETAIL = "osm_way_id"


def _with_way_ids(
    points: list[RoutePoint], path: dict[str, Any], raw: list[tuple[float, float, float | None]]
) -> list[RoutePoint]:
    """The decoded points, each knowing the OSM way the router drew it along.

    GraphHopper's `[from, to, value]` ranges count the points **it** sent, and `normalize`
    then drops some of those and `densify` adds others, so a range read against the decoded
    points put every id some way along from where it belonged and left the end of the route
    with none (ADR 0090). They meet at the one thing both have: distance along the line.

    An edge runs from its first point up to its last, so a point where two ways meet is on
    the one being entered, and the finish is on the one it ends.
    """
    edges: list[int | None] = [None] * (len(raw) - 1)
    for entry in (path.get("details") or {}).get(WAY_ID_DETAIL) or []:
        try:
            start, end, value = int(entry[0]), int(entry[1]), entry[2]
        except (TypeError, ValueError, IndexError):
            continue
        if value is not None:
            for index in range(max(start, 0), min(end, len(edges))):
                edges[index] = int(value)
    if not any(edges):
        return points
    along = cumulative_after_normalize(raw)
    # A centimetre of slack: `densify` measures the line again, and a vertex it leaves in
    # place comes back a rounding error short of itself.
    return [
        p.model_copy(
            update={
                "way_id": edges[
                    min(max(bisect_right(along, p.cum_dist_m + 0.01) - 1, 0), len(edges) - 1)
                ]
            }
        )
        for p in points
    ]


def encoded_along(path: dict[str, Any]) -> list[tuple[float, dict[str, Any]]]:
    """The graph's own values along a routed path: `(from_m, {name: value})`, in order.

    Metres and not point indices, for `_with_way_ids`'s reason: the decoded line has other
    points. A new entry starts wherever any value changes, and `lts` 0 is None, a way the
    importer could not score (docs/tuning.md).
    """
    raw: list[tuple[float, float, float | None]] = [
        (float(c[1]), float(c[0]), None)
        for c in (path.get("points") or {}).get("coordinates") or []
    ]
    if len(raw) < 2:
        return []
    edges: list[dict[str, Any]] = [{} for _ in range(len(raw) - 1)]
    for name, intervals in (path.get("details") or {}).items():
        if name == WAY_ID_DETAIL:
            continue
        for start, end, value in intervals:
            for index in range(max(int(start), 0), min(int(end), len(edges))):
                edges[index][name] = None if name == "lts" and value == 0 else value
    along = cumulative_after_normalize(raw)
    out: list[tuple[float, dict[str, Any]]] = []
    for at, values in zip(along, edges, strict=False):
        if not out or out[-1][1] != values:
            out.append((at, values))
    return out


def _edges_under(path: dict[str, Any], route: Route) -> list[int]:
    """The index of the server's own edge under each point of the route decoded from it.

    `path_to_route` drops near-duplicate points and fills long gaps, so point *n* of the
    route is not point *n* of the path - and every `details` range indexes the path.
    `cumulative_after_normalize` says where each of the server's points landed on the
    decoded line. Where several landed on one place, the last of them starts the edge that
    leaves it. The last point belongs to the last edge.
    """
    coordinates = (path.get("points") or {}).get("coordinates") or []
    landed = cumulative_after_normalize([(float(c[1]), float(c[0]), None) for c in coordinates])
    last = max(len(landed) - 2, 0)
    # 5 cm: `densify` re-adds the distances, and a point is at least a metre from the next.
    return [min(bisect_right(landed, p.cum_dist_m + 0.05) - 1, last) for p in route.points]


def _way_ids_on(path: dict[str, Any], route: Route) -> list[int | None]:
    """The OSM way under each point of a decoded route."""
    ids = path_way_ids(path)
    return [ids[edge] for edge in _edges_under(path, route)]


def path_to_summary(path: dict[str, Any], name: str) -> RouteSummary:
    """A routed path as metres per way class - what a preference pair stores (ADR 0020)."""
    return RouteSummary.from_ways(name, path_way_classes(path))


def summary_details(*, has_lts: bool) -> tuple[str, ...]:
    """What to ask for. A graph built without the LTS importer has no `lts` to report, and
    asking for it is a routing error rather than an empty column."""
    return SUMMARY_DETAILS if has_lts else tuple(d for d in SUMMARY_DETAILS if d != "lts")


def path_to_route(path: dict[str, Any], route_id: str, source: RouteSource = "generated") -> Route:
    """One GraphHopper path as a `Route`, with cumulative distance recomputed.

    Recomputed rather than interpolated from `path["distance"]`: `Route` is the unit every
    scorer keys off, and `cum_dist_m` has to be the distance along *these* points. A
    proportional fill would put segment boundaries in the wrong place on any path whose
    points are unevenly spaced, which is every path a router returns.
    """
    coordinates = (path.get("points") or {}).get("coordinates") or []
    if len(coordinates) < 2:
        raise NoRouteError(
            LatLon(lat=0.0, lon=0.0),
            LatLon(lat=0.0, lon=0.0),
            detail="the router returned a path with fewer than two points",
        )
    # `normalize` then `densify`, which are opposite corrections to opposite defects and
    # a routed path needs both. A router emits near-coincident points where edges meet -
    # boundaries `segment_route` would split on that mean nothing - and then 133 m of
    # nothing along a straight street, which is coarser than every per-point measurement in
    # the system assumes. Running `normalize` first means the deduplication sees the
    # router's own points rather than the ones interpolation just invented.
    raw: list[tuple[float, float, float | None]] = [
        (float(c[1]), float(c[0]), None) for c in coordinates
    ]
    points = densify(normalize(raw))
    if len(points) < 2:
        raise NoRouteError(
            LatLon(lat=float(coordinates[0][1]), lon=float(coordinates[0][0])),
            LatLon(lat=float(coordinates[-1][1]), lon=float(coordinates[-1][0])),
            detail="the router returned a path with no length",
        )
    return Route(id=route_id, points=_with_way_ids(points, path, raw), source=source)


def on_this_machine(url: str) -> bool:
    """Whether a URL is a loopback address, by its host as written: no name is looked up."""
    host = urlsplit(url).hostname or ""
    try:
        return host == "localhost" or ip_address(host).is_loopback
    except ValueError:
        return False


class GraphHopperRouter:
    """`Router` over a GraphHopper server. POST only, flexible mode only."""

    name = "graphhopper"

    #: Told before a second request is made for one question, by whoever counts them.
    spend_again: Callable[[], None] | None = None

    def __init__(self, url: str | None = None, timeout_s: float = TIMEOUT_S) -> None:
        self.url = (url or url_from_env()).rstrip("/")
        self.timeout_s = timeout_s
        #: Whether asking it is an outside call (scope 6.4, ADR 0154).
        self.here = on_this_machine(self.url)

    # --- the protocol ---------------------------------------------------

    def route(
        self,
        waypoints: list[LatLon],
        profile: str = FOOT_PROFILE,
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: CostingModel | None = None,
    ) -> Route:
        body = route_body(
            waypoints, profile, avoid_polygons, custom_model, details=(WAY_ID_DETAIL,)
        )
        return path_to_route(where_asked(self.paths, body, waypoints)[0], route_id="generated")

    def route_cues(
        self,
        waypoints: list[LatLon],
        profile: str = FOOT_PROFILE,
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: CostingModel | None = None,
    ) -> tuple[Route, CueSheet]:
        """One request, two decoders - the route and its turns from the same path."""
        body = route_body(
            waypoints,
            profile,
            avoid_polygons,
            custom_model,
            instructions=True,
            details=(WAY_ID_DETAIL,),
        )
        paths = where_asked(self.paths, body, waypoints)
        return path_to_route(paths[0], route_id="generated"), cue_sheet_of(paths[0])

    def route_summaries(
        self,
        waypoints: list[LatLon],
        profile: str = FOOT_PROFILE,
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: CostingModel | None = None,
        *,
        alternatives: int = 0,
        has_lts: bool = True,
        name: str = "route",
    ) -> list[tuple[Route, RouteSummary]]:
        """Each line, and what it is made of, from one request (M23).

        The summary is read off the same path the line is, for the reason `route_cues`
        gives: asking twice would draw a second line and the summary would describe neither.
        `alternatives` is a total including the primary, and only between two points.
        """
        body = route_body(
            waypoints,
            profile,
            avoid_polygons,
            custom_model,
            alternatives=alternatives if len(waypoints) == 2 else 0,
            details=(*summary_details(has_lts=has_lts), WAY_ID_DETAIL),
        )
        return summaries_of(where_asked(self.paths, body, waypoints), name)

    def drive_legs(self, waypoints: list[LatLon]) -> list[DriveLeg]:
        """The drive between each two consecutive points, on the car profile (scope 7.7)."""
        return legs_of(where_asked(self.paths, drive_body(waypoints), waypoints)[0])

    def walks_m(self, here: LatLon, places: list[LatLon], *, back: bool = False) -> list[float]:
        """The walk to each place, or `back` from it, in metres (scope 7.7, ADR 0146)."""
        paths = self.paths(walk_body(here, places), walk_points(here, places))
        return walks_of(paths[0], here, places, back=back)

    def alternatives(
        self,
        gpx: Route,
        around: tuple[float, float] | None = None,
        k: int = 3,
        *,
        profile: str = FOOT_PROFILE,
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: CostingModel | None = None,
    ) -> list[Route]:
        """Candidates to score: a detour around a span, or whole-route alternatives.

        `around=(start_m, end_m)` is scope 8.1 step 6's actual request - reroute the part
        that was flagged and keep the rest - and it is built from two pieces that are
        useless apart. The via points either side of the span hold the rest of the route;
        the avoid-area over the span is what makes the answer different at all. Measured
        on a live graph: via points alone return the original line **to the metre**. See
        `core.routing.detour`.

        `around=None` keeps the old behaviour, whole-route alternatives between the same
        endpoints, which is what a caller wants when the whole route is the problem.

        Two facts about GraphHopper that the shape of this method is built around, both
        measured rather than read:

        * `alternative_route.max_paths` is a **total, not an extra**. With `k=3` the first
          path returned is the primary - for the same endpoints, the original route, which
          diverges from itself by 0 m. A caller that already holds the primary (generate
          mode does; it just drew it) asks for one more than it wants and skips the first.
        * **The alternatives algorithm cannot be combined with via points.** Asking for
          both answers `"Currently alternative routes work only with start and end point.
          You tried to use: 4 points"`. A detour is pinned by via points, so a detour
          request is a single-answer request: `k` is honoured for `around=None` and
          ignored for a span. That is not a limitation worth working around by inventing
          candidates the router did not offer - scope 8.1 step 6 iterates over flagged
          *segments*, so the breadth comes from asking about more of them.
        """
        if len(gpx.points) < 2:
            return []

        if around is None:
            waypoints: list[LatLon] = [
                Pin(lat=gpx.points[0].lat, lon=gpx.points[0].lon),
                Pin(lat=gpx.points[-1].lat, lon=gpx.points[-1].lon),
            ]
            areas = list(avoid_polygons or [])
        else:
            start_m, end_m = around
            waypoints = detour_waypoints(gpx, start_m, end_m)
            if len(waypoints) < 2:
                return []
            areas = [*(avoid_polygons or []), detour_area(gpx, start_m, end_m)]

        body = route_body(
            waypoints,
            profile=profile,
            avoid_polygons=areas or None,
            custom_model=custom_model,
            # Only between two points. With via points the server refuses the request
            # outright rather than degrading, and the refusal is a `NoRouteError` that
            # this method would then swallow into an empty list - a detour that silently
            # never happens.
            alternatives=k if len(waypoints) == 2 else 0,
            details=(WAY_ID_DETAIL,),
        )
        try:
            paths = where_asked(self.paths, body, waypoints)
        except (RouterUnavailable, NoRouteError):
            # An alternatives failure degrades scope 8.1 step 6 to flag-but-don't-fix,
            # exactly as `NullRouter` does. It must never take a plan down.
            return []
        return lines_of(paths, "alt")

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        """Snap a track to the graph, returning per-point OSM way ids where the server can.

        Risk R4's answer: `POST /match` returns real `osm_way_id` values per edge on GH 11,
        which is what scope 6.2's accepted-road set needs. A server without map-matching
        enabled returns the track unchanged with no ids, which is what `NullRouter` does —
        an unmatched route is still scoreable from geometry alone.
        """
        try:
            return self.match_ids(track)
        except RouterUnavailable:
            return track, [None] * len(track.points)

    def match_ids(self, track: Route) -> tuple[Route, list[int | None]]:
        """`map_match`, raising `RouterUnavailable` when it was not this ground's graph that
        answered: nothing did, or another city's router. The fall-back reads the same either
        way, and only the graph's own "no match" is worth remembering."""
        path = self._match(track, ("osm_way_id",))
        if path is None:
            return track, [None] * len(track.points)
        # The track's own provenance, not this decoder's default: a match is a *reading*
        # of the line it was given, snapped to the graph, and calling a matched user GPX
        # "generated" would file the runner's own route under the router's name.
        matched = path_to_route(path, route_id=track.id, source=track.source)
        return matched, _way_ids_on(path, matched)

    def matched_classes(
        self, track: Route, *, has_lts: bool = True
    ) -> tuple[Route, list[int | None], list[WayClass]]:
        """`map_match`, plus what each point's edge is made of (scope 6.2's surfaces).

        One request for both, because a history is hundreds of activities. Not on the
        `Router` protocol: only `ingest-history` and `tune --history` ask, by name.

        Asked again without `lts` when the first answer is nothing: a graph built without
        the LTS importer refuses the detail, and its way ids and surfaces are still good.
        """
        path = self._match(track, ("osm_way_id", *summary_details(has_lts=has_lts)))
        if path is None and has_lts:
            path = self._match(track, ("osm_way_id", *summary_details(has_lts=False)))
        if path is None:
            raise RouterUnavailable("the server did not match this track")
        matched = path_to_route(path, route_id=track.id, source=track.source)
        classes = [klass for klass, _ in path_way_classes(path)]
        return (
            matched,
            _way_ids_on(path, matched),
            [classes[edge] for edge in _edges_under(path, matched)],
        )

    def _match(self, track: Route, details: Sequence[str]) -> dict[str, Any] | None:
        """The match with these details, or `None` when this ground's graph has none to give."""
        try:
            return self._matched(track, details=list(details))
        except NoRouteError as exc:
            if exc.elsewhere(track.points):
                raise RouterUnavailable(str(exc)) from exc
            return None
        except (CacheMiss, RouterUnavailable):
            # Never swallowed. `CacheMiss` is a `LookupError`, so the bare handler below
            # would turn an offline miss into a silent fall-back to geometric snapping -
            # a wrong answer that looks exactly like a right one, in the one place the
            # whole cassette design exists to make loud. Scope 4.4's rule, and M5.4's.
            raise
        except Exception as exc:  # matching is optional, so `map_match` falls back
            raise RouterUnavailable(f"no match from GraphHopper at {self.url}: {exc}") from exc

    def match_cues(self, track: Route) -> CueSheet:
        """The turns along a line somebody already has, by matching it to the graph (7.2)."""
        return cue_sheet_of(self.match_path(track))

    # --- transport ------------------------------------------------------

    def match_path(self, track: Route) -> dict[str, Any]:
        """The server's raw answer to `/match` with instructions, as `paths` is for `/route`.

        Raises where `map_match` falls back. A route scores without its way ids, so a match
        that fails is a lowered confidence there; a cue sheet with no turns in it is a claim.
        """
        return self._matched(track, instructions="true")

    def _matched(self, track: Route, **asked: Any) -> dict[str, Any]:
        """What `/match` says of a line, raising whatever kept it from being an answer.

        A line whose points are close together is asked about with a limit on how far the server
        looks between two of them. A line that was drawn gets the same answer with it. One that
        leaves the streets, or a noisy recording, may need a long way round to be matched at all,
        so a refusal is asked again without it, in the time the first one left. On about one noisy
        recording in fifty it answers with another line, and neither is the better one (ADR 0131).
        """
        if not _is_close_set(track):
            return self._match_once(track, self.timeout_s, asked)
        until = time.perf_counter() + self.timeout_s
        try:
            limited = {**asked, "max_visited_nodes": MATCH_NODES}
            return self._match_once(track, self.timeout_s, limited)
        except NoRouteError as exc:
            if exc.elsewhere(track.points):
                raise
        if self.spend_again is not None:
            self.spend_again()
        return self._match_once(track, max(until - time.perf_counter(), 1.0), asked)

    def _match_once(self, track: Route, wait_s: float, asked: dict[str, Any]) -> dict[str, Any]:
        """One `POST /match`.

        One request however long the line is. Cut into pieces and joined, a line that comes back
        over its own ground is told another turn there: the server splits a street wherever a
        point of the line falls on it, and a piece has only its own points (ADR 0090).

        **A GPX body, not JSON.** `/match` is a different endpoint from `/route` with a
        different content type, and posting JSON to it returns `415 Unsupported Media Type` -
        which this used to swallow into "no match", so every generated route silently fell
        back to no way ids at all.
        """
        import httpx

        from longrun.core.geo.gpx import gpx_string

        try:
            response = httpx.post(
                f"{self.url}/match",
                content=gpx_string(track).encode("utf-8"),
                headers={"Content-Type": "application/gpx+xml"},
                params={
                    "profile": FOOT_PROFILE,
                    "points_encoded": "false",
                    "ch.disable": "true",
                    **asked,
                },
                timeout=wait_s,
            )
        except httpx.HTTPError as exc:
            raise RouterUnavailable(f"no GraphHopper at {self.url}: {exc}") from exc
        ends = [LatLon(lat=p.lat, lon=p.lon) for p in (track.points[0], track.points[-1])]
        if response.status_code >= 400:
            raise self._refused(response, track.points, says_edges=False)
        paths = response.json().get("paths") or []
        if not paths:
            raise NoRouteError(
                ends[0], ends[1], detail="the line could not be matched to the graph"
            )
        return dict(paths[0])

    def encoded_values(self) -> frozenset[str]:
        """What a custom model may name on this graph, from `GET /info`.

        Asked before a slope is named: a graph without one refuses the whole request, and
        that refusal reads as "no route between these points".
        """
        import httpx

        try:
            response = httpx.get(f"{self.url}/info", timeout=self.timeout_s)
            response.raise_for_status()
            return frozenset(response.json().get("encoded_values") or {})
        except (httpx.HTTPError, ValueError) as exc:
            raise RouterUnavailable(f"no GraphHopper at {self.url}: {exc}") from exc

    def paths(self, body: dict[str, Any], waypoints: Sequence[LatLon]) -> list[dict[str, Any]]:
        """Post a routing request and return the server's **raw** path dicts.

        Public since M5.4, and raw on purpose: a cached router records exactly what the
        server said and `path_to_route` stays the single decoder, so a cassette holds the
        bytes rather than one reading of them. The same argument `freeze-fixture` makes
        about going through the production store, and M4's about caching a feed payload
        rather than the features parsed out of it.
        """
        import httpx

        # The server is told the limit too. Without it a search nobody is waiting for any more
        # goes on at full tilt: one abandoned set of alternatives over 80 km kept the graph
        # busy for minutes, and every later request timed out behind it (ADR 0090). It goes in
        # here and not in `route_body`, whose contents are what a recording is keyed on.
        limit_s = self.timeout_s
        sent = {**body, "timeout_ms": int(limit_s * 1000)}
        too_slow = f"GraphHopper at {self.url} did not finish within {limit_s:.0f} s"
        begun = time.monotonic()
        try:
            response = httpx.post(f"{self.url}/route", json=sent, timeout=limit_s + ANSWER_GRACE_S)
        except httpx.ReadTimeout as exc:
            raise RouterTooSlow(too_slow) from exc
        except httpx.HTTPError as exc:
            raise RouterUnavailable(f"no GraphHopper at {self.url}: {exc}") from exc

        if response.status_code >= 400:
            # A search cut off at its limit answers "Connection between locations not found",
            # word for word what it says of two points with no path between them. Recorded as
            # that, it would be believed for as long as the graph lasts.
            if time.monotonic() - begun >= limit_s:
                raise RouterTooSlow(too_slow)
            raise self._refused(response, waypoints)
        paths = response.json().get("paths") or []
        if not paths:
            raise NoRouteError(waypoints[0], waypoints[-1], detail="the router returned no paths")
        return list(paths)

    def _refused(
        self, response: Any, points: Sequence[LatLon | RoutePoint], *, says_edges: bool = True
    ) -> Exception:
        """`_routing_error`, naming this router when it serves none of the ground asked about.

        `/route` says where its graph ends and `/match` only that the track is broken, so a
        refusal without edges is checked against `/info`.
        """
        ends = [LatLon(lat=p.lat, lon=p.lon) for p in (points[0], points[-1])]
        error = _routing_error(response, ends)
        if not isinstance(error, NoRouteError):
            return error
        if error.bounds is None and not says_edges:
            error.bounds = self._bounds()
        if not error.elsewhere(points) or error.bounds is None:
            return error
        west, south, east, north = error.bounds
        return NoRouteError(
            ends[0],
            ends[1],
            detail=f"the router at {self.url} is another area's, latitude {south:.2f} to "
            f"{north:.2f} and longitude {west:.2f} to {east:.2f} ({error.detail})",
            bounds=error.bounds,
        )

    def _bounds(self) -> tuple[float, float, float, float] | None:
        """West, south, east and north of the graph this server holds, if it says."""
        import httpx

        try:
            box = httpx.get(f"{self.url}/info", timeout=self.timeout_s).json()["bbox"]
            west, south, east, north = (float(each) for each in box[:4])
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return None
        return west, south, east, north


@dataclass(frozen=True)
class DriveLeg:
    """One drive between two points."""

    seconds: float
    metres: float


#: GraphHopper's per-leg path details: one interval per pair of consecutive points.
LEG_DETAILS = ("leg_time", "leg_distance")


def _is_close_set(track: Route) -> bool:
    """Whether every point of a line is near enough the next for `MATCH_NODES` to be plenty."""
    marks = [p.cum_dist_m for p in track.points]
    return all(b - a <= MATCH_GAP_M for a, b in itertools.pairwise(marks))


def drive_body(waypoints: Sequence[LatLon]) -> dict[str, Any]:
    """One request for every leg, rather than one per leg."""
    return route_body(waypoints, CAR_PROFILE, details=LEG_DETAILS)


#: What tells one walk from the next. Of its own, so that no answer to another question has it.
WALK_DETAILS = ("leg_distance",)


def walk_points(here: LatLon, places: Sequence[LatLon]) -> list[LatLon]:
    """Out to each place and back again: every walk in one request and not one each."""
    return [here, *(point for place in places for point in (place, here))]


def walk_body(here: LatLon, places: Sequence[LatLon]) -> dict[str, Any]:
    return route_body(walk_points(here, places), FOOT_PROFILE, details=WALK_DETAILS)


def walks_of(
    path: dict[str, Any], here: LatLon, places: Sequence[LatLon], *, back: bool = False
) -> list[float]:
    """The walk from `here` to each of `places`, or `back` from each, off a path that was asked for
    with `walk_body`. What the router moved a point by to reach a way is walked too."""
    points = walk_points(here, places)
    legs = [float(m) for _, _, m in (path.get("details") or {}).get("leg_distance") or []]
    if len(legs) != len(points) - 1:
        raise RouterUnavailable("the router's answer has no length for each walk")
    moved = _moved_m([path], points) or [0.0] * len(points)
    return [legs[2 * n + back] + moved[0] + moved[2 * n + 1] for n in range(len(places))]


def legs_of(path: dict[str, Any]) -> list[DriveLeg]:
    """The legs of a path that was asked for `LEG_DETAILS`. Times arrive in milliseconds."""
    details = path.get("details") or {}
    return [
        DriveLeg(seconds=float(ms) / 1000.0, metres=float(m))
        for (_, _, ms), (_, _, m) in zip(
            details.get("leg_time") or [], details.get("leg_distance") or [], strict=True
        )
    ]


def lines_of(paths: list[dict[str, Any]], name: str) -> list[Route]:
    """Every path that goes anywhere. The two ends of a flagged stretch can be one place, on a
    line that runs up a street and back, and the way between them is then no line at all: it
    took down the repair of an 80 km GPX."""
    out = []
    for index, path in enumerate(paths):
        try:
            out.append(path_to_route(path, route_id=f"{name}-{index}"))
        except NoRouteError:
            continue
    return out


def summaries_of(paths: list[dict[str, Any]], name: str) -> list[tuple[Route, RouteSummary]]:
    """Every path as its `Route` and its summary; the primary is `name`, the rest `name-altN`."""
    out: list[tuple[Route, RouteSummary]] = []
    for index, path in enumerate(paths):
        label = name if index == 0 else f"{name}-alt{index}"
        out.append((path_to_route(path, route_id=label), path_to_summary(path, label)))
    return out


def _routing_error(response: Any, waypoints: Sequence[LatLon]) -> Exception:
    """GraphHopper's error body, turned into the error scope 6.4 asks for.

    A pedestrian graph disconnects at bridges and interchanges far more often than people
    expect, and GraphHopper says so precisely — "Connection between locations not found"
    with the point index. Collapsing that into "routing failed" throws away the only part
    a user could act on.
    """
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    messages = [str(hint.get("message") or "") for hint in (payload.get("hints") or [])]
    detail = payload.get("message") or "; ".join(m for m in messages if m) or response.text[:200]
    # A timeout or a throttle is the server, not the graph: an outage, which a cassette must
    # never record as "no route" (`CachedRouter` records the graph's answers, M28).
    if response.status_code >= 500 or response.status_code in (408, 429):
        return RouterUnavailable(f"GraphHopper returned {response.status_code}: {detail}")
    return no_route(waypoints, detail)


def path_way_ids(path: dict[str, Any]) -> list[int | None]:
    """The OSM way of each of a path's own points, where `osm_way_id` was asked for.

    The ranges are over *point indices* and are half-open at the end, which is the detail
    that makes an off-by-one here invisible: a route would score with every way id shifted
    one point along, and every tag-driven scorer would quietly describe the wrong way.
    """
    ids: list[int | None] = [None] * len((path.get("points") or {}).get("coordinates") or [])
    for entry in (path.get("details") or {}).get(WAY_ID_DETAIL) or []:
        try:
            start, end, value = int(entry[0]), int(entry[1]), entry[2]
        except (TypeError, ValueError, IndexError):
            continue
        if value is None:
            continue
        for index in range(max(start, 0), min(end, len(ids))):
            ids[index] = int(value)
    return ids


_BOUNDS = re.compile(r"the bounds are: ([-\d.]+),([-\d.]+),([-\d.]+),([-\d.]+)")


_LOST_POINT = re.compile(r"Cannot find point (\d+)")


def no_route(waypoints: Sequence[LatLon], detail: str) -> NoRouteError:
    """The graph's refusal, with its edges when it said a point was past them, and which point
    when it said no path comes near one.

    One function for a live answer and a recorded one, which keeps only the words. GraphHopper
    gives west, east, south, north.
    """
    found = _BOUNDS.search(detail)
    bounds = None
    if found is not None:
        west, east, south, north = (float(each) for each in found.groups())
        bounds = (west, south, east, north)
    lost = _LOST_POINT.search(detail)
    return NoRouteError(
        waypoints[0],
        waypoints[-1],
        detail=detail,
        bounds=bounds,
        point=int(lost.group(1)) if lost else None,
    )


__all__ = [
    "CAR_PROFILE",
    "DEFAULT_URL",
    "FOOT_PROFILE",
    "NO_FERRY",
    "TIMEOUT_S",
    "URL_ENV_VAR",
    "GraphHopperRouter",
    "no_route",
    "path_to_route",
    "route_body",
    "url_from_env",
    "where_asked",
]


#: GraphHopper's `sign` vocabulary (GH 11).
#:
#: A code absent from this table renders as `f"sign {n}"` rather than as "straight": an
#: unrecognised manoeuvre is not a non-manoeuvre, and a cue sheet that says "continue" at a
#: fork is worse than one that admits it does not know.
TURN_SIGNS: dict[int, str] = {
    -98: "u-turn",
    -8: "left u-turn",
    -7: "keep left",
    -3: "sharp left",
    -2: "left",
    -1: "slight left",
    0: "straight",
    1: "slight right",
    2: "right",
    3: "sharp right",
    4: "arrive",
    5: "arrive at via point",
    6: "roundabout",
    7: "keep right",
    8: "right u-turn",
    FERRY_SIGN: FERRY,
}


def path_to_cues(path: dict[str, Any], *, dedupe_m: float = DEFAULT_DEDUPE_M) -> list[Cue]:
    """One path's turn instructions, located by distance along the route.

    A **second** decoder, deliberately not folded into `path_to_route`. That one is the
    single decoder for geometry and runs on every replayed route, every alternative and
    every map-match result - including the synthetic `{"points": {"coordinates": ...}}` dict
    `CachedRouter.map_match` builds. Teaching it about turns would staple instruction text
    onto all of them, and onto both sides of every `route_diff`.

    Returns `[]` for any path with no `instructions` key, which is every cassette recorded
    before M10. A caller that needs to tell "no turns" from "not asked" uses `cue_sheet_of`.
    """
    coordinates = (path.get("points") or {}).get("coordinates") or []
    instructions = path.get("instructions")
    if not instructions or len(coordinates) < 2:
        return []

    # The same tuple construction `path_to_route` uses, so the two frames are the same by
    # construction rather than by coincidence.
    raw: list[tuple[float, float, float | None]] = [
        (float(c[1]), float(c[0]), None) for c in coordinates
    ]
    cumulative = cumulative_after_normalize(raw, dedupe_m=dedupe_m)

    cues: list[Cue] = []
    for instruction in instructions:
        interval = instruction.get("interval") or [0, 0]
        # Clamped rather than trusted: a malformed interval must not raise inside a decoder
        # a scored plan depends on.
        index = min(max(int(interval[0]), 0), len(coordinates) - 1)
        sign = instruction.get("sign")
        street = instruction.get("street_name")
        cues.append(
            Cue(
                cum_dist_m=cumulative[index],
                sign=sign,
                manoeuvre=TURN_SIGNS.get(sign, f"sign {sign}") if sign is not None else "",
                text=str(instruction.get("text") or ""),
                street_name=street or None,
                lat=float(coordinates[index][1]),
                lon=float(coordinates[index][0]),
                distance_m=float(instruction.get("distance") or 0.0),
            )
        )

    return flag_ambiguity(cues)


def cue_sheet_of(path: dict[str, Any]) -> CueSheet:
    """`path_to_cues` plus the distinction it cannot make: turns, none, or not asked."""
    if "instructions" not in path:
        return CueSheet(checked=False, reason=NOT_REQUESTED)
    cues = path_to_cues(path)
    if not cues:
        return CueSheet(checked=False, reason=NOT_RETURNED)
    return CueSheet(cues=cues, checked=True)
