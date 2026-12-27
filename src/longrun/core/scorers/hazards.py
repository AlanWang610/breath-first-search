"""Things on the route that can hurt you and are not traffic (scope 7.6).

The scope's list is deliberately miscellaneous — at-grade rail crossings, tunnels, bridges
with no walkway or in high wind, water crossings, cattle guards, seasonal snow, NWS flood
and red-flag warnings — and what unifies it is not the hazard but the reporting: **seven
independent sources, each of which can be absent, and a plan that must say which ones answered.** A
route scored with no railway layer and no alerts is not a route with no rail crossings.

So the shape here is one measurement pass per source, each guarded, each writing its own
coverage entry, and a per-segment confidence that falls as sources drop out. That is scope
3.6 and 12 applied to a scorer with more inputs than any other.

**Everything but a weather warning is a soft flag in the COMFORT tier**, and ADR 0011 records
why: the tiers are lexicographic, so a single SAFETY flag beats any amount of
evidence below it, and the genuinely disqualifying cases here are already owned by
`legality` (a tunnel you may not enter is `foot=no`) and `crossings` (a road you cannot
safely cross). Promoting hazards would double-count those and would let one cattle grid
outrank dangerous heat.

**Water crossings are the noisy one and are marked as such.** NHD and OSM are separately
digitised, so a flowline meeting a way in plan view is often a culvert nobody tagged. The
flag is still worth raising — an unbridged creek on a 100 km route is exactly the surprise
this project exists to remove — but it goes out at a reduced confidence with the reason
saying why, rather than as a claim the ground has been checked.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.forecast import route_forecast
from longrun.core.geo.segments import corridor
from longrun.core.models.coverage import CoverageEntry, part_of
from longrun.core.models.geometry import LatLon, Route, Segment
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.waypoint import PlanWaypoint
from longrun.core.scorers._common import (
    ON_LINE_M,
    ONE_CROSSING_M,
    PLACE_M,
    ROUTE_SUMMARY_ID,
    WAYS_LAYER,
    RouteFrame,
    route_frame,
    segment_at,
    segment_tags,
    tagged_rows,
    way_tags_in_corridor,
)
from longrun.core.scorers.base import record_coverage
from longrun.core.scorers.crossings import NODES_LAYER, wgs84_line

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable, Sequence

    from longrun.core.data.alerts import Alert, RouteAlerts, Unread
    from longrun.core.geo.unmoved import Span
    from longrun.core.models.context import ScorerContext

name = "hazards"

RAILWAYS_LAYER = "railways"
FLOWLINES_LAYER = "flowlines"

#: How close a point feature has to be to the route to count as on it. Tighter than the
#: crossing-signal radius: a cattle grid twenty metres off the line is on a different path.
POINT_RADIUS_M = 15.0

#: `barrier` values scope 7.6 names as a hazard underfoot.
GRID_KINDS = frozenset({"cattle_grid"})

#: OSM's nodes for a railway met at grade: by a road, and by a path.
RAIL_CROSSING_KINDS = frozenset({"level_crossing", "crossing"})

#: Elevation above which lying snow is plausible in the months below.
#:
#: A blunt instrument, and the scorer says so in its confidence rather than pretending
#: otherwise: real snow lines vary by latitude, aspect and year, and the honest version of
#: this needs SNODAS or a snow-depth raster. What this catches is the case worth catching —
#: a route planned over a pass in February by someone who has not looked.
SNOW_ELEVATION_M = 2000.0

#: Northern-hemisphere months in which `SNOW_ELEVATION_M` means anything.
SNOW_MONTHS = frozenset({11, 12, 1, 2, 3, 4})

#: Road classes where a bridge without a footway is worth flagging. Below these a bridge is
#: a residential street over a creek and a runner shares it with nobody.
BRIDGE_ROAD_CLASSES = frozenset({"motorway", "trunk", "primary", "secondary", "tertiary"})

#: The shortest run of bridge whose wind is worth asking a forecast for. Below it the deck is
#: over a creek between the same trees and buildings as the road either side.
WIND_SPAN_M = 100.0

#: Forecast mean wind at which an exposed deck is reported. 10.8 m/s (24 mph) is where the
#: Beaufort scale's force 6, a strong breeze, begins. A forecast gives the ten-minute mean over
#: open ground, and a deck above water sees gusts beyond it, so waiting for force 7
#: ("inconvenience felt when walking against the wind") would report it a step late.
WIND_HIGH_MS = 10.8

SEVERITY_BY_CODE: dict[str, float] = {
    "rail_at_grade": 0.5,
    "confirmed_ford": 0.8,
    "possible_water_crossing": 0.4,
    "tunnel": 0.4,
    "bridge_no_walkway": 0.6,
    "bridge_high_wind": 0.5,
    "cattle_grid": 0.2,
    "seasonal_snow": 0.5,
    "flood_warning": 0.8,
    "fire_weather_warning": 0.7,
    "flood_watch": 0.8,
    "fire_weather_watch": 0.7,
}

#: What the National Weather Service warns of, and what a runner is told to do about it. The one
#: hazard here that is hard (ADR 0011): somebody whose job it is has said to stay away, for hours
#: they have named. A watch or an advisory says less, and stays soft.
WARNING_CODES = frozenset({"flood_warning", "fire_weather_warning"})
PICK_ANOTHER = "pick another day or another place"
#: The same, where the warning leaves some of the day alone.
PICK_ANOTHER_HOUR = "pick another hour, another day or another place"

#: Confidence for a water crossing inferred from two independently digitised datasets.
CONFLATION_CONFIDENCE = 0.5

#: Confidence for a segment whose elevation the DEM could not supply.
NO_ELEVATION_CONFIDENCE = 0.7

#: Tag values that mean "present but no".
FALSY = frozenset({"no", "false", "0", ""})


def _set(tags: dict[str, Any], key: str) -> bool:
    value = tags.get(key)
    return value is not None and str(value).strip().lower() not in FALSY


def _is_separated(tags: dict[str, Any] | None) -> bool:
    """Whether the route is carried over or under whatever it meets here."""
    if tags is None:
        return False
    return _set(tags, "bridge") or _set(tags, "tunnel") or _set(tags, "culvert")


def _layer(tags: dict[str, Any] | None) -> int:
    """The `layer` tag as a number; 0, OSM's own default, when absent or not one."""
    try:
        return int(float(str((tags or {}).get("layer") or 0)))
    except ValueError:
        return 0


