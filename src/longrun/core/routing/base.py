"""The router interface (scope 3.8, 4.3, 6.4).

`core/` exposes `route`, `alternatives` and `map_match`, and the costing model is an
opaque object the adapter owns. Nothing above this module knows GraphHopper exists, which
is what lets the router be swapped without touching a scorer or the agent.

`NoRouteError` deserves its shape. Scope 6.4 asks for a *graceful* no-route: pedestrian
graphs disconnect at bridges and interchanges far more often than people expect, and
"could not route" is useless where "could not join via-point 3 to via-point 4, nearest
connected point is 240 m away" is actionable.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.models.routing import CueSheet

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.routing.tuning import RouteSummary

#: The costing model is opaque above the adapter: a dict here, a GraphHopper custom model
#: in the adapter, something else entirely under a different router.
CostingModel = dict[str, Any]


class RoutingError(RuntimeError):
    """Base for every routing failure."""


class RouterUnavailable(RoutingError):
    """No router is configured or reachable.

    Distinct from a routing failure: repair mode (scope 6.1) never needs a router, so
    this must degrade to a coverage entry rather than fail a plan that did not want one.
    """


class RouterTooSlow(RouterUnavailable):
    """The router is there and did not finish in the time it was given.

    Worth telling apart from an outage: a smaller question may well be answered.
    """


class NoRouteError(RoutingError):
    """No path exists between two points, reported usefully (scope 6.4)."""

    def __init__(
        self,
        start: LatLon,
        end: LatLon,
        nearest_connected_m: float | None = None,
        detail: str | None = None,
        bounds: tuple[float, float, float, float] | None = None,
        point: int | None = None,
    ) -> None:
        where = f"({start.lat:.5f},{start.lon:.5f}) -> ({end.lat:.5f},{end.lon:.5f})"
        near = (
            f"; nearest connected point {nearest_connected_m:.0f} m away"
            if nearest_connected_m is not None
            else ""
        )
        super().__init__(f"no pedestrian route for {where}{near}{f': {detail}' if detail else ''}")
        self.start = start
        self.end = end
        self.nearest_connected_m = nearest_connected_m
        self.detail = detail
        #: West, south, east and north of the graph, when a point was off the edge of it.
        self.bounds = bounds
        #: Which of the points asked for no path comes near, counted from 0.
        self.point = point

    def elsewhere(self, points: Sequence[LatLon | RoutePoint]) -> bool:
        """Whether the graph that refused holds none of `points`: it is of another area.

        One point past the edge is the right graph's own answer, and the search for a loop of
        a given length asks for them on purpose. All of them past it is another city's router.
        """
        if self.bounds is None:
            return False
        west, south, east, north = self.bounds
        return not any(south <= p.lat <= north and west <= p.lon <= east for p in points)


@runtime_checkable
class Router(Protocol):
    """What `core/` may ask of a routing engine.

    `alternatives(gpx, around=(start_m, end_m))` asks for candidates that differ *around a
    span* of the route and keep the rest. `around=None` asks for whole-route alternatives
    between the same endpoints. Until M5.4 the argument was `segment_idx`, which appeared
    in the signature, was referenced nowhere in any implementation, and whose docstring
    said so - so every caller passed an index that meant nothing.

    The costing arguments are carried for the same reason they exist on `route`: an
    alternative drawn without the custom model the original was drawn with is not
    comparable to it, and arbitrating between the two would be comparing two different
    questions.
    """

    def route(
        self,
        waypoints: list[LatLon],
        profile: str = "foot",
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: CostingModel | None = None,
    ) -> Route: ...

    def route_cues(
        self,
        waypoints: list[LatLon],
        profile: str = "foot",
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: CostingModel | None = None,
    ) -> tuple[Route, CueSheet]:
        """The line and its turns, from one request (scope 7.2).

        A fourth method rather than a flag on `route`, because `route` returns a `Route` and
        a flag whose *result* cannot travel back through the return type produces either a
        stateful `self._last_cues` or a breaking change at six call sites.

        One request, two decoders, from the same path: asking twice would draw a second line
        and the turns would describe neither.
        """
        ...

    def route_summaries(
        self,
        waypoints: list[LatLon],
        profile: str = "foot",
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: CostingModel | None = None,
        *,
        alternatives: int = 0,
        has_lts: bool = True,
        name: str = "route",
    ) -> list[tuple[Route, RouteSummary]]:
        """Each line and what it is made of - metres per way class - from one request.

        What a preference pair stores (ADR 0020), read off the router's own path details
        rather than a ways layer: the lines a person is asked to choose between are the
        router's, so their summaries are too, in the vocabulary a custom model matches on.
        """
        ...

    def alternatives(
        self,
        gpx: Route,
        around: tuple[float, float] | None = None,
        k: int = 3,
        *,
        profile: str = "foot",
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: CostingModel | None = None,
    ) -> list[Route]: ...

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]: ...


class NullRouter:
    """A router that is not there, failing loudly and specifically.

    Lets repair mode (scope 6.1) run end to end with no routing engine configured, while
    making any attempt to *generate* a route a clear error rather than a confusing empty
    result. `alternatives` returns nothing, which degrades scope 8.1 step 6 from
    "flag and fix" to "flag" - an honest diagnostic rather than a silent non-improvement.
    """

    name = "null"

    def route(
        self,
        waypoints: list[LatLon],
        profile: str = "foot",
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: CostingModel | None = None,
    ) -> Route:
        raise RouterUnavailable(
            "no router configured: generate mode needs one, repair mode does not"
        )

    def route_cues(
        self,
        waypoints: list[LatLon],
        profile: str = "foot",
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: CostingModel | None = None,
    ) -> tuple[Route, CueSheet]:
        """The same refusal `route` gives, for the same reason.

        Not a degradation to an empty cue sheet: a caller that asked for turns and got
        silence would be told this route has none, which is the confusion the whole design
        is arranged around.
        """
        raise RouterUnavailable(
            "no router configured: generate mode needs one, repair mode does not"
        )

    def route_summaries(
        self,
        waypoints: list[LatLon],
        profile: str = "foot",
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: CostingModel | None = None,
        *,
        alternatives: int = 0,
        has_lts: bool = True,
        name: str = "route",
    ) -> list[tuple[Route, RouteSummary]]:
        """The same refusal `route` gives: there is no line to summarise."""
        raise RouterUnavailable(
            "no router configured: generate mode needs one, repair mode does not"
        )

    def alternatives(
        self,
        gpx: Route,
        around: tuple[float, float] | None = None,
        k: int = 3,
        *,
        profile: str = "foot",
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: CostingModel | None = None,
    ) -> list[Route]:
        return []

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        """Return the track unchanged, with no way ids.

        Not an error: an unmatched route is still scoreable from geometry alone, and the
        missing way ids surface as lowered confidence in the scorers that wanted them.
        """
        return track, [None] * len(track.points)
