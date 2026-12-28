"""A router that answers from the cassette, and is charged for the calls it makes.

Two separate jobs that the first draft of this milestone fused, and they are worth keeping
apart because only one of them needs a cache.

**Metering.** `grep Budget core/routing/` returned nothing before M5.4: no router call had
ever been charged to a budget, so scope 6.4's 200-call cap counted forecasts and adapters
and not the calls scope 8.1 step 6 makes most of - up to five rounds of them. That is one
line, inside the producer, so a replay costs nothing. A router on this machine is no external
service, and has a cap of its own (ADR 0154).

**Replay.** Without it no golden can exercise the loop, because the loop's whole subject is
what comes back from an alternative. `LONGRUN_OFFLINE=1` then makes a missing recording a
loud `CacheMiss` rather than a quiet network call.

Three rules, each of which fails silently if broken:

* **What is cached is the raw path dicts**, exactly as the server sent them, with
  `path_to_route` left as the single decoder. `SqliteCache.put` stores
  `json.dumps(value, default=str)`, so handing it a pydantic `Route` would store the
  model's *repr* and return a `str` on the next hit - which a scorer's blanket handler
  would report as "scorer failed" three layers away. Same argument as M4's: cache the feed
  payload, parse outside the cache.
* **The key is the graph, not the day.** `STATIC_DAY` is the convention `forecast.py`
  already uses for a date-free lookup, and a route is not a forecast. What a route *does*
  depend on is the graph it was drawn on, and scope 7 rebuilds that weekly - so the graph
  identity goes in the args. This is a new exception to the `(tool, args, date)` rule and
  not an extension of ADR 0007's: that one rests on a COG's bytes being content-addressed
  and immutable, and a route is neither.
* **A degraded empty is never stored.** `alternatives` swallows `RouterUnavailable` and
  `NoRouteError` into `[]`, and `[]` is perfectly cacheable - so one outage during a
  recording session would pin "no alternatives here" into a cassette for good. Only the
  inner router's *answers* are recorded; its failures are not.

  **"No route" is an answer, and is recorded (M28).** GraphHopper's "Connection between
  locations not found" is the graph's reply to that body - as fixed as a path, for the
  graph identity in the key - and is not an outage. Left unrecorded, kc-say's loop asked
  for a detour the Ward Parkway closure left no way around, got that answer live, and in
  replay met a `CacheMiss` where the answer should have been. It is stored as no paths
  with the router's own words, and replays as the same `NoRouteError`. An outage - a
  transport failure or a 5xx, `RouterUnavailable` - is still never stored.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from longrun.core.data.cache import COORD_PRECISION, STATIC_DAY, args_hash, fetch, peek
from longrun.core.geo.gpx import haversine_m
from longrun.core.models.geometry import LatLon, Pin, Route
from longrun.core.models.routing import CueSheet
from longrun.core.routing.base import CostingModel, NoRouteError, RouterUnavailable
from longrun.core.routing.detour import detour_area, detour_waypoints, round_coordinates
from longrun.core.routing.graphhopper import (
    FOOT_PROFILE,
    NO_FERRY,
    TIMEOUT_S,
    WALK_DETAILS,
    WAY_ID_DETAIL,
    DriveLeg,
    cue_sheet_of,
    drive_body,
    legs_of,
    lines_of,
    no_route,
    path_to_route,
    route_body,
    summaries_of,
    summary_details,
    walk_body,
    walk_points,
    walks_of,
    where_asked,
)

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.base import Cache
    from longrun.core.models.context import Budget
    from longrun.core.routing.tuning import RouteSummary


@runtime_checkable
class PathRouter(Protocol):
    """What this wrapper needs of the engine underneath it.

    Narrower than `Router` and deliberately so: what is worth caching is the **raw** answer
    and the single decoder above it, so the wrapper talks to `paths` rather than to
    `route`. Stated as a protocol rather than typed as `Router` because `Router` does not
    declare `paths` - it is a transport detail, and a `type: ignore` in its place would
    have hidden the requirement rather than recorded it.
    """

    def paths(self, body: dict[str, Any], waypoints: Sequence[LatLon]) -> list[dict[str, Any]]: ...

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]: ...

    def match_path(self, track: Route) -> dict[str, Any]: ...

    def encoded_values(self) -> frozenset[str]: ...


#: Tool names are provider-scoped and dotted, as `nws.points` and `open_meteo.forecast`
#: are. One neutral `route` key would collide across engines the first time a second one
#: appeared, and the cassette would answer a question it was never asked.
ROUTE_TOOL = "graphhopper.route"
MATCH_TOOL = "graphhopper.map_match"

#: How a matched point was given its way id, and part of a match's key. What is stored is the
#: decoded answer, so a decoding error is stored with it, and a key without this would go on
#: serving it (ADR 0017). Unnamed: ids by index, another edge's way at most points.
#: "distance": joined along a scaled line, wrong at one point in a hundred, at the boundaries.
WAY_IDS_BY = "vertex"

#: What a graph can be asked about: a fact of the graph, recorded under its identity.
INFO_TOOL = "graphhopper.info"


#: How far a recorded line's ends may be from the points asked for and still be an answer to
#: them. A point well inside a park is carried some way to a path; a city is further than this.
FITS_M = 1000.0

HELD = (
    "the router did not answer, so what one drew for this request before was used; which map "
    "that was drawn on is not recorded"
)


def stood_in(budget: Budget) -> str | None:
    """What to say of a line drawn on this budget when a recording stood in for the router."""
    return HELD if HELD in budget.degradation else None


def _rounded(waypoints: list[LatLon]) -> list[list[float]]:
    """Coordinates as they go into a cache key.

    `args_hash` does no rounding of its own - every caller does it, and `open_meteo_args`
    is the precedent. Without this a route requested from a point recomputed by floating
    point arithmetic misses a cassette it is identical to.
    """
    return [
        [round(point.lon, COORD_PRECISION), round(point.lat, COORD_PRECISION)]
        for point in waypoints
    ]


#: What a request is given to answer when the plan's time is all but gone.
LEAST_WAIT_S = 5.0

#: The same for the turns, which come last and are what the runner steers by. 100 km of them took
#: 3 to 9 s on a busy machine (ADR 0131), so five would lose the list of a plan its clock ended.
LEAST_TURNS_WAIT_S = 15.0

#: How long the line itself is waited for, and the most of what is left it may use. Every other
#: request improves a plan and this one is the plan: the same 80 km search over a 9-county graph
#: answered in 3 s and in 42 s on one afternoon, and giving up at thirty lost the plan.
LINE_WAIT_S = 75.0
LINE_SHARE = 0.5


class _Unmatched(Exception):
    """A match that named no way, from a router that cannot say why (`match_ids`).

    `map_match` answers with the line it was given when it fails, and that answer was filed as
    the graph's - so one timeout left a line without its ways in every later plan.
    """


class CachedRouter:
    """Wraps any `Router`, recording what it answered and charging what it cost."""

    name = "cached"

    def __init__(
        self,
        inner: PathRouter,
        cache: Cache,
        budget: Budget,
        *,
        graph: str | None = None,
    ) -> None:
        self.inner = inner
        self.cache = cache
        self.budget = budget
        #: The graph identity, from `SnapshotPins`. A route is a function of the graph it
        #: was drawn on, so two graphs must not share a key. `None` records "unpinned",
        #: which is honest and still distinct from any pinned value - and the same for every
        #: city's router, so an unpinned answer is reused by this router and by no other.
        self.graph = graph
        #: Whether the router is on this machine, and so is not charged as an outside service.
        self.here: bool = getattr(inner, "here", False)
        self._asked: set[str] = set()
        #: Set when an unpinned router did not answer and a recording stood in for it.
        self._down = False

    # -- the three protocol methods -------------------------------------------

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
        wait_s = max(TIMEOUT_S, min(LINE_WAIT_S, LINE_SHARE * self.budget.time_left_s))
        paths = self._paths(body, waypoints, wait_s)
        return path_to_route(paths[0], route_id="generated")

    def route_cues(
        self,
        waypoints: list[LatLon],
        profile: str = FOOT_PROFILE,
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: CostingModel | None = None,
    ) -> tuple[Route, CueSheet]:
        """Recorded under its own key, because it is a different question.

        A `route_cues` recording is a superset of a `route` one, so `cue_sheet_of` reads the
        instructions straight off the replayed payload and cues work offline with no special
        handling.
        """
        body = route_body(
            waypoints,
            profile,
            avoid_polygons,
            custom_model,
            instructions=True,
            details=(WAY_ID_DETAIL,),
        )
        paths = self._paths(body, waypoints)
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
        """Recorded under its own key: a request that asked for details is a different
        question from one that did not, and the answer to it carries them."""
        body = route_body(
            waypoints,
            profile,
            avoid_polygons,
            custom_model,
            alternatives=alternatives if len(waypoints) == 2 else 0,
            details=(*summary_details(has_lts=has_lts), WAY_ID_DETAIL),
        )
        paths = self._paths(body, waypoints)
        return summaries_of(paths, name)

    def drive_legs(self, waypoints: list[LatLon]) -> list[DriveLeg]:
        body = drive_body(waypoints)
        return legs_of(self._paths(body, waypoints)[0])

    def walks_m(self, here: LatLon, places: list[LatLon], *, back: bool = False) -> list[float]:
        points = walk_points(here, places)
        paths = self._answered(walk_body(here, places), points, wait_s=TIMEOUT_S)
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
        """Recorded like any other answer - but a *failure* is never recorded.

        The inner router turns `RouterUnavailable` and `NoRouteError` into an empty list,
        which is indistinguishable from "this span genuinely has no detour". Calling the
        inner method directly here, rather than reusing its swallow, is what keeps an
        outage out of the cassette.
        """
        if around is None:
            waypoints: list[LatLon] = [
                Pin(lat=gpx.points[0].lat, lon=gpx.points[0].lon),
                Pin(lat=gpx.points[-1].lat, lon=gpx.points[-1].lon),
            ]
            areas = list(avoid_polygons or [])
        else:
            waypoints = detour_waypoints(gpx, *around)
            areas = [*(avoid_polygons or []), detour_area(gpx, *around)]

        body = route_body(
            waypoints,
            profile=profile,
            avoid_polygons=areas or None,
            custom_model=custom_model,
            alternatives=k if len(waypoints) == 2 else 0,
            details=(WAY_ID_DETAIL,),
        )
        try:
            paths = self._paths(body, waypoints)
        except (RouterUnavailable, NoRouteError):
            return []
        return lines_of(paths, "alt")

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        """Matching is cached on the track's geometry, not on its GPX serialisation.

        `map_match` posts a GPX document, and keying on that string would make the cassette
        sensitive to whitespace and to float formatting - two things that have nothing to
        do with the question being asked.
        """
        args = {
            "graph": self.graph,
            "points": _rounded_track(track),
            "profile": FOOT_PROFILE,
            "ids": WAY_IDS_BY,
        }

        # An outage and another city's router leave a track as unmatched as a track nothing
        # comes near, and recorded they would leave it so for good.
        tells = getattr(self.inner, "match_ids", None)
        ask = tells or self.inner.map_match

        def producer() -> Any:
            self._charge()
            matched, way_ids = ask(track)
            if tells is None and not any(way_id is not None for way_id in way_ids):
                raise _Unmatched
            return {
                "points": [[p.lon, p.lat] for p in matched.points],
                "way_ids": list(way_ids),
            }

        try:
            payload = self._fetch(MATCH_TOOL, args, producer)
        except (RouterUnavailable, _Unmatched):
            return track, [None] * len(track.points)
        points = payload.get("points") or []
        if len(points) < 2:
            return track, [None] * len(track.points)
        replayed = path_to_route({"points": {"coordinates": points}}, route_id=track.id)
        way_ids = list(payload.get("way_ids") or [None] * len(replayed.points))
        if len(way_ids) == len(replayed.points):
            points = [
                point.model_copy(update={"way_id": way_id})
                for point, way_id in zip(replayed.points, way_ids, strict=True)
            ]
            replayed = replayed.model_copy(update={"points": points})
        return replayed, way_ids

    def match_cues(self, track: Route) -> CueSheet:
        """The turns along a line, recorded under a key `map_match` never uses.

        `instructions` is in the key because it is a different question, exactly as in
        `route_args`; `map_match`'s own key does not learn it, so every recording stands.
        The geometry and the instructions are what is kept: the rest of the answer is
        elevation and timings this project computes for itself.
        """
        args = {
            "graph": self.graph,
            "points": _rounded_track(track),
            "profile": FOOT_PROFILE,
            "instructions": True,
        }

        def producer() -> Any:
            self._charge(least_s=LEAST_TURNS_WAIT_S)
            path = self.inner.match_path(track)
            return {key: path[key] for key in ("points", "instructions") if key in path}

        return cue_sheet_of(self._fetch(MATCH_TOOL, args, producer))

    def encoded_values(self) -> frozenset[str]:
        """Recorded for a pinned graph. An unpinned one is asked again by every router: a graph
        rebuilt with slopes would otherwise be remembered as one without."""

        def producer() -> Any:
            self._spend()
            return sorted(self.inner.encoded_values())

        return frozenset(self._fetch(INFO_TOOL, {"graph": self.graph}, producer))

    # -- the one door ----------------------------------------------------------

    def _spend(self) -> None:
        """One request, from the pool that is this router's (ADR 0154)."""
        if self.here:
            self.budget.spend_router_call()
        else:
            self.budget.spend_api_call()

    def _charge(self, wait_s: float = TIMEOUT_S, *, least_s: float = LEAST_WAIT_S) -> None:
        """One request spent, and given no longer to answer than the plan has left.

        A line that leaves the network can keep a match busy past any limit, and the turns are
        asked for when the plan is already written: a repair of a line that ran into the bay
        waited thirty seconds for its way ids and thirty more for its turns.
        """
        self._spend()
        if hasattr(self.inner, "timeout_s"):
            self.inner.timeout_s = min(wait_s, max(least_s, self.budget.time_left_s))
        if hasattr(self.inner, "spend_again"):
            self.inner.spend_again = self._spend

    def inner_paths(
        self, body: dict[str, Any], waypoints: list[LatLon], wait_s: float = TIMEOUT_S
    ) -> list[dict[str, Any]]:
        """Charge the budget, then ask. Spent inside the producer, so a hit is free."""
        self._charge(wait_s)
        paths = self.inner.paths(body, waypoints)
        return list(paths)

    def _fetch(self, tool: str, args: dict[str, Any], producer: Any, *, fresh: bool = False) -> Any:
        """`fetch`, asking again for an answer whose graph nobody recorded.

        `graph: null` is the key every unpinned router shares, so one recorded by another was
        drawn on who knows which city. It is still recorded, for a replay with no router - and
        for a router that is down, when the line it holds is on the ground asked about.
        """
        key = f"{tool}:{args_hash(args)}"
        unnamed = self.graph is None and key not in self._asked
        if unnamed and self._down and (held := self._held(tool, args)) is not None:
            return held  # not a second wait for a router that did not answer the first time
        try:
            value = fetch(self.cache, tool, args, STATIC_DAY, producer, fresh=fresh or unnamed)
        except RouterUnavailable:
            held = self._held(tool, args) if unnamed else None
            if held is None:
                raise
            self._down = True
            self.budget.note(HELD)
            return held
        self._down = False
        self._asked.add(key)
        return value

    def _held(self, tool: str, args: dict[str, Any]) -> Any | None:
        """A recording from a graph nobody named, if it can only be of this ground.

        A line that begins and ends at the points asked for is. A refusal, and a match that
        found no way, say nothing about where their graph was, and are left out.
        """
        value = peek(self.cache, tool, args, STATIC_DAY)
        if tool == INFO_TOOL or value is None:
            return value or None
        if tool == MATCH_TOOL and not any(value.get("way_ids", [True])):
            return None
        lines = [path.get("points") for path in value.get("paths", [value])]
        ends = args["points"][0], args["points"][-1]
        return value if lines and all(_joins(line, *ends) for line in lines) else None

    def _paths(
        self, body: dict[str, Any], waypoints: list[LatLon], wait_s: float = TIMEOUT_S
    ) -> list[dict[str, Any]]:
        """The answer to a request, and to the second one it may need (`where_asked`), each
        recorded as the question it is."""
        return where_asked(partial(self._answered, wait_s=wait_s), body, waypoints)

    def _answered(
        self, body: dict[str, Any], waypoints: list[LatLon], *, wait_s: float
    ) -> list[dict[str, Any]]:
        args = route_args(body, waypoints, self.graph)
        if (
            ("snap_preventions" in args or args.get("details") == list(WALK_DETAILS))
            and getattr(self.cache, "offline", False)
            and peek(self.cache, ROUTE_TOOL, args, STATIC_DAY) is None
        ):
            # A recording from before there was such a question makes the plan it made then. Not
            # `CacheMiss`, which a plan that follows its own record takes note of and refuses.
            raise RouterUnavailable("offline, and nobody asked this when the plan was recorded")

        def answer() -> dict[str, Any]:
            try:
                return {"paths": self.inner_paths(body, waypoints, wait_s)}
            except NoRouteError as exc:
                if exc.elsewhere(waypoints):
                    raise  # another city's router, whatever graph this one was said to be
                return {"paths": [], "no_route": exc.detail or str(exc)}

        payload = self._fetch(ROUTE_TOOL, args, answer)
        if not payload.get("paths"):
            refusal = no_route(
                waypoints, payload.get("no_route") or "the recorded answer holds no paths"
            )
            if getattr(self.cache, "offline", False) or not refusal.elsewhere(waypoints):
                raise refusal
            # Another city's refusal, recorded before those were left out: asked again.
            payload = self._fetch(ROUTE_TOOL, args, answer, fresh=True)
            if not payload.get("paths"):
                raise no_route(waypoints, payload.get("no_route") or "the router gave no paths")
        return list(payload["paths"])