def rail_passes_clear(
    rail: dict[str, Any], route: dict[str, Any] | None, *, joined: bool | None
) -> bool | None:
    """Whether a railway goes over or under the route, by its own tags as well as the route's.

    `joined` is `RouteFrame.meets_at_a_node`. A railway in a tunnel is never met, even where
    one of its nodes happens to lie under the street; `building_passage` is a tunnel at street
    level. Two ways on one bridge with a node in common are on one deck, which is how a
    station's footway crosses its tracks. None is a `layer` and nothing else: of the crossings
    OSM has mapped as crossings a few carry one, so it takes a look at the map to say.
    """
    tunnel = str(rail.get("tunnel") or "").strip().lower()
    if _set(rail, "tunnel") and tunnel != "building_passage":
        return True
    if _is_separated(route):
        on_one_deck = _set(rail, "bridge") and _layer(rail) == _layer(route)
        return not (on_one_deck and joined)
    if _set(rail, "bridge"):
        return True
    if _layer(rail) == _layer(route) or joined:
        return False
    return None


def snow_plausible(elevation_m: float | None, when: date) -> bool | None:
    """Three states, and the third is the point.

    None means the DEM had no elevation here — which is not "no snow". A route that loses
    its terrain over a pass is exactly the route this question matters for.
    """
    if elevation_m is None:
        return None
    if when.month not in SNOW_MONTHS:
        return False
    return elevation_m >= SNOW_ELEVATION_M


