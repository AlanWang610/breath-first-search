"""Where the route crosses a road, and whether anything stops the traffic (scope 7.2, 8.3).

Scope 8.3 sets the thresholds: an unsignalized crossing of a secondary road is a soft
flag, and an unsignalized crossing of a primary or trunk road posted above
`CROSSING_HARD_SPEED_KPH` is a hard one — the same condition `gpx_verify` check 8 fails on.

Six things this scorer refuses to do:

* **Leave out a road for being the one run along.** It is that only where the route is on it.
  Which roads were crossed is asked of the ground, by which side the route was on and is on
  next (`_roads`), and never of a way's id.
* **Confuse a bridge with a crossing.** Two lines meeting in plan view have not met on the
  ground. A `bridge`, a `tunnel`, or differing `layer` tags on either side means the route
  passes over or under, and the intersection is discarded rather than reported as an
  at-grade crossing of a motorway.
* **Infer signalization from silence.** With no node layer to consult, a crossing's
  signalization is *unknown* (scope 12), which means a lowered confidence and an unchecked
  coverage entry — not a hard flag asserting there is no signal. The distinction is
  exactly the one in `core.data.file_store.LayerNotFound`: "checked, found nothing" is
  evidence, "never looked" is not.
* **Count a signal nobody is told to use.** A route that follows a road and leaves it on the
  other side can cross at any signal on the way, and counts as crossing at one only when the
  plan says which (`_signal_for`): "cross Main Street at the signal at km 4.20". The signal has
  to be on that road: one on the next street stops nobody on this one.
* **Call a road fast on a record that may be another road's.** Where OSM has no `maxspeed` the
  limit HPMS has for the way is quoted, and named as HPMS's. It makes no crossing hard and none
  milder: it came to the way by geometry (ADR 0088), and of the ten crossings on real lines it
  would have made hard, five had another road's speed. Those were slip roads, which are given the
  speed of the road they leave, so for one of them it is not quoted at all.
* **Attach a sign.** A signalized crossing is counted and reported. Whether stopping at it
  is a cost is `stop_density` plus the profile's business, not this scorer's.

Tier: hard crossings are SAFETY (scope 8.4 names them). Soft ones are COMFORT — 8.4's
safety tier lists "hard crossings" specifically, and its comfort tier is where the
stop-like concerns live, so an unsignalized secondary is a same-tier trade against shade
rather than something that outranks every comfort consideration on the route.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from shapely.geometry import LineString

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.frames import frame_tags
from longrun.core.geo.segments import corridor
from longrun.core.geo.unmoved import joined
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.geometry import LatLon, Route, Segment
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.waypoint import PlanWaypoint
from longrun.core.preferences.floors import CROSSING_HARD_SPEED_KPH
from longrun.core.routing.lts import KPH_PER_MPH, hpms_speed_of, parse_maxspeed
from longrun.core.scorers._common import (
    ON_LINE_M,
    ONE_CROSSING_M,
    ROUTE_SUMMARY_ID,
    WAY_ID_COLUMN,
    WAYS_LAYER,
    RouteFrame,
    frame_tags_by_way,
    route_frame,
    segment_at,
    tagged_rows,
)
from longrun.core.scorers._roads import ROAD_M, Meeting, Way, meetings
from longrun.core.scorers.base import record_coverage, unavailable

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext

name = "crossings"

#: Road classes worth reporting a crossing of, ranked by how much stops for whom.
CLASS_RANK: dict[str, int] = {
    "tertiary": 1,
    "tertiary_link": 1,
    "secondary": 2,
    "secondary_link": 2,
    "primary": 3,
    "primary_link": 3,
    "trunk": 4,
    "trunk_link": 4,
    "motorway": 5,
    "motorway_link": 5,
}

#: Secondary and above (scope 7.2: "roads above a class threshold").
MIN_REPORTED_RANK = CLASS_RANK["secondary"]

#: Primary and above: the class half of scope 8.3's hard threshold.
HARD_RANK = CLASS_RANK["primary"]

#: Amenity kinds that might mark a crossing as controlled.
SIGNAL_KINDS: tuple[str, ...] = ("traffic_signals", "crossing", "level_crossing", "stop")

#: How close a signal node must be — along the route and away from it — to be this
#: crossing's signal. Wider than an intersection is deep, narrower than a city block.
SIGNAL_RADIUS_M = 30.0

#: How near a road's own line a signal is to be on that road. OSM puts one at a point of the way
#: it stops, so it is on the line but for rounding.
ON_ROAD_M = 2.0

#: How far from the route a way is worth having, to say which side of it the route is on.
SEARCH_M = 50.0

#: Layer the signal-node query goes to.
#:
#: Deliberately NOT "amenities". That layer holds drinking water, toilets and food, so
#: pointing signal detection at it means a region with fountains but no signal data reads
#: as "checked, and no signals exist" - which silently marks every crossing unsignalized.
#: With a dedicated layer, a region that never extracted signal nodes reports signalization
#: as unknown, and gpx_verify check 8 skips instead of ruling either way.
NODES_LAYER = "nodes"

#: Tag values that mean "this tag is present but says no".
FALSY_TAG_VALUES = frozenset({"no", "false", "0", ""})

SEVERITY_BY_CODE: dict[str, float] = {
    "unsignalized_primary_crossing": 1.0,
    "unsignalized_primary_crossing_unknown_speed": 0.7,
    "unsignalized_primary_crossing_low_speed": 0.6,
    "unsignalized_secondary_crossing": 0.5,
}

#: Confidence for a crossing whose signalization could not be established.
UNKNOWN_SIGNAL_CONFIDENCE = 0.5


def _tag_is_set(tags: dict[str, Any], key: str) -> bool:
    value = tags.get(key)
    if value is None:
        return False
    return str(value).strip().lower() not in FALSY_TAG_VALUES


def _layer_of(tags: dict[str, Any]) -> float | None:
    try:
        return float(str(tags.get("layer")))
    except (TypeError, ValueError):
        return None


def grade_separated(route_tags: dict[str, Any] | None, crossed_tags: dict[str, Any]) -> bool:
    """Whether the two ways pass at different heights rather than meeting.

    Checked from both sides, because either the route or the road it appears to cross may
    be the one on the structure.
    """
    if _tag_is_set(crossed_tags, "bridge") or _tag_is_set(crossed_tags, "tunnel"):
        return True
    if route_tags is None:
        return False
    if _tag_is_set(route_tags, "bridge") or _tag_is_set(route_tags, "tunnel"):
        return True
    route_layer, crossed_layer = _layer_of(route_tags), _layer_of(crossed_tags)
    return route_layer is not None and crossed_layer is not None and route_layer != crossed_layer


def is_signalized(tags: dict[str, Any]) -> bool:
    """Whether a node stops the traffic, from whichever tag the extract carries it in."""
    if str(tags.get("kind", "")).strip().lower() == "traffic_signals":
        return True
    if str(tags.get("highway", "")).strip().lower() == "traffic_signals":
        return True
    return "traffic_signals" in str(tags.get("crossing", "")).strip().lower()


@dataclass(frozen=True)
class _Signal:
    """One signal as the route goes by it: how far along, and where in the route's own metres."""

    cum_m: float
    position: LatLon
    at: Any


