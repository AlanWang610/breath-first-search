"""Scope 9's explicit warnings: missing sidewalk data, and jurisdictions nobody checked.

`Plan.warnings` was declared in M1, rendered on both sheets and in the UI, and written by
nothing until M34. Both facts were in the plan all along - an untagged way as a `None` in
`surface_profile`, an unread jurisdiction as a line among forty in the coverage manifest -
and neither is one a runner finds by reading either.

The pacing extrapolation warning is the third the scope names; the pacing model writes that
one itself, in `Plan.pacing_caveats`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import ScorerResult

#: What each jurisdiction-scoped source would have told the runner, in a reader's words.
_ASKED: dict[str, str] = {
    "closures": "road and path closures",
    "trail_status": "trail conditions",
    "access_hours": "opening hours",
}

#: How a request's reading of a clock time as the next day is worded, and found again.
_NEXT_DAY = "is not after the start, so it was taken as"

#: Jurisdictions named before the rest are counted. The coverage section lists them all.
_NAMED = 4


def next_day(arrive_by: datetime) -> str:
    """A limit given as a clock that is before the start: which day it was read as."""
    return f"arrive by {arrive_by:%H:%M} {_NEXT_DAY} {arrive_by:%Y-%m-%d}, the next day"


def said_of_the_start(warnings: Sequence[str]) -> list[str]:
    """What a stored plan says of how its request was read. No scoring pass can say it again,
    and it is true for as long as the plan starts when it did."""
    return [text for text in warnings if _NEXT_DAY in text]


def explicit_warnings(
    results: Sequence[ScorerResult], segments: Sequence[Segment], coverage: CoverageManifest
) -> list[str]:
    """Everything a runner must be told that no flag can say, because no scorer measured it."""
    return [
        *_unverified(results, segments),
        *_sidewalks(results, segments),
        *_jurisdictions(coverage),
    ]


def unverified_ways(
    results: Sequence[ScorerResult], segments: Sequence[Segment]
) -> list[tuple[float, float]]:
    """Where a supplied line may be on a way closed to runners or on the one beside it, as
    `(from_m, to_m)`. `legality` could not tell, so there is no flag to say it."""
    found = next((r for r in results if r.name == "legality"), None)
    if found is None:
        return []
    doubted = {m.segment_id for m in found.measurements if m.values.get("unverified")}
    out: list[tuple[float, float]] = []
    for segment in segments:
        if segment.id not in doubted:
            continue
        if out and segment.cum_start_m <= out[-1][1]:
            out[-1] = (out[-1][0], segment.cum_end_m)
        else:
            out.append((segment.cum_start_m, segment.cum_end_m))
    return out


def told(places: Sequence[tuple[float, float]]) -> str:
    """Those places for a sentence: the first few by kilometre, and how many more."""
    named = ", ".join(f"km {start / 1000:.2f}" for start, _ in places[:_NAMED])
    rest = f" and {len(places) - _NAMED} more" if len(places) > _NAMED else ""
    return named + rest


def _unverified(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[str]:
    places = unverified_ways(results, segments)
    if not places:
        return []
    return [
        f"Your line may be on a way closed to runners at {told(places)}, or on the one beside "
        f"it: the router's match fits it as well. Nothing was moved for it. Look before you run."
    ]


def _sidewalks(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[str]:
    surface = next((r for r in results if r.name == "surface_profile"), None)
    if surface is None or not surface.measurements:
        return ["Sidewalks were not checked: no way tags were read for this route."]
    lengths = {s.id: s.length_m for s in segments}
    # `on_shoulder` is `None` only on a road whose tags do not settle it; a separated path is
    # `False` and needs no sidewalk. So this counts roads, not every untagged footway.
    unknown_m = sum(
        lengths.get(m.segment_id, 0.0)
        for m in surface.measurements
        if m.segment_id in lengths
        and m.values.get("on_shoulder") is None
        and m.values.get("sidewalk") is None
    )
    total_m = sum(lengths.values())
    if unknown_m <= 0 or total_m <= 0:
        return []
    return [
        f"Sidewalk data is missing on {unknown_m / 1000:.1f} of {total_m / 1000:.1f} km "
        f"({unknown_m / total_m:.0%}): OpenStreetMap does not say whether those roads have a "
        f"sidewalk. No flag there means unknown, not safe."
    ]


def _jurisdictions(coverage: CoverageManifest) -> list[str]:
    out = []
    for source, asked in _ASKED.items():
        entries = [e for e in coverage.entries if e.source == source]
        answered = {e.jurisdiction for e in entries if e.checked}
        missing = [e for e in entries if not e.checked and e.jurisdiction not in answered]
        if not missing:
            continue
        # The id in brackets is for the coverage section; a warning names the place.
        places = sorted({e.jurisdiction.partition(" (")[0] for e in missing if e.jurisdiction})
        if places:
            named = ", ".join(places[:_NAMED])
            rest = f" and {len(places) - _NAMED} more" if len(places) > _NAMED else ""
            out.append(f"Nobody checked {asked} in {named}{rest}. Coverage says why.")
        elif not answered:
            out.append(f"Nobody checked {asked} anywhere on this route: {missing[0].reason}.")
    return out


def clock_change(route: Route, etas: Sequence[datetime]) -> list[str]:
    """What to know when the clocks change while the run is out.

    Times on a plan are the start plus the time taken, on the clock the run starts by, so the
    sun and the weather are read at the right moment and only the hour printed is out.
    """
    from longrun.core.geo.solar import wall_clock

    if len(etas) < 2:
        return []
    # One place, the start: a long line can cross into another zone, and that is not a clock
    # being changed.
    start, finish = route.points[0], etas[-1]
    wall = wall_clock(etas[0], finish, start.lat, start.lon)
    if wall == finish:
        return []
    way = "forward" if wall > finish else "back"
    return [
        f"The clocks go {way} during this run. Times here are by the clock it starts on: it "
        f"finishes at {wall:%H:%M} by the new one, not {finish:%H:%M}, and an arrive-by time "
        f"is checked against the new one."
    ]


__all__ = [
    "clock_change",
    "explicit_warnings",
    "next_day",
    "said_of_the_start",
    "told",
    "unverified_ways",
]