def has_walkway(tags: dict[str, Any]) -> bool | None:
    """Whether a bridge carries something to run on, or None when the tags do not say."""
    for key in ("sidewalk", "sidewalk:both"):
        if key in tags:
            return _set(tags, key)
    # One side is enough, and one side that has none says nothing of the other.
    sides = [_set(tags, key) for key in ("sidewalk:left", "sidewalk:right") if key in tags]
    if any(sides):
        return True
    if len(sides) == 2:
        return False
    if "footway" in tags:
        return _set(tags, "footway")
    if str(tags.get("highway", "")).strip().lower() in ("footway", "path", "pedestrian", "steps"):
        return True
    return None


def _flag(
    segment_id: str,
    code: str,
    detail: str,
    ground: tuple[Span, ...],
    sources: tuple[str, ...] = (),
    about: str | None = None,
    holds: tuple[datetime | None, datetime | None] | None = None,
) -> Flag:
    return Flag(
        scorer=name,
        segment_id=segment_id,
        kind=FlagKind.SOFT,
        # ADR 0011. Lexicographic tiers mean SAFETY dominates everything below it, and the
        # disqualifying cases here already belong to `legality` and `crossings`. A weather
        # warning in force during the run is the exception, and `in_force` makes it one.
        tier=Tier.COMFORT,
        severity=SEVERITY_BY_CODE[code],
        reason_code=code,
        detail=detail,
        ground_m=ground,
        sources=sources,
        about=about,
        holds=holds,
    )


def in_force(
    flag: Flag, etas: Sequence[datetime], could_be: tuple[datetime, datetime] | None = None
) -> Flag | None:
    """A weather alert as this run meets it: hard, soft, or `None` when it is not on the day.

    Asked again of one an earlier pass raised, since a later start can run into a warning the
    first was clear of, and a run moved to next week has left one that ends tonight.

    `could_be` is every hour some start in the runner's window would be out. One in force then is
    told of too, whatever its day, or the hour would be chosen without it.

    Of a warning only. The hours a closure or a gate holds are for saying when it opens, and one
    that could not be asked about again is as hard as it was (ADR 0092).
    """
    if flag.scorer != name or flag.holds is None or not etas:
        return flag
    start, end = flag.holds
    meets = _overlap(flag.holds, etas[0], etas[-1])
    if not meets and not (could_be and _overlap(flag.holds, *could_be)):
        # The day of the run is told of it, softly: a start an hour later would be in it.
        begins_later = start is not None and start.date() > etas[-1].date()
        if begins_later or (end is not None and end.date() < etas[0].date()):
            return None
    hard = meets and flag.reason_code in WARNING_CODES
    detail = (flag.detail or "").removesuffix(f"; {PICK_ANOTHER}")
    detail = detail.removesuffix(f"; {PICK_ANOTHER_HOUR}")
    advice = PICK_ANOTHER_HOUR if _leaves_an_hour(flag.holds, etas) else PICK_ANOTHER
    return flag.model_copy(
        update={
            "kind": FlagKind.HARD if hard else FlagKind.SOFT,
            "tier": Tier.SAFETY if hard else Tier.COMFORT,
            "detail": f"{detail}; {advice}" if hard else detail,
        }
    )


def _overlap(holds: tuple[datetime | None, datetime | None], out: datetime, home: datetime) -> bool:
    start, end = holds
    return (start is None or start <= home) and (end is None or end >= out)


def _leaves_an_hour(
    holds: tuple[datetime | None, datetime | None], etas: Sequence[datetime]
) -> bool:
    """Whether a run as long as this could be clear of a warning on the day it starts: home
    before it begins, or out after it ends."""
    start, end = holds
    midnight = datetime.combine(etas[0].date(), datetime.min.time())
    return (start is not None and start - (etas[-1] - etas[0]) > midnight) or (
        end is not None and end < midnight + timedelta(days=1)
    )