def _signals(route: Route, ctx: ScorerContext, frame: RouteFrame) -> list[_Signal] | None:
    """Signalized nodes by distance along the route, or None when nobody was asked.

    One for each time the route goes by it: the signal is there on the way back too.

    None is the load-bearing return value: it is what stops an absent node layer from
    being read as an absence of signals (scope 12).
    """
    try:
        points = ctx.layers.points_in_corridor(
            corridor(route), list(SIGNAL_KINDS), layer=NODES_LAYER
        )
    except LayerNotFound:
        return None
    found: list[_Signal] = []
    if len(points) == 0:
        return found
    for tags, geometry in tagged_rows(points[frame.goes_near(points.geometry, SIGNAL_RADIUS_M)]):
        if not is_signalized(tags):
            continue
        here = LatLon(lat=geometry.y, lon=geometry.x)
        found += [
            _Signal(cum_m, here, frame.local(geometry))
            for cum_m in frame.going_by(geometry.x, geometry.y, SIGNAL_RADIUS_M)
        ]
    return found


def _near(frame: Any, route: Route) -> Any:
    """The rows of a ways frame with any of their line close to the route, one to a line."""
    import numpy as np
    import shapely

    if len(frame) == 0:
        return frame
    rows = frame[["geometry"]].reset_index(drop=True)
    rows["row"] = np.arange(len(rows))
    rows = rows.explode(index_parts=False)
    rows = rows[rows.geometry.geom_type == "LineString"]
    if len(rows) == 0:
        return frame.iloc[:0]
    # In degrees, and only to leave out what is nowhere near: `_roads` measures the rest.
    widest = max(abs(point.lat) for point in route.points)
    reach = SEARCH_M / (111_000.0 * max(math.cos(math.radians(widest)), 0.01))
    at = shapely.points([(point.lon, point.lat) for point in route.points])
    edges = shapely.linestrings(
        np.stack([shapely.get_coordinates(at[:-1]), shapely.get_coordinates(at[1:])], axis=1)
    )
    _, hits = shapely.STRtree(rows.geometry.values).query(
        edges, predicate="dwithin", distance=reach
    )
    rows = rows.iloc[np.unique(hits)]
    near = frame.iloc[rows["row"].to_numpy()].reset_index(drop=True)
    return near.set_geometry(rows.geometry.reset_index(drop=True))