def _joins(line: Any, start: Sequence[float], end: Sequence[float]) -> bool:
    """Whether a recorded line runs from `start` to `end`, each a longitude and a latitude."""
    points: Any = line.get("coordinates") if isinstance(line, dict) else line
    return bool(points) and all(
        haversine_m(there[1], there[0], asked[1], asked[0]) <= FITS_M
        for there, asked in ((points[0], start), (points[-1], end))
    )


def _as_keyed(model: Any) -> Any:
    """A request's custom model without the rule every request on foot has (`NO_FERRY`).

    A rule that is always there tells no two requests apart, and in the key it would orphan every
    answer recorded before it. One of those that went by boat is still told of: its cues say so.
    """
    if not model or NO_FERRY not in model.get("priority", ()):
        return model
    rules = [rule for rule in model["priority"] if rule != NO_FERRY]
    rest = {key: value for key, value in model.items() if key != "priority"}
    # An empty list is what a request with areas and no other rule never had.
    return ({**rest, "priority": rules} if rules else rest) or None


def route_args(
    body: dict[str, Any], waypoints: Sequence[LatLon], graph: str | None
) -> dict[str, Any]:
    """The cache key for one routing request, as a dict `args_hash` will hash.

    A module-level function rather than an expression inside `_paths` because it is the one
    thing here that must be *pinned* rather than merely tested: a cassette is permanent, and
    a change to this silently re-keys every recorded answer in the repository.
    """
    args: dict[str, Any] = {
        "graph": graph,
        "points": _rounded(list(waypoints)),
        "profile": body.get("profile"),
        # Rounded for the same reason `points` is, and it had been missed: a custom
        # model carries `areas`, and `areas` carries a buffered polygon at 17
        # significant digits. Two platforms' GEOS and PROJ agree on where that polygon
        # is and disagree in the last bit about how to say so, which was enough to give
        # one detour request two cache keys - and to make the `loop-bayarea` golden
        # replay on Windows and miss on Linux. `detour_area` now rounds at the source;
        # this covers every other polygon, including ones a user drew.
        "custom_model": round_coordinates(_as_keyed(body.get("custom_model"))),
        "algorithm": body.get("algorithm"),
        "max_paths": body.get("alternative_route.max_paths"),
    }
    # Present only when instructions were asked for, and that asymmetry is the whole design.
    #
    # `args_hash` is `sha256(json.dumps(args, sort_keys=True))`, so a key holding `False`
    # changes the hash exactly as much as one holding `True` - and every cassette in this
    # repository was recorded before this field existed. Measured on `loop-bayarea`'s opening
    # route: the six-field dict hashes to b7c32678..., which its cassette holds; adding
    # `"instructions": False` gives c4599f26... and `True` gives 032d99e2..., neither of
    # which is recorded. So inserting the key unconditionally would orphan every recorded
    # route and the fix would be a re-record against a graph that has to be rebuilt first.
    #
    # Omitting it when false reproduces the historical hash byte for byte, and asking for
    # instructions becomes a genuinely different question with its own recording - which is
    # the correct behaviour, and the reason `cue_sheet` was blocked rather than switched on.
    #
    # This holds only while not asking is the default. Flipping `route_body`'s default would
    # re-key everything - loudly, as a CacheMiss, which is the safe direction. The dangerous
    # one is a *new* body field that changes the answer and is not added here; the tests
    # guard the general invariant rather than this one field.
    if body.get("instructions"):
        args["instructions"] = True
    # The same asymmetry, for the same reason (M23): a request that asks for path details
    # gets an answer that carries them, and one recorded without them must never be served
    # to it - the summary would read every edge as unknown. Absent when not asked for, so
    # every cassette recorded before this field existed keeps its key.
    #
    # Way ids are the one detail left out of the key. Every drawn line asks for them, so
    # keying them would orphan every recorded route, and unlike the others an answer without
    # them is not misread: its points say they do not know their way, and the pipeline asks
    # the matcher, exactly as it did when those routes were recorded (ADR 0090).
    details = [name for name in body.get("details") or [] if name != WAY_ID_DETAIL]
    if details:
        args["details"] = details
    # And the same again: only a point asked for on a bridge or in a tunnel is asked for so.
    if "snap_preventions" in body:
        args["snap_preventions"] = body["snap_preventions"]
    return args


def _rounded_track(track: Route) -> list[list[float]]:
    return [
        [round(point.lon, COORD_PRECISION), round(point.lat, COORD_PRECISION)]
        for point in track.points
    ]


__all__ = ["route_args", "INFO_TOOL", "MATCH_TOOL", "ROUTE_TOOL", "CachedRouter", "PathRouter"]
