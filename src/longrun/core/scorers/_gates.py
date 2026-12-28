"""Gates the line is run through, and whether the map says a runner may (ADR 0150).

A gate is a node, and what shuts it is written on the node: `locked=yes`, `foot=no`,
`access=private`. `legality` read the tags of ways and nothing else, so a line through a locked
gate had every segment on a legal way and not a word said.

**Not every barrier so tagged stops a runner.** Of the closed ones on ways a runner may use, many
are a bar across a service road that anybody walks round, and mappers put `access=private` there
for the cars. So there are three answers and not two: shut, which fails the plan; in doubt, which
is said and moves nothing; and open.

**Only a gate that is run through counts.** The gate of a drive is a few metres from the pavement
beside it, and every such pavement would be closed ground. The line has to come to the node on one
way out of it and leave by another. A gate at the corner of a path and the way that leads off it
shuts the one that leads off, so a line that goes straight on is in doubt too.

**The router is not asked.** GraphHopper closes a shut gate in the middle of a way by the same
rule and ignores one where ways meet, so what it draws goes through those.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from textwrap import shorten
from typing import TYPE_CHECKING, Any, Literal

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.frames import TAGS_COLUMN
from longrun.core.geo.segments import corridor
from longrun.core.models.context import once_a_pass
from longrun.core.models.geometry import LatLon, Route, Segment
from longrun.core.scorers._common import SAME_NODE_M, RouteFrame, route_frame, tagged_rows
from longrun.core.scorers.crossings import NODES_LAYER, way_keys

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext

#: The barriers asked for. Not a stile or a cattle grid: neither is ever shut.
BARRIERS: tuple[str, ...] = (
    "gate",
    "lift_gate",
    "swing_gate",
    "kissing_gate",
    "sliding_gate",
    "wicket_gate",
    "hampshire_gate",
    "sally_port",
    "turnstile",
    "full-height_turnstile",
    "door",
    "fence",
    "wall",
    "bollard",
    "cycle_barrier",
    "chain",
    "block",
    "jersey_barrier",
    "yes",
)

#: Those a runner can often go round: what they stop is a car.
_GONE_ROUND = frozenset(
    {
        "lift_gate",
        "swing_gate",
        "bollard",
        "cycle_barrier",
        "chain",
        "block",
        "jersey_barrier",
        "yes",
    }
)

#: `foot` or `access` values that let a runner through. As the router has them, with
#: `customers`: a cafe's garden gate is open while the cafe is.
_OPEN = frozenset({"yes", "designated", "permissive", "destination", "official", "customers"})
_SHUT = frozenset({"no", "private"})

#: And those that let some people through who are not everybody.
_SOME = frozenset({"permit", "residents", "employees", "military", "emergency", "restricted"})

#: What is read off the node. A layer with none of these columns says nothing of any gate.
_READ = ("barrier", "locked", "foot", "access", "opening_hours")

#: Ways only people on foot use. A private gate where one of these meets a road is as likely
#: the road's.
_FOOTWAYS = frozenset({"footway", "path", "steps", "pedestrian", "corridor"})

#: How near a line that somebody supplied has to go by a gate to be told of it: a watch is a few
#: metres out. Nearer than `SAME_NODE_M` it is on the node, and nothing is in doubt about where.
_BY_IT_M = 10.0

#: Line either side of the gate that is held against the ways out of it, and how far off one of
#: them it may be: on the node, and near it.
_ON_IT = (4.0, 1.5)
_NEAR_IT = (15.0, 10.0)

#: Two goes through one gate nearer than this are the way in and back of one visit.
_ONE_VISIT_M = 100.0

#: The largest property whose own gate is known for one: every way out of the ground behind it
#: that is not shut is looked for this far.
_PROPERTY_M = 600.0


#: As much of a mapper's note as is quoted.
_NOTE_CHARS = 160


class GatesUntagged(LayerNotFound):
    """There is a layer of nodes, and it holds that there is a gate and not what kind of one."""


Verdict = Literal["open", "doubt", "own", "shut"]


@dataclass(frozen=True)
class Gate:
    """One barrier on the line, the once it is run through."""

    at_m: float
    place: LatLon
    kind: str
    #: What the map has on it, as a reader would look it up: `gate, locked=yes`.
    said: str
    verdict: Verdict
    #: What shuts it, for a flag. `None` where nothing does.
    code: str | None
    #: Why it is not certain that it stops the runner.
    doubt: str | None = None
    #: Whether the line goes over it, and not a few metres by.
    on_line: bool = True
    name: str | None = None
    hours: str | None = None


def closed_by(tags: dict[str, Any]) -> str | None:
    """What says a barrier is not for everybody on foot, or `None`. `foot` is read first and
    settles it, as the router has it: `access=private` with `foot=yes` is the gate of a drive.

    One that is locked and keeps hours is locked outside them, which `access_hours` says. `24/7`
    keeps none."""
    foot, access = _word(tags, "foot"), _word(tags, "access")
    if foot in _OPEN:
        return None
    if foot in _SHUT:
        return f"gate_foot_{foot}"
    if _word(tags, "locked") == "yes" and _word(tags, "opening_hours") in ("", "24/7"):
        return "gate_locked"
    if foot in _SOME or access in _SOME:
        return "gate_not_public"
    return f"gate_access_{access}" if access in _SHUT else None


def _word(tags: dict[str, Any], key: str) -> str:
    return str(tags.get(key, "")).strip().lower()


def gates_on_line(route: Route, segments: Sequence[Segment], ctx: ScorerContext) -> list[Gate]:
    """The gates the line goes through that are shut, may be, or keep hours, in order.

    Raises `LayerNotFound` where there is no layer of nodes or of ways to read them from."""
    asked = ("gates", id(segments))
    return [*once_a_pass(ctx, route, asked, lambda: _gates(route, segments, ctx))]


def shut_gates(route: Route, segments: Sequence[Segment], ctx: ScorerContext) -> int:
    """How many gates on the line nobody may go through; none where that was not read."""
    try:
        return sum(gate.verdict == "shut" for gate in gates_on_line(route, segments, ctx))
    except (LayerNotFound, FileNotFoundError):
        return 0


def _gates(route: Route, segments: Sequence[Segment], ctx: ScorerContext) -> list[Gate]:
    points = ctx.layers.points_in_corridor(corridor(route), list(BARRIERS), layer=NODES_LAYER)
    if len(points) == 0:
        return []
    frame = route_frame(route, ctx)
    beside = points[frame.goes_near(points.geometry, _BY_IT_M)]
    if len(beside) and not {TAGS_COLUMN, *_READ} & set(beside.columns):
        raise GatesUntagged("the nodes layer has gates and nothing of what is tagged on them")
    nodes = [
        (tags, place)
        for tags, place in tagged_rows(beside)
        if closed_by(tags) or _word(tags, "opening_hours")
    ]
    if not nodes:
        return []
    arms = _ways_out([place for _, place in nodes], route, ctx, frame)
    found: list[tuple[Gate, Any, Any]] = []
    for (tags, place), out in zip(nodes, arms, strict=True):
        at = frame.local(place)
        mine: list[tuple[Gate, Any, Any]] = []
        for on_it in (True, False):
            for start_m, end_m in frame.passes_at(at.x, at.y, SAME_NODE_M if on_it else _BY_IT_M):
                at_m = (start_m + end_m) / 2.0
                if any(abs(at_m - each.at_m) < _ONE_VISIT_M for each, *_ in mine):
                    continue
                used = _through(at_m, out, frame, segments, on_it=on_it)
                if used is not None:
                    gate = _judged(tags, place, at_m, out, used, on_it=on_it)
                    mine.append((gate, out[used[0]].line, out[used[1]].line))
        found += mine
    found.sort(key=lambda each: each[0].at_m)
    gates = [gate for gate, *_ in found]
    # From the start inwards, and from the finish: past the first gate that is not the runner's
    # own, no other can be.
    for inside, order in ((0, range(len(found))), (1, reversed(range(len(found))))):
        opened: set[_Spot] = set()
        for index in order:
            gate, *sides = found[index]
            if gates[index].verdict == "doubt" or gate.code is None:
                continue
            behind, before = sides[inside], sides[1 - inside]
            if not _is_the_only_way_out(behind, before, opened, gate, ctx, frame):
                break
            opened.add(_spot(behind.coords[0]))
            gates[index] = replace(gate, verdict="own")
    return gates


@dataclass(frozen=True)
class _Arm:
    """One way out of a node, as far as the way goes, from the node."""

    way_id: int
    tags: dict[str, Any]
    line: Any

    @property
    def bearing(self) -> tuple[float, float]:
        (x, y), (to_x, to_y) = self.line.coords[0], self.line.coords[1]
        long = ((to_x - x) ** 2 + (to_y - y) ** 2) ** 0.5 or 1.0
        return (to_x - x) / long, (to_y - y) / long


def _ways_out(
    places: Sequence[Any], route: Route, ctx: ScorerContext, frame: RouteFrame
) -> list[list[_Arm]]:
    """The ways out of each node, each way that goes on past it counted once for either side."""
    import numpy as np
    import shapely

    out: list[list[_Arm]] = [[] for _ in places]
    ways = ctx.layers.ways_in_corridor(corridor(route))
    if len(ways) == 0:
        return out
    # In degrees and a little wide: only those that are near a gate are drawn in metres.
    which, hits = shapely.STRtree(list(places)).query(
        ways.geometry.values, predicate="dwithin", distance=3e-5
    )
    rows = sorted(set(which.tolist()))
    near = ways.iloc[rows]
    tags = dict(zip(rows, tagged_rows(near), strict=True))
    ids = dict(zip(rows, way_keys(near), strict=True))
    for row, node in zip(which.tolist(), hits.tolist(), strict=True):
        here = frame.local(places[node])
        coords = shapely.get_coordinates(frame.local(tags[row][1]))
        away = np.hypot(*(coords - [here.x, here.y]).T)
        at = int(np.argmin(away))
        if away[at] > SAME_NODE_M:
            continue
        for part in (coords[at::-1], coords[at:]):
            if len(part) > 1:
                out[node].append(_Arm(ids[row], tags[row][0], shapely.linestrings(part)))
    return out


def _through(
    at_m: float,
    arms: Sequence[_Arm],
    frame: RouteFrame,
    segments: Sequence[Segment],
    *,
    on_it: bool,
) -> tuple[int, int] | None:
    """Which way out the line comes to the gate on and which it leaves by, or `None` where it does
    not go through: it begins or ends there, turns round, or was on some other way beside it."""
    long_m, off_m = _ON_IT if on_it else _NEAR_IT
    if len(arms) < 2 or at_m < SAME_NODE_M or at_m > frame.length_m - SAME_NODE_M:
        return None
    used = []
    for low, high in ((at_m - long_m, at_m), (at_m, at_m + long_m)):
        part = frame.stretch(low, high)
        points = [part.interpolate(share, normalized=True) for share in (0.25, 0.5, 0.75, 1.0)]
        if low < at_m - 1e-9:
            points = [part.interpolate(share, normalized=True) for share in (0.0, 0.25, 0.5, 0.75)]
        # The nearest point of all is the way itself: two arms are told apart by the far end.
        fits = [sum(arm.line.distance(point) for point in points) / len(points) for arm in arms]
        best = min(range(len(arms)), key=fits.__getitem__)
        if fits[best] > off_m:
            return None
        followed = {s.way_id for s in segments if s.cum_start_m <= high and s.cum_end_m >= low}
        if not on_it and arms[best].way_id not in followed:
            return None
        used.append(best)
    return (used[0], used[1]) if used[0] != used[1] else None


def _judged(
    tags: dict[str, Any],
    place: Any,
    at_m: float,
    arms: Sequence[_Arm],
    used: tuple[int, int],
    *,
    on_it: bool,
) -> Gate:
    kind = _word(tags, "barrier") or _word(tags, "kind")
    code, hours = closed_by(tags), str(tags.get("opening_hours") or "").strip() or None
    keys = [k for k in ("locked", "foot", "access", "opening_hours") if tags.get(k) is not None]
    gate = Gate(
        at_m=at_m,
        place=LatLon(lat=place.y, lon=place.x),
        kind=kind,
        said=", ".join([kind.replace("_", " "), *(f"{key}={tags[key]}" for key in keys)]),
        verdict="open",
        code=code,
        on_line=on_it,
        name=str(tags["name"]) if tags.get("name") else None,
        hours=hours,
    )
    if code is None:
        return gate
    doubt = _doubt(tags, code, kind, arms, used, on_it=on_it)
    if doubt and (note := " ".join(str(tags.get("note") or tags.get("description") or "").split())):
        # Often the one thing that settles it: "for exclusive use of members".
        doubt += f'; a note on the map says "{shorten(note, _NOTE_CHARS, placeholder=" ...")}"'
    return replace(gate, verdict="doubt" if doubt else "shut", doubt=doubt)


def _doubt(
    tags: dict[str, Any],
    code: str,
    kind: str,
    arms: Sequence[_Arm],
    used: tuple[int, int],
    *,
    on_it: bool,
) -> str | None:
    """Why a gate the map says is closed may still not stop this runner."""
    if not on_it:
        return "your line goes near it and not over it"
    if not _is_on_the_way(arms, used):
        return "it may be the gate of the way that leads off there"
    if kind in _GONE_ROUND:
        return "it is a kind of barrier that people often go round"
    if code == "gate_locked" and _word(tags, "access") in _OPEN:
        return "the map also says that people may go through"
    if (
        code == "gate_locked"
        and _word(tags, "opening_hours")
        and _word(tags, "access") not in _SHUT
    ):
        return "the map also says that it is always open"
    if code == "gate_not_public":
        return "some people may go through"
    if code.startswith("gate_foot_"):
        return None
    if any(_open_on_foot(arm.tags) for arm in arms):
        return "the way through it is open to people on foot"
    if any(_word(arm.tags, "highway") not in _FOOTWAYS for arm in arms):
        return "it is on a road or a track, and may be shut to vehicles only"
    return None


def _open_on_foot(tags: dict[str, Any]) -> bool:
    """Whether a way says that people on foot may use it, and does not only fail to forbid it."""
    return (_word(tags, "foot") or _word(tags, "access")) in _OPEN


def _is_on_the_way(arms: Sequence[_Arm], used: tuple[int, int]) -> bool:
    """Whether the gate is on what the line follows. At a corner of three ways out, two go on into
    each other and the third leads off, and the gate is the third's."""
    if len(arms) == 2:
        return True
    if len(arms) > 3:
        return False
    pairs = [(0, 1), (0, 2), (1, 2)]
    same = [(a, b) for a, b in pairs if arms[a].way_id == arms[b].way_id]
    on = (
        same[0]
        if len(same) == 1
        else min(
            pairs,
            key=lambda pair: sum(
                p * q for p, q in zip(arms[pair[0]].bearing, arms[pair[1]].bearing, strict=True)
            ),
        )
    )
    return set(used) != set(on)