def _ways_run_along(
    route: Route, segments: list[Segment], frame: RouteFrame, lines: Any, keys: list[int]
) -> list[int | None]:
    """Which way each edge of the route is on, from its segment or else from its place."""
    import shapely

    on: list[int | None] = [None] * (len(route.points) - 1)
    for segment in segments:
        if segment.way_id is not None:
            for edge in range(segment.start_idx, min(segment.end_idx, len(on))):
                on[edge] = int(segment.way_id)
    unknown = [edge for edge, way in enumerate(on) if way is None]
    if not unknown or not len(lines):
        return on
    middles = shapely.points((frame.xy[:-1][unknown] + frame.xy[1:][unknown]) / 2.0)
    which, nearest = shapely.STRtree(lines).query_nearest(
        middles, max_distance=ROAD_M, all_matches=False
    )
    for i, line in zip(which.tolist(), nearest.tolist(), strict=True):
        on[unknown[i]] = keys[line]
    return on


@dataclass(frozen=True)
class _Crossing:
    """One road the route crosses, or passes over or under, and the worst of the ways there.

    More than one meeting for a divided road, whose carriageways are two lines to `_roads` and
    one crossing to a runner.
    """

    meetings: tuple[Meeting, ...]
    tags: dict[str, Any]
    #: What OSM has the road signed at.
    speed_kph: float | None
    #: What HPMS has for it where OSM has nothing: for the reader, and not for `code`.
    recorded_kph: float | None
    code: str
    #: The two are at different heights, and nothing is crossed.
    apart: bool

    @property
    def cum_m(self) -> float:
        return self.meetings[0].cum_m

    @property
    def rank(self) -> int:
        return CLASS_RANK[_class(self.tags["highway"])]

    @property
    def ways(self) -> set[int]:
        return {way for meeting in self.meetings for way in meeting.ways}

    @property
    def badness(self) -> tuple[float, float]:
        return SEVERITY_BY_CODE[self.code], self.speed_kph or self.recorded_kph or 0.0

    @property
    def speed(self) -> str:
        """The road's speed and who says so, as the end of a flag's sentence."""
        if self.speed_kph is not None:
            return f", posted {_both(self.speed_kph)}"
        if self.recorded_kph is not None:
            return f", {_both(self.recorded_kph)} by the state's record (HPMS), no sign in OSM"
        return ""


