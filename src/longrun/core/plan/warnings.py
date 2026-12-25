"""Scope 9's explicit warnings: missing sidewalk data, and jurisdictions nobody checked.

`Plan.warnings` was declared in M1, rendered on both sheets and in the UI, and written by
nothing until M34. Both facts were in the plan all along - an untagged way as a `None` in
`surface_profile`, an unread jurisdiction as a line among forty in the coverage manifest -
and neither is one a runner finds by reading either.

The pacing extrapolation warning is the third the scope names; the pacing model writes that
one itself, in `Plan.pacing_caveats`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime

from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import ScorerResult
from longrun.core.models.plan import Attempt
from longrun.core.plan.unverified import sentences, unverified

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


def less_checked(scorers: Sequence[str], *, edited: bool) -> str:
    """What a new line or a new day lost of what was known (`evidence.unanswered`)."""
    than = "on this line than on the one it replaced" if edited else "this time than before"
    return (
        f"Less was checked {than}: {', '.join(name.replace('_', ' ') for name in scorers)}. A flag "
        f"that went from there may still be true."
    )


#: How a run made longer than it was given, and a way round left for its length, are said, and
#: found again on a stored plan.
LONGER_SAID = "This run got longer: "
TOO_LONG_SAID = "A safer way round was not taken, because of its length: "

#: Ways left for their length that are named here. "What was tried" has them all.
_WAYS_NAMED = 3


def lengths_said(
    now_m: float, first_m: float, *, off_m: float, past: bool, attempts: Sequence[Attempt]
) -> list[str]:
    """What staying off dangerous ground did to the length of the run, and what it would have.

    `off_m` is how much less hard-flagged ground there is than on the line it began from, and
    `past` whether the run is over the length asked for by more than the request allows.
    """
    out = []
    if past:
        less = f"{off_m / 1000:.1f} km less" if off_m >= 50 else "no less"
        out.append(
            f"{LONGER_SAID}{now_m / 1000:.1f} km, from a first line of {first_m / 1000:.1f} km "
            f"({now_m / first_m - 1:+.0%}). It goes round flagged ground, and has {less} "
            "with a hard flag. Give a target distance to hold it to one."
        )
    left = [a for a in attempts if a.outcome == "too_long" and a.start_m is not None]
    for each in left[:_WAYS_NAMED]:
        assert each.start_m is not None and each.end_m is not None
        out.append(
            f"{TOO_LONG_SAID}round km {each.start_m / 1000:.1f} to {each.end_m / 1000:.1f} it "
            f"adds {each.options[0].length_delta_m / 1000:.1f} km, more than the hard-flagged "
            "ground it takes off. That ground is still on this line. A larger distance "
            "tolerance allows it."
        )
    if len(left) > _WAYS_NAMED:
        out.append(f"{TOO_LONG_SAID}{len(left) - _WAYS_NAMED} more, under what was tried.")
    return out


def said_of_the_start(warnings: Sequence[str]) -> list[str]:
    """What a stored plan says of how its request was read. No scoring pass can say it again,
    and it is true for as long as the plan starts when it did."""
    return [text for text in warnings if _NEXT_DAY in text]


def explicit_warnings(
    results: Sequence[ScorerResult], segments: Sequence[Segment], coverage: CoverageManifest
) -> list[str]:
    """Everything a runner must be told that no flag can say, because no scorer measured it."""
    return [
        *heat_unread(results, segments),
        *_old(results),
        *sentences(unverified(results, segments)),
        *_sidewalks(results, segments),
        *_jurisdictions(coverage, results),
    ]


#: What a heat reading is made without, and says so. Neither is why there is no reading.
_HEAT_DOES_WITHOUT = frozenset({"wind", "shade"})


def heat_unread(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[str]:
    """What to say, first and in capitals, where nobody read the heat of a run.

    A loop in Phoenix in July had 708 hard heat flags, and none when it began a quarter of an
    hour later: its last hour had no forecast, and that took the rest with it (ADR 0090). A
    sheet with no heat flag on it reads as a cool day.
    """
    heat = next((r for r in results if r.name == "heat_stress"), None)
    if heat is None:
        return []
    read = {m.segment_id for m in heat.measurements if m.values.get("wbgt_c") is not None}
    total_m = sum(s.length_m for s in segments)
    unread_m = sum(s.length_m for s in segments if s.id not in read)
    if unread_m <= 0:
        return []
    why = "; ".join(
        dict.fromkeys(
            e.reason
            for e in heat.coverage
            if not e.checked and e.reason and e.kind not in _HEAT_DOES_WITHOUT
        )
    )
    tail = "No heat flag there means unknown, not cool." + (f" Why: {why}." if why else "")
    if read.isdisjoint(s.id for s in segments):
        return [f"HEAT WAS NOT CHECKED: no weather was read for any of this run. {tail}"]
    return [
        f"HEAT WAS NOT CHECKED on {unread_m / 1000:.1f} of {total_m / 1000:.1f} km: no weather "
        f"was read there. {tail}"
    ]


def kept_line(result: ScorerResult) -> str | None:
    """What of a result is an earlier pass's, from when, and why it was not measured again."""
    if result.not_renewed is None:
        return None
    if result.kept:
        flags = f" with {len(result.flags)} flag(s)" if result.flags else ""
        return (
            f"measured for {result.carried_from:%Y-%m-%d %H:%M}{flags}, {_NOT} {result.not_renewed}"
        )
    codes = Counter(
        f"{f.reason_code} from {f.measured_for:%Y-%m-%d %H:%M}" for f in result.old_flags
    )
    kept = ", ".join(f"{count} {code}" for code, count in codes.items())
    return f"{result.not_renewed}" + (f"; still flagged, {_NOT} {kept}" if kept else "")


_NOT = "not checked again:"


def _old(results: Sequence[ScorerResult]) -> list[str]:
    """Said first: everything else on the sheet reads as if it were about today."""
    old = [r for r in results if r.kept or r.old_flags]
    if not old:
        return []
    names = ", ".join(r.name.replace("_", " ") for r in old)
    flags = sum(len(r.old_flags) for r in old)
    return [
        f"Not everything here was checked for this start. From an earlier one: {names}"
        + (f", with {flags} flag(s) that may or may not still hold" if flags else "")
        + "."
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


def _jurisdictions(coverage: CoverageManifest, results: Sequence[ScorerResult]) -> list[str]:
    out = []
    # "Nobody checked" is about this pass; what an earlier one found is still on the sheet.
    kept = {r.name for r in results if r.kept}
    for source, asked in _ASKED.items():
        entries = [e for e in coverage.entries if e.source == source]
        answered = {e.jurisdiction for e in entries if e.checked}
        missing = [e for e in entries if not e.checked and e.jurisdiction not in answered]
        if not missing:
            continue
        again = " for this start" if source in kept else ""
        # The id in brackets is for the coverage section; a warning names the place.
        places = sorted({e.jurisdiction.partition(" (")[0] for e in missing if e.jurisdiction})
        if places:
            named = ", ".join(places[:_NAMED])
            rest = f" and {len(places) - _NAMED} more" if len(places) > _NAMED else ""
            out.append(f"Nobody checked {asked} in {named}{rest}{again}. Coverage says why.")
        elif not answered:
            out.append(
                f"Nobody checked {asked} anywhere on this route{again}: {missing[0].reason}."
            )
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
    "LONGER_SAID",
    "TOO_LONG_SAID",
    "clock_change",
    "explicit_warnings",
    "heat_unread",
    "kept_line",
    "lengths_said",
    "less_checked",
    "next_day",
    "said_of_the_start",
]