#: A corner of a way, to the decimetre: two ways that meet have it in common.
_Spot = tuple[int, int]


def _spot(at: Sequence[float]) -> _Spot:
    return round(at[0] * 10), round(at[1] * 10)


def _is_the_only_way_out(
    behind: Any, beyond: Any, opened: set[_Spot], gate: Gate, ctx: ScorerContext, frame: RouteFrame
) -> bool:
    """Whether the ground on one side of a gate has no other way out of it than shut gates.

    A run that begins behind such a gate begins inside somebody's property, and that is most
    often the runner's own. Where there is a way out that is not shut there is one to be sent
    round by, and the gate is judged like any other."""
    import shapely

    from longrun.core.models.geometry import BBox, Corridor
    from longrun.core.scorers.legality import violation_of

    lat, lon = gate.place.lat, gate.place.lon
    high = _PROPERTY_M / 111_195.0
    wide = high / max(0.01, math.cos(math.radians(lat)))
    box = BBox(min_lat=lat - high, min_lon=lon - wide, max_lat=lat + high, max_lon=lon + wide)
    around = Corridor(route_id=f"gate@{lat:.6f},{lon:.6f}", buffer_m=1.0, bbox=box)

    shut = {
        _spot(shapely.get_coordinates(frame.local(place))[0])
        for tags, place in tagged_rows(
            ctx.layers.points_in_corridor(around, list(BARRIERS), layer=NODES_LAYER)
        )
        if closed_by(tags) and _word(tags, "kind") not in _GONE_ROUND
    }
    centre, past = _spot(behind.coords[0]), _spot(beyond.coords[1])
    shut = (shut | {centre}) - (opened - {centre})
    joined: dict[_Spot, set[_Spot]] = {}
    for tags, line in tagged_rows(ctx.layers.ways_in_corridor(around)):
        # A private road is a way out for whoever lives on it.
        if (code := violation_of(tags)) and not code.endswith("private") and code != "access_no":
            continue
        corners = [_spot(at) for at in shapely.get_coordinates(frame.local(line)).tolist()]
        for a, b in pairwise(corners):
            joined.setdefault(a, set()).add(b)
            joined.setdefault(b, set()).add(a)

    waiting = [_spot(behind.coords[1])]
    seen = {centre, *waiting}
    while waiting:
        here = waiting.pop()
        if here in shut:
            continue
        if here == past or math.dist(here, centre) > _PROPERTY_M * 10:
            return False
        fresh = joined.get(here, set()) - seen
        seen |= fresh
        waiting += fresh
    return True


__all__ = ["BARRIERS", "Gate", "GatesUntagged", "closed_by", "gates_on_line", "shut_gates"]