def _both(kph: float) -> str:
    """As the sign has it, then as the floor is measured: 25 mph is just over 40 km/h."""
    return f"{kph / KPH_PER_MPH:.0f} mph ({kph:.0f} km/h)"


def _crossing(
    meeting: Meeting,
    rows: list[dict[str, Any]],
    on: list[dict[str, Any] | None],
    floor_kph: float,
    overhead: bool,
) -> _Crossing:
    """A meeting with a road, as the worst of the ways that make the road up there.

    Whether the two are at different heights is not asked of a road the route is on: that it
    is on a bridge says nothing about the route, which is on the bridge with it.
    """
    found = []
    for way in meeting.ways:
        tags = rows[way]
        speed_kph = parse_maxspeed(tags.get("maxspeed"))
        code = classify(CLASS_RANK[_class(tags["highway"])], speed_kph, floor_kph)
        apart = not meeting.own and (overhead or all(grade_separated(each, tags) for each in on))
        recorded = None if speed_kph is not None else hpms_speed_of(tags)
        found.append(_Crossing((meeting,), tags, speed_kph, recorded, code, apart))
    met = [each for each in found if not each.apart]
    return max(met or found, key=lambda each: each.badness)


def _no_node_there(meeting: Meeting, frame: RouteFrame, lines: Any, roads: list[int]) -> bool:
    """Whether the line and the road cross on the map and share no node: one is overhead.

    Only of a line the router drew (`RouteFrame.meets_at_a_node`), and only where they do cross.
    """
    import shapely

    here = shapely.Point(meeting.x, meeting.y)
    ways = [lines[roads[way]] for way in meeting.ways]
    if min(way.distance(here) for way in ways) > ON_LINE_M / 2:
        return False
    return all(frame.node_at(way, meeting.x, meeting.y) is False for way in ways)


def _one_per_road(met: list[_Crossing]) -> list[_Crossing]:
    """The crossings in order along the route, a divided road's carriageways as one.

    OSM draws a dual carriageway as two ways, and a runner crosses one road: counting both
    doubled `crossings_per_km` on exactly the arterials it is about, and flagged each twice.
    The worse carriageway stands for the pair. Only by a name they share: two roads with none
    may be two roads. Nor is a road gone back over the same one crossed once.
    """
    kept: list[_Crossing] = []
    for here in met:
        for index in range(len(kept) - 1, -1, -1):
            before = kept[index]
            if here.cum_m - before.meetings[-1].cum_m > ONE_CROSSING_M:
                kept.append(here)
                break
            road_name = here.tags.get("name")
            if (
                road_name is not None
                and road_name == before.tags.get("name")
                and (here.rank, here.apart) == (before.rank, before.apart)
                and here.ways.isdisjoint(before.ways)
            ):
                worse = max(before, here, key=lambda each: each.badness)
                kept[index] = replace(worse, meetings=before.meetings + here.meetings)
                break
        else:
            kept.append(here)
    return kept


def _tags_there(
    meeting: Meeting, segment: Segment, keys: list[int], by_way: dict[int, dict[str, Any]]
) -> list[dict[str, Any] | None]:
    """What the route is on as it meets a road.

    A point on a bridge can be nearest to the road under it. Matched to that, it says nothing
    of how the route gets over, and the ways it is on at either side do.
    """
    road = {keys[i] for i in meeting.ways}
    way = None if segment.way_id is None else int(segment.way_id)
    if way in road:
        return [by_way.get(beside) for beside in meeting.beside if beside not in road] or [None]
    return [None if way is None else by_way.get(way)]


def way_keys(frame: Any) -> list[int]:
    """The id of each row's way. A layer that does not number its ways still has them, and each
    is known by its row."""
    if WAY_ID_COLUMN not in frame.columns:
        return [-1 - row for row in range(len(frame))]
    return [
        -1 - row if way_id is None or way_id != way_id else int(way_id)
        for row, way_id in enumerate(frame[WAY_ID_COLUMN])
    ]


