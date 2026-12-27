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
from math import ceil
from typing import Literal

from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.routing import Cue
from longrun.core.models.waypoint import PlanWaypoint, WaypointKind

#: A course point is a waypoint or a turn. `turn` is not a `WaypointKind`: a turn is not a
#: place somebody found beside the line, and the GPX does not carry one.
CourseKind = WaypointKind | Literal["turn"]

#: Course points a watch will show. FIT's own index is 12 bits, so the format holds 4096; the
#: limit is the device's. Past it Garmin firmware says "200 course point max. exceeded, final
#: 79 points will not be shown" (fenix 5 Plus and 7, forums.garmin.com, read 2026-12-25) and
#: drops the end of the course. Some older watches stop at 50, and firmware since October 2023
#: has been lifting the limit. A writer that chooses beats a watch that truncates. Applied in
#: the writers only, so `Plan.waypoints` and the GPX keep everything.
DEVICE_COURSE_POINT_MAX = 200

#: Never dropped: a safety finding, a locked gate, and the signal a road is to be crossed at,
#: which the plan counts on being told (ADR 0002). Each is needed at the moment it is reached.
NEVER_DROP: frozenset[CourseKind] = frozenset({"hazard", "gate", "crossing"})

#: The one hazard that is a guess: a stream meets the line on one map and the other has no bridge
#: there, so it "may be culverted" (`scorers/hazards.py`). It gives way to every turn (ADR 0142).
CULVERT = "possible_water_crossing"

#: What comes next, one of a kind at a spot. Water is thinned only when it does not fit by itself.
PLACES: tuple[CourseKind, ...] = ("water", "toilet", "medical")

#: Places of a kind this near along the line are one spot: three taps at a park's gate, five
#: toilets in a stadium. One alert says so.
SPOT_M = 50.0

#: What a place's detail says when the one beside it is more use: hours that are not known, a
#: cafe's toilet, a children's hospital.
_LESS_USE = ("may be shut", "for customers", "in an emergency)")

#: And this, but not of a tap: hardly one has hours on the map (ADR 0153).
_NO_HOURS = "hours not on the map"

#: In a city there is a bus stop every 300 m. One this often is a way out.
BAILOUT_EVERY_M = 3000.0

#: What gives way first.
OPTIONAL: tuple[CourseKind, ...] = ("food", "crew")

#: What the parts of a split course may still leave out, for the three places that say so.
SPARED = (
    "a second tap, toilet or clinic at one spot, bailouts less than "
    f"{BAILOUT_EVERY_M / 1000:.0f} km apart, streams that may be in a culvert, food and "
    "meeting points"
)

#: More distances than this in a line are read by nobody. Boston's 100 km had 179.
_LISTED_MAX = 12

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
    "crossing": "XING",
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
    #: How far off the line the place is, which is what chooses between two at one spot.
    offset_m: float | None = None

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
    "ferry": "FERRY",
}

#: Cues that ask the runner for nothing at that point. The arrival is the end of the course,
#: which a watch announces by itself.
_NOT_A_TURN = frozenset({"straight", "arrive", "arrive at via point"})


def course_points(waypoints: Sequence[PlanWaypoint], cues: Sequence[Cue] = ()) -> list[CoursePoint]:
    """Everything a course should announce, in the order it is reached."""
    points = [
        CoursePoint(w.kind, w.cum_dist_m, w.label, w.detail, offset_m=w.offset_m) for w in waypoints
    ]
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


