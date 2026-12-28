"""The ETA vector for a route in a context: every input scope 7.3 names, gathered once.

`model.pacing_model` is arithmetic over numbers it is handed. What it was handed was half of
them: nothing passed which stretches are unpaved, nothing passed a stop allowance, and the MCP
tool did not even pass the runner's curve - so chat and the CLI gave two finish times for one
route. This is the one place that reads the ground, and both call it.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING

from longrun.core.data.file_store import LayerNotFound
from longrun.core.pacing.model import ETAVector, pacing_model

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route, Segment

#: Expected wait at a signal, averaged over arriving on green and on red. The Highway
#: Capacity Manual's pedestrian delay (2000, eq. 18-5) is (C - g)^2 / 2C: 20 s for a 90 s
#: cycle with 30 s of effective green, which is the walk interval and 4 s more. The formula
#: is theirs and the cycle is assumed: no source here carries a city's timing plan.
SIGNAL_WAIT_S = 20.0

#: Opening and closing a gate, or looking both ways at a level crossing. Assumed; no source.
GATE_WAIT_S = 10.0


def stop_waits(stops: Sequence[tuple[float, str]]) -> list[tuple[float, float]]:
    """`(distance, seconds)` for each stop of `stop_density.stops_on_route`."""
    return [(at_m, SIGNAL_WAIT_S if kind == "signal" else GATE_WAIT_S) for at_m, kind in stops]


def pace_route(
    route: Route,
    segments: Sequence[Segment],
    ctx: ScorerContext,
    start_at: datetime,
    elevations: list[float | None] | None,
) -> ETAVector:
    """ETAs from the runner's curve, the terrain, the surface and the stops on the way.

    A runner whose history says how long they stand per kilometre gets the larger of that and
    the mapped stops, the difference spread evenly: a fountain and a shoelace have no place on
    a map, and the lights that do are part of the same habit.
    """
    from longrun.core.scorers._common import route_frame
    from longrun.core.scorers._gates import shut_gates
    from longrun.core.scorers.stop_density import stops_on_route

    curves = ctx.profile.pacing.value
    try:
        waits = stop_waits(stops_on_route(route, segments, ctx, route_frame(route, ctx)))
        mapped = True
    except (LayerNotFound, FileNotFoundError):
        waits, mapped = [], False
    placed = sum(seconds for _, seconds in waits)
    habit = (curves.habits.stopped_s_per_km or 0.0) * route.length_m / 1000.0
    vector = pacing_model(
        route,
        start_at,
        curves=curves,
        elevations=elevations,
        unpaved=_unpaved_points(route, segments, ctx),
        stop_allowance_s=max(0.0, habit - placed),
        stops=waits,
    )
    said = _standing(vector.stopped_time_s, len(waits), mapped, habit > placed)
    if shut := shut_gates(route, segments, ctx):
        said += (
            f" The map says {shut} of those gates {'is' if shut == 1 else 'are'} shut: no time is "
            "counted for finding another way."
        )
    vector.caveats.append(said)
    return vector


def _standing(seconds: float, junctions: int, mapped: bool, by_habit: bool) -> str:
    """What the ETAs say about time spent not moving, and what they could not know."""
    unknown = "" if mapped else " No signals or gates are mapped here."
    if by_habit:
        source = "how long your history says you stand per kilometre"
    elif junctions == 0 and mapped:
        return "ETAs include no time standing: there are no signals or gates on the line."
    elif mapped:
        source = (
            f"{junctions} signal(s) and gate(s) on the line, at an assumed {SIGNAL_WAIT_S:.0f} s "
            f"a signal (a 90 s cycle) and {GATE_WAIT_S:.0f} s a gate"
        )
    else:
        return "ETAs include no time standing: no signals or gates are mapped here."
    standing = f"{seconds:.0f} s" if seconds < 90.0 else f"{seconds / 60.0:.0f} min"
    return f"ETAs include {standing} standing, from {source}.{unknown}"


def _unpaved_points(
    route: Route, segments: Sequence[Segment], ctx: ScorerContext
) -> list[bool] | None:
    """Whether each point is on ground tagged unpaved; `None` when nothing is tagged at all.

    Unknown is paved here. An untagged street is overwhelmingly asphalt, and slowing a plan
    for a surface nobody recorded would be a guess in the direction that hides itself.
    """
    from longrun.core.scorers._common import segment_tags, way_tags_in_corridor
    from longrun.core.scorers.surface import surface_class

    try:
        by_way = way_tags_in_corridor(route, ctx)
    except (LayerNotFound, FileNotFoundError):
        return None
    flags = [False] * len(route.points)
    for segment in segments:
        if surface_class(segment_tags(segment, by_way) or {}) == "unpaved":
            for index in range(segment.start_idx + 1, segment.end_idx + 1):
                flags[index] = True
    return flags


__all__ = ["GATE_WAIT_S", "SIGNAL_WAIT_S", "pace_route", "stop_waits"]