def _class(highway: Any) -> str:
    return str(highway).strip().lower()


def _is_reported(road_class: str) -> bool:
    return CLASS_RANK.get(road_class, 0) >= MIN_REPORTED_RANK


def classify(rank: int, speed_kph: float | None, floor_kph: float = CROSSING_HARD_SPEED_KPH) -> str:
    """The reason code for an unsignalized crossing of a road of this class and speed."""
    if rank < HARD_RANK:
        return "unsignalized_secondary_crossing"
    if speed_kph is None:
        return "unsignalized_primary_crossing_unknown_speed"
    if speed_kph > floor_kph:
        return "unsignalized_primary_crossing"
    return "unsignalized_primary_crossing_low_speed"


def _signal_for(
    meeting: Meeting,
    crossing: _Crossing,
    signals: list[_Signal],
    roads: Sequence[tuple[Any, dict[str, Any]]],
) -> list[PlanWaypoint] | None:
    """What a runner is told of the signal they cross at, or `None` when there is none.

    A crossing in one place has its signal in front of them and needs no telling. Someone
    following a road can cross it at any signal on the stretch they follow, and does so only if
    they know to: a line drawn down the road does not say which. So the crossing counts as
    signalized **by the line that names the signal**, and never without one. Going by twice,
    they have to have one each time.

    `roads` is each way that could be crossed, and its tags. The signal has to be on one of the
    road's own: the next street's is as near where blocks are short, and stops none of the
    traffic here. It is named as the road is there, which may not be its name further on.
    """
    out = []
    for first, last in meeting.within_m:
        there = [
            each
            for each in signals
            if first - SIGNAL_RADIUS_M <= each.cum_m <= last + SIGNAL_RADIUS_M
        ]
        if first == last:
            if not there:
                return None
            continue
        usual = _called(crossing.tags)
        on_it = [
            (abs(each.cum_m - last), called != usual, called, each)
            for each in there
            for way in meeting.road
            if roads[way][0].distance(each.at) <= ON_ROAD_M
            for called in [_called(roads[way][1])]
        ]
        if not on_it:
            return None
        *_, called, signal = min(on_it, key=lambda each: each[:3])
        out.append(
            PlanWaypoint(
                position=signal.position,
                kind="crossing",
                label=f"cross {called} at the signal",
                cum_dist_m=min(max(signal.cum_m, first), last),
                scorer=name,
            )
        )
    return out


def _called(tags: dict[str, Any]) -> str:
    """A road as somebody standing beside it would say it, and never by the map's own word."""
    if named := tags.get("name") or tags.get("ref"):
        return str(named)
    road_class = _class(tags["highway"])
    if road_class.endswith("_link"):
        return "the slip road"
    return "the motorway" if road_class == "motorway" else f"the {road_class} road"


