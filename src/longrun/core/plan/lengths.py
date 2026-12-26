"""What a way round may cost in length, and what is said when it costs too much (ADR 0097).

The loop weighs the metres a detour adds against the dangerous places it takes off, and keeps
the line where they do not pay. What it kept a runner on is then found on the *final* line, from
the flags still there and the ways that were refused, so a later round, an edit or a refresh
that moves the ground says what is true of the line it leaves.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from longrun.core.geo.gpx import haversine_m
from longrun.core.geo.unmoved import joined
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, Tier
from longrun.core.models.plan import Alternative, Attempt
from longrun.core.plan.diff import SAME_LINE_M, route_diff

Span = tuple[float, float]

#: What one dangerous place is worth at the least, in metres of way round it. A crossing is
#: twenty metres of road, and two ways of 136 and 289 m past three in San Jose were refused as
#: "too much longer".
HARD_PLACE_M = 200.0

#: Flagged ground with less than this between is one place: the far half of a divided road, a
#: crossing and the lane it is in, or a road with one hazard after another. As far apart as a
#: place is worth, so that a road never pays for much more than its own length.
ONE_PLACE_M = HARD_PLACE_M

#: Marks this far apart are said as one stretch.
_SAID_AS_ONE_M = 100.0

#: How finely ground is kept by position, to be found again on another line.
MARK_EVERY_M = 50.0

#: Scorers whose flags no detour around the flagged stretch can clear: they are about the
#: clock, the whole line, or signal and tables no street nearby has more of. Their flags still
#: count when two lines are compared; they only never choose what to go round. A gap in water or
#: toilets is not gone round but broken, at a stop off the line (`by_water`, ADR 0137). `bailouts`
#: is not among them: a street over may pass an exit, and `loop-bayarea` pins one that does.
NOT_A_DETOURS_BUSINESS = frozenset(
    {
        "cell_coverage",
        "crew_points",
        "resupply_schedule",
        "start_time_optimizer",
        "time_constraints",
        "transit",
    }
)

#: How a run made longer than it was given, and a way round left for its length or for the
#: distance asked for, are said, and found again on a stored plan.
LONGER_SAID = "This run got longer: "
SHORTER_SAID = "This run got shorter: "
TOO_LONG_SAID = "A safer way round was not taken, because of its length: "
OFF_TARGET_SAID = "A way round was not tried, because of the distance asked for: "

#: Ways left for their length that are named. "What was tried" has them all.
_WAYS_NAMED = 3


def a_way_round_clears(flag: Flag) -> bool:
    """Whether another line past a flag could be without it. A weather warning is about every street
    of a zone."""
    from longrun.core.scorers.hazards import WARNING_CODES

    return flag.scorer not in NOT_A_DETOURS_BUSINESS and flag.reason_code not in WARNING_CODES


def hard_ground(
    results: Iterable[ScorerResult], segments: Sequence[Segment], tier: Tier | None = None
) -> list[Span]:
    """The stretches of a line with a hard flag a detour could clear, of one tier or of any.

    A flag's own ground where it says, and its segment where it does not.
    """
    extent = {s.id: (s.cum_start_m, s.cum_end_m) for s in segments}
    found: list[Span] = []
    for result in results:
        if result.name in NOT_A_DETOURS_BUSINESS:
            continue
        for flag in result.flags:
            if flag.kind is not FlagKind.HARD or tier not in (None, flag.tier):
                continue
            if not a_way_round_clears(flag):
                continue
            if flag.ground_m:
                found += flag.ground_m
            elif flag.segment_id in extent:
                found.append(extent[flag.segment_id])
    return joined(found)


#: The scorers whose hard flags say that nobody may run there.
SHUT_SCORERS = frozenset({"closures", "legality"})


def shut_ground(results: Iterable[ScorerResult], segments: Sequence[Segment]) -> list[Span]:
    """The stretches of a line nobody may run on."""
    return hard_ground([r for r in results if r.name in SHUT_SCORERS], segments)


def places(ground: Sequence[Span]) -> list[list[Span]]:
    """Flagged ground as a runner would count it: what is `ONE_PLACE_M` apart is one place."""
    out: list[list[Span]] = []
    for span in ground:
        if out and span[0] - out[-1][-1][1] <= ONE_PLACE_M:
            out[-1].append(span)
        else:
            out.append([span])
    return out


def metres(ground: Sequence[Span]) -> float:
    return sum(end - start for start, end in ground)


def worth_m(ground: Sequence[Span]) -> float:
    """What ground is worth in metres of way round: its own, and no place under `HARD_PLACE_M`."""
    return sum(max(HARD_PLACE_M, metres(place)) for place in places(ground))


def pays_m(before: Sequence[Span], after: Sequence[Span]) -> float:
    """The metres a way may add for turning the flagged ground `before` into `after`.

    Never under the metres of it that are gone: ground cut in two is two places. Places that
    became one pay less the metres they grew by.
    """
    gone = metres(before) - metres(after)
    return max(gone, worth_m(before) - worth_m(after) + min(gone, 0.0))


def goes_round(
    line: Route, ground: Sequence[Span], way: Route, still: Sequence[Span] | None = None
) -> list[tuple[float, float]]:
    """Positions of the flagged `ground` of `line` that `way` leaves.

    `still` is the flagged ground of `way` itself where it was scored: a way that turns off at
    a crossing may have crossed it already.
    """
    (start_m, end_m), (from_m, to_m) = _replaced(line, way)
    if end_m <= start_m:
        return []
    old, new = _part(line, start_m, end_m), _part(way, from_m, to_m)
    inside = [
        (max(a, start_m + span.start_m), min(b, start_m + span.end_m))
        for a, b in ground
        for span in route_diff(old, new).spans
        if a <= start_m + span.end_m and b >= start_m + span.start_m
    ]
    marks = _marks(line, joined(inside))
    theirs = [(max(a, from_m), min(b, to_m)) for a, b in still or () if a <= to_m and b >= from_m]
    beside = _marks(way, theirs)
    return [(lat, lon) for _, lat, lon in marks if not _near((lat, lon), beside)]


def _replaced(line: Route, way: Route) -> tuple[Span, Span]:
    """The part of a line that a way has something else for, and that something, in metres.

    Outside it a way is the line point for point, so it is read from both ends. Nearness to
    the whole way will not do: on ground run twice the pass that is left covers for the other.
    """
    ours = [(p.lat, p.lon) for p in line.points]
    theirs = [(p.lat, p.lon) for p in way.points]
    most = min(len(ours), len(theirs))
    head = next((i for i in range(most) if ours[i] != theirs[i]), most)
    rest = most - head
    tail = next((i for i in range(rest) if ours[-1 - i] != theirs[-1 - i]), rest)

    def between(route: Route) -> Span:
        first, last = max(head - 1, 0), min(len(route.points) - tail, len(route.points) - 1)
        return route.points[first].cum_dist_m, route.points[last].cum_dist_m

    return between(line), between(way)


def _part(route: Route, start_m: float, end_m: float) -> Route:
    points = [p for p in route.points if start_m <= p.cum_dist_m <= end_m]
    moved = [p.model_copy(update={"cum_dist_m": p.cum_dist_m - start_m}) for p in points]
    return route.model_copy(update={"points": moved})


def got_longer(
    now_m: float,
    first_m: float,
    before: Sequence[Span],
    now: Sequence[Span],
    *,
    kept_off: bool = False,
) -> str:
    """That the run is past the length it was given, and what for: the flagged ground of the
    line it began from and of the one it is, or that it was `kept_off` ground to avoid."""
    return _length_changed(LONGER_SAID, now_m, first_m, before, now, kept_off)


def got_shorter(
    now_m: float,
    first_m: float,
    before: Sequence[Span],
    now: Sequence[Span],
    *,
    kept_off: bool = False,
) -> str:
    """The same of a run cut short: 12.8 km in Portland, 7.7 of it motorway, came back as 6.8."""
    return _length_changed(SHORTER_SAID, now_m, first_m, before, now, kept_off)


def _length_changed(
    said: str,
    now_m: float,
    first_m: float,
    before: Sequence[Span],
    now: Sequence[Span],
    kept_off: bool,
) -> str:
    gone_m, fewer = metres(before) - metres(now), len(places(before)) - len(places(now))
    less = []
    if fewer > 0:
        less.append(f"{fewer} fewer hard-flagged place{'s' if fewer > 1 else ''}")
    if gone_m >= 50:
        less.append(f"{gone_m / 1000:.1f} km less with a hard flag")
    # With no less of it the line was left for something else: a ferry goes over no flagged ground
    # and fails a check (results/179).
    why = (
        f"It goes round flagged ground, and has {' and '.join(less)}"
        if less
        else "The first line failed a check or had flagged ground, and this one has no less with a "
        "hard flag"
    )
    if kept_off:
        why = "It goes round ground you asked to avoid" + (
            f", and has {' and '.join(less)}" if less else ""
        )
    return (
        f"{said}{now_m / 1000:.1f} km, from a first line of {first_m / 1000:.1f} km "
        f"({now_m / first_m - 1:+.0%}). {why}. Give a target distance to hold it to one."
    )


def not_taken(
    line: Route,
    results: Sequence[ScorerResult],
    segments: Sequence[Segment],
    attempts: Sequence[Attempt],
) -> list[str]:
    """The hard-flagged ground still on a line that a way refused for its length goes round.

    Read off the line as it is: a stretch can be left for its length and then fixed by a later
    round, or have its record's own metres moved away while the ground stays.
    """
    refused = [
        (each.tier, option, {(lat, lon) for lat, lon in option.goes_round})
        for each in attempts
        for option in each.options
        if option.aside is not None and option.goes_round
    ]
    # The shortest that was scored first: it is the one a runner would choose.
    refused.sort(key=lambda each: (each[1].aside != "length", abs(each[1].length_delta_m)))
    held: dict[int, list[float]] = {}
    said: set[float] = set()
    for tier in {tier for tier, *_ in refused}:
        marks = _marks(line, hard_ground(results, segments, tier))
        for index, (theirs, _option, round_it) in enumerate(refused):
            if theirs is not tier:
                continue
            around = [(0.0, *at) for at in round_it]
            for at_m, lat, lon in marks:
                if at_m not in said and _near((lat, lon), around):
                    said.add(at_m)
                    held.setdefault(index, []).append(at_m)

    left: list[tuple[list[Span], list[Span], Alternative]] = []
    for index, at in held.items():
        first, again = _passes(line, at)
        left.append((first, again, refused[index][1]))
    left.sort(key=lambda each: each[0])
    out = [_left_for(where, again, option) for where, again, option in left[:_WAYS_NAMED]]
    if len(left) > _WAYS_NAMED:
        rest = {option.aside for *_, option in left[_WAYS_NAMED:]}
        said_as = OFF_TARGET_SAID if rest == {"target"} else TOO_LONG_SAID
        out.append(f"{said_as}{len(left) - _WAYS_NAMED} more, under what was tried.")
    return out


def _where(at_m: Iterable[float]) -> list[Span]:
    """Marks along a line as the stretches they are of."""
    out: list[Span] = []
    for at in sorted(at_m):
        if out and at - out[-1][1] <= _SAID_AS_ONE_M:
            out[-1] = (out[-1][0], at)
        else:
            out.append((at, at))
    return out


def _passes(line: Route, at_m: Iterable[float]) -> tuple[list[Span], list[Span]]:
    """The stretches these marks are of, and those of them that are the same ground run again:
    the way left goes round one pass, and its metres are for that one."""
    once: list[Span] = []
    again: list[Span] = []
    marks: list[tuple[float, float, float]] = []
    for start, end in sorted(_where(at_m), key=lambda span: (span[0] - span[1], span[0])):
        these = _marks(line, [(start, end)])
        known = sum(_near((lat, lon), marks) for _, lat, lon in these)
        if known > len(these) / 2:
            again.append((start, end))
        else:
            once.append((start, end))
            marks += these
    return sorted(once), sorted(again)


def _left_for(ground: Sequence[Span], again: Sequence[Span], option: Alternative) -> str:
    where = _named(ground)
    twice = f" The run is on it again at km {_named(again)}." if again else ""
    more = option.length_delta_m
    adds = f"{abs(more):.0f} m" if abs(more) < 1000 else f"{abs(more) / 1000:.1f} km"
    if option.aside == "target":
        return (
            f"{OFF_TARGET_SAID}past km {where} it {'adds' if more >= 0 else 'takes off'} {adds}, "
            "which puts the run outside its distance. That hard-flagged ground is still on this "
            f"line.{twice} A wider target allows it."
        )
    return (
        f"{TOO_LONG_SAID}round km {where} it adds {adds}, more than the hard-flagged ground it "
        f"takes off counts for. That ground is still on this line.{twice} A larger distance "
        "tolerance allows it."
    )


def _named(ground: Sequence[Span]) -> str:
    ends = [(f"{start / 1000:.1f}", f"{end / 1000:.1f}") for start, end in ground]
    named = [start if start == end else f"{start} to {end}" for start, end in ends[:_WAYS_NAMED]]
    if len(ends) > _WAYS_NAMED:
        named.append(f"{len(ends) - _WAYS_NAMED} more")
    return " and ".join(filter(None, [", ".join(named[:-1]), named[-1]]))


def _marks(line: Route, ground: Sequence[Span]) -> list[tuple[float, float, float]]:
    """Positions along stretches of a line, `(metres, lat, lon)`, both ends of each included."""
    import numpy as np

    if not ground:
        return []
    cum = [p.cum_dist_m for p in line.points]
    at: set[float] = set()
    for start, end in ground:
        steps = max(1, round((end - start) / MARK_EVERY_M))
        at.update(start + (end - start) * i / steps for i in range(steps + 1))
    where = sorted(at)
    lat = np.interp(where, cum, [p.lat for p in line.points])
    lon = np.interp(where, cum, [p.lon for p in line.points])
    return list(zip(where, lat.tolist(), lon.tolist(), strict=True))


def _near(point: tuple[float, float], marks: Sequence[tuple[float, float, float]]) -> bool:
    """Whether a point is on the ground these marks are of: beside one, or between two."""
    lat, lon = point
    reach = MARK_EVERY_M / 2 + SAME_LINE_M
    return any(haversine_m(lat, lon, a, b) <= reach for _, a, b in marks)


__all__ = [
    "HARD_PLACE_M",
    "LONGER_SAID",
    "NOT_A_DETOURS_BUSINESS",
    "OFF_TARGET_SAID",
    "ONE_PLACE_M",
    "SHORTER_SAID",
    "SHUT_SCORERS",
    "TOO_LONG_SAID",
    "goes_round",
    "got_longer",
    "got_shorter",
    "hard_ground",
    "metres",
    "not_taken",
    "pays_m",
    "places",
    "shut_ground",
    "worth_m",
]
