"""Signalized stops and gates per kilometre (scope 7.2, 8.3).

What is being measured is interruption: things that take the runner from moving to
standing. Signals and gates count; a marked crossing with no control does not, because it
does not reliably stop anyone.

Density is **local, not route-average**. A flag needs a segment to live on (`Flag` has a
`segment_id`), and a route-wide average of 3 stops/km cannot say *where*. So each segment
gets the density of a window centred on it: a 4 km run with every signal packed into the
first kilometre is flagged in that kilometre and clean afterwards, which is both true and
actionable — it is where the loop would try an alternative.

The soft threshold is `ctx.profile.stops_tolerance` and there is no hard one: scope 8.3
gives stop density no safety floor, and standing at a light is a comfort cost (scope 8.4
lists "stops" in the comfort tier), never a danger.

**What is counted is a place the runner stops at, not a node of the map** (ADR 0127). OSM maps a
signal head per approach, a node per crosswalk and a node where each tram track meets each road,
so one junction in San Francisco was twelve stops, and a kilometre with five of them read as
49 stops/km. Two questions make the one into the other. Is the node on a way the line follows
or crosses there? A signal on the road beside a path, a driveway's gate, and a tram crossing on
the side street are not. And is it the same junction as the one before?
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from longrun.core.data.file_store import LayerNotFound
from longrun.core.geo.segments import corridor
from longrun.core.models.context import once_a_pass
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.scorers._common import (
    ON_LINE_M,
    ROUTE_SUMMARY_ID,
    SAME_NODE_M,
    RouteFrame,
    route_frame,
    segment_at,
    tagged_rows,
)
from longrun.core.scorers._gates import shut_gates
from longrun.core.scorers.bailouts import DRIVABLE_CLASSES
from longrun.core.scorers.base import record_coverage, unavailable
from longrun.core.scorers.crossings import (
    NODES_LAYER,
    SEARCH_M,
    SIGNAL_KINDS,
    is_signalized,
    way_keys,
)
from longrun.core.scorers.hazards import RAILWAYS_LAYER

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext

name = "stop_density"

#: Barrier and railway values that make a runner stop and deal with something.
GATE_KINDS = frozenset({"gate", "lift_gate", "swing_gate", "kissing_gate", "level_crossing"})

#: Amenity kinds queried: signals, plus everything that might turn out to be a gate.
STOP_KINDS: tuple[str, ...] = (*SIGNAL_KINDS, "gate", "lift_gate", "barrier")

#: How far off the line a node may be and still be on the runner's path. Matches the 15 m
#: tolerance `gpx_verify` check 2 uses for "on a routable way".
ON_ROUTE_M = 15.0

#: How far along the line from a node its own junction reaches: what is followed or crossed
#: within this much running of it is what it could be the runner's on.
AT_THE_NODE_M = 20.0

#: A stop this close to the one before it is the same junction. Node to node rather than from
#: the first: the heads of one wide arterial junction in Phoenix span 49 m.
ONE_JUNCTION_M = 40.0

#: And no junction is longer than this. Blocks in central Portland are short enough that four
#: streets, each crossed at its own light, are never 40 m from one node to the next.
JUNCTION_SPAN_M = 50.0

#: Window over which local density is measured. One kilometre, so that the number carries
#: the units the threshold is stated in without any rescaling to argue about.
WINDOW_M = 1000.0


def is_gate(tags: dict[str, Any]) -> bool:
    """Whether a node is a gate or a level crossing, from kind or from OSM tags."""
    if str(tags.get("kind", "")).strip().lower() in GATE_KINDS:
        return True
    if str(tags.get("barrier", "")).strip().lower() in GATE_KINDS:
        return True
    return str(tags.get("railway", "")).strip().lower() == "level_crossing"


@dataclass(frozen=True)
class _Node:
    """One mapped signal or gate as the line goes by it."""

    at_m: float
    kind: str
    #: On a road's or a tram's level crossing, where it is the rails that are crossed.
    rails: bool
    place: Any


def stops_on_route(
    route: Route, segments: Sequence[Segment], ctx: ScorerContext, frame: RouteFrame
) -> list[tuple[float, str]]:
    """`(cum_dist_m, "signal" | "gate")` for every time the runner comes to a stop, in order.

    The pacing asks, and then `stop_density` of the same line."""
    asked = ("stops", id(segments))
    return [*once_a_pass(ctx, route, asked, lambda: _stops(route, segments, ctx, frame))]


def _stops(
    route: Route, segments: Sequence[Segment], ctx: ScorerContext, frame: RouteFrame
) -> list[tuple[float, str]]:
    points = ctx.layers.points_in_corridor(corridor(route), list(STOP_KINDS), layer=NODES_LAYER)
    near: list[_Node] = []
    if len(points) == 0:
        return []
    for tags, geometry in tagged_rows(points[frame.goes_near(points.geometry, ON_ROUTE_M)]):
        if is_signalized(tags):
            kind = "signal"
        elif is_gate(tags):
            kind = "gate"
        else:
            continue
        passes = frame.passes(geometry.x, geometry.y, ON_ROUTE_M)
        if passes:
            place = frame.local(geometry)
            near += [_Node(at, kind, _is_level_crossing(tags), place) for at, _ in passes]
    return _one_per_junction(_met(near, route, segments, ctx, frame))


def _is_level_crossing(tags: dict[str, Any]) -> bool:
    return "level_crossing" in (
        str(tags.get(key, "")).strip().lower() for key in ("kind", "railway")
    )


def _met(
    near: list[_Node],
    route: Route,
    segments: Sequence[Segment],
    ctx: ScorerContext,
    frame: RouteFrame,
) -> list[_Node]:
    """Those of the nodes beside the line that stop the runner on it.

    A node on the line, or on the way being followed there. A signal also when it is on a road
    the line crosses, because it is mapped on the road's approach as often as on the crossing;
    and a level crossing whenever the rails are crossed, and only then. Where the way under the
    line is not known, or no ways are, being beside it is all there is to go by.
    """
    if not near:
        return []
    try:
        ways = _ways_at(near, route, ctx, frame)
    except (LayerNotFound, FileNotFoundError):
        return near
    rails = _rails(route, ctx, frame) if any(node.rails for node in near) else None
    found = []
    for node, here in zip(near, ways, strict=True):
        low, high = node.at_m - AT_THE_NODE_M, node.at_m + AT_THE_NODE_M
        followed = {s.way_id for s in segments if s.cum_start_m <= high and s.cum_end_m >= low}
        stretch = frame.stretch(low, high)
        if node.rails and rails is not None:
            beside = (rail for rail in rails if rail.distance(node.place) <= ON_ROUTE_M)
            theirs = any(_crosses(stretch, rail, frame) for rail in beside)
        else:
            theirs = (
                None in followed
                or stretch.distance(node.place) <= SAME_NODE_M
                or any(way_id in followed for way_id, _, _ in here)
                or (
                    node.kind == "signal"
                    and any(road and _crosses(stretch, line, frame) for _, road, line in here)
                )
            )
        if theirs:
            found.append(node)
    return found


def _ways_at(
    near: list[_Node], route: Route, ctx: ScorerContext, frame: RouteFrame
) -> list[list[tuple[int, bool, Any]]]:
    """The ways each node is a node of: its id, whether cars use it, and its line."""
    import shapely

    ways = ctx.layers.ways_in_corridor(corridor(route, buffer_m=SEARCH_M))
    if len(ways) == 0:
        return [[] for _ in near]
    lines, keys = frame.local(ways.geometry.values), way_keys(ways)
    which, hits = shapely.STRtree(lines).query(
        [node.place for node in near], predicate="dwithin", distance=SAME_NODE_M
    )
    rows = sorted(set(hits.tolist()))
    tags = dict(zip(rows, (t for t, _ in tagged_rows(ways.iloc[rows])), strict=True))
    found: list[list[tuple[int, bool, Any]]] = [[] for _ in near]
    for node, row in zip(which.tolist(), hits.tolist(), strict=True):
        road = str(tags[row].get("highway", "")).strip().lower() in DRIVABLE_CLASSES
        found[node].append((keys[row], road, lines[row]))
    return found


def _rails(route: Route, ctx: ScorerContext, frame: RouteFrame) -> list[Any] | None:
    """The railways the line crosses, in its own metres, or `None` with no layer of them."""
    try:
        rails = ctx.layers.lines_crossing(route, RAILWAYS_LAYER)
    except (LayerNotFound, FileNotFoundError):
        return None
    return list(frame.local(rails.geometry.values)) if len(rails) else []


def _crosses(stretch: Any, line: Any, frame: RouteFrame) -> bool:
    """Whether a stretch of the route gets to a road or a railway, and not over or under it."""
    from shapely.ops import nearest_points

    if stretch.distance(line) > ON_LINE_M:
        return False
    there, _ = nearest_points(line, stretch)
    return frame.node_at(line, there.x, there.y) is not False


def _one_per_junction(nodes: Iterable[_Node]) -> list[tuple[float, str]]:
    """The nodes of each junction as one stop, at the first of them; a signal if any is one."""
    stops: list[tuple[float, str]] = []
    previous_m = 0.0
    for node in sorted(nodes, key=lambda each: each.at_m):
        if (
            stops
            and node.at_m - previous_m < ONE_JUNCTION_M
            and node.at_m - stops[-1][0] < JUNCTION_SPAN_M
        ):
            if node.kind == "signal":
                stops[-1] = (stops[-1][0], "signal")
        else:
            stops.append((node.at_m, node.kind))
        previous_m = node.at_m
    return stops


def window_density(positions: list[float], centre_m: float, length_m: float) -> tuple[float, float]:
    """`(stops per km, window length in m)` for a window centred on `centre_m`.

    The window keeps its full length and slides inward at the ends rather than being
    truncated, so a stop 200 m into a 300 m route is not divided by 800 m of pavement that
    does not exist — and neither is the first segment of a long route measured over half a
    window and reported at double density.
    """
    span = min(WINDOW_M, length_m)
    if span <= 0:
        return 0.0, 0.0
    low = min(max(centre_m - span / 2.0, 0.0), length_m - span)
    high = low + span
    count = sum(1 for position in positions if low <= position <= high)
    return count / (span / 1000.0), span


def stop_density(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """Junctions with a signal, and gates, per km, flagged against `stops_tolerance` (scope 7.2)."""
    frame = route_frame(route, ctx)
    try:
        stops = stops_on_route(route, segments, ctx, frame)
    except LayerNotFound:
        return unavailable(name, "no nodes layer: stops not established")

    tolerance = float(ctx.profile.stops_tolerance.value)
    positions = [cum for cum, _ in stops]
    signals = sum(1 for _, kind in stops if kind == "signal")
    gates = len(stops) - signals

    per_segment: dict[str, dict[str, int]] = {s.id: {"signal": 0, "gate": 0} for s in segments}
    for cum, kind in stops:
        segment = segment_at(segments, cum)
        if segment is not None:
            per_segment[segment.id][kind] += 1

    result = ScorerResult(name=name)
    for segment in segments:
        centre = segment.cum_start_m + segment.length_m / 2.0
        density, span = window_density(positions, centre, route.length_m)
        counts = per_segment[segment.id]
        result.measurements.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values={
                    "signals": counts["signal"],
                    "gates": counts["gate"],
                    "stops_per_km": density,
                    "window_m": span,
                },
            )
        )
        if density > tolerance:
            result.flags.append(
                Flag(
                    scorer=name,
                    segment_id=segment.id,
                    kind=FlagKind.SOFT,
                    tier=Tier.COMFORT,
                    severity=min(1.0, (density - tolerance) / max(tolerance, 1.0)),
                    reason_code="stops_per_km_above_tolerance",
                    detail=(
                        f"{density:.1f} stops/km over {span:.0f} m against a tolerance of "
                        f"{tolerance:.1f}"
                    ),
                )
            )

    # A shut gate is counted as a place the runner stops at, and stopping is not all it does.
    shut = shut_gates(route, segments, ctx)
    km = route.length_m / 1000.0
    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "signals": signals,
                "gates": gates,
                **({"gates_shut": shut} if shut else {}),
                "stops": len(stops),
                "stops_per_km": (len(stops) / km) if km > 0 else None,
                "stops_tolerance": tolerance,
            },
        )
    )

    record_coverage(
        result, source=NODES_LAYER, kind="osm_stops", vintage=ctx.layers.vintage(NODES_LAYER)
    )
    return result


#: The name the scorer registry loads. Aliased so a caller can dispatch on
#: `module.score` without knowing which scope tool this module implements.
score = stop_density
