"""Where the route crosses a road, and whether anything stops the traffic (scope 7.2, 8.3).

Scope 8.3 sets the thresholds: an unsignalized crossing of a secondary road is a soft
flag, and an unsignalized crossing of a primary or trunk road posted above
`CROSSING_HARD_SPEED_KPH` is a hard one — the same condition `gpx_verify` check 8 fails on.

Four things this scorer refuses to do:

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
* **Attach a sign.** A signalized crossing is counted and reported. Whether stopping at it
  is a cost is `stop_density` plus the profile's business, not this scorer's.

Tier: hard crossings are SAFETY (scope 8.4 names them). Soft ones are COMFORT — 8.4's
safety tier lists "hard crossings" specifically, and its comfort tier is where the
stop-like concerns live, so an unsignalized secondary is a same-tier trade against shade
rather than something that outranks every comfort consideration on the route.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from shapely.geometry import LineString

from longrun.core.data.file_store import LayerNotFound
from longrun.core.geo.segments import corridor
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.preferences.floors import CROSSING_HARD_SPEED_KPH
from longrun.core.routing.lts import parse_maxspeed
from longrun.core.scorers._common import (
    ROUTE_SUMMARY_ID,
    WAY_ID_COLUMN,
    WAYS_LAYER,
    RouteFrame,
    frame_tags_by_way,
    row_tags,
    segment_at,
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


def signal_positions(route: Route, ctx: ScorerContext, frame: RouteFrame) -> list[float] | None:
    """Distances along the route of signalized nodes, or None when nobody was asked.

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
    positions: list[float] = []
    for _, row in points.iterrows():
        tags = row_tags(row)
        if not is_signalized(tags):
            continue
        geometry = row.geometry
        if geometry is None or geometry.is_empty:
            continue
        positions += frame.going_by(geometry.x, geometry.y, SIGNAL_RADIUS_M)
    return positions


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
    """One place the route crosses a road at grade, and the road there."""

    meeting: Meeting
    tags: dict[str, Any]
    speed_kph: float | None
    code: str


def _at_grade(
    meeting: Meeting, rows: list[dict[str, Any]], on: list[dict[str, Any] | None]
) -> _Crossing | None:
    """A meeting with a road, as the worst of the ways that make the road up there.

    None where the two pass at different heights. Not asked of a road the route is on: that
    it is on a bridge says nothing about the route, which is on the bridge with it.
    """
    found = []
    for way in meeting.ways:
        tags = rows[way]
        if not meeting.own and all(grade_separated(route_tags, tags) for route_tags in on):
            continue
        speed_kph = parse_maxspeed(tags.get("maxspeed"))
        code = classify(CLASS_RANK[_class(tags["highway"])], speed_kph)
        found.append(_Crossing(meeting, tags, speed_kph, code))
    return max(found, key=lambda each: SEVERITY_BY_CODE[each.code], default=None)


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


def _keys(frame: Any) -> list[int]:
    """The id of each row's way. A layer that does not number its ways still has them, and each
    is known by its row."""
    if WAY_ID_COLUMN not in frame.columns:
        return [-1 - row for row in range(len(frame))]
    return [
        -1 - row if way_id is None or way_id != way_id else int(way_id)
        for row, way_id in enumerate(frame[WAY_ID_COLUMN])
    ]


def _classes(frame: Any) -> list[str]:
    return [_class(value) for value in frame["highway"]] if "highway" in frame.columns else []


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

    route_frame = RouteFrame(route)
    near = _near(frame, route)
    lines = route_frame.local(near.geometry.values)
    keys = _keys(near)
    on_way = _ways_run_along(route, segments, route_frame, lines, keys)
    run_along = set(on_way)
    by_way = frame_tags_by_way(near[[key in run_along for key in keys]])
    roads = [i for i, road_class in enumerate(_classes(near)) if _is_reported(road_class)]
    road_keys = [keys[i] for i in roads]
    road_tags = [row_tags(row) for _, row in near.iloc[roads].iterrows()]
    met = meetings(
        route_frame,
        [
            Way(lines[i], keys[i], tags.get("name"))
            for i, tags in zip(roads, road_tags, strict=True)
        ],
        on_way,
    )
    signals = signal_positions(route, ctx, route_frame)

    counts: dict[str, int] = {s.id: 0 for s in segments}
    unsignalized: dict[str, int] = {s.id: 0 for s in segments}
    unknown_signal: set[str] = set()
    result = ScorerResult(name=name)
    total = 0
    separated = 0

    for meeting in met:
        segment = segment_at(segments, meeting.cum_m)
        if segment is None:
            continue
        crossing = _at_grade(meeting, road_tags, _tags_there(meeting, segment, road_keys, by_way))
        if crossing is None:
            separated += 1
            continue

        total += 1
        counts[segment.id] += 1

        if signals is None:
            unknown_signal.add(segment.id)
            continue
        # Someone following a road can cross it at any signal on the stretch they follow. Going
        # by twice, they have to have one each time.
        if all(
            any(first - SIGNAL_RADIUS_M <= at <= last + SIGNAL_RADIUS_M for at in signals)
            for first, last in meeting.within_m
        ):
            continue

        unsignalized[segment.id] += 1
        hard = crossing.code == "unsignalized_primary_crossing"
        speed_kph = crossing.speed_kph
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
                    f"{meeting.cum_m / 1000:.2f} km"
                    + (f", posted {speed_kph:.0f} kph" if speed_kph is not None else "")
                ),
                ground_m=route_frame.passes_at(meeting.x, meeting.y),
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