def _crossing_points(route_line: Any, geometry: Any) -> list[Any]:
    """Point components of an intersection; a shared line is running along, not across."""
    if geometry is None or geometry.is_empty:
        return []
    shape = route_line.intersection(geometry)
    if shape.is_empty:
        return []
    return [p for p in getattr(shape, "geoms", [shape]) if p.geom_type == "Point"]


def hazards(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """Rail, water, tunnels, bridges, cattle grids, snow and NWS alerts (scope 7.6)."""
    result = ScorerResult(name=name)
    frame = route_frame(route, ctx)
    line = wgs84_line(route)
    counts: dict[str, dict[str, int]] = {s.id: {} for s in segments}
    lowered: set[str] = set()
    winds: dict[str, float] = {}

    def raise_flag(flag: Flag) -> None:
        found = counts.setdefault(flag.segment_id, {})
        found[flag.reason_code] = found.get(flag.reason_code, 0) + 1
        result.flags.append(flag)

    def record(
        segment_id: str,
        code: str,
        detail: str,
        *,
        at: LatLon | None = None,
        cum_m: float | None = None,
        within_m: float = PLACE_M,
        ground: tuple[Span, ...] = (),
    ) -> None:
        if at is not None and cum_m is not None:
            # This time by it. A line back over its own track meets it twice, and that is two.
            ground = frame.visit(at.lon, at.lat, cum_m, within_m)
        raise_flag(_flag(segment_id, code, detail, ground))
        # The intersection points were computed here from M1 and survived only inside the
        # flag's prose, so a stored plan could say "crosses a railway at 2.31 km" and could
        # not put a marker on it (scope 9). An area hazard - an NWS alert over a county -
        # has no point and passes none.
        if at is not None and cum_m is not None:
            result.waypoints.append(
                PlanWaypoint(
                    position=at,
                    kind="hazard",
                    label=code,
                    cum_dist_m=cum_m,
                    scorer=name,
                    detail=detail,
                )
            )

    # --- way tags: tunnels and bridges --------------------------------------
    try:
        by_way = way_tags_in_corridor(route, ctx)
    except (LayerNotFound, FileNotFoundError):
        by_way = None

    if by_way is None:
        result.coverage.append(
            CoverageEntry(
                source=WAYS_LAYER,
                kind="osm_hazard_tags",
                checked=False,
                reason="no ways layer: tunnels and bridges not established",
            )
        )
    else:
        for segment in segments:
            tags = segment_tags(segment, by_way)
            if tags is None:
                unread = result.unread_m.setdefault("osm_hazard_tags", [])
                unread.append((segment.cum_start_m, segment.cum_end_m))
                continue
            where = f"{segment.cum_start_m / 1000:.2f} km"
            if _set(tags, "tunnel"):
                record(segment.id, "tunnel", f"tunnel at {where}")
            if _set(tags, "bridge"):
                walkway = has_walkway(tags)
                highway = str(tags.get("highway", "")).strip().lower()
                if walkway is False and highway in BRIDGE_ROAD_CLASSES:
                    record(
                        segment.id,
                        "bridge_no_walkway",
                        f"{highway} bridge with no footway at {where}",
                    )
        record_coverage(
            result,
            source=WAYS_LAYER,
            kind="osm_hazard_tags",
            vintage=ctx.layers.vintage(WAYS_LAYER),
        )

        winds = _bridge_wind(route, segments, ctx, etas, by_way, result, record)

    # --- railways -----------------------------------------------------------
    rail_crossings = _rail(route, segments, ctx, frame, line, by_way, record)
    if rail_crossings is None:
        result.coverage.append(
            CoverageEntry(
                source=RAILWAYS_LAYER,
                kind="rail_crossings",
                checked=False,
                reason="no railways layer: at-grade rail crossings not established",
            )
        )
    else:
        record_coverage(
            result,
            source=RAILWAYS_LAYER,
            kind="rail_crossings",
            vintage=ctx.layers.vintage(RAILWAYS_LAYER),
        )

    # --- water --------------------------------------------------------------
    water = _water(route, segments, ctx, frame, line, by_way, record)
    if water is None:
        result.coverage.append(
            CoverageEntry(
                source=FLOWLINES_LAYER,
                kind="water_crossings",
                checked=False,
                reason="no flowlines layer: water crossings not established",
            )
        )
    else:
        for segment_id in water:
            lowered.add(segment_id)
        record_coverage(
            result,
            source=FLOWLINES_LAYER,
            kind="water_crossings",
            vintage=ctx.layers.vintage(FLOWLINES_LAYER),
            confidence=CONFLATION_CONFIDENCE,
        )

    # --- cattle grids -------------------------------------------------------
    grids = _grids(route, segments, ctx, frame, record)
    if grids is None:
        result.coverage.append(
            CoverageEntry(
                source=NODES_LAYER,
                kind="cattle_grids",
                checked=False,
                reason="no nodes layer: cattle grids not established",
            )
        )
    else:
        record_coverage(
            result, source=NODES_LAYER, kind="cattle_grids", vintage=ctx.layers.vintage(NODES_LAYER)
        )

    # --- seasonal snow ------------------------------------------------------
    day = etas[0].date() if etas else ctx.clock.now().date()
    unknown_elevation = _snow(route, segments, day, record)
    lowered |= unknown_elevation
    result.coverage.append(
        CoverageEntry(
            source="dem",
            kind="seasonal_snow",
            checked=not unknown_elevation,
            reason=(
                None
                if not unknown_elevation
                else f"{len(unknown_elevation)} segment(s) have no elevation; snow not established"
            ),
        )
    )

    # --- NWS alerts ---------------------------------------------------------
    _alerts(route, ctx, day, etas, result, raise_flag)

    total = 0
    for segment in segments:
        found = counts.get(segment.id, {})
        total += sum(found.values())
        result.measurements.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values={
                    "hazards": sum(found.values()),
                    **found,
                    **({"bridge_wind_ms": winds[segment.id]} if segment.id in winds else {}),
                },
                confidence=CONFLATION_CONFIDENCE if segment.id in lowered else 1.0,
            )
        )

    by_code: dict[str, int] = {}
    for found in counts.values():
        for code, n in found.items():
            by_code[code] = by_code.get(code, 0) + n
    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "hazards": total + sum(1 for f in result.flags if f.segment_id == ROUTE_SUMMARY_ID),
                "sources_checked": sum(1 for c in result.coverage if c.checked),
                "sources_missing": sum(1 for c in result.coverage if not c.checked),
                **by_code,
            },
            confidence=1.0,
        )
    )
    return result