@dataclass(frozen=True)
class Selection[Point: (PlanWaypoint, CoursePoint)]:
    """Which course points a device gets, and what is left out."""

    kept: list[Point]
    dropped: list[Point]
    #: How many the watch shows. `kept` is longer only when the kinds never dropped are.
    limit: int = DEVICE_COURSE_POINT_MAX

    @property
    def unseen(self) -> str | None:
        """What is in the file and past where the watch stops showing course points."""
        past = self.kept[self.limit :]
        if not past:
            return None
        return (
            f"The hazards, gates and signals to cross at are over {self.limit}. "
            f"All {len(self.kept)} are in the file, and a watch that shows {self.limit} will not "
            f"show the last {len(past)}, from {past[0].cum_dist_m / 1000:.1f} km on."
        )

    @property
    def turns_until_m(self) -> float | None:
        """Where turn alerts stop, or `None` when every turn is in the file."""
        return min((p.cum_dist_m for p in self.dropped if p.kind == "turn"), default=None)

    def lines(self) -> list[str]:
        """What is missing, in terms a runner can act on. Empty when nothing is."""
        kept, dropped = _by_group(self.kept), _by_group(self.dropped)
        out = []
        doubled = []
        for kind in PLACES:
            gone = dropped.get(kind, [])
            missing = [p for p in gone if not _at_a_spot_of(p, kept.get(kind, []))]
            if missing:
                out.append(f"{len(missing)} {kind}, {_where(missing)}")
            if len(gone) > len(missing):
                doubled.append(f"{len(gone) - len(missing)} {kind}")
        if doubled:
            out.append(f"{', '.join(doubled)} within {SPOT_M:.0f} m of one that is there")
        stop = self.turns_until_m
        if stop is not None:
            # Dangers and water come first, and on a long run can take every place.
            out.append(
                f"every turn from {stop / 1000:.1f} km on ({len(dropped['turn'])}); "
                "before that none is missing"
                if "turn" in kept
                else f"every turn ({len(dropped['turn'])})"
            )
        if markers := dropped.get("marker"):
            left = [p.label for p in kept.get("marker", [])]
            out.append(
                f"{len(markers)} distance marker(s)"
                + (f"; the ones left are at {', '.join(left)}" if left else ", which is all")
            )
        if bailouts := dropped.get("bailout"):
            some = kept.get("bailout", [])
            out.append(
                f"{len(bailouts)} of {len(bailouts) + len(some)} bailouts; the {len(some)} left "
                f"are {_where(some)}"
                if some
                else f"every bailout ({len(bailouts)})"
            )
        if culverts := dropped.get(CULVERT):
            out.append(f"{len(culverts)} place(s) where a stream may cross, or be in a culvert")
        out += [f"{len(dropped[kind])} {kind}" for kind in OPTIONAL if kind in dropped]
        return out


