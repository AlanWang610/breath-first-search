"""A hills preference checked against traffic after routing (ADR 0072).

Hills are comfort, and may never put a runner on worse traffic. `custom_model` keeps a slope
from outweighing a stress term, but the shipped vector has no stress terms, and a model prices
roads and not lines: the cheapest way round a hill can still have a stretch of highway in it.

So every request drawn on hills is asked again without them, and the hills line is used only
when it has no more LTS 4, and no more road above the runner's `traffic_tolerance`, than that
one. A line that has is asked for once more with busy roads held as dear as the steepest calm
one. If that is busier too, or longer than the line without hills by more than the runner's
`detour_tolerance_pct`, the line without hills is the answer and the sheet says so.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from longrun.core.routing.base import NoRouteError, RouterUnavailable
from longrun.core.routing.custom_model import DrawnWith, costing, hills_unused

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.geometry import LatLon, Route
    from longrun.core.models.profile import PreferenceProfile
    from longrun.core.models.routing import CueSheet
    from longrun.core.routing.base import CostingModel, Router
    from longrun.core.routing.tuning import RouteSummary

#: Metres of difference that are arithmetic rather than road.
SAME_M = 1.0

#: What a caller looks for on a router before it asks. A wrapper that hid one would leave the
#: turns or the crew's driving times off the sheet, and call the router unable. `here` is where it
#: is, which says what its calls are charged to.
NOT_EVERY_ROUTER_CAN = ("match_cues", "drive_legs", "walks_m", "encoded_values", "here")


class CheckedHills:
    """A router that answers a hills request with a line no worse in traffic than without.

    Only a request carrying the plan's own hills model is checked, for one or two requests more.
    Anything else goes to the router underneath as it came, so wrapping a plan that routes no
    hills changes nothing.
    """

    name = "checked-hills"

    def __init__(self, inner: Any, drawn: DrawnWith, profile: PreferenceProfile | None) -> None:
        self.inner: Router = inner
        for also in NOT_EVERY_ROUTER_CAN:
            if hasattr(inner, also):
                setattr(self, also, getattr(inner, also))
        self._hills = costing(drawn, profile) if drawn.hills == "routed" else None
        self._strict = costing(drawn, profile, strict_hills=True)
        self._without = costing(drawn.model_copy(update={"hills": None}), profile)
        self._tolerance = 4 if profile is None else int(profile.traffic_tolerance.value)
        self._detour = 10.0 if profile is None else float(profile.detour_tolerance_pct.value)
        #: Why the latest request was answered without the hills it asked for, or `None`.
        self.held: str | None = None
        #: The model the latest answer was drawn with, for a caller that asks for the same
        #: line again with more about it.
        self.used: CostingModel | None = None

    def route(
        self,
        waypoints: list[LatLon],
        profile: str = "foot",
        avoid_polygons: list[dict[str, Any]] | None = None,
        custom_model: CostingModel | None = None,
    ) -> Route:
        self.held, self.used = None, custom_model
        if not self._is_hills(custom_model):
            return self.inner.route(
                waypoints,
                profile=profile,
                avoid_polygons=avoid_polygons,
                custom_model=custom_model,
            )
        return self._calmer(waypoints, profile, avoid_polygons, 0, "generated")[0][0]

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
        """The inner router's own request, made as summaries so each line can be weighed."""
        self.held, self.used = None, custom_model
        if not self._is_hills(custom_model):
            return self.inner.alternatives(
                gpx,
                around,
                k,
                profile=profile,
                avoid_polygons=avoid_polygons,
                custom_model=custom_model,
            )
        from longrun.core.models.geometry import Pin
        from longrun.core.routing.detour import detour_area, detour_waypoints

        areas = list(avoid_polygons or [])
        if len(gpx.points) < 2:
            return []
        if around is None:
            ends = (gpx.points[0], gpx.points[-1])
            waypoints: list[LatLon] = [Pin(lat=p.lat, lon=p.lon) for p in ends]
        else:
            waypoints = detour_waypoints(gpx, *around)
            if len(waypoints) < 2:
                return []
            areas.append(detour_area(gpx, *around))
        try:
            found = self._calmer(waypoints, profile, areas or None, k, "alt")
        except (RouterUnavailable, NoRouteError):
            return []
        return [line.model_copy(update={"id": f"alt-{i}"}) for i, (line, _) in enumerate(found)]

    def settled(self, drawn: DrawnWith) -> DrawnWith:
        """`drawn`, saying so if the line just asked for had to be drawn without hills."""
        if self.held is None or drawn.hills != "routed":
            return drawn
        return hills_unused(drawn, "busier-roads", self.held)

    def _is_hills(self, model: CostingModel | None) -> bool:
        return self._hills is not None and model == self._hills

    def _calmer(
        self,
        waypoints: list[LatLon],
        profile: str,
        areas: list[dict[str, Any]] | None,
        alternatives: int,
        name: str,
    ) -> list[tuple[Route, RouteSummary]]:
        def ask(model: CostingModel | None) -> list[tuple[Route, RouteSummary]]:
            return self.inner.route_summaries(
                waypoints,
                profile=profile,
                avoid_polygons=areas,
                custom_model=model,
                alternatives=alternatives,
                name=name,
            )

        hills, without = ask(self._hills), ask(self._without)
        usual, self.used = without[0][1], self._hills
        self.held = worse_traffic(hills[0][1], usual, self._tolerance)
        if self.held and self._strict != self._hills:
            hills, self.used = ask(self._strict), self._strict
            longer = (hills[0][1].length_m / max(usual.length_m, 1.0) - 1.0) * 100.0
            if longer <= self._detour:
                self.held = worse_traffic(hills[0][1], usual, self._tolerance)
            else:
                self.held += f", and a calmer way was {longer:.0f}% longer"
        if self.held:
            self.used = self._without
            return without
        # The first is the line itself, which a caller may be about to skip. It has passed.
        return [each for each in hills if not worse_traffic(each[1], usual, self._tolerance)]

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
        """How a line of an asked-for length is drawn, so it is held to the rule too."""
        self.held, self.used = None, custom_model
        if not self._is_hills(custom_model):
            return self.inner.route_summaries(
                waypoints,
                profile=profile,
                avoid_polygons=avoid_polygons,
                custom_model=custom_model,
                alternatives=alternatives,
                has_lts=has_lts,
                name=name,
            )
        return self._calmer(waypoints, profile, avoid_polygons, alternatives, name)

    # -- nothing about these is a matter of hills ------------------------------

    def route_cues(self, *args: Any, **kwargs: Any) -> tuple[Route, CueSheet]:
        return self.inner.route_cues(*args, **kwargs)

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        return self.inner.map_match(track)


def worse_traffic(line: RouteSummary, usual: RouteSummary, tolerance: int) -> str | None:
    """What `line` has more of than `usual`, in words, or `None` when it has no more."""
    for above, what in (
        (3, "at LTS 4"),
        (tolerance, f"above the LTS {tolerance} your profile accepts"),
    ):
        more = _metres_above(line, above) - _metres_above(usual, above)
        if more > SAME_M:
            return f"it put the line on {more:,.0f} m more {what}"
    return None


def _metres_above(summary: RouteSummary, level: int) -> float:
    return sum(m for (lts, *_), m in summary.metres_by_class.items() if (lts or 0) > level)


__all__: Sequence[str] = ["SAME_M", "CheckedHills", "worse_traffic"]