# --- one function per source ------------------------------------------------


def _long_spans(segments: list[Segment], by_way: dict[int, dict[str, Any]]) -> list[list[Segment]]:
    """Runs of consecutive bridge segments at least `WIND_SPAN_M` long, end to end."""
    spans: list[list[Segment]] = [[]]
    for segment in segments:
        tags = segment_tags(segment, by_way)
        if tags is not None and _set(tags, "bridge"):
            spans[-1].append(segment)
        elif spans[-1]:
            spans.append([])
    return [span for span in spans if sum(s.length_m for s in span) >= WIND_SPAN_M]


def _bridge_wind(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None,
    by_way: dict[int, dict[str, Any]],
    result: ScorerResult,
    record: Any,
) -> dict[str, float]:
    """Forecast wind on each long bridge when the runner is on it; one flag per bridge.

    A route with no long bridge asks nothing and says nothing: the way-tag entry already
    states that bridges were looked for. The forecast is the one `microclimate` reads, from
    the same cache.
    """
    spans = _long_spans(segments, by_way)
    if not spans:
        return {}
    where = f"{len(spans)} bridge(s) of {WIND_SPAN_M:.0f} m or more"
    if not etas:
        result.coverage.append(
            CoverageEntry(
                source="forecast",
                kind="bridge_wind",
                checked=False,
                reason=f"no ETA vector: wind on {where} not established",
            )
        )
        return {}

    forecast = route_forecast(route, ctx, etas[0].date(), etas=etas)
    winds: dict[str, float] = {}
    unread = 0
    for span in spans:
        readings = forecast.for_segments(span, etas)
        speeds = {
            s.id: r.wind_speed_ms
            for s, r in zip(span, readings, strict=True)
            if r is not None and r.wind_speed_ms is not None
        }
        unread += len(speeds) < len(span)
        winds.update({k: round(v, 1) for k, v in speeds.items()})
        if not speeds:
            continue
        worst = max(speeds, key=lambda k: speeds[k])
        if speeds[worst] >= WIND_HIGH_MS:
            length = sum(s.length_m for s in span)
            record(
                worst,
                "bridge_high_wind",
                f"{length:.0f} m bridge at {span[0].cum_start_m / 1000:.2f} km with "
                f"{speeds[worst]:.0f} m/s ({speeds[worst] * 2.237:.0f} mph) wind forecast",
                ground=((span[0].cum_start_m, span[-1].cum_end_m),),
            )
    result.coverage.append(
        CoverageEntry(
            source="forecast",
            kind="bridge_wind",
            checked=not unread,
            reason=(
                f"no wind forecast at the ETA on {unread} of {where}"
                if unread
                else f"wind at the ETA read on {where}"
            ),
        )
    )
    return winds