def choose[Point: (PlanWaypoint, CoursePoint)](
    points: Sequence[Point], limit: int = DEVICE_COURSE_POINT_MAX
) -> Selection[Point]:
    """At most `limit` course points, chosen so a runner can say what is not there (ADR 0142).

    Hazards, gates and signals to cross at always; then water, toilets and urgent care, one of a
    kind at a spot; then turns, with a tenth of the room held for distance markers; then a
    bailout every few kilometres; then streams that may be in a culvert; then food and meeting
    points. Places are thinned by spacing, so what is left spans the route. Turns are not: a turn
    missing here and there is an alert nobody knows not to expect, so they are complete up to a
    distance and stop. Markers keep every second or every tenth, so the ones left are still at
    round distances.
    """
    ordered = sorted(points, key=lambda p: (p.cum_dist_m, p.kind, p.label))
    if len(ordered) <= limit:
        return Selection(ordered, [], limit)

    of = _by_group(ordered)
    kept: list[Point] = [p for kind in sorted(NEVER_DROP) for p in of.get(kind, [])]

    def add(places: list[Point], most: int | None = None) -> None:
        room = max(limit - len(kept), 0)
        kept.extend(_spread(places, room if most is None else min(room, most)))

    spots: dict[str, list[Point]] = {kind: _one_a_spot(of.get(kind, [])) for kind in PLACES}
    add(spots["water"])
    # The scarcer first, so a town full of toilets cannot take the only hospital's place.
    scarce, plenty = sorted((spots["toilet"], spots["medical"]), key=len)
    add(scarce, max(limit - len(kept), 0) // 2)
    add(plenty)

    room = max(limit - len(kept), 0)
    turns: list[Point] = of.get("turn", [])
    markers: list[Point] = of.get("marker", [])
    if markers and len(turns) + len(markers) > room:
        most = max(room // 10, room - len(turns))
        every = ceil(len(markers) / most) if most else len(markers) + 1
        markers = markers[every - 1 :: every]
    kept += markers + turns[: room - len(markers)]

    bailouts: list[Point] = of.get("bailout", [])
    add(_apart(bailouts, BAILOUT_EVERY_M))
    for kind in (CULVERT, *OPTIONAL):
        add(of.get(kind, []))
    held = {id(p) for p in kept}
    # The other bus stops, where nothing else wants the place.
    add([p for p in bailouts if id(p) not in held])

    held = {id(p) for p in kept}
    return Selection(
        [p for p in ordered if id(p) in held], [p for p in ordered if id(p) not in held], limit
    )


def needed(points: Sequence[CoursePoint]) -> int:
    """How many places a course needs to leave out nothing but what `SPARED` names."""
    of = _by_group(points)
    always = sum(len(of.get(kind, [])) for kind in (*NEVER_DROP, "turn", "marker"))
    places = sum(len(_one_a_spot(of.get(kind, []))) for kind in PLACES)
    return always + places + len(_apart(of.get("bailout", []), BAILOUT_EVERY_M))


def _by_group[Point: (PlanWaypoint, CoursePoint)](
    points: Sequence[Point],
) -> dict[str, list[Point]]:
    """The points by kind, with the hazard that is a guess apart from those that are not."""
    of: dict[str, list[Point]] = {}
    for point in points:
        guess = point.kind == "hazard" and point.label == CULVERT
        of.setdefault(CULVERT if guess else point.kind, []).append(point)
    return of


def _one_a_spot[Point: (PlanWaypoint, CoursePoint)](places: list[Point]) -> list[Point]:
    """One of the places at each spot: one with nothing against it, and then the nearest."""

    def use(place: Point) -> tuple[int, bool, float]:
        said = place.detail or ""
        against = sum(words in said for words in _LESS_USE)
        # After those: a toilet for anybody is more use than a cafe's, whatever the map lacks.
        return against, place.kind != "water" and _NO_HOURS in said, place.offset_m or 0.0

    spots: list[list[Point]] = []
    for place in places:
        if spots and place.cum_dist_m - spots[-1][0].cum_dist_m <= SPOT_M:
            spots[-1].append(place)
        else:
            spots.append([place])
    return [min(spot, key=use) for spot in spots]


def _at_a_spot_of[Point: (PlanWaypoint, CoursePoint)](place: Point, others: list[Point]) -> bool:
    return any(abs(place.cum_dist_m - other.cum_dist_m) <= SPOT_M for other in others)


def _where[Point: (PlanWaypoint, CoursePoint)](places: list[Point]) -> str:
    """Each distance, or the first and the last where a line of them would not be read."""
    at = [f"{p.cum_dist_m / 1000:.1f}" for p in places]
    if len(at) > _LISTED_MAX:
        return f"between km {at[0]} and {at[-1]}"
    return f"at km {', '.join(at)}"


def _apart[Point: (PlanWaypoint, CoursePoint)](places: list[Point], metres: float) -> list[Point]:
    """The first, and each one at least `metres` past the last one taken."""
    out: list[Point] = []
    for place in places:
        if not out or place.cum_dist_m - out[-1].cum_dist_m >= metres:
            out.append(place)
    return out


def _spread[Point: (PlanWaypoint, CoursePoint)](places: list[Point], most: int) -> list[Point]:
    """At most `most` of them, no two closer than the smallest spacing that fits.

    Not a cut-off tail: that is a course with every cafe in the first three kilometres and
    nothing after, which looks like it worked.
    """
    if len(places) <= most:
        return places
    if most <= 0:
        return []
    low, high = 0.0, places[-1].cum_dist_m - places[0].cum_dist_m + 1.0
    while high - low > 1.0:
        middle = (low + high) / 2
        low, high = (middle, high) if len(_apart(places, middle)) > most else (low, middle)
    return _apart(places, high)


def select_for_device[Point: (PlanWaypoint, CoursePoint)](
    points: Sequence[Point], limit: int = DEVICE_COURSE_POINT_MAX
) -> tuple[list[Point], list[str]]:
    """`choose`, with what it left out as one note."""
    chosen = choose(points, limit)
    unseen: list[str] = [chosen.unseen] if chosen.unseen else []
    if not chosen.dropped:
        return chosen.kept, unseen
    note = (
        f"{len(chosen.kept)} of {len(points)} course points written, to fit a watch that shows "
        f"{limit}. Left out: {'; '.join(chosen.lines())}. The GPX keeps every place and marker, "
        f"and the plan sheet every turn."
    )
    return chosen.kept, [note, *unseen]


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
    "BAILOUT_EVERY_M",
    "CULVERT",
    "DEVICE_COURSE_POINT_MAX",
    "NAME_PREFIX",
    "NEVER_DROP",
    "OPTIONAL",
    "PLACES",
    "SPARED",
    "CourseKind",
    "CoursePoint",
    "ExportError",
    "Selection",
    "at_distance",
    "choose",
    "course_points",
    "in_utc",
    "needed",
    "require_etas",
    "select_for_device",
    "short_name",
]