def crossings(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """At-grade crossings of roads at or above secondary, with count per km (scope 7.2)."""
    try:
        frame = ctx.layers.ways_in_corridor(corridor(route, buffer_m=SEARCH_M))
    except LayerNotFound:
        return unavailable(name, "no ways layer: crossings not established")

    along = route_frame(route, ctx)
    near = _near(frame, route)
    lines = along.local(near.geometry.values)
    keys = way_keys(near)
    on_way = _ways_run_along(route, segments, along, lines, keys)
    run_along = set(on_way)
    by_way = frame_tags_by_way(near[[key in run_along for key in keys]])
    classes = frame_tags(near, only=("highway",))
    roads = [i for i, tags in enumerate(classes) if _is_reported(_class(tags.get("highway")))]
    road_keys = [keys[i] for i in roads]
    road_tags = [tags for tags, _ in tagged_rows(near.iloc[roads])]
    met = meetings(
        along,
        [
            Way(lines[i], keys[i], tags.get("name"))
            for i, tags in zip(roads, road_tags, strict=True)
        ],
        on_way,
    )
    signals = _signals(route, ctx, along)
    ground = [(lines[i], tags) for i, tags in zip(roads, road_tags, strict=True)]

    counts: dict[str, int] = {s.id: 0 for s in segments}
    unsignalized: dict[str, int] = {s.id: 0 for s in segments}
    unknown_signal: set[str] = set()
    result = ScorerResult(name=name)
    total = 0
    separated = 0

    floor_kph = ctx.standing.floors.crossing_hard_speed_kph
    here = [(each, segment_at(segments, each.cum_m)) for each in met]
    found = [
        _crossing(
            meeting,
            road_tags,
            _tags_there(meeting, segment, road_keys, by_way),
            floor_kph,
            _no_node_there(meeting, along, lines, roads),
        )
        for meeting, segment in here
        if segment is not None
    ]
    for crossing in _one_per_road(found):
        if crossing.apart:
            separated += 1
            continue
        segment = segment_at(segments, crossing.cum_m)
        assert segment is not None

        total += 1
        counts[segment.id] += 1

        if signals is None:
            unknown_signal.add(segment.id)
            continue
        at_signals = [_signal_for(each, crossing, signals, ground) for each in crossing.meetings]
        if all(named is not None for named in at_signals):
            result.waypoints += [each for named in at_signals for each in named or ()]
            continue

        unsignalized[segment.id] += 1
        hard = crossing.code == "unsignalized_primary_crossing"
        result.flags.append(
            Flag(
                scorer=name,
                segment_id=segment.id,
                kind=FlagKind.HARD if hard else FlagKind.SOFT,
                tier=Tier.SAFETY if hard else Tier.COMFORT,
                severity=SEVERITY_BY_CODE[crossing.code],
                reason_code=crossing.code,
                detail=(
                    f"unsignalized crossing of {crossing.tags.get('highway')} at "
                    f"{crossing.cum_m / 1000:.2f} km{crossing.speed}"
                ),
                ground_m=tuple(
                    joined([g for m in crossing.meetings for g in along.passes_at(m.x, m.y)])
                ),
            )
        )

    for segment in segments:
        unknown = segment.id in unknown_signal
        result.measurements.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values={
                    "crossings": counts[segment.id],
                    "unsignalized": None if unknown else unsignalized[segment.id],
                },
                confidence=UNKNOWN_SIGNAL_CONFIDENCE if unknown else 1.0,
            )
        )

    km = route.length_m / 1000.0
    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "crossings": total,
                "crossings_per_km": (total / km) if km > 0 else None,
                "unsignalized": None if signals is None else sum(unsignalized.values()),
                "grade_separated": separated,
                "signals_checked": signals is not None,
            },
            confidence=1.0 if signals is not None else UNKNOWN_SIGNAL_CONFIDENCE,
        )
    )

    record_coverage(
        result, source=WAYS_LAYER, kind="osm_crossings", vintage=ctx.layers.vintage(WAYS_LAYER)
    )
    if signals is None:
        result.coverage.append(
            CoverageEntry(
                source=NODES_LAYER,
                kind="traffic_signals",
                checked=False,
                reason="no node layer: crossings reported without signalization",
            )
        )
    else:
        record_coverage(
            result,
            source=NODES_LAYER,
            kind="traffic_signals",
            vintage=ctx.layers.vintage(NODES_LAYER),
        )
    return result


def wgs84_line(route: Route) -> Any:
    """The route as a WGS84 LineString, for intersecting against layer geometry.

    Intersections are computed in degrees deliberately: only the *location* of the meeting
    is wanted, and `RouteFrame.locate` converts it to metres immediately after. No
    distance is ever taken from this geometry (scope 4.1).
    """
    return LineString([(p.lon, p.lat) for p in route.points])


#: The name the scorer registry loads. Aliased so a caller can dispatch on
#: `module.score` without knowing which scope tool this module implements.
score = crossings