def _rail(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    frame: RouteFrame,
    line: Any,
    by_way: dict[int, dict[str, Any]] | None,
    record: Any,
) -> int | None:
    """At-grade crossings of a live railway line, or None when the layer is absent."""
    try:
        rails = ctx.layers.lines_crossing(route, RAILWAYS_LAYER)
    except (LayerNotFound, FileNotFoundError):
        return None

    tracks = []
    for rail, geometry in tagged_rows(rails):
        for point, cum_m in _met(frame, line, geometry):
            # None is a line nobody drew on the map, and the tags alone decide.
            joined = frame.meets_at_a_node(geometry, point.x, point.y)
            segment = segment_at(segments, cum_m)
            if joined is False or segment is None:
                continue
            tags = segment_tags(segment, by_way) if by_way is not None else None
            clear = rail_passes_clear(rail, tags, joined=joined)
            if clear is None:
                clear = not _mapped_crossing(route, ctx, frame, cum_m)
            if not clear:
                tracks.append((cum_m, point, segment))
    found = 0
    last_m: float | None = None
    for cum_m, point, segment in sorted(tracks, key=lambda track: track[0]):
        # Three tracks of one yard throat are one place to stop and look.
        together = last_m is not None and cum_m - last_m <= ONE_CROSSING_M
        last_m = cum_m
        if not together:
            found += 1
            record(
                segment.id,
                "rail_at_grade",
                f"crosses a railway at grade at {cum_m / 1000:.2f} km",
                at=LatLon(lat=point.y, lon=point.x),
                cum_m=cum_m,
            )
    return found


def _mapped_crossing(route: Route, ctx: ScorerContext, frame: RouteFrame, cum_m: float) -> bool:
    """Whether OSM has a rail crossing mapped there. No nodes to ask is not a reason to clear it."""
    try:
        points = ctx.layers.points_in_corridor(
            corridor(route, buffer_m=POINT_RADIUS_M * 4), sorted(RAIL_CROSSING_KINDS), NODES_LAYER
        )
    except (LayerNotFound, FileNotFoundError):
        return True
    return any(
        abs(at_m - cum_m) <= POINT_RADIUS_M
        for tags, geometry in tagged_rows(points)
        # A road's own crossing is a node of the same kind, and has no `railway` tag.
        if tags.get("kind") == "level_crossing" or "railway" in tags
        for at_m, _ in frame.passes(geometry.x, geometry.y, POINT_RADIUS_M)
    )


def _met(frame: RouteFrame, line: Any, geometry: Any) -> list[tuple[Any, float]]:
    """Each place a feature crosses the line, once per time the runner is there."""
    return [
        (point, cum_m)
        for point in _crossing_points(line, geometry)
        for cum_m, _ in frame.passes(point.x, point.y, ON_LINE_M)
    ]


