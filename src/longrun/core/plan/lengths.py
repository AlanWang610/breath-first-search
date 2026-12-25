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
from longrun.core.models.measurement import FlagKind, ScorerResult, Tier
from longrun.core.models.plan import Alternative, Attempt
from longrun.core.plan.diff import SAME_LINE_M, route_diff

Span = tuple[float, float]

#: What one dangerous place is worth at the least, in metres of way round it. A crossing is
#: twenty metres of road, and two ways of 136 and 289 m past three in San Jose were refused as
#: "too much longer".
HARD_PLACE_M = 200.0

#: Flagged ground with less than this between is one place: the far half of a divided road, or
#: a crossing and the lane it is in.
ONE_PLACE_M = 50.0

#: How finely ground is kept by position, to be found again on another line.
MARK_EVERY_M = 50.0

#: Scorers whose flags no detour around the flagged stretch can clear: they are about the
#: clock, the whole line, or signal and tables no street nearby has more of. Their flags still
#: count when two lines are compared; they only never choose what to reroute. `bailouts` is
#: not among them: a street over may pass an exit, and `loop-bayarea` pins one that does.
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
TOO_LONG_SAID = "A safer way round was not taken, because of its length: "
OFF_TARGET_SAID = "A way round was not tried, because of the distance asked for: "

#: Ways left for their length that are named. "What was tried" has them all.
_WAYS_NAMED = 3


def hard_ground(
    results: Iterable[ScorerResult], segments: Sequence[Segment], tier: Tier | None = None
) -> list[Span]:
    """The stretches of a line with a hard flag a detour could clear, of one tier or of any.

    A flag's own ground where it says, and its segment where it does not. A weather warning is
    about every street of a zone.
    """
    from longrun.core.scorers.hazards import WARNING_CODES

    extent = {s.id: (s.cum_start_m, s.cum_end_m) for s in segments}
    found: list[Span] = []
    for result in results:
        if result.name in NOT_A_DETOURS_BUSINESS:
            continue
        for flag in result.flags:
            if flag.kind is not FlagKind.HARD or tier not in (None, flag.tier):
                continue
            if flag.reason_code in WARNING_CODES:
                continue
            if flag.ground_m:
                found += flag.ground_m
            elif flag.segment_id in extent:
                found.append(extent[flag.segment_id])
    return joined(found)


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

    Never under the metres of it that are gone: ground cut in two is two places.
    """
    return max(metres(before) - metres(after), worth_m(before) - worth_m(after))


def goes_round(
    line: Route, ground: Sequence[Span], way: Route, still: Sequence[Span] | None = None
) -> list[tuple[float, float]]:
    """Positions of the flagged `ground` of `line` that `way` leaves.

    `still` is the flagged ground of `way` itself where it was scored: a way that turns off at
    a crossing may have crossed it already.
    """
    left = route_diff(line, way).spans
    inside = [
        (max(a, span.start_m), min(b, span.end_m))
        for a, b in ground
        for span in left
        if a <= span.end_m and b >= span.start_m
    ]
    marks = _marks(line, joined(inside))
    theirs = [] if still is None else _marks(way, still)
    return [(lat, lon) for _, lat, lon in marks if not _near((lat, lon), theirs)]


def got_longer(now_m: float, first_m: float, before: Sequence[Span], now: Sequence[Span]) -> str:
    """That the run is past the length it was given, and what for: the flagged ground of the
    line it began from and of the one it is."""
    gone_m, fewer = metres(before) - metres(now), len(places(before)) - len(places(now))
    less = []
    if fewer > 0:
        less.append(f"{fewer} fewer hard-flagged place{'s' if fewer > 1 else ''}")
    if gone_m >= 50:
        less.append(f"{gone_m / 1000:.1f} km less with a hard flag")
    return (
        f"{LONGER_SAID}{now_m / 1000:.1f} km, from a first line of {first_m / 1000:.1f} km "
        f"({now_m / first_m - 1:+.0%}). It goes round flagged ground, and has "
        f"{' and '.join(less) or 'no less with a hard flag'}. Give a target distance to hold it "
        "to one."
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

    left = sorted(
        ((_where(at), refused[index][1]) for index, at in held.items()), key=lambda each: each[0]
    )
    out = [_left_for(where, option) for where, option in left[:_WAYS_NAMED]]
    if len(left) > _WAYS_NAMED:
        rest = {option.aside for _, option in left[_WAYS_NAMED:]}
        said_as = OFF_TARGET_SAID if rest == {"target"} else TOO_LONG_SAID
        out.append(f"{said_as}{len(left) - _WAYS_NAMED} more, under what was tried.")
    return out


def _where(at_m: Iterable[float]) -> list[Span]:
    """Marks along a line as the stretches they are of."""
    out: list[Span] = []
    for at in sorted(at_m):
        if out and at - out[-1][1] <= MARK_EVERY_M + ONE_PLACE_M:
            out[-1] = (out[-1][0], at)
        else:
            out.append((at, at))
    return out


def _left_for(ground: Sequence[Span], option: Alternative) -> str:
    ends = [(f"{start / 1000:.1f}", f"{end / 1000:.1f}") for start, end in ground]
    named = [start if start == end else f"{start} to {end}" for start, end in ends[:_WAYS_NAMED]]
    if len(ends) > _WAYS_NAMED:
        named.append(f"{len(ends) - _WAYS_NAMED} more")
    where = " and ".join(filter(None, [", ".join(named[:-1]), named[-1]]))
    more = option.length_delta_m
    adds = f"{abs(more):.0f} m" if abs(more) < 1000 else f"{abs(more) / 1000:.1f} km"
    if option.aside == "target":
        return (
            f"{OFF_TARGET_SAID}past km {where} it {'adds' if more >= 0 else 'takes off'} {adds}, "
            "which puts the run outside its distance. That hard-flagged ground is still on this "
            "line. A wider target allows it."
        )
    return (
        f"{TOO_LONG_SAID}round km {where} it adds {adds}, more than the hard-flagged ground it "
        "takes off counts for. That ground is still on this line. A larger distance tolerance "
        "allows it."
    )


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
    "TOO_LONG_SAID",
    "goes_round",
    "got_longer",
    "hard_ground",
    "metres",
    "not_taken",
    "pays_m",
    "places",
    "worth_m",
]
