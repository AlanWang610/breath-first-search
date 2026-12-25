"""What the course writers share, and the rule that keeps them honest (scope 9, 10.1).

Two positioning rules, and this module exists so neither can be got wrong in one format and
right in the other:

* **A course point sits at the route position for its `cum_dist_m`.** A bailout 6 km off the
  line would otherwise put a course point 6 km off the track, and a device would route the
  runner to it. `at_distance` is the only way to ask that question.
* **The GPX keeps the true position.** `gpx_write` reads `waypoint.position` and never calls
  `at_distance`; `fit.py` and `tcx.py` call `at_distance` and never read `position`. One
  function each way, and a test asserts both directions - if only one existed, the wrong one
  could pass.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Literal

from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.routing import Cue
from longrun.core.models.waypoint import PlanWaypoint, WaypointKind

#: A course point is a waypoint or a turn. `turn` is not a `WaypointKind`: a turn is not a
#: place somebody found beside the line, and the GPX does not carry one.
CourseKind = WaypointKind | Literal["turn"]

#: Course points a device will accept before it starts dropping them. Garmin's documented
#: limit varies by model and this is the commonly safe floor; it is applied in the writers
#: only, so `Plan.waypoints` and the GPX keep everything.
DEVICE_COURSE_POINT_MAX = 200

#: Which kinds survive when there are more waypoints than a device will take. Hazards and
#: gates are never dropped: one is a safety finding and the other is a locked gate, and both
#: are things a runner needs at the moment they reach them.
NEVER_DROP: frozenset[CourseKind] = frozenset({"hazard", "gate"})

#: Order of sacrifice for the rest. Water before food because you can finish a run hungry.
#: Turns come after water because the line itself stays on the watch when a turn alert goes,
#: and nothing else on the course says where the water was.
KIND_PRIORITY: tuple[CourseKind, ...] = (
    "water",
    "turn",
    "toilet",
    "bailout",
    "crew",
    "medical",
    "food",
    "marker",
)

#: Short prefixes for a course point's name. Keyed on *kind* rather than on the target
#: format's type, which is what lets a kind that degrades to a generic type keep its identity
#: in the name - see `tcx.py`.
NAME_PREFIX: dict[CourseKind, str] = {
    "turn": "TURN",
    "water": "H2O",
    "toilet": "WC",
    "food": "FOOD",
    "bailout": "BAIL",
    "hazard": "HAZ",
    "gate": "GATE",
    "crew": "CREW",
    "medical": "AID",
    "marker": "KM",
}


class ExportError(ValueError):
    """A course could not be written from this plan, and why."""


@dataclass(frozen=True)
class CoursePoint:
    """One entry on a course: a waypoint, or a turn from the cue sheet (scope 7.8)."""

    kind: CourseKind
    cum_dist_m: float
    label: str
    detail: str | None = None
    #: Which way, for a turn - `Cue.manoeuvre`'s word, never a router's number.
    manoeuvre: str | None = None

    def name(self, ordinal: int, limit: int) -> str:
        """What the watch shows, within `limit` characters."""
        if self.kind == "turn":
            # The street when it fits, since "Main St" is a better alert than "TURN14".
            words = [self.detail or "", SHORT_TURN.get(self.manoeuvre or "", "")]
            return next((w for w in words if 0 < len(w) <= limit), short_name("turn", ordinal))
        if self.kind == "marker" and self.label[:1].isdigit():
            # Its own distance, not its place in the list: the third marker on a course with
            # one every 5 km is at 15.
            return self.label.replace(" ", "").upper()[:limit]
        return short_name(self.kind, ordinal, limit)


#: A turn in ten characters or fewer.
SHORT_TURN: dict[str, str] = {
    "u-turn": "U-TURN",
    "left u-turn": "U-TURN L",
    "right u-turn": "U-TURN R",
    "keep left": "KEEP L",
    "keep right": "KEEP R",
    "sharp left": "SHARP L",
    "sharp right": "SHARP R",
    "slight left": "SLIGHT L",
    "slight right": "SLIGHT R",
    "left": "LEFT",
    "right": "RIGHT",
    "straight": "STRAIGHT",
    "roundabout": "ROUNDABOUT",
}

#: Cues that ask the runner for nothing at that point. The arrival is the end of the course,
#: which a watch announces by itself.
_NOT_A_TURN = frozenset({"straight", "arrive", "arrive at via point"})


def course_points(waypoints: Sequence[PlanWaypoint], cues: Sequence[Cue] = ()) -> list[CoursePoint]:
    """Everything a course should announce, in the order it is reached."""
    points = [CoursePoint(w.kind, w.cum_dist_m, w.label, w.detail) for w in waypoints]
    points += [
        CoursePoint(
            "turn", c.cum_dist_m, c.text or c.manoeuvre, c.street_name or c.way, c.manoeuvre
        )
        for c in cues
        if c.manoeuvre not in _NOT_A_TURN
    ]
    return sorted(points, key=lambda p: (p.cum_dist_m, p.kind, p.label))


def in_utc(
    route: Route, etas: Sequence[datetime], utc_offset_hours: float | None = None
) -> list[datetime]:
    """The ETAs as real instants. Both course formats store UTC.

    A plan's ETAs are naive local time. Writing one straight out with a `Z` put a 07:00 start
    in California on the watch as midnight, and every arrival with it.
    """
    from longrun.core.geo.solar import utc_offset_for

    if not etas or etas[0].tzinfo is not None:
        return [eta.astimezone(UTC) for eta in etas]
    start = route.points[0]
    offset, _ = utc_offset_for(start.lat, start.lon, etas[0], utc_offset_hours)
    zone = timezone(timedelta(hours=offset))
    return [eta.replace(tzinfo=zone).astimezone(UTC) for eta in etas]


def at_distance(
    route: Route, etas: Sequence[datetime], cum_m: float
) -> tuple[LatLon, datetime | None, float]:
    """The route point, arrival and exact distance at a distance along the route.

    The single answer to "where on the track is this". Both writers call it and neither
    reads `PlanWaypoint.position`, which is what keeps a course point on the line.
    """
    if not route.points:
        raise ExportError("this plan's route has no points, so there is nothing to place")
    best = 0
    for index, point in enumerate(route.points):
        if abs(point.cum_dist_m - cum_m) < abs(route.points[best].cum_dist_m - cum_m):
            best = index
    point = route.points[best]
    arrival = etas[min(best, len(etas) - 1)] if etas else None
    return LatLon(lat=point.lat, lon=point.lon), arrival, point.cum_dist_m


def short_name(kind: CourseKind, ordinal: int, limit: int = 10) -> str:
    """A course point's name: `H2O3`, `WC2`, `BAIL12`.

    Short because TCX caps `CoursePoint/Name` at ten characters and a longer value fails XSD
    validation outright - Garmin Connect rejects the upload rather than truncating. Unique
    because a course with three points all named WATER is legal and unreadable; the ordinal
    is what makes "the second water stop" sayable. The human label goes in the notes, which
    are not capped.
    """
    prefix = NAME_PREFIX.get(kind, kind.upper()[:4])
    name = f"{prefix}{ordinal}"
    return name[:limit]


def select_for_device[Point: (PlanWaypoint, CoursePoint)](
    waypoints: Sequence[Point],
    route_length_m: float,
    limit: int = DEVICE_COURSE_POINT_MAX,
) -> tuple[list[Point], list[str]]:
    """At most `limit` course points, chosen so the survivors span the whole route.

    Thinning by along-route spacing rather than truncating the tail. Truncation is the
    tempting implementation and it produces a course with every café in the first three
    kilometres and nothing after - which looks like it worked, which is the worst kind of
    wrong for a file somebody follows in the dark.
    """
    ordered = sorted(waypoints, key=lambda w: (w.cum_dist_m, w.kind, w.label))
    if len(ordered) <= limit:
        return list(ordered), []

    kept: list[Point] = [w for w in ordered if w.kind in NEVER_DROP]
    budget = limit - len(kept)
    dropped: dict[str, int] = {}

    for kind in KIND_PRIORITY:
        of_kind = [w for w in ordered if w.kind == kind]
        if not of_kind:
            continue
        if budget <= 0:
            dropped[kind] = dropped.get(kind, 0) + len(of_kind)
            continue
        # A share of the remaining budget, then thinned by spacing within it.
        share = max(1, min(len(of_kind), budget))
        spacing = route_length_m / share if share else route_length_m
        picked: list[Point] = []
        last = -spacing
        for waypoint in of_kind:
            if len(picked) >= share:
                break
            if waypoint.cum_dist_m - last >= spacing:
                picked.append(waypoint)
                last = waypoint.cum_dist_m
        # Spacing can under-fill on a clustered route; top up in order so the budget is used.
        if len(picked) < share:
            for waypoint in of_kind:
                if len(picked) >= share:
                    break
                if waypoint not in picked:
                    picked.append(waypoint)
        kept.extend(picked)
        budget -= len(picked)
        if len(of_kind) > len(picked):
            dropped[kind] = dropped.get(kind, 0) + (len(of_kind) - len(picked))

    kept.sort(key=lambda w: (w.cum_dist_m, w.kind, w.label))
    notes: list[str] = []
    if dropped:
        detail = ", ".join(f"{count} {kind}" for kind, count in sorted(dropped.items()))
        notes.append(
            f"{sum(dropped.values())} course point(s) dropped for the {limit}-point device "
            f"limit: {detail}. The plan sheet keeps all {len(ordered)}."
        )
    return kept, notes


def require_etas(route: Route, etas: Sequence[datetime]) -> None:
    """Both course formats need a timestamp per point, so refuse rather than invent one.

    A FIT record and a TCX `CoursePoint` both require a time. A plan whose pacing failed has
    no ETA vector, and fabricating one would put a course on a watch that claims a schedule
    nobody computed.
    """
    if not etas:
        raise ExportError(
            "this plan has no ETA vector, so a course would need invented timestamps; "
            "re-score it before exporting"
        )
    if len(etas) != len(route.points):
        raise ExportError(
            f"this plan has {len(etas)} ETAs for {len(route.points)} route points, so the "
            f"two do not describe the same line"
        )


__all__ = [
    "DEVICE_COURSE_POINT_MAX",
    "KIND_PRIORITY",
    "NAME_PREFIX",
    "NEVER_DROP",
    "CourseKind",
    "CoursePoint",
    "ExportError",
    "at_distance",
    "course_points",
    "in_utc",
    "require_etas",
    "select_for_device",
    "short_name",
]