def _water(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    frame: RouteFrame,
    line: Any,
    by_way: dict[int, dict[str, Any]] | None,
    record: Any,
) -> set[str] | None:
    """Segments where a watercourse meets the route unbridged, or None with no layer.

    Returns the segment ids whose confidence should drop: an inferred crossing is evidence
    about the map, not about the ground.
    """
    try:
        flowlines = ctx.layers.lines_crossing(route, FLOWLINES_LAYER)
    except (LayerNotFound, FileNotFoundError):
        return None

    touched: set[str] = set()
    for watercourse, geometry in tagged_rows(flowlines):
        for point, cum_m in _met(frame, line, geometry):
            segment = segment_at(segments, cum_m)
            if segment is None:
                continue
            tags = segment_tags(segment, by_way) if by_way is not None else None
            if _is_separated(tags):
                continue
            named = str(watercourse.get("gnis_name") or "an unnamed watercourse")
            where = f"{cum_m / 1000:.2f} km"
            here = LatLon(lat=point.y, lon=point.x)
            if tags is not None and _set(tags, "ford"):
                record(
                    segment.id,
                    "confirmed_ford",
                    f"tagged ford of {named} at {where}",
                    at=here,
                    cum_m=cum_m,
                )
            else:
                touched.add(segment.id)
                record(
                    segment.id,
                    "possible_water_crossing",
                    f"{named} meets the route at {where} with no bridge tagged; "
                    f"NHD and OSM are separately digitised, so this may be culverted",
                    at=here,
                    cum_m=cum_m,
                )
    return touched


def _grids(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    frame: RouteFrame,
    record: Any,
) -> int | None:
    """Cattle grids within `POINT_RADIUS_M` of the line, or None when nodes are absent."""
    try:
        points = ctx.layers.points_in_corridor(
            corridor(route, buffer_m=POINT_RADIUS_M * 4), sorted(GRID_KINDS), layer=NODES_LAYER
        )
    except (LayerNotFound, FileNotFoundError):
        return None

    found = 0
    for geometry in points.geometry:
        if geometry is None or geometry.is_empty:
            continue
        for cum_m, _ in frame.passes(geometry.x, geometry.y, POINT_RADIUS_M):
            segment = segment_at(segments, cum_m)
            if segment is None:
                continue
            found += 1
            record(
                segment.id,
                "cattle_grid",
                f"cattle grid at {cum_m / 1000:.2f} km",
                at=LatLon(lat=geometry.y, lon=geometry.x),
                cum_m=cum_m,
                within_m=POINT_RADIUS_M,
            )
    return found


def _snow(route: Route, segments: list[Segment], day: date, record: Any) -> set[str]:
    """Flag segments plausibly under snow; return those whose elevation is unknown."""
    unknown: set[str] = set()
    for segment in segments:
        elevations = [
            p.ele_m
            for p in route.points[segment.start_idx : segment.end_idx + 1]
            if p.ele_m is not None
        ]
        highest = max(elevations) if elevations else None
        verdict = snow_plausible(highest, day)
        if verdict is None:
            unknown.add(segment.id)
        elif verdict:
            record(
                segment.id,
                "seasonal_snow",
                f"{highest:.0f} m in {day.strftime('%B')}: lying snow is plausible",
            )
    return unknown


def _alerts(
    route: Route,
    ctx: ScorerContext,
    day: date,
    etas: list[datetime] | None,
    result: ScorerResult,
    raise_flag: Callable[[Flag], None],
) -> None:
    """NWS flood and red-flag warnings, recorded on the route rather than a segment.

    A Warning in force while the runner is out is hard (ADR 0011).

    An alert is issued over a creek's banks, a county or a fire-weather zone, and it is about
    whether to go at all, so it belongs to the whole route. `arbitrate` gives a flag whose
    segment id it does not recognise the base position weight of 1.0, which is exactly right
    for a condition with no position.
    """
    from longrun.core.data.alerts import covers_day, route_alerts, window
    from longrun.core.geo.solar import utc_offset_for

    try:
        found = route_alerts(route, ctx, day, etas[-1].date() if etas else None)
    except Exception as exc:  # noqa: BLE001 - alerts must not take the scorer down
        result.coverage.append(
            CoverageEntry(
                source="nws_alerts",
                kind="warnings",
                checked=False,
                reason=f"alerts could not be read: {type(exc).__name__}",
            )
        )
        return

    first = route.points[0]
    offset, _ = utc_offset_for(
        first.lat, first.lon, etas[0] if etas else ctx.clock.now(), ctx.utc_offset_hours
    )
    could_be = _any_start(ctx, etas)
    for alert in found.alerts:
        # An alert whose window cannot be read is not placed. Raising it anyway would put a
        # flood warning on a day it may not touch.
        holds = window(alert, offset)
        if holds == (None, None) or (not etas and not covers_day(alert, day)):
            continue
        said = "warning" if alert.is_warning else "watch"
        raised = in_force(
            _flag(
                ROUTE_SUMMARY_ID,
                f"{alert.family}_{said}",
                f"{alert.event}: {alert.headline}",
                (),
                sources=_said_by(alert),
                about=alert.identity,
                holds=holds,
            ),
            etas or (),
            could_be,
        )
        if raised is not None:
            raise_flag(raised)

    # What NWS drew an outline for is one source, and each zone the line is in is another, which
    # speaks for the warnings that name it. An answer that is too old, or was given too soon to
    # be about this run, is silent now: what it warned of is flagged above, and it clears nothing.
    result.coverage += _alert_coverage(found)


def _alert_coverage(found: RouteAlerts) -> list[CoverageEntry]:
    if not found.answered:
        return [_unheard(found, "; ".join(found.reasons))]
    out = [
        CoverageEntry(
            source="nws_alerts",
            kind="warnings",
            checked=True,
            answered=(_DRAWN, *(part_of("warnings", zone) for zone in found.zones)),
            silent=tuple(_place(each) for each in found.unread),
        )
    ]
    if found.unread:
        # Beside the one that was, or the sheet says "checked" of a line that was not all of it.
        out.append(_unheard(found, "for part of the line, " + "; ".join(found.reasons)))
    return out


def _unheard(found: RouteAlerts, reason: str) -> CoverageEntry:
    silent = (_DRAWN,) if not found.answered else tuple(_place(each) for each in found.unread)
    return CoverageEntry(
        source="nws_alerts", kind="warnings", checked=False, reason=reason, silent=silent
    )


#: The alerts NWS drew on a map itself, which need nobody to say what zone the line is in.
_DRAWN = part_of("warnings", "drawn")


def _said_by(alert: Alert) -> tuple[str, ...]:
    return tuple(part_of("warnings", zone) for zone in alert.zones) or (_DRAWN,)


def _place(unread: Unread) -> str:
    return part_of("warnings", f"{unread.lat:.4f},{unread.lon:.4f}")


def _any_start(
    ctx: ScorerContext, etas: Sequence[datetime] | None
) -> tuple[datetime, datetime] | None:
    """The first and last moments a run in the runner's window could be out, if they gave one."""
    if ctx.start_window is None or not etas:
        return None
    first, last = ctx.start_window.on(ctx.start_window.day_of(etas[0]))
    return first, last + (etas[-1] - etas[0])


score = hazards

__all__ = [
    "BRIDGE_ROAD_CLASSES",
    "CONFLATION_CONFIDENCE",
    "PICK_ANOTHER",
    "PICK_ANOTHER_HOUR",
    "SEVERITY_BY_CODE",
    "SNOW_ELEVATION_M",
    "SNOW_MONTHS",
    "has_walkway",
    "hazards",
    "name",
    "rail_passes_clear",
    "score",
    "snow_plausible",
]
